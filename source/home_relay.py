"""Join one CIFS-only loopback namespace to one interface-bound Tailscale peer."""

import array
import contextlib
import ctypes
import ipaddress
import os
import secrets
import select
import socket
import subprocess
import sys
import threading
import time

INTERFACE = "tailscale0"
HEARTBEAT = 35


def send_listener(channel_fd):
    # Only the mount helper enters this anonymous namespace. An old kernel
    # reconnect can never reach a later session, a host service or the uplink.
    if ctypes.CDLL(None, use_errno=True).unshare(0x40000000) != 0:  # CLONE_NEWNET
        raise OSError(ctypes.get_errno(), "Cannot isolate the Home PC mount")
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, timeout=3)
    with socket.socket() as listener, socket.socket(fileno=channel_fd) as channel:
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        ns = os.open("/proc/self/ns/net", os.O_RDONLY)
        try:
            rights = array.array("i", (listener.fileno(), ns))
            channel.sendmsg([b"1"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)])
        finally:
            os.close(ns)


def isolated_listener():
    parent, child = socket.socketpair()
    with parent, child:
        subprocess.run([sys.executable, "-I", "-B", os.path.abspath(__file__), str(child.fileno())],
                       check=True, timeout=6, pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        parent.settimeout(2)
        rights = array.array("i")
        data, ancillary, flags, _ = parent.recvmsg(1, socket.CMSG_SPACE(2 * rights.itemsize), socket.MSG_CMSG_CLOEXEC)
        for level, kind, buf in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                rights.frombytes(buf)
        if data != b"1" or flags & socket.MSG_CTRUNC or len(rights) != 2:
            for fd in rights:
                os.close(fd)
            raise OSError("Cannot isolate the Home PC connection")
        return socket.socket(fileno=rights[0]), rights[1]


class HomeRelay:
    def __init__(self, peer, index, verified):
        addr = ipaddress.IPv4Address(peer)
        if addr not in ipaddress.IPv4Network("100.64.0.0/10") or int(index) < 1:
            raise ValueError("Invalid Home PC endpoint")
        self.peer, self.index = str(addr), int(index)
        self.verified = verified
        self.mark = secrets.randbelow(65534) + 1   # leaves Tailscale's routing mark bits clear
        self.listener, self.netns_fd = isolated_listener()
        self.port = self.listener.getsockname()[1]
        self.listener.settimeout(0.4)
        self.deadline = time.monotonic() + HEARTBEAT
        self.stopped = threading.Event()
        self.thread = None
        self.slots = threading.BoundedSemaphore(4)
        self.lock = threading.Lock()
        self.channels = set()

    def start(self):
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def allowed(self):
        if self.stopped.is_set() or time.monotonic() >= self.deadline:
            return False
        try:
            return socket.if_nametoindex(INTERFACE) == self.index
        except OSError:
            return False

    def renew(self):
        if not self.allowed():
            raise OSError("Home VPN connection changed")
        self.deadline = time.monotonic() + HEARTBEAT

    def connect(self, out, timeout=2):
        if not self.allowed() or not self.verified():
            raise OSError("Home VPN connection changed")
        out.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, INTERFACE.encode() + b"\0")
        out.setsockopt(socket.SOL_SOCKET, socket.SO_MARK, self.mark)
        if not self.allowed():
            raise OSError("Home VPN interface changed")
        out.settimeout(timeout)
        out.connect((self.peer, 445))

    def probe(self):
        with socket.socket() as sock:
            self.connect(sock)

    def serve(self):
        while self.allowed():
            try:
                client, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            if self.slots.acquire(blocking=False):
                threading.Thread(target=self.stream, args=(client,), daemon=True).start()
            else:
                client.close()
        self.stopped.set()

    def stream(self, client):
        try:
            with client, socket.socket() as out:
                with self.lock:
                    if self.stopped.is_set():
                        return
                    self.channels.update((client, out))
                try:
                    self.connect(out, 4)
                    client.settimeout(4)
                    while self.allowed():
                        ready, _, _ = select.select([client, out], [], [], 0.5)
                        for source in ready:
                            data = source.recv(65536)
                            if not data:
                                return
                            if not self.allowed():
                                return
                            (out if source is client else client).sendall(data)
                finally:
                    with self.lock:
                        self.channels.difference_update((client, out))
        except (OSError, ValueError):
            pass  # CIFS receives the failed connection; no alternative destination.
        finally:
            self.slots.release()

    def disconnect(self):
        self.stopped.set()
        self.listener.close()
        with self.lock:
            for channel in self.channels:
                with contextlib.suppress(OSError):
                    channel.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.disconnect()
        if self.thread:
            self.thread.join(1)
        if self.netns_fd >= 0:
            os.close(self.netns_fd)
            self.netns_fd = -1


if __name__ == "__main__":
    send_listener(int(sys.argv[1]))
