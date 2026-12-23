"""Ethernet-to-AP service lifecycle exercised with scoped Linux I/O fixtures."""

import unittest
from unittest.mock import patch

import core
import router
import test_router


class EthernetBridgeService(unittest.TestCase):
    def setUp(self):
        self.world = test_router.SimulatedService()
        self.world.setUp()
        self.addCleanup(self.world.doCleanups)
        self.config = self.world.a.c
        self.config.update(wan="eth0", ap="wlan1", wire="", network_mode="bridge",
                           vpn=True, exit_node="100.64.1.2", ad_block=True, check=True)
        for name in ("eth0", "wlan1"):
            (self.world.root / name / "carrier").write_text("1")
        self.session = router.Session()

    def block_private_routing(self):
        # Fail immediately if a saved private-router preference reaches a
        # routed-mode operation. Ordinary host networking need not supply
        # an IPv4 gateway or WAN DNS just to bridge Ethernet frames.
        forbidden = AssertionError("private-router operation invoked in bridge mode")
        for name in ("policy_rules", "dns_args", "home_internet", "internet"):
            self.enterContext(patch.object(router, name, side_effect=forbidden))
        self.enterContext(patch.object(router.vpn, "connect", side_effect=forbidden))
        self.enterContext(patch.object(router.Session, "enable_forwarding", side_effect=forbidden))

    def test_bridge_owns_two_ports_and_no_private_gateway_or_policy(self):
        self.block_private_routing()
        device = router.link
        def unnumbered(name, wifi=True):
            return {**device(name, wifi), "ip": ""}
        with patch.object(router, "link", side_effect=unnumbered), patch.object(
            router, "route", side_effect=AssertionError("bridge required host default route")
        ):
            snapshot = self.start_bridge()
        self.assertEqual(snapshot["network_mode"], "bridge")
        self.assertEqual((snapshot["wan"], snapshot["ap"], snapshot["wire"]), ("eth0", "wlan1", ""))
        self.assertEqual(snapshot["gateway"], "")
        self.assertFalse(snapshot["policy"]["vpn"])
        self.assertFalse(snapshot["policy"]["ad_block"])
        self.assertFalse(snapshot["policy"]["check"])
        self.assertFalse(snapshot["policy"]["exit_node"])
        record = core.get(router.STATE)
        self.assertTrue(record["bridge"])
        owner = record["bridge_mac"]
        self.assertRegex(owner, r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")
        self.assertEqual(int(owner[:2], 16) & 3, 2)
        self.assertEqual((router.SYS / core.BR / "address").read_text(), owner)
        self.assertFalse(any(args[:6] == ("ip", "link", "set", "dev", core.BR, "address")
                             for args in self.world.log))
        self.assertEqual(set(record["network"]), {"eth0", "wlan1"})
        self.assertFalse(record.get("firewall"))
        self.assertFalse(record.get("forward"))
        self.assertFalse(router.VPN_JOURNAL.exists())
        self.assertFalse(self.session.home_vpn)
        self.assertFalse(self.session.ad_block)
        self.assertIn(("ip", "link", "set", "eth0", "master", core.BR), self.world.log)
        self.assertIn("bridge=" + core.BR, router.HOST.read_text())
        self.assertIn("interface=wlan1", router.HOST.read_text())
        self.assertEqual([cmd[0] for cmd, _ in self.world.kids], ["hostapd"])
        self.assertFalse(any(args[:3] == ("ip", "addr", "add") or args[:2] == ("nft", "-f")
                             for args in self.world.log))
        self.assertEqual(self.session.close(), [])
        self.assertFalse((router.SYS / core.BR).exists())
        self.assertFalse(router.STATE.exists())
        self.assertFalse(self.world.released & {"eth0", "wlan1"})

    def test_hotspot_failure_releases_ports_and_cleanup_can_be_retried(self):
        self.block_private_routing()
        with patch.object(router, "start_child", side_effect=core.Problem("AP failed")), self.assertRaisesRegex(
            core.Problem, "AP failed"
        ):
            self.session.setup(self.config)
        self.assertTrue(router.STATE.exists())
        self.assertNotIn(("ip", "link", "set", "eth0", "master", core.BR), self.world.log)
        self.assertEqual(self.session.close(), [])
        self.assertEqual(router.restore(), [])
        self.assertFalse(router.HOST.exists())
        self.assertFalse(router.STATE.exists())
        self.assertFalse((router.SYS / core.BR).exists())
        self.assertFalse(self.world.owned)
        self.assertFalse(self.world.released & {"eth0", "wlan1"})

    def test_existing_name_wins_create_race(self):
        bridge = router.SYS / core.BR
        command = router.cmd
        def race(*args, **kw):
            if args[:4] == ("ip", "link", "add", "name"):
                bridge.mkdir()
                (bridge / "address").write_text("00:11:22:33:44:55")
                raise core.Problem("device already exists")
            return command(*args, **kw)
        with patch.object(router, "cmd", side_effect=race), self.assertRaisesRegex(core.Problem, "already exists"):
            self.session.setup(self.config)
        self.assertEqual(self.session.close(), [])
        self.assertEqual((bridge / "address").read_text(), "00:11:22:33:44:55")
        self.assertFalse(router.STATE.exists())
        self.assertFalse(self.world.released & {"eth0", "wlan1"})

    def test_replaced_bridge_survives_poststop(self):
        bridge = router.SYS / core.BR
        self.start_bridge()
        (bridge / "address").write_text("00:11:22:33:44:55")
        self.assertEqual(self.session.close(), [])
        self.assertEqual((bridge / "address").read_text(), "00:11:22:33:44:55")
        self.assertNotIn(("ip", "link", "delete", core.BR, "type", "bridge"), self.world.log)

    def test_unnumbered_check_runs_before_ethernet_and_while_active(self):
        command = router.cmd
        for before_attach in (True, False):
            with self.subTest(before_attach=before_attach):
                self.world.log.clear()
                self.session = router.Session()
                attach = ("ip", "link", "set", "eth0", "master", core.BR)
                def address(*args, **kw):
                    if args == ("ip", "-j", "address", "show", "dev", core.BR):
                        if before_attach or attach in self.world.log:
                            return '[{"addr_info":[{"family":"inet","local":"10.1.2.3"}]}]'
                    return command(*args, **kw)
                with patch.object(router, "cmd", side_effect=address), patch.object(
                    router, "stop", False
                ), self.assertRaisesRegex(core.Problem, "address"):
                    self.session.setup(self.config)
                self.assertEqual(attach in self.world.log, not before_attach)
                self.assertEqual(self.session.close(), [])
                self.assertFalse(router.STATE.exists())

    def test_deferred_vpn_recovery_is_untouched_by_bridge_and_poststop(self):
        journal = {"saved": "earlier private router session"}
        core.save(router.VPN_JOURNAL, journal)
        core.save(router.REQUEST, self.config)
        with patch.object(router, "restore_vpn", side_effect=AssertionError("changed VPN")), patch.object(
            router.sys, "argv", ["router.py"]
        ), patch.object(router.signal, "signal"), patch.object(router.Session, "monitor_bridge") as live:
            router.run_service()
            live.assert_called_once()
            self.assertEqual(core.get(router.STATUS)["phase"], "Idle")
            with patch.object(router.sys, "argv", ["router.py", "--restore"]):
                router.run_service()
        self.assertEqual(core.get(router.VPN_JOURNAL), journal)
        self.assertEqual(core.get(router.STATUS)["network_mode"], "bridge")

    def test_unplugged_ethernet_and_busy_ethernet_do_not_touch_existing_ports(self):
        self.world.a.d["eth0"]["carrier"] = False
        with self.assertRaises(core.Problem):
            self.session.setup(self.config)
        self.world.a.d["eth0"]["carrier"] = True
        (router.SYS / "eth0" / "master").mkdir()
        with self.assertRaises(core.Problem):
            self.session.setup(self.config)
        self.assertFalse(self.world.kids)
        self.assertFalse(self.world.released)
        self.assertFalse((router.SYS / core.BR).exists())
        self.assertFalse(self.world.owned)

    def start_bridge(self):
        frames = []
        def observe(phase, message="", **info):
            if phase == "Running":
                frames.append(info)
                router.stop = True
        with patch.object(router, "stop", False), patch.object(router, "status", side_effect=observe), patch.object(
            router, "clients", return_value=[]
        ) as clients:
            self.session.setup(self.config)
        self.assertEqual(len(frames), 1)
        clients.assert_called_once_with("wlan1", "", bridged=True)
        return frames[0]
