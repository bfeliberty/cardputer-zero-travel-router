"""Offline regression suite. No administrator rights, shell commands, or radio access."""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

import app
import core as c
import router as r
import screen
from board import KEY_ENTER, KEY_ESC, KEY_TAB, Key
from preview import demo


class ForwardingRecovery(unittest.TestCase):
    def test_single_reset_recovery_after_route_returns(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "forwarding"
            path.write_text("0")
            attempted = set()
            with patch.object(r, "forwarding", return_value=path):
                r.recover_forwarding(("wlan1",), attempted, False)
                self.assertEqual(path.read_text(), "0")
                r.recover_forwarding(("wlan1",), attempted, True)
                self.assertEqual(path.read_text(), "1")
                r.recover_forwarding(("wlan1",), attempted, True)
                path.write_text("0")
                with self.assertRaisesRegex(c.Problem, "wlan1"):
                    r.recover_forwarding(("wlan1",), attempted, True)
                self.assertEqual(path.read_text(), "0")


class Plans(unittest.TestCase):
    def setUp(self):
        a = demo()
        self.cfg, self.d = a.c, a.d

    def test_two_radios(self):
        plan = c.choice(self.d)
        self.assertEqual((plan["wan"], plan["ap"], plan["wire"]), ("wlan1", "wlan0", ""))
        c.validate(self.cfg, self.d)

    def test_legacy_and_new_router_settings_keep_file_sharing_off(self):
        self.assertEqual(c.choice(self.d)["share_mode"], "off")
        legacy = {k: v for k, v in self.cfg.items() if k not in ("share_mode", "share_folder")}
        self.assertTrue(c.validate(legacy, self.d))

    def test_file_sharing_requires_an_explicit_access_mode_and_folder(self):
        for mode, folder in (("write", {}), ("rw", {}), ("ro", {"volume": "sd", "folder": ""})):
            with self.subTest(mode=mode, folder=folder), self.assertRaises(c.Problem):
                c.validate(dict(self.cfg, share_mode=mode, share_folder=folder), self.d)
        selection = {"volume": "sd", "folder": "Travel Share"}
        self.assertTrue(c.validate(dict(self.cfg, share_mode="rw", share_folder=selection), self.d))

    def test_wired_wan(self):
        del self.d["wlan1"]
        self.cfg.update(c.choice(self.d))
        self.assertEqual((self.cfg["wan"], self.cfg["ap"]), ("eth0", "wlan0"))
        c.validate(self.cfg, self.d)

    def test_wired_client(self):
        del self.d["wlan1"]
        self.d["eth0"]["carrier"] = False
        self.cfg.update(c.choice(self.d))
        self.assertEqual((self.cfg["wan"], self.cfg["wire"]), ("wlan0", "eth0"))
        c.validate(self.cfg, self.d)

    def test_no_ethernet_loop(self):
        self.cfg.update(wan="eth0")
        with self.assertRaises(c.Problem):
            c.validate(self.cfg, self.d)

    def test_no_lan(self):
        self.cfg.update(ap="", wire="")
        with self.assertRaises(c.Problem):
            c.validate(self.cfg, self.d)

    def test_hotplug(self):
        del self.d["wlan1"]
        with self.assertRaises(c.Problem):
            c.validate(self.cfg, self.d)

    def test_single(self):
        self.cfg["wan"] = "wlan0"
        c.validate(self.cfg, self.d)
        self.assertEqual(c.ap_channel(self.cfg, self.d, {"channel": 11}), 11)
        with self.assertRaises(c.Problem):
            c.ap_channel(self.cfg, self.d, {"channel": 12})
        self.d["wlan0"]["both"] = False
        with self.assertRaises(c.Problem):
            c.validate(self.cfg, self.d)

    def test_no_ap(self):
        self.d["wlan0"]["ap"] = False
        with self.assertRaises(c.Problem):
            c.validate(self.cfg, self.d)

    def test_same_ssid(self):
        self.cfg.update(network=self.cfg["ssid"], join="open")
        with self.assertRaises(c.Problem):
            c.validate(self.cfg, self.d)

    def test_five(self):
        self.cfg.update(ap="wlan1", wan="wlan0", band="5")
        self.assertEqual(c.ap_channel(self.cfg, self.d, {"channel": 11}), 36)
        self.d["wlan1"]["channels"] = {1: 2412}
        with self.assertRaises(c.Problem):
            c.ap_channel(self.cfg, self.d, {"channel": 1})

    def test_channel_list(self):
        self.assertEqual(
            c.channels(
                "* 2412 MHz [1] (22 dBm)\n* 5180.0 MHz [36] (20 dBm)\n* 5260 MHz [52] (radar detection)\n* 5745 MHz [149] (no IR)\n* 2467 MHz [12] (disabled)"
            ),
            {1: 2412, 36: 5180},
        )

    def test_combinations(self):
        h = "valid interface combinations:\n"
        self.assertTrue(
            c.concurrent(
                h + " * #{ managed } <= 1,\n #{ AP, P2P-client } <= 1, total <= 3, #channels <= 1"
            )
        )
        self.assertFalse(
            c.concurrent(h + " * #{ managed, AP } <= 1, total <= 1\n * #{ AP } <= 1, total <= 1")
        )
        self.assertFalse(
            c.concurrent(h + " * #{ managed } <= 1, total <= 1\n * #{ AP } <= 1, total <= 1")
        )

    def test_overlaps(self):
        self.assertEqual(c.subnet([{"dst": "default"}, {"dst": "192.168.0.0/16"}]), "172.23.61")
        with self.assertRaises(c.Problem):
            c.subnet([{"dst": n} for n in ["192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8"]])

    def test_scan(self):
        rows = c.scan_rows(
            "Hotel\\: Lounge:5180 MHz:59:WPA2 WPA3\nHall:2412 MHz:85:--\nHall:2412 MHz:25:--\nStaff:2412 MHz:41:WPA2 802.1X\nX:2437 MHz:69:WPA3\n:5660 MHz:68:--"
        )
        self.assertEqual([i["join"] for i in rows], ["open", "sae", "wpa-psk", "unsupported"])
        self.assertEqual(rows[2]["network"], "Hotel: Lounge")
        self.assertEqual(rows[2]["band"], "5")

    def test_leases(self):
        a = demo()
        self.assertEqual([r["port"] for r in a.s["clients"]], ["eth0", "wlan0", "wlan0"])
        rec = c.merge_clients(
            "wlan0",
            "eth0",
            "",
            "",
            "",
            "99 02:11:22:33:44:55 10.0.0.1 stale *\n101 02:11:22:33:44:66 10.0.0.2 maybe *",
            100,
        )
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]["status"], "Lease")
        self.assertEqual(rec[0]["port"], "?")

    def test_security(self):
        with self.assertRaises(c.Problem):
            c.valid_name("😃" * 9)
        with self.assertRaises(c.Problem):
            c.valid_key("a\nbcdefgh")
        with self.assertRaises(c.Problem):
            c.valid_key("123")
        secret = "ExampleTest!"
        conf = r.host_config("wlan0", 6, "cafe=guest", secret)
        self.assertNotIn(secret, conf)
        self.assertIn("wpa=2\n", conf)
        self.assertIn("rsn_pairwise=CCMP", conf)
        self.assertNotIn("cafe=guest", conf)
        self.assertEqual(len(conf.split("wpa_psk=")[1].strip()), 64)
        self.assertNotIn("password", app.private(self.cfg))

    def test_firewall(self):
        rules = r.rules("wlan1", "192.168.73")
        self.assertIn('iifname "tr-lan" oifname "wlan1"', rules)
        self.assertIn(
            'iifname "wlan1" oifname "tr-lan" ip daddr 192.168.73.0/24 ct state established,related',
            rules,
        )
        self.assertIn('iifname "wlan1" drop', rules)
        self.assertIn('oifname "wlan1" ip saddr 192.168.73.0/24 masquerade', rules)
        self.assertNotIn("flush ruleset", rules)
        with self.assertRaises(c.Problem):
            r.rules('eth0"', "192.168.73")

    def test_usb_firewall_tracks_kernel_interface_number(self):
        rules = r.usb_guard("wlan1", "7")
        self.assertIn('oifname "wlan1" meta oif != 7 drop', rules)
        self.assertIn('iifname "wlan1" oifname "tr-lan" meta iif != 7 drop', rules)
        self.assertIn("priority -11", rules)
        replacement = r.usb_guard("wlan1", "8", replace=True)
        self.assertIn("flush chain inet bf_travelrouter usb_guard", replacement)
        self.assertNotIn("flush table", replacement)
        with self.assertRaises(c.Problem):
            r.usb_guard("wlan1", "7; flush ruleset")

    def test_file_gate_replaces_only_private_ports_in_one_transaction(self):
        session = r.Session()
        name = f"inet {r.TABLE} file_ports"
        with patch.object(r, "cmd") as nft:
            for port in (8080, 8081, 65535, None):
                with self.subTest(port=port):
                    session.set_file_gate(port)
                    batch = f"flush set {name}\n"
                    if port is not None:
                        batch += f"add element {name} {{ {port} }}\n"
                    nft.assert_called_once_with("nft", "-f", "-", data=batch)
                    nft.reset_mock()
            for invalid in (True, False, 0, 443, 65536, "8081\nflush ruleset"):
                with self.subTest(invalid=invalid), self.assertRaises(c.Problem):
                    session.set_file_gate(invalid)
            nft.assert_not_called()

    def test_dns(self):
        args = r.dns_args("wlan1", "192.168.73", "10.0.1.1,10.0.1.2\n10.0.1.1\n127.0.0.1")
        self.assertIn("--server=10.0.1.1@wlan1", args)
        self.assertIn("--server=10.0.1.2@wlan1", args)
        self.assertEqual(args.count("--server=10.0.1.1@wlan1"), 1)
        self.assertIn("--no-resolv", args)
        self.assertIn("--interface=tr-lan", args)
        self.assertNotIn("--interface=wlan1", args)
        for output in ("", "--", "127.0.0.53", "0.0.0.0"):
            args = r.dns_args("wlan1", "192.168.73", output)
            self.assertNotIn("--no-resolv", args)
            self.assertFalse(any(arg.startswith("--server=") for arg in args))
            self.assertIn("--interface=tr-lan", args)

    def test_portal(self):
        for code, result in [
            ("302", "Portal?"),
            ("204", "Online"),
            ("200", "Portal?"),
            ("000", "Unverified"),
        ]:
            with patch.object(r, "ask", return_value=code):
                self.assertEqual(r.internet("wlan0"), result)

    def test_ephemeral(self):
        db = MagicMock()
        db.Boolean = bool
        db.Int64 = int
        db.ByteArray = bytes
        db.Dictionary = lambda x, **kw: x
        self.cfg.update(join="wpa-psk", network="hotel", password="testonlypass", uplink_band="5")
        with patch.dict("sys.modules", dbus=db):
            r.new_profile(self.cfg, "sample", True)
        profile = db.Interface.return_value.AddConnectionUnsaved.call_args.args[0]
        self.assertFalse(profile["connection"]["autoconnect"])
        self.assertEqual(profile["802-11-wireless"]["band"], "a")
        self.assertEqual(profile["802-11-wireless-security"]["psk"], "testonlypass")


class UI(unittest.TestCase):
    def setUp(self):
        self.a = demo()

    def press(self, v):
        self.a.key(Key(v, None) if isinstance(v, int) else Key(0, v))
        if v == KEY_ESC:
            self.a.key(Key(KEY_ESC, None, down=False))
        self.assertEqual(self.a.draw().size, (320, 170))
        self.a.displayed()

    def test_navigation(self):
        self.press(KEY_TAB)
        self.assertEqual(self.a.page, "map")
        self.press(KEY_TAB)
        self.press("x")
        self.press(KEY_ENTER)
        self.assertEqual(self.a.page, "detail")
        self.press(KEY_ESC)
        self.press(KEY_TAB)
        self.press("r")
        self.assertEqual(self.a.page, "confirm")
        self.press(KEY_ESC)
        self.assertEqual(self.a.page, "home")

    def test_about_from_idle_and_live_setup(self):
        import about_view
        from core import VERSION
        self.assertEqual(about_view.DEBIAN_VERSION,VERSION+"-2")
        for phase in ("Idle","Running"):
            self.a.s["phase"]=phase
            self.a.root("setup")
            index=[r[0] for r in self.a.menu()[1]].index("About")
            self.a.pos=index
            self.press(KEY_ENTER)
            self.assertEqual(self.a.page,"about")
            self.press("x")
            self.press(KEY_ESC)
            self.assertEqual((self.a.page,self.a.pos),("setup",index))

    def test_exit_footer_halfway_then_release_or_interrupt(self):
        self.a.key(Key(KEY_ESC,None,stamp=25))
        frame=self.a.draw(self.a.escape_since+1.5)
        self.assertEqual(frame.getpixel((210,158)),(255,199,115))
        self.assertEqual(frame.getpixel((275,158)),(36,57,74))
        self.a.key(Key(KEY_ESC,None,down=False,stamp=27.999))
        self.assertFalse(self.a.quit)
        self.assertNotEqual(self.a.draw().getpixel((210,158)),(255,199,115))
        self.a.key(Key(KEY_ESC,None,stamp=30))
        self.a.key(Key(0,"x"))
        self.a.held_exit(4)
        self.assertFalse(self.a.quit)
        self.assertIsNone(self.a.escape_since)

    def test_home_hold_and_child_hold(self):
        self.enterContext(patch("app.status", side_effect=lambda: self.a.s.copy()))
        self.a.key(Key(KEY_ESC, None, stamp=100))
        self.a.key(Key(KEY_ESC, None, down=False, stamp=102.99))
        self.assertEqual(self.a.page, "home")
        self.assertFalse(self.a.quit)
        self.press(KEY_TAB)
        self.a.key(Key(KEY_ESC, None, stamp=105))
        self.a.key(Key(KEY_ESC, None, down=False, stamp=109))
        self.assertEqual(self.a.page, "home")
        self.assertFalse(self.a.quit)
        self.a.key(Key(KEY_ESC, None, stamp=110))
        self.a.key(Key(KEY_ESC, None, down=False, stamp=113))
        self.assertEqual((self.a.page, self.a.pos), ("exit_options", -1))
        self.press(KEY_ESC)
        self.assertFalse(self.a.quit)
        self.assertEqual(self.a.s["phase"], "Running")
        self.a.key(Key(KEY_ESC, None, stamp=120))
        self.a.key(Key(KEY_ESC, None, down=False, stamp=123))
        self.assertEqual((self.a.page, self.a.pos), ("exit_options", -1))
        self.press(KEY_ENTER)
        self.assertEqual((self.a.page, self.a.pos), ("exit_options", -1))
        self.press("x")
        self.press("x")
        with patch.object(self.a, "task") as router_task:
            self.press(KEY_ENTER)
            router_task.assert_not_called()
        self.assertTrue(self.a.quit)
        self.assertEqual(self.a.s["phase"], "Running")

    def test_review_required(self):
        self.a.s = {"phase": "Idle"}
        self.press("r")
        self.assertIn("ONLY", self.a.body)
        self.press(KEY_ESC)
        self.assertEqual(self.a.page, "home")
        self.press("s")
        self.a.pos = [row[0] for row in self.a.menu()[1]].index("Internet input")
        self.press(KEY_ENTER)
        self.assertEqual(self.a.page, "pick")

    def test_entry(self):
        result = []
        self.a.edit("Password", "Type", 63, result.append, secret=True)
        for k in "fzxc!48Q":
            self.press(k)
        self.press(KEY_TAB)
        self.press(KEY_ENTER)
        self.assertEqual(result, ["fzxc!48Q"])
        self.assertEqual(self.a.value, "")

    def test_qr(self):
        self.assertEqual(screen.qrtext("a;b", "word,pass"), "WIFI:T:WPA;S:a\\;b;P:word\\,pass;;")
        self.press("q")
        self.press(KEY_ENTER)
        self.press(KEY_ESC)
        self.press(KEY_ESC)
        self.assertEqual(self.a.page, "home")

    def test_screens(self):
        a = self.a
        a.found = c.scan_rows("Some hotel:2412 MHz:92:--")
        a.client = a.s["clients"][1]
        for page in ("network", "setup", "devices", "adapters", "detail", "keys", "wan", "lan", "scan"):
            a.root(page)
            self.press("x")
            self.press("f")
        for phase in ("Starting", "Stopping", "Idle"):
            a.root()
            a.s = {"phase": phase}
            self.assertEqual(a.draw().size, (320, 170))
        a.c.update(wan="eth0", wire="", ap="wlan0")
        a.idle = {}
        self.assertEqual(a.draw().size, (320, 170))


class SimulatedService(unittest.TestCase):
    """Exercise real orchestration against a temporary filesystem and fake Linux I/O."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.root = root
        self.a = demo()
        self.log = []
        self.kids = []
        for n in self.a.d:
            (root / n).mkdir()
            (root / n / "ifindex").write_text("7")
            (root / n / "forwarding").write_text("0")
        self.owned = False
        self.released = set()

        def command(*args, **kw):
            self.log.append(args)
            if args[:4] == ("ip", "link", "add", "name"):
                (root / c.BR).mkdir()
                (root / c.BR / "forwarding").write_text("0")
                if "address" in args:
                    (root / c.BR / "address").write_text(args[args.index("address") + 1])
                    (root / c.BR / "ifindex").write_text("17")
            if args[:3] == ("ip", "link", "delete"):
                for field in ("address", "ifindex"):
                    (root / c.BR / field).unlink(missing_ok=True)
                (root / c.BR / "forwarding").unlink()
                (root / c.BR).rmdir()
            if args == ("ip", "-j", "address", "show", "dev", c.BR):
                return '[{"addr_info":[]}]'
            if args[:3] == ("nmcli", "device", "set") and args[4] == "managed":
                if args[5] == "no":
                    self.released.add(args[3])
                else:
                    self.released.discard(args[3])
            if args[0] == "nft":
                if args[1:] == ("-j", "list", "tables"):
                    return '{"nftables":[{"table":{"family":"inet","name":"bf_travelrouter"}}]}' if self.owned else '{"nftables":[]}'
                if args[1] == "-f":
                    self.owned = True
                if args[1] == "delete":
                    self.owned = False
                if args[1] == "list":
                    return "table" if self.owned else ""
            if args[0] == "hostapd_cli":
                return "state=ENABLED\n"
            if args[:3] == ("ip", "-j", "-4"):
                return '[{"dst":"default"}]'
            return ""

        def field(n, key):
            return "10.0.0.1" if key == "IP4.DNS" else "no" if n in self.released else "yes"

        def device(n, wifi=True):
            return dict(
                self.a.idle,
                ip="10.0.0.10" if n == self.a.c["wan"] else "",
                ssid="Hotel" if wifi else "",
                mac=self.a.d[n]["mac"],
                carrier=True,
            )

        def child(args):
            proc = MagicMock()
            proc.poll.return_value = None
            self.kids.append((args, proc))
            return proc

        funcs = {
            "cmd": command,
            "ask": command,
            "probe": lambda: self.a.d,
            "link": device,
            "nmfield": field,
            "active": lambda n: "",
            "route": lambda n: True,
            "forwarding": lambda n: root / n / "forwarding",
            "start_child": child,
            "SYS": root,
            "RUN": root,
            "STATE": root / "restore.json",
            "VPN_JOURNAL": root / "vpn-restore.json",
            "STATUS": root / "status.json",
            "HOST": root / "ap.conf",
            "REQUEST": root / "request.json",
        }
        stack.enter_context(patch.multiple(r, **funcs))
        # This fixture has no real NetworkManager, device objects or active
        # profiles. Keep sessions on its simulated hardware for return as well.
        def baseline(n, opening, info):
            return opening.get(n, {
                "uuid": "", "managed": "yes", "auto": "yes", "wifi": info["wifi"],
                "index": "7", "hardware": "fixture/" + n, "permanent_mac": info["mac"],
            })

        def restore_ports(records):
            for n, row in records.items():
                if row["taken_for_lan"]:
                    command("nmcli", "device", "set", n, "managed", row["managed"])
            return {}

        stack.enter_context(patch.multiple(
            r.network_return, capture=lambda devices: {}, baseline=baseline, restore=restore_ports,
            network_identity=lambda n: {
                "index": "7", "hardware": "fixture/" + n, "permanent_mac": self.a.d[n]["mac"],
            },
        ))
        stack.enter_context(patch("router.time.sleep"))
        self.original_monitor = r.Session.monitor
        self.spy = stack.enter_context(patch.object(r.Session, "monitor"))
        # Map master lookups without creating symlinks on Windows.
        resolve = Path.resolve
        stack.enter_context(
            patch.object(Path, "resolve", lambda p: root / c.BR if p.name == "master" else resolve(p))
        )

    def test_dual_end_to_end(self):
        s = r.Session()
        s.setup(self.a.c)
        self.assertEqual(len(self.kids), 2)
        self.assertTrue(self.owned)
        self.assertEqual((self.root / "wlan1/forwarding").read_text(), "1")
        self.assertIn(("ip", "link", "set", "eth0", "master", "tr-lan"), self.log)
        self.assertEqual(s.close(), [])
        self.assertFalse(self.owned)
        self.assertNotIn("eth0", self.released)
        self.assertNotIn("wlan0", self.released)
        self.assertEqual((self.root / "wlan1/forwarding").read_text(), "0")
        self.assertFalse(r.HOST.exists())
        self.assertEqual(r.restore(), [])

    def test_busy_saved_port_keeps_router_running_and_firewall_closed(self):
        session = r.Session()
        self.a.c.update(share_port=8099, share_mode="ro", share_folder={"volume": "sd", "folder": "Travel Share"})
        with (patch.object(session.files, "configure", side_effect=c.Problem("Port 8099 is busy")) as configure,
              patch.object(r, "cmd", wraps=r.cmd) as command):
            session.setup(self.a.c)
        self.assertEqual(configure.call_args.args[1], {
            "share_port": 8099, "share_mode": "ro", "share_folder": self.a.c["share_folder"],
        })
        policies = [call.kwargs["data"] for call in command.call_args_list if call.args == ("nft", "-f", "-")]
        self.assertTrue(any("set file_ports { type inet_service; }" in rules for rules in policies))
        self.assertFalse(any("8099" in rules for rules in policies))
        self.assertEqual(session.files.error, "Port 8099 is busy")
        self.spy.assert_called_once()
        self.assertEqual(session.close(), [])

    def prepare_usb(self):
        self.session = r.Session()
        self.a.c.update(check=False)
        self.uid = "original-profile"
        with patch.object(r, "active", lambda n: self.uid if n == "wlan1" else ""):
            self.session.setup(self.a.c)
        self.dev = self.root / "wlan1"
        self.index = self.dev / "ifindex"
        self.forward = self.dev / "forwarding"
        self.samples = []
        self.resolver = "10.0.0.1"
        self.tick = 100

    def drop(self):
        self.index.unlink()
        self.forward.unlink()
        self.dev.rmdir()

    def replug(self):
        self.dev.mkdir(exist_ok=True)
        self.index.write_text("9")
        self.forward.write_text("0")

    def watch(self, events):
        def frame(phase, message, **values):
            self.assertEqual(phase, "Running")
            self.assertLess(len(self.samples), len(events) + 1)
            self.samples.append((message, values))
            self.a.s = dict(phase=phase, message=message, **values)
            self.assertEqual(self.a.draw().size, (320, 170))
            for proc in self.session.kids:
                proc.terminate.assert_not_called()
            self.tick += 3
            if len(self.samples) <= len(events):
                events[len(self.samples) - 1]()
            else:
                r.stop = True

        with (
            patch.object(r, "stop", False),
            patch.object(r, "status", frame),
            patch.object(r, "active", lambda n: self.uid),
            patch.object(r, "clients", return_value=self.a.s["clients"]),
            patch.object(r.time, "monotonic", lambda: self.tick),
            patch.object(
                r, "nmfield", lambda n, k: "30 (disconnected)" if k == "GENERAL.STATE" else self.resolver
            ),
        ):
            self.original_monitor(self.session, *self.spy.call_args.args)

    def test_drop_and_replug_while_clients_remain(self):
        self.prepare_usb()
        self.drop()

        def reconnect():
            self.replug()
            self.uid = ""

        self.watch([reconnect, lambda: None, lambda: setattr(self, "uid", "original-profile")])
        self.assertEqual(
            [msg for msg, _ in self.samples], ["USB lost", "Rejoining", "Rejoining", "Not tested"]
        )
        self.assertEqual([data["recovering"] for _, data in self.samples], [90, 87, 84, 0])
        self.assertTrue(self.samples[0][1]["clients"])
        self.assertEqual(self.samples[0][1]["waninfo"], {})
        self.assertEqual(self.forward.read_text(), "1")
        self.assertEqual(
            self.log.count(
                ("nmcli", "-w", "0", "connection", "up", "uuid", "original-profile", "ifname", "wlan1")
            ),
            1,
        )
        self.assertEqual(self.session.usb.index, "9")
        self.assertEqual(self.session.close(), [])
        self.assertEqual(self.forward.read_text(), "0")

    def test_rapid_replug_between_samples(self):
        self.prepare_usb()
        self.watch([self.replug])
        self.assertEqual(self.session.usb.index, "9")
        self.assertEqual(self.forward.read_text(), "1")
        self.assertEqual(self.session.close(), [])

    def test_changed_dns_after_replug(self):
        self.prepare_usb()
        ap, dns = self.session.kids
        self.resolver = "10.0.0.2"
        self.replug()
        self.watch([])
        self.assertIs(self.session.kids[0], ap)
        dns.terminate.assert_called_once()
        self.assertIn("--server=10.0.0.2@wlan1", self.kids[-1][0])
        self.assertEqual(self.session.close(), [])

    def test_unplug_timing_and_manual_stop(self):
        self.prepare_usb()
        self.drop()
        self.watch([lambda: setattr(self, "tick", 130)])
        self.assertEqual(self.samples[-1][1]["recovering"], 60)
        self.assertEqual(self.session.close(), [])
        self.assertFalse(self.owned)

    def test_different_port_rejected_before_join(self):
        self.prepare_usb()
        self.replug()
        self.uid = ""
        with (
            patch.object(r, "usb_identity", return_value=("other-port", "driver", "a", "b")),
            self.assertRaisesRegex(c.Problem, "port changed"),
        ):
            self.watch([])
        self.assertFalse(any(args[:5] == ("nmcli", "-w", "0", "connection", "up") for args in self.log))
        self.assertEqual(self.session.close(), [])

    def test_forwarding_disappears_during_poll(self):
        self.prepare_usb()
        recovery = r.recover_forwarding

        def race(*args):
            self.forward.unlink()
            recovery(*args)

        with patch.object(r, "recover_forwarding", race):
            self.watch([self.index.unlink])
        self.assertEqual([msg for msg, _ in self.samples], ["USB lost", "USB lost"])
        self.assertEqual(self.session.close(), [])

    def test_usb_timeout(self):
        self.prepare_usb()
        self.drop()
        with self.assertRaisesRegex(c.Problem, "USB input wlan1.*90s"):
            self.watch([lambda: setattr(self, "tick", 191)])
        self.assertEqual(self.session.close(), [])

    def test_adapter_replacement_is_left_alone(self):
        self.prepare_usb()
        self.replug()
        self.a.d["wlan1"]["mac"] = "02:12:34:56:00:99"
        with self.assertRaisesRegex(c.Problem, "USB radio"):
            self.watch([])
        self.assertEqual(self.forward.read_text(), "0")
        self.forward.write_text("1")
        self.assertEqual(self.session.close(), [])
        self.assertEqual(self.forward.read_text(), "1")

    def test_different_profile_after_replug(self):
        self.prepare_usb()
        self.replug()
        self.uid = "different-profile"
        with self.assertRaisesRegex(c.Problem, "Upstream network changed"):
            self.watch([])
        self.assertEqual(self.forward.read_text(), "0")
        self.assertEqual(self.session.close(), [])

    def test_missing_guard_stops_recovery(self):
        self.prepare_usb()
        self.drop()
        self.owned = False
        with self.assertRaisesRegex(c.Problem, "firewall"):
            self.watch([])
        self.assertEqual(self.session.close(), [])

    def test_replug_with_overlapping_network(self):
        self.prepare_usb()
        self.replug()
        with (
            patch.object(r, "cmd", return_value='[{"dev":"wlan1","dst":"192.168.73.0/24"}]'),
            self.assertRaisesRegex(c.Problem, "overlaps"),
        ):
            self.watch([])
        self.assertEqual(self.forward.read_text(), "0")
        self.assertEqual(self.session.close(), [])

    def test_wired_wan_flow(self):
        self.a.c.update(wan="eth0", wire="")
        s = r.Session()
        s.setup(self.a.c)
        self.assertEqual(len(self.kids), 2)
        self.assertNotIn(("ip", "link", "set", "eth0", "master", "tr-lan"), self.log)
        self.assertEqual(s.close(), [])

    def test_home_offline_and_explicit_return_to_direct_usb(self):
        self.a.c.update(vpn=True, exit_node="100.64.1.2", check=False)
        tun = self.root / "tailscale0"
        tun.mkdir()
        (tun / "forwarding").write_text("0")
        journal = {"selected": {"ExitNodeID": "home"}}

        def select(addr, base, record):
            record(vpn=journal)

        supported = patch.multiple(
            r.vpn,
            connect=select,
            underlay=lambda w: True,
            connected=lambda *args: False,
            restore=lambda j: [],
        )
        with (
            supported,
            patch.object(r.vpn, "set_gate"),
            patch.object(r, "route", side_effect=AssertionError("direct route in VPN mode")),
            patch.object(r, "internet", side_effect=AssertionError("physical internet probe")),
        ):
            session = r.Session()
            session.setup(self.a.c)
            self.assertEqual(c.get(r.VPN_JOURNAL), journal)
            self.assertIn("--port=0", session.dns)
            self.assertEqual((tun / "forwarding").read_text(), "1")
            self.assertEqual((self.root / "wlan1" / "forwarding").read_text(), "0")
            frames = []

            def first_status(phase, message, **values):
                frames.append(values)
                r.stop = True

            with (
                patch.object(r, "status", first_status),
                patch.object(r, "stop", False),
                patch.object(r, "clients", return_value=[]),
            ):
                self.original_monitor(session, *self.spy.call_args.args)
            self.assertEqual(frames[0]["vpn_state"], "blocked")
            self.assertEqual(session.close(), [])
            self.assertFalse(r.VPN_JOURNAL.exists())
            self.assertEqual((tun / "forwarding").read_text(), "0")
        self.a.c["vpn"] = False
        with patch.object(r.vpn, "connect", side_effect=AssertionError("contacted home in direct mode")):
            direct = r.Session()
            direct.setup(self.a.c)
            self.assertNotIn("--port=0", direct.dns)
            self.assertEqual((self.root / "wlan1" / "forwarding").read_text(), "1")
            self.assertEqual(direct.close(), [])

    def test_wifi_to_ethernet_only(self):
        self.a.c.update(wan="wlan0", ap="")
        s = r.Session()
        s.setup(self.a.c)
        self.assertEqual(self.kids[0][0][0], "dnsmasq")
        self.assertEqual(len(self.kids), 1)
        self.assertEqual(s.close(), [])

    def test_failure_restoration(self):
        s = r.Session()
        with (
            patch.object(r, "start_child", side_effect=c.Problem("AP failed")),
            self.assertRaises(c.Problem),
        ):
            s.setup(self.a.c)
        self.assertTrue(r.STATE.exists())
        self.assertEqual(s.close(), [])
        self.assertFalse(self.owned)
        self.assertFalse((self.root / c.BR).exists())
        self.assertFalse(r.STATE.exists())

    def test_reject_foreign_bridge(self):
        (self.root / c.BR).mkdir()
        with self.assertRaises(c.Problem):
            r.Session().setup(self.a.c)
        r.restore()
        self.assertTrue((self.root / c.BR).exists())

    def test_reject_active_eth_output(self):
        s = r.Session()
        with patch.object(r, "link", return_value={"ip": "172.16.1.1"}), self.assertRaises(c.Problem):
            s.setup(self.a.c)
        self.assertFalse(self.owned)
        self.assertEqual(self.log, [("nft", "list", "table", "inet", c.TABLE)])


if __name__ == "__main__":
    unittest.main()
