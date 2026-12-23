import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import home_profiles as hp
import live_control
from core import Problem


class HomeProfiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "home-pcs"
        self.addCleanup(patch.stopall)
        patch.object(hp, "DIRECTORY", self.directory).start()
        self.spec = {
            "label": "Gaming PC",
            "ip": "100.95.4.1",
            "share": "Travel Files",
            "username": r"MYPC\travelfiles",
        }

    def test_multiple_profiles_listing_redaction_and_retained_credentials(self):
        first = hp.save_profile(self.spec, "test-only, password=123")
        second = hp.save_profile(
            {**self.spec, "label": "Laptop", "ip": "100.95.4.2"}, "other"
        )
        self.assertEqual(hp.list_profiles(), [first, second])
        with hp.lease("home:" + first["id"]) as cfg:
            self.assertEqual(
                (cfg["domain"], cfg["username"], cfg["password"]),
                ("MYPC", "travelfiles", "test-only, password=123"),
            )
            with self.assertRaises(Problem):
                hp.remove_profile(first["id"])
            with self.assertRaises(Problem):
                hp.save_profile({**first, "label": "Rename"})
        renamed = hp.save_profile({**first, "label": "Big PC"})
        self.assertEqual(hp.get_profile(first["id"]), renamed)
        self.assertNotIn("password", repr(hp.list_profiles()))
        with self.assertRaises(Problem):
            hp.save_profile({**first, "username": "DifferentUser"})
        hp.remove_profile(first["id"])
        self.assertEqual(hp.list_profiles(), [second])

    def test_reject_non_peer_ip_unsafe_share_names_and_multiline_secret(self):
        for edits in (
            {"ip": "192.168.1.1"},
            {"ip": "home.test"},
            {"share": "C$"},
            {"share": "IPC$"},
            {"share": "a/b"},
            {"username": "user\nline"},
        ):
            with self.subTest(edits=edits), self.assertRaises(Problem):
                hp.save_profile({**self.spec, **edits}, "test")
        for value in ("", "line\nline", "abc\0def"):
            with self.assertRaises(Problem):
                hp.save_profile(self.spec, value)
        self.assertEqual(hp.list_profiles(), [])

    def test_peer_identity_pinned_and_credentials_private(self):
        saved = hp.save_profile(self.spec, "sample")
        key = saved["id"]
        with hp.lease(key):
            hp.pin_peer(key, "my-node", "home-node")
            hp.pin_peer(key, "my-node", "home-node")
            for self_id, peer_id in (
                ("different-tailnet", "home-node"),
                ("my-node", "reused-address"),
            ):
                with self.assertRaisesRegex(Problem, "identity changed"):
                    hp.pin_peer(key, self_id, peer_id)
        with self.assertRaises(Problem):
            hp.save_profile({**saved, "ip": "100.95.4.9"})
        hp.save_profile({**saved, "ip": "100.95.4.9"}, "new-password")
        with hp.lease(key):
            hp.pin_peer(key, "my-node", "new-home-node")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
            self.assertEqual(
                stat.S_IMODE((self.directory / (key + ".json")).stat().st_mode), 0o600
            )
        self.assertEqual(list(self.directory.glob("*.part")), [])

    def test_bad_profile_id_cannot_read_or_remove_an_unrelated_file(self):
        for key in ("../hotspot", "home:../../../other", "", None):
            with self.subTest(key=key), self.assertRaises(Problem):
                hp.get_profile(key)
            with self.assertRaises(Problem):
                hp.remove_profile(key)

    def test_delete_deselects_only_this_profile_and_rejects_a_stale_write(self):
        first = hp.save_profile(self.spec, "sample")
        second = hp.save_profile({**self.spec, "label": "Second PC"}, "sample-2")
        config = self.directory.parent / "hotspot.json"
        selected = {"share_folder": {"volume": "home:" + first["id"], "folder": ""}, "share_mode": "rw"}
        extra = {"vpn": True, "ssid": "Travel", "theme": "Amber"}
        live_control.save_preferences(config, {**selected, **extra})
        before = config.read_bytes()
        hp.remove_profile(second["id"], config_path=config)
        self.assertEqual(config.read_bytes(), before)
        with hp.lease(first["id"]), self.assertRaises(Problem):
            hp.remove_profile(first["id"], config_path=config)
        self.assertEqual(config.read_bytes(), before)
        hp.remove_profile(first["id"], config_path=config)
        hp.remove_profile(first["id"], config_path=config)
        with self.assertRaises(Problem):
            live_control.save_preferences(config, selected)
        self.assertEqual(live_control._read(config), {**extra, "share_mode": "off", "share_folder": {}})
        self.assertFalse(hp.list_profiles())

    def test_invalid_saved_record_can_be_removed_without_reading_its_contents_in_the_ui(self):
        good = hp.save_profile(self.spec, "sample")
        bad = hp.save_profile({**self.spec, "label": "Second PC"}, "sample-2")
        path = self.directory / (bad["id"] + ".json")
        path.write_text('{"password":"dummy-data"', encoding="utf-8")
        listed = {record["id"]: record for record in hp.list_profiles()}
        self.assertEqual(listed[good["id"]], good)
        self.assertTrue(listed[bad["id"]]["unreadable"])
        self.assertNotIn("dummy-data", str(listed))
        hp.remove_profile(bad["id"])
        self.assertEqual(hp.list_profiles(), [good])

    def test_failed_preferences_write_keeps_profile_and_its_saved_selection(self):
        profile = hp.save_profile(self.spec, "sample")
        config = self.directory.parent / "hotspot.json"
        selected = {"share_folder": {"volume": "home:" + profile["id"], "folder": ""}, "share_mode": "ro"}
        live_control.save_preferences(config, selected)
        with patch.object(live_control, "_write", side_effect=OSError("Storage unavailable")), self.assertRaises(OSError):
            hp.remove_profile(profile["id"], config_path=config)
        self.assertEqual(live_control._read(config), selected)
        self.assertEqual(hp.get_profile(profile["id"]), profile)
