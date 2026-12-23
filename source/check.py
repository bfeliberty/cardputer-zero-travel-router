#!/usr/bin/python3
"""Read-only compatibility check. No SSIDs, station names, keys or MAC addresses."""

import importlib.util
import os
import platform
import shutil
import sys

import vpn
from core import RUN, TABLE, VERSION, Problem, ask, cmd, get, nmfield, probe
from router import dns_args, guard, rules, sharing


def main():
    if os.geteuid() != 0:
        print("Run sudo travelrouter-check for complete radio and syntax checks.")
        return 1
    print("Travel Router", VERSION, platform.machine(), platform.release())
    issues = []
    for exe in ("hostapd", "hostapd_cli", "dnsmasq", "iw", "nmcli", "nft", "curl", "ip", "bridge"):
        if not shutil.which(exe):
            issues.append("Missing " + exe)
    for mod in ("PIL", "dbus", "qrcode"):
        if not importlib.util.find_spec(mod):
            issues.append("Missing Python module " + mod)
    print(ask("nmcli", "--version"))
    devices = probe()
    for n, d in devices.items():
        print(
            n,
            d["kind"],
            d["driver"],
            "managed",
            nmfield(n, "GENERAL.NM-MANAGED"),
            "carrier",
            d["carrier"],
        )
        if d["wifi"]:
            print(
                " AP",
                d["ap"],
                "STA+AP advertised",
                d["both"],
                "5 GHz",
                d["dual"],
                "AP channels",
                sorted(d["channels"]),
            )
    if not devices:
        issues.append("No physical adapters discovered")
    if not ask("nft", "list", "table", "inet", TABLE):
        try:
            cmd("nft", "--check", "--file", "-", data=rules("test0", "192.168.73"))
            cmd(
                "nft",
                "--check",
                "--file",
                "-",
                data=guard("test0") + sharing("test0", "192.168.73", ad_block=True),
            )
            cmd(
                "nft",
                "--check",
                "--file",
                "-",
                data=guard("test0") + vpn.firewall("test0", "192.168.73"),
            )
            print("Firewall syntax OK")
        except Problem as ex:
            issues.append(str(ex))
    try:
        cmd(*dns_args("lo", "192.168.73", "192.0.2.1"), "--test")
        cmd(*dns_args("lo", "192.168.73", "", home_vpn=True), "--test")
        cmd(*dns_args("lo", "192.168.73", "", ad_block=True), "--test")
        print("DHCP syntax OK for uplink, Home VPN and AdGuard DNS.")
    except Problem as ex:
        issues.append(str(ex))
    if shutil.which("tailscale"):
        try:
            ts = vpn.ts_status()
            approved = sum(bool(p.get("ExitNodeOption")) for p in (ts.get("Peer") or {}).values())
            print(f"Home VPN: signed in. {approved} approved exit node(s) visible.")
        except Problem as exc:
            print("Home VPN (optional):", exc)
    else:
        print("Home VPN (optional): install Tailscale and sign in to enable.")
    print("Session", get(RUN / "status.json", {}).get("phase", "Idle"))
    for item in issues:
        print("Check:", item)
    if not issues:
        print("Preflight complete. Live routing requires a device test.")
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
