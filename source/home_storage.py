"""Private, temporary SMB3 mounts reached exclusively through a session's Tailscale relay."""

import contextlib
import ctypes
import ipaddress
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path

import share_storage
from core import RUN, TAILSCALE_IPV4, Problem, save

ROOT = RUN / "home-mounts"
MOUNTINFO = Path("/proc/self/mountinfo")
JOB = re.compile(r"[a-f0-9]{32}-[a-f0-9]{24}")
NET_NAMESPACE = "/proc/self/ns/net"
NS_GET_NSTYPE = 0xB703
CLONE_NEWNET = 0x40000000
MNT_DETACH, UMOUNT_NOFOLLOW = 2, 8
MOUNT_TIMEOUT = 24


def _source(profile):
    try:
        ip = ipaddress.IPv4Address(profile["ip"])
        name = profile["share"]
        if (ip not in TAILSCALE_IPV4 or not isinstance(name, str) or name in {"", ".", ".."}
                or len(name) > 80 or any(not c.isprintable() or c in '\\/:*?"<>|' for c in name)):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise Problem("Choose a Tailscale PC and a Windows share name.") from None
    return f"//{ip}/{name}"


def _valid_source(source):
    if not isinstance(source, str) or not source.startswith("//"):
        return False
    ip, _, share = source[2:].partition("/")
    try:
        return _source({"ip": ip, "share": share}) == source
    except Problem:
        return False


@contextlib.contextmanager
def _credentials(profile):
    data = []
    for field in ("username", "password", "domain"):
        value = profile.get(field, "")
        if not isinstance(value, str) or any(c in value for c in "\r\n\x00") or len(value) > 2048:
            raise Problem("The Windows sign-in contains an unsupported value.")
        if not value:
            if field != "domain":
                raise Problem("A Windows username and password are required.")
            continue
        data.append(f"{field}={value}\n")
    # The helper reads this unnamed file through its own inherited descriptor.
    # No password appears in the command line, environment, mount journal or logs.
    fd = os.memfd_create("travelrouter-smb", os.MFD_CLOEXEC)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(os.dup(fd), "wb") as out:
            out.write("".join(data).encode("utf-8"))
        os.lseek(fd, 0, os.SEEK_SET)
        yield fd
    finally:
        os.close(fd)


def _network_namespace(fd):
    import fcntl

    if (fcntl.ioctl(fd, NS_GET_NSTYPE) != CLONE_NEWNET
            or os.path.samestat(os.fstat(fd), os.stat(NET_NAMESPACE))):
        raise Problem("Home PC sharing requires an isolated network connection.")


def _mount(source, target, user, writable, credentials, port, netns_fd):
    _network_namespace(netns_fd)
    if type(port) is not int or not 1 <= port <= 65535:
        raise Problem("The Home PC connection is unavailable.")
    options = ",".join([
        "rw" if writable else "ro", "ip=127.0.0.1", f"port={port}", "vers=3.1.1", "seal",
        "sec=ntlmssp", "nodfs", "nomultichannel", "nosharesock", "nounix", "nosuid", "nodev", "noexec",
        f"uid={user.pw_uid}", f"gid={user.pw_gid}", "forceuid", "forcegid", "file_mode=0600", "dir_mode=0700",
        "soft", "echo_interval=5", f"credentials=/proc/self/fd/{credentials}",
    ])
    args = ["nsenter", f"--net=/proc/self/fd/{netns_fd}", "--", "mount.cifs", source, str(target), "-o", options]
    tools_error = "Could not run the Cardputer SMB tools. Check cifs-utils and util-linux."
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                pass_fds=(credentials, netns_fd), env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    except FileNotFoundError:
        raise Problem(tools_error) from None
    try:
        code = proc.wait(timeout=MOUNT_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=1)
        raise Problem("Timed out opening the encrypted Windows share. Check the PC and retry.") from None
    if code in (126, 127):
        raise Problem(tools_error)
    if code:
        raise Problem("Could not open the encrypted Windows share. Check the SMB share name, "
                      "Windows sign-in and permissions.")


def _mount_rows(target):
    # Reading procfs does not issue SMB I/O on a disconnected PC.
    def decode(value):
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)

    rows = []
    for line in MOUNTINFO.read_text(encoding="utf-8", errors="surrogateescape").splitlines():
        fields, sep, fs = line.partition(" - ")
        entry, attrs = fields.split(), fs.split()
        if sep and len(entry) >= 6 and len(attrs) >= 2 and decode(entry[4]) == str(target):
            rows.append((int(entry[0]), attrs[0], decode(attrs[1]), set(entry[5].split(","))))
    return rows


def _owned_mount(target, source, identifier):
    rows = _mount_rows(target)
    if not rows:
        return None
    if (len(rows) != 1 or rows[0][1] not in {"smb3", "cifs"} or rows[0][2] != source
            or (identifier and rows[0][0] != identifier)):
        raise Problem("Home mount was replaced. The existing filesystem has been left in place.")
    return rows[0]


def _trusted_directory(path):
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise Problem("Private Home mount directory has unexpected ownership or permissions.")


def _detach(target):
    # The service controls the private directory and has already closed the worker.
    # MNT_DETACH also returns if the peer disappeared with SMB I/O outstanding.
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.umount2(os.fsencode(target), MNT_DETACH | UMOUNT_NOFOLLOW) != 0:
        raise Problem("Could not release the Home PC mount. Stop sharing and retry.")


def _release(job):
    _trusted_directory(job)
    target, journal = job / "files", job / "owner.json"
    if not journal.exists():
        if _mount_rows(target):
            raise Problem("Home mount has no ownership record. The filesystem has been left in place.")
    else:
        info = os.lstat(journal)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise Problem("Cannot verify the private Home mount record.")
        try:
            record = json.loads(journal.read_text(encoding="utf-8"))
            source, identifier = record["source"], record["mount"]
            if not _valid_source(source) or type(identifier) is not int or identifier < 0:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise Problem("Cannot verify the private Home mount record.") from None
        if _owned_mount(target, source, identifier):
            _detach(target)
            if _mount_rows(target):
                raise Problem("Home PC mount is still present. Stop sharing and retry.")
    try:
        target.rmdir()
    except FileNotFoundError:
        pass
    journal.unlink(missing_ok=True)
    (job / "owner.part").unlink(missing_ok=True)
    job.rmdir()


def cleanup():
    """Recover interrupted mount attempts. Never unmount unjournaled or replaced media."""
    if not ROOT.exists():
        return
    _trusted_directory(ROOT)
    for job in ROOT.iterdir():
        if JOB.fullmatch(job.name):
            _release(job)


class HomeFolder:
    def __init__(self, job, fd, source, identifier, user, label):
        self.job, self.fd, self.source, self.mount_id = job, fd, source, identifier
        self.uid, self.gid, self.label = user.pw_uid, user.pw_gid, label

    def valid(self):
        if self.fd < 0:
            return False
        try:
            return bool(_owned_mount(self.job / "files", self.source, self.mount_id))
        except (OSError, Problem):
            return False

    def free_bytes(self):
        # The browser worker checks server-reported free space before every upload.
        # The routing loop must never wait on a remote statfs just to refresh its UI.
        return None

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
        if self.job.exists():
            _release(self.job)


def open_folder(selection, writable, profile, *, relay_port, netns_fd):
    key = selection.get("volume", "") if isinstance(selection, dict) else ""
    if (not isinstance(key, str) or not re.fullmatch(r"home:[a-f0-9]{32}", key)
            or selection.get("folder") != "" or profile.get("id") != key[5:]):
        raise Problem("Choose a saved Home PC share.")
    source = _source(profile)
    user = share_storage._account()
    ROOT.mkdir(mode=0o700, exist_ok=True)
    _trusted_directory(ROOT)
    job = ROOT / (key[5:] + "-" + secrets.token_hex(12))
    job.mkdir(mode=0o700)
    target = job / "files"
    try:
        target.mkdir(mode=0o700)
        journal = job / "owner.json"
        save(journal, {"source": source, "mount": 0}, durable=True)
        with _credentials(profile) as fd:
            _mount(source, target, user, writable, fd, relay_port, netns_fd)
        row = _owned_mount(target, source, 0)
        if (not row or not {"nosuid", "nodev", "noexec", "rw" if writable else "ro"}.issubset(row[3])):
            raise Problem("Could not verify the Home PC filesystem and access mode.")
        save(journal, {"source": source, "mount": row[0]}, durable=True)
        fd = os.open(target, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            if share_storage.mount_id(fd) != row[0]:
                raise Problem("The Home PC mount changed during startup.")
            return HomeFolder(job, fd, source, row[0], user, profile.get("label") or profile["share"])
        except BaseException:
            os.close(fd)
            raise
    except BaseException:
        _release(job)
        raise
