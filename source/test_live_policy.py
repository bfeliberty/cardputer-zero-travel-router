"""Exercise live policy changes with the normal private LAN already running."""

import unittest
from contextlib import ExitStack
from unittest.mock import PropertyMock, patch

import live_control
import router as r
import test_router


class LivePolicyTests(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = test_router.SimulatedService()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.session = r.Session()
        self.config = fixture.a.c
        self.session.setup(self.config)
        self.home = "100.70.1.5"
        self.base = "192.168.73"
        self.bridge = fixture.root / r.BR
        self.lease = fixture.root / "leases"
        self.lease.write_text("sample lease")
        self.ap = self.session.kids[0]
        self.tun = fixture.root / "tailscale0"
        self.tun.mkdir()
        (self.tun / "forwarding").write_text("0")
        self.events = []
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(r.vpn, "underlay", return_value=True))
        self.stack.enter_context(patch.object(r.vpn, "target", return_value=("pi", "pc")))
        self.stack.enter_context(patch.object(r.vpn, "prepare", side_effect=self.prepare))
        self.stack.enter_context(patch.object(r.vpn, "activate", side_effect=self.activate))
        self.stack.enter_context(patch.object(r.vpn, "restore", side_effect=self.restore))
        self.stack.enter_context(
            patch.object(r.vpn, "set_gate", side_effect=lambda *_: self.events.append("close gate"))
        )
        existing_cmd = r.cmd

        def command(*args, **kw):
            if args[:2] == ("nft", "-f"):
                self.events.append(kw["data"])
            return existing_cmd(*args, **kw)

        self.stack.enter_context(patch.object(r, "cmd", side_effect=command))

    def prepare(self, addr, base):
        self.events.append("plan")
        return {"selected": {"ExitNodeID": addr}}

    def activate(self, journal, record):
        record(vpn=journal)
        self.events.append("activate")

    def restore(self, journal):
        self.events.append("restore")
        return []

    def apply(self, **changes):
        desired = dict(live_control.policy(self.config), **changes)
        return self.session.apply_policy(self.config, "wlan1", self.base, desired)

    def check_lan(self):
        self.assertEqual(self.session.kids[0], self.ap)
        self.ap.terminate.assert_not_called()
        self.assertTrue(self.bridge.exists())
        self.assertEqual(self.lease.read_text(), "sample lease")

    def test_roundtrip_block_before_activation_and_direct_last(self):
        dns = self.session.kids[-1]
        self.assertIn("DHCP", self.apply(vpn=True, exit_node=self.home))
        self.assertIn("vpn_out", self.events[1])
        self.assertIn("dns_transition", self.events[1])
        self.assertIn("usb_guard", self.events[1])
        self.assertNotIn('oifname "wlan1" ip saddr', self.events[1])
        self.assertLess(self.events.index("plan"), self.events.index("activate"))
        dns.terminate.assert_called_once()
        self.assertIn("--port=0", self.session.dns)
        self.assertEqual((self.tun / "forwarding").read_text(), "1")
        self.assertEqual((self.fixture.root / "wlan1/forwarding").read_text(), "0")
        self.assertEqual(self.session.s["vpn"]["selected"]["ExitNodeID"], self.home)
        self.check_lan()
        self.events.clear()
        self.apply(vpn=False)
        self.assertEqual(self.events[:2], ["close gate", "restore"])
        self.assertIn('oifname "wlan1" ip saddr', self.events[-1])
        self.assertNotIn("--port=0", self.session.dns)
        self.assertFalse(r.VPN_JOURNAL.exists())
        self.assertEqual((self.tun / "forwarding").read_text(), "0")
        self.check_lan()
        self.assertEqual(self.session.close(), [])

    def test_failed_preflight_does_not_commit(self):
        with (
            patch.object(r.vpn, "prepare", side_effect=r.Problem("Sign in")),
            self.assertRaisesRegex(r.Problem, "Sign in"),
        ):
            self.apply(vpn=True, exit_node=self.home)
        self.assertEqual(self.events, [])
        self.assertFalse(self.session.home_vpn)
        self.check_lan()

    def test_direct_filtered_and_vpn_rebuild_only_the_published_browser_port(self):
        # The saved setting can differ from the listening socket during a retry.
        self.config["share_port"] = 8181
        with patch.object(type(self.session.files), "published_port", new_callable=PropertyMock) as bound:
            bound.return_value = 8081
            for change in ({"ad_block": True}, {"vpn": True, "exit_node": self.home}, {"vpn": False}):
                with self.subTest(change=change):
                    self.events.clear()
                    self.apply(**change)
                    policies = [event for event in self.events if "chain private_input" in event]
                    self.assertEqual(len(policies), 1)
                    policy = policies[0]
                    self.assertIn("set file_ports { type inet_service; elements = { 8081 }; }", policy)
                    self.assertNotIn("8181", policy)
                    self.assertIn('iifname "tr-lan" ip saddr 192.168.73.0/24 ip daddr 192.168.73.1 tcp dport @file_ports accept', policy)
                    self.assertIn('iifname "wlan1" drop', policy)
                    self.check_lan()
            bound.return_value = None
            self.events.clear()
            self.apply(ad_block=False)
            self.assertIn("set file_ports { type inet_service; }", self.events[0])
            self.assertNotIn("8081", self.events[0])

    def test_failed_activation_stays_blocked_can_retry_and_stop(self):
        def fail(journal, record):
            record(vpn=journal)
            raise r.Problem("denied by Tailscale")

        with (
            patch.object(r.vpn, "activate", side_effect=fail),
            self.assertRaisesRegex(r.Problem, "VPN blocked"),
        ):
            self.apply(vpn=True, exit_node=self.home)
        self.assertTrue(self.config["vpn"])
        self.assertIn("--port=0", self.session.dns)
        self.assertTrue(self.session.policy_error)
        self.assertFalse(any('oifname "wlan1" ip saddr' in e for e in self.events))
        self.check_lan()
        self.apply(vpn=True)
        self.assertIn("restore", self.events)
        self.assertFalse(self.session.policy_error)
        self.assertEqual(self.session.close(), [])

    def test_switch_home_exit_without_opening_direct_path(self):
        self.apply(vpn=True, exit_node=self.home)
        before = self.session.kids[-1]
        self.events.clear()
        self.apply(exit_node="100.88.1.6")
        self.assertIn("vpn_out", self.events[0])
        self.assertEqual(self.events[1:], ["restore", "plan", "activate"])
        self.assertEqual(self.session.s["vpn"]["selected"]["ExitNodeID"], "100.88.1.6")
        self.assertIs(before, self.session.kids[-1])
        self.check_lan()

    def test_failed_nft_transaction_keeps_original_direct_policy(self):
        with (
            patch.object(r, "replace_policy", side_effect=r.Problem("nft failed")),
            self.assertRaisesRegex(r.Problem, "nft failed"),
        ):
            self.apply(vpn=True, exit_node=self.home)
        self.assertFalse(self.config["vpn"])
        self.assertFalse(self.session.s["vpn_mode"])
        self.assertEqual(self.events, ["plan"])
        self.check_lan()

    def test_dhcp_failure_after_gate_commit_cannot_be_reported_as_ordinary_error(self):
        with (
            patch.object(r, "start_child", side_effect=OSError("failed to spawn")),
            self.assertRaises(r.FatalPolicyError),
        ):
            self.apply(vpn=True, exit_node=self.home)
        self.assertTrue(self.session.s["vpn_mode"])
        self.assertTrue(self.config["vpn"])
        self.assertNotIn("activate", self.events)
        self.assertFalse(any('oifname "wlan1" ip saddr' in event for event in self.events))
        self.assertEqual(self.session.close(), [])

    def test_direct_route_unavailable_keeps_vpn_gate_closed(self):
        self.apply(vpn=True, exit_node=self.home)
        prior_dns = self.session.dns
        self.events.clear()
        with (
            patch.object(r, "route", return_value=False),
            self.assertRaisesRegex(r.Problem, "internet paused"),
        ):
            self.apply(vpn=False)
        self.assertTrue(self.config["vpn"])
        self.assertTrue(self.session.policy_error)
        self.assertEqual(self.session.dns, prior_dns)
        self.assertEqual(self.events, ["close gate", "restore"])
        self.check_lan()

    def test_dns_only_and_offline_preferences(self):
        initial = self.session.kids[-1]
        self.apply(exit_node=self.home, check=False)
        initial.terminate.assert_not_called()
        self.assertEqual(self.events, [])
        self.apply(ad_block=True)
        initial.terminate.assert_called_once()
        filtered = self.session.kids[-1]
        self.assertIn("--dhcp-option=6,94.140.14.14,94.140.15.15", self.session.dns)
        self.apply(vpn=True)
        self.assertIs(self.session.kids[-1], filtered)
        self.apply(ad_block=False)
        self.assertIn("--dhcp-option=6,1.1.1.1,1.0.0.1", self.session.dns)
        self.check_lan()

    def test_usb_change_refuses_route_switch_without_touching_peer(self):
        self.session.usb.deadline = 123
        with self.assertRaisesRegex(r.Problem, "USB input is recovering"):
            self.apply(vpn=True, exit_node=self.home)
        self.assertEqual(self.events, [])
        self.check_lan()

    def test_dns_and_check_switches_keep_failed_vpn_blocked_without_reactivation(self):
        with (
            patch.object(r.vpn, "activate", side_effect=r.Problem("unavailable")),
            self.assertRaises(r.Problem),
        ):
            self.apply(vpn=True, exit_node=self.home)
        self.events.clear()
        with patch.object(r.vpn, "target", side_effect=AssertionError("unrequested route change")):
            self.apply(ad_block=True)
            self.apply(check=False)
        self.assertTrue(self.session.policy_error)
        self.assertTrue(self.config["vpn"])
        self.assertEqual(self.events, [])
        self.assertIn("--dhcp-option=6,94.140.14.14,94.140.15.15", self.session.dns)
        self.check_lan()

    def test_tunnel_replacement_closed_until_verified_then_recorded_once(self):
        index = self.tun / "ifindex"
        forward = self.tun / "forwarding"
        index.write_text("12")
        self.apply(vpn=True, exit_node=self.home)
        self.events.clear()
        index.write_text("14")
        forward.write_text("0")
        with (
            patch.object(r.vpn, "replacement_ready", side_effect=[False, True]) as ready,
            patch.object(r.vpn, "connected", return_value=True) as open_gate,
        ):
            self.assertFalse(self.session.tunnel_online(self.config, self.base, True))
            self.assertEqual(forward.read_text(), "0")
            open_gate.assert_not_called()
            self.assertTrue(self.session.tunnel_online(self.config, self.base, True))
            self.assertEqual(forward.read_text(), "1")
            self.assertEqual(r.get(r.STATE)["indices"]["tailscale0"], "14")
            self.assertEqual(r.get(r.STATE)["forward"]["tailscale0"], "0")
            open_gate.assert_called_once_with(self.home, self.base, self.home, "14")
            self.assertEqual(self.events, ["close gate", "close gate"])
            forward.write_text("0")
            self.assertFalse(self.session.tunnel_online(self.config, self.base, True))
            self.assertEqual(ready.call_count, 2)
            self.assertEqual(forward.read_text(), "0")
            index.unlink()
            self.assertFalse(self.session.tunnel_online(self.config, self.base, True))
            self.assertEqual(open_gate.call_count, 1)

    def test_replacement_verifies_kind_address_identity_and_private_return(self):
        state = {
            "Self": {"ID": "pi", "TailscaleIPs": ["100.64.1.1"]},
            "Peer": {"key": {"ID": "home", "TailscaleIPs": [self.home], "ExitNodeOption": True}},
            "ExitNodeStatus": {"ID": "home", "Online": True},
        }
        link = {
            "ifindex": 14,
            "ifname": "tailscale0",
            "linkinfo": {"info_kind": "tun", "info_data": {"type": "tun"}},
            "addr_info": [{"family": "inet", "local": "100.64.1.1"}],
        }
        journal = {"self_id": "pi", "selected": {"ExitNodeID": "home"}}
        import json

        with (
            patch.object(r.vpn, "ts_status", return_value=state),
            patch.object(r.vpn, "ask", side_effect=lambda *args: json.dumps([link])),
            patch.object(r.vpn, "route_dev", side_effect=["tailscale0", r.BR, "tailscale0", "wlan1"]),
        ):
            self.assertTrue(r.vpn.replacement_ready(self.home, self.base, journal, "14"))
            self.assertFalse(r.vpn.replacement_ready(self.home, self.base, journal, "14"))
            self.assertFalse(r.vpn.replacement_ready(self.home, self.base, journal, "15"))
            link["linkinfo"]["info_kind"] = "veth"
            self.assertFalse(r.vpn.replacement_ready(self.home, self.base, journal, "14"))
            link["linkinfo"]["info_kind"] = "tun"
            link["addr_info"][0]["local"] = "100.70.3.8"
            self.assertFalse(r.vpn.replacement_ready(self.home, self.base, journal, "14"))
            state["ExitNodeStatus"]["Online"] = False
            self.assertFalse(r.vpn.replacement_ready(self.home, self.base, journal, "14"))
