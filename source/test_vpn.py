"""VPN security boundary, initial activation, state transitions and rollback."""

import json
import unittest
from unittest.mock import Mock, call, patch

import vpn
from core import Problem
from router import dns_args

BASE = "192.168.73"
IP = "100.83.2.9"
OLD = {"ExitNodeID": "", "ExitNodeIP": "", "AutoExitNode": ""}
USE = dict(OLD, ExitNodeID="node-home")


def node_status():
    return {
        "BackendState": "Running",
        "Self": {"ID": "cardputer"},
        "ExitNodeStatus": {"ID": "node-home", "Online": True},
        "Peer": {"key": {"ID": "node-home", "TailscaleIPs": [IP], "ExitNodeOption": True}},
    }


class VpnIsolation(unittest.TestCase):
    def test_vpn_rules_have_no_physical_egress(self):
        rules = vpn.firewall("wlan1", BASE)
        self.assertNotIn('oifname "wlan1"', rules)
        for text in (
            "oifname @vpn_out ip saddr 192.168.73.0/24",
            'iifname "tr-lan" drop',
            "ip daddr @vpn_exclude drop",
            'oifname "tailscale0" ip saddr 192.168.73.0/24 masquerade',
            "ip daddr 100.64.0.0/10 drop",
        ):
            self.assertIn(text, rules)
        self.assertNotIn("dport 53 accept", rules)
        with self.assertRaises(Problem):
            vpn.firewall("bad dev", BASE)

    def test_dns_proxy_fallback_removed(self):
        for servers in ("10.0.0.1", ""):
            args = vpn.dhcp(dns_args("wlan1", BASE, servers))
            self.assertIn("--port=0", args)
            self.assertIn("--no-resolv", args)
            self.assertFalse(any(arg.startswith("--server=") for arg in args))
            self.assertEqual(
                [a for a in args if a.startswith("--dhcp-option=6,")],
                ["--dhcp-option=6,1.1.1.1,1.0.0.1"],
            )

    def test_rules_add_delete_idempotent_and_partial_install(self):
        owned = {}

        def ip(*args):
            self.assertEqual(args[:3], ("ip", "-4", "rule"))
            if args[3] == "show":
                return "\n".join(key + ": from all" for key in owned)
            spec = args[4:]
            if args[3] == "add":
                self.assertNotIn(spec[1], owned)
                owned[spec[1]] = spec
            else:
                self.assertEqual(owned[spec[1]], spec)
                del owned[spec[1]]
            return ""

        with patch.object(vpn, "cmd", side_effect=ip):
            vpn.check_rules_free(BASE)
            vpn.add_rules(BASE)
            with self.assertRaises(Problem):
                vpn.check_rules_free(BASE)
            del owned["5101"]  # an interrupted cleanup or separate removal
            vpn.remove_rules(BASE)
            vpn.remove_rules(BASE)
            self.assertFalse(owned)

    def test_lost_tunnel_cannot_fall_through_to_wan(self):
        specs = vpn.rule_specs(BASE)
        self.assertIn(("priority", "5101", "iif", "tr-lan", "lookup", "52"), specs)
        self.assertIn(("priority", "5102", "iif", "tr-lan", "unreachable"), specs)
        self.assertIn("192.168.73.0/24", specs[0])
        with patch.object(vpn, "cmd") as cmd:
            vpn.set_gate(False)
            self.assertNotIn("add element", cmd.call_args.kwargs["data"])
            vpn.set_gate(True, ["10.0.0.0/8"])
            batch = cmd.call_args.kwargs["data"]
            self.assertIn('vpn_out { "tailscale0" timeout 35s }', batch)
            self.assertIn("vpn_exclude { 10.0.0.0/8 }", batch)

    def test_gate_checks_peer_route_and_return(self):
        value = node_status()
        value["Peer"]["another"] = {
            "ID": "other",
            "AllowedIPs": ["100.64.1.1/32", "::/0", "0.0.0.0/0"],
            "PrimaryRoutes": ["10.7.0.0/24"],
        }
        with (
            patch.object(vpn, "ts_status", return_value=value),
            patch.object(
                vpn, "route_dev", side_effect=["tailscale0", "tr-lan", "tailscale0", "wlan1", "wlan1"]
            ),
            patch.object(vpn, "set_gate") as gate,
        ):
            self.assertTrue(vpn.connected(IP, BASE, "node-home"))
            self.assertEqual([str(n) for n in gate.call_args.args[1]], ["10.7.0.0/24"])
            self.assertFalse(vpn.connected(IP, BASE))
            self.assertFalse(vpn.connected(IP, BASE))
            self.assertFalse(vpn.connected(IP, BASE, "a-different-home"))
            value["ExitNodeStatus"]["Online"] = False
            self.assertFalse(vpn.connected(IP, BASE))
            value["ExitNodeStatus"] = {"ID": "other", "Online": True}
            self.assertFalse(vpn.connected(IP, BASE))
            self.assertEqual(gate.call_args.args, (False, []))
        with (
            patch.object(vpn, "ts_status", side_effect=Problem("daemon")),
            patch.object(vpn, "set_gate") as gate,
        ):
            self.assertFalse(vpn.connected(IP, BASE))
            gate.assert_called_once_with(False, [])

    def test_prefs_only_reads_exit_settings_and_limits_patch(self):
        raw = json.dumps(
            {"ExitNodeID": "", "ExitNodeIP": "", "Persist": {"PrivateNodeKey": "unused marker"}}
        )
        with patch.object(vpn, "cmd", return_value=raw) as cmd:
            self.assertEqual(vpn.prefs(), OLD)
            self.assertEqual(vpn.prefs(USE), OLD)
            payload = json.loads(cmd.call_args.kwargs["data"])
            self.assertEqual(
                set(payload), {"ExitNodeID", "ExitNodeIDSet", "ExitNodeIP", "ExitNodeIPSet"}
            )
            vpn.prefs(dict(USE, AutoExitNode="any"))
            auto = json.loads(cmd.call_args.kwargs["data"])
            self.assertTrue(auto["AutoExitNodeSet"])
            self.assertEqual(auto["AutoExitNode"], "any")
            self.assertIn("--unix-socket", cmd.call_args.args)
            self.assertNotIn("Persist", payload)
        with patch.object(vpn, "cmd", return_value="{}"), self.assertRaises(Problem):
            vpn.prefs()

    def test_journal_precedes_rules_and_exit_selection(self):
        events = []

        def prefs(value=None):
            if value is not None:
                events.append("set")
                return value
            return OLD

        def save(**state):
            self.assertEqual(state["vpn"]["prior"], OLD)
            events.append("save")

        with (
            patch.object(vpn, "prefs", side_effect=prefs),
            patch.object(vpn, "read", return_value="boot"),
            patch.object(vpn, "ts_status", return_value=node_status()),
            patch.object(vpn, "check_rules_free"),
            patch.object(vpn, "add_rules", side_effect=lambda _: events.append("rules")),
        ):
            state = vpn.connect(IP, BASE, save)
            self.assertEqual(events, ["save", "rules", "set"])
            self.assertEqual(state["self_id"], "cardputer")
            self.assertEqual(state["selected"], USE)
        with patch.object(vpn, "ts_status", return_value=node_status()), self.assertRaises(Problem):
            vpn.connect("100.65.0.4", BASE, Mock())

    def test_restore_owns_only_its_changes(self):
        journal = {"base": BASE, "boot": "a", "self_id": "cardputer", "prior": OLD, "selected": USE}
        other = dict(OLD, ExitNodeID="new-owner")
        with (
            patch.object(vpn, "ts_status", return_value=node_status()),
            patch.object(vpn, "read", return_value="b"),
            patch.object(vpn, "remove_rules") as rules,
            patch.object(vpn, "prefs", side_effect=[USE, OLD, other, OLD]) as prefs,
        ):
            for _ in range(3):
                self.assertEqual(vpn.restore(journal), [])
            self.assertEqual(prefs.call_args_list, [call(), call(OLD), call(), call()])
            rules.assert_not_called()
        with (
            patch.object(vpn, "read", return_value="a"),
            patch.object(vpn, "remove_rules") as rules,
            patch.object(vpn, "ts_status", return_value={"Self": {"ID": "other-account"}}),
            patch.object(vpn, "prefs") as prefs,
        ):
            self.assertTrue(vpn.restore(journal))
            prefs.assert_not_called()
            rules.assert_called_once_with(BASE)


if __name__ == "__main__":
    unittest.main()
