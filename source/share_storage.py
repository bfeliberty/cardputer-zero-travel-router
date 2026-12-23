"""Selectable local storage for the private travel-router share."""

import hashlib
import json
import os
import re
import stat
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from core import Problem, cmd

DEFAULT_FOLDER = "Travel Share"
MOUNTINFO = Path("/proc/self/mountinfo")
SYS_BLOCK = Path("/sys/dev/block")
MEDIA_ROOTS = (Path("/media"), Path("/run/media"), Path("/mnt"))
FILESYSTEMS = {"vfat", "msdos", "exfat", "ntfs", "ntfs3", "ext2", "ext3", "ext4",
               "xfs", "btrfs", "f2fs", "udf", "iso9660", "hfsplus"}
SYSTEM_FOLDERS = {"$recycle.bin", "recycler", "system volume information", "lost+found"}


def _safe_name(name):
    return (isinstance(name, str) and bool(name) and not name.startswith(".") and name.casefold() not in SYSTEM_FOLDERS
            and len(name.encode("utf-8", errors="replace")) <= 255
            and all(ch.isprintable() and ch not in "/\\" for ch in name))


def _valid(value, *, browsing=False):
    if not isinstance(value, dict) or set(value) != {"volume", "folder"}:
        return False
    key, folder = value["volume"], value["folder"]
    if not isinstance(key, str) or not (key == "sd" or re.fullmatch(r"usb:[a-f0-9]{32}", key)):
        return False
    if not isinstance(folder, str) or len(folder) > 4095:
        return False
    if not folder:
        return browsing or key != "sd"
    return all(_safe_name(name) for name in folder.split("/"))


def valid_selection(value):
    """Validate the persisted representation without requiring the medium to be online."""
    if (isinstance(value, dict) and set(value) == {"volume", "folder"} and value.get("folder") == ""
            and isinstance(value.get("volume"), str) and re.fullmatch(r"home:[a-f0-9]{32}", value["volume"])):
        return True
    return _valid(value)


def _account():
    # The launcher and service run as root with a clean environment. Raspberry Pi OS
    # assigns the first human account UID 1000. A custom installation may start higher.
    try:
        import pwd
    except ImportError:
        raise Problem("Local storage is available on the Cardputer.") from None
    candidates = sorted((p for p in pwd.getpwall() if 1000 <= p.pw_uid < 60000
                         and p.pw_gid > 0 and Path(p.pw_dir).parent == Path("/home")),
                        key=lambda p: p.pw_uid)
    for user in candidates:
        try:
            info = os.lstat(user.pw_dir)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and info.st_uid == user.pw_uid:
            return user
    raise Problem("No local user home is available for file sharing.")


@dataclass(frozen=True)
class Volume:
    key: str
    label: str
    path: Path | None
    writable: bool
    node: str = ""
    filesystem: str = ""
    devno: str = ""
    mount: int = 0
    fs_uuid: str = ""
    part_uuid: str = ""

    @property
    def mounted(self):
        return self.path is not None


def _mounts():
    # A mount ID distinguishes bind mounts on the same device. Mountinfo escaping
    # covers spaces, tabs, newlines and literal backslashes in mounted path names.
    def decode(value):
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)

    result = {}
    for line in MOUNTINFO.read_text(encoding="utf-8", errors="replace").splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        fs = right.split()
        if sep and len(fields) >= 6 and len(fs) >= 3:
            path = Path(decode(fields[4]))
            result[str(path)] = (int(fields[0]), decode(fields[3]), decode(fs[1]),
                                 "rw" in fields[5].split(",") and "rw" in fs[2].split(","))
    return result


def _media_path(path):
    return any(root in path.parents for root in MEDIA_ROOTS)


def _mounted_paths(item):
    return [p for p in item.get("mountpoints") or [] if isinstance(p, str) and p]


def _tree(item):
    yield item
    for child in item.get("children", []):
        yield from _tree(child)


def _usb_volumes(blocks, mounts):
    found = []
    for disk in blocks:
        if disk.get("type") != "disk" or disk.get("tran") != "usb":
            continue
        members = list(_tree(disk))
        if any(p.startswith("/") and not _media_path(Path(p))
               for member in members for p in _mounted_paths(member)):
            continue  # Never offer partitions of the OS or another in-use system disk.
        for part in members:
            if part.get("type") not in ("disk", "part") or part.get("fstype") not in FILESYSTEMS:
                continue
            node, devno = part.get("path", ""), part.get("maj:min", "")
            if not (isinstance(node, str) and re.fullmatch(r"/dev/[A-Za-z0-9_.-]+", node)
                    and isinstance(devno, str) and re.fullmatch(r"[0-9]+:[0-9]+", devno)):
                continue
            fs_id, part_id = part.get("uuid") or "", part.get("partuuid") or ""
            if not fs_id and not part_id:
                continue  # Cannot safely remember which medium the user selected.
            identity = json.dumps([disk.get("serial") or "", fs_id, part_id]).encode()
            key = "usb:" + hashlib.sha256(identity).hexdigest()[:32]
            raw_label = part.get("label") or disk.get("model") or "drive"
            label = " ".join("".join(c if c.isprintable() else " " for c in str(raw_label)).split())[:64]
            paths = _mounted_paths(part)
            path, mid, rw = None, 0, not part.get("ro")
            if paths:
                # Bind-mounted subtrees and multiply mounted devices cannot be ejected reliably.
                if len(paths) != 1:
                    continue
                path = Path(paths[0])
                info = mounts.get(str(path))
                if (not _media_path(path) or not info or info[1] != "/"
                        or os.path.realpath(info[2]) != os.path.realpath(node)):
                    continue
                mid, rw = info[0], rw and info[3]
            found.append(Volume(key, "USB · " + (label or "drive"), path, rw, node,
                                part["fstype"], devno, mid, fs_id, part_id))
    counts = Counter(v.key for v in found)
    return [v for v in found if counts[v.key] == 1]


def volumes():
    user = _account()
    sd = Volume("sd", "SD card", Path(user.pw_dir), True)
    columns = "NAME,PATH,TYPE,TRAN,SERIAL,MODEL,UUID,PARTUUID,FSTYPE,LABEL,MAJ:MIN,RO,MOUNTPOINTS"
    try:
        raw = cmd("lsblk", "--json", "--tree", "--output", columns, timeout=5)
        usb = _usb_volumes(json.loads(raw)["blockdevices"], _mounts())
    except (Problem, KeyError, TypeError, OSError, ValueError):
        usb = []
    return [sd, *sorted(usb, key=lambda v: (v.label.casefold(), v.key))]


def _volume(key):
    for volume in volumes():
        if volume.key == key:
            return volume
    raise Problem("The selected storage is unavailable. Reconnect it or choose another folder.")


def _mount_for_user(volume, username):
    # UDisks supplies the correct owner for FAT/exFAT/NTFS when mounting on the
    # user's behalf. Explicit uid= options may be refused for a root D-Bus caller.
    import dbus

    service = "org.freedesktop.UDisks2"
    spec = {"path": volume.node}
    if volume.fs_uuid:
        spec["uuid"] = volume.fs_uuid
    if volume.part_uuid:
        spec["partuuid"] = volume.part_uuid
    options = dbus.Dictionary({"auth.no_user_interaction": True}, signature="sv")
    try:
        bus = dbus.SystemBus()
        manager = dbus.Interface(bus.get_object(service, "/org/freedesktop/UDisks2/Manager"), service + ".Manager")
        objects = manager.ResolveDevice(dbus.Dictionary(spec, signature="sv"), options, timeout=5)
        if len(objects) != 1:
            raise Problem("The selected USB drive changed. Rescan storage and retry.")
        filesystem = dbus.Interface(bus.get_object(service, objects[0]), service + ".Filesystem")
        options["as-user"] = username
        filesystem.Mount(options, timeout=25)
    except dbus.DBusException:
        raise Problem("Could not mount the USB filesystem. Check the drive and retry.") from None


def prepare_volume(key):
    volume = _volume(key)
    if key == "sd":
        user = _account()
        target = volume.path / DEFAULT_FOLDER
        if not target.exists():
            # Creating as the actual user avoids privileged writes into a user-controlled path.
            subprocess.run(["/bin/mkdir", "-m", "0700", "--", str(target)], check=False,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           user=user.pw_uid, group=user.pw_gid, extra_groups=[])
        return volume
    if not volume.mounted:
        _mount_for_user(volume, _account().pw_name)
        volume = _volume(key)
        if not volume.mounted:
            raise Problem("USB storage did not mount. Reconnect the drive and retry.")
    return volume


def eject_volume(key):
    volume = _volume(key)
    if key == "sd":
        raise Problem("Only a USB volume can be unmounted.")
    if volume.mounted:
        cmd("udisksctl", "unmount", "--no-user-interaction", "--block-device", volume.node, timeout=25)


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return int(line.partition(":")[2])
    raise OSError("Unable to verify the filesystem mount")


def _directory(name, parent=None):
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)


def _walk(volume, relative):
    fd = _directory("/")
    try:
        for part in volume.path.parts[1:]:
            child = _directory(part, fd)
            os.close(fd)
            fd = child
        current_mount = mount_id(fd)
        if volume.mount and current_mount != volume.mount:
            raise Problem("The selected USB mount changed. Reopen the folder picker.")
        for part in relative.split("/") if relative else ():
            child = _directory(part, fd)
            os.close(fd)
            fd = child
            if mount_id(fd) != current_mount:
                raise Problem("Choose a folder on the same storage device.")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _disk_token(volume):
    if not volume.node:
        return None
    # sysfs entries disappear on physical unplug even if an open FD pins the
    # dismounted filesystem. diskseq distinguishes a later disk with the same dev_t.
    part = (SYS_BLOCK / volume.devno).resolve(strict=True)
    whole = part.parent if (part / "partition").exists() else part
    return (part.stat().st_ino, (whole / "diskseq").read_text(encoding="ascii").strip())


class OpenFolder:
    def __init__(self, fd, volume, relative, user):
        self.fd = fd
        self.volume = volume
        self.relative = relative
        self.label = volume.label
        self.uid, self.gid = user.pw_uid, user.pw_gid
        self.mount_id = mount_id(fd)
        self.disk = _disk_token(volume)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def free_bytes(self):
        st = os.fstatvfs(self.fd)
        return st.f_bavail * st.f_frsize

    def valid(self):
        if self.fd < 0:
            return False
        try:
            if self.disk != _disk_token(self.volume):
                return False
            current = _walk(self.volume, self.relative)
            try:
                return mount_id(current) == self.mount_id and os.path.samestat(os.fstat(current), os.fstat(self.fd))
            finally:
                os.close(current)
        except (OSError, Problem, ValueError):
            return False


def _open(selection, writable=False, *, browsing=False):
    if not _valid(selection, browsing=browsing):
        raise Problem("Choose a folder on the SD card or USB drive.")
    volume = _volume(selection["volume"])
    if not volume.mounted:
        raise Problem("The selected USB volume is unmounted. Open the folder picker to mount it.")
    if writable and not volume.writable:
        raise Problem("Storage is read only. Select Read only or another folder.")
    user = _account()
    try:
        fd = _walk(volume, selection["folder"])
        try:
            if volume.key == "sd" and not selection["folder"] and os.fstat(fd).st_uid != user.pw_uid:
                raise Problem("The SD home folder changed. Reopen the folder picker.")
            return OpenFolder(fd, volume, selection["folder"], user)
        except BaseException:
            os.close(fd)
            raise
    except OSError:
        raise Problem("Folder unavailable. Reconnect the drive or choose another folder.") from None


def open_folder(selection, writable=False):
    return _open(selection, writable)


def browse(selection):
    with _open(selection, browsing=True) as folder:
        result = []
        try:
            with os.scandir(folder.fd) as entries:
                for entry in entries:
                    if not _safe_name(entry.name) or not entry.is_dir(follow_symlinks=False):
                        continue
                    try:
                        child = _directory(entry.name, folder.fd)
                    except OSError:
                        continue
                    try:
                        if mount_id(child) == folder.mount_id:
                            result.append(entry.name)
                    finally:
                        os.close(child)
        except OSError:
            raise Problem("Unable to list folders on this storage.") from None
    return sorted(result, key=lambda name: (name.casefold(), name))
