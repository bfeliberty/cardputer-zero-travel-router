"""Keyboard integration tests for the four routing tasks on the home screen."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import ImageColor

import app
from board import (
    KEY_BACKSPACE,
    KEY_DOWN,
    KEY_ENTER,
    KEY_ESC,
    KEY_LEFT,
    KEY_RIGHT,
    Key,
)
from preview import demo
from screen import GRAY, SCHEMES, START_TILE, STOP_TILE, Screen


class HomeMenus(unittest.TestCase):
    def setUp(self):
        fixture = demo()
        self.active_status = fixture.s.copy()
        self.ui = app.App(fixture.d, fixture.c.copy(), fixture.idle, {"phase": "Idle"})
        self.enterContext(
            patch.object(
                app, "CONFIG", Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.json"
            )
        )
        self.enterContext(patch.object(app, "link", return_value=dict(fixture.idle)))
        self.current_status = self.enterContext(
            patch.object(app, "status", side_effect=lambda: self.ui.s.copy())
        )
        self.probe = self.enterContext(patch.object(app, "probe", side_effect=lambda: self.ui.d.copy()))
        task = self.ui.task

        def complete(text, worker, callback):
            # Deliver the real worker result and clear Busy deterministically.
            with patch.object(app.threading.Thread, "start", autospec=True, side_effect=lambda t: t.run()):
                task(text, worker, callback)
            self.ui.tick()

        self.enterContext(patch.object(self.ui, "task", side_effect=complete))

    def press(self, *keys):
        for value in keys:
            key = Key(value, None) if isinstance(value, int) else Key(0, value)
            self.ui.key(key)
            if value == KEY_ESC:
                self.ui.key(Key(KEY_ESC, None, down=False))

    def labels(self):
        return [row[0] for row in self.ui.menu()[1]]

    def focus(self, label):
        labels = self.labels()
        self.assertIn(label, labels)
        for _ in labels:
            if labels[self.ui.pos] == label:
                return
            self.press(KEY_DOWN)
        self.fail("Could not focus " + label)

    def open_row(self, label):
        self.focus(label)
        self.press(KEY_ENTER)

    def select_input(self, iface):
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))
        self.press(KEY_ENTER)
        self.open_row("Internet input")
        for _ in self.ui.options:
            if self.ui.options[self.ui.pos] == iface:
                break
            self.press(KEY_DOWN)
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.c["wan"], iface)
        self.assertEqual(self.ui.page, "input")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))

    def test_home_routes_and_return_focus(self):
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "input")
        self.assertIn("Network", self.labels())
        self.assertNotIn("Wi-Fi password", self.labels())
        self.press(KEY_ESC, "c", KEY_ENTER)
        self.assertEqual(self.ui.page, "output")
        self.assertIn("Wi-Fi hotspot", self.labels())
        self.assertIn("Ethernet output", self.labels())
        self.assertIn("Wi-Fi name", self.labels())
        self.assertIn("Wi-Fi password", self.labels())
        self.assertIn("Hotspot band", self.labels())
        self.assertNotIn("Internet checks", self.labels())
        self.press(KEY_ESC, "z", "x", KEY_ENTER)
        self.assertEqual(self.ui.page, "options")
        for item in ("Home VPN", "Ad blocking", "Internet checks"):
            self.assertIn(item, self.labels())
        for item in ("Wi-Fi name", "Wi-Fi password", "Hotspot band"):
            self.assertNotIn(item, self.labels())
        self.open_row("All settings")
        self.assertEqual(self.ui.page, "setup")
        self.assertIn("Color scheme", self.labels())
        self.press(KEY_ESC)
        self.assertEqual(self.labels()[self.ui.pos], "All settings")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 2))
        self.press("c", KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.title), ("confirm", "Start sharing?"))
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 3))

    def enable_bridge(self):
        self.ui.root("options")
        self.open_row("Network mode")
        self.assertEqual(self.ui.page, "confirm")
        for words in ("ethernet", "home vpn", "ad blocking", "disabled"):
            self.assertIn(words, self.ui.body.lower())
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.c["network_mode"], "bridge")

    def test_bridge_warning_cancel_then_accept_preserves_private_preferences(self):
        self.ui.c.update(vpn=True, exit_node="100.87.1.2", ad_block=True, check=True)
        app.save(app.CONFIG, app.private(self.ui.c))
        initial = app.CONFIG.read_bytes()
        original = {k: self.ui.c[k] for k in ("wan", "ap", "wire", "vpn", "exit_node", "ad_block", "check")}
        self.ui.root("home", 2)
        self.press(KEY_ENTER)
        self.open_row("Network mode")
        self.assertEqual(self.ui.page, "confirm")
        self.press(KEY_ESC)
        self.assertEqual(self.labels()[self.ui.pos], "Network mode")
        self.assertEqual(self.ui.c.get("network_mode", "router"), "router")
        self.assertEqual(app.CONFIG.read_bytes(), initial)

        self.enable_bridge()
        self.assertEqual((self.ui.c["wan"], self.ui.c["ap"], self.ui.c["wire"]), ("eth0", "wlan0", ""))
        self.assertEqual(app.load_config()["network_mode"], "bridge")
        for label in ("Home VPN", "Ad blocking"):
            self.focus(label)
            self.assertTrue(self.ui.disabled_reason(self.ui.pos))
            self.press(KEY_RIGHT, KEY_ENTER)
            self.assertEqual(self.ui.page, "options")
        self.open_row("All settings")
        self.open_row("Network mode")
        self.assertEqual(self.ui.c["network_mode"], "router")
        self.assertEqual({k: self.ui.c[k] for k in original}, original)
        self.assertTrue(app.load_config()["vpn"])
        self.assertTrue(app.load_config()["ad_block"])

    def test_bridge_start_uses_effective_policy_while_saved_router_options_survive(self):
        self.ui.c.update(vpn=True, exit_node="100.87.1.2", ad_block=True, check=True)
        app.save(app.CONFIG, app.private(self.ui.c))
        self.enable_bridge()
        self.ui.root("home", 3)
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "confirm")
        self.assertIn("bridge", (self.ui.title + self.ui.body).lower())
        with patch.object(app, "run") as submit, patch.object(app.network_return, "capture", return_value={}):
            self.press(KEY_ENTER)
        request = submit.call_args.args[0]
        self.assertEqual(request["network_mode"], "bridge")
        self.assertEqual(request["wan"], "eth0")
        self.assertFalse(request.get("vpn"))
        self.assertFalse(request.get("ad_block"))
        self.assertFalse(request.get("exit_node"))
        for k in ("vpn", "ad_block", "check"):
            self.assertTrue(app.load_config()[k])

    def test_reopen_running_bridge_cannot_enable_policies_or_overwrite_private_preferences(self):
        self.ui.c.update(vpn=True, exit_node="100.87.1.2", ad_block=True)
        status = dict(self.active_status, network_mode="bridge", wan="eth0", wire="", gateway="",
                      policy={"vpn": False, "exit_node": "", "ad_block": False, "check": False})
        self.ui.adopt_status(status)
        self.ui.root("home", 1)
        self.press(KEY_ENTER)
        with patch.object(app.live_control, "change") as submit:
            for label in ("Home VPN", "Ad blocking"):
                self.focus(label)
                self.assertTrue(self.ui.disabled_reason(self.ui.pos))
                self.press(KEY_ENTER, KEY_RIGHT, KEY_LEFT)
                self.assertEqual(self.ui.page, "settings")
            submit.assert_not_called()
        self.ui.adopt_status({"phase": "Idle"})
        self.assertTrue(self.ui.c["vpn"])
        self.assertTrue(self.ui.c["ad_block"])

    def test_saved_bridge_refresh_and_reopen_never_choose_wireless_input(self):
        self.enable_bridge()
        self.ui.refresh(replan=True)
        self.assertEqual((self.ui.c["wan"], self.ui.c["wire"]), ("eth0", ""))
        with patch.object(app.network_return, "capture", return_value={}):
            devices, config, *_ = app.opening_state()
        self.assertEqual(config["network_mode"], "bridge")
        self.assertFalse(devices[config["wan"]]["wifi"])
        self.assertTrue(devices[config["ap"]]["ap"])
        del self.ui.d["eth0"]
        self.ui.refresh(replan=True)
        self.assertEqual((self.ui.c["wan"], self.ui.c["wire"]), ("", ""))
        self.ui.root("home", 3)
        with patch.object(self.ui, "start") as start:
            # app.main reports Problem in a dialog. Invalid roles must never
            # reach the service, regardless of how the review is displayed.
            try:
                self.press(KEY_ENTER)
            except app.Problem:
                pass
            self.assertNotEqual(self.ui.page, "confirm")
            start.assert_not_called()

    def test_option_editor_and_submenu_save_restore_parent(self):
        self.press("c", KEY_ENTER)
        self.open_row("Wi-Fi name")
        original = self.ui.c["ssid"]
        self.press("X", KEY_ESC)
        self.assertEqual(self.ui.c["ssid"], original)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("output", "Wi-Fi name"))
        self.press(KEY_ENTER, KEY_BACKSPACE, "Q", KEY_ENTER)
        self.assertEqual(app.load_config()["ssid"], original[:-1] + "Q")
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("output", "Wi-Fi name"))
        self.open_row("Wi-Fi password")
        self.assertEqual(self.ui.page, "keys")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("output", "Wi-Fi password"))
        self.press(KEY_ESC, "z", "x", KEY_ENTER)
        self.open_row("Home VPN")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("options", "Home VPN"))

    def test_outputs_remain_independent_when_input_changes(self):
        self.press("c", KEY_ENTER)
        self.focus("Wi-Fi hotspot")
        self.press(KEY_LEFT)
        self.assertEqual((self.ui.c["ap"], self.ui.c["wire"]), ("", "eth0"))
        self.focus("Ethernet output")
        self.press(KEY_RIGHT)
        self.assertEqual((self.ui.c["ap"], self.ui.c["wire"]), ("", ""))
        self.press(KEY_ENTER)
        self.assertEqual((self.ui.c["ap"], self.ui.c["wire"]), ("", "eth0"))
        self.press(KEY_ESC, "z")
        self.select_input("eth0")
        self.assertEqual((self.ui.c["ap"], self.ui.c["wire"]), ("", ""))
        self.press("c", KEY_ENTER)
        self.focus("Ethernet output")
        self.assertTrue(self.ui.disabled_reason(self.ui.pos))
        with patch.object(Screen, "txt", autospec=True) as text:
            self.ui.draw()
        blocked = [call for call in text.call_args_list if call.args[3] == "Ethernet output"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0].args[5], GRAY)
        for key in (KEY_ENTER, KEY_LEFT, KEY_RIGHT, "c", "z", KEY_ENTER):
            self.press(key)
            self.assertEqual(self.ui.page, "output")
            self.assertEqual((self.ui.c["wan"], self.ui.c["wire"]), ("eth0", ""))
        self.focus("Wi-Fi hotspot")
        self.press(KEY_ENTER)
        self.assertIn(self.ui.c["ap"], ("wlan0", "wlan1"))
        self.assertEqual(self.ui.c["wire"], "")

    def test_change_input_onto_hotspot_prefers_an_independent_radio(self):
        self.ui.c.update(wan="eth0", ap="wlan0", wire="")
        self.select_input("wlan0")
        self.assertEqual(self.ui.c["ap"], "wlan1")
        self.assertEqual(self.ui.c["wire"], "")
        # Switching the internet input again with the hotspot intentionally off
        # must never start a new Wi-Fi network by itself.
        self.press("c", KEY_ENTER)
        self.open_row("Wi-Fi hotspot")
        self.assertEqual(self.ui.c["ap"], "")
        self.press(KEY_ESC, "z")
        self.select_input("wlan1")
        self.assertEqual(self.ui.c["ap"], "")

    def test_sole_ethernet_is_disabled_through_all_settings_too(self):
        self.select_input("eth0")
        self.press("s")
        self.focus("Wired output")
        self.assertTrue(self.ui.disabled_reason(self.ui.pos))
        self.press(KEY_ENTER, KEY_RIGHT, KEY_LEFT, KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.c["wire"]), ("setup", ""))
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))

    def test_second_ethernet_port_can_be_the_private_output(self):
        self.ui.d["eth1"] = dict(self.ui.d["eth0"], mac="02:11:22:33:44:55")
        self.select_input("eth0")
        self.press("c", KEY_ENTER)
        self.focus("Ethernet output")
        if self.ui.c["wire"]:
            self.press(KEY_LEFT)
        self.press(KEY_ENTER)
        self.assertEqual((self.ui.c["wan"], self.ui.c["wire"]), ("eth0", "eth1"))

    def test_adapter_picker_preserves_enabled_port_and_focus(self):
        self.ui.d["eth1"] = dict(self.ui.d["eth0"], mac="02:11:22:33:44:55")
        self.press("c", KEY_ENTER)
        self.open_row("Ethernet adapter")
        self.assertEqual(self.ui.page, "pick")
        self.assertEqual(set(self.ui.options), {"eth0", "eth1"})
        self.press(KEY_DOWN, KEY_ENTER)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("output", "Ethernet adapter"))
        self.assertEqual(self.ui.c["wire"], "eth1")
        self.focus("Ethernet output")
        self.press(KEY_ENTER, KEY_ENTER)
        self.assertEqual(self.ui.c["wire"], "eth1")

    def test_input_network_returns_to_the_input_section(self):
        self.press(KEY_ENTER)
        self.open_row("Network")
        self.open_row("Keep current connection")
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("input", "Network"))

        self.press(KEY_ENTER)
        self.focus("Scan & join")
        with (
            patch.object(
                app,
                "scan",
                return_value=[
                    {"network": "Hotel", "join": "open", "band": "5", "signal": 72, "security": "Open"}
                ],
            ),
            patch.object(self.ui, "task", side_effect=lambda text, worker, done: done(worker())),
        ):
            self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "scan")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("network", "Scan & join"))
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("input", "Network"))

    def test_auto_probe_on_input_and_output_keeps_staged_network(self):
        expected = self.ui.d.copy()
        expected["eth1"] = dict(expected["eth0"], mac="02:11:22:33:44:55")
        self.probe.side_effect = lambda: expected.copy()
        self.ui.c.update(network="Staged", join="wpa-psk", password="staged-password")
        staged = {k: self.ui.c[k] for k in ("ap", "wire", "wan", "network", "join", "password")}
        self.press(KEY_ENTER)
        self.probe.assert_called_once()
        self.assertEqual(self.ui.page, "input")
        self.assertIn("eth1", self.ui.d)
        self.press(KEY_ESC, "c", KEY_ENTER)
        self.assertEqual(self.probe.call_count, 2)
        self.assertEqual(self.ui.page, "output")
        self.assertEqual(staged, {k: self.ui.c[k] for k in staged})
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 1))

    def test_auto_probe_failure_preserves_roles_and_back_navigation(self):
        self.probe.side_effect = app.Problem("USB check failed")
        original = self.ui.c.copy()
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "notice")
        self.assertIn("USB check failed", self.ui.body)
        self.assertEqual(self.ui.c, original)
        self.press(KEY_ESC)
        self.assertEqual(self.ui.page, "input")
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))

    def test_entering_idle_sections_from_map_rescans_without_changing_focus(self):
        for tile, section in ((0, "input"), (1, "output"), (2, "output")):
            with self.subTest(tile=tile):
                self.ui.root("map", tile)
                self.press(KEY_ENTER)
                self.assertEqual((self.ui.page, self.ui.pos), (section, int(tile == 2)))
                self.press(KEY_ESC)
                self.assertEqual((self.ui.page, self.ui.pos), ("map", tile))
        self.assertEqual(self.probe.call_count, 3)

    def test_escape_during_auto_scan_ignores_late_completion_in_next_section(self):
        pending = []
        with (
            patch.object(self.ui, "task", new=app.App.task.__get__(self.ui)),
            patch.object(app.threading.Thread, "start", autospec=True, side_effect=pending.append),
        ):
            self.press(KEY_ENTER)
            self.assertEqual(self.ui.page, "busy")
            self.press(KEY_ESC)
            self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))
            self.press("c", KEY_ENTER)
            self.assertEqual(self.ui.page, "busy")
            pending[0].run()
            self.ui.tick()
            self.assertEqual(self.ui.page, "busy")
            pending[1].run()
            self.ui.tick()
            self.assertEqual((self.ui.page, self.ui.pos), ("output", 0))
            self.probe.assert_called_once()
            self.press(KEY_ESC)
            self.assertEqual((self.ui.page, self.ui.pos), ("home", 1))

    def test_running_session_appearing_during_scan_owns_the_display(self):
        with (
            patch.object(self.ui, "task", new=app.App.task.__get__(self.ui)),
            patch.object(app.threading.Thread, "start", autospec=True) as thread,
        ):
            self.ui.root("map", 2)
            self.press(KEY_ENTER)
            self.assertEqual(self.ui.page, "busy")
            self.current_status.side_effect = lambda: self.active_status.copy()
            self.ui.tick()
            self.assertEqual((self.ui.page, self.ui.s["phase"]), ("home", "Running"))
            thread.call_args.args[0].run()
            self.ui.tick()
            self.probe.assert_not_called()
            self.press(KEY_ENTER)
            self.assertEqual(self.ui.page, "connection")

    def test_unplug_during_idle_auto_probe_reconciles_staged_roles(self):
        self.ui.c.update(wan="wlan1", ap="wlan0", wire="", network="Previous", password="staged-password")
        remaining = {k: v for k, v in self.ui.d.items() if k != "wlan1"}
        self.probe.side_effect = lambda: remaining.copy()
        self.press("c", KEY_ENTER)
        self.assertEqual(self.ui.page, "output")
        self.assertIn(self.ui.c["wan"], remaining)
        self.assertEqual(self.ui.c["wire"], "")
        self.assertNotEqual(self.ui.c.get("network"), "Previous")
        self.assertNotIn("staged-password", self.ui.c.values())

    def test_refresh_keeps_input_focus_and_all_settings_can_replan(self):
        available = self.ui.d.copy()
        self.ui.d.pop("wlan1")
        self.ui.c.update(wan="eth0", wire="", ap="", ssid="My private Wi-Fi")
        self.press(KEY_ENTER)

        def finish(text, worker, done):
            self.ui.push("busy")
            result = worker()
            self.ui.back()
            done(result)

        with (
            patch.object(app, "probe", return_value=available),
            patch.object(self.ui, "task", side_effect=finish),
        ):
            self.open_row("Refresh hardware")
            self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("input", "Refresh hardware"))
            self.assertEqual((self.ui.c["wan"], self.ui.c["ap"], self.ui.c["wire"]), ("eth0", "", ""))
            self.open_row("Internet input")
            self.assertIn("wlan1", self.ui.options)
            self.assertEqual(self.ui.options[self.ui.pos], "eth0")
            self.press(KEY_ESC, "s")
            self.open_row("Refresh hardware")
            self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("setup", "Refresh hardware"))
            self.assertEqual((self.ui.c["wan"], self.ui.c["ap"], self.ui.c["wire"]), ("wlan1", "wlan0", ""))
            self.assertEqual(self.ui.c["ssid"], "My private Wi-Fi")
            self.press(KEY_ESC)
            self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("input", "Internet input"))

    def test_origins_and_active_roles_survive_background_changes(self):
        self.ui.c.update(wan="eth0", wire="", ap="wlan1", ad_block=False)
        self.ui.s = dict(self.active_status, ad_block=True, radios=self.ui.d.copy(), source="wlan0")
        self.ui.d = {}
        self.ui.root("wan")
        self.assertIn(("Input", "USB Wi-Fi"), [r[:2] for r in self.ui.menu()[1]])
        self.assertIn(
            ("Network", self.active_status["waninfo"]["ssid"]), [r[:2] for r in self.ui.menu()[1]]
        )
        self.ui.root("home", 1)
        self.press(KEY_ENTER)
        self.assertEqual({k: v for k, v, *_ in self.ui.menu()[1]}["Ad blocking"], "On")
        self.probe.assert_not_called()

    def test_active_home_tiles_reach_session_information_and_join_qr(self):
        self.ui.s = dict(self.active_status)
        app.save(app.CONFIG, {"ssid": self.ui.s["ssid"], "key": "PrivateFixtureKey"})
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "connection")
        self.open_row("Join Wi-Fi")
        self.assertEqual(self.ui.page, "qr")
        self.assertEqual(self.ui.join_settings(), {"ssid": self.ui.s["ssid"], "key": "PrivateFixtureKey"})
        self.assertEqual(self.ui.draw().size, (320, 170))
        self.press(KEY_ESC, KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 0))
        self.press("x", KEY_ENTER)
        self.assertEqual(self.ui.page, "devices")
        with patch.object(Screen, "txt", autospec=True) as text:
            self.ui.draw()
        displayed = [call.args[3] for call in text.call_args_list]
        for label in ("UPLINK", "Down 12.6 Mb/s", "Up 1.4 Mb/s"):
            self.assertIn(label, displayed)
        station = self.ui.s["clients"][0]
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "detail")
        self.assertEqual(self.ui.client["mac"], station["mac"])
        self.press(KEY_ESC, KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 2))
        self.probe.assert_not_called()

    def test_home_action_tiles_and_live_traffic_are_visible_in_every_scheme(self):
        for theme in SCHEMES:
            self.ui.c["theme"] = theme
            for active, color in ((False, START_TILE), (True, STOP_TILE)):
                with self.subTest(theme=theme, active=active):
                    self.ui.s = self.active_status if active else {"phase": "Idle"}
                    with patch.object(Screen, "txt", autospec=True) as text:
                        rendered = self.ui.draw()
                    panel = ImageColor.getrgb(Screen(theme).color(color))
                    self.assertEqual(rendered.getpixel((300, 135)), panel)
                    labels = [call.args[3] for call in text.call_args_list]
                    if active:
                        for label in (
                            "Connection info",
                            "Settings",
                            "Devices & info",
                            "Stop connection",
                            "3 listed",
                        ):
                            self.assertIn(label, labels)
                        self.assertTrue(
                            any("12.6" in label and "1.4" in label and "Mb/s" in label for label in labels)
                        )
                    else:
                        for label in ("Input", "Output", "Connection options", "Start connection"):
                            self.assertIn(label, labels)

    def test_active_qr_rejects_mismatched_saved_hotspot(self):
        self.ui.s = dict(self.active_status)
        app.save(app.CONFIG, {"ssid": "Yesterday's network", "key": "YesterdayKey"})
        self.press(KEY_ENTER)
        self.open_row("Join Wi-Fi")
        self.assertEqual(self.ui.page, "notice")
        self.assertFalse(self.ui.join_settings())
        self.assertNotIn("YesterdayKey", self.ui.body)
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("connection", "Join Wi-Fi"))

    def test_running_settings_exclude_physical_roles_and_do_not_trigger_probe(self):
        self.ui.s = dict(self.active_status)
        self.ui.root("home", 1)
        self.press(KEY_ENTER)
        self.assertEqual(self.labels(), ["Home VPN", "Ad blocking", "Internet checks", "File sharing"])
        self.press("s")
        self.assertTrue(
            set(self.labels()).isdisjoint(
                {
                    "Internet input",
                    "Hotspot",
                    "Wired output",
                    "Wi-Fi name",
                    "Wi-Fi password",
                    "Hotspot band",
                    "Network",
                    "Refresh hardware",
                }
            )
        )
        self.press(KEY_ESC, KEY_ESC)
        self.assertEqual((self.ui.page, self.ui.pos), ("home", 1))
        self.probe.assert_not_called()

    def test_live_vpn_choice_is_staged_until_applied_and_direct_requires_confirmation(self):
        target = "100.87.1.2"
        policy = {"vpn": False, "exit_node": "", "ad_block": True, "check": False}
        self.ui.s = dict(self.active_status, session_id="1" * 32, revision=4, policy=policy)

        def receipt(snapshot, **changes):
            return {
                "session_id": snapshot["session_id"],
                "revision": snapshot["revision"] + 1,
                "policy": {**snapshot["policy"], **changes},
            }

        with (
            patch.object(app, "exit_nodes", return_value=[("Gaming PC", target, True)]) as discover,
            patch.object(app.live_control, "change", side_effect=receipt) as change,
            patch.object(app, "status", side_effect=lambda: self.ui.s.copy()),
        ):
            self.ui.root("home", 1)
            self.press(KEY_ENTER)
            self.open_row("Home VPN")
            self.open_row("Choose exit node")
            discover.assert_called_once()
            self.press(KEY_ENTER)
            self.assertEqual(self.ui.page, "vpn")
            self.assertEqual(self.ui.staged_exit, target)
            self.assertEqual(self.ui.s["policy"], policy)
            change.assert_not_called()
            prior = self.ui.s.copy()
            self.open_row("Use selected node")
            change.assert_called_once_with(prior, vpn=True, exit_node=target)
            self.assertEqual(self.ui.s["policy"], {**policy, "vpn": True, "exit_node": target})
            self.assertEqual(self.ui.s["revision"], 5)
            self.press(KEY_ESC)
            self.open_row("Client internet")
            self.assertEqual((self.ui.page, self.ui.title), ("confirm", "Use direct internet?"))
            self.press(KEY_ESC)
            self.assertEqual(self.ui.page, "vpn")
            self.assertTrue(self.ui.s["policy"]["vpn"])
            self.assertEqual(change.call_count, 1)
            prior = self.ui.s.copy()
            self.open_row("Client internet")
            self.press(KEY_ENTER)
            self.assertEqual(change.call_count, 2)
            change.assert_called_with(prior, vpn=False)
            self.assertEqual(self.ui.s["policy"], {**policy, "exit_node": target})
            self.assertEqual(self.ui.s["phase"], "Running")
            self.assertFalse(app.CONFIG.exists())

    def test_rejected_live_setting_keeps_service_state_and_returns_to_same_setting(self):
        policy = {"vpn": True, "exit_node": "100.87.1.2", "ad_block": True, "check": True}
        snapshot = dict(self.active_status, session_id="3" * 32, revision=8, policy=policy)
        self.ui.adopt_status(snapshot.copy())
        self.ui.root("home", 1)
        self.press(KEY_ENTER)
        with (
            patch.object(app.live_control, "change", side_effect=app.Problem("Service busy")) as change,
            patch.object(app, "status", return_value=snapshot.copy()),
        ):
            self.open_row("Internet checks")
        change.assert_called_once_with(snapshot, check=False)
        self.assertEqual((self.ui.page, self.ui.title), ("notice", "Settings update"))
        self.assertIn("Service busy", self.ui.body)
        self.assertEqual(self.ui.s, snapshot)
        self.assertFalse(app.CONFIG.exists())
        self.press(KEY_ESC)
        self.assertEqual((self.ui.page, self.labels()[self.ui.pos]), ("settings", "Internet checks"))

    def test_live_vpn_failure_after_protection_commits_uses_effective_policy(self):
        node = "100.80.1.3"
        control = app.live_control
        mailbox = app.CONFIG.parent
        server = control.SessionControl(mailbox, app.CONFIG)
        current = {"vpn": False, "exit_node": node, "ad_block": True, "check": True}
        snapshot = dict(self.active_status, **server.status_fields(current))
        self.ui.adopt_status(snapshot)
        app.save(mailbox / "status.json", snapshot)
        self.ui.root("home", 1)
        self.press(KEY_ENTER)
        self.open_row("Home VPN")

        def apply(desired):
            current.update(desired)
            raise app.Problem("Home PC offline. Client traffic paused.")

        # Run one simulated service tick when the real mailbox client waits for its reply.
        with (
            patch.object(control, "RUN", mailbox),
            patch.object(control.time, "sleep", side_effect=lambda _: server.poll(current, apply)) as poll,
            patch.object(app, "status", return_value=snapshot),
        ):
            self.open_row("Client internet")
        poll.assert_called_once()
        self.assertEqual((self.ui.page, self.ui.title), ("notice", "Settings update"))
        self.assertIn("Client traffic paused", self.ui.body)
        self.assertEqual(self.ui.s["phase"], "Running")
        self.assertEqual(self.ui.s["policy"], {**snapshot["policy"], "vpn": True})
        self.assertEqual(self.ui.vpn_status(), "Blocked")
        self.assertEqual(app.get(app.CONFIG), self.ui.s["policy"])

    def test_live_reply_for_ended_session_does_not_change_replacement_session(self):
        policy = {"vpn": True, "exit_node": "100.87.1.2", "ad_block": False, "check": True}
        old = dict(self.active_status, session_id="4" * 32, revision=2, policy=policy)
        replacement = dict(old, session_id="5" * 32, revision=0)
        self.ui.adopt_status(old)
        receipt = {"revision": 3, "session_id": old["session_id"], "policy": {**policy, "ad_block": True}}
        self.ui.root("home", 1)
        self.press(KEY_ENTER)
        with (
            patch.object(app.live_control, "change", return_value=receipt),
            patch.object(app, "status", return_value=replacement),
        ):
            self.open_row("Ad blocking")
        self.assertEqual(self.ui.page, "notice")
        self.assertEqual(self.ui.s, replacement)
        self.press(KEY_ESC)
        self.assertEqual(self.ui.page, "home")
        self.assertFalse(app.CONFIG.exists())

    def test_active_home_has_no_hotspot_join_for_ethernet_only(self):
        self.ui.s = dict(self.active_status, ap="", ssid="", wire="eth0")
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.page, "connection")
        self.assertNotIn("Join Wi-Fi", self.labels())
        self.press("q")
        self.assertNotEqual(self.ui.page, "qr")
        self.probe.assert_not_called()

    def test_transient_status_renders_without_running_snapshot(self):
        for phase in ("Starting", "Stopping"):
            self.ui.s = {"phase": phase, "message": "Applying interface settings"}
            for page in ("home", "map", "input", "output", "options", "setup"):
                with self.subTest(phase=phase, page=page):
                    self.ui.root(page)
                    self.assertEqual(self.ui.draw().size, (320, 170))

    def test_home_loop_animates_hold_even_when_idle(self):
        clock = [100.0]
        keyboard, display = Mock(), Mock()
        # Monotonic time normally elapses inside Keyboard.poll(). No status or
        # network change should be required for the next progress frame.
        frames = []

        def poll(_timeout):
            clock[0] += 0.5
            if clock[0] == 100.5:
                return [Key(KEY_ESC, None, stamp=clock[0])]
            if clock[0] == 104:
                self.assertEqual((self.ui.page, self.ui.pos), ("exit_options", -1))
                return [Key(KEY_ESC, None, down=False, stamp=clock[0])]
            if clock[0] == 104.5:
                return [Key(KEY_DOWN, None)]
            if clock[0] == 105:
                return [Key(KEY_ENTER, None)]
            if clock[0] > 105:
                self.fail("Idle exit did not finish after the selected row was confirmed")
            return []

        keyboard.poll.side_effect = poll
        display.show.side_effect = lambda frame: frames.append(frame.copy())
        with (
            patch.object(app, "Framebuffer", return_value=display),
            patch.object(app, "Keyboard", return_value=keyboard),
            patch.object(app, "find_fb", return_value="mock"),
            patch.object(app.os, "geteuid", return_value=0, create=True),
            patch.object(app.os, "umask"),
            patch.object(app.signal, "signal"),
            patch.object(app.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(app, "hardware", return_value=(self.ui.d, self.ui.c, self.ui.idle)),
            patch.object(app, "load_config", return_value={}),
            patch.object(app.network_return, "capture", return_value={}),
            patch.object(app, "status", return_value=self.ui.s),
            patch.object(self.ui, "tick"),
            patch.object(app, "App", return_value=self.ui),
        ):
            app.main()
        self.assertTrue(self.ui.quit)
        self.assertGreaterEqual(len({frame.crop((0, 155, 320, 170)).tobytes() for frame in frames}), 5)
        keyboard.close.assert_called_once()
        display.close.assert_called_once()

    def test_single_radio_concurrency_and_missing_ports(self):
        self.ui.d = {"wlan0": self.ui.d["wlan0"]}
        self.ui.c.update(wan="wlan0", ap="", wire="")
        self.press("c", KEY_ENTER)
        self.focus("Wi-Fi hotspot")
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.c["ap"], "wlan0")
        self.press(KEY_ENTER)
        self.assertEqual(self.ui.c["ap"], "")
        self.ui.d["wlan0"]["both"] = False
        self.press(KEY_ENTER, KEY_RIGHT, KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.c["ap"]), ("output", ""))
        self.focus("Ethernet output")
        self.press(KEY_ENTER, KEY_RIGHT, KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.c["wire"]), ("output", ""))
        self.ui.d = {}
        self.ui.c.update(wan="", ap="", wire="")
        self.assertEqual(self.ui.draw().size, (320, 170))
        self.press(KEY_ESC, "z", KEY_ENTER)
        self.assertEqual(self.ui.draw().size, (320, 170))

    def test_start_and_active_stop_confirmations(self):
        with patch.object(self.ui, "task") as submit:
            self.press("x", "c", KEY_ENTER)
            submit.assert_not_called()
            self.press(KEY_ESC)
            submit.assert_not_called()
            self.press(KEY_ENTER, KEY_ENTER)
            self.assertEqual(submit.call_count, 1)
        self.ui.s = self.active_status
        self.ui.root("home", 3)
        self.press(KEY_ENTER)
        self.assertEqual((self.ui.page, self.ui.title), ("confirm", "Stop sharing?"))
        with patch.object(self.ui, "task") as submit:
            self.press(KEY_ESC)
            submit.assert_not_called()
            self.press(KEY_ENTER, KEY_ENTER)
            self.assertEqual(submit.call_count, 1)
