"""Browser file share worker. The router supplies the LAN listener and a pinned directory."""

import argparse
import contextlib
import ctypes
import errno
import heapq
import html
import ipaddress
import os
import re
import secrets
import signal
import socket
import socketserver
import stat
import sys
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

BLOCK = 128 * 1024
RESERVE = 128 * 1024 * 1024
PAGE = 100


class RequestError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def filename(name):
    if (not name or name.startswith(".") or name.casefold() in {"system volume information", "$recycle.bin", "recycler", "lost+found"}
            or any(c in name for c in "/\\:")
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in name)
            or len(name.encode("utf-8")) > 255):
        raise RequestError(404, "File or folder unavailable.")
    return name


def target(url):
    if not url.startswith("/") or url.startswith("//") or len(url) > 4096 or "#" in url:
        raise RequestError(400, "Invalid address.")
    parsed = urlsplit(url)
    if parsed.path == "/":
        components = []
    elif parsed.path.startswith("/files/"):
        encoded = parsed.path[7:].removesuffix("/")
        if encoded and (len(encoded.split("/")) > 64 or re.search(r"%(?![0-9a-fA-F]{2})", encoded)):
            raise RequestError(400, "Invalid file path.")
        try:
            components = [filename(unquote(x, errors="strict")) for x in encoded.split("/")] if encoded else []
        except UnicodeError as ex:
            raise RequestError(400, "Invalid file name.") from ex
    else:
        raise RequestError(404, "Address unavailable.")
    try:
        query = parse_qs(parsed.query, max_num_fields=2, errors="strict")
    except ValueError as ex:
        raise RequestError(400, "Invalid page.") from ex
    if set(query) - {"after"} or len(query.get("after", [])) > 1:
        raise RequestError(400, "Invalid page.")
    return components, query.get("after", [""])[0]


def file_url(parts):
    return "/files/" + "/".join(quote(p, safe="") for p in parts)


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise OSError("Cannot verify storage mount")


def is_smb_mount(identifier):
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as mounts:
        for line in mounts:
            if line.partition(" ")[0] == str(identifier):
                return line.partition(" - ")[2].split()[0] in ("cifs", "smb3")
    raise OSError("Storage mount has changed")


def windows_upload_name(name):
    # mount.cifs can map illegal Windows characters to private Unicode codepoints.
    # Keep the uploaded name usable in Explorer exactly as the browser submitted it.
    if (name.endswith((" ", ".")) or any(c in name for c in '<>"|?*')
            or re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", name, re.IGNORECASE)):
        raise RequestError(400, "Rename this file for Windows and try again.")


def hide_smb_upload(fd, hidden):
    """Change the real Windows hidden attribute on this temporary file only."""
    key = "user.smb3.dosattrib"
    try:
        raw = os.getxattr(fd, key)
    except OSError as ex:
        if ex.errno in (errno.EOPNOTSUPP, errno.ENODATA):
            raise RequestError(409, "This share cannot hide an unfinished Windows upload.") from ex
        raise
    if len(raw) != 4:
        raise OSError("Unexpected Windows file attributes")
    value = int.from_bytes(raw, sys.byteorder)
    if hidden:
        updated = (value & ~0x80) | 0x02  # FILE_ATTRIBUTE_NORMAL cannot be combined with HIDDEN.
    else:
        updated = (value & ~0x02) or 0x80
    if updated != value:
        try:
            os.setxattr(fd, key, updated.to_bytes(4, sys.byteorder))
        except PermissionError as ex:
            raise RequestError(403, "Allow this Windows account to modify files and their attributes.") from ex


@contextlib.contextmanager
def descriptor(fd):
    try:
        yield fd
    finally:
        os.close(fd)


def open_entry(parent, name, mount, *, listed=False):
    fd = os.open(filename(name), os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    try:
        mode = os.fstat(fd).st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)) or mount_id(fd) != mount:
            raise RequestError(404, "File or folder unavailable.")
        if not listed:
            # FAT and NTFS may also resolve a hidden file through an 8.3 alias.
            # Only accept canonical names actually displayed from this directory.
            with descriptor(os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)) as index, os.scandir(index) as entries:
                if not any(entry.name == name for entry in entries):
                    raise RequestError(404, "File or folder unavailable.")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextlib.contextmanager
def folder(root, parts, mount):
    fd = os.dup(root)
    try:
        for part in parts:
            nxt = open_entry(fd, part, mount)
            os.close(fd)
            fd = nxt
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise RequestError(404, "Folder unavailable.")
        yield fd
    finally:
        os.close(fd)


def rename_new(directory, temporary, name):
    """Commit without overwriting. renameat2 also works on FAT/exFAT under Linux."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    arguments = (directory, os.fsencode(temporary), directory, os.fsencode(name), 1)
    if rename is not None:
        result = rename(*arguments)
    else:
        # Some libc builds omit the wrapper even when the kernel supports it.
        # These are Linux UAPI __NR_renameat2 values for the supported machines.
        number = {"aarch64": 276, "armv7l": 382, "armv8l": 382,
                  "x86_64": 316, "i686": 353}.get(os.uname().machine)
        result = libc.syscall(number, *arguments) if number is not None else None
    if result is not None:
        if result == 0:
            return
        error = ctypes.get_errno()
        if error not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(error, os.strerror(error))
    # Older kernels may still support a no-clobber hard link on this filesystem.
    try:
        os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    except OSError as ex:
        if ex.errno in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS):
            raise RequestError(409, "The filesystem cannot safely publish this upload.") from ex
        raise
    os.unlink(temporary, dir_fd=directory)


def human_size(size):
    for suffix in ("B", "KiB", "MiB", "GiB"):
        if size < 1024:
            return f"{size:g} {suffix}"
        size = round(size / 1024, 1)
    return f"{size:g} TiB"


STYLE = """
:root{color-scheme:dark;font:16px system-ui,sans-serif;background:#101822;color:#eaf6fc}
*{box-sizing:border-box}body{max-width:48rem;margin:auto;padding:clamp(1rem,4vw,2.5rem)}
h1{font-size:1.65rem;margin:0 0 .5rem}p{margin:.5rem 0 1rem}a{color:#8cdacb}
.panel{padding:.9rem 1rem;background:#192733;border-radius:.6rem;margin:1rem 0}
form{display:flex;align-items:center;gap:.6rem;flex-wrap:wrap}input{max-width:100%}
button{background:#85e5c7;color:#062c23;border:0;border-radius:.4rem;padding:.55rem .9rem;font:inherit}
ul{list-style:none;padding:0}li{display:flex;justify-content:space-between;gap:1rem;padding:.7rem 0;border-bottom:1px solid #334452}
a,output,strong{overflow-wrap:anywhere}small{color:#b1c6d3;white-space:nowrap}output{display:block}
"""

SCRIPT = """
const form=document.querySelector('form');
if(form) form.addEventListener('submit',async event=>{
  event.preventDefault();
  const input=form.querySelector('input'), button=form.querySelector('button');
  const status=document.querySelector('output'), files=Array.from(input.files);
  button.disabled=true; input.disabled=true;
  try {
    for(const file of files){
      await new Promise((resolve,reject)=>{
        const xhr=new XMLHttpRequest();
        xhr.open('PUT',form.dataset.folder+encodeURIComponent(file.name));
        xhr.setRequestHeader('Content-Type','application/octet-stream');
        xhr.setRequestHeader('X-TravelRouter-Token',document.querySelector('[name=upload-token]').content);
        xhr.upload.onprogress=e=>{status.textContent='Uploading '+file.name+(e.lengthComputable?' · '+Math.round(100*e.loaded/e.total)+'%':'');};
        xhr.onload=()=>xhr.status===201?resolve():reject(new Error(file.name+' · '+(xhr.responseText||'Upload failed')));
        xhr.onerror=()=>reject(new Error('Connection lost while uploading '+file.name));
        status.textContent='Uploading '+file.name; xhr.send(file);
      });
    }
    location.assign(form.dataset.folder);
  } catch(error){status.textContent=error.message;}
  finally{input.disabled=false;button.disabled=false;}
});
"""


class BrowserHandler(BaseHTTPRequestHandler):
    server_version = "TravelRouter"
    sys_version = ""

    def log_message(self, *unused):
        pass

    def check_host(self):
        if self.headers.get_all("Host") != [self.server.authority]:
            raise RequestError(403, "Use the address shown on the Cardputer.")

    def headers_for(self, code, kind, length, *, disposition=None, policy=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", policy or "default-src 'none'; frame-ancestors 'none'")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        self.sent_headers = True

    def message(self, code, text):
        data = text.encode("utf-8")
        self.headers_for(code, "text/plain; charset=utf-8", len(data))
        if self.command != "HEAD":
            self.wfile.write(data)

    def run_request(self, operation):
        self.sent_headers = False
        try:
            self.check_host()
            parts, after = target(self.path)
            operation(parts, after)
            return
        except RequestError as ex:
            code, message = ex.code, str(ex)
        except FileExistsError:
            code, message = 409, "This name already exists. Rename the upload and try again."
        except (FileNotFoundError, NotADirectoryError):
            code, message = 404, "File or folder unavailable."
        except PermissionError:
            code, message = 403, "This folder does not allow that operation."
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except TimeoutError:
            code, message = 408, "The transfer timed out."
        except OSError as ex:
            if ex.errno in (errno.ENOSPC, errno.EDQUOT):
                code, message = 507, "Storage is full."
            elif ex.errno == errno.EROFS:
                code, message = 403, "The storage is read only."
            else:
                code, message = 503, "Storage is unavailable for this operation."
        if not self.sent_headers:
            with contextlib.suppress(OSError):
                self.message(code, message)

    def do_GET(self):
        self.run_request(self.download)

    do_HEAD = do_GET

    def download(self, parts, after):
        with folder(self.server.root, parts[:-1], self.server.mount) as parent:
            fd = open_entry(parent, parts[-1], self.server.mount) if parts else os.dup(parent)
            with descriptor(fd):
                meta = os.fstat(fd)
                if stat.S_ISDIR(meta.st_mode):
                    self.directory(fd, parts, after)
                    return
                with open(f"/proc/self/fd/{fd}", "rb") as data:
                    length = os.fstat(data.fileno()).st_size
                    disposition = "attachment; filename*=UTF-8''" + quote(parts[-1], safe="")
                    self.headers_for(200, "application/octet-stream", length, disposition=disposition)
                    if self.command != "HEAD":
                        remaining = length
                        while remaining:
                            chunk = data.read(min(BLOCK, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)

    def directory(self, fd, parts, after):
        escape = html.escape
        with descriptor(os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)) as index, os.scandir(index) as entries:
            def public_names():
                for entry in entries:
                    name = entry.name
                    if name <= after:
                        continue
                    try:
                        filename(name)
                    except RequestError:
                        continue
                    yield name
            names = heapq.nsmallest(PAGE + 1, public_names())
        rows = []
        for name in names[:PAGE]:
            try:
                with descriptor(open_entry(fd, name, self.server.mount, listed=True)) as child:
                    entry = os.fstat(child)
            except (RequestError, OSError):
                continue
            is_dir = stat.S_ISDIR(entry.st_mode)
            href = file_url([*parts, name]) + ("/" if is_dir else "")
            rows.append(f'<li><a href="{href}">{escape(name)}{"/" if is_dir else ""}</a>'
                        f'<small>{"Folder" if is_dir else human_size(entry.st_size)}</small></li>')
        current = file_url(parts).rstrip("/") + "/"
        links = f'<a href="{file_url(parts[:-1]).rstrip("/")}/">Up one folder</a>' if parts else ""
        if len(names) > PAGE:
            links += f' <a href="{current}?{urlencode({"after": names[PAGE - 1]})}">Next page</a>'
        writable = self.server.mode == "rw"
        token = f'<meta name="upload-token" content="{self.server.token}">' if writable else ""
        upload = (f'<section class="panel"><form data-folder="{current}"><label>Choose files '
                  '<input type="file" multiple required></label><button>Upload</button></form>'
                  '<output role="status"></output><noscript>Enable JavaScript to upload files.</noscript></section>'
                  if writable else "")
        nonce = secrets.token_hex(16)
        body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1">{token}<title>Travel Router · Files</title>'
                f'<style nonce="{nonce}">{STYLE}</style></head><body><h1>Shared files</h1>'
                f'<p><strong>{escape("/" + "/".join(parts))}</strong> · '
                f'{"Upload &amp; download" if writable else "Read only"}</p>{upload}<nav>{links}</nav>'
                f'<ul>{"".join(rows)}</ul>{"" if rows else "<p>No visible files on this page.</p>"}'
                f'<script nonce="{nonce}">{SCRIPT if writable else ""}</script></body></html>').encode()
        policy = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                  "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.headers_for(200, "text/html; charset=utf-8", len(body), policy=policy)
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_PUT(self):
        self.run_request(self.upload)

    def upload(self, parts, after):
        if self.server.mode != "rw":
            raise RequestError(403, "This share is read only.")
        origin = self.headers.get_all("Origin", [])
        if (self.headers.get_all("X-TravelRouter-Token") != [self.server.token]
                or (origin and origin != ["http://" + self.server.authority])):
            raise RequestError(403, "Open the file share in your browser to upload.")
        if not parts or after or self.path.endswith("/"):
            raise RequestError(400, "Choose a file to upload.")
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1 or not re.fullmatch("[0-9]{1,19}", lengths[0]):
            raise RequestError(411, "Upload requires a file with a known size.")
        with folder(self.server.root, parts[:-1], self.server.mount) as parent:
            name = parts[-1]
            if self.server.smb:
                windows_upload_name(name)
            try:
                os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError(name)
            # O_PATH directory handles do not support fstatvfs on some kernels.
            with descriptor(os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)) as dest:
                self.save_upload(dest, name, int(lengths[0]))
        self.message(201, "Uploaded.")

    def save_upload(self, dest, name, length):
        temporary = ".travelrouter-" + secrets.token_hex(16) + ".part"
        created = False
        remaining = length
        with self.server.lock:
            self.server.check_space(dest, length)
            self.server.reserved += length
        try:
            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=dest)
            created = True
            with os.fdopen(fd, "wb", buffering=0) as out:
                if self.server.smb:
                    hide_smb_upload(fd, True)
                until_space_check = 0
                while remaining:
                    chunk = self.rfile.read(min(remaining, BLOCK))
                    if not chunk:
                        raise RequestError(400, "Incomplete upload.")
                    if until_space_check <= 0:
                        with self.server.lock:
                            self.server.check_space(dest, 0)
                        # A remote filesystem capacity query can take a full WAN round trip.
                        # The complete file's bytes were already reserved on admission.
                        until_space_check = 4 * 1024 * 1024 if self.server.smb else BLOCK
                    until_space_check -= len(chunk)
                    view = memoryview(chunk)
                    while view:
                        written = out.write(view)
                        if not written:
                            raise OSError("Short write")
                        view = view[written:]
                        with self.server.lock:
                            remaining -= written
                            self.server.reserved -= written
                os.fsync(out.fileno())
                if self.server.smb:
                    # Never expose partial contents in Explorer. Reveal the
                    # finished temporary file immediately before its atomic rename.
                    hide_smb_upload(fd, False)
            rename_new(dest, temporary, name)
            created = False
            try:
                os.fsync(dest)
            except OSError as ex:
                if ex.errno not in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS):
                    raise RequestError(503, "File saved, but the drive could not confirm the write.") from ex
        finally:
            with self.server.lock:
                self.server.reserved -= remaining
            if created:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=dest)


class BrowserServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = False

    def __init__(self, listener, root, mode):
        super().__init__(listener.getsockname(), BrowserHandler, bind_and_activate=False)
        self.socket.close()
        self.socket = listener
        self.authority = f"{self.server_address[0]}:{self.server_address[1]}"
        self.root, self.mount, self.mode = root, mount_id(root), mode
        self.smb = is_smb_mount(self.mount)
        self.token = secrets.token_hex(24)
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)
        self.connections = set()
        self.connections_lock = threading.Lock()
        self.reserved = 0
        self.timeout = 0.25

    def check_space(self, directory, amount):
        space = os.fstatvfs(directory)
        if space.f_bavail * space.f_frsize - self.reserved - amount < RESERVE:
            raise RequestError(507, "Insufficient free space. The share keeps 128 MiB available.")

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        request.settimeout(30)
        with self.connections_lock:
            self.connections.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.release_request(request)
            raise

    def release_request(self, request):
        with self.connections_lock:
            self.connections.discard(request)
        self.slots.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.release_request(request)

    def close_transfers(self):
        with self.connections_lock:
            active = list(self.connections)
        for sock in active:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        self.server_close()


def validate_listener(sock, expected_port):
    if sock.family == socket.AF_INET:
        address, port = sock.getsockname()
        if (1024 <= expected_port <= 65535 and port == expected_port
                and ipaddress.IPv4Address(address).is_private and address != "0.0.0.0"
                and sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) == socket.SOCK_STREAM
                and sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
                and sock.getsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, 64).rstrip(b"\0") == b"tr-lan"):
            return
    raise SystemExit("Share listener must use the selected private router LAN port.")


def main():
    parser = argparse.ArgumentParser()
    for option in ("root-fd", "listen-fd", "ready-fd", "parent-pid", "port"):
        parser.add_argument("--" + option, type=int, required=True)
    parser.add_argument("--mode", choices=("ro", "rw"), required=True)
    args = parser.parse_args()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != args.parent_pid:
        raise SystemExit("Share supervisor is unavailable.")
    if os.geteuid() == 0:
        raise SystemExit("File sharing requires an unprivileged user.")
    os.umask(0o077)
    with descriptor(args.root_fd), socket.socket(fileno=args.listen_fd) as sock:
        validate_listener(sock, args.port)
        access = os.R_OK | os.X_OK | (os.W_OK if args.mode == "rw" else 0)
        if not stat.S_ISDIR(os.fstat(args.root_fd).st_mode) or not os.access(".", access, dir_fd=args.root_fd):
            raise SystemExit("The selected folder does not allow this access.")
        server = BrowserServer(sock, args.root_fd, args.mode)
        try:
            if not stop.is_set():
                os.write(args.ready_fd, b"1")
            os.close(args.ready_fd)
            while not stop.is_set():
                server.handle_request()
        finally:
            server.close_transfers()


if __name__ == "__main__":
    main()
