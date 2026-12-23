import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import home_storage as home
import share_storage
from core import Problem


class HomeMount(unittest.TestCase):
    def setUp(self):
        self.id = "a" * 32
        self.selection = {"volume": "home:" + self.id, "folder": ""}
        self.profile = {"id": self.id, "label": "PC", "ip": "100.76.1.7", "share": "Travel Fólder",
                        "username": "family", "domain": "HOUSE", "password": "test-only,with=punctuation"}
        self.user = SimpleNamespace(pw_uid=1000, pw_gid=1000)

    def test_private_share_scheme_and_numeric_peer(self):
        self.assertTrue(share_storage.valid_selection(self.selection))
        self.assertFalse(share_storage.valid_selection(dict(self.selection, folder="..")))
        self.assertEqual(home._source(self.profile), "//100.76.1.7/Travel Fólder")
        for change in ({"ip": "127.0.0.1"}, {"ip": "example.org"}, {"share": "one/two"},
                       {"share": "bad\\name"}, {"share": ".."}, {"share": "bad\nname"}):
            with self.subTest(change=change), self.assertRaises(Problem):
                home._source({**self.profile, **change})
        with self.assertRaises(Problem):
            home.open_folder(self.selection, True, {**self.profile, "id": "elsewhere"}, relay_port=1111, netns_fd=8)

    def test_credentials_newlines_and_empty_login_rejected(self):
        for field, value in (("password", "one\npassword=two"), ("username", ""), ("domain", "A\0B")):
            with self.subTest(field=field), self.assertRaises(Problem), home._credentials({**self.profile, field: value}):
                self.fail("Invalid credentials reached the mount helper")

    def test_helper_gets_only_loopback_private_namespace_and_sealed_session(self):
        proc = Mock()
        proc.wait.return_value = 0
        target = Path("app-mount")
        source = home._source(self.profile)
        with patch.object(home, "_network_namespace") as verify, patch.object(home.subprocess, "Popen", return_value=proc) as run:
            home._mount(source, target, self.user, False, 15, 23222, 17)
        verify.assert_called_once_with(17)
        args = run.call_args.args[0]
        opts = args[-1].split(",")
        self.assertEqual(args[:-1], ["nsenter", "--net=/proc/self/fd/17", "--", "mount.cifs", source, str(target), "-o"])
        for required in ("ro", "nodfs", "nosharesock", "nomultichannel", "ip=127.0.0.1", "port=23222",
                         "noexec", "nodev", "nosuid", "sec=ntlmssp", "seal", "vers=3.1.1",
                         "credentials=/proc/self/fd/15"):
            self.assertIn(required, opts)
        self.assertEqual(run.call_args.kwargs["pass_fds"], (15, 17))
        self.assertNotIn(self.profile["password"], str(run.call_args))
        self.assertNotIn(self.profile["username"], str(run.call_args))
        self.assertNotIn(self.profile["domain"], str(run.call_args))

    def test_helper_timeout_or_failed_auth_does_not_log_secrets(self):
        for timeout in (False, True):
            proc = Mock()
            if timeout:
                proc.wait.side_effect = [home.subprocess.TimeoutExpired("nsenter", 24),
                                         home.subprocess.TimeoutExpired("nsenter", 1)]
            else:
                proc.wait.return_value = 32
            with self.subTest(timeout=timeout), patch.object(home, "_network_namespace"), \
                    patch.object(home.subprocess, "Popen", return_value=proc), self.assertRaises(Problem) as err:
                home._mount(home._source(self.profile), Path("mount"), self.user, True, 6, 12345, 7)
            self.assertNotIn(self.profile["password"], str(err.exception))
            if timeout:
                proc.kill.assert_called_once_with()
                self.assertEqual([c.kwargs["timeout"] for c in proc.wait.call_args_list], [24, 1])

    def test_missing_mount_tools_are_identified_separately_from_windows_sign_in(self):
        self.enterContext(patch.object(home, "_network_namespace"))
        run = self.enterContext(patch.object(home.subprocess, "Popen"))
        for exit_code in (None, 126, 127):
            run.side_effect = FileNotFoundError("test fixture") if exit_code is None else None
            run.return_value.wait.return_value = exit_code
            with self.subTest(exit_code=exit_code), self.assertRaisesRegex(Problem, "Cardputer SMB tools"):
                home._mount(home._source(self.profile), Path("mount"), self.user, True, 6, 12345, 7)

    def test_mountinfo_with_spaces_and_unicode_does_not_touch_remote_files(self):
        target = "/run/travelrouter/home-mounts/example/files"
        data = (f"102 17 0:99 / {target} rw,nosuid,nodev,noexec - cifs "
                "//100.76.1.7/Travel\\040Fólder rw,vers=3.1.1,seal\n")
        with patch.object(home, "MOUNTINFO") as proc:
            proc.read_text.return_value = data
            result = home._owned_mount(target, home._source(self.profile), 102)
        self.assertEqual(result, (102, "cifs", "//100.76.1.7/Travel Fólder", {"rw", "nosuid", "nodev", "noexec"}))

    def test_recover_after_interrupted_mount_and_preserve_replacements(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(home, "_trusted_directory"))
        self.enterContext(patch.object(home, "ROOT", root))
        source = home._source(self.profile)
        job = root / (self.id + "-" + "b" * 24)
        job.mkdir()
        target = job / "files"
        target.mkdir()
        meta = job / "owner.json"
        home.save(meta, {"source": source, "mount": 0})
        meta_real = os.lstat(meta)
        # The test workstation may use an administrator account rather than Linux UID 0.
        ordinary_lstat = os.lstat
        def trusted_journal(path, *args, **kwargs):
            if Path(path) == meta:
                return SimpleNamespace(st_mode=(meta_real.st_mode & ~0o077), st_uid=0)
            return ordinary_lstat(path, *args, **kwargs)
        self.enterContext(patch.object(home.os, "lstat", side_effect=trusted_journal))
        for rows in ([(21, "cifs", "//100.80.1.1/elsewhere", {"rw"})],
                     [(21, "ext4", source, {"rw"})],
                     [(21, "cifs", source, {"rw"}), (22, "cifs", source, {"rw"})]):
            with patch.object(home, "_mount_rows", return_value=rows), patch.object(home, "_detach") as remove, \
                    self.assertRaises(Problem):
                home.cleanup()
            remove.assert_not_called()
            self.assertTrue(meta.is_file())
        home.save(meta, {"source": source, "mount": 32})
        with patch.object(home, "_mount_rows", return_value=[(31, "cifs", source, {"rw"})]), \
                patch.object(home, "_detach") as remove, self.assertRaises(Problem):
            home.cleanup()
        remove.assert_not_called()
        home.save(meta, {"source": source, "mount": 0})
        with patch.object(home, "_mount_rows", side_effect=[[(31, "cifs", source, {"rw"})], []]), \
                patch.object(home, "_detach") as remove:
            home.cleanup()
        remove.assert_called_once_with(target)
        self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Requires a Linux memory-backed FD")
    def test_unnamed_credentials_file_and_host_namespace_is_rejected(self):
        import stat

        key = "username=family\npassword=test-only,with=punctuation\ndomain=HOUSE\n"
        with home._credentials(self.profile) as fd:
            self.assertEqual(stat.S_IMODE(os.fstat(fd).st_mode), 0o600)
            self.assertEqual(os.read(fd, 4000).decode(), key)
        with self.assertRaises(OSError):
            os.fstat(fd)
        with open(home.NET_NAMESPACE, "rb", buffering=0) as namespace, self.assertRaises(Problem):
            home._network_namespace(namespace.fileno())


if __name__ == "__main__":
    unittest.main()
