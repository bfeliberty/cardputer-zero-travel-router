import errno
import json
import socket
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

import home_profiles
import home_relay
import router
import share_service as files
from core import Problem
from home_relay import HomeRelay


class HomeSharing(unittest.TestCase):
    def setUp(self):
        self.volume = "home:" + "c" * 32
        self.choices = {"share_mode": "rw", "share_folder": {"volume": self.volume, "folder": ""}}
        self.config = {"vpn": True, "network_mode": "router"}
        self.peer = "100.64.9.8"
        self.identity = (44, "router-node", "files-node")
        self.verify = Mock(return_value=self.identity)
        self.guard = Mock()
        self.files = files.FileShare(Mock(), self.verify, self.guard)
        self.files.gateway = "192.168.73.1"
        self.closed = False

        @contextmanager
        def lease(_):
            try:
                yield {"id": self.volume[5:], "ip": self.peer, "share": "Pictures", "password": "test fixture"}
            finally:
                self.closed = True

        self.enterContext(patch.object(home_profiles, "lease", lease))
        self.pin = self.enterContext(patch.object(home_profiles, "pin_peer"))
        self.relay_class = self.enterContext(patch.object(home_relay, "HomeRelay"))
        self.relay = self.relay_class.return_value
        self.relay.peer, self.relay.netns_fd, self.relay.port = self.peer, 120, 22000
        self.mount = self.enterContext(patch.object(files.home_storage, "open_folder"))
        self.folder = self.mount.return_value
        self.folder.free_bytes.return_value = None
        self.folder.valid.return_value = True
        self.folder.label = "Pictures"
        self.enterContext(patch.object(files.socket, "SO_BINDTODEVICE", 25, create=True))
        self.listener = self.enterContext(patch.object(files.socket, "socket")).return_value
        self.listener.getsockname.return_value = (self.files.gateway, 8080)
        self.web = self.enterContext(patch.object(files, "launch_worker")).return_value
        self.web.poll.return_value = None

    def test_peer_credentials_and_browser_lifetime_are_bound_to_private_vpn(self):
        self.files.configure(self.config, self.choices)
        self.pin.assert_called_once_with(self.volume, *self.identity[1:])
        self.guard.assert_called_once_with(self.relay, True)
        self.assertEqual(self.mount.call_args.kwargs, {"relay_port": 22000, "netns_fd": 120})
        self.assertEqual(self.mount.call_args.args[:2], (self.choices["share_folder"], True))
        self.assertEqual(self.files.status(self.config)["share_url"], "http://192.168.73.1:8080/")
        self.assertNotIn("share_free", self.files.status(self.config))
        self.assertNotIn("test fixture", json.dumps(self.files.status(self.config)))
        self.verify.side_effect = Problem("Home VPN is unavailable.")
        self.files.check()
        self.assertTrue(self.closed)
        self.assertEqual(self.files.status(self.config)["share_state"], "unavailable")
        self.assertEqual(self.files.status(self.config)["share_url"], "")
        self.folder.close.assert_called_once()
        self.relay.disconnect.assert_called_once()
        self.relay.close.assert_called_once()
        self.web.terminate.assert_called_once()
        self.guard.assert_called_with(self.relay, False)

    def test_disabled_vpn_never_opens_mount_or_relay(self):
        self.config["vpn"] = False
        with self.assertRaisesRegex(Problem, "Home VPN"):
            self.files.configure(self.config, self.choices)
        self.mount.assert_not_called()
        self.verify.assert_not_called()
        self.assertEqual(self.files.status(self.config)["share_url"], "")

    def test_peer_change_or_failed_credentials_never_publish(self):
        self.pin.side_effect = Problem("identity changed")
        with self.assertRaisesRegex(Problem, "identity changed"):
            self.files.configure(self.config, self.choices)
        self.mount.assert_not_called()
        self.pin.side_effect = None
        self.mount.side_effect = Problem("Windows sign-in failed")
        with self.assertRaisesRegex(Problem, "Windows sign-in"):
            self.files.configure(self.config, self.choices)
        self.assertEqual(self.files.status(self.config)["share_url"], "")
        self.assertTrue(self.closed)
        self.guard.assert_called_with(self.relay, False)
        self.assertEqual(self.config["share_folder"], self.choices["share_folder"])

    def test_unreachable_smb_port_is_distinct_from_windows_mount_failure(self):
        self.relay.probe.side_effect = ConnectionRefusedError("test fixture")
        with self.assertRaisesRegex(Problem, "SMB port 445"):
            self.files.configure(self.config, self.choices)
        self.mount.assert_not_called()
        self.relay.probe.side_effect = None
        self.mount.side_effect = OSError("test fixture")
        with self.assertRaisesRegex(Problem, "Windows share mount"):
            self.files.configure(self.config, self.choices)
        self.files.set_gate.assert_not_called()
        self.assertNotIn("test fixture", self.files.error)
        self.assertEqual(self.files.status(self.config)["share_url"], "")

    def test_busy_lan_listener_is_identified_after_successful_mount(self):
        self.listener.bind.side_effect = OSError(errno.EADDRINUSE, "test fixture")
        with self.assertRaisesRegex(Problem, "port 8080 on the Cardputer is in use"):
            self.files.configure(self.config, self.choices)
        self.mount.assert_called_once()
        self.folder.close.assert_called_once()
        self.listener.close.assert_called_once()
        self.files.set_gate.assert_not_called()
        status = self.files.status(self.config)
        self.assertEqual(status["share_url"], "")
        self.assertNotIn("test fixture", status["share_error"])

    def test_all_streams_reverify_peer_and_bind_before_connecting(self):
        # Construct the relay with a real state machine and a test namespace FD.
        self.enterContext(patch.object(socket, "SO_MARK", 36, create=True))
        listener = Mock()
        listener.getsockname.return_value = ("127.0.0.1", 22000)
        with (patch.object(home_relay, "isolated_listener", return_value=(listener, 121)),
              patch.object(socket, "if_nametoindex", return_value=44)):
            verified = Mock(return_value=True)
            relay = HomeRelay(self.peer, 44, verified)
            out = Mock()
            relay.connect(out)
            out.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"tailscale0\0")
            out.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_MARK, relay.mark)
            out.connect.assert_called_once_with((self.peer, 445))
            verified.return_value = False
            with self.assertRaises(OSError):
                relay.connect(out)
            self.assertEqual(out.connect.call_count, 1)

    def test_gate_matches_only_this_relay_and_target(self):
        session = router.Session()
        with patch.object(router, "cmd") as cmd:
            self.relay.mark, self.relay.index = 9876, 44
            session.set_home_guard(self.relay, True)
            batch = cmd.call_args.kwargs["data"]
            self.assertIn('meta mark 9876 ip daddr 100.64.9.8 tcp dport 445 oifname "tailscale0" meta oif 44 accept', batch)
            self.assertTrue(batch.endswith("meta mark 9876 ip daddr 100.64.9.8 tcp dport 445 drop\n"))

    def test_requires_the_selected_active_exit_and_an_online_authenticated_file_peer(self):
        session = router.Session()
        session.files.gateway = "192.168.73.1"
        session.home_vpn = True
        session.s.update(vpn={"self_id": "our-node", "selected": {"ExitNodeID": "exit"}},
                         indices={"tailscale0": "44"})
        exit_ip = "100.64.7.6"
        data = {"Self": {"ID": "our-node"},
                "Peer": {"a": {"ID": "exit", "ExitNodeOption": True, "TailscaleIPs": [exit_ip]},
                         "b": {"ID": "files", "Online": True, "TailscaleIPs": [self.peer]}},
                "ExitNodeStatus": {"ID": "exit", "Online": True}}
        config = dict(wan="wlan1", vpn=True, exit_node=exit_ip)
        self.enterContext(patch.object(router, "read", side_effect=lambda p: "44" if p.name == "ifindex" else "1"))
        self.enterContext(patch.object(router.vpn, "underlay", return_value=True))
        self.enterContext(patch.object(router.vpn, "ts_status", return_value=data))
        route = self.enterContext(patch.object(router.vpn, "route_dev",
                                  side_effect=lambda dest, *_: "tr-lan" if dest.endswith(".20") else "tailscale0"))
        self.assertEqual(session.verify_home_peer(config, self.peer), (44, "our-node", "files"))
        data["Peer"]["b"]["Online"] = False
        with self.assertRaises(Problem):
            session.verify_home_peer(config, self.peer)
        data["Peer"]["b"]["Online"] = True
        data["ExitNodeStatus"]["Online"] = False
        with self.assertRaises(Problem):
            session.verify_home_peer(config, self.peer)
        data["ExitNodeStatus"]["Online"] = True
        route.side_effect = None
        route.return_value = "wlan1"
        with self.assertRaises(Problem):
            session.verify_home_peer(config, self.peer)
