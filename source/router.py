"""Privileged, on-demand service. No saved upstream passwords or boot activation."""

import hashlib
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

import home_storage
import live_control
import network_return
import share_service
import vpn
from core import (
    BR,
    HOME,
    IFACE,
    RUN,
    SYS,
    TABLE,
    VAP,
    Problem,
    active,
    ap_channel,
    ask,
    clients,
    cmd,
    get,
    link,
    nmfield,
    probe,
    read,
    route,
    save,
    subnet,
    sync_directory,
    validate,
    valid_share_port,
)

STATE = RUN / "restore.json"
STATUS = RUN / "status.json"
REQUEST = RUN / "request.json"
HOST = RUN / "ap.conf"
VPN_JOURNAL = HOME / "vpn-restore.json"
stop = False


def status(phase, message="", **info):
    save(STATUS, dict(phase=phase, message=message, time=time.time(), **info))


def guard(wan):
    # Reject new inbound connections even during uplink acquisition.
    if not IFACE.fullmatch(wan):
        raise Problem("Invalid uplink")
    return f"""create table inet {TABLE}
table inet {TABLE} {{
 chain inbound {{
  type filter hook input priority -10; policy accept;
  iifname "{wan}" ct state established,related accept
  iifname "{wan}" udp sport 67 udp dport 68 accept
  iifname "{wan}" meta l4proto ipv6-icmp accept
  iifname "{wan}" udp sport 547 udp dport 546 accept
  iifname "{wan}" drop
 }}
}}
"""


def sharing(wan, base, *, ad_block=False, file_share=None):
    if not IFACE.fullmatch(wan):
        raise Problem("Invalid uplink")
    net = str(ipaddress.IPv4Network(base + ".0/24"))
    gateway_dns = (
        ""
        if ad_block
        else (
            f'  iifname "{BR}" ip saddr {net} udp dport 53 accept\n'
            f'  iifname "{BR}" ip saddr {net} tcp dport 53 accept\n'
        )
    )
    return f"""table inet {TABLE} {{
 {share_service.firewall_set(file_share)}
 chain private_input {{
  type filter hook input priority -9; policy accept;
  iifname "{BR}" udp sport 68 udp dport 67 accept
  {share_service.input_rule(base)}
{gateway_dns}  iifname "{BR}" ip saddr {net} ip protocol icmp accept
  iifname "{BR}" drop
 }}
 chain transit {{
  type filter hook forward priority -10; policy accept;
  iifname "{BR}" oifname "{BR}" accept
  iifname "{BR}" oifname "{wan}" ip saddr {net} ct state new,established,related counter accept
  iifname "{wan}" oifname "{BR}" ip daddr {net} ct state established,related counter accept
  iifname "{BR}" drop
  oifname "{BR}" drop
  iifname "{wan}" drop
 }}
 chain outbound {{
  type nat hook postrouting priority srcnat; policy accept;
  oifname "{wan}" ip saddr {net} masquerade
 }}
}}
"""


def usb_guard(wan, index, *, replace=False):
    """A re-created wlan1 has a different kernel index even between polls."""
    if not IFACE.fullmatch(wan) or not index.isdecimal():
        raise Problem("Invalid USB interface.")
    chain = f"inet {TABLE} usb_guard"
    first = (
        f"flush chain {chain}"
        if replace
        else f"add chain {chain} {{ type filter hook forward priority -11; policy accept; }}"
    )
    return f"""{first}
add rule {chain} iifname "{BR}" oifname "{wan}" meta oif != {index} drop
add rule {chain} iifname "{wan}" oifname "{BR}" meta iif != {index} drop
"""


def rules(wan, base):
    # Include both installation and a simulated replug in nft --check.
    return guard(wan) + sharing(wan, base) + usb_guard(wan, "7") + usb_guard(wan, "8", replace=True)


def policy_rules(wan, base, *, home_vpn, ad_block, usb_index=None, file_share=None):
    forwarding_rules = (vpn.firewall(wan, base, file_share=file_share) if home_vpn
                        else sharing(wan, base, ad_block=ad_block, file_share=file_share))
    return forwarding_rules + (usb_guard(wan, usb_index) if usb_index else "")


def replace_policy(wan, base, *, home_vpn, ad_block, usb_index=None, pause_host_dns=False, file_share=None):
    # One nft transaction, including the WAN inbound guard and the current USB
    # interface index. A fresh VPN allowlist starts empty.
    batch = (
        f"delete table inet {TABLE}\n"
        + guard(wan)
        + policy_rules(wan, base, home_vpn=home_vpn, ad_block=ad_block, usb_index=usb_index, file_share=file_share)
    )
    if pause_host_dns:
        # The retiring dnsmasq may have outstanding requests to an uplink or a
        # host resolver. Block retries on every interface until the proxy exits.
        batch += f"""add chain inet {TABLE} dns_transition {{ type filter hook output priority -20; policy accept; }}
add rule inet {TABLE} dns_transition udp dport 53 drop
add rule inet {TABLE} dns_transition tcp dport 53 drop
"""
    cmd("nft", "-f", "-", data=batch)


class FatalPolicyError(RuntimeError):
    """Private DHCP or the firewall cannot be verified. Tear the session down."""


def host_config(dev, channel, ssid, key):
    ss = ssid.encode()
    psk = hashlib.pbkdf2_hmac("sha1", key.encode(), ss, 4096, 32).hex()
    # Hex encoding prevents configuration injection and supports spaces.
    return f"""interface={dev}
driver=nl80211
bridge={BR}
ctrl_interface={RUN}/ctrl
ssid2={ss.hex()}
hw_mode={"g" if channel <= 14 else "a"}
channel={channel}
wmm_enabled=1
ieee80211n=1
auth_algs=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_psk={psk}
"""


def dns_args(w, base, servers, *, home_vpn=False, ad_block=False):
    addresses = []
    for s in re.split(r"[,\s]+", servers):
        try:
            ip = ipaddress.IPv4Address(s.strip())
        except ValueError:
            continue
        if not (ip.is_loopback or ip.is_unspecified or ip.is_multicast):
            addresses.append(f"--server={ip}@{w}")
    # Prefer DNS learned on the selected uplink. If NetworkManager provides
    # no usable addresses, let dnsmasq follow the host resolver dynamically.
    upstream = ["--no-resolv", *dict.fromkeys(addresses)] if addresses else []
    args = [
        "dnsmasq",
        "--keep-in-foreground",
        "--conf-file=",
        "--pid-file=",
        "--no-hosts",
        "--interface=" + BR,
        "--except-interface=lo",
        "--bind-dynamic",
        "--dhcp-leasefile=" + str(RUN / "leases"),
        "--dhcp-authoritative",
        f"--dhcp-range={base}.20,{base}.220,255.255.255.0,4h",
        f"--dhcp-option=3,{base}.1",
        f"--dhcp-option=6,{base}.1",
        *upstream,
    ]
    return vpn.dhcp(args, ad_block=ad_block) if ad_block or home_vpn else args


def new_profile(c, uid, wifi):
    import dbus

    name = "802-11-wireless" if wifi else "802-3-ethernet"
    opts = {
        "connection": {
            "id": "TravelRouter-" + uid[:8],
            "uuid": uid,
            "type": name,
            "interface-name": c["wan"],
            "autoconnect": dbus.Boolean(False),
        },
        "ipv4": {"method": "auto", "route-metric": dbus.Int64(10), "may-fail": dbus.Boolean(False)},
        "ipv6": {"method": "disabled"},
        name: {},
    }
    if wifi:
        opts[name] = {
            "ssid": dbus.ByteArray(c["network"].encode()),
            "mode": "infrastructure",
            "hidden": dbus.Boolean(c.get("hidden", False)),
        }
        if c.get("uplink_band"):
            opts[name]["band"] = "a" if c["uplink_band"] == "5" else "bg"
        if c["join"] != "open":
            opts[name + "-security"] = {"key-mgmt": c["join"], "psk": c["password"]}
    obj = dbus.SystemBus().get_object(
        "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager/Settings"
    )
    try:
        dbus.Interface(obj, "org.freedesktop.NetworkManager.Settings").AddConnectionUnsaved(
            dbus.Dictionary(
                {k: dbus.Dictionary(v, signature="sv") for k, v in opts.items()}, signature="sa{sv}"
            )
        )
    except dbus.DBusException as exc:
        raise Problem("Temporary uplink profile rejected by NetworkManager.") from exc


def detach(n):
    for _ in range(12):
        try:
            cmd("nmcli", "device", "set", n, "managed", "no")
            if nmfield(n, "GENERAL.NM-MANAGED") == "no":
                return
        except Problem:
            pass
        time.sleep(0.2)
    raise Problem("NetworkManager could not release " + n + ".")


def forwarding(n):
    return Path("/proc/sys/net/ipv4/conf") / n / "forwarding"


def recover_forwarding(ports, attempted, route_ready):
    """Recover one transient reset after the caller checks the firewall."""
    for name in ports:
        path = forwarding(name)
        state = read(path)
        if state == "1":
            continue
        if state == "0" and not route_ready:
            continue
        if state != "0" or name in attempted:
            print(f"{name} forwarding read {state!r}, previous repair={name in attempted}", flush=True)
            raise Problem(f"IPv4 forwarding unavailable on {name}. Check network services.")
        attempted.add(name)
        try:
            path.write_text("1")
        except OSError as exc:
            raise Problem(f"Cannot restore IPv4 forwarding on {name}.") from exc
        if read(path) != "1":
            raise Problem(f"Cannot restore IPv4 forwarding on {name}.")
        print(f"Restored IPv4 forwarding on {name} after a reset.", flush=True)


def same_instance(state, name):
    expected = state.get("indices", {}).get(name)
    return not expected or read(SYS / name / "ifindex") == expected


def owns_bridge(state):
    owner = state.get("bridge_mac")
    return ((SYS / BR).exists() and same_instance(state, BR)
            and (not owner or read(SYS / BR / "address").lower() == owner))


def verify_unnumbered_bridge(state):
    if not owns_bridge(state):
        raise Problem("Ethernet bridge changed. Restart sharing.")
    try:
        rows = json.loads(cmd("ip", "-j", "address", "show", "dev", BR))
    except (TypeError, ValueError) as ex:
        raise Problem("Could not verify bridge addressing.") from ex
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("addr_info") != []):
        raise Problem("The bridge has acquired a host address. Check other network services.")


def restore_vpn(state):
    journal = get(VPN_JOURNAL)
    if not journal and VPN_JOURNAL.exists():
        return ["VPN restore record"]
    journal = journal or state.get("vpn")
    if journal:
        errors = vpn.restore(journal)
        if errors:
            return errors
        VPN_JOURNAL.unlink(missing_ok=True)
        sync_directory(VPN_JOURNAL.parent)
    return []


def pending_path():
    return RUN / "network-return.json"


def pending_network():
    path = pending_path()
    if not path.exists():
        return {"network": {}, "errors": {}}
    item = get(path)
    if not isinstance(item, dict) or not all(isinstance(item.get(k), dict) for k in ("network", "errors")):
        raise Problem("Cannot read the previous network return record.")
    return item


def save_pending(item):
    if item["network"]:
        save(pending_path(), item)
    else:
        pending_path().unlink(missing_ok=True)


def router_table_exists():
    try:
        table_list = json.loads(cmd("nft", "-j", "list", "tables"))["nftables"]
        if not isinstance(table_list, list):
            raise ValueError()
        return any(
            row.get("table", {}).get("family") == "inet" and row["table"].get("name") == TABLE
            for row in table_list
        )
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise Problem("Cannot verify router firewall cleanup.") from exc


def keep_current_network():
    """A deliberate release of a deferred return target, after sharing has stopped."""
    if not pending_path().exists():
        raise Problem("No pending network return.")
    if STATE.exists() or VPN_JOURNAL.exists() or (SYS / BR).exists() or (SYS / VAP).exists():
        raise Problem("Finish router cleanup before keeping the current network.")
    if router_table_exists():
        raise Problem("The router firewall still exists. Retry cleanup first.")
    pending_path().unlink()
    status("Idle", "Kept the current network.", baseline_released=True,
           restore_complete=False, network_pending=False)


def restore_network(records, *, retry=False):
    """Keep unavailable adapters separate from the stopped router's resource journal."""
    pending = pending_network()
    if retry:
        records = pending["network"]
    if records:
        usable = {n: row for n, row in records.items() if not row.get("legacy_unverified")}
        failed = network_return.restore(usable) if usable else {}
        for n in records.keys() - usable.keys():
            failed[n] = "Cannot identify the original adapter from the older session."
        # A new session supersedes an older intention only for ports it actually
        # used. Leave any other pending Wi-Fi or Ethernet adapter for explicit retry.
        for n, row in list(records.items()):
            if n in failed:
                pending["network"][n] = row
                pending["errors"][n] = failed[n]
            else:
                pending["network"].pop(n, None)
                pending["errors"].pop(n, None)
        save_pending(pending)
    return [f"{n}: {why}" for n, why in pending["errors"].items()]


def legacy_network(s):
    """1.1.7 journals predate physical identifiers on most dedicated LAN ports."""
    records = {}
    for n, old in s.get("recover", {}).items():
        if not IFACE.fullmatch(n) or not isinstance(old, dict):
            raise Problem("Invalid previous network return record.")
        index = s.get("indices", {}).get(n, "")
        try:
            identity = network_return.network_identity(n)
        except (OSError, Problem):
            identity = {}
        # Never attach an old record to a replacement merely because it has
        # inherited the name. A missing identity remains unverified on retry.
        if identity and not index:
            try:
                now = network_return.device_state(n)
                # Older journals lack a hardware fingerprint. Do not take a
                # separately connected adapter away from its current profile.
                if now["managed"] == "yes" and now["uuid"] and now["uuid"] != old.get("uuid"):
                    identity = {}
            except (OSError, Problem):
                identity = {}
        if not identity or (index and identity.get("index") != index):
            identity = {"index": index, "hardware": "", "permanent_mac": "", "legacy_unverified": True}
        records[n] = dict(
            identity, uuid=old.get("uuid", ""), managed="yes",
            auto=old.get("auto", "yes"), wifi=old.get("wifi", False),
            taken_for_lan=bool(old.get("managed")),
        )
    return records


def restore():
    """Idempotent fallback also invoked by ExecStopPost after abnormal termination."""
    for f in (REQUEST, HOST, RUN / "leases"):
        f.unlink(missing_ok=True)
    s = get(STATE)
    home_errors = []
    try:
        home_storage.cleanup()
    except (Problem, OSError):
        home_errors.append("Home PC storage cleanup")
    if not s:
        if STATE.exists():
            return home_errors + ["unreadable router restore record"]
        if get(STATUS, {}).get("network_mode") == "bridge":
            return home_errors
        return home_errors + restore_vpn({})
    errors = []
    protected = s.get("vpn_mode") or s.get("vpn")
    if protected and s.get("firewall"):
        try:
            vpn.set_gate(False)
        except Problem:
            pass  # Keep firewall in place until tr-lan is gone.
    for dev, prev in list(s.get("forward", {}).items()):
        try:
            if same_instance(s, dev) and forwarding(dev).exists():
                forwarding(dev).write_text(prev)
            del s["forward"][dev]
        except OSError:
            errors.append("forwarding " + dev)
    if s.get("virtual") and (SYS / VAP).exists():
        ask("iw", "dev", VAP, "del")
        if (SYS / VAP).exists():
            errors.append(VAP)
    if not (SYS / VAP).exists():
        s.pop("virtual", None)
    if s.get("bridge") and owns_bridge(s):
        ask("ip", "link", "delete", BR, "type", "bridge")
        if owns_bridge(s):
            errors.append(BR)
    lan_gone = not owns_bridge(s)
    if lan_gone:
        s.pop("bridge", None)
    pending_vpn = []
    if protected and lan_gone:
        pending_vpn = restore_vpn(s)
        if not pending_vpn:
            s.pop("vpn", None)
    if s.get("profile"):
        ask("nmcli", "-w", "6", "connection", "delete", "uuid", s["profile"], timeout=8)
        try:
            profiles = cmd("nmcli", "-g", "UUID", "connection", "show").splitlines()
        except Problem:
            profiles = [s["profile"]]  # Cannot verify that our temporary profile was removed.
        if s["profile"] in profiles:
            errors.append("uplink")
        else:
            del s["profile"]
    if s.get("firewall") and (not protected or lan_gone):
        ask("nft", "delete", "table", "inet", TABLE)
        try:
            present = router_table_exists()
        except Problem:
            present = True
        if present:
            errors.append("firewall")
        else:
            del s["firewall"]
    # Later attempts must not roll back a forwarding change made by another
    # network service after this pass, or delete a newly allocated resource.
    save(STATE, s)
    # Keep a failed preference restore in its durable record. A stopped local
    # Tailscale daemon must not trap independent direct sessions behind stale
    # bridge state after all of the session's network resources are gone.
    network_errors = []
    if not errors and (
        not pending_vpn or (VPN_JOURNAL.exists() and "VPN policy rules" not in pending_vpn)
    ):
        # Only reconnect after our temporary profile, private bridge, virtual
        # AP and WAN firewall are gone. Keep STATE through verification, so
        # ExecStopPost can safely resume a crash in this window.
        try:
            network_errors = restore_network(
                s["network"] if "network" in s else legacy_network(s)
            )
        except (OSError, Problem) as ex:
            return [*home_errors, *pending_vpn, "network recovery record: " + str(ex)]
        STATE.unlink(missing_ok=True)
    return home_errors + errors + pending_vpn + network_errors


def check():
    if stop:
        raise Problem("Stopped")


def internet(w):
    code = ask(
        "curl",
        "-q",
        "--ipv4",
        "--noproxy",
        "*",
        "--silent",
        "--output",
        "/dev/null",
        "--write-out",
        "%{http_code}",
        "--interface",
        w,
        "--max-time",
        "4",
        "http://connectivitycheck.gstatic.com/generate_204",
        timeout=6,
    )
    if code == "204":
        return "Online"
    if code in ("200", "511") or code.startswith("3"):
        return "Portal?"
    return "Unverified"


def home_internet():
    # A numeric HTTPS endpoint avoids the local resolver. Bind to the tunnel.
    code = ask(
        "curl",
        "-q",
        "--ipv4",
        "--noproxy",
        "*",
        "--silent",
        "--output",
        "/dev/null",
        "--write-out",
        "%{http_code}",
        "--interface",
        "tailscale0",
        "--max-time",
        "4",
        "https://1.1.1.1/cdn-cgi/trace",
        timeout=6,
    )
    return "Internet check passed through home." if code == "200" else "Internet check inconclusive."


def start_child(argv):
    return subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def counters(n):
    return [int(read(SYS / n / "statistics" / (p + "_bytes"), "0") or "0") for p in ("rx", "tx")]


def usb_identity(w):
    # The phy number changes on replug. Match the physical port, driver and USB IDs.
    device = (SYS / w / "device").resolve()
    usb = device if (device / "idVendor").exists() else device.parent
    return (
        str(device),
        (device / "driver").resolve().name,
        read(usb / "idVendor"),
        read(usb / "idProduct"),
    )


class UsbRecovery:
    """Keep the private side alive while a separate USB station re-enumerates."""

    def __init__(self, w, ident, up):
        self.w = w
        self.ident = ident
        self.mac = up.get("mac")
        self.permanent = read(SYS / w / "addr_assign_type") == "0"
        self.ssid = up.get("ssid")
        self.device = usb_identity(w)
        self.index = self.current_index()
        if not self.index:
            raise Problem(f"USB input {w} disappeared during setup. Replug and retry.")
        self.deadline = 0
        self.requested = ""

    def current_index(self):
        return read(SYS / self.w / "ifindex")

    def waiting(self, now):
        if not self.deadline:
            self.deadline = now + 90
            print(
                f"USB input {self.w} lost (ifindex {self.index}). Holding private LAN for 90s.",
                flush=True,
            )
        if now >= self.deadline:
            raise Problem(
                f"USB input {self.w} did not recover in 90s. Replug, refresh hardware and retry."
            )
        return max(1, int(self.deadline - now))

    def poll(self, current, uid, good, session, retries, base, sample):
        w = self.w
        index = self.current_index()
        if index != sample:
            return self.waiting(time.monotonic())
        if not self.deadline and index == self.index:
            return 0
        remaining = self.waiting(time.monotonic())
        if not index or read(forwarding(w)) not in ("0", "1"):
            return remaining
        device = usb_identity(w)
        if self.current_index() != index:
            return remaining
        if device != self.device or (SYS / w / "master").exists():
            raise Problem("USB adapter or port changed. Refresh hardware and check roles.")
        if not self.ident or not self.mac or not self.ssid:
            raise Problem("Cannot verify the original USB connection. Review the input and restart.")
        if (
            self.permanent
            and read(SYS / w / "addr_assign_type") == "0"
            and current.get("mac")
            and current["mac"] != self.mac
        ):
            raise Problem("USB radio changed. Review the input and restart.")
        if not uid and self.requested != index and nmfield(w, "GENERAL.STATE").split(" ")[0] == "30":
            self.requested = index
            print(f"USB input {w} returned (ifindex {index}). Requesting original profile.", flush=True)
            ask("nmcli", "-w", "0", "connection", "up", "uuid", self.ident, "ifname", w)
            return remaining
        if not good or uid != self.ident or not current.get("ssid") or not current.get("mac"):
            return remaining
        if current["ssid"] != self.ssid or current["mac"] != self.mac:
            raise Problem("USB radio or upstream network changed. Review the input and restart.")
        if current["mode"] != "managed" or not current["carrier"]:
            return remaining
        routes = json.loads(cmd("ip", "-j", "-4", "route", "show", "table", "main"))
        private = ipaddress.ip_network(base + ".0/24")
        for item in routes:
            dest = item.get("dst", "default")
            if (
                item.get("dev") == w
                and dest != "default"
                and private.overlaps(ipaddress.ip_network(dest, strict=False))
            ):
                raise Problem("USB network overlaps the private LAN. Restart to choose a new subnet.")
        prev = read(forwarding(w))
        if prev not in ("0", "1") or index != self.current_index():
            return remaining
        if not same_instance(session.s, w):
            if not session.home_vpn:
                session.s["forward"][w] = prev
            session.record(indices={**session.s.get("indices", {}), w: index})
            retries.discard(w)
        if not session.home_vpn and prev == "0":
            try:
                forwarding(w).write_text("1")
            except OSError:
                if index != self.current_index():
                    return remaining
                raise Problem(f"Unable to enable forwarding on the returned {w}.")
        if (not session.home_vpn and read(forwarding(w)) != "1") or index != self.current_index():
            return remaining
        session.refresh_dns(w, base)
        if index != self.current_index():
            return remaining
        cmd("nft", "-f", "-", data=usb_guard(w, index, replace=True))
        self.index = index
        self.deadline = 0
        self.requested = ""
        print(f"Restored USB input {w} (ifindex {index}) on the original network.", flush=True)
        return 0


class Session:
    def __init__(self):
        self.radios = {}
        self.kids = []
        self.s = {"network": {}, "forward": {}}
        self.baselines = {}
        self.affected_wan = ""
        self.usb = None
        self.home_vpn = False
        self.ad_block = False
        self.policy_error = ""
        self.files = share_service.FileShare(self.set_file_gate, self.verify_home_peer, self.set_home_guard)

    def verify_home_peer(self, c, address):
        journal = self.s.get("vpn") or {}
        index = self.s.get("indices", {}).get(vpn.TUN, "")
        if (not self.home_vpn or self.policy_error or not c.get("vpn") or not index.isdecimal()
                or read(SYS / vpn.TUN / "ifindex") != index or read(forwarding(vpn.TUN)) != "1"
                or not vpn.underlay(c["wan"])):
            raise Problem("Home VPN is unavailable. Check the exit node and retry.")
        state = vpn.ts_status()
        peer = vpn.peer_for(state, address)
        self_id = (state.get("Self") or {}).get("ID")
        expected = (journal.get("selected") or {}).get("ExitNodeID")
        base = self.files.gateway.rsplit(".", 1)[0]
        if (not expected or not self_id or self_id != journal.get("self_id")
                or not vpn.expected_exit(state, c.get("exit_node"), expected)
                or not peer.get("ID") or not peer.get("Online") or peer.get("Expired")
                or vpn.route_dev(address) != vpn.TUN
                or vpn.route_dev("1.1.1.1", "from", base + ".20", "iif", BR) != vpn.TUN
                or vpn.route_dev(base + ".20", "from", "1.1.1.1", "iif", vpn.TUN) != BR):
            raise Problem("Home PC or Home VPN is offline. Check Tailscale and retry.")
        return int(index), self_id, peer["ID"]

    def set_home_guard(self, relay, enabled):
        chain = f"inet {TABLE} home_file_egress"
        batch = f"flush chain {chain}\n"
        if enabled:
            selector = f"meta mark {relay.mark} ip daddr {relay.peer} tcp dport 445"
            batch += (f'add rule {chain} {selector} oifname "{vpn.TUN}" meta oif {relay.index} accept\n'
                      f"add rule {chain} {selector} drop\n")
        cmd("nft", "-f", "-", data=batch)

    def set_file_gate(self, port):
        name = f"inet {TABLE} file_ports"
        batch = f"flush set {name}\n"
        if port is not None:
            batch += f"add element {name} {{ {valid_share_port(port)} }}\n"
        try:
            cmd("nft", "-f", "-", data=batch)
        except Problem as exc:
            if port is None:
                raise FatalPolicyError("Cannot close the file sharing firewall. Stopping the session.") from exc
            raise Problem("Cannot enable the private file sharing firewall.") from exc

    def record(self, **kw):
        self.s.update(kw)
        if "vpn" in kw:
            save(VPN_JOURNAL, kw["vpn"], durable=True)
        save(STATE, self.s)

    def uplink_ready(self, wan):
        return vpn.underlay(wan) if self.home_vpn else route(wan)

    def current_dns(self, w, base, home_vpn, ad_block):
        servers = "" if home_vpn or ad_block else nmfield(w, "IP4.DNS")
        return dns_args(w, base, servers, home_vpn=home_vpn, ad_block=ad_block)

    def replace_dns(self, args):
        if args == self.dns:
            return
        old = self.kids[-1]
        try:
            old.terminate()
            old.wait(timeout=3)
            new = start_child(args)
            self.kids[-1] = new
            time.sleep(0.35)
            if new.poll() is not None:
                raise FatalPolicyError("Private DHCP could not restart. Check the address and port.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FatalPolicyError("Private DHCP did not restart safely. Restart sharing.") from exc
        self.dns = args

    def enable_forwarding(self, name):
        path = forwarding(name)
        old = read(path)
        if old not in ("0", "1"):
            raise Problem(f"IPv4 forwarding unavailable on {name}.")
        if name not in self.s["forward"] or not same_instance(self.s, name):
            self.s["forward"][name] = old
            index = read(SYS / name / "ifindex")
            if index:
                self.s.setdefault("indices", {})[name] = index
            self.record()
        if old != "1":
            try:
                path.write_text("1")
            except OSError:
                raise Problem(f"Could not enable IPv4 forwarding on {name}.") from None
            if read(path) != "1":
                raise Problem(f"Failed to enable IPv4 forwarding on {name}.")

    def release_forwarding(self, name):
        if name not in self.s["forward"]:
            return
        path = forwarding(name)
        if same_instance(self.s, name) and path.exists():
            try:
                path.write_text(self.s["forward"][name])
            except OSError:
                raise Problem(f"Could not restore forwarding on {name}.") from None
        del self.s["forward"][name]
        self.record()

    def release_exit(self):
        errors = restore_vpn(self.s)
        if errors:
            raise Problem("Could not restore " + ", ".join(errors) + ".")
        self.s.pop("vpn", None)
        self.record()

    def tunnel_online(self, c, base, uplink_ready):
        journal = self.s.get("vpn")
        if self.policy_error or not uplink_ready or not journal:
            vpn.set_gate(False)
            return False
        tunnel_index = SYS / vpn.TUN / "ifindex"
        index = read(tunnel_index)
        previous = self.s.get("indices", {}).get(vpn.TUN)
        if not index or not index.isdecimal():
            vpn.set_gate(False)
            return False
        if index != previous:
            vpn.set_gate(False)
            if not vpn.replacement_ready(c["exit_node"], base, journal, index):
                return False
            # Pin the old proc entry before the last index check. If this tun
            # vanishes during the write, the fd cannot point at its successor.
            try:
                with forwarding(vpn.TUN).open("r+") as f:
                    prior = f.read().strip()
                    if read(tunnel_index) != index or prior not in ("0", "1"):
                        return False
                    self.s["forward"][vpn.TUN] = prior
                    self.s.setdefault("indices", {})[vpn.TUN] = index
                    self.record()
                    if prior == "0":
                        f.seek(0)
                        f.write("1")
            except OSError:
                return False
        if read(tunnel_index) != index or read(forwarding(vpn.TUN)) != "1":
            vpn.set_gate(False)
            return False
        return vpn.connected(c["exit_node"], base, journal["selected"]["ExitNodeID"], index)

    def apply_policy(self, c, w, base, desired):
        """Apply a validated four-field policy during a running session."""
        home, filtered, addr = desired["vpn"], desired["ad_block"], desired["exit_node"]
        retry_route = self.policy_error and desired == live_control.policy(c)
        change_route = home != self.home_vpn or (home and (retry_route or addr != c.get("exit_node")))
        change_dns = home != self.home_vpn or filtered != self.ad_block
        if not change_route and not change_dns:
            c.update(desired)
            return "Connection options applied."
        if (
            change_route
            and self.usb
            and (self.usb.deadline or self.usb.current_index() != self.usb.index)
        ):
            raise Problem("USB input is recovering. Retry the routing change when it reconnects.")
        index = self.usb.index if self.usb else None
        prior_dns = self.dns
        dns = self.current_dns(w, base, home, filtered)
        if dns != prior_dns:
            cmd(*dns, "--test")

        if not change_route:
            if not home:
                replace_policy(w, base, home_vpn=False, ad_block=filtered, usb_index=index,
                               file_share=self.files.published_port)
            self.replace_dns(dns)
            self.ad_block = filtered
            c.update(desired)
        elif home:
            # Resolve prerequisites before closing the old path. A second active
            # exit-node selection needs its original preferences restored first.
            if read(forwarding(vpn.TUN)) not in ("0", "1") or not vpn.underlay(w):
                raise Problem(
                    "Check the selected input and Tailscale interface before enabling Home VPN."
                )
            if self.home_vpn:
                vpn.target(addr)
                plan = None
            else:
                if VPN_JOURNAL.exists():
                    raise Problem("Previous Home VPN restore is pending. Check Tailscale and retry.")
                plan = vpn.prepare(addr, base)
            # Prevent outstanding/queued queries from the old gateway DNS proxy
            # crossing the physical uplink during its shutdown.
            if self.files.home.relay is not None:
                self.files.pause("Home VPN route changed. Reapply file sharing when the VPN is ready.")
            pause_dns = "--port=0" not in prior_dns
            self.record(vpn_mode=True)
            try:
                replace_policy(
                    w, base, home_vpn=True, ad_block=filtered, usb_index=index, pause_host_dns=pause_dns,
                    file_share=self.files.published_port,
                )
            except Problem:
                self.record(vpn_mode=self.home_vpn)
                raise
            self.policy_error = "Home VPN configuration incomplete."
            self.home_vpn, self.ad_block = True, filtered
            c.update(desired)
            self.replace_dns(dns)
            try:
                if pause_dns:
                    cmd(
                        "nft",
                        "-f",
                        "-",
                        data=f"flush chain inet {TABLE} dns_transition\ndelete chain inet {TABLE} dns_transition\n",
                    )
                self.release_forwarding(w)
                if plan is None:
                    self.release_exit()
                    plan = vpn.prepare(addr, base)
                vpn.activate(plan, self.record)
                self.enable_forwarding(vpn.TUN)
            except Problem as exc:
                self.policy_error = str(exc)
                raise Problem("VPN blocked. " + str(exc)) from None
            self.policy_error = ""
        else:
            # Direct forwarding is the last operation, after restoration of the
            # old host policy, direct route validation and DHCP service setup.
            if self.files.home.relay is not None:
                self.files.pause("Home VPN is turning off. Reapply file sharing when the VPN is ready.")
            vpn.set_gate(False)
            self.policy_error = "Changing the internet route."
            try:
                self.release_exit()
                for _ in range(12):
                    if route(w):
                        break
                    time.sleep(0.25)
                else:
                    raise Problem("The selected input has no direct default route. Check other VPNs.")
                self.release_forwarding(vpn.TUN)
                self.enable_forwarding(w)
                # Returning from a home exit may update the host resolver.
                dns = self.current_dns(w, base, False, filtered)
                self.replace_dns(dns)
                if self.usb and self.usb.current_index() != index:
                    raise Problem("USB input changed. Reconnect the adapter and retry.")
                replace_policy(w, base, home_vpn=False, ad_block=filtered, usb_index=index,
                               file_share=self.files.published_port)
            except Problem as exc:
                # An unsuccessful return to Direct still advertises the previous
                # protected DNS policy while the VPN gate remains closed.
                self.replace_dns(prior_dns)
                self.policy_error = str(exc)
                raise Problem("Client internet paused. " + str(exc)) from None
            self.home_vpn, self.ad_block = False, filtered
            self.policy_error = ""
            self.record(vpn_mode=False)
            c.update(desired)
        if self.dns != prior_dns:
            return "Applied. Reconnect or renew DHCP on clients to use the new DNS servers."
        return "Connection options applied."

    def refresh_dns(self, w, base):
        if self.ad_block or self.home_vpn:
            return
        # Reuse the DHCP server and leases unless the upstream DNS list changed.
        servers = nmfield(w, "IP4.DNS")
        if not servers:
            return
        updated = dns_args(w, base, servers)
        if updated == self.dns or "--no-resolv" not in updated:
            return
        self.replace_dns(updated)
        print("Updated DNS servers after USB recovery.", flush=True)

    def take(self, n, wifi, lan):
        if (SYS / n / "master").exists():
            raise Problem(n + " is already in another bridge or bond.")
        if nmfield(n, "GENERAL.NM-MANAGED") != "yes":
            raise Problem(n + " is unmanaged. Enable NetworkManager for it first.")
        if wifi and link(n)["mode"] not in ("managed", ""):
            raise Problem(n + " is busy. Stop other hotspot or monitor apps.")
        if not network_return.same_adapter(self.baselines[n], network_return.network_identity(n)):
            raise Problem(n + " changed during setup. Rescan and retry.")
        self.track_wan()
        self.s["network"][n] = dict(self.baselines[n], taken_for_lan=lan)
        self.record()
        if lan:
            if active(n):
                cmd("nmcli", "-w", "8", "device", "disconnect", n, timeout=10)
            detach(n)
            cmd("ip", "link", "set", n, "down")
            cmd("ip", "-4", "addr", "flush", "dev", n, "scope", "global")
        check()

    def track_wan(self):
        n = self.affected_wan
        if n and n not in self.s["network"]:
            self.s["network"][n] = dict(self.baselines[n], taken_for_lan=False)

    def wan(self, c, d):
        w = c["wan"]
        wifi = d[w]["wifi"]
        old = link(w, wifi)
        if wifi and c["join"] == "current":
            if not old["ip"] or old["mode"] != "managed" or not old["ssid"]:
                raise Problem("No Wi-Fi connection on " + w + ". Choose Network > Scan & join.")
        elif not wifi and not d[w]["carrier"]:
            raise Problem("Connect a live Ethernet cable to the WAN port first.")
        elif wifi or not old["ip"]:
            self.take(w, wifi, False)
            uid = str(uuid.uuid4())
            self.record(profile=uid)
            new_profile(c, uid, wifi)
            try:
                cmd("nmcli", "-w", "32", "connection", "up", "uuid", uid, "ifname", w, timeout=36)
            except Problem:
                raise Problem("Join failed. Check the signal, password and DHCP, then retry.")
            c["password"] = ""
        check()
        up = link(w, wifi)
        if not up["ip"] or not self.uplink_ready(w):
            raise Problem(
                "Selected input is not the default IPv4 route. Disconnect competing links or VPN."
            )
        if wifi and c["ap"] and up["ssid"] == c["ssid"]:
            raise Problem("Use a different private SSID.")
        return up

    def setup(self, c):
        bridge_mode = c.get("network_mode", "router") == "bridge"
        if bridge_mode:
            c = dict(c, vpn=False, ad_block=False, check=False, exit_node="", share_mode="off", share_folder={})
        status("Starting", "Checking ports and radio capabilities", network_mode=c.get("network_mode", "router"))
        d = probe()
        self.radios = {n: {"wifi": True, "kind": dev["kind"]} for n, dev in d.items() if dev["wifi"]}
        validate(c, d)
        self.home_vpn = c.get("vpn", False)
        self.ad_block = c.get("ad_block", False)
        w, a, e = c["wan"], c["ap"], c["wire"]
        if (SYS / BR).exists() or (SYS / VAP).exists() or ask("nft", "list", "table", "inet", TABLE):
            raise Problem("Router resources already in use. Check other sessions.")
        if any(
            d[n].get("identity", d[n]["mac"]) != v for n, v in c.get("identities", {}).items() if n in d
        ):
            raise Problem("Adapter changed. Refresh hardware and check roles.")
        if e and link(e, False)["ip"]:
            raise Problem(
                "Ethernet has a network address. Disconnect it from the upstream network first."
            )
        if d[w]["wifi"] and c["join"] == "current" and not link(w)["ip"]:
            raise Problem("No Wi-Fi on " + w + ". Select Network, then Scan & join.")
        if not d[w]["wifi"] and not d[w]["carrier"]:
            raise Problem("Plug in the Ethernet input first.")
        if (SYS / w / "master").exists():
            raise Problem("Internet port is already attached to a bridge or bond.")
        # Snapshot every candidate before detaching even the first LAN port.
        # An opening record may precede a subsequent scan, join or NM handoff.
        # Record only ports we affect. Rereading when a second UI opens would
        # replace the user's baseline with our own private AP or uplink.
        selected = {n: d[n] for n in (w, a, e) if n}
        opening = c.get("opening_network")
        sources = network_return.capture(selected)
        if isinstance(opening, dict):
            sources.update({n: opening[n] for n in selected if n in opening})
        self.baselines = {n: network_return.baseline(n, sources, row) for n, row in selected.items()}
        if bridge_mode:
            return self.setup_bridge(c, d)
        if self.baselines[w].get("uuid") or w == a:
            self.affected_wan = w
        if a and a != w:
            self.take(a, True, True)
        if e:
            self.take(e, False, True)
        status("Starting", "Connecting to the internet input")
        self.track_wan()
        self.record(firewall=True, vpn_mode=self.home_vpn)
        cmd("nft", "-f", "-", data=guard(w))
        up = self.wan(c, d)
        ident = active(w)
        if d[w]["kind"] == "USB" and d[w]["wifi"] and a != w:
            self.usb = UsbRecovery(w, ident, up)
            self.record(indices={w: self.usb.index})
        base = subnet(json.loads(cmd("ip", "-j", "-4", "route", "show", "table", "main")))
        dns = self.current_dns(w, base, self.home_vpn, self.ad_block)
        firewall = policy_rules(
            w,
            base,
            home_vpn=self.home_vpn,
            ad_block=self.ad_block,
            usb_index=self.usb.index if self.usb else None,
        )
        check()
        status("Starting", "Setting up private addressing and firewall")
        cmd("nft", "-f", "-", data=firewall)
        self.create_bridge()
        cmd("ip", "addr", "add", base + ".1/24", "dev", BR)
        cmd("ip", "link", "set", BR, "up")
        if self.home_vpn:
            status("Starting", "Connecting to the home exit node")
            vpn.connect(c["exit_node"], base, self.record)
        if e:
            cmd("ip", "link", "set", e, "master", BR)
            cmd("ip", "link", "set", e, "up")
        ch = 0
        if a:
            status("Starting", "Starting the private Wi-Fi hotspot")
            ch = ap_channel(c, d, up)
            if a == w:
                self.record(virtual=True)
                cmd("iw", "dev", w, "interface", "add", VAP, "type", "__ap")
                a = VAP
                time.sleep(0.6)
                detach(a)
                cmd("ip", "link", "set", a, "down")
                if read(SYS / a / "address") == read(SYS / w / "address"):
                    mac = bytearray.fromhex(read(SYS / w / "address").replace(":", ""))
                    mac[0] |= 2
                    mac[5] ^= 0x40
                    cmd("ip", "link", "set", a, "address", mac.hex(":"))
            self.start_ap(c, a, ch)
        check()
        if self.usb and not same_instance(self.s, w):
            raise Problem(f"USB input {w} dropped during setup. Replug and retry.")
        if not self.uplink_ready(w):
            raise Problem("Uplink lost during setup. Try two radios or a wired connection.")
        for n in [BR, "tailscale0" if self.home_vpn else w]:
            self.enable_forwarding(n)
        self.dns = dns
        self.kids.append(start_child(dns))
        time.sleep(0.6)
        self.files.gateway = base + ".1"
        if c.get("share_mode", "off") != "off":
            try:
                self.files.configure(c, share_service.desired_options(c, share_service.options(c)))
            except Problem as exc:
                # Removable storage or a busy port must not interrupt routing.
                self.files.error = str(exc)
        self.monitor(c, w, a, e, base, ch, ident, d[w]["wifi"], up)

    def create_bridge(self):
        tag = []
        if self.s.get("network_mode") == "bridge":
            # Journal a random local MAC first and assign it in the same create
            # as the bridge. An EEXIST race or later same-name replacement must
            # never make our stop hook delete somebody else's device.
            address = bytearray(os.urandom(6))
            address[0] = (address[0] | 2) & 0xfe
            owner = address.hex(":")
            self.record(bridge=True, bridge_mac=owner)
            tag = ["address", owner]
        else:
            self.record(bridge=True)
        cmd("ip", "link", "add", "name", BR, *tag, "type", "bridge", "stp_state", "0", "forward_delay", "0")
        if tag:
            if not owns_bridge(self.s):
                raise Problem("Cannot verify ownership of the Ethernet bridge.")
            self.record(indices={BR: read(SYS / BR / "ifindex")})
        detach(BR)
        if not tag:
            cmd("ip", "link", "set", "dev", BR, "address",
                "02:54:72:" + ":".join(f"{b:02x}" for b in os.urandom(3)))
        v6 = Path("/proc/sys/net/ipv6/conf") / BR / "disable_ipv6"
        if v6.exists():
            # Disables the host IP stack on this interface, not bridged IPv6 frames.
            v6.write_text("1")

    def start_ap(self, c, a, ch):
        HOST.write_text(host_config(a, ch, c["ssid"], c["key"]))
        proc = start_child(["hostapd", str(HOST)])
        self.kids.append(proc)
        for _ in range(36):
            check()
            if proc.poll() is not None:
                raise Problem("AP rejected by driver. Check channel, country or use a separate radio.")
            if ("state=ENABLED" in ask("hostapd_cli", "-p", str(RUN / "ctrl"), "-i", a, "status")
                    and (SYS / a / "master").resolve().name == BR):
                return
            time.sleep(0.3)
        raise Problem("Hotspot timed out. Try 2.4 GHz or separate radios.")

    def setup_bridge(self, c, d):
        w, a = c["wan"], c["ap"]
        ch = ap_channel(c, d, {"channel": 0})
        self.s["network_mode"] = "bridge"
        status("Starting", "Connecting hotspot to Ethernet", network_mode="bridge")
        self.take(a, True, True)
        self.take(w, False, True)
        self.create_bridge()
        # No upstream connection is exposed until both ports have been
        # released by NM and the authenticated AP is ready on the new bridge.
        cmd("ip", "link", "set", BR, "up")
        self.start_ap(c, a, ch)
        check()
        verify_unnumbered_bridge(self.s)
        if ((SYS / a / "master").resolve().name != BR or (SYS / w / "master").exists()
                or any(not network_return.same_adapter(self.baselines[p], network_return.network_identity(p))
                       for p in (w, a))):
            raise Problem("Bridge ports changed during setup. Rescan and retry.")
        cmd("ip", "link", "set", w, "master", BR)
        cmd("ip", "link", "set", w, "up")
        return self.monitor_bridge(c, w, a, ch)

    def monitor_bridge(self, c, w, a, ch):
        control = live_control.SessionControl(RUN, HOME / "hotspot.json")
        started = then = time.monotonic()
        last = counters(w)
        while not stop:
            verify_unnumbered_bridge(self.s)
            if any(p.poll() is not None for p in self.kids):
                raise Problem("Bridged hotspot stopped. Check the Wi-Fi adapter.")
            for port in (a, w):
                if ((SYS / port / "master").resolve().name != BR
                        or not network_return.same_adapter(self.baselines[port], network_return.network_identity(port))):
                    raise Problem("Bridge port changed. Reconnect and start sharing again.")
            control.poll(c, None)  # SessionControl rejects policy changes in transparent mode.
            now = time.monotonic()
            total = counters(w)
            speed = [max(0, round((n - m) * 8 / max(0.1, now - then) / 1e6, 2))
                     for m, n in zip(last, total)]
            last, then = total, now
            cable = read(SYS / w / "carrier") == "1"
            status("Running", "Bridged" if cable else "No Ethernet",
                   network_mode="bridge", **control.status_fields(c), vpn=False, ad_block=False,
                   wan=w, ap=a, wire="", waninfo={"name": w, "ip": "", "carrier": cable},
                   channel=ch, ssid=c["ssid"], gateway="", upstream="", cable=cable,
                   clients=clients(a, "", bridged=True), speed=speed, uptime=int(now - started),
                   wifi=False, source=a, radios=self.radios, driver=read(SYS / w / "operstate"))
            for _ in range(12):
                if stop:
                    break
                time.sleep(0.2)

    def monitor(self, c, w, a, e, base, ch, ident, wifi, up):
        verdict = "Checking" if c["check"] else "Not tested"
        last = counters(w)
        t = then = time.monotonic()
        nextcheck = lost = 0
        forwarding_retries = set()
        probe_result = ""
        control = live_control.SessionControl(RUN, HOME / "hotspot.json", self.files)
        while not stop:
            if any(p.poll() is not None for p in self.kids):
                raise Problem("Hotspot or DHCP server stopped. Check driver and port 53 conflicts.")
            if (not self.usb and not (SYS / w).exists()) or any(
                n and not (SYS / n).exists() for n in [a, e]
            ):
                raise Problem("Adapter removed. Reconnect it and start again.")
            if a and (SYS / a / "master").resolve().name != BR:
                raise Problem("Wi-Fi left the private bridge.")
            if e and (SYS / e / "master").resolve().name != BR:
                raise Problem("Ethernet left the private bridge.")
            if not ask("nft", "list", "chain", "inet", TABLE, "transit") or (
                self.usb and not ask("nft", "list", "chain", "inet", TABLE, "usb_guard")
            ):
                raise Problem("Router firewall unavailable. Sharing stopped.")
            old_options = (c.get("vpn", False), c.get("exit_node", ""), c["check"])
            self.files.check()
            control.poll(
                c,
                lambda desired: self.apply_policy(c, w, base, desired),
                is_blocked=lambda: bool(self.policy_error),
            )
            if old_options != (c.get("vpn", False), c.get("exit_node", ""), c["check"]):
                nextcheck = lost = 0
                probe_result = ""
                forwarding_retries.clear()
                verdict = "Checking" if c["check"] else "Not tested"
            before = self.usb.current_index() if self.usb else None
            current = link(w, wifi) if before != "" else {}
            uid = active(w) if current else ""
            good = bool(current.get("ip") and self.uplink_ready(w) and (not ident or uid == ident))
            if self.usb and before != self.usb.current_index():
                current, uid, good = {}, "", False
            if (uid and uid != ident) or (
                wifi and current.get("ssid") and up["ssid"] != current["ssid"]
            ):
                raise Problem("Upstream network changed. Confirm it before sharing again.")
            recovering = 0
            if self.usb:
                was_lost = bool(self.usb.deadline) or before != self.usb.index
                recovering = self.usb.poll(current, uid, good, self, forwarding_retries, base, before)
                if was_lost and not recovering:
                    verdict = "Checking" if c["check"] else "Not tested"
                    nextcheck = 0
                    last = counters(w)
            if not recovering:
                try:
                    ports = (BR,) if self.home_vpn else (BR, w)
                    recover_forwarding(ports, forwarding_retries, good)
                except Problem:
                    # USB removal can race a successful link query and erase its sysctl.
                    if not self.usb or (
                        self.usb.current_index() == self.usb.index and read(forwarding(w)) in ("0", "1")
                    ):
                        raise
                    recovering = self.usb.waiting(time.monotonic())
            if recovering:
                good = False
                lost = nextcheck = 0
                verdict = "Rejoining" if current and read(forwarding(w)) else "USB lost"
                if verdict == "USB lost":
                    current = {}
            elif not good:
                lost = lost or time.monotonic()
                if time.monotonic() - lost > 12:
                    raise Problem("Uplink lost. Reconnect and restart sharing.")
                verdict = "No route"
                nextcheck = 0
            else:
                lost = 0
                if verdict == "No route":
                    verdict = "Checking" if c["check"] else "Not tested"
            now = time.monotonic()
            vpn_info = {}
            if self.home_vpn:
                usable = self.tunnel_online(c, base, good and not recovering)
                if not usable and self.files.home.relay is not None:
                    self.files.pause("Home VPN disconnected. Reapply file sharing after it reconnects.")
                if usable and c["check"] and now >= nextcheck:
                    probe_result = home_internet()
                    nextcheck = now + 60
                if not usable:
                    nextcheck = 0
                    probe_result = ""
                vpn_info = {
                    "vpn": True,
                    "exit_node": c["exit_node"],
                    "vpn_state": "connected" if usable else "blocked",
                    "vpn_detail": ("Home exit node selected. " + probe_result).strip()
                    if usable
                    else (
                        self.policy_error
                        or "Client internet paused. Check the home PC, uplink and Tailscale."
                    ),
                }
                if not recovering:
                    verdict = "Home VPN" if usable else "VPN blocked"
            total = counters(w) if not recovering else [0, 0]
            speed = [
                max(0, round((n - m) * 8 / max(0.1, now - then) / 1e6, 2)) for m, n in zip(last, total)
            ]
            last, then = total, now
            status(
                "Running",
                verdict,
                **vpn_info,
                **control.status_fields(c),
                ad_block=self.ad_block,
                recovering=recovering,
                wan=w,
                ap=a,
                wire=e,
                waninfo=current,
                channel=ch,
                ssid=c["ssid"] if a else "",
                gateway=base + ".1",
                cable=bool(e and read(SYS / e / "carrier") == "1"),
                clients=clients(a, e),
                speed=speed,
                uptime=int(now - t),
                wifi=wifi,
                source=c["ap"],
                radios=self.radios,
                upstream=nmfield(w, "IP4.GATEWAY") if not recovering else "",
                driver=read(SYS / w / "operstate"),
            )
            if not self.home_vpn and good and c["check"] and now >= nextcheck:
                verdict = internet(w)
                nextcheck = now + (60 if verdict == "Online" else 16)
            for _ in range(12):
                if stop:
                    break
                time.sleep(0.2)

    def close(self):
        try:
            self.files.stop_serving()
        except (OSError, Problem):
            pass  # restore() retries and reports any remaining owned mount.
        try:
            for p in self.kids:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait()
            return restore()
        finally:
            self.files.close(teardown=True)


def terminate(*_):
    global stop
    stop = True


def terminal(errors, err="", **info):
    """An empty service cgroup does not prove the opening connection is back."""
    pending = pending_path().exists()
    pending_vpn = VPN_JOURNAL.exists() and info.get("network_mode") != "bridge"
    if errors or STATE.exists() or pending_vpn or pending:
        pending_only = pending and not STATE.exists() and not pending_vpn
        if pending and not errors:
            try:
                errors = restore_network({})
            except Problem as ex:
                errors = [str(ex)]
        message = "; ".join(errors) or "Check the previous network and try again."
        status("Restore pending" if pending_only else "Error", message,
               restore_complete=False, network_pending=pending, **info)
    else:
        status("Error" if err else "Idle", err, restore_complete=True, network_pending=False, **info)


def main():
    os.umask(0o077)
    RUN.mkdir(mode=0o700, parents=True, exist_ok=True)
    # systemd serializes ExecStart/ExecStopPost; the display can independently
    # request a retry. Hold the same lock until all network mutations are done.
    with ExitStack() as lock:
        try:
            manual = "--retry-network" in sys.argv or "--keep-current-network" in sys.argv
            lock.enter_context(live_control._lock(RUN / "service.lock", wait=not manual))
        except Problem:
            sys.exit("Router is busy. Wait for sharing to stop before retrying network return.")
        run_service()


def run_service():
    if "--retry-network" in sys.argv or "--keep-current-network" in sys.argv:
        # A still-running service from an older package has no service.lock.
        # Its own ExecStopPost handles recovery once systemd stops it.
        if get(STATUS, {}).get("phase") in ("Starting", "Running", "Stopping"):
            sys.exit("Stop the router before retrying network return.")
        if "--keep-current-network" in sys.argv:
            try:
                keep_current_network()
            except (Problem, OSError) as ex:
                sys.exit(str(ex))
            return
        if STATE.exists():
            errors = restore()
        else:
            if not pending_path().exists() and not VPN_JOURNAL.exists():
                return
            try:
                errors = restore_network({}, retry=True)
            except (Problem, OSError) as ex:
                errors = ["Network return: " + str(ex)]
            if VPN_JOURNAL.exists():
                errors += restore_vpn({})
        terminal(errors)
        return
    if "--restore-vpn" in sys.argv:
        if not STATE.exists() and restore_vpn({}):
            sys.exit(
                "Previous Tailscale settings could not be restored. Check tailscaled and rerun recovery."
            )
        return
    if "--restore" in sys.argv:
        stale = STATE.exists()
        prior = get(STATUS, {})
        problems = restore()
        if problems or stale or prior.get("phase") in ("Starting", "Running", "Stopping"):
            # A graceful stop can be interrupted by systemd's stop deadline.
            # ExecStopPost completes the same journal and reports its actual result.
            err = prior.get("session_error", "") if prior.get("phase") == "Stopping" else (
                "Service interrupted. Check the router before restarting."
            )
            terminal(problems, err, network_mode=prior.get("network_mode", "router"))
        return
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    c = get(REQUEST)
    if not isinstance(c, dict) or not c:
        terminal([], "Start from the Travel Router app.")
        REQUEST.unlink(missing_ok=True)
        return
    # The UI can close or reopen immediately after systemctl start returns.
    # Publish ownership before acknowledging its request by removing the file.
    mode = c.get("network_mode", "router")
    status("Starting", "Preparing the router session", network_mode=mode)
    REQUEST.unlink(missing_ok=True)
    if STATE.exists():
        errors = restore()
        if STATE.exists():
            terminal(errors)
            return
    if c.get("network_mode") != "bridge" and VPN_JOURNAL.exists() and restore_vpn({}) and c.get("vpn"):
        terminal(["VPN recovery pending. Start Tailscale, then retry."])
        return
    session = Session()
    err = ""
    try:
        session.setup(c)
    except (Problem, FatalPolicyError) as ex:
        err = str(ex)
        print("Router stopped:", err, flush=True)
    except Exception as ex:  # noqa: BLE001 - redact exception data at the privileged service boundary
        err = f"Setup failed ({type(ex).__name__}). Check dependencies and hardware."
    finally:
        status("Stopping", "Restoring previous connections", session_error="" if stop else err, network_mode=mode)
        errors = session.close()
        terminal(errors, "" if stop else err, radios=session.radios, source=c.get("ap", ""), network_mode=mode)


if __name__ == "__main__":
    main()
