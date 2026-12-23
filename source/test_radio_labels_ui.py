import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import core
from board import KEY_LEFT, KEY_RIGHT, Key
from preview import demo


class RadioLabelsUI(unittest.TestCase):
    def setUp(self):
        self.ui = demo()
        config_dir = tempfile.TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        config = patch.object(app, "CONFIG", Path(config_dir.name) / "hotspot.json")
        config.start()
        self.addCleanup(config.stop)

    def test_inline_label_style_persists_on_idle_and_active_router(self):
        ui = self.ui
        for phase in ("Idle", "Running"):
            ui.s["phase"] = phase
            ui.root("setup")
            ui.pos = [label for label, *_ in ui.menu()[1]].index("Wi-Fi labels")
            original = {k: ui.c[k] for k in ("wan", "ap", "wire", "ssid", "vpn", "theme")}
            self.assertEqual(ui.menu()[1][ui.pos][1], "Friendly")
            ui.key(Key(KEY_LEFT, None))
            self.assertEqual(ui.menu()[1][ui.pos][1], "Linux names")
            self.assertEqual(app.load_config()["wifi_labels"], "linux")
            ui.key(Key(0, "z"))
            self.assertEqual(ui.iface("wlan0"), "INT-WiFi")
            ui.key(Key(KEY_RIGHT, None))
            ui.key(Key(0, "c"))
            self.assertEqual(app.load_config()["wifi_labels"], "friendly")
            self.assertEqual({k: ui.c[k] for k in original}, original)
            self.assertEqual(ui.page, "setup")

    def test_older_and_unknown_prefs_use_friendly_style(self):
        ui = self.ui
        for mode in (None, "no-such-style", ["friendly"]):
            cfg = dict(ui.c)
            cfg.pop("wifi_labels")
            if mode:
                cfg["wifi_labels"] = mode
            loaded = app.App(ui.d, cfg, ui.idle, ui.s)
            self.assertEqual(loaded.iface("wlan1"), "USB Wi-Fi")

    def test_picker_scan_and_service_request_keep_iface_ids(self):
        ui = self.ui
        ui.s = {"phase": "Idle"}
        ui.c["network"] = "wlan1"  # An SSID can be identical to the Linux interface name.
        ui.root("setup")
        rows = {label: value for label, value, *_ in ui.menu()[1]}
        self.assertEqual(rows["Network"], "wlan1")
        self.assertEqual(rows["Internet input"], "USB Wi-Fi")
        ui.pick("wan")
        self.assertEqual(ui.menu()[1][ui.pos][0], "USB Wi-Fi")
        self.assertEqual(ui.options[ui.pos], "wlan1")
        with (
            patch.object(app, "scan", return_value=[]) as scan,
            patch.object(
                ui, "task", side_effect=lambda text, fn, cb: (self.assertIn("USB Wi-Fi", text), fn())
            ),
        ):
            ui.scan()
            scan.assert_called_once_with("wlan1")
        ui.review()
        self.assertIn("USB Wi-Fi  /  wlan1", ui.body)
        self.assertIn("Built-in Wi-Fi", ui.body)
        with (
            patch.object(app, "run") as run,
            patch.object(ui, "task", side_effect=lambda msg, fn, cb: fn()),
        ):
            ui.start()
            sent = run.call_args.args[0]
            self.assertEqual((sent["wan"], sent["ap"], sent["network"]), ("wlan1", "wlan0", "wlan1"))

    def test_hotspot_station_detail_uses_physical_source_and_session_snapshot(self):
        ui = self.ui
        ui.s.update(
            ap=core.VAP,
            source="wlan0",
            radios={"wlan0": {"wifi": True, "kind": "Built-in"}, "wlan1": {"wifi": True, "kind": "USB"}},
        )
        ui.client = dict(ui.s["clients"][0], port=core.VAP)
        ui.root("detail")
        del ui.d["wlan0"]
        self.assertEqual(ui.menu()[1][1][1], "Built-in Wi-Fi")
        self.assertEqual(ui.client["port"], core.VAP)
        ui.c["wifi_labels"] = "compact"
        ui.root("lan")
        self.assertEqual(ui.menu()[1][2][1], "INT-WiFi")
        ui.root("wan")
        self.assertEqual(dict((k, v) for k, v, *_ in ui.menu()[1])["Input"], "EXT-WiFi")
        ui.c["wifi_labels"] = "linux"
        self.assertEqual(ui.iface(core.VAP), core.VAP)

    def test_service_errors_translate_complete_iface_names_only(self):
        ui = self.ui
        ui.s.update(phase="Error", radios={"wlan1": {"wifi": True, "kind": "USB"}})
        del ui.d["wlan1"]
        message = "Lost wlan1. Keep wlan10, wlan1.20, x-wlan1 and eth0."
        self.assertEqual(
            ui.status_message(message, session=True),
            "Lost USB Wi-Fi. Keep wlan10, wlan1.20, x-wlan1 and eth0.",
        )
        self.assertEqual(ui.status_message(message, session=False), message)

    def test_adapters_exposes_linux_iface_for_support(self):
        self.ui.root("adapters")
        rows = self.ui.menu()[1]
        self.assertIn(("Linux interface", "wlan1"), [row[:2] for row in rows])
