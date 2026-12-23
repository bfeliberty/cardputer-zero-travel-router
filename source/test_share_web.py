"""Private file portal protocol, filesystem and browser-safety checks."""

import contextlib
import http.client
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import share_web as web


class PrivateListener(unittest.TestCase):
    def test_worker_accepts_only_selected_port_on_private_lan(self):
        self.enterContext(patch.object(socket, "SO_BINDTODEVICE", 25, create=True))
        sock = Mock(family=socket.AF_INET)
        properties = {socket.SO_TYPE: socket.SOCK_STREAM, socket.SO_ACCEPTCONN: True,
                      socket.SO_BINDTODEVICE: b"tr-lan\0"}
        sock.getsockopt.side_effect = lambda level, opt, *args: properties[opt]
        for selected in (1024, 8080, 8081, 65535):
            with self.subTest(selected=selected):
                sock.getsockname.return_value = ("192.168.73.1", selected)
                web.validate_listener(sock, selected)
                with self.assertRaises(SystemExit):
                    web.validate_listener(sock, selected - 1)
        for address, port, device in (("192.168.73.1", 53, b"tr-lan"), ("0.0.0.0", 8081, b"tr-lan"),
                                      ("192.168.73.1", 8081, b"wlan1"), ("192.168.73.1", 8081, b"")):
            with self.subTest(address=address, port=port, device=device):
                sock.getsockname.return_value = (address, port)
                properties[socket.SO_BINDTODEVICE] = device
                with self.assertRaises(SystemExit):
                    web.validate_listener(sock, port)


class FileURL(unittest.TestCase):
    def test_round_trip_file_names(self):
        names = ["Trip files", "sand & sea #2 ☀.jpg"]
        self.assertEqual(web.target(web.file_url(names)), (names, ""))
        self.assertEqual(web.target("/"), ([], ""))
        self.assertEqual(web.target("/files/?after=A+B"), ([], "A B"))

    def test_only_decodable_unambiguous_relative_segments(self):
        for path in ("/files/%2f", "/files/..", "/files/.private", "/files/dir%5Cfile",
                     "/files/a%00b", "/files/%ff", "/files/%", "/files/dir//file",
                     "/files/System%20Volume%20Information", "/files/%24recycle.bin",
                     "//elsewhere/", "http://elsewhere/", "/unknown", "/?after=1&after=2"):
            with self.subTest(path=path), self.assertRaises(web.RequestError):
                web.target(path)

    def test_readonly_rejection_happens_before_payload(self):
        from types import SimpleNamespace
        handler = SimpleNamespace(server=SimpleNamespace(mode="ro"))
        with self.assertRaises(web.RequestError) as err:
            web.BrowserHandler.upload(handler, ["new.txt"], "")
        self.assertEqual(err.exception.code, 403)

    def test_windows_upload_names_are_accessible_in_explorer(self):
        web.windows_upload_name("Extra notes (2).txt")
        for name in ('what?.txt', 'AUX.pdf', 'a<b', 'trail.', 'x ', 'COM¹.txt'):
            with self.subTest(name=name), self.assertRaises(web.RequestError):
                web.windows_upload_name(name)

    def test_windows_staging_attributes_preserve_other_bits(self):
        import sys
        key = "user.smb3.dosattrib"
        for before, hidden, after in ((0x80, True, 2), (0x22, False, 0x20), (2, False, 0x80)):
            with self.subTest(before=before), patch.object(os, "getxattr", create=True, return_value=before.to_bytes(4, sys.byteorder)), patch.object(os, "setxattr", create=True) as write:
                web.hide_smb_upload(7, hidden)
                write.assert_called_once_with(7,key,after.to_bytes(4,sys.byteorder))


@unittest.skipUnless(sys.platform.startswith("linux"), "Uses Linux pinned directory and mount descriptors")
class FilePortal(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp) / "shared"
        self.root.mkdir()
        folder = self.enterContext(web.descriptor(os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        self.server = web.BrowserServer(sock, folder, "rw")
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()
        self.addCleanup(self.finish)
        self.headers = {"Origin": "http://" + self.server.authority, "X-TravelRouter-Token": self.server.token}

    def finish(self):
        self.server.shutdown()
        self.server.close_transfers()
        self.thread.join(timeout=2)
        self.assertFalse(self.thread.is_alive())

    def request(self, method, path, body=None, headers=None):
        with contextlib.closing(http.client.HTTPConnection(*self.server.server_address, timeout=4)) as conn:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def test_nested_listing_upload_download_and_headers(self):
        (self.root / "Travel photos").mkdir()
        raw = b"<html>Document content</html>" * 15000
        name = "photo & map.html"
        url = web.file_url(["Travel photos", name])
        code, _, data = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"/files/Travel%20photos/", data)
        self.assertIn(f'name="upload-token" content="{self.server.token}"'.encode(), data)
        self.assertEqual(self.request("PUT", url, raw, self.headers)[0], 201)
        self.assertEqual((self.root / "Travel photos" / name).read_bytes(), raw)
        code, headers, data = self.request("GET", url)
        self.assertEqual((code, data), (200, raw))
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        self.assertTrue(headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        code, headers, body = self.request("HEAD", url)
        self.assertEqual((code, int(headers["Content-Length"]), body), (200, len(raw), b""))
        code, headers, listing = self.request("GET", "/files/Travel%20photos/")
        self.assertEqual(code, 200)
        self.assertIn(b"photo &amp; map.html", listing)
        self.assertIn(b"frame-ancestors 'none'", headers["Content-Security-Policy"].encode())
        self.assertEqual(self.request("PUT", url, b"new", self.headers)[0], 409)
        self.assertEqual((self.root / "Travel photos" / name).read_bytes(), raw)
        self.assertEqual(self.request("PUT", "/files/empty", b"", self.headers)[0], 201)

    def test_restricts_readonly_and_nonlocal_browser_requests(self):
        self.assertEqual(self.request("GET", "/", headers={"Host": "example.invalid"})[0], 403)
        for headers in ({}, {**self.headers, "Origin": "http://example.invalid"}):
            self.assertEqual(self.request("PUT", "/files/photo", b"x", headers)[0], 403)
        self.server.mode = "ro"
        self.assertEqual(self.request("PUT", "/files/photo", b"x", self.headers)[0], 403)
        self.assertFalse((self.root / "photo").exists())
        self.assertNotIn(b'name="upload-token"', self.request("GET", "/")[2])

    def test_skips_symlinks_dotfiles_and_special_entries(self):
        outside = Path(self.temp) / "outside"
        outside.mkdir()
        (outside / "other").write_text("outside")
        (self.root / "alias").symlink_to(outside)
        (self.root / "shortcut").symlink_to(outside / "other")
        (self.root / ".hidden").write_text("hidden")
        os.mkfifo(self.root / "channel")
        for path in ("alias/other", "shortcut", ".hidden", "channel"):
            self.assertIn(self.request("GET", "/files/" + path)[0], (403, 404))
        self.assertEqual(self.request("PUT", "/files/alias/other", b"", self.headers)[0], 404)
        body = self.request("GET", "/")[2]
        for word in (b">alias", b">shortcut", b">.hidden", b">channel"):
            self.assertNotIn(word, body)

    def test_multiple_pages(self):
        for i in range(7):
            (self.root / str(i)).touch()
        with patch.object(web, "PAGE", 3):
            first = self.request("GET", "/")[2]
            second = self.request("GET", "/files/?after=2")[2]
        self.assertIn(b"?after=2", first)
        self.assertNotIn(b'href="/files/3"', first)
        self.assertIn(b'href="/files/3"', second)

    def test_mount_check_on_open_even_if_storage_looks_local(self):
        (self.root / "nested").mkdir()
        with patch.object(web, "mount_id", return_value=-1):
            self.assertEqual(self.request("GET", "/files/nested/")[0], 404)

    def test_partial_upload_is_discarded_and_capacity_restored(self):
        sock = socket.create_connection(self.server.server_address, timeout=4)
        with sock:
            wire = (f"PUT /files/new.txt HTTP/1.0\r\nHost: {self.server.authority}\r\n"
                    f"X-TravelRouter-Token: {self.server.token}\r\nContent-Length: 150\r\n\r\nabc").encode()
            sock.sendall(wire)
            sock.shutdown(socket.SHUT_WR)
            self.assertIn(b"400", sock.recv(4096))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.server.reserved, 0)

    def test_storage_floor_and_racing_new_file(self):
        with patch.object(web, "RESERVE", 2**63):
            self.assertEqual(self.request("PUT", "/files/too-big", b"a", self.headers)[0], 507)
        real_rename = web.rename_new
        def concurrent_file(directory, temporary, name):
            (self.root / name).write_bytes(b"keep")
            real_rename(directory, temporary, name)
        with patch.object(web, "rename_new", concurrent_file):
            self.assertEqual(self.request("PUT", "/files/race", b"new", self.headers)[0], 409)
        self.assertEqual((self.root / "race").read_bytes(), b"keep")
        self.assertEqual([p.name for p in self.root.iterdir()], ["race"])
