"""Return physical adapters to their NetworkManager profiles after sharing."""

import re
import time
from concurrent.futures import ThreadPoolExecutor

from core import BR, IFACE, MAC, SYS, VAP, Problem, cmd, read


FIELDS = "GENERAL.STATE,GENERAL.CON-UUID,GENERAL.NM-MANAGED,GENERAL.AUTOCONNECT"
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
FLAGS = ("yes", "no")
RESTORE_SECONDS = 14
ACTIVATING_SECONDS = 32


def network_identity(iface):
    if not isinstance(iface, str) or not IFACE.fullmatch(iface) or iface in (BR, VAP):
        raise Problem("Invalid physical adapter.")
    net = SYS / iface
    index = read(net / "ifindex")
    if not index.isdecimal() or int(index) < 1:
        raise Problem(f"{iface} is missing. Reconnect the adapter.")
    device = (net / "device").resolve()
    usb = device if (device / "idVendor").exists() else device.parent
    hardware = "|".join((str(device), (device / "driver").resolve().name,
                         read(usb / "idVendor"), read(usb / "idProduct"), read(usb / "serial")))
    addresses = [read(net / "phy80211/macaddress"), read(net / "perm_address")]
    if read(net / "addr_assign_type") == "0":
        addresses.append(read(net / "address"))
    address = next((a.lower() for a in addresses if MAC.fullmatch(a) and a != "00:00:00:00:00:00"), "")
    return {"index": index, "hardware": hardware, "permanent_mac": address}


def same_adapter(saved, current):
    if saved.get("hardware") != current["hardware"]:
        return False
    before, now = saved.get("permanent_mac", ""), current["permanent_mac"]
    if before and now and before != now:
        return False
    return saved.get("index") == current["index"] or bool(before and before == now)


def device_state(iface, timeout=3):
    output = cmd("nmcli", "-t", "-m", "multiline", "-f", FIELDS, "device", "show", iface, timeout=timeout)
    fields = {k: v.strip() for k, v in (line.split(":", 1) for line in output.splitlines() if ":" in line)}
    match = re.match(r"(\d+)\b", fields.get("GENERAL.STATE", ""))
    managed = fields.get("GENERAL.NM-MANAGED")
    auto = fields.get("GENERAL.AUTOCONNECT")
    uid = fields.get("GENERAL.CON-UUID", "--")
    if not match or managed not in FLAGS or auto not in FLAGS or (uid not in ("", "--") and not UUID.fullmatch(uid)):
        raise Problem(f"Cannot read connection settings on {iface}.")
    state = int(match[1])
    if managed == "yes" and state == 100 and not UUID.fullmatch(uid):
        raise Problem(f"Cannot identify the active profile on {iface}.")
    return {"state": state, "managed": managed, "auto": auto, "uuid": uid.lower() if UUID.fullmatch(uid) else ""}


def valid(record):
    return (isinstance(record, dict) and record.get("managed") in FLAGS and record.get("auto") in FLAGS
            and isinstance(record.get("wifi"), bool) and isinstance(record.get("uuid"), str)
            and (not record["uuid"] or UUID.fullmatch(record["uuid"]))
            and isinstance(record.get("hardware"), str) and bool(record["hardware"])
            and isinstance(record.get("index"), str) and record["index"].isdecimal())


def baseline(iface, opening, device_info):
    """Use an opening snapshot only when it belongs to this physical adapter."""
    original = (opening or {}).get(iface) if isinstance(opening, dict) else None
    identity = network_identity(iface)
    wifi = bool(device_info["wifi"])
    if valid(original) and original["wifi"] == wifi and same_adapter(original, identity):
        return {k: original[k] for k in ("uuid", "managed", "auto", "wifi")} | identity
    current = device_state(iface)
    if not same_adapter(identity, network_identity(iface)):
        raise Problem(f"{iface} changed while reading its connection. Rescan and retry.")
    uid = current["uuid"] if current["managed"] == "yes" and 40 <= current["state"] <= 100 else ""
    return identity | {"managed": current["managed"], "auto": current["auto"], "uuid": uid, "wifi": wifi}


def capture(devices):
    """An unreadable device can be captured afresh if actually selected at Start."""
    result = {}
    for iface, info in devices.items():
        try:
            result[iface] = baseline(iface, None, info)
        except (OSError, Problem):
            continue
    return result


def restore_one(iface, saved):
    if not valid(saved):
        raise Problem(f"Invalid connection record for {iface}.")
    started = time.monotonic()
    deadline = started + RESTORE_SECONDS
    wanted = saved["uuid"]

    def remaining():
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise Problem(f"{iface} hasn't returned to its previous connection.")
        if not same_adapter(saved, network_identity(iface)):
            raise Problem(f"{iface} changed. Reconnect the original adapter.")
        if (SYS / iface / "master").exists():
            raise Problem(f"{iface} is now part of another bridge or bond.")
        return min(3, budget)

    def run(*args):
        return cmd(*args, timeout=remaining())

    def inspect():
        return device_state(iface, timeout=remaining())

    state = inspect()
    if saved.get("taken_for_lan") and saved["wifi"]:
        info = run("iw", "dev", iface, "info")
        mode = re.search(r"^\s*type (\S+)", info, re.M)
        if not mode:
            raise Problem(f"Cannot verify radio mode on {iface}.")
        if mode[1] != "managed":
            run("ip", "link", "set", iface, "down")
            run("iw", "dev", iface, "set", "type", "managed")
    if state["managed"] != saved["managed"]:
        run("nmcli", "device", "set", iface, "managed", saved["managed"])
    if saved.get("taken_for_lan") and saved["managed"] == "yes" and state["state"] < 30:
        run("ip", "link", "set", iface, "up")

    requested_at = None
    last_error = ""
    while True:
        state = inspect()
        if saved["managed"] == "no":
            ready = state["managed"] == "no"
        elif wanted:
            ready = state["managed"] == "yes" and state["uuid"] == wanted and state["state"] == 100
        else:
            # Restore ordinary automatic selection after releasing a router-owned
            # link. An autoconnecting adapter may immediately find a saved network.
            ready = state["managed"] == "yes" and (state["state"] <= 30 or
                    (saved["auto"] == "yes" and requested_at is not None))

        if ready:
            if state["auto"] != saved["auto"]:
                run("nmcli", "device", "set", iface, "autoconnect", saved["auto"])
            verified = inspect()
            if (verified["managed"] == saved["managed"] and verified["auto"] == saved["auto"]
                    and (not wanted or (verified["uuid"] == wanted and verified["state"] == 100))
                    and (wanted or saved["managed"] == "no" or saved["auto"] == "yes" or verified["state"] <= 30)):
                return
        elif saved["managed"] == "yes" and state["managed"] == "yes":
            now = time.monotonic()
            acquiring = wanted and state["uuid"] == wanted and 40 <= state["state"] < 100
            if acquiring:
                # Association, authentication and DHCP can outlast a scan. Give
                # an actual in-progress activation time to finish, once per port.
                deadline = started + ACTIVATING_SECONDS
            if not acquiring and (requested_at is None or now - requested_at >= 5):
                requested_at = now
                try:
                    if wanted:
                        run("nmcli", "-w", "0", "connection", "up", "uuid", wanted, "ifname", iface)
                    elif state["state"] < 110:
                        run("nmcli", "-w", "0", "device", "disconnect", iface)
                except Problem as exc:
                    last_error = str(exc)
                    if not wanted:
                        requested_at = None
        budget = deadline - time.monotonic()
        if budget <= 0.25:
            raise Problem(f"{iface}: {last_error}" if last_error else
                          f"{iface} hasn't returned to its previous connection.")
        time.sleep(min(0.4, budget - 0.1))


def restore(records):
    """Restore ports in parallel so one absent network can't delay the others."""
    if not records:
        return {}

    def one(item):
        iface, saved = item
        try:
            restore_one(iface, saved)
        except (OSError, Problem) as exc:
            return iface, str(exc)
        return iface, ""

    with ThreadPoolExecutor(max_workers=min(4, len(records))) as pool:
        return {iface: error for iface, error in pool.map(one, records.items()) if error}
