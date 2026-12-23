"""Cardputer controls for choosing and opening the browser file share."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import home_profiles
import share_storage
import share_ui
from board import KEY_BACKSPACE, KEY_DOWN, KEY_ENTER, KEY_ESC, KEY_LEFT, KEY_RIGHT, KEY_TAB, Key
from preview import demo

try:
    import zxingcpp
except ImportError:
    zxingcpp = None


class FileSharingMenus(unittest.TestCase):
    def setUp(self):
        fixture = demo()
        self.running = dict(fixture.s, session_id="8" * 32, revision=1,
                            policy={"vpn": True, "ad_block": True, "check": True, "exit_node": "100.80.1.5"})
        self.ui = app.App(fixture.d, fixture.c, fixture.idle, {"phase": "Idle"})
        self.enterContext(patch.object(app, "CONFIG", Path(self.enterContext(tempfile.TemporaryDirectory())) / "cfg.json"))
        self.enterContext(patch.object(home_profiles, "DIRECTORY", app.CONFIG.parent / "home-pcs"))
        self.enterContext(patch.object(app, "status", side_effect=lambda: self.ui.s.copy()))
        self.enterContext(patch.object(app.threading.Thread, "start", autospec=True, side_effect=lambda t: t.run()))
        usb = "usb:" + "8" * 32
        self.usb = {"volume": usb, "folder": ""}
        drives = [share_storage.Volume("sd", "SD card", Path("/home/operator"), True),
                  share_storage.Volume(usb, "USB Photos", None, True)]
        self.enterContext(patch.object(share_storage, "volumes", return_value=drives))
        self.mount = self.enterContext(patch.object(share_storage, "prepare_volume"))
        def browse(location):
            return {"": ["Travel Share", "Pictures"], "Travel Share": ["Spring"], "Pictures": []}.get(
                location["folder"], [])
        self.enterContext(patch.object(share_storage, "browse", side_effect=browse))

    def key(self, code):
        self.ui.key(Key(code, None))
        if code == KEY_ESC:
            self.ui.key(Key(code, None, down=False))
        if self.ui.page == "busy":
            self.ui.tick()

    def open(self, label):
        labels = [row[0] for row in self.ui.menu()[1]]
        self.assertIn(label, labels)
        for _ in labels:
            if labels[self.ui.pos] == label:
                self.key(KEY_ENTER)
                return
            self.key(KEY_DOWN)
        self.fail(label)

    def test_sd_picker_esc_and_staged_preferences(self):
        self.ui.root("options")
        self.open("File sharing")
        self.open("Choose folder")
        self.open("SD card")
        self.assertTrue(self.ui.disabled_reason(0))
        self.open("Travel Share")
        self.open("Spring")
        self.key(KEY_ESC)
        self.assertEqual(self.ui.sharing.location, {"volume": "sd", "folder": "Travel Share"})
        self.assertEqual(self.ui.menu()[1][self.ui.pos][0], "Spring")
        self.open("Use this folder")
        self.assertEqual(self.ui.page, "share_setup")
        self.key(KEY_RIGHT)
        self.assertEqual(self.ui.sharing.mode, "ro")
        self.key(KEY_RIGHT)
        self.assertEqual(self.ui.sharing.mode, "rw")
        self.key(KEY_LEFT)
        self.assertFalse(app.CONFIG.exists())
        self.open("Apply settings")
        saved = app.load_config()
        self.assertEqual((saved["share_mode"], saved["share_folder"]), ("ro", {"volume": "sd", "folder": "Travel Share"}))
        self.key(KEY_ESC)
        self.open("Access mode")
        self.key(KEY_ESC)
        self.open("File sharing")
        self.assertEqual(self.ui.sharing.mode, "ro")

    def test_no_enabled_share_without_selected_folder(self):
        self.ui.root("setup")
        self.open("File sharing")
        self.open("Access mode")
        self.open("Apply settings")
        self.assertEqual(self.ui.title, "Choose a folder")
        self.assertFalse(app.CONFIG.exists())

    def test_usb_root_choice_cancel_and_confirm_eject(self):
        self.ui.root("options")
        self.open("File sharing")
        self.open("Choose folder")
        self.open("USB Photos")
        self.mount.assert_called_once_with(self.usb["volume"])
        self.open("Use this folder")
        self.open("Access mode")
        self.open("Apply settings")
        self.key(KEY_ESC)
        with patch.object(share_storage, "eject_volume") as eject:
            self.open("Eject USB volume")
            self.key(KEY_ESC)
            eject.assert_not_called()
            self.open("Eject USB volume")
            self.key(KEY_ENTER)
            eject.assert_called_once_with(self.usb["volume"])
            self.assertEqual(app.load_config()["share_mode"], "off")

    def active(self):
        self.ui.adopt_status(dict(self.running, network_mode="router", share_state="active", share_mode="rw",
                                  share_folder={"volume": "sd", "folder": "Travel Share/Photos"}, share_label="SD card",
                                  gateway="192.168.193.1", share_url="http://192.168.193.1:8080/",
                                  share_free=1024 ** 3, ap="", wire="eth0"))

    def port_edit(self, text, finish=KEY_ENTER):
        self.open("Browser port")
        self.assertEqual(self.ui.page, "edit")
        for _ in self.ui.value:
            self.key(KEY_BACKSPACE)
        for char in text:
            self.ui.key(Key(0, char))
        self.key(finish)

    def test_port_editor_cancel_validation_and_idle_persistence(self):
        self.ui.root("options")
        self.open("File sharing")
        self.assertEqual(self.ui.sharing.port, 8080)
        self.port_edit("9090", KEY_ESC)
        self.assertEqual(self.ui.menu()[1][self.ui.pos][:2], ("Browser port", "8080"))
        self.key(KEY_RIGHT)
        self.assertEqual(self.ui.menu()[1][self.ui.pos][:2], ("Browser port", "8081"))
        self.key(KEY_LEFT)
        for bad in ("", "1023", "65536"):
            self.port_edit(bad)
            self.assertEqual((self.ui.page, self.ui.title), ("notice", "Browser port"))
            self.key(KEY_ESC)
            self.assertEqual(self.ui.menu()[1][self.ui.pos][:2], ("Browser port", "8080"))
        self.port_edit("8z081")
        self.assertEqual(self.ui.menu()[1][self.ui.pos][:2], ("Browser port", "8081"))
        self.assertFalse(app.CONFIG.exists())
        self.open("Apply settings")
        saved = app.load_config()
        self.assertEqual(saved["share_port"], 8081)
        self.assertEqual(app.session_config({**self.ui.c, **saved})["share_port"], 8081)
        self.key(KEY_ESC)
        self.key(KEY_ESC)
        self.open("File sharing")
        self.assertEqual(self.ui.sharing.port, 8081)

    @unittest.skipUnless(zxingcpp, "release QR decoder required")
    def test_retry_failed_port_from_settings_and_scan_new_address(self):
        self.active()
        self.ui.adopt_status(dict(self.ui.s, share_state="unavailable", share_error="Port 8080 is in use.",
                                  share_url=""))
        self.ui.root("settings")
        self.open("File sharing")
        self.port_edit("8081")
        stale = self.ui.s.copy()
        url = "http://192.168.193.1:8081/"
        result = dict(stale, revision=2, share_state="active", share_port=8081, share_url=url,
                      share_error="", message="File sharing started.")
        with patch.object(app.live_control, "change", return_value=result) as change:
            self.open("Apply settings")
        change.assert_called_once_with(stale, share_port=8081)
        self.assertEqual((self.ui.title, self.ui.body), ("File share address", url))
        self.ui.adopt_status(stale)
        self.ui.root("connection")
        self.open("File share")
        self.open("Show QR code")
        self.assertEqual(zxingcpp.read_barcode(self.ui.draw()).text, url)

    def test_qr_checks_reported_port_and_gateway(self):
        self.active()
        state = self.ui.s
        self.assertEqual(share_ui.active_url(state), state["share_url"])
        for invalid in ({"share_port": 8081}, {"share_port": False}, {"share_port": "8080"},
                        {"share_port": 65536}, {"gateway": "example.com"}, {"share_url": "http://example.com:8080/"}):
            with self.subTest(invalid=invalid):
                self.assertEqual(share_ui.active_url({**state, **invalid}), "")
        for port in (1024, 65535):
            uri = f"http://192.168.193.1:{port}/"
            self.assertEqual(share_ui.active_url({**state, "share_port": port, "share_url": uri}), uri)

    def test_inline_port_at_limits_remains_staged(self):
        self.ui.root("options")
        self.open("File sharing")
        for port, arrow in ((1024, KEY_LEFT), (65535, KEY_RIGHT)):
            self.port_edit(str(port))
            self.key(arrow)
            self.assertEqual(self.ui.menu()[1][self.ui.pos][:2], ("Browser port", str(port)))
        self.assertFalse(app.CONFIG.exists())

    @unittest.skipUnless(zxingcpp, "release QR decoder required")
    def test_wired_only_live_address_and_qr_disappear_after_drive_loss(self):
        self.active()
        self.ui.root("connection")
        self.open("File share")
        rows = {r[0]: r[1] for r in self.ui.menu()[1]}
        self.assertEqual((rows["Access mode"], rows["Folder"], rows["Free space"]),
                         ("Upload & download", "Photos", "1.00 GiB"))
        self.open("Folder")
        self.assertIn("Travel Share/Photos", [r[0] for r in self.ui.menu()[1]])
        self.key(KEY_ESC)
        self.open("Show QR code")
        self.assertEqual(zxingcpp.read_barcode(self.ui.draw()).text, rows["Address"])
        self.ui.adopt_status(dict(self.ui.s, share_state="unavailable", share_error="USB removed"))
        self.assertIsNone(zxingcpp.read_barcode(self.ui.draw()))
        self.key(KEY_ESC)
        self.assertTrue(self.ui.disabled_reason(0))
        self.open("File share status")
        self.assertEqual(self.ui.body, "USB removed")

    def test_bridge_suppresses_url_and_private_preferences_survive(self):
        self.active()
        self.ui.adopt_status(dict(self.ui.s, network_mode="bridge", share_mode="off", share_folder={}))
        self.ui.root("settings")
        self.open("File sharing")
        self.assertEqual(self.ui.page, "settings")
        self.assertTrue(self.ui.disabled_reason(self.ui.pos))
        self.assertEqual(share_ui.active_url(self.ui.s), "")
        self.assertEqual(self.ui.c["share_mode"], "rw")
        request = app.session_config(dict(self.ui.c, network_mode="bridge"))
        self.assertEqual((request["share_mode"], request["share_folder"]), ("off", {}))

    def test_live_update_uses_acknowledged_file_status_only(self):
        self.active()
        self.ui.root("settings")
        self.open("File sharing")
        self.open("Access mode")
        self.assertEqual(self.ui.sharing.mode, "off")
        stale = self.ui.s.copy()
        receipt = dict(stale, revision=2, share_state="off", share_mode="off", share_url="")
        with patch.object(app.live_control, "change", return_value=receipt) as change:
            self.open("Apply settings")
        change.assert_called_once_with(stale, share_folder=stale["share_folder"], share_mode="off")
        self.assertEqual(self.ui.s["policy"], self.running["policy"])
        self.assertEqual(self.ui.sharing.url(), "")
        self.ui.adopt_status(stale)
        self.assertEqual(self.ui.sharing.url(), "")

    def edit_text(self, label, value):
        self.open(label)
        self.assertEqual(self.ui.page, "edit")
        for char in value:
            self.ui.key(Key(0, char))
        self.key(KEY_ENTER)

    def home_list(self):
        self.ui.root("settings" if self.ui.live else "options")
        self.open("File sharing")
        self.open("Choose folder")
        self.open("Home PC (Tailscale)")

    def test_add_two_pc_profiles_and_select_one_with_vpn_off(self):
        base = {"label": "Media", "ip": "100.75.10.1", "share": "Library", "username": "smbuser"}
        first = home_profiles.save_profile(base, "first-password")
        self.home_list()
        self.open("Add PC share")
        self.edit_text("Profile name", "Gaming PC")
        self.edit_text("Tailscale IPv4", "100.75.10.2")
        self.edit_text("Windows share name", "RoadFiles")
        self.edit_text("Windows username", "GAME\\reader")
        self.open("Password")
        password = "Example-zCFx!"
        for ch in password:
            self.ui.key(Key(0, ch))
        self.key(KEY_TAB)
        self.assertFalse(self.ui.show)
        self.ui.draw()
        self.key(KEY_ENTER)
        self.assertEqual(self.ui.menu()[1][4][1], "Entered")
        self.open("Save profile")
        self.assertEqual(self.ui.page, "home_share")
        self.assertEqual(self.ui.sharing.homes.password, "")
        self.open("Use this folder")
        self.open("Access mode")
        self.open("Apply settings")
        saved = app.load_config()
        second = next(r for r in home_profiles.list_profiles() if r["id"] != first["id"])
        self.assertEqual(saved["share_folder"], {"volume": "home:" + second["id"], "folder": ""})
        self.assertEqual(saved["share_mode"], "ro")
        self.assertFalse(saved["vpn"])
        for sensitive in (password, "100.75.10.2", "GAME", "reader"):
            self.assertNotIn(sensitive, app.CONFIG.read_text())
        self.assertNotIn("password", second)
        self.mount.assert_not_called()

    def test_edit_keep_credentials_then_cancel_and_remove_selected(self):
        record = home_profiles.save_profile({"label": "TV", "ip": "100.75.3.4", "share": "Video",
                                             "username": "trfiles"}, "example-secret")
        folder = {"volume": "home:" + record["id"], "folder": ""}
        self.ui.c.update(share_mode="rw", share_folder=folder)
        app.live_control.save_preferences(app.CONFIG, {"share_mode": "rw", "share_folder": folder})
        self.home_list()
        self.open("TV")
        self.open("Edit connection")
        self.edit_text("Profile name", " PC")
        self.assertEqual(self.ui.menu()[1][4][1], "Saved")
        self.open("Save profile")
        self.assertEqual(home_profiles.credentials(record["id"])["password"], "example-secret")
        self.open("Delete profile")
        self.assertIn("TV PC", self.ui.body)
        self.ui.key(Key(KEY_ENTER, None, repeat=True))
        self.ui.key(Key(KEY_ENTER, None, down=False))
        self.assertEqual(self.ui.page, "confirm")
        self.key(KEY_ESC)
        self.assertEqual(self.ui.page, "home_share")
        self.assertEqual(home_profiles.get_profile(record["id"])["label"], "TV PC")
        self.open("Delete profile")
        self.key(KEY_ENTER)
        self.assertFalse(home_profiles.list_profiles())
        self.assertEqual(self.ui.page, "home_shares")
        self.assertEqual(app.load_config()["share_mode"], "off")
        self.assertEqual(app.load_config()["share_folder"], {})

    def test_pc_profile_in_use_cannot_change_and_qr_requires_verified_vpn(self):
        record = home_profiles.save_profile({"label": "Office", "ip": "100.75.3.4", "share": "Files",
                                             "username": "trfiles"}, "example-secret")
        folder = {"volume": "home:" + record["id"], "folder": ""}
        self.active()
        self.ui.adopt_status(dict(self.ui.s, share_folder=folder, vpn_state="connected"))
        self.assertTrue(self.ui.sharing.url())
        self.ui.root("connection")
        self.open("File share")
        self.assertEqual(next(row[1] for row in self.ui.menu()[1] if row[0] == "Folder"), "Files")
        self.home_list()
        self.open("Office")
        self.open("Edit connection")
        self.assertEqual(self.ui.title, "Folder is in use")
        self.key(KEY_ESC)
        self.open("Delete profile")
        self.assertEqual(self.ui.title, "Delete PC profile?")
        self.assertIn("turns off sharing for this folder", self.ui.body)
        self.key(KEY_ESC)
        self.assertTrue(self.ui.sharing.url())
        self.assertEqual(home_profiles.get_profile(record["id"])["label"], "Office")
        for state in ({"vpn_state": "blocked"}, {"policy": {"vpn": False}}, {"share_state": "unavailable"}):
            self.assertEqual(share_ui.active_url({**self.ui.s, **state}), "")

    def saved_pc(self, label):
        return home_profiles.save_profile(
            {"label": label, "ip": "100.75.3.4", "share": "TravelFiles", "username": "trfiles"}, "example-secret"
        )

    def manage(self, record):
        self.ui.root("settings" if self.ui.live else "options")
        self.open("File sharing")
        self.open("Saved PC shares")
        self.open(record["label"])
        self.open("Delete profile")

    def test_failed_live_folder_can_be_deleted_with_the_router_running(self):
        record = self.saved_pc("Gaming PC")
        volume = "home:" + record["id"]
        folder = {"volume": volume, "folder": ""}
        self.active()
        self.ui.adopt_status(dict(self.ui.s, share_folder=folder, share_state="unavailable",
                                  share_error="Check the VPN and Windows folder."))
        self.manage(record)
        snapshot = self.ui.s.copy()
        receipt = dict(snapshot, revision=snapshot["revision"] + 1, share_state="off", share_mode="off",
                       share_folder={}, share_url="", share_error="")
        with patch.object(app.live_control, "change", return_value=receipt) as change:
            self.key(KEY_ENTER)
        change.assert_called_once_with(snapshot, retire_home=volume, share_mode="off", share_folder={})
        self.assertEqual(home_profiles.list_profiles(), [])
        self.assertEqual((self.ui.page, self.ui.s["phase"], self.ui.s["policy"]),
                         ("home_shares", "Running", snapshot["policy"]))
        self.assertEqual((self.ui.sharing.selection, self.ui.sharing.mode), ({}, "off"))

    def test_delete_preserves_other_active_and_staged_folders(self):
        record = self.saved_pc("Bad PC")
        other = self.saved_pc("Office PC")
        self.active()
        self.manage(record)
        staged = {"volume": "home:" + other["id"], "folder": ""}
        self.ui.sharing.selection, self.ui.sharing.mode = staged, "ro"
        snapshot = self.ui.s.copy()
        with patch.object(app.live_control, "change") as change:
            self.key(KEY_ENTER)
        change.assert_not_called()
        self.assertEqual(home_profiles.list_profiles(), [other])
        self.assertEqual(self.ui.s, snapshot)
        self.assertEqual((self.ui.sharing.selection, self.ui.sharing.mode), (staged, "ro"))

    def test_delete_rechecks_confirmation_session(self):
        record = self.saved_pc("Bad PC")
        self.active()
        self.manage(record)
        self.ui.adopt_status(dict(self.ui.s, revision=2))
        with patch.object(app.live_control, "change") as change:
            self.key(KEY_ENTER)
        change.assert_not_called()
        self.assertEqual(self.ui.title, "Settings changed")
        self.assertEqual(home_profiles.list_profiles(), [record])


if __name__ == "__main__":
    unittest.main()
