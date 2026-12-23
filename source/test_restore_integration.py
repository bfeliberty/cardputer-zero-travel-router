"""Recovery entry points after the router service process has disappeared."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import network_return
import router
from core import get, save


class InterruptedService(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            router, RUN=self.root, SYS=self.root / "sys", STATE=self.root / "restore.json",
            STATUS=self.root / "status.json", REQUEST=self.root / "request.json",
            HOST=self.root / "hostapd.conf", VPN_JOURNAL=self.root / "vpn.json",
        ))
        self.enterContext(patch.object(router.os, "umask"))
        self.enterContext(patch.object(router, "ask", side_effect=AssertionError("unexpected system command")))
        self.enterContext(patch.object(router, "cmd", side_effect=AssertionError("unexpected system command")))
        self.enterContext(patch.object(network_return, "SYS", router.SYS))
        net = router.SYS / "wlan0"
        (net / "device").mkdir(parents=True)
        (net / "ifindex").write_text("7")
        (net / "address").write_text("02:dc:0f:a0:12:01")
        (net / "addr_assign_type").write_text("0")
        self.target = {
            **network_return.network_identity("wlan0"),
            "uuid": "5477c0e3-1d49-4c3c-a43d-7cd568b4cb66", "wifi": True,
            "managed": "yes", "auto": "no", "taken_for_lan": False,
        }

    def invoke(self, argument):
        with patch.object(sys, "argv", ["router.py", argument]):
            try:
                return router.main()
            except SystemExit as exit_status:
                return exit_status.code

    def interrupt(self, targets):
        save(router.STATUS, {"phase": "Running", "message": "Online"})
        save(router.STATE, {"network": targets, "recover": {}, "forward": {}})

    def test_interrupted_session_defers_only_failed_port_then_retry_finishes(self):
        self.interrupt({"wlan0": self.target, "eth0": {"uuid": "", "taken_for_lan": True}})
        calls = []

        def emulate_network_manager(entries):
            calls.append(set(entries))
            return {"wlan0": "Original Wi-Fi unavailable"} if len(calls) == 1 else {}

        with patch.object(network_return, "restore", side_effect=emulate_network_manager):
            self.invoke("--restore")
            initial = get(router.STATUS)
            self.assertEqual(initial["phase"], "Restore pending")
            self.assertFalse(initial["restore_complete"])
            self.assertTrue(initial["network_pending"])
            self.assertFalse(router.STATE.exists())
            pending = get(router.pending_path())
            self.assertEqual(set(pending["network"]), {"wlan0"})
            self.assertEqual(pending["network"]["wlan0"]["uuid"], self.target["uuid"])
            self.assertEqual(set(pending["errors"]), {"wlan0"})

            self.assertIn(self.invoke("--retry-network"), (None, 0))
            self.assertEqual(calls, [{"wlan0", "eth0"}, {"wlan0"}])
            final = get(router.STATUS)
            self.assertEqual(final["phase"], "Idle")
            self.assertTrue(final["restore_complete"])
            self.assertFalse(router.pending_path().exists())
            self.invoke("--restore")
            self.assertEqual(calls, [{"wlan0", "eth0"}, {"wlan0"}])

    def test_interrupted_session_awaits_nm_activation_on_unchanged_wan_radio(self):
        self.interrupt({"wlan0": self.target})
        hotel = "63f577fc-e7f1-4ea3-a663-250883fb02ca"
        wanted = self.target["uuid"]
        events = []
        requested = False
        associating = False
        auto = "yes"

        def nmcli(*args, **kwargs):
            nonlocal requested, associating, auto
            if args == ("nmcli", "-t", "-m", "multiline", "-f", network_return.FIELDS, "device", "show", "wlan0"):
                state, uid = (70 if associating else 100, wanted if requested else hotel)
                associating = False
                events.append((state, uid, auto))
                return (f"GENERAL.STATE:{state}\nGENERAL.CON-UUID:{uid}\n"
                        f"GENERAL.NM-MANAGED:yes\nGENERAL.AUTOCONNECT:{auto}")
            if args == ("nmcli", "-w", "0", "connection", "up", "uuid", wanted, "ifname", "wlan0"):
                requested = associating = True
            elif args == ("nmcli", "device", "set", "wlan0", "autoconnect", "no"):
                auto = "no"
            else:
                self.fail(f"Unexpected reconnect command {args!r}")
            events.append(args)
            return ""

        with patch.object(network_return, "cmd", side_effect=nmcli), patch.object(network_return.time, "sleep"):
            self.invoke("--restore")
        self.assertEqual(events[-1], (100, wanted, "no"))
        self.assertIn((70, wanted, "yes"), events)
        self.assertEqual(sum(row[:4] == ("nmcli", "-w", "0", "connection") for row in events), 1)
        final = get(router.STATUS)
        self.assertEqual(final["phase"], "Error")
        self.assertTrue(final["restore_complete"])
        self.assertFalse(router.STATE.exists())
        self.assertFalse(router.pending_path().exists())

    def test_retry_cannot_steal_an_interface_from_a_running_session(self):
        self.interrupt({"wlan1": self.target})
        old = {"network": {"wlan0": self.target}, "errors": {"wlan0": "Original Wi-Fi unavailable"}}
        save(router.pending_path(), old)
        running = get(router.STATUS)
        owned = get(router.STATE)
        with patch.object(network_return, "restore", side_effect=AssertionError("unexpected reconnect")):
            self.invoke("--retry-network")
        self.assertEqual(get(router.STATE), owned)
        self.assertEqual(get(router.STATUS), running)
        self.assertEqual(get(router.pending_path()), old)
