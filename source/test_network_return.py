import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import network_return as nr
from core import Problem


HOME = "083c0be1-1899-4fab-8576-d1bf2bc2e0ae"
HOTEL = "39bdde15-24cd-4329-a2e0-012f5509a448"


class NetworkReturn(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.net = root / "wlan0"
        self.net.mkdir()
        (self.net / "ifindex").write_text("3")
        (self.net / "address").write_text("02:44:66:aa:bb:cc")
        (self.net / "addr_assign_type").write_text("0")
        self.enterContext(patch.object(nr, "SYS", root))
        self.state = {"state": 100, "uuid": HOME, "auto": "yes", "managed": "yes"}
        self.mode = "managed"
        self.ops = []
        self.moment = 0
        self.activation_finishes = None
        self.cmd = self.enterContext(patch.object(nr, "cmd", side_effect=self.nm))
        self.enterContext(patch.object(nr.time, "monotonic", side_effect=lambda: self.moment))
        self.enterContext(patch.object(nr.time, "sleep", side_effect=self.sleep))
        self.wifi = {"wlan0": {"wifi": True}}
        self.opening = nr.capture(self.wifi)
        self.saved = self.opening["wlan0"].copy()

    def sleep(self, seconds):
        self.moment += seconds
        if self.activation_finishes is not None and self.moment >= self.activation_finishes and self.state["state"] == 50:
            self.state["state"] = 100

    def nm(self, *args, timeout):
        if args[:4] == ("nmcli", "-t", "-m", "multiline"):
            return "\n".join((
                f"GENERAL.STATE:{self.state['state']} (test)",
                f"GENERAL.CON-UUID:{self.state['uuid'] or '--'}",
                f"GENERAL.NM-MANAGED:{self.state['managed']}",
                f"GENERAL.AUTOCONNECT:{self.state['auto']}",
            ))
        self.ops.append(args)
        if args[:3] == ("nmcli", "device", "set"):
            self.state[{"managed": "managed", "autoconnect": "auto"}[args[4]]] = args[5]
        elif args[:5] == ("nmcli", "-w", "0", "connection", "up"):
            self.assertEqual(args[5:], ("uuid", HOME, "ifname", "wlan0"))
            self.state.update(uuid=args[6], state=50, auto="yes")
        elif args[:5] == ("nmcli", "-w", "0", "device", "disconnect"):
            self.state.update(uuid="", state=30, auto="no")
        elif args == ("iw", "dev", "wlan0", "info"):
            return f"Interface wlan0\n\ttype {self.mode}\n"
        elif args == ("iw", "dev", "wlan0", "set", "type", "managed"):
            self.mode = "managed"
        elif args[:3] != ("ip", "link", "set"):
            self.fail(f"Unexpected command {args}")
        return ""

    def test_use_opening_uuid_even_if_current_profile_changed(self):
        self.state["uuid"] = HOTEL
        self.assertEqual(nr.baseline("wlan0", self.opening, self.wifi["wlan0"])["uuid"], HOME)
        self.assertEqual(nr.baseline("wlan0", {}, self.wifi["wlan0"])["uuid"], HOTEL)
        self.assertEqual(set(self.saved), {"uuid", "managed", "auto", "wifi", "hardware", "index", "permanent_mac"})
        self.assertFalse(self.ops)

    def test_replaced_radio_gets_own_baseline_on_start_never_restores_foreign_radio(self):
        (self.net / "address").write_text("02:44:66:aa:bb:de")
        self.state["uuid"] = HOTEL
        self.assertEqual(nr.baseline("wlan0", self.opening, self.wifi["wlan0"])["uuid"], HOTEL)
        self.assertIn("original adapter", nr.restore({"wlan0": self.saved})["wlan0"])
        self.assertFalse(self.ops)

    def test_activation_waits_for_exact_uuid_and_connected_state_then_restores_auto(self):
        self.state.update(state=10, managed="no", uuid="", auto="no")
        self.saved.update(taken_for_lan=True, auto="no")
        self.mode = "AP"
        self.activation_finishes = 2
        self.assertEqual(nr.restore({"wlan0": self.saved}), {})
        self.assertGreaterEqual(self.moment, 2)
        self.assertEqual(self.mode, "managed")
        self.assertIn(("ip", "link", "set", "wlan0", "up"), self.ops)
        self.assertEqual(self.ops[-1], ("nmcli", "device", "set", "wlan0", "autoconnect", "no"))
        self.assertEqual(self.state, {"state": 100, "managed": "yes", "uuid": HOME, "auto": "no"})

    def test_acceptance_and_partial_activation_remain_retryable(self):
        self.state.update(uuid="", state=30)
        self.assertIn("wlan0", nr.restore({"wlan0": self.saved}))
        self.assertLessEqual(self.moment, nr.ACTIVATING_SECONDS)
        self.activation_finishes = self.moment + 0.5
        self.assertEqual(nr.restore({"wlan0": self.saved}), {})

    def test_no_bounce_or_global_operations_on_previously_active_current_wan(self):
        self.assertEqual(nr.restore({"wlan0": self.saved}), {})
        self.assertFalse(self.ops)

    def test_retry_respects_adapter_taken_by_another_bridge(self):
        (self.net / "master").mkdir()
        self.assertIn("another bridge", nr.restore({"wlan0": self.saved})["wlan0"])
        self.assertFalse(self.ops)

    def test_previously_disconnected_optional_autoconnect(self):
        for auto in ("yes", "no"):
            with self.subTest(auto=auto):
                self.state.update(state=100, uuid=HOTEL, auto="yes")
                self.assertEqual(nr.restore({"wlan0": self.saved | {"uuid": "", "auto": auto}}), {})
                self.assertEqual(self.state, {"state": 30, "managed": "yes", "uuid": "", "auto": auto})

    def test_unmanaged_baseline_returns_ownership_without_join(self):
        self.state.update(uuid="", state=30)
        self.assertEqual(nr.restore({"wlan0": self.saved | {"uuid": "", "managed": "no"}}), {})
        self.assertEqual(self.ops, [("nmcli", "device", "set", "wlan0", "managed", "no")])

    def test_usb_reenumeration_requires_original_hardware(self):
        (self.net / "ifindex").write_text("55")
        self.assertEqual(nr.restore({"wlan0": self.saved}), {})
        (self.net / "addr_assign_type").write_text("3")
        self.assertIn("wlan0", nr.restore({"wlan0": self.saved}))
        self.assertFalse(self.ops)

    def test_randomized_station_address_does_not_hide_hardware_identity(self):
        (self.net / "phy80211").mkdir()
        (self.net / "phy80211/macaddress").write_text("02:44:66:aa:bb:cc")
        (self.net / "addr_assign_type").write_text("3")
        (self.net / "address").write_text("aa:bb:cc:dd:ee:ff")
        (self.net / "ifindex").write_text("12")
        self.assertEqual(nr.restore({"wlan0": self.saved}), {})
        self.assertFalse(self.ops)

    def test_slow_address_acquisition_can_finish(self):
        self.state.update(state=30, uuid="")
        self.activation_finishes = 21
        self.assertEqual(nr.restore({"wlan0": self.saved}), {})
        self.assertGreaterEqual(self.moment, 21)

    def test_unreadable_or_missing_device_never_claims_success(self):
        self.cmd.side_effect = Problem("NetworkManager unavailable")
        self.assertEqual(nr.capture(self.wifi), {})
        with self.assertRaises(Problem):
            nr.baseline("wlan0", None, self.wifi["wlan0"])
        self.assertIn("wlan0", nr.restore({"wlan0": self.saved}))
        (self.net / "ifindex").unlink()
        self.assertIn("missing", nr.restore({"wlan0": self.saved})["wlan0"])

    def test_missing_uuid_is_not_disconnected_if_nm_says_activated(self):
        self.state["uuid"] = ""
        self.assertEqual(nr.capture(self.wifi), {})
        self.assertIn("wlan0", nr.restore({"wlan0": self.saved}))
