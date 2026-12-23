"""Own the LAN listener and low-privilege browser worker for one router session."""

import errno
import ipaddress
import os
import select
import socket
import subprocess
import sys
import time
from contextlib import ExitStack, closing, suppress
from pathlib import Path

import home_relay
import home_storage
import share_storage
from core import BR, DEFAULT_SHARE_PORT, Problem, valid_share_port


def firewall_set(port=None):
    elements = f" elements = {{ {valid_share_port(port)} }};" if port is not None else ""
    return f"set file_ports {{ type inet_service;{elements} }}"


def input_rule(base):
    network = ipaddress.IPv4Network(base + ".0/24")
    return f'iifname "{BR}" ip saddr {network} ip daddr {network[1]} tcp dport @file_ports accept'


def options(c):
    return {"share_mode": c.get("share_mode", "off"), "share_folder": c.get("share_folder") or {},
            "share_port": c.get("share_port", DEFAULT_SHARE_PORT)}


def desired_options(c, changes):
    if not isinstance(changes, dict) or not changes or changes.keys() - {"share_mode", "share_folder", "share_port"}:
        raise Problem("Unknown file sharing setting.")
    desired = {**options(c), **changes}
    desired["share_port"] = valid_share_port(desired["share_port"])
    mode, folder = desired["share_mode"], desired["share_folder"]
    if mode not in ("off", "ro", "rw"):
        raise Problem("Choose Off, Read only or Upload & download.")
    if not (mode == "off" and folder == {}) and not share_storage.valid_selection(folder):
        raise Problem("Choose a folder to share first.")
    return desired


def launch_worker(listener, folder, mode, port):
    if folder.uid <= 0 or folder.gid <= 0:
        raise Problem("Choose storage owned by a normal Cardputer user.")
    ready, signal = os.pipe()
    try:
        try:
            child = subprocess.Popen(
                [sys.executable, "-I", "-B", str(Path(__file__).with_name("share_web.py")),
                 "--root-fd", str(folder.fd), "--listen-fd", str(listener.fileno()),
                 "--port", str(port),
                 "--ready-fd", str(signal), "--mode", mode, "--parent-pid", str(os.getpid())],
                pass_fds=(folder.fd, listener.fileno(), signal),
                user=folder.uid, group=folder.gid, extra_groups=[], umask=0o077,
                stdin=subprocess.DEVNULL, cwd="/",
            )
        finally:
            os.close(signal)
        try:
            ready_timeout = 12 if isinstance(folder, home_storage.HomeFolder) else 6
            if not select.select([ready], [], [], ready_timeout)[0] or os.read(ready, 1) != b"1":
                raise Problem("File server could not open this folder with the selected access.")
        except BaseException:
            stop_worker(child)
            raise
        return child
    finally:
        os.close(ready)


def stop_worker(worker):
    if worker.poll() is None:
        worker.terminate()
        try:
            worker.wait(timeout=4)
        except subprocess.TimeoutExpired:
            worker.kill()
            # An SMB operation waiting in the kernel can outlive SIGKILL.
            # The private namespace and socket gates keep this worker isolated.
            with suppress(subprocess.TimeoutExpired):
                worker.wait(timeout=1)


def is_home(selection):
    return isinstance(selection, dict) and str(selection.get("volume", "")).startswith("home:")


class HomeSource:
    def __init__(self, verify_peer, set_guard):
        self.verify_peer = verify_peer
        self.set_guard = set_guard
        self.resources = ExitStack()
        self.relay = self.identity = self.config = None
        self.next_probe = 0

    def open(self, c, selection, writable):
        import home_profiles

        if not c.get("vpn"):
            raise Problem("Turn on Home VPN before sharing a Home PC folder.")
        if not self.verify_peer:
            raise Problem("Home PC sharing is unavailable in this session.")
        key = selection["volume"]
        profile = self.resources.enter_context(home_profiles.lease(key))
        peer = profile["ip"]
        self.identity = self.verify_peer(c, peer)
        index, local_id, peer_id = self.identity
        home_profiles.pin_peer(key, local_id, peer_id)
        self.config = c
        expected = self.identity

        def verified():
            try:
                return self.verify_peer(c, peer) == expected
            except (Problem, OSError):
                return False

        self.relay = home_relay.HomeRelay(peer, index, verified)
        self.resources.callback(self.relay.close)
        self.resources.callback(self.set_guard, self.relay, False)
        self.set_guard(self.relay, True)
        self.relay.start()
        self.check()
        try:
            return home_storage.open_folder(selection, writable, profile, relay_port=self.relay.port,
                                            netns_fd=self.relay.netns_fd)
        except (OSError, subprocess.SubprocessError):
            raise Problem("The Cardputer could not prepare the Windows share mount.") from None

    def check(self):
        try:
            if self.verify_peer(self.config, self.relay.peer) != self.identity:
                raise Problem("The Tailscale peer or interface changed. Check Home VPN and retry.")
            self.relay.renew()
        except (OSError, subprocess.SubprocessError):
            raise Problem("Could not verify Home VPN. Check the exit node and retry.") from None
        if time.monotonic() >= self.next_probe:
            try:
                self.relay.probe()
            except OSError:
                raise Problem("Cannot reach the PC on SMB port 445 over Home VPN. "
                              "Check Windows sharing and its firewall rule.") from None
            self.next_probe = time.monotonic() + 12

    def disconnect(self):
        if self.relay is not None:
            self.relay.disconnect()

    def close(self):
        try:
            self.resources.close()
        finally:
            self.relay = self.identity = self.config = None
            self.next_probe = 0


class FileShare:
    def __init__(self, set_gate, verify_peer=None, home_guard=None):
        self.set_gate = set_gate
        self.home = HomeSource(verify_peer, home_guard)
        self.listener = self.folder = self.worker = None
        self.pending_listener = None
        self.published = False
        self.gateway = self.error = ""
        self.free = 0

    @property
    def published_port(self):
        return self.listener.getsockname()[1] if self.published else None

    def stop_serving(self):
        self.home.disconnect()
        if self.worker is not None:
            stop_worker(self.worker)
            self.worker = None
        try:
            if self.folder is not None:
                self.folder.close()
        finally:
            self.folder = None
            self.home.close()

    def close(self, *, teardown=False):
        # Keep the listener reserved until the matching firewall exception is
        # removed. Teardown deletes the complete session firewall instead.
        try:
            self.stop_serving()
        finally:
            if self.published and not teardown:
                self.set_gate(None)
            self.published = False
            if self.listener is not None:
                self.listener.close()
                self.listener = None
            if self.pending_listener is not None:
                self.pending_listener.close()
                self.pending_listener = None

    def open_listener(self, port):
        try:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, BR.encode() + b"\0")
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((str(ipaddress.IPv4Address(self.gateway)), port))
                listener.listen(8)
                return listener
            except BaseException:
                listener.close()
                raise
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise Problem(f"Private LAN port {port} on the Cardputer is in use. "
                              "Choose another Browser port in File sharing and apply.") from None
            raise Problem(f"Could not open the Cardputer file browser on private LAN port {port}.") from None

    def switch_port(self, c, desired, listener):
        port = desired["share_port"]
        # Prepare the new endpoint while the old worker can still serve. Only
        # a ready worker gets the private LAN gate. Keep the mounted folder.
        try:
            with ExitStack() as pending:
                pending.callback(listener.close)
                worker = launch_worker(listener, self.folder, desired["share_mode"], port)
                pending.callback(stop_worker, worker)
                if self.home.relay is not None:
                    try:
                        self.home.check()
                    except Problem as exc:
                        self.pause(str(exc))
                        raise
                try:
                    self.set_gate(port)
                except (Problem, OSError):
                    # An nft timeout may have switched the rule. Keep both
                    # sockets reserved if the gate cannot be verified closed.
                    try:
                        self.set_gate(self.published_port)
                    except (Problem, OSError):
                        pending.pop_all()
                        self.pending_listener = listener
                        stop_worker(worker)
                        self.pause("Could not restore the private file sharing firewall.")
                        raise Problem(self.error) from None
                    raise
                pending.pop_all()
        except (OSError, subprocess.SubprocessError):
            raise Problem("Could not move the file browser to the selected port.") from None
        old_worker, old_listener = self.worker, self.listener
        self.worker, self.listener = worker, listener
        c.update(desired)
        with closing(old_listener):
            stop_worker(old_worker)
        return "File browser port changed. Use the new address in Connection info."

    def configure(self, c, desired):
        if c.get("network_mode") == "bridge":
            raise Problem("File sharing is available in Private router mode.")
        previous = options(c)
        desired = desired_options(c, desired)
        if self.published:
            self.check()
        if self.published and desired == previous:
            return "File sharing is already active."
        replacing = self.published and desired["share_mode"] != "off" and desired["share_port"] != self.published_port
        if replacing:
            # A busy candidate must not interrupt a working share or change
            # its saved port, access mode or folder.
            candidate = self.open_listener(desired["share_port"])
            if desired == {**previous, "share_port": desired["share_port"]}:
                return self.switch_port(c, desired, candidate)
        else:
            candidate = None
        try:
            self.close()
        except BaseException:
            if candidate is not None:
                candidate.close()
            raise
        self.listener = candidate
        try:
            return self.start(c, desired)
        except Problem as exc:
            if replacing:
                try:
                    self.start(c, previous)
                except Problem as restore_error:
                    raise Problem(f"{exc} Previous share could not restart: {restore_error}") from None
                raise Problem(f"{exc} Previous file share restored.") from None
            raise

    def start(self, c, desired):
        self.error = ""
        c.update(desired)
        mode = desired["share_mode"]
        if mode == "off":
            return "File sharing stopped."
        remote = is_home(desired["share_folder"])
        detail = ("Could not set up the Home VPN file connection on the Cardputer." if remote
                  else "Could not open the selected drive. Check the folder and its permissions.")
        try:
            if remote:
                self.folder = self.home.open(c, desired["share_folder"], mode == "rw")
                # The SMB mount can consume most of one relay heartbeat. Verify
                # the peer and renew it before the browser checks remote access.
                self.home.check()
            else:
                self.folder = share_storage.open_folder(desired["share_folder"], writable=mode == "rw")
            self.free = self.folder.free_bytes()
            port = desired["share_port"]
            if self.listener is None:
                self.listener = self.open_listener(port)
            detail = "Could not start the Cardputer file browser. Check access to the selected folder."
            self.worker = launch_worker(self.listener, self.folder, mode, port)
            if remote:
                self.home.check()
            # Also close on an ambiguous nft timeout. The socket stays reserved
            # while the gate is open, including when the child exits unexpectedly.
            self.published = True
            detail = "Could not open the Cardputer firewall for the private LAN file browser."
            self.set_gate(port)
        except (Problem, OSError, ValueError, subprocess.SubprocessError) as exc:
            self.error = str(exc) if isinstance(exc, Problem) else detail
            self.close()
            raise Problem(self.error) from None
        return "File sharing started."

    def check(self):
        if self.worker is None:
            return
        try:
            if self.home.relay is not None:
                self.home.check()
            if self.worker.poll() is not None:
                raise Problem("The file server stopped. Select the access mode again to retry.")
            if not self.folder.valid():
                raise Problem("Storage disconnected or folder changed. Reconnect it and retry.")
            self.free = self.folder.free_bytes()
        except (Problem, OSError) as exc:
            self.pause(str(exc) if isinstance(exc, Problem) else "Storage unavailable. Reconnect it and retry.")

    def pause(self, reason):
        self.error = reason
        try:
            self.close()
        except (Problem, OSError):
            self.error = reason + " Check the storage cleanup before retrying."

    def status(self, c):
        state = "active" if self.worker is not None and self.published else "unavailable" if self.error else "off"
        info = {**options(c), "share_state": state, "share_error": self.error, "share_url": ""}
        if state == "active":
            address, port = self.listener.getsockname()
            info.update(share_port=port, share_url=f"http://{address}:{port}/", share_label=self.folder.label)
            if self.free is not None:
                info["share_free"] = self.free
        return info
