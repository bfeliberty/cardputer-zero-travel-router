import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import live_control
import router
import share_service as files
from core import BR, Problem


class FileSessionTests(unittest.TestCase):
    def setUp(self):
        self.config = {"vpn": True, "exit_node": "100.64.0.10", "ad_block": True}
        self.folder_token = {"volume": "sd", "folder": "Photos"}
        self.desired = {"share_mode": "rw", "share_folder": self.folder_token}
        self.gate = Mock()
        self.share = files.FileShare(self.gate)
        self.share.gateway = "192.168.73.1"
        self.folder = Mock(fd=11, uid=1000, gid=1000, label="SD / Photos")
        self.folder.free_bytes.return_value = 5231
        self.folder.valid.return_value = True
        self.open_folder = self.enterContext(patch.object(files.share_storage, "open_folder", return_value=self.folder))
        self.enterContext(patch.object(files.socket, "SO_BINDTODEVICE", 25, create=True))
        self.sockets = self.enterContext(patch.object(files.socket, "socket"))
        self.listener = self.sockets.return_value
        self.listener.getsockname.return_value = (self.share.gateway, 8080)
        self.launch = self.enterContext(patch.object(files, "launch_worker"))
        self.worker = self.launch.return_value
        self.worker.poll.return_value = None

    def test_worker_bound_to_private_gateway_and_lan_only(self):
        self.share.configure(self.config, self.desired)
        self.listener.setsockopt.assert_any_call(files.socket.SOL_SOCKET, files.socket.SO_BINDTODEVICE, BR.encode() + b"\0")
        self.listener.bind.assert_called_once_with(("192.168.73.1", 8080))
        self.open_folder.assert_called_once_with(self.folder_token, writable=True)
        self.gate.assert_called_once_with(8080)
        self.assertEqual(self.share.status(self.config)["share_url"], "http://192.168.73.1:8080/")
        self.assertEqual(self.share.status(self.config)["share_free"], 5231)
        self.share.configure(self.config, self.desired)
        self.worker.terminate.assert_not_called()
        self.share.configure(self.config, dict(self.desired, share_mode="ro"))
        self.assertEqual(self.open_folder.call_args.kwargs, {"writable": False})
        self.assertEqual([c.args for c in self.gate.call_args_list], [(8080,), (None,), (8080,)])
        self.assertEqual(self.config["vpn"], True)
        self.share.configure(self.config, dict(self.desired, share_mode="off"))
        self.assertEqual(self.share.status(self.config)["share_state"], "off")
        self.assertEqual(self.share.status(self.config)["share_url"], "")

    def test_unplug_fails_closed_and_waits_for_an_explicit_retry(self):
        self.share.configure(self.config, self.desired)
        self.folder.valid.return_value = False
        self.share.check()
        self.worker.terminate.assert_called_once()
        self.folder.close.assert_called_once()
        self.listener.close.assert_called_once()
        self.assertEqual(self.share.status(self.config)["share_state"], "unavailable")
        self.assertEqual(self.share.status(self.config)["share_url"], "")
        self.share.check()
        self.assertEqual(self.open_folder.call_count, 1)

    def test_binding_or_permission_error_does_not_open_the_firewall(self):
        self.listener.bind.side_effect = OSError("busy")
        with self.assertRaises(Problem):
            self.share.configure(self.config, self.desired)
        self.assertEqual(self.share.status(self.config)["share_state"], "unavailable")
        self.gate.assert_not_called()
        self.folder.close.assert_called_once()
        self.assertEqual(self.config["ad_block"], True)

    def test_unavailable_share_recovers_with_new_port_and_old_busy_service_untouched(self):
        self.listener.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
        with self.assertRaisesRegex(Problem, "port 8080.*Browser port"):
            self.share.configure(self.config, self.desired)
        self.gate.assert_not_called()
        self.listener.bind.side_effect = None
        self.listener.getsockname.return_value = (self.share.gateway, 8081)
        self.share.configure(self.config, {"share_port": 8081})
        self.listener.bind.assert_called_with((self.share.gateway, 8081))
        self.launch.assert_called_once_with(self.listener, self.folder, "rw", 8081)
        self.gate.assert_called_once_with(8081)
        self.assertEqual(self.share.status(self.config)["share_url"], "http://192.168.73.1:8081/")
        self.assertEqual(self.share.published_port, 8081)

    def test_busy_live_switch_preserves_running_worker_address_and_firewall(self):
        self.share.configure(self.config, self.desired)
        candidate = self.sockets.return_value = Mock()
        candidate.listen.side_effect = OSError(errno.EADDRINUSE, "busy")
        with self.assertRaisesRegex(Problem, "8081"):
            self.share.configure(self.config, {"share_port": 8081})
        self.assertEqual(self.config["share_port"], 8080)
        self.assertEqual(self.share.status(self.config)["share_url"], "http://192.168.73.1:8080/")
        self.worker.terminate.assert_not_called()
        self.gate.assert_called_once_with(8080)
        candidate.close.assert_called_once()
        self.listener.close.assert_not_called()

    def test_live_switch_keeps_open_folder_and_retires_old_listener_after_gate_switch(self):
        self.share.configure(self.config, self.desired)
        candidate = self.sockets.return_value = Mock()
        candidate.getsockname.return_value = (self.share.gateway, 9001)
        next_worker = self.launch.return_value = Mock()
        next_worker.poll.return_value = None
        def verify_ready(port):
            self.assertEqual(port, 9001)
            self.launch.assert_called_with(candidate, self.folder, "rw", 9001)
            self.worker.terminate.assert_not_called()
            self.listener.close.assert_not_called()
        self.gate.side_effect = verify_ready
        self.share.configure(self.config, {"share_port": 9001})
        self.assertEqual(self.config["share_port"], 9001)
        self.open_folder.assert_called_once()
        self.worker.terminate.assert_called_once()
        self.listener.close.assert_called_once()
        self.assertEqual(self.share.status(self.config)["share_url"], "http://192.168.73.1:9001/")
        self.assertIs(self.share.worker, next_worker)

    def test_failed_firewall_switch_restores_old_port_and_retires_candidate(self):
        self.share.configure(self.config, self.desired)
        candidate = self.sockets.return_value = Mock()
        candidate.getsockname.return_value = (self.share.gateway, 8081)
        next_worker = self.launch.return_value = Mock()
        next_worker.poll.return_value = None
        self.gate.side_effect = [Problem("gate update failed"), None]
        with self.assertRaisesRegex(Problem, "gate update failed"):
            self.share.configure(self.config, {"share_port": 8081})
        self.assertEqual([call.args for call in self.gate.call_args_list], [(8080,), (8081,), (8080,)])
        candidate.close.assert_called_once()
        next_worker.terminate.assert_called_once()
        self.worker.terminate.assert_not_called()
        self.listener.close.assert_not_called()
        self.assertEqual(self.config["share_port"], 8080)

    def test_failed_combined_change_restores_active_configuration(self):
        self.share.configure(self.config, self.desired)
        old = self.listener
        candidate, restore = Mock(), Mock()
        restore.getsockname.return_value = (self.share.gateway, 8080)
        self.sockets.side_effect = [candidate, restore]
        self.open_folder.side_effect = [Problem("unavailable folder"), self.folder]
        with self.assertRaisesRegex(Problem, "Previous file share restored"):
            self.share.configure(self.config, {"share_port": 8081, "share_mode": "ro"})
        self.assertEqual(self.share.status(self.config)["share_url"], "http://192.168.73.1:8080/")
        self.assertEqual(self.config["share_mode"], "rw")
        old.close.assert_called_once()
        candidate.close.assert_called_once()
        restore.close.assert_not_called()

    def test_home_revalidates_the_relay_after_mount_and_before_starting_the_worker(self):
        order = []
        remote = {"share_mode": "rw", "share_folder": {"volume": "home:" + "a" * 32, "folder": ""}}
        self.share.home.open = Mock(side_effect=lambda *_: order.append("mount") or self.folder)
        self.share.home.check = Mock(side_effect=lambda: order.append("verify peer and renew"))
        with patch.object(files, "launch_worker", side_effect=lambda *_: order.append("worker") or self.worker):
            self.share.configure(self.config, remote)
        self.assertEqual(order, ["mount", "verify peer and renew", "worker", "verify peer and renew"])

    def test_failed_gate_close_stops_worker_and_reserves_the_port_until_teardown(self):
        self.share.configure(self.config, self.desired)
        self.gate.side_effect = router.FatalPolicyError("firewall lost")
        with self.assertRaises(router.FatalPolicyError):
            self.share.close()
        self.worker.terminate.assert_called_once()
        self.listener.close.assert_not_called()
        self.assertEqual(self.share.status(self.config)["share_url"], "")
        self.share.close(teardown=True)
        self.listener.close.assert_called_once()

    def test_live_change_persists_only_storage_and_rejects_mixed_or_stale_requests(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = root / "hotspot.json"
            live_control.save_preferences(config, self.config)
            control = live_control.SessionControl(root, config, self.share)
            apply_route = Mock(side_effect=AssertionError("file settings changed routing"))

            def command(changes, revision):
                live_control._write(root / "change.json", {
                    "request_id": "b" * 32, "session_id": control.session_id,
                    "revision": revision, "changes": changes,
                })
                control.poll(self.config, apply_route)
                return live_control._read(root / "change-result.json")

            result = command(self.desired, 0)
            self.assertTrue(result["ok"])
            self.assertEqual((result["share_state"], result["revision"]), ("active", 1))
            self.assertFalse(command({"share_mode": "off"}, 0)["ok"])
            self.assertFalse(command({"share_mode": "off", "vpn": False}, 1)["ok"])
            saved = live_control._read(config)
            self.assertEqual(saved["share_folder"], self.folder_token)
            self.assertTrue(saved["vpn"])
            self.config["network_mode"] = "bridge"
            self.assertFalse(command({"share_mode": "rw"}, 1)["ok"])
            apply_route.assert_not_called()

    def test_private_firewall_rules_follow_file_state_across_vpn_switch(self):
        for home in (False, True):
            for port in (None, 8080, 8081):
                batch = router.policy_rules("wlan1", "192.168.81", home_vpn=home, ad_block=False, file_share=port)
                self.assertIn('iifname "tr-lan" ip saddr 192.168.81.0/24 ip daddr 192.168.81.1 tcp dport @file_ports accept', batch)
                if port is None:
                    self.assertIn("set file_ports { type inet_service; }", batch)
                else:
                    self.assertIn(f"set file_ports {{ type inet_service; elements = {{ {port} }}; }}", batch)


class WorkerReadiness(unittest.TestCase):
    def test_ready_budget_depends_on_the_storage_source(self):
        listener = Mock()
        listener.fileno.return_value = 20
        for folder_type, wait in ((files.share_storage.OpenFolder, 6), (files.home_storage.HomeFolder, 12)):
            folder = Mock(spec=folder_type, fd=18, uid=1000, gid=1000)
            with (self.subTest(folder=folder_type.__name__),
                  patch.object(files.subprocess, "Popen") as start,
                  patch.object(files.select, "select", return_value=([1], [], [])) as clock,
                  patch.object(files.os, "read", return_value=b"1")):
                self.assertIs(files.launch_worker(listener, folder, "ro", 8081), start.return_value)
                args = start.call_args.args[0]
                self.assertEqual(args[args.index("--port") + 1], "8081")
                self.assertEqual(clock.call_args.args[3], wait)
