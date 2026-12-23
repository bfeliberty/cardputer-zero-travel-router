"""Private, on-device credentials and peer identity for Windows file shares."""

import ipaddress
import json
import os
import re
import secrets
import stat
from contextlib import ExitStack, contextmanager

from core import HOME, TAILSCALE_IPV4, Problem, sync_directory

DIRECTORY = HOME / "home-pcs"
PUBLIC = ("id", "label", "ip", "share", "username")


def _directory():
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = DIRECTORY.lstat()
    if not stat.S_ISDIR(st.st_mode) or (
        os.name == "posix" and (st.st_uid != os.geteuid() or st.st_mode & 0o077)
    ):
        raise Problem("Home PC settings directory needs private permissions.")
    return DIRECTORY


def _id(key):
    value = key.removeprefix("home:") if isinstance(key, str) else ""
    if not re.fullmatch("[0-9a-f]{32}", value):
        raise Problem("Choose a saved Home PC.")
    return value


def _field(value, label, maximum):
    if (
        not isinstance(value, str)
        or not value.strip()
        or not value.isprintable()
        or len(value) > maximum
    ):
        raise Problem("Enter a valid " + label + ".")
    return value.strip()


def _fields(data):
    if not isinstance(data, dict):
        raise Problem("Enter the Home PC settings.")
    label = _field(data.get("label"), "PC label", 64)
    try:
        ip = ipaddress.IPv4Address(_field(data.get("ip"), "Tailscale IPv4 address", 15))
        if ip not in TAILSCALE_IPV4:
            raise ValueError
    except (ValueError, Problem):
        raise Problem("Enter the PC's 100.x Tailscale IPv4 address.") from None
    share = _field(data.get("share"), "Windows share name", 80)
    if (
        share.endswith(".")
        or share in (".", "..")
        or any(c in '/\\:*?"<>|' for c in share)
        or re.fullmatch(r"(?:[a-z]|ADMIN|IPC|PRINT)\$", share, re.IGNORECASE)
    ):
        raise Problem("Choose a named Windows folder share.")
    username = _field(data.get("username"), "Windows account name", 200)
    if (
        username.count("\\") > 1
        or any(c in '/:*?"<>|' for c in username)
        or any(not part.strip() for part in username.split("\\"))
    ):
        raise Problem("Enter the Windows username or PC\\username.")
    return {"label": label, "ip": str(ip), "share": share, "username": username}


def _record(key):
    path = _directory() / (_id(key) + ".json")
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or (
            os.name == "posix" and (st.st_uid != os.geteuid() or st.st_mode & 0o077)
        ):
            raise Problem("The saved Home PC needs private permissions.")
        with path.open(encoding="utf-8") as src:
            data = json.load(src)
        if (
            not isinstance(data, dict)
            or data.get("id") != _id(key)
            or not isinstance(data.get("password"), str)
            or not data["password"]
        ):
            raise ValueError
        return {**data, **_fields(data)}
    except FileNotFoundError:
        raise Problem("This Home PC is no longer saved.") from None
    except (UnicodeError, ValueError, OSError):
        raise Problem("Could not read the saved Home PC settings.") from None


def _public(data):
    return {k: data[k] for k in PUBLIC}


def get_profile(key):
    return _public(_record(key))


def list_profiles():
    root = _directory()
    profiles = []
    for path in root.glob("*.json"):
        if re.fullmatch("[0-9a-f]{32}", path.stem):
            try:
                profiles.append(get_profile(path.stem))
            except Problem:
                # Keep damaged records individually removable. Use only the local
                # ID here; data from a record that failed validation stays private.
                if os.path.lexists(path):
                    profiles.append({
                        "id": path.stem, "label": "Unreadable profile " + path.stem[:8],
                        "ip": "", "share": "", "username": "", "unreadable": True,
                    })
    return sorted(
        profiles, key=lambda item: (item["label"].casefold(), item["ip"], item["share"])
    )


def credentials(key):
    record = _record(key)
    domain, _, username = record["username"].rpartition("\\")
    return {
        **_public(record),
        "domain": domain,
        "username": username,
        "password": record["password"],
    }


@contextmanager
def _exclusive(key):
    # Import lazily because live_control also loads the router's file-service supervisor.
    from live_control import _lock

    with ExitStack() as locks:
        try:
            locks.enter_context(_lock(_directory() / (_id(key) + ".lease"), wait=False))
        except Problem:
            raise Problem(
                "This Home PC is in use. Stop file sharing before changing it."
            ) from None
        yield


@contextmanager
def lease(key):
    """Hold a stable profile until the router has retired the remote share."""
    with _exclusive(key):
        yield credentials(key)


def _write(record):
    from live_control import _write as write_atomic

    path = _directory() / (_id(record["id"]) + ".json")
    write_atomic(path, record)
    sync_directory(path.parent)


def save_profile(data, password=None):
    fields = _fields(data)
    existing_id = data.get("id") or ""
    key = _id(existing_id) if existing_id else secrets.token_hex(16)
    with _exclusive(key):
        previous = _record(key) if existing_id else {}
        destination = ("ip", "share", "username")
        if (
            password in (None, "")
            and previous
            and all(previous[k] == fields[k] for k in destination)
        ):
            password = previous["password"]
        if (
            not isinstance(password, str)
            or not password
            or len(password) > 512
            or any(c in password for c in ("\r", "\n", "\0"))
        ):
            raise Problem("Enter the dedicated Windows account password.")
        record = {**fields, "id": key, "password": password}
        if fields["ip"] == previous.get("ip") and "peer_ids" in previous:
            record["peer_ids"] = previous["peer_ids"]
        _write(record)
    return _public(record)


def pin_peer(key, self_id, peer_id):
    """Called by the service while holding the lease, before sending SMB credentials."""
    ids = [self_id, peer_id]
    if any(
        not isinstance(x, str) or not x or len(x) > 256 or not x.isprintable()
        for x in ids
    ):
        raise Problem("Tailscale could not verify the device identities.")
    if self_id == peer_id:
        raise Problem("Choose a different Tailscale device to host files.")
    record = _record(key)
    if "peer_ids" in record:
        if record["peer_ids"] != ids:
            raise Problem(
                "The Tailscale device identity changed. Verify the PC and add a new profile."
            )
        return
    record["peer_ids"] = ids
    _write(record)


def remove_profile(key, *, config_path=None):
    """Deselect this profile durably before deleting its local credentials."""
    from live_control import commit_preferences, locked_preferences

    key = _id(key)
    config = config_path if config_path is not None else DIRECTORY.parent / "hotspot.json"
    with _exclusive(key), locked_preferences(config) as prefs:
        selected = prefs.get("share_folder")
        if isinstance(selected, dict) and selected.get("volume") == "home:" + key:
            commit_preferences(config, {**prefs, "share_folder": {}, "share_mode": "off"})
        (_directory() / (key + ".json")).unlink(missing_ok=True)
        sync_directory(DIRECTORY)
