"""Run from the source directory on Linux: sudo python3 linux_vpn_check.py.

Requires iproute2, nftables, util-linux, dnsmasq-base, ping and an IPv6-enabled
kernel. Uses disposable network and mount namespaces. The simulated exit node
is a veth peer, so this tests Linux packet handling, not the Tailscale service.
"""

import contextlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

GUEST, EXIT, HOTEL = "trcheck-guest", "trcheck-exit", "trcheck-hotel"
BASE = "192.168.73"
PUBLIC = "203.0.113.80"
GUEST_ADDRESS = BASE + ".210"
TUN_ADDRESS = "100.100.2.1"
FILTERED_DNS = ("94.140.14.14", "94.140.15.15")
CUSTOM_DNS = "192.0.2.53"
SCRIPT = str(Path(__file__).resolve())


def run(*args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, text=True, timeout=35, check=False)
    if result.returncode:
        raise RuntimeError(f"{' '.join(args)}: {result.stderr.strip()} {result.stdout.strip()}")
    return result.stdout


def inside(namespace, *args):
    return ("ip", "netns", "exec", namespace, *args)


def verify(condition, description):
    if not condition:
        raise RuntimeError(description)
    print("OK", description, flush=True)


def attach(namespace, dev, address, peer_address, *, new_namespace=True):
    if new_namespace:
        run("ip", "netns", "add", namespace)
    run("ip", "link", "add", dev, "type", "veth", "peer", "name", "peer0")
    run("ip", "link", "set", "peer0", "netns", namespace)
    if address:
        run("ip", "address", "add", address, "dev", dev)
    run("ip", "link", "set", dev, "up")
    run("ip", "-n", namespace, "address", "add", peer_address, "dev", "peer0")
    run("ip", "-n", namespace, "link", "set", "peer0", "up")
    run("ip", "-n", namespace, "link", "set", "lo", "up")


def observe(namespace, rules):
    ruleset = (
        "table inet witness {\n"
        + "".join("counter " + n + " {}\n" for n in rules)
        + "chain watch { type filter hook prerouting priority -300; policy accept;\n"
        + "".join(f"{match} counter name {n}\n" for n, match in rules.items())
        + "}\n}\n"
    )
    run(*inside(namespace, "nft", "-f", "-"), data=ruleset)


def packets(namespace, name):
    data = json.loads(run(*inside(namespace, "nft", "-j", "list", "counter", "inet", "witness", name)))
    return next(row["counter"]["packets"] for row in data["nftables"] if "counter" in row)


def dhcp_offer(commit=False):
    link = json.loads(run("ip", "-j", "link", "show", "peer0"))[0]
    mac = bytes.fromhex(link["address"].replace(":", ""))
    xid = int.from_bytes(os.urandom(4), "big")
    bootp = struct.pack("!4BIHH16x16s192x", 1, 1, 6, 0, xid, 0, 0x8000, mac)
    request = bootp + bytes.fromhex("63825363 350101 3703010306 ff")
    requested = None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"peer0\0")
        sock.bind(("", 68))
        sock.settimeout(1.5)
        for _ in range(8):
            sock.sendto(request.ljust(300, b"\0"), ("255.255.255.255", 67))
            try:
                reply = sock.recv(4096)
            except TimeoutError:
                continue
            if len(reply) < 240 or reply[0] != 2 or reply[4:8] != struct.pack("!I", xid):
                continue
            opts = {}
            i = 240
            while i < len(reply) and reply[i] != 255:
                tag = reply[i]
                i += 1
                if tag:
                    length = reply[i]
                    opts[tag] = reply[i + 1 : i + 1 + length]
                    i += 1 + length
            if opts.get(53) == b"\x02" and 6 in opts:
                if not commit:
                    return [socket.inet_ntoa(opts[6][i : i + 4]) for i in range(0, len(opts[6]), 4)]
                requested = reply[16:20]
                request = (
                    bootp
                    + bytes.fromhex("63825363 350103 3204")
                    + requested
                    + bytes.fromhex("3604")
                    + opts[54]
                    + bytes.fromhex("3703010306 ff")
                )
            if opts.get(53) == b"\x05" and requested == reply[16:20] and 6 in opts:
                return {
                    "ip": socket.inet_ntoa(requested),
                    "dns": [socket.inet_ntoa(opts[6][i : i + 4]) for i in range(0, len(opts[6]), 4)],
                }
    raise RuntimeError("No DHCP offer or acknowledgment containing DNS option 6")


def ping(namespace, address, *, ok):
    p = subprocess.run(
        inside(namespace, "ping", "-n", "-c", "1", "-W", "1", address),
        capture_output=True,
        timeout=5,
        check=False,
    )
    if (p.returncode == 0) != ok:
        raise RuntimeError(f"Unexpected ping result to {address}: {p.stdout!r} {p.stderr!r}")


def udp_probe(address):
    # Minimal DNS A query for example.org. The isolated peer counts the request.
    payload = bytes.fromhex("a94101000001000000000000076578616d706c65036f72670000010001")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload, (address, 53))


def private_mount_and_network():
    for ns in ("net", "mnt"):
        parent_ns = os.stat(f"/proc/{os.getppid()}/ns/{ns}").st_ino
        if os.stat(f"/proc/self/ns/{ns}").st_ino == parent_ns:
            raise RuntimeError("Run the script without arguments to create disposable namespaces")
    devices = {item["ifname"] for item in json.loads(run("ip", "-j", "link", "show"))}
    if devices != {"lo"}:
        raise RuntimeError("Expected a fresh namespace containing only loopback")
    run("mount", "--make-rprivate", "/")
    run("mount", "-t", "tmpfs", "-o", "mode=0755,nodev,nosuid", "tmpfs", "/run")


def topology():
    private_mount_and_network()
    run("ip", "link", "set", "lo", "up")
    attach(GUEST, "lanport", "", GUEST_ADDRESS + "/24")
    run("ip", "link", "add", "tr-lan", "type", "bridge", "stp_state", "0", "forward_delay", "0")
    run("ip", "link", "set", "lanport", "master", "tr-lan")
    run("ip", "address", "add", BASE + ".1/24", "dev", "tr-lan")
    run("ip", "link", "set", "tr-lan", "up")
    attach(EXIT, "tailscale0", TUN_ADDRESS + "/30", "100.100.2.2/30")
    attach(HOTEL, "wan0", "198.18.1.2/24", "198.18.1.1/24")
    run("ip", "-n", GUEST, "route", "add", "default", "via", BASE + ".1")
    run("ip", "route", "add", "default", "via", "198.18.1.1")
    for namespace in (EXIT, HOTEL):
        run("ip", "-n", namespace, "address", "add", PUBLIC + "/32", "dev", "lo")

    run("ip", "-6", "addr", "add", "2001:db8:73::1/64", "dev", "tr-lan", "nodad")
    run("ip", "-n", GUEST, "-6", "addr", "add", "2001:db8:73::2/64", "dev", "peer0", "nodad")
    run("ip", "-n", GUEST, "-6", "route", "add", "default", "via", "2001:db8:73::1")
    run("ip", "-6", "addr", "add", "2001:db8:71::2/64", "dev", "wan0", "nodad")
    run("ip", "-n", HOTEL, "-6", "addr", "add", "2001:db8:71::1/64", "dev", "peer0", "nodad")
    run("ip", "-6", "route", "add", "default", "via", "2001:db8:71::1")
    # The real input policy blocks IPv6 neighbour discovery on the private
    # bridge. Give the adversarial guest working next-hop MAC addresses so its
    # test packets actually reach the IPv6 forwarding hook and the observer.
    for namespace, dev, router_ip, peer_ip in (
        (GUEST, "tr-lan", "2001:db8:73::1", "2001:db8:73::2"),
        (HOTEL, "wan0", "2001:db8:71::2", "2001:db8:71::1"),
    ):
        peer_mac = json.loads(run("ip", "-n", namespace, "-j", "link", "show", "peer0"))[0]["address"]
        router_mac = json.loads(run("ip", "-j", "link", "show", dev))[0]["address"]
        run("ip", "-6", "neigh", "replace", peer_ip, "lladdr", peer_mac, "nud", "permanent", "dev", dev)
        run(
            "ip",
            "-n",
            namespace,
            "-6",
            "neigh",
            "replace",
            router_ip,
            "lladdr",
            router_mac,
            "nud",
            "permanent",
            "dev",
            "peer0",
        )
    run("sysctl", "-qw", "net.ipv4.ip_forward=1", "net.ipv6.conf.all.forwarding=1")
    # Some distributions enable strict reverse path filtering by default; the
    # simulated underlay and encrypted datapath intentionally have distinct routes.
    for name in ("all", "tr-lan", "tailscale0", "wan0"):
        run("sysctl", "-qw", f"net.ipv4.conf.{name}.rp_filter=0")


def exit_routes():
    run("ip", "-4", "route", "add", "default", "via", "100.100.2.2", "table", "52")
    run("ip", "-4", "rule", "add", "priority", "5270", "lookup", "52")
    # Model Tailscale's table-52 handling with local access disabled.
    run("ip", "-4", "route", "add", "unreachable", BASE + ".0/24", "table", "52")


def check_offer(dhcp, expected):
    with subprocess.Popen(
        [*dhcp, "--log-facility=-", "--log-dhcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    ) as server:
        try:
            offered_dns = json.loads(run(*inside(GUEST, sys.executable, SCRIPT, "--dhcp")))
            verify(offered_dns == list(expected), f"DHCPOFFER option 6 = {', '.join(expected)}")
        finally:
            server.terminate()
            _, log = server.communicate(timeout=5)
            if sys.exc_info()[0] or server.returncode not in (0, -15):
                print(log, file=sys.stderr)


def lab():
    import router
    import vpn

    topology()
    exit_routes()
    run("nft", "-f", "-", data=router.guard("wan0") + vpn.firewall("wan0", BASE))
    vpn.add_rules(BASE)
    run("mkdir", "-p", "/run/travelrouter")
    dhcp = router.dns_args("wan0", BASE, "198.18.1.1", home_vpn=True)
    verify("--port=0" in dhcp, "VPN DHCP server provides no local DNS proxy")
    check_offer(dhcp, ("1.1.1.1", "1.0.0.1"))
    resolver = "1.1.1.1"
    for namespace in (EXIT, HOTEL):
        run("ip", "-n", namespace, "addr", "add", resolver + "/32", "dev", "lo")
    observe(
        EXIT,
        {
            "translated": f"ip saddr {TUN_ADDRESS} ip daddr {PUBLIC} icmp type echo-request",
            "resolver": f"ip saddr {TUN_ADDRESS} ip daddr {resolver} udp dport 53",
        },
    )
    observe(
        HOTEL,
        {
            "clear4": f"ip daddr {PUBLIC} icmp type echo-request",
            "clear6": "ip6 daddr 2001:db8:71::1 icmpv6 type echo-request",
            "clear_dns": f"ip daddr {resolver} udp dport 53",
        },
    )

    ping(GUEST, PUBLIC, ok=False)
    verify(packets(EXIT, "translated") == 0, "Private forwarding starts closed")
    vpn.set_gate(True)
    ping(GUEST, PUBLIC, ok=True)
    run(*inside(GUEST, sys.executable, SCRIPT, "--query", resolver))
    verify(packets(EXIT, "translated") >= 1, "IPv4 echo and its reply pass with VPN source NAT")
    verify(packets(EXIT, "resolver") >= 1, "Client DNS exits with VPN source NAT")

    # A VPN daemon restart may replace its interface while keeping the name,
    # addresses and route. Check protection before the next health poll.
    vpn.set_gate(True)
    old_index = socket.if_nametoindex(vpn.TUN)
    run("ip", "link", "del", vpn.TUN)
    attach(EXIT, vpn.TUN, TUN_ADDRESS + "/30", "100.100.2.2/30", new_namespace=False)
    run("ip", "-4", "route", "add", "default", "via", "100.100.2.2", "table", "52")
    verify(old_index != socket.if_nametoindex(vpn.TUN), "VPN interface was re-created")
    count = packets(EXIT, "translated")
    ping(GUEST, PUBLIC, ok=False)
    verify(packets(EXIT, "translated") == count, "Client packets wait for revalidation of the new tunnel")
    vpn.set_gate(True)
    ping(GUEST, PUBLIC, ok=True)
    verify(packets(EXIT, "translated") > count, "Client packets resume through the revalidated tunnel")

    vpn.set_gate(False)
    count = packets(EXIT, "resolver")
    run(*inside(GUEST, sys.executable, SCRIPT, "--query", resolver))
    ping(GUEST, PUBLIC, ok=False)
    verify(packets(EXIT, "resolver") == count, "Closing the gate blocks DNS to the simulated exit")
    vpn.set_gate(True)
    run("ip", "-4", "route", "del", "default", "table", "52")
    ping(GUEST, PUBLIC, ok=False)
    run(*inside(GUEST, sys.executable, SCRIPT, "--query", resolver))
    # Remove all Tailscale and app routing rules. The underlay now has a usable
    # IPv4 route to the same targets, leaving only the app nft policy as a guard.
    vpn.remove_rules(BASE)
    run("ip", "-4", "rule", "del", "priority", "5270")
    verify(
        "wan0" in run("ip", "route", "get", PUBLIC, "from", GUEST_ADDRESS, "iif", "tr-lan"),
        "Underlying IPv4 route would select the hotel uplink",
    )
    ping(GUEST, PUBLIC, ok=False)
    ping(GUEST, "2001:db8:71::1", ok=False)
    run(*inside(GUEST, sys.executable, SCRIPT, "--query", resolver))
    for name in ("clear4", "clear6", "clear_dns"):
        verify(packets(HOTEL, name) == 0, f"Hotel packet counter {name} stays at zero")
    # Positive control on the disposable fake hotel: prove all three
    # observation counters would detect a real cleartext fallback.
    run("nft", "delete", "table", "inet", router.TABLE)
    run("ip", "-n", HOTEL, "route", "add", BASE + ".0/24", "via", "198.18.1.2")
    run("ip", "-n", HOTEL, "-6", "route", "add", "2001:db8:73::/64", "via", "2001:db8:71::2")
    ping(GUEST, PUBLIC, ok=True)
    ping(GUEST, "2001:db8:71::1", ok=True)
    run(*inside(GUEST, sys.executable, SCRIPT, "--query", resolver))
    for name in ("clear4", "clear6", "clear_dns"):
        verify(packets(HOTEL, name) >= 1, f"Observer detects unprotected control traffic for {name}")


def query_resolver(address, transport):
    # Small authoritative endpoint in each namespace serves probe.test with a
    # distinctive A record. A correct reply checks the return path and DNS data.
    query = bytes.fromhex("c73d01000001000000000000") + b"\x05probe\x04test\0\0\x01\0\x01"
    kind = socket.SOCK_STREAM if transport == "tcp" else socket.SOCK_DGRAM
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.settimeout(0.8)
        sock.connect((address, 53))
        if kind == socket.SOCK_STREAM:
            sock.sendall(struct.pack("!H", len(query)) + query)
            with sock.makefile("rb") as stream:
                header = stream.read(2)
                if len(header) != 2:
                    raise RuntimeError("Truncated DNS TCP frame")
                reply = stream.read(struct.unpack("!H", header)[0])
        else:
            sock.sendall(query)
            reply = sock.recv(512)
    if len(reply) < 32 or reply[:2] != query[:2] or not reply[2] & 128 or reply[3] & 15:
        raise RuntimeError("Invalid DNS response from test fixture")
    return socket.inet_ntoa(reply[-4:])


def check_queries(expected, addresses=(*FILTERED_DNS, CUSTOM_DNS)):
    for address in addresses:
        for transport in ("udp", "tcp"):
            try:
                actual = query_resolver(address, transport)
            except (OSError, TimeoutError):
                actual = "blocked"
            verify(actual == expected, f"{transport.upper()} DNS to {address}: {actual}")


@contextlib.contextmanager
def resolver_fixture(namespace, reply):
    addresses = (*FILTERED_DNS, CUSTOM_DNS)
    for address in addresses:
        run("ip", "-n", namespace, "addr", "add", address + "/32", "dev", "lo")
    command = inside(
        namespace,
        "dnsmasq",
        "--keep-in-foreground",
        "--conf-file=",
        "--no-hosts",
        "--no-resolv",
        "--bind-interfaces",
        "--pid-file=",
        "--log-facility=-",
        "--listen-address=" + ",".join(addresses),
        f"--address=/probe.test/{reply}",
    )
    with subprocess.Popen(
        command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
    ) as server:
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and server.poll() is None:
                if ":0035" in run(
                    *inside(namespace, sys.executable, "-c", "print(open('/proc/net/tcp').read())")
                ):
                    break
            else:
                raise RuntimeError(f"{namespace} resolver failed to listen")
            yield
        finally:
            server.terminate()
            _, log = server.communicate(timeout=5)
            if server.returncode not in (0, -15):
                print(log, file=sys.stderr)


def filtered_lab(home_vpn):
    import router
    import vpn

    topology()
    run("mkdir", "-p", "/run/travelrouter")
    if home_vpn:
        exit_routes()
        run("nft", "-f", "-", data=router.guard("wan0") + vpn.firewall("wan0", BASE))
        vpn.add_rules(BASE)
    else:
        run("nft", "-f", "-", data=router.guard("wan0") + router.sharing("wan0", BASE, ad_block=True))
        check_offer(router.dns_args("wan0", BASE, "198.18.1.1"), (BASE + ".1",))
    dhcp = router.dns_args("wan0", BASE, "198.18.1.1", home_vpn=home_vpn, ad_block=True)
    check_offer(dhcp, FILTERED_DNS)
    verify("--port=0" in dhcp and "--no-resolv" in dhcp, "Filtered mode disables local DNS forwarding")
    hotel_reply, exit_reply = "192.0.2.10", "192.0.2.20"
    with resolver_fixture(HOTEL, hotel_reply), resolver_fixture(EXIT, exit_reply):
        for namespace in (HOTEL, EXIT):
            rules = {
                "custom": f"ip daddr {CUSTOM_DNS} udp dport 53",
                "udp53": "udp dport 53",
                "tcp53": "tcp dport 53",
            }
            observe(namespace, rules)
        if home_vpn:
            vpn.set_gate(True)
        path, other = (EXIT, HOTEL) if home_vpn else (HOTEL, EXIT)
        print(
            run(
                *inside(
                    GUEST, sys.executable, SCRIPT, "--answers", exit_reply if home_vpn else hotel_reply
                )
            )
        )
        verify(packets(path, "custom") >= 1, "A manually selected DNS server keeps its destination")
        for name in ("udp53", "tcp53"):
            verify(
                packets(path, name) >= 3 and packets(other, name) == 0, f"All {name} traffic uses {path}"
            )
        if home_vpn:
            vpn.set_gate(False)
            vpn.remove_rules(BASE)
            run("ip", "-4", "rule", "del", "priority", "5270")
            verify(
                "wan0"
                in run("ip", "route", "get", FILTERED_DNS[0], "from", GUEST_ADDRESS, "iif", "tr-lan"),
                "Guest DNS would fall back to the physical WAN without the firewall",
            )
            print(run(*inside(GUEST, sys.executable, SCRIPT, "--answers", "blocked")))
            verify(
                packets(HOTEL, "udp53") == packets(HOTEL, "tcp53") == 0,
                "Hotel sees zero UDP or TCP DNS packets after loss of the filtered VPN",
            )


def live_lab():
    """Real DHCP, policy rules and nft transactions. Simulate NM data and the exit peer."""
    from unittest.mock import patch
    import router
    import vpn

    topology()
    run("mkdir", "-p", "/run/travelrouter")
    run("nft", "-f", "-", data=router.guard("wan0") + router.sharing("wan0", BASE))
    session = router.Session()
    session.dns = router.dns_args("wan0", BASE, CUSTOM_DNS)
    session.kids.append(router.start_child(session.dns))
    index = run("ip", "-j", "link", "show", "tr-lan")
    index = json.loads(index)[0]["ifindex"]
    guest_ip = None

    def lease(expected):
        nonlocal guest_ip
        info = json.loads(run(*inside(GUEST, sys.executable, SCRIPT, "--lease")))
        verify(info["dns"] == list(expected), f"Live DHCPACK option 6 = {', '.join(expected)}")
        if guest_ip is None:
            guest_ip = info["ip"]
            if guest_ip != GUEST_ADDRESS:
                run("ip", "-n", GUEST, "address", "add", guest_ip + "/24", "dev", "peer0")
            run("ip", "-n", GUEST, "route", "replace", "default", "via", BASE + ".1", "src", guest_ip)
        route = json.loads(run("ip", "-n", GUEST, "-j", "route", "get", CUSTOM_DNS))[0]
        verify(
            info["ip"] == guest_ip and route["prefsrc"] == guest_ip
            and guest_ip in (router.RUN / "leases").read_text(),
            "LAN client retains and uses its leased address",
        )
        verify(
            json.loads(run("ip", "-j", "link", "show", "tr-lan"))[0]["ifindex"] == index,
            "Live settings kept the same LAN bridge",
        )

    def answers(expected):
        run(*inside(GUEST, sys.executable, SCRIPT, "--answers", expected))

    def counts():
        return [packets(HOTEL, p) for p in ("udp53", "tcp53")]

    def retire_dns(args):
        if session.home_vpn and "--port=0" not in session.dns:
            # Before the retiring DNS proxy exits, inject a pending retry on its
            # local output path. New requests from the guest are blocked as well.
            before = counts()
            check_queries("blocked", (CUSTOM_DNS,))
            run(*inside(GUEST, sys.executable, SCRIPT, "--gateway", "blocked"))
            verify(counts() == before, "Pending router DNS traffic cannot leave during VPN activation")
        router.Session.replace_dns(session, args)

    journal = {"ExitNodeID": "", "ExitNodeIP": "", "AutoExitNode": ""}
    addr = "100.80.0.55"
    online = True
    fail_next = False

    def fake_status():
        return {
            "BackendState": "Running",
            "Self": {"ID": "lab-self"},
            "Peer": {"home": {"ID": "home", "ExitNodeOption": True, "TailscaleIPs": [addr]}},
            "ExitNodeStatus": {"ID": journal["ExitNodeID"], "Online": online},
        }

    def fake_prefs(change=None):
        nonlocal fail_next
        if change is not None and change != journal:
            if change["ExitNodeID"]:
                # The hotel path is still routable here while exit-node selection is pending.
                before = counts()
                answers("blocked")
                run(*inside(GUEST, sys.executable, SCRIPT, "--gateway", "blocked"))
                verify(counts() == before, "Raw TCP and UDP DNS blocked before the exit node activates")
                if fail_next:
                    fail_next = False
                    raise router.Problem("Synthetic exit-node selection failure")
                exit_routes()
                run(
                    "ip",
                    "-4",
                    "rule",
                    "add",
                    "priority",
                    "5210",
                    "fwmark",
                    "0x80000/0xff0000",
                    "lookup",
                    "main",
                )
            else:
                run("ip", "-4", "rule", "del", "priority", "5270")
                run("ip", "-4", "rule", "del", "priority", "5210")
                run("ip", "-4", "route", "flush", "table", "52")
            journal.update(change)
        return dict(journal)

    c = dict(wan="wan0", ap="", wire="lanport", exit_node=addr, vpn=False, check=True, ad_block=False)

    def apply(**updates):
        desired = {k: c[k] for k in ("exit_node", "vpn", "ad_block", "check")} | updates
        session.apply_policy(c, "wan0", BASE, desired)

    # STATE already lives on this mount namespace's private /run. Keep the
    # persistent boot-recovery journal inside it too throughout the test.
    try:
        with (
            patch.object(router, "VPN_JOURNAL", router.RUN / "vpn-test-journal"),
            patch.object(router, "nmfield", return_value=CUSTOM_DNS),
            patch.object(session, "replace_dns", side_effect=retire_dns),
            patch.object(vpn, "prefs", side_effect=fake_prefs),
            patch.object(vpn, "ts_status", side_effect=fake_status),
            resolver_fixture(HOTEL, "192.0.2.10"),
            resolver_fixture(EXIT, "192.0.2.20"),
        ):
            observe(HOTEL, {"udp53": "udp dport 53", "tcp53": "tcp dport 53"})
            lease((BASE + ".1",))
            answers("192.0.2.10")
            run(*inside(GUEST, sys.executable, SCRIPT, "--gateway", "192.0.2.10"))
            apply(ad_block=True)
            lease(FILTERED_DNS)
            answers("192.0.2.10")
            apply(vpn=True)
            verify(c["vpn"] and session.home_vpn, "Home VPN enabled in place")
            old_counts = counts()
            verify(vpn.connected(addr, BASE), "Original online exit has a verified return route")
            answers("192.0.2.20")
            lease(FILTERED_DNS)
            apply(ad_block=False)
            verify(vpn.connected(addr, BASE), "Unfiltered Home VPN still has a valid route")
            lease(("1.1.1.1", "1.0.0.1"))
            answers("192.0.2.20")
            run("ip", "-4", "route", "replace", "default", "via", "198.18.1.1", "table", "52")
            verify(
                vpn.route_dev(CUSTOM_DNS, "from", guest_ip, "iif", "tr-lan") == "wan0",
                "Kernel selects the physical uplink after injected tunnel-route loss",
            )
            answers("blocked")
            online = False
            verify(not vpn.connected(addr, BASE), "Exit node marked offline")
            answers("blocked")
            verify(counts() == old_counts, "No cleartext DNS before, during or after exit-node loss")
            apply(vpn=False)
            lease((BASE + ".1",))
            answers("192.0.2.10")
            verify(
                all(n > old for n, old in zip(counts(), old_counts)),
                "Explicit direct mode restores raw WAN",
            )
            fail_next = True
            online = True
            try:
                apply(vpn=True)
            except router.Problem:
                pass
            else:
                raise AssertionError("Expected selection failure")
            verify(c["vpn"] and session.home_vpn, "Failed exit-node selection leaves home VPN required")
            old_counts = counts()
            answers("blocked")
            run(*inside(GUEST, sys.executable, SCRIPT, "--gateway", "blocked"))
            verify(counts() == old_counts, "Failed VPN activation cannot send DNS over the raw WAN")
            lease(("1.1.1.1", "1.0.0.1"))
            apply(vpn=False)
            answers("192.0.2.10")
            lease((BASE + ".1",))
    finally:
        for child in session.kids:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=5)


def main():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SystemExit("Run sudo python3 linux_vpn_check.py on Linux")
    if sys.argv[1:] == ["--lab"]:
        lab()
    elif sys.argv[1:] in (["--direct-filter"], ["--vpn-filter"]):
        filtered_lab(sys.argv[1] == "--vpn-filter")
    elif len(sys.argv) == 3 and sys.argv[1] == "--answers":
        check_queries(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--gateway":
        check_queries(sys.argv[2], (BASE + ".1",))
    elif sys.argv[1:] == ["--dhcp"]:
        print(json.dumps(dhcp_offer()))
    elif sys.argv[1:] == ["--lease"]:
        print(json.dumps(dhcp_offer(commit=True)))
    elif sys.argv[1:] == ["--live"]:
        live_lab()
    elif len(sys.argv) == 3 and sys.argv[1] == "--query":
        udp_probe(sys.argv[2])
    elif len(sys.argv) == 1:
        for tool in ("unshare", "mount", "ip", "nft", "dnsmasq", "ping", "sysctl"):
            if not shutil.which(tool):
                raise SystemExit(f"Missing {tool}")
        for scenario in ("--lab", "--direct-filter", "--vpn-filter", "--live"):
            print(f"Running {scenario[2:].replace('-', ' ')} packet checks", flush=True)
            subprocess.run(
                [
                    "unshare",
                    "--mount",
                    "--net",
                    "--propagation",
                    "private",
                    sys.executable,
                    SCRIPT,
                    scenario,
                ],
                check=True,
            )
    else:
        raise SystemExit("Use sudo python3 linux_vpn_check.py")


if __name__ == "__main__":
    main()
