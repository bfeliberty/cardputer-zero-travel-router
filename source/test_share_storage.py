import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import share_storage as storage
from core import Problem


def usb_disk(path="/media/traveler/Travel drive"):
    part = {"path": "/dev/sdb1", "type": "part", "maj:min": "8:17", "uuid": "91A-EXAMPLE",
            "partuuid": "12345678-01", "label": "Travel drive", "fstype": "exfat",
            "mountpoints": [path], "ro": False}
    return {"path": "/dev/sdb", "type": "disk", "tran": "usb", "serial": "s1234", "children": [part]}


class StorageSelection(unittest.TestCase):
    def test_config_accepts_subfolders_and_requires_explicit_non_system_selection(self):
        usb = "usb:" + "a" * 32
        self.assertTrue(storage.valid_selection({"volume": usb, "folder": ""}))
        self.assertTrue(storage.valid_selection({"volume": "sd", "folder": "Travel Share/Liam’s photos"}))
        for folder in ("", ".ssh", "abc/..", "/etc", "ok//bad", "path\\file", "Photos/.keep",
                       "Documents\nABC", "lost+found", "System Volume Information"):
            self.assertFalse(storage.valid_selection({"volume": "sd", "folder": folder}), folder)
        for bad in (None, "/home/traveler", ["usb"], {"volume": "/dev/sdb", "folder": ""},
                    {"volume": "sd", "folder": "Files", "path": "/etc"}):
            self.assertFalse(storage.valid_selection(bad), bad)

    def test_only_usb_data_volume_gets_stable_identity(self):
        disk = usb_disk()
        destination = Path(disk["children"][0]["mountpoints"][0])
        mounts = {str(destination): (141, "/", "/dev/sdb1", True)}
        volume, = storage._usb_volumes([disk], mounts)
        self.assertRegex(volume.key, r"^usb:[0-9a-f]{32}$")
        self.assertEqual(volume.label, "USB · Travel drive")
        self.assertTrue(volume.writable)
        self.assertTrue(volume.mounted)
        self.assertEqual(volume.mount, 141)
        # The same volume can be selected again at a different /dev node and mount path.
        later = usb_disk(None)
        later["children"][0]["path"] = "/dev/sdc1"
        offline, = storage._usb_volumes([later], {})
        self.assertEqual(volume.key, offline.key)
        self.assertFalse(offline.mounted)
        self.assertEqual(storage._usb_volumes([disk, later], mounts), [])

    def test_foreign_boot_bind_and_missing_id_are_excluded(self):
        path = str(Path("/media/traveler/Travel drive"))
        for root, mount in (("/", "/"), ("/boot/firmware", "/"), ("/etc", "/"), ("[SWAP]", "/")):
            disk = usb_disk(root)
            self.assertEqual(storage._usb_volumes([disk], {path: (12, mount, "/dev/sdb1", True)}), [])
        for mount, dev in (("/sub", "/dev/sdb1"), ("/", "/dev/sdc1")):
            self.assertEqual(storage._usb_volumes([usb_disk()], {path: (12, mount, dev, True)}), [])
        disk = usb_disk(None)
        disk["children"][0].update(uuid=None, partuuid=None)
        self.assertEqual(storage._usb_volumes([disk], {}), [])
        disk = usb_disk(None)
        disk["children"].append({"mountpoints": ["/"]})
        self.assertEqual(storage._usb_volumes([disk], {}), [])
        disk = usb_disk(None)
        disk["tran"] = "sata"
        self.assertEqual(storage._usb_volumes([disk], {}), [])

    def test_confirmed_mount_and_unmount_target_only_selected_partition(self):
        key = "usb:" + "a" * 32
        unmounted = storage.Volume(key, "USB", None, True, "/dev/sdb1", "exfat", "8:1")
        mounted = replace(unmounted, path=Path("/media/root/Drive"), mount=95)
        user = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="traveler")
        with patch.object(storage, "_volume", side_effect=[unmounted, mounted]), \
                patch.object(storage, "_account", return_value=user), patch.object(storage, "_mount_for_user") as mount:
            self.assertEqual(storage.prepare_volume(key), mounted)
            mount.assert_called_once_with(unmounted, "traveler")
        with patch.object(storage, "_volume", return_value=mounted), patch.object(storage, "cmd") as cmd:
            storage.eject_volume(key)
            cmd.assert_called_once_with("udisksctl", "unmount", "--no-user-interaction",
                                        "--block-device", "/dev/sdb1", timeout=25)

    def test_dbus_mount_matches_both_identity_and_node_and_uses_local_account(self):
        vol = storage.Volume("usb:" + "a" * 32, "USB", None, True, "/dev/sdb1", "exfat", "8:1",
                             fs_uuid="F01D-ABCD", part_uuid="disc-part")
        bus, manager, fs = Mock(), Mock(), Mock()
        bus.get_object.side_effect = [manager, fs]
        manager.ResolveDevice.return_value = ["/device"]
        api = SimpleNamespace(SystemBus=lambda: bus, Interface=lambda obj, interface: obj,
                              Dictionary=lambda values, signature: dict(values), DBusException=OSError)
        with patch.dict(sys.modules, {"dbus": api}):
            storage._mount_for_user(vol, "traveler")
        self.assertEqual(manager.ResolveDevice.call_args.args[0],
                         {"path": "/dev/sdb1", "uuid": "F01D-ABCD", "partuuid": "disc-part"})
        fs.Mount.assert_called_once_with({"as-user": "traveler", "auth.no_user_interaction": True}, timeout=25)

    def test_readonly_and_missing_usb_refused_before_opening_path(self):
        target = {"volume": "usb:" + "f" * 32, "folder": "Photos"}
        absent = storage.Volume(target["volume"], "USB", None, False)
        ro = replace(absent, path=Path("/media/traveler/Travel"))
        for writable, volume in [(False, absent), (True, ro)]:
            with patch.object(storage, "_volume", return_value=volume), \
                    patch.object(storage, "_walk", side_effect=AssertionError), self.assertRaises(Problem):
                storage.open_folder(target, writable)


@unittest.skipUnless(sys.platform.startswith("linux"), "Requires Linux filesystem descriptors")
class OpenDirectory(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.user = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        self.vol = storage.Volume("sd", "SD card", self.root, True)
        self.enterContext(patch.object(storage, "_volume", side_effect=lambda key: self.vol))
        self.enterContext(patch.object(storage, "_account", return_value=self.user))
        self.sub = self.root / "Travel Share"
        self.sub.mkdir()
        self.selection = {"volume": "sd", "folder": "Travel Share"}

    def test_pinned_folder_refuses_symlinks_and_detects_replacement(self):
        (self.root / ".ssh").mkdir()
        (self.root / "link").symlink_to(self.sub, target_is_directory=True)
        self.assertEqual(storage.browse({"volume": "sd", "folder": ""}), ["Travel Share"])
        with self.assertRaises(Problem):
            storage.open_folder(dict(self.selection, folder="link"))
        with storage.open_folder(self.selection) as folder:
            self.assertTrue(folder.valid())
            self.assertGreater(folder.free_bytes(), 0)
            self.sub.rename(self.root / "old")
            self.sub.mkdir()
            self.assertFalse(folder.valid())
            self.assertNotEqual(os.stat(self.sub).st_ino, os.fstat(folder.fd).st_ino)
        self.assertFalse(folder.valid())

    def test_removed_usb_mount_never_opens_replacement_directory(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            mid = storage.mount_id(fd)
        finally:
            os.close(fd)
        self.vol = replace(self.vol, key="usb:" + "4" * 32, mount=mid, node="/dev/sdz1")
        with (patch.object(storage, "_disk_token", return_value=("device-a", 4)) as disk,
              storage.open_folder(dict(self.selection, volume=self.vol.key)) as folder):
            self.assertTrue(folder.valid())
            disk.return_value = ("device-b", 5)
            self.assertFalse(folder.valid())
        self.vol = replace(self.vol, mount=mid + 170)
        with self.assertRaises(Problem):
            storage.open_folder(dict(self.selection, volume=self.vol.key))
        self.assertTrue(self.root.is_dir())


if __name__ == "__main__":
    unittest.main()
