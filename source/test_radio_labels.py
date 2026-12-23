"""Friendly names must follow the radio, regardless of Linux enumeration."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import VAP, radio_label, wifi_kind
from preview import demo
from screen import Screen


class RadioLabelTests(unittest.TestCase):
    def setUp(self):
        self.devices = {
            "wlan0": {"kind": "USB", "wifi": True},
            "wlp1s0": {"kind": "Built-in", "wifi": True},
            "eth0": {"kind": "Ethernet", "wifi": False},
        }

    def test_labels_follow_the_detected_radio(self):
        self.assertEqual(radio_label(self.devices, "wlan0"), "USB Wi-Fi")
        self.assertEqual(radio_label(self.devices, "wlp1s0", "compact"), "INT-WiFi")
        self.assertEqual(radio_label(self.devices, "wlan0", "compact"), "EXT-WiFi")
        self.assertEqual(radio_label(self.devices, "wlp1s0", "linux"), "wlp1s0")
        self.assertEqual(radio_label(self.devices, "wlan3"), "wlan3")
        self.assertEqual(radio_label(self.devices, "eth0"), "eth0")
        self.assertEqual(radio_label(self.devices, ""), "")
        self.assertEqual(radio_label(self.devices, "?"), "?")

    def test_virtual_ap_uses_its_selected_physical_interface(self):
        self.assertEqual(radio_label(self.devices, VAP, source="wlp1s0"), "Built-in Wi-Fi")
        self.assertEqual(radio_label(self.devices, VAP, "linux", "wlp1s0"), VAP)
        self.assertEqual(radio_label(self.devices, VAP), VAP)

    def test_same_kind_radios_are_distinguishable(self):
        self.devices["wlx555"] = {"kind": "USB", "wifi": True}
        self.assertEqual(radio_label(self.devices, "wlx555"), "USB Wi-Fi (wlx555)")
        self.assertEqual(radio_label(self.devices, VAP, "compact", "wlan0"), "EXT-WiFi (wlan0)")

    def test_bus_match_is_separate_from_linux_interface_name(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            self.assertEqual(wifi_kind(path / "usb1" / "1-1.2" / "1-1.2:1.0"), "USB")
            self.assertEqual(wifi_kind(path / "mmc_host" / "mmc1" / "radio"), "Built-in")
            self.assertEqual(wifi_kind(path / "usb-backup" / "radio"), "Unknown")
            fake_resolve = lambda p: Path(root) / "sys" / "bus" / "sdio" if p.name == "subsystem" else p
            with patch.object(Path, "resolve", fake_resolve):
                self.assertEqual(wifi_kind(path / "radio"), "Built-in")

    def test_labels_render_on_active_map_and_client_card(self):
        ui = demo()
        ui.s.update(ap=VAP, source="wlan0", radios=ui.d.copy())
        client = dict(ui.s["clients"][0], port=VAP, signal="-49")
        ui.s["clients"] = [client]
        ui.d = {}  # The app reopened during an uplink outage.
        for style, wan, ap in (
            ("friendly", "USB Wi-Fi", "Built-in Wi-Fi"),
            ("compact", "EXT-WiFi", "INT-WiFi"),
            ("linux", "wlan1", VAP),
        ):
            ui.c["wifi_labels"] = style
            frame = Screen()
            with patch.object(frame, "txt", wraps=frame.txt) as draw:
                frame.dash(ui)
                text = [str(call.args[2]) for call in draw.call_args_list]
                self.assertTrue(any(line.startswith(wan + " ") for line in text))
                self.assertTrue(any(line.startswith(ap + " ") for line in text))
                draw.reset_mock()
                frame.devices(ui)
                self.assertIn(ap, [call.args[2] for call in draw.call_args_list])
