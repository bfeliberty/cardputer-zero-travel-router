import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import live_control as live
from core import Problem


class LiveRequests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "hotspot.json"
        self.current = {"vpn": False, "exit_node": "", "ad_block": False, "check": True}
        live.save_preferences(self.config, {**self.current, "theme": "Teal", "key": "fixture only"})
        self.service = live.SessionControl(self.root, self.config)
        self.status = {"phase": "Running", **self.service.status_fields(self.current)}
        live._write(self.root / "status.json", self.status)
        roots = patch.object(live, "RUN", self.root)
        roots.start()
        self.addCleanup(roots.stop)

    def pending(self, **changes):
        packet = {
            "session_id": self.service.session_id,
            "revision": 0,
            "request_id": "b" * 32,
            "changes": changes,
        }
        live._write(self.root / "change.json", packet)
        return packet

    def result(self):
        return live._read(self.root / "change-result.json")

    def test_browser_port_change_from_legacy_snapshot_preserves_other_preferences(self):
        stored = live._read(self.config)
        stored.update(share_folder={"volume": "sd", "folder": "Trips"}, share_mode="ro")
        live._write(self.config, stored)
        files = self.service.files = Mock()
        files.status.side_effect = live.share_service.options
        files.configure.side_effect = lambda c, desired: c.update(desired)
        apply_policy = Mock()
        with ThreadPoolExecutor() as threads:
            request = threads.submit(live.change, self.status, share_port=8081)
            for _ in range(150):
                if (self.root / "change.json").exists() or request.done():
                    break
                time.sleep(0.01)
            self.service.poll(self.current, apply_policy)
            result = request.result(timeout=3)
        self.assertTrue(result["ok"])
        self.assertEqual(result["share_port"], 8081)
        self.assertEqual(result["revision"], 1)
        self.assertEqual(live._read(self.config), dict(stored, share_port=8081))
        apply_policy.assert_not_called()

    def test_invalid_browser_port_and_stale_port_request_cannot_change_service_or_preferences(self):
        previous = self.config.read_bytes()
        self.service.files = Mock()
        self.service.files.status.side_effect = live.share_service.options
        for port in (True, "8081", None, -1, 0, 445, 1023, 65536, 8081.5):
            with self.subTest(port=port):
                with self.assertRaises(Problem):
                    live.save_preferences(self.config, {"share_port": port})
                with self.assertRaises(Problem):
                    live.change(self.status, share_port=port)
                self.pending(share_port=port)
                self.service.poll(self.current, Mock())
                self.assertFalse(self.result()["ok"])
        self.service.revision += 1
        self.pending(share_port=8081)
        self.service.poll(self.current, Mock())
        self.assertFalse(self.result()["ok"])
        self.service.files.configure.assert_not_called()
        self.assertEqual(self.config.read_bytes(), previous)

    def test_retire_current_share_preserves_other_saved_selection(self):
        volume = "home:" + "1" * 32
        other = {"volume": "home:" + "2" * 32, "path": ""}
        files = self.service.files = Mock()
        files.status.side_effect = live.share_service.options
        files.configure.side_effect = lambda c, desired: c.update(desired)
        for saved in (other, {"volume": volume, "path": ""}):
            with self.subTest(saved=saved):
                self.current.update(share_mode="rw", share_folder={"volume": volume, "path": ""})
                live._write(self.config, {"theme": "Amber", "share_folder": saved, "share_mode": "ro"})
                packet = self.pending(share_mode="off", share_folder={})
                packet.update(revision=self.service.revision, retire_home=volume)
                live._write(self.root / "change.json", packet)
                self.service.poll(self.current, Mock())
                self.assertTrue(self.result()["ok"])
                self.assertEqual(self.current["share_mode"], "off")
                matching = saved["volume"] == volume
                self.assertEqual(live._read(self.config), {"theme": "Amber",
                    "share_mode": "off" if matching else "ro", "share_folder": {} if matching else other})

    def test_retire_rechecks_target_and_only_accepts_stopping_file_share(self):
        volume = "home:" + "1" * 32
        self.current.update(share_folder={"volume": volume}, share_mode="rw")
        files = self.service.files = Mock()
        files.status.side_effect = live.share_service.options
        apply = Mock()
        for target, changes in (("home:" + "2" * 32, {"share_mode": "off", "share_folder": {}}),
                                (volume, {"ad_block": True})):
            with self.subTest(changes=changes):
                packet = self.pending(**changes)
                live._write(self.root / "change.json", {**packet, "retire_home": target})
                self.service.poll(self.current, apply)
                self.assertFalse(self.result()["ok"])
                self.assertEqual(self.current["share_mode"], "rw")
        files.configure.assert_not_called()
        apply.assert_not_called()

    def test_bridge_rejects_live_policy_changes_without_overwriting_router_preferences(self):
        live.save_preferences(self.config, {"ad_block": True, "vpn": True, "check": True})
        previous = self.config.read_bytes()
        self.current.update(network_mode="bridge", check=False)
        apply = Mock()
        for changes in ({"ad_block": True}, {"vpn": True}, {"check": True}, {"ad_block": False}):
            with self.subTest(changes=changes):
                self.pending(**changes)
                self.service.poll(self.current, apply)
                self.assertFalse(self.result()["ok"])
                self.assertIn("bridge", self.result()["message"])
                self.assertEqual(self.result()["revision"], 0)
                self.assertEqual(self.config.read_bytes(), previous)
        apply.assert_not_called()

    def test_request_reply_and_concurrent_update(self):
        seen = threading.Event()

        def apply(desired):
            self.assertEqual(desired["ad_block"], True)
            self.current.update(desired)
            live.save_preferences(self.config, {"theme": "Amber"})
            seen.set()
            return "Renew client DNS."

        with ThreadPoolExecutor() as threads:
            first = threads.submit(live.change, self.status, ad_block=True)
            for _ in range(150):
                if (self.root / "change.json").exists():
                    break
                time.sleep(0.01)
            self.assertTrue((self.root / "change.json").exists())
            with self.assertRaisesRegex(Problem, "progress|pending"):
                live.change(self.status, check=False)
            self.service.poll(self.current, apply)
            result = first.result(timeout=3)
        self.assertTrue(seen.is_set())
        self.assertEqual((result["message"], result["revision"]), ("Renew client DNS.", 1))
        self.assertTrue(result["policy"]["ad_block"])
        stored = live._read(self.config)
        self.assertEqual(
            (stored["ad_block"], stored["theme"], stored["key"]), (True, "Amber", "fixture only")
        )
        self.assertNotIn("fixture only", json.dumps(result))
        self.assertNotIn("key", result["policy"])

    def test_bridge_refuses_even_current_revision_without_writing_private_preferences(self):
        persisted = self.config.read_bytes()
        self.current.update(network_mode="bridge", check=False)
        never_apply = Mock(side_effect=AssertionError("bridge attempted to change routing"))
        for changes in ({"ad_block": True}, {"vpn": True, "exit_node": "100.64.1.1"}, {"check": True}):
            with self.subTest(changes=changes):
                self.pending(**changes)
                self.service.poll(self.current, never_apply)
                result = self.result()
                self.assertFalse(result["ok"])
                self.assertEqual(result["revision"], 0)
                self.assertIn("bridge", result["message"].lower())
                self.assertEqual(result["policy"], {"vpn": False, "ad_block": False, "exit_node": "", "check": False})
                self.assertEqual(self.config.read_bytes(), persisted)
        never_apply.assert_not_called()

    def test_policy_validation_and_obsolete_commands(self):
        never = Mock(side_effect=AssertionError("unexpected network operation"))
        for changes in (
            {"wan": "eth1"},
            {"vpn": 1},
            {"vpn": True, "exit_node": "192.0.2.1"},
            {"ad_block": "On"},
            {"exit_node": []},
        ):
            with self.subTest(changes=changes):
                self.pending(**changes)
                self.service.poll(self.current, never)
                self.assertFalse(self.result()["ok"])
        packet = self.pending(check=False)
        packet["revision"] = 1
        live._write(self.root / "change.json", packet)
        self.service.poll(self.current, never)
        self.assertIn("retry", self.result()["message"])
        packet["session_id"] = "older"
        live._write(self.root / "change.json", packet)
        self.service.poll(self.current, never)
        self.assertFalse((self.root / "change.json").exists())
        never.assert_not_called()
        self.assertEqual(self.service.revision, 0)

    def test_error_reports_effective_protection_without_saving_a_failed_request(self):
        def reject(desired):
            raise Problem("Home PC unavailable")

        self.pending(vpn=True, exit_node="100.64.0.7")
        self.service.poll(self.current, reject)
        self.assertFalse(self.result()["ok"])
        self.assertIn("Direct routing is still active", self.result()["message"])
        self.assertFalse(self.result()["policy"]["vpn"])
        self.assertFalse(live._read(self.config)["vpn"])

        def suspended(desired):
            self.current.update(desired)
            raise Problem("Client traffic paused")

        self.pending(vpn=True, exit_node="100.64.0.7")
        self.service.poll(self.current, suspended)
        self.assertFalse(self.result()["ok"])
        self.assertTrue(self.result()["policy"]["vpn"])
        self.assertEqual(self.result()["revision"], 1)
        self.assertTrue(live._read(self.config)["vpn"])

    def test_client_rejects_old_session_before_submitting(self):
        with self.assertRaises(Problem):
            live.change({**self.status, "session_id": "old"}, ad_block=True)
        self.assertFalse((self.root / "change.json").exists())

    def test_corrupt_preferences_are_preserved(self):
        self.config.write_text("damaged", encoding="utf-8")
        with self.assertRaises(Problem):
            live.save_preferences(self.config, {"theme": "Amber"})
        self.assertEqual(self.config.read_text(), "damaged")


if __name__ == "__main__":
    unittest.main()
