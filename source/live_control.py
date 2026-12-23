"""Root-local, session-scoped requests from the display to the active router."""

import json
import os
import re
import secrets
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import share_service
from core import RUN, Problem, sync_directory, valid_exit_node, valid_share_port

FILE_SETTINGS = frozenset(("share_mode", "share_folder", "share_port"))


class ChangeError(Problem):
    """A rejected request can still have put the private network in a protected, paused state."""

    def __init__(self, result):
        super().__init__(result.get("message") or "Could not apply the live setting.")
        self.result = result


def _write(path, value):
    """Replace one complete JSON document. Readers never see partial writes."""
    fd, name = tempfile.mkstemp(prefix=".travelrouter-", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path, missing=None):
    try:
        with path.open(encoding="utf-8") as src:
            return json.load(src)
    except FileNotFoundError:
        return missing


@contextmanager
def _lock(path, *, wait):
    # The descriptor owns the lock. A crashed UI cannot lock out the next one.
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise Problem("Another settings change is in progress.") from exc
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError as exc:
                raise Problem("Another settings change is in progress.") from exc
            yield


@contextmanager
def locked_preferences(path):
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with _lock(path.with_suffix(".lock"), wait=True):
        try:
            existing = _read(path)
        except (ValueError, UnicodeError) as exc:
            raise Problem("Cannot read the saved hotspot settings.") from exc
        if existing is not None and not isinstance(existing, dict):
            raise Problem("Cannot read the saved hotspot settings.")
        yield existing or {}


def commit_preferences(path, values):
    """Persist values while holding the lock from locked_preferences."""
    _write(path, values)
    sync_directory(path.parent)


def _share_volume(settings):
    folder = settings.get("share_folder")
    return folder.get("volume") if isinstance(folder, dict) else None


def _validate_retirement(volume, current, changes):
    if (not isinstance(volume, str) or not re.fullmatch("home:[0-9a-f]{32}", volume)
            or _share_volume(current) != volume or changes != {"share_mode": "off", "share_folder": {}}):
        raise Problem("The selected file share changed. Reopen Saved PC shares and retry.")


def save_preferences(path, changes, *, only_if_home=None):
    """Merge UI or service preferences under a common lock, preserving unrelated keys."""
    with locked_preferences(path) as existing:
        if "share_port" in changes:
            valid_share_port(changes["share_port"])
        if only_if_home is not None and _share_volume(existing) != only_if_home:
            return
        folder = changes.get("share_folder")
        if share_service.is_home(folder) and folder != existing.get("share_folder"):
            # A display or service may still have a selection from before
            # deletion. Check under the same lock used to deselect and unlink.
            import home_profiles

            home_profiles.get_profile(folder["volume"])
        commit_preferences(path, {**existing, **changes})


def policy(config):
    return {
        "vpn": config.get("vpn", False),
        "exit_node": config.get("exit_node", ""),
        "ad_block": config.get("ad_block", False),
        "check": config.get("check", True),
    }


def _desired(current, changes):
    if not isinstance(changes, dict) or not changes or changes.keys() - current.keys():
        raise Problem("Unknown live setting.")
    next_policy = {**current, **changes}
    for name in ("vpn", "ad_block", "check"):
        if type(next_policy[name]) is not bool:
            raise Problem("Choose On or Off for this setting.")
    node = next_policy["exit_node"]
    if node != "" or next_policy["vpn"]:
        valid_exit_node(node)
    return next_policy


class SessionControl:
    """Only the service changes network state. Each request targets one observed revision."""

    def __init__(self, directory, config_path, files=None):
        self.session_id = secrets.token_hex(16)
        self.revision = 0
        self.directory = directory
        self.config_path = config_path
        self.files = files

    def status_fields(self, c):
        share = self.files.status(c) if self.files else {}
        return {"session_id": self.session_id, "revision": self.revision, "policy": policy(c), **share}

    def poll(self, c, apply, *, is_blocked=None):
        path = self.directory / "change.json"
        missing = object()
        try:
            request = _read(path, missing)
        except (ValueError, UnicodeError):
            path.unlink(missing_ok=True)
            return
        if request is missing:
            return
        if not isinstance(request, dict) or request.get("session_id") != self.session_id:
            path.unlink(missing_ok=True)
            return
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch("[0-9a-f]{32}", request_id):
            path.unlink(missing_ok=True)
            return
        ok = False
        changes = request.get("changes")
        files_request = isinstance(changes, dict) and bool(FILE_SETTINGS & changes.keys())
        current_options = share_service.options if files_request else policy
        before = current_options(c)
        desired = before
        retire_home = request.get("retire_home")
        try:
            if type(request.get("revision")) is not int or request["revision"] != self.revision:
                raise Problem("Settings changed. Review the current selection and retry.")
            if retire_home is not None:
                _validate_retirement(retire_home, c, changes)
            if c.get("network_mode") == "bridge":
                raise Problem("File sharing, Home VPN, ad blocking and internet checks are disabled in transparent bridge mode.")
            if files_request:
                if self.files is None:
                    raise Problem("File sharing is unavailable in this session.")
                desired = share_service.desired_options(c, changes)
                message = self.files.configure(c, desired)
            else:
                desired = _desired(before, changes)
                message = apply(desired)
            if current_options(c) != desired:
                raise Problem("Some settings could not be applied. Check the active connection.")
            ok = True
            message = message or "Settings applied."
        except Problem as exc:
            message = str(exc)
        after = current_options(c)
        if not files_request and not ok and desired["vpn"] and not after["vpn"]:
            message = "Direct routing is still active. " + message
        if after != before:
            self.revision += 1
        if ok or after != before:
            try:
                if files_request:
                    # A port-only retry must preserve any separately saved folder, and
                    # retiring an active folder must preserve the saved port.
                    update = {k: v for k, v in after.items() if k in changes or v != before[k]}
                    save_preferences(self.config_path, update, only_if_home=retire_home)
                else:
                    save_preferences(self.config_path, after)
            except (OSError, Problem):
                ok = False
                message = "The active settings could not be saved. Check available storage."
        _write(
            self.directory / "change-result.json",
            {
                **self.status_fields(c),
                **({"vpn_state": "blocked"} if c.get("vpn") and is_blocked and is_blocked() else {}),
                "request_id": request_id,
                "ok": ok,
                "message": message,
            },
        )
        path.unlink(missing_ok=True)


def change(snapshot, *, retire_home=None, **changes):
    """Submit from a UI worker. A late command cannot target a later sharing session."""
    token = snapshot.get("session_id")
    revision = snapshot.get("revision")
    if snapshot.get("phase") != "Running" or not token or type(revision) is not int:
        raise Problem("Wait for the active connection, then reopen Settings.")
    if retire_home is not None:
        _validate_retirement(retire_home, snapshot, changes)
    if FILE_SETTINGS & changes.keys():
        share_service.desired_options(snapshot, changes)
    else:
        _desired(policy(snapshot.get("policy", {})), changes)
    request_id = secrets.token_hex(16)
    try:
        with _lock(RUN / "change-client.lock", wait=False):
            latest = _read(RUN / "status.json") or {}
            # The service reply can precede the next telemetry sample. The service
            # checks the exact revision again before touching the network.
            if (
                latest.get("phase") != "Running"
                or latest.get("session_id") != token
                or latest.get("revision", 0) > revision
            ):
                raise Problem("Connection settings changed. Reopen Settings and retry.")
            pending = RUN / "change.json"
            if pending.exists():
                raise Problem("A settings change is pending. Check Settings again shortly.")
            _write(
                pending,
                {
                    "request_id": request_id,
                    "session_id": token,
                    "revision": revision,
                    "changes": changes,
                    **({"retire_home": retire_home} if retire_home is not None else {}),
                },
            )
            deadline = time.monotonic() + 55
            while time.monotonic() < deadline:
                result = _read(RUN / "change-result.json") or {}
                if result.get("request_id") == request_id and result.get("session_id") == token:
                    if result.get("ok"):
                        return result
                    raise ChangeError(result)
                state = _read(RUN / "status.json") or {}
                if state.get("phase") != "Running" or state.get("session_id") != token:
                    raise Problem("The sharing session ended. Check the router status.")
                time.sleep(0.12)
    except (OSError, ValueError) as exc:
        raise Problem("Could not communicate with the running router.") from exc
    raise Problem("The service has not confirmed this change. Check Settings before retrying.")
