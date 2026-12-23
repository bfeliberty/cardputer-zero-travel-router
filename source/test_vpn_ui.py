"""Home VPN settings, selection and status on the Cardputer display."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import core
from preview import demo


class HomeVpnUI(unittest.TestCase):
    def setUp(self):
        self.ui = demo()
        self.ui.s = {"phase": "Idle"}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = patch.object(app, "CONFIG", Path(folder.name) / "config.json")
        config.start()
        self.addCleanup(config.stop)

    def test_scheme_is_persistent_and_redraws_live_and_idle(self):
        from PIL import ImageColor
        from screen import BG, SCHEMES
        self.assertEqual(self.ui.c["theme"], "Teal")
        for phase in ("Idle","Running"):
            self.ui.s["phase"] = phase
            self.ui.root("setup")
            self.ui.pos = [r[0] for r in self.ui.menu()[1]].index("Color scheme")
            self.ui.select()
            scheme=self.ui.c["theme"]
            self.assertEqual(app.load_config()["theme"],scheme)
            self.assertEqual(self.ui.draw().getpixel((0,0)),ImageColor.getrgb(SCHEMES[scheme][BG]))

    def test_directional_settings_in_both_directions(self):
        from board import KEY_LEFT, KEY_RIGHT, Key
        ui=self.ui
        ui.root("setup")
        ui.pos = [r[0] for r in ui.menu()[1]].index("Color scheme")
        ui.key(Key(0,"z"))
        self.assertEqual(ui.c["theme"],"Original")
        ui.key(Key(KEY_RIGHT,None))
        self.assertEqual(ui.c["theme"],"Teal")
        ui.pos = [r[0] for r in ui.menu()[1]].index("Internet checks")
        before=ui.c["check"]
        ui.key(Key(KEY_LEFT,None))
        self.assertNotEqual(before,ui.c["check"])
        ui.key(Key(0,"c"))
        self.assertEqual(before,ui.c["check"])
        ui.root("setup",3)
        ui.key(Key(0,"z"))
        self.assertEqual((ui.page,ui.pos),("setup",3))

    def test_old_settings_upgrade_and_validate(self):
        previous = {"ssid": "original", "key": "kept-secret", "check": True, "band": "2.4"}
        core.save(app.CONFIG, previous)
        prefs = app.load_config()
        self.assertEqual(prefs, {**previous, "network_mode": "router", "vpn": False, "exit_node": "",
                                 "share_mode": "off", "share_folder": {}, "share_port": 8080})
        self.assertEqual(core.get(app.CONFIG), previous)
        self.ui.c.update(prefs)
        self.assertTrue(core.validate(self.ui.c, self.ui.d))
        self.ui.c["vpn"] = True
        for address in ["", "1.1.1.1", "100.128.0.1", "::1", 123, False]:
            self.ui.c["exit_node"] = address
            with self.assertRaises(core.Problem):
                self.ui.review()

    def test_discovery_filters_sorts_and_handles_offline_node(self):
        status = {
            "BackendState": "Running",
            "Peer": {
                "other": {"HostName": "work-laptop", "TailscaleIPs": ["100.100.5.4"]},
                "offline": {
                    "HostName": "home-linux",
                    "ExitNodeOption": True,
                    "TailscaleIPs": ["100.99.0.6"],
                    "Online": False,
                },
                "home": {
                    "HostName": "gaming-pc",
                    "ExitNodeOption": True,
                    "TailscaleIPs": ["fd00::1", "100.99.1.1"],
                    "Online": True,
                },
            },
        }
        with patch.object(core, "cmd", return_value=json.dumps(status)):
            self.assertEqual(
                core.exit_nodes(),
                [("gaming-pc", "100.99.1.1", True), ("home-linux", "100.99.0.6", False)],
            )
        for state in ({"BackendState": "NeedsLogin"}, {"BackendState": "Running"}, None):
            with (
                patch.object(core, "cmd", return_value=json.dumps(state)),
                self.assertRaises(core.Problem),
            ):
                core.exit_nodes()

    def test_selecting_home_node_enables_protection_until_explicitly_disabled(self):
        ui = self.ui
        ui.root("setup")
        ui.pos = [row[0] for row in ui.menu()[1]].index("Home VPN")
        ui.select()
        self.assertEqual(ui.page, "vpn")
        ui.pos = 1
        with patch.object(
            ui, "task", side_effect=lambda msg, worker, done: done([("Gaming PC", "100.80.1.3", True)])
        ):
            ui.select()
        self.assertEqual(ui.page, "nodes")
        ui.select()
        self.assertEqual(ui.page, "vpn")
        self.assertTrue(app.load_config()["vpn"])
        self.assertEqual(app.load_config()["exit_node"], "100.80.1.3")
        ui.review()
        self.assertIn("Home VPN   100.80.1.3", ui.body)
        ui.back()
        ui.vpn_control(0)
        self.assertTrue(app.load_config()["vpn"])
        ui.back()
        ui.vpn_control(0)
        ui.callback()
        self.assertFalse(app.load_config()["vpn"])

    def test_manual_target_and_portal_help(self):
        ui = self.ui
        ui.root("vpn")
        ui.vpn_control(2)
        self.assertEqual(ui.page, "edit")
        ui.back()
        ui.callback("100.87.1.2")
        self.assertEqual(ui.c["exit_node"], "100.87.1.2")
        ui.portal()
        self.assertIn("Home VPN off", ui.body)
        ui.back()
        self.assertTrue(ui.c["vpn"])

    def test_dashboard_requires_live_evidence_for_connected_label(self):
        ui = demo()
        ui.c.update(vpn=True, exit_node="100.87.1.2")
        from screen import Screen

        for value, label in (
            (None, "VPN BLOCKED"),
            ("blocked", "VPN BLOCKED"),
            ("connected", "VPN VIA HOME"),
        ):
            ui.s.update(vpn=True, vpn_state=value, exit_node="100.87.1.2")
            ui.root("map")
            with patch.object(Screen, "header", autospec=True) as header:
                ui.draw()
                self.assertEqual(header.call_args.args[2], label)
            ui.root("vpn")
            self.assertIn(ui.vpn_status(), [row[1] for row in ui.menu()[1]])
            ui.root()
