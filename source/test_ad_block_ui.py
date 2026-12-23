import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import core
from board import KEY_ENTER, KEY_LEFT, KEY_RIGHT, Key
from preview import demo


class AdBlockingUI(unittest.TestCase):
    def setUp(self):
        self.ui = demo()
        self.ui.s = {"phase": "Idle"}
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = patch.object(app, "CONFIG", Path(folder.name) / "hotspot.json")
        config.start()
        self.addCleanup(config.stop)

    def select_filter_row(self):
        self.ui.root("setup")
        rows = self.ui.menu()[1]
        self.ui.pos = next(i for i, row in enumerate(rows) if row[0] == "Ad blocking")

    def test_setup_defaults_and_old_requests(self):
        self.assertFalse(core.choice(self.ui.d)["ad_block"])
        self.ui.c.pop("ad_block")
        self.select_filter_row()
        self.assertEqual(self.ui.menu()[1][self.ui.pos][1], "Off")
        self.assertTrue(core.validate(self.ui.c, self.ui.d))
        for value in (0, 1, "false", None, []):
            with self.subTest(value=value), self.assertRaisesRegex(core.Problem, "Ad blocking"):
                core.validate({**self.ui.c, "ad_block": value}, self.ui.d)

    def test_toggle_persists_and_service_receives_bool(self):
        self.select_filter_row()
        self.ui.key(Key(KEY_LEFT, None))
        self.assertIs(app.load_config()["ad_block"], True)
        self.assertEqual(self.ui.menu()[1][self.ui.pos][1], "On")
        self.ui.key(Key(KEY_RIGHT, None))
        self.assertIs(app.load_config()["ad_block"], False)
        self.ui.key(Key(KEY_ENTER, None))
        self.ui.review()
        self.assertIn("AdGuard DNS", self.ui.body)
        with (
            patch.object(app, "run") as run,
            patch.object(self.ui, "task", side_effect=lambda message, fn, done: fn()),
        ):
            self.ui.start()
            self.assertIs(run.call_args.args[0]["ad_block"], True)

    def test_live_toggle_uses_service_policy_and_applies_only_ad_blocking(self):
        self.ui.c["ad_block"] = True
        policy = {"vpn": True, "exit_node": "100.87.1.2", "check": True, "ad_block": False}
        snapshot = {
            **demo().s,
            "vpn_state": "connected",
            "policy": policy,
            "session_id": "c" * 32,
            "revision": 4,
        }
        self.ui.s = snapshot.copy()
        self.select_filter_row()
        self.assertEqual(self.ui.menu()[1][self.ui.pos][1], "Off")
        receipt = {
            "session_id": snapshot["session_id"],
            "revision": 5,
            "policy": {**policy, "ad_block": True},
        }
        with (
            patch.object(app.live_control, "change", return_value=receipt) as change,
            patch.object(app, "status", return_value=snapshot.copy()),
            patch.object(self.ui, "task", side_effect=lambda message, worker, done: done(worker())),
        ):
            self.ui.key(Key(KEY_ENTER, None))
        change.assert_called_once_with(snapshot, ad_block=True)
        self.assertEqual(self.ui.s["policy"], receipt["policy"])
        self.assertEqual(self.ui.s["revision"], 5)
        self.assertEqual(self.ui.s["phase"], "Running")
        self.assertEqual(self.ui.vpn_status(), "Via home")
        self.assertFalse(app.CONFIG.exists())
        self.select_filter_row()
        self.assertEqual(self.ui.menu()[1][self.ui.pos][1], "On")

    def visible_text(self):
        with patch.object(app.Screen, "txt", autospec=True) as output:
            self.ui.draw()
        return " ".join(
            call.args[3] for call in output.call_args_list if call.args[1] == 10 and call.args[2] < 150
        )

    def test_filtered_portal_guidance_fits_display(self):
        for phase in ("Idle", "Running"):
            for vpn in (False, True):
                with self.subTest(phase=phase, vpn=vpn):
                    self.ui.s = {"phase": phase, "ad_block": True, "vpn": vpn}
                    self.ui.c.update(ad_block=True, vpn=vpn)
                    self.ui.portal()
                    text = self.visible_text()
                    self.assertIn("http://neverssl.com", text)
                    self.assertIn("Ad blocking and Home VPN off" if vpn else "Ad blocking off", text)
                    self.assertTrue(text.endswith("on, restart and reconnect."))
                    self.ui.back()

    def test_live_portal_help_uses_current_controls_and_fits_display(self):
        for vpn, filtering, modes in (
            (True, True, "Ad blocking and Home VPN"),
            (True, False, "Home VPN"),
            (False, True, "Ad blocking"),
        ):
            with self.subTest(vpn=vpn, filtering=filtering):
                self.ui.s = dict(
                    demo().s, session_id="6" * 32, revision=2, policy={"ad_block": filtering, "vpn": vpn}
                )
                self.ui.portal()
                text = self.visible_text()
                self.assertIn("Settings", text)
                self.assertIn(f"turn {modes} off", text)
                self.assertIn("http://neverssl.com", text)
                self.assertIn("back on and reconnect", text)
                self.assertNotIn("stop sharing", text.lower())
                self.ui.back()

    def test_vpn_review_names_dns_with_wired_output_and_full_length_network(self):
        self.ui.c.update(
            vpn=True, exit_node="100.127.255.254", ad_block=True, wire="eth0", network="B" * 32
        )
        self.ui.review()
        text = self.visible_text()
        self.assertIn("100.127.255.254", text)
        self.assertIn("AdGuard DNS", text)
        self.assertIn("Connect eth0 ONLY to your device.", text)
