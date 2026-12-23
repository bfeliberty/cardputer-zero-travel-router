"""Tailscale home exit node, private LAN policy routing, and session rollback."""

import ipaddress
import json
from pathlib import Path

import share_service
from core import BR, IFACE, TABLE, Problem, ask, cmd, read

TUN = "tailscale0"
TAILNET = ipaddress.IPv4Network("100.64.0.0/10")
BOOT = Path("/proc/sys/kernel/random/boot_id")
PREF_FIELDS = ("ExitNodeID", "ExitNodeIP", "AutoExitNode")


def network(base):
    return ipaddress.IPv4Network(base + ".0/24")


def firewall(wan, base, *, file_share=None):
    if not IFACE.fullmatch(wan) or wan in (BR, TUN):
        raise Problem("Invalid physical VPN uplink.")
    net = network(base)
    return f"""table inet {TABLE} {{
 {share_service.firewall_set(file_share)}
 set vpn_out {{ type ifname; flags timeout; timeout 35s; }}
 set vpn_indices {{ type iface_index; flags timeout; timeout 35s; }}
 set vpn_exclude {{ type ipv4_addr; flags interval; }}
 chain home_file_egress {{ type filter hook output priority -25; policy accept; }}
 chain private_input {{
  type filter hook input priority -9; policy accept;
  iifname "{BR}" udp sport 68 udp dport 67 accept
  {share_service.input_rule(base)}
  iifname "{BR}" ip saddr {net} ip protocol icmp accept
  iifname "{BR}" drop
 }}
 chain transit {{
  type filter hook forward priority -10; policy accept;
  iifname "{BR}" oifname "{BR}" accept
  iifname "{BR}" ip daddr {TAILNET} drop
  iifname "{BR}" ip daddr @vpn_exclude drop
  iifname "{BR}" meta oif @vpn_indices oifname @vpn_out ip saddr {net} ct state new,established,related counter accept
  meta iif @vpn_indices iifname @vpn_out oifname "{BR}" ip daddr {net} ct state established,related counter accept
  iifname "{BR}" drop
  oifname "{BR}" drop
  iifname "{wan}" drop
 }}
 chain outbound {{
  type nat hook postrouting priority srcnat; policy accept;
  oifname "{TUN}" ip saddr {net} masquerade
 }}
}}
"""


def dhcp(args, *, ad_block=False):
    # Client DNS travels as ordinary forwarded traffic. No proxy on the router
    # can resolve for clients using hotel DNS if the tunnel is down.
    resolvers = "94.140.14.14,94.140.15.15" if ad_block else "1.1.1.1,1.0.0.1"
    return [
        item
        for item in args
        if not item.startswith(("--server=", "--dhcp-option=6,")) and item != "--no-resolv"
    ] + ["--port=0", "--no-resolv", "--dhcp-option=6," + resolvers]


def route_dev(dest, *selectors):
    raw = ask("ip", "-j", "-4", "route", "get", dest, *selectors)
    try:
        return json.loads(raw)[0]["dev"]
    except (IndexError, KeyError, TypeError, ValueError):
        return ""


def underlay(wan):
    # tailscaled marks its own encrypted transport with the Linux bypass mark.
    return route_dev("1.1.1.1", "mark", "0x80000") == wan


def rule_specs(base):
    return (
        ("priority", "5100", "to", str(network(base)), "lookup", "main", "suppress_prefixlength", "0"),
        ("priority", "5101", "iif", BR, "lookup", "52"),
        ("priority", "5102", "iif", BR, "unreachable"),
    )


def occupied():
    return {line.partition(":")[0].strip() for line in cmd("ip", "-4", "rule", "show").splitlines()}


def check_rules_free(base):
    if occupied() & {r[1] for r in rule_specs(base)}:
        raise Problem("VPN policy-rule priorities 5100-5102 are in use. Check other VPN software.")


def add_rules(base):
    for spec in rule_specs(base):
        cmd("ip", "-4", "rule", "add", *spec)


def remove_rules(base):
    for spec in reversed(rule_specs(base)):
        if spec[1] in occupied():
            # Include the full selector. Never delete a foreign rule by priority.
            cmd("ip", "-4", "rule", "del", *spec)


def set_gate(online, excluded=(), index=None):
    name = f"inet {TABLE}"
    lines = [f"flush set {name} {s}" for s in ("vpn_out", "vpn_indices", "vpn_exclude")]
    if online:
        if excluded:
            elements = ", ".join(str(ipaddress.IPv4Network(net)) for net in excluded)
            lines.append(f"add element {name} vpn_exclude {{ {elements} }}")
        lines.append(f'add element {name} vpn_out {{ "{TUN}" timeout 35s }}')
        # An iface_index key is numeric. nft can also resolve the interface
        # name to the current numeric index when used by a standalone check.
        key = f'"{TUN}"' if index is None else str(int(index))
        lines.append(f"add element {name} vpn_indices {{ {key} timeout 35s }}")
    cmd("nft", "-f", "-", data="\n".join(lines) + "\n")


def ts_status():
    try:
        value = json.loads(cmd("tailscale", "status", "--json", timeout=4))
        if value.get("BackendState") == "Running" and value.get("Self", {}).get("ID"):
            return value
    except (Problem, TypeError, ValueError, AttributeError):
        pass
    raise Problem("Start Tailscale and sign the Cardputer into your home tailnet.")


def peer_for(value, addr):
    return next(
        (p for p in (value.get("Peer") or {}).values() if addr in (p.get("TailscaleIPs") or [])),
        {},
    )


def excluded_routes(value, home_id):
    # A more-specific advertised subnet may be served by a different tailnet peer.
    # Keep those destinations out of the home tunnel, even if accepted on this Pi.
    routes = []
    for peer in (value.get("Peer") or {}).values():
        if peer.get("ID") == home_id:
            continue
        for prefix in (peer.get("PrimaryRoutes") or []) + (peer.get("AllowedIPs") or []):
            net = ipaddress.ip_network(prefix)
            if net.version == 4 and net.prefixlen and not net.subnet_of(TAILNET):
                routes.append(net)
    return list(ipaddress.collapse_addresses(routes))


def prefs(changes=None):
    # Use the daemon's supported masked preference update for exactly the selected
    # exit node. The full preference object must never be written to the journal.
    args = [
        "curl",
        "-q",
        "--noproxy",
        "*",
        "--silent",
        "--fail",
        "--max-time",
        "4",
        "--unix-socket",
        "/var/run/tailscale/tailscaled.sock",
    ]
    body = None
    if changes is not None:
        patch = {key: changes[key] for key in ("ExitNodeID", "ExitNodeIP")}
        # Explicit manual selection implicitly disables automatic selection.
        # Setting AutoExitNodeSet=true with an empty expression instead can
        # clear a manual target when the old auto choice was unresolved.
        if changes.get("AutoExitNode"):
            patch["AutoExitNode"] = changes["AutoExitNode"]
        body = json.dumps(dict(patch, **{key + "Set": True for key in patch}))
        args += [
            "--request",
            "PATCH",
            "--header",
            "Content-Type: application/json",
            "--data-binary",
            "@-",
        ]
    try:
        raw = cmd(*args, "http://local-tailscaled.sock/localapi/v0/prefs", data=body)
        value = json.loads(raw)
        if not all(key in value for key in ("ExitNodeID", "ExitNodeIP")):
            raise ValueError("Unknown preference format")
        selection = {key: value.get(key) or "" for key in PREF_FIELDS}
        if not all(isinstance(v, str) for v in selection.values()):
            raise ValueError("Unknown exit node type")
        return selection
    except (Problem, ValueError, TypeError, AttributeError):
        raise Problem("Could not read or update the local Tailscale exit-node settings.") from None


def target(addr):
    try:
        if ipaddress.IPv4Address(addr) not in TAILNET:
            raise ValueError
    except (TypeError, ValueError):
        raise Problem("Enter the home exit node's 100.x Tailscale IPv4 address.") from None
    state = ts_status()
    peer = peer_for(state, addr)
    if not peer.get("ExitNodeOption") or not peer.get("ID"):
        raise Problem("Home PC must advertise an approved exit node in this tailnet.")
    return state["Self"]["ID"], peer["ID"]


def prepare(addr, base):
    local_id, peer_id = target(addr)
    check_rules_free(base)
    previous = prefs()
    selected = {"ExitNodeID": peer_id, "ExitNodeIP": "", "AutoExitNode": ""}
    boot = read(BOOT)
    if not boot:
        raise Problem("Cannot identify this boot to safely restore VPN settings.")
    return {
        "base": base,
        "self_id": local_id,
        "boot": boot,
        "prior": previous,
        "selected": selected,
    }


def activate(journal, record):
    selected = journal["selected"]
    record(vpn=journal)
    add_rules(journal["base"])
    if journal["prior"] != selected and prefs(selected) != selected:
        raise Problem("Tailscale did not select the requested home exit node. Check tailnet policy.")
    return journal


def connect(addr, base, record):
    return activate(prepare(addr, base), record)


def expected_exit(state, addr, expected_id):
    peer = peer_for(state, addr)
    active = state.get("ExitNodeStatus") or {}
    return bool(
        peer.get("ExitNodeOption")
        and active.get("ID") == peer.get("ID")
        and active.get("Online")
        and (expected_id is None or expected_id == active.get("ID"))
    )


def replacement_ready(addr, base, journal, index):
    """Inspect routes without assuming ingress IP forwarding is already enabled."""
    try:
        state = ts_status()
        if state["Self"]["ID"] != journal["self_id"] or not expected_exit(
            state, addr, journal["selected"]["ExitNodeID"]
        ):
            return False
        links = json.loads(ask("ip", "-details", "-j", "-4", "address", "show", "dev", TUN))
        link = links[0]
        kind = link["linkinfo"]
        addresses = {a["local"] for a in link["addr_info"] if a.get("family") == "inet"}
        return bool(
            str(link["ifindex"]) == index
            and link["ifname"] == TUN
            and kind["info_kind"] == "tun"
            and kind["info_data"]["type"] == "tun"
            and addresses.intersection(state["Self"].get("TailscaleIPs") or [])
            and route_dev("1.1.1.1", "from", base + ".20", "iif", BR) == TUN
            and route_dev(base + ".20") == BR
        )
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, Problem):
        return False


def connected(addr, base, expected_id=None, index=None):
    good = False
    excluded = []
    try:
        state = ts_status()
        active = state.get("ExitNodeStatus") or {}
        if (
            expected_exit(state, addr, expected_id)
            and route_dev("1.1.1.1", "from", base + ".20", "iif", BR) == TUN
            and route_dev(base + ".20", "from", "1.1.1.1", "iif", TUN) == BR
        ):
            excluded = excluded_routes(state, active["ID"])
            good = True
    except (Problem, TypeError, ValueError, AttributeError):
        pass
    if good and index is not None:
        set_gate(True, excluded, index)
    else:
        set_gate(good, excluded)
    return good


def restore(journal):
    errors = []
    if read(BOOT) == journal["boot"]:
        try:
            remove_rules(journal["base"])
        except Problem:
            errors.append("VPN policy rules")
    try:
        if journal["prior"] != journal["selected"]:
            current = ts_status()
            if current["Self"]["ID"] != journal["self_id"]:
                return errors + ["original Tailscale profile"]
            if prefs() == journal["selected"]:
                prior = journal["prior"]
                restored = prefs(prior)
                # In automatic mode the daemon owns the currently chosen ID.
                auto_restored = (
                    prior["AutoExitNode"] and prior["AutoExitNode"] == restored["AutoExitNode"]
                )
                if restored != prior and not auto_restored:
                    return errors + ["Tailscale preference verification"]
    except Problem:
        errors.append("Tailscale exit node")
    return errors
