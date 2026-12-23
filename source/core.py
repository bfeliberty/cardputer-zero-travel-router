"""Network discovery, validation and read-only link telemetry."""

import ipaddress
import json
import os
import re
import subprocess
import time
from pathlib import Path

VERSION = "1.3.4"
DEBIAN_VERSION = VERSION + "-2"
DEFAULT_SHARE_PORT = 8080
RUN = Path("/run/travelrouter")
HOME = Path("/var/lib/travelrouter")
SYS = Path("/sys/class/net")
BR = "tr-lan"
VAP = "tr-ap"
UNIT = "travelrouter.service"
TABLE = "bf_travelrouter"
IFACE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}")
MAC = re.compile(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
TAILSCALE_IPV4 = ipaddress.IPv4Network("100.64.0.0/10")


class Problem(Exception):
    pass


def read(file, default=""):
    try:
        return file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return default


def get(file, default=None):
    try:
        return json.loads(read(file))
    except (TypeError, ValueError):
        return default


def sync_directory(directory):
    """Commit a completed rename or unlink to the containing Linux directory."""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(file, obj, *, durable=False):
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = file.with_suffix(".part")
    with tmp.open("w", encoding="utf-8") as h:
        os.chmod(tmp, 0o600)
        json.dump(obj, h)
        if durable:
            h.flush()
            os.fsync(h.fileno())
    tmp.replace(file)
    if durable:
        sync_directory(file.parent)


def cmd(*args, timeout=6, strict=True, data=None):
    try:
        r = subprocess.run(
            args,
            check=False,
            input=data,
            text=True,
            encoding="utf8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            env={**os.environ, "LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        )
    except (OSError, subprocess.TimeoutExpired):
        if strict:
            raise Problem(f"{args[0]} missing or timed out")
        return ""
    if r.returncode:
        if strict:
            raise Problem(args[0] + ": " + (r.stderr.strip() or "request failed")[:155])
        return ""
    return r.stdout.rstrip("\r\n")


def ask(*args, **kw):
    return cmd(*args, strict=False, **kw)


def nmfield(dev, field):
    return ask("nmcli", "-g", field, "device", "show", dev).strip()


def active(dev):
    v = nmfield(dev, "GENERAL.CON-UUID")
    return v if re.fullmatch(r"[0-9a-fA-F-]{36}", v) else ""


def capture(pattern, s, fallback=""):
    m = re.search(pattern, s, re.MULTILINE)
    return m.group(1) if m else fallback


def channels(raw):
    out = {}
    for line in raw.splitlines():
        m = re.search(r"\*\s+(\d+)(?:\.0+)? MHz \[(\d+)\]", line)
        if not m or any(k in line.lower() for k in ("disabled", "no ir", "radar", "passive scan")):
            continue
        if 2400 < int(m[1]) < 5900:
            out[int(m[2])] = int(m[1])
    return out


def concurrent(raw):
    # Must be a single combination, not independent entries.
    section = raw.partition("valid interface combinations:")[2]
    for block in re.split(r"\n\s*\*\s*#(?=\{)", section)[1:]:
        block = block.split("total <=")[0]
        groups = [
            ({s.strip() for s in g.split(",")}, int(n))
            for g, n in re.findall(r"\{([^}]+)\}\s*<=\s*(\d+)", "#" + block)
        ]
        if any(
            "managed" in a and "AP" in b and (i != j or m >= 2) and min(m, n) >= 1
            for i, (a, m) in enumerate(groups)
            for j, (b, n) in enumerate(groups)
        ):
            return True
    return False


def wifi_kind(device):
    """Identify a radio by its hardware bus, independent of its interface name."""
    physical = device.resolve()
    if any(re.fullmatch(r"usb[0-9]+", part) for part in physical.parts):
        return "USB"
    subsystem = (physical / "subsystem").resolve().name
    if subsystem == "usb":
        return "USB"
    if subsystem in {"sdio", "mmc", "platform", "pci"} or "mmc_host" in physical.parts:
        return "Built-in"
    return "Unknown"


def radio_label(devices, iface, style="friendly", source=None):
    """Display the selected physical radio. Keep the original keys for routing."""
    if not iface or style == "linux":
        return iface or ""
    key = source if iface == VAP and source else iface
    info = devices.get(key, {})
    if not info.get("wifi"):
        return iface
    kind = info.get("kind")
    names = {"USB": "USB Wi-Fi", "Built-in": "Built-in Wi-Fi"}
    if style == "compact":
        names = {"USB": "EXT-WiFi", "Built-in": "INT-WiFi"}
    if kind not in names:
        return iface
    matches = sum(d.get("wifi", False) and d.get("kind") == kind for d in devices.values())
    return f"{names[kind]} ({key})" if matches > 1 else names[kind]


def probe():
    devices = {}
    for p in sorted(SYS.iterdir()):
        n = p.name
        if not IFACE.fullmatch(n) or n in (BR, VAP) or not (p / "device").exists():
            continue
        wifi = (p / "phy80211").exists() or (p / "wireless").exists()
        if read(p / "type") != "1":
            continue
        drv = (p / "device/driver").resolve().name
        phy = (p / "phy80211").resolve().name if wifi else ""
        raw = ask("iw", "phy", phy, "info") if wifi else ""
        if wifi and not raw:
            phy = "phy" + capture(r"wiphy (\d+)", ask("iw", "dev", n, "info"), "?")
            raw = ask("iw", "phy", phy, "info")
        devices[n] = {
            "identity": str((p / "device").resolve()) + "|" + drv + "|" + phy,
            "kind": wifi_kind(p / "device") if wifi else "Ethernet",
            "driver": drv,
            "wifi": wifi,
            "phy": phy,
            "mac": read(p / "address"),
            "carrier": read(p / "carrier") == "1",
            "ap": bool(re.search(r"^\s*\*\s+AP\s*$", raw, re.MULTILINE)),
            "both": concurrent(raw),
            "dual": bool(re.search(r"\*\s+5\d{3}(?:\.0+)? MHz", raw)),
            "channels": channels(raw),
        }
    return devices


def choice(devs):
    wl = [k for k, v in devs.items() if v["wifi"]]
    eth = next((k for k, v in devs.items() if not v["wifi"]), "")
    builtin = next((k for k in wl if devs[k]["kind"] == "Built-in"), wl[0] if wl else "")
    usb = next((k for k in wl if k != builtin), "")
    wan = usb or (eth if eth and devs[eth]["carrier"] else builtin or eth)
    ap = next((k for k in [builtin] + wl if k and k != wan and devs[k]["ap"]), "")
    return {
        "network_mode": "router",
        "share_mode": "off",
        "share_folder": {},
        "share_port": DEFAULT_SHARE_PORT,
        "wan": wan,
        "ap": ap,
        "wire": eth if not ap and eth != wan else "",
        "band": "2.4",
        "join": "current",
        "network": "",
        "password": "",
        "hidden": False,
        "check": True,
        "ad_block": False,
        "vpn": False,
        "exit_node": "",
    }


def bridge_roles(devices, c):
    """Keep compatible choices and suggest a wired input and hotspot radio."""
    ethernet = [n for n, dev in devices.items() if not dev["wifi"]]
    radios = [n for n, dev in devices.items() if dev["wifi"] and dev["ap"]]
    wan = c.get("wan")
    if wan not in ethernet:
        wan = next((n for n in ethernet if devices[n].get("carrier")), next(iter(ethernet), ""))
    ap = c.get("ap")
    if ap not in radios:
        ap = next((n for n in radios if devices[n].get("kind") == "Built-in"), next(iter(radios), ""))
    return {"wan": wan, "ap": ap, "wire": ""}


def valid_name(name):
    if not (1 <= len(name.encode()) <= 32) or not name.strip() or not name.isprintable():
        raise Problem("Use a visible network name of 1 to 32 bytes.")


def valid_key(s):
    if not (8 <= len(s) <= 63 and s.isascii() and s.isprintable()):
        raise Problem("Password needs 8 to 63 printable ASCII characters.")


def valid_share_port(value):
    if type(value) is not int or not 1024 <= value <= 65535:
        raise Problem("Enter a browser port from 1024 to 65535, such as 8081.")
    return value


def valid_exit_node(value):
    try:
        if isinstance(value, str) and ipaddress.IPv4Address(value) in TAILSCALE_IPV4:
            return value
    except ValueError:
        pass
    raise Problem("Choose an exit node or enter its Tailscale IPv4 address in Connection options > Home VPN.")


def exit_nodes():
    try:
        state = json.loads(cmd("tailscale", "status", "--json", timeout=5))
    except (Problem, ValueError):
        raise Problem(
            "Check that Tailscale is installed, running and signed in on the Cardputer."
        ) from None
    if not isinstance(state, dict) or state.get("BackendState") != "Running":
        raise Problem("Sign in to Tailscale on the Cardputer and connect it to the internet.")
    nodes = []
    for peer in (state.get("Peer") or {}).values():
        if not peer.get("ExitNodeOption"):
            continue
        for address in peer.get("TailscaleIPs") or []:
            try:
                valid_exit_node(address)
            except Problem:
                continue
            name = peer.get("HostName") or peer.get("DNSName", "").rstrip(".") or address
            nodes.append((name, address, bool(peer.get("Online"))))
            break
    if not nodes:
        raise Problem(
            "No exit nodes are available. Advertise the home PC as an exit node and approve it in the Tailscale admin console."
        )
    return sorted(nodes, key=lambda row: (not row[2], row[0].casefold(), row[1]))


def validate(c, d):
    mode = c.get("network_mode", "router")
    if mode not in ("router", "bridge"):
        raise Problem("Choose a valid network mode in Connection options.")
    if not isinstance(c.get("ad_block", False), bool):
        raise Problem("Set Ad blocking to On or Off in Connection options.")
    if not isinstance(c.get("vpn", False), bool):
        raise Problem("Choose a valid Home VPN mode.")
    if mode == "router":
        valid_share_port(c.get("share_port", DEFAULT_SHARE_PORT))
        share_mode = c.get("share_mode", "off")
        if share_mode not in ("off", "ro", "rw"):
            raise Problem("Choose an access mode in File sharing.")
        if share_mode != "off":
            from share_storage import valid_selection

            if not valid_selection(c.get("share_folder")):
                raise Problem("Choose a folder in File sharing.")
    if mode == "router" and c.get("vpn"):
        valid_exit_node(c.get("exit_node"))
    w, a, e = c["wan"], c["ap"], c["wire"]
    if mode == "bridge" and (w not in d or d[w]["wifi"] or not a or e):
        raise Problem("Bridge mode needs an Ethernet input and a Wi-Fi hotspot as its only output.")
    if not w or w not in d:
        raise Problem("Select an available internet input.")
    if not (a or e):
        raise Problem("Choose a hotspot radio or an Ethernet output.")
    for n in (w, a, e):
        if n and (not IFACE.fullmatch(n) or n not in d):
            raise Problem("Adapter removed. Refresh the setup.")
    if e and (e == w or d[e]["wifi"]):
        raise Problem("Ethernet cannot be input and output.")
    if d[w]["wifi"]:
        if c["join"] not in ("current", "open", "wpa-psk", "sae"):
            raise Problem("Unsupported Wi-Fi security.")
        if c["join"] != "current":
            valid_name(c["network"])
            if c["join"] != "open":
                valid_key(c["password"])
    elif c["join"] != "current":
        raise Problem("Choose Ethernet or reset the network.")
    if a:
        if not d[a]["wifi"] or not d[a]["ap"]:
            raise Problem("The selected driver does not advertise AP mode.")
        if w == a and not d[a]["both"]:
            raise Problem("No simultaneous client + AP support. Use Ethernet or a second radio.")
        if w != a and d[w]["wifi"] and d[w]["phy"] == d[a]["phy"]:
            raise Problem("Select two physical radios.")
        if c["band"] not in ("2.4", "5"):
            raise Problem("Choose a valid hotspot band.")
        valid_name(c["ssid"])
        valid_key(c["key"])
        if d[w]["wifi"] and c.get("network") == c["ssid"]:
            raise Problem("Choose a distinct private SSID.")
    return True


def ap_channel(c, d, up):
    a = c["ap"]
    allowed = d[a]["channels"]
    if a == c["wan"]:
        ch = up["channel"]
        if ch not in allowed:
            raise Problem("Uplink channel not permitted for AP. Use separate radios.")
        return ch
    options = [1, 6, 11] if c["band"] == "2.4" else [36, 40, 44, 48, 149, 153, 157, 161]
    ok = [i for i in options if i in allowed]
    if not ok:
        raise Problem("No permitted AP channel. Check Wi-Fi country, band and driver.")
    if up["channel"] and up["channel"] <= 11 and c["band"] == "2.4":
        return max(ok, key=lambda i: abs(i - up["channel"]))
    return ok[0]


def subnet(routes):
    used = []
    for r in routes:
        if r.get("dst", "default") == "default" or r.get("dev") == BR:
            continue
        try:
            used.append(ipaddress.ip_network(r["dst"], strict=False))
        except ValueError:
            pass
    for base in ("192.168.73", "192.168.207", "172.23.61", "10.77.39", "172.30.193"):
        if not any(ipaddress.ip_network(base + ".0/24").overlaps(net) for net in used):
            return base
    raise Problem("Private subnets conflict with existing routes. Check VPN.")


def link(n, wifi=True):
    ip = capture(
        r"\binet ([0-9.]+)/", ask("ip", "-4", "-o", "addr", "show", "dev", n, "scope", "global")
    )
    info = ask("iw", "dev", n, "info") if wifi else ""
    assoc = ask("iw", "dev", n, "link") if wifi else ""
    return {
        "name": n,
        "ip": ip,
        "carrier": read(SYS / n / "carrier") == "1",
        "ssid": capture(r"^\s*ssid (.*)$", info),
        "channel": int(capture(r"channel (\d+)", info, "0")),
        "signal": capture(r"signal:\s*(-?\d+)", assoc),
        "rate": capture(r"tx bitrate:\s*([\d.]+)", assoc) if wifi else read(SYS / n / "speed"),
        "mac": read(SYS / n / "address"),
        "bssid": capture(r"Connected to (\S+)", assoc),
        "mode": capture(r"type (\S+)", info),
    }


def route(w):
    return capture(r"\bdev (\S+)", ask("ip", "-4", "route", "get", "1.1.1.1")) == w


def scan(dev):
    raw = cmd(
        "nmcli",
        "-w",
        "17",
        "-t",
        "-e",
        "yes",
        "-f",
        "SSID,FREQ,SIGNAL,SECURITY",
        "device",
        "wifi",
        "list",
        "ifname",
        dev,
        "--rescan",
        "yes",
        timeout=21,
    )
    return scan_rows(raw)


def scan_rows(raw):
    seen = {}
    for line in raw.splitlines():
        try:
            ss, f, s, sec = line.rsplit(":", 3)
            ss = re.sub(r"\\(.)", r"\1", ss)
            f = int(f.split()[0])
            signal = int(s)
        except (IndexError, ValueError):
            continue
        if not ss or not ss.isprintable():
            continue
        kind = (
            "open"
            if sec in ("", "--")
            else "unsupported"
            if any(k in sec for k in ["WEP", "802.1X", "802.1x", "EAP", "OWE", "Suite-B"])
            else "wpa-psk"
            if "WPA2" in sec
            else "sae"
            if "WPA3" in sec
            else "unsupported"
        )
        band = "5" if f >= 4900 else "2.4"
        if (ss, kind, band) not in seen or seen[ss, kind, band]["signal"] < signal:
            seen[ss, kind, band] = {
                "network": ss,
                "join": kind,
                "band": band,
                "security": sec or "Open",
                "signal": signal,
            }
    return sorted(seen.values(), key=lambda r: -r["signal"])


def stations(raw):
    out = {}
    for section in re.split(r"(?m)^Station ", raw)[1:]:
        mac = section.split()[0].lower()
        if MAC.fullmatch(mac):
            out[mac] = {
                "signal": capture(r"signal:\s*(-?\d+)", section),
                "rate": capture(r"tx bitrate:\s*([\d.]+)", section),
                "age": capture(r"connected time:\s*(\d+)", section),
            }
    return out


def merge_clients(ap, wire, sta, fdb, neighbors, leases, now, *, bridged=False):
    found = {}

    def add(mac, port, status):
        if not MAC.fullmatch(mac) or int(mac[:2], 16) & 1:
            return
        return found.setdefault(
            mac,
            {
                "mac": mac,
                "port": port,
                "status": status,
                "ip": "",
                "name": "",
                "signal": "",
                "rate": "",
                "age": "",
            },
        )

    for mac, extra in stations(sta).items():
        rec = add(mac, ap, "Linked")
        if rec:
            rec.update(extra)
    for line in fdb.splitlines():
        if not line or "permanent" in line or "self" in line or "static" in line:
            continue
        port = capture(r"\bdev (\S+)", line)
        if port and port in [ap, wire]:
            add(line.split()[0].lower(), port, "Recent")
    for line in neighbors.splitlines():
        mac = capture(r"\blladdr (\S+)", line).lower()
        if mac and "FAILED" not in line:
            rec = found.get(mac)
            if not rec and not bridged and "REACHABLE" in line:
                rec = add(mac, ap if not wire else wire if not ap else "?", "Seen")
            if rec:
                rec["ip"] = line.split()[0]
                if "REACHABLE" in line and rec["status"] != "Linked":
                    rec["status"] = "Active"
    for row in (() if bridged else leases.splitlines()):
        cols = row.split()
        if len(cols) < 4 or not cols[0].isdigit() or (int(cols[0]) and int(cols[0]) < now):
            continue
        mac = cols[1].lower()
        rec = add(mac, "?", "Lease")
        if rec:
            rec["name"] = cols[3] if cols[3] != "*" else ""
            if not rec["ip"]:
                rec["ip"] = cols[2]
    return sorted(found.values(), key=lambda r: (r["status"] == "Lease", r["port"], r["ip"], r["mac"]))


def clients(ap, wire, *, bridged=False):
    return merge_clients(
        ap,
        wire,
        ask("iw", "dev", ap, "station", "dump") if ap else "",
        ask("bridge", "fdb", "show", "br", BR),
        ask("ip", "-4", "neigh", "show", "dev", BR),
        "" if bridged else read(RUN / "leases"),
        time.time(),
        bridged=bridged,
    )
