"""Router journal ownership, ordered teardown, and deferred network return."""

import json
import unittest
from unittest.mock import patch

import core
import router
from test_router import SimulatedService


class ReturnJournal(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = SimulatedService()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.config = fixture.a.c
        self.session = router.Session()
        self.uid = "9096b830-2e12-4245-9426-8aa0d33ba733"

    def opening(self, name, uuid=""):
        return {
            "uuid": uuid, "managed": "yes", "auto": "yes", "wifi": name.startswith("wlan"),
            "index": "7", "hardware": "fixture/" + name, "permanent_mac": "",
        }

    def test_records_opening_wan_and_actual_ports_before_first_detach(self):
        self.config["opening_network"] = {
            "wlan1": self.opening("wlan1", self.uid),
            "wlan0": self.opening("wlan0", self.uid),
            "unrelated": {"should_never_be_journaled": True},
        }
        detach = router.detach
        first = []

        def observe(name):
            if not first:
                first.append(core.get(router.STATE))
            detach(name)

        with patch.object(router, "detach", side_effect=observe):
            self.session.setup(self.config)
        network = first[0]["network"]
        self.assertEqual(set(network), {"wlan0", "wlan1"})
        self.assertTrue(network["wlan0"]["taken_for_lan"])
        self.assertFalse(network["wlan1"]["taken_for_lan"])
        self.assertEqual(network["wlan1"]["uuid"], self.uid)
        record = core.get(router.STATE)
        self.assertEqual(set(record["network"]), {"wlan0", "wlan1", "eth0"})
        self.assertNotIn("should_never_be_journaled", json.dumps(record))
        self.assertEqual(self.session.close(), [])

    def test_early_failure_restores_only_affected_ports(self):
        self.config["opening_network"] = {"wlan1": self.opening("wlan1", self.uid)}
        with patch.object(router, "detach", side_effect=core.Problem("device busy")):
            with self.assertRaisesRegex(core.Problem, "device busy"):
                self.session.setup(self.config)
        with patch.object(router.network_return, "restore", return_value={}) as restore:
            self.assertEqual(self.session.close(), [])
        self.assertEqual(set(restore.call_args.args[0]), {"wlan1", "wlan0"})
        self.assertFalse(router.STATE.exists())

    def test_shared_radio_records_physical_not_virtual(self):
        self.config.update(wan="wlan0", ap="wlan0", wire="")
        self.config["opening_network"] = {"wlan0": self.opening("wlan0", self.uid)}
        with patch.object(router.Session, "wan", side_effect=core.Problem("join stopped")):
            with self.assertRaisesRegex(core.Problem, "join stopped"):
                self.session.setup(self.config)
        self.assertEqual(set(core.get(router.STATE)["network"]), {"wlan0"})
        self.assertFalse(core.get(router.STATE)["network"]["wlan0"]["taken_for_lan"])
        self.assertEqual(self.session.close(), [])

    def test_retry_waits_for_bridge_and_profile_removal(self):
        row = self.opening("wlan0", self.uid) | {"taken_for_lan": True}
        core.save(router.STATE, {"network": {"wlan0": row}, "bridge": True})
        (router.SYS / core.BR).mkdir()
        with patch.object(router, "ask", return_value=""), patch.object(router.network_return, "restore") as nm:
            self.assertIn(core.BR, router.restore())
            nm.assert_not_called()
        (router.SYS / core.BR).rmdir()
        core.save(router.STATE, {"network": {"wlan0": row}, "profile": self.uid})
        with patch.object(router, "cmd", side_effect=core.Problem("NM down")), patch.object(router.network_return, "restore") as nm:
            self.assertIn("uplink", router.restore())
            nm.assert_not_called()
        self.assertTrue(router.STATE.exists())
        with patch.object(router.network_return, "restore", return_value={}) as nm:
            self.assertEqual(router.restore(), [])
            nm.assert_called_once_with({"wlan0": row})
        self.assertFalse(router.STATE.exists())

    def test_deferred_record_does_not_block_new_session_or_touch_unrelated(self):
        older = self.opening("wlan3", self.uid) | {"taken_for_lan": False}
        core.save(router.pending_path(), {"network": {"wlan3": older}, "errors": {"wlan3": "unplugged"}})
        self.session.setup(self.config)
        with patch.object(router.network_return, "restore", return_value={}) as nm:
            self.assertTrue(self.session.close())
        self.assertNotIn("wlan3", nm.call_args.args[0])
        self.assertFalse(router.STATE.exists())
        self.assertEqual(core.get(router.pending_path())["network"], {"wlan3": older})

    def test_keep_current_releases_only_deferred_baseline(self):
        pending = {"network": {"wlan1": self.opening("wlan1", self.uid)}, "errors": {"wlan1": "unplugged"}}
        core.save(router.pending_path(), pending)
        core.save(router.STATE, {"bridge": True})
        with self.assertRaises(core.Problem):
            router.keep_current_network()
        self.assertEqual(core.get(router.pending_path()), pending)
        router.STATE.unlink()
        tables = {"nftables": [{"table": {"family": "inet", "name": core.TABLE}}]}
        with patch.object(router, "cmd", return_value=json.dumps(tables)), self.assertRaises(core.Problem):
            router.keep_current_network()
        self.assertEqual(core.get(router.pending_path()), pending)
        with patch.object(router, "cmd", return_value='{"nftables":[]}'), patch.object(
            router.network_return, "restore", side_effect=AssertionError("changed a network")
        ):
            router.keep_current_network()
        self.assertFalse(router.pending_path().exists())
        final = core.get(router.STATUS)
        self.assertEqual(final["phase"], "Idle")
        self.assertTrue(final["baseline_released"])
        self.assertFalse(final["restore_complete"])
        self.assertFalse(final["network_pending"])

    def test_start_ownership_is_visible_before_acknowledging_request(self):
        core.save(router.REQUEST, self.config)
        real_status = router.status
        observed = []

        def watch(phase, *args, **kw):
            if not observed:
                observed.append((phase, router.REQUEST.exists()))
            real_status(phase, *args, **kw)

        with patch.object(router.sys, "argv", ["router.py"]), patch.object(router.signal, "signal"), patch.object(
            router, "status", side_effect=watch
        ):
            router.run_service()
        self.assertEqual(observed, [("Starting", True)])
        self.assertEqual(core.get(router.STATUS)["phase"], "Idle")

    def test_legacy_entries_migrate_independently(self):
        old = {"auto": "no", "managed": True, "uuid": self.uid, "wifi": True}
        state = {"recover": {n: old for n in ("wlan0", "wlan1")}, "indices": {"wlan1": "9"}}
        identity = {"index": "7", "permanent_mac": "", "hardware": "fixture/usb"}
        core.save(router.STATE, state)
        def emulate(entries):
            self.assertEqual(entries["wlan0"], dict(identity, uuid=self.uid, wifi=True,
                                                    managed="yes", auto="no", taken_for_lan=True))
            self.assertNotIn("wlan1", entries)
            return {}

        with (
            patch.object(router.network_return, "network_identity", return_value=identity),
            patch.object(router.network_return, "device_state", return_value={"managed": "no", "uuid": ""}),
            patch.object(router.network_return, "restore", side_effect=emulate),
        ):
            self.assertIn("wlan1", " ".join(router.restore()))
        self.assertFalse(router.STATE.exists())
        self.assertEqual(set(core.get(router.pending_path())["network"]), {"wlan1"})
