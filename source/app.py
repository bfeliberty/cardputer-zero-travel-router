#!/usr/bin/python3
"""Travel Router for APPLaunch. The service owns network state, not the display."""

import os
import queue
import re
import secrets
import signal
import sys
import threading
import time
from pathlib import Path

import home_profiles
import live_control
import network_return
import share_ui
from board import (
    KEY_BACKSPACE, KEY_DELETE, KEY_END, KEY_HOME, KEY_LEFT, KEY_RIGHT,
    KEY_TAB, LONG_PRESS_S, Framebuffer, Keyboard, find_fb,
)
from core import (
    BR,
    DEFAULT_SHARE_PORT,
    HOME,
    RUN,
    SYS,
    UNIT,
    VAP,
    VERSION,
    Problem,
    bridge_roles,
    choice,
    cmd,
    exit_nodes,
    get,
    link,
    probe,
    radio_label,
    save,
    scan,
    valid_exit_node,
    valid_key,
    valid_name,
    validate,
)
from screen import (
    BG,
    BLUE,
    MINT,
    MUTED,
    PURPLE,
    SCHEMES,
    YELLOW,
    Screen,
    font,
    scheme_name,
)
from style_ui import exit_footer

CONFIG = HOME / "hotspot.json"
STATUS = RUN / "status.json"
BACK = [(7, "F / X", "Scroll"), (244, "Esc", "Back")]
BUSY = ("Running", "Starting", "Stopping")
EXIT_CHOICES = {
    "sharing": (("stop", "Stop, restore & exit"), ("leave", "Leave sharing running"), ("back", "Return to app")),
    "idle": (("leave", "Exit to launcher"), ("back", "Return to app")),
    "recovery": (("retry", "Retry restore & exit"), ("leave", "Exit and retry later"), ("back", "Return to app")),
}
RADIO_STYLES = {"friendly": "Friendly", "compact": "Compact", "linux": "Linux names"}
MODE_NAMES = {"router": "Private router", "bridge": "Bridge to Ethernet network"}
BRIDGE_DISABLED = ("vpn", "ad_block", "check", "file_sharing")


MAIN_PAGES = ("home", "map", "devices")
SECTIONS = ("input", "output", "options")
ACTIVE_SECTIONS = ("connection", "settings", "devices")
SETTINGS_PAGES = (*SECTIONS, "setup", "connection", "settings")
SECTION_NAV = [(7, "F/X", "Move"), (76, "Z/C", "Change"), (165, "Enter", "Select"), (251, "Esc", "Back")]


def fresh():
    return "".join(
        secrets.choice("abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(14)
    )


def private(c):
    return {k: c[k] for k in ("ssid", "key", "check", "band")} | {
        "network_mode": c.get("network_mode", "router"),
        "vpn": c.get("vpn", False),
        "exit_node": c.get("exit_node", ""),
        "theme": scheme_name(c.get("theme")),
        "wifi_labels": c.get("wifi_labels", "friendly"),
        "ad_block": c.get("ad_block", False),
        "share_mode": c.get("share_mode", "off"),
        "share_folder": c.get("share_folder", {}),
        "share_port": c.get("share_port", DEFAULT_SHARE_PORT),
    }


def load_config():
    cfg = get(CONFIG)
    if not cfg:
        cfg = {
            "ssid": "BFCZ-" + secrets.token_hex(2).upper(),
            "key": fresh(),
            "band": "2.4",
            "check": True,
            "ad_block": False,
        }
        live_control.save_preferences(CONFIG, cfg)
    return {"network_mode": "router", "vpn": False, "exit_node": "", "share_mode": "off",
            "share_folder": {}, "share_port": DEFAULT_SHARE_PORT, **cfg}


def session_config(c):
    request = c.copy()
    if request.get("network_mode") == "bridge":
        request.update(vpn=False, exit_node="", ad_block=False, check=False, share_mode="off", share_folder={})
    return request


def set_bridge_ports(c, devices):
    c.update(bridge_roles(devices, c))
    c.update(join="current", network="", password="", hidden=False, uplink_band="")


def status():
    s = get(STATUS, {"phase": "Idle"})
    max_age = 125 if s["phase"] == "Stopping" else 85
    if s["phase"] in BUSY and time.time() - s.get("time", 0) > max_age:
        return {
            "phase": "Error",
            "message": "Service stale. Stop with sudo systemctl stop travelrouter, then reopen.",
        }
    return s


def hardware(c):
    d = probe()
    pref = choice(d)
    if c and c.get("network_mode") == "bridge":
        pref.update(c)
        set_bridge_ports(pref, d)
    elif c and c.get("wan") in d:
        pref.update(c)
        for n in ("wire", "ap"):
            if pref[n] not in d:
                pref[n] = ""
    elif c and c.get("wan"):
        # Keep a deliberately unused output off even if its previous WAN vanished.
        for field in ("ap", "wire"):
            if not c.get(field):
                pref[field] = ""
    n = pref["wan"]
    return d, pref, link(n, d[n]["wifi"]) if n else {}


def network_pending(s):
    return (s["phase"] == "Restore pending" or s.get("network_pending") is True
            or (RUN / "network-return.json").exists()
            or (s["phase"] not in BUSY and (RUN / "restore.json").exists()))


def service_owns_network(s):
    return s["phase"] in BUSY or network_pending(s)


def may_keep_current(s):
    return (s["phase"] not in BUSY and (RUN / "network-return.json").is_file()
            and not any(path.exists() for path in (
                RUN / "restore.json", HOME / "vpn-restore.json", SYS / BR, SYS / VAP,
            )))


def opening_state():
    current = status()
    opening = None
    if service_owns_network(current):
        d, c, idle = {}, choice({}), {}
    else:
        d, c, idle = hardware(None)
        current = status()
        if not service_owns_network(current):
            try:
                opening = network_return.capture(d)
            except Problem:
                # Allow browsing. A start will retry the read before changing the network.
                pass
            current = status()
        if service_owns_network(current):
            d, c, idle, opening = {}, choice({}), {}, None
    c.update(load_config())
    if c.get("network_mode") == "bridge" and not service_owns_network(current):
        set_bridge_ports(c, d)
        if c["wan"] != idle.get("name"):
            idle = link(c["wan"], False) if c["wan"] else {}
    if c["ap"] and not d[c["ap"]]["dual"]:
        c["band"] = "2.4"
    return d, c, idle, current, opening


class StartPending(Problem):
    """systemd may have accepted Start, but its result is still unknown."""


def run(c):
    before = status()
    if service_owns_network(before):
        raise Problem("Sharing or network recovery is active. Check the router status.")
    request = RUN / "request.json"
    save(request, c)
    try:
        cmd("systemctl", "start", UNIT, timeout=12)
    except Problem as exc:
        if not request.exists():
            raise StartPending("Service start is unconfirmed. Check the router status.") from exc
        request.unlink(missing_ok=True)
        raise
    for _ in range(30):
        if not request.exists() and status() != before:
            return
        time.sleep(0.12)
    raise StartPending("Start still pending. Check the service before retrying.")


class App:
    def __init__(self, d, c, idle, s, opening_network=None):
        self.d, self.c, self.idle, self.s = d, c, idle, s
        self.router_ports = None
        self.opening_network = opening_network
        self.exit_after_restore = False
        self.restore_detail = ""
        self.restore_unconfirmed = False
        self.waiting_restore = False
        self.close_requested = False
        self.start_status = None
        self.need_inventory = not d and service_owns_network(s)
        self.c["theme"] = scheme_name(c.get("theme"))
        style = c.get("wifi_labels")
        self.c["wifi_labels"] = style if isinstance(style, str) and style in RADIO_STYLES else "friendly"
        self.pos = 0
        self.page = "home"
        self.last_output = {field: c.get(field, "") for field in ("ap", "wire")}
        self.stack = []
        self.quit = False
        self.escape_since = None
        self.escape_page = None
        self.escape_stamp = None
        self.exit_wait_release = False
        self.exit_mode = "idle"
        self.exit_session = None
        self.exit_frame_ready = False
        self.q = queue.Queue()
        self.dirty = True
        self.found = []
        self.nodes = []
        self.staged_exit = ""
        self.client = {}
        self.seen_error = 0
        self.op = None
        self.scan_cancel = None
        self.discovery_lock = threading.Lock()
        self.sharing = share_ui.FileSharing(self)
        self.prior_telemetry = None
        self.edit_time = 0
        self.mask_only = False
        self.hardware_time = time.monotonic()
        self.adopt_status(s)

    def adopt_status(self, latest):
        previous = self.s
        if self.prior_telemetry == latest:
            return
        if (latest.get("phase") == "Running" and latest.get("session_id") == previous.get("session_id")
                and latest.get("revision", 0) < previous.get("revision", 0)):
            return
        self.prior_telemetry = None
        self.s = latest
        if latest != self.start_status:
            self.start_status = None
        if latest.get("phase") == "Running" and latest.get("network_mode") != "bridge":
            policy = latest.get("policy") or {}
            self.c.update({k: policy[k] for k in ("vpn", "exit_node", "ad_block", "check") if k in policy})
            self.c.update({k: latest[k] for k in ("share_mode", "share_folder", "share_port") if k in latest})
        if latest.get("session_id") != previous.get("session_id") or latest.get("phase") != "Running":
            self.staged_exit = ""

    def active_policy(self, key, default=False):
        return self.s.get("policy", {}).get(key, self.s.get(key, default))

    @property
    def live(self):
        return self.s["phase"] in BUSY

    @property
    def bridge_mode(self):
        source = self.s if self.live else self.c
        return source.get("network_mode", "router") == "bridge"

    def iface(self, iface, *, session=None):
        if session is None:
            session = self.live
        devices = {**self.d, **self.s.get("radios", {})} if session else self.d
        source = self.s.get("source") if iface == VAP and session else None
        return radio_label(devices, iface, self.c["wifi_labels"], source)

    def adapter_name(self, iface):
        if not iface:
            return "Off"
        if iface not in self.d:
            return self.iface(iface) + " missing"
        if self.d[iface]["wifi"]:
            return self.iface(iface)
        return self.d[iface]["kind"] + " / " + iface

    def status_message(self, message, *, session=None):
        if self.c["wifi_labels"] == "linux":
            return message
        candidates = set(self.d) | set(self.s.get("radios", {})) | {VAP}
        labels = {n: self.iface(n, session=session) for n in candidates}
        changed = sorted((n for n in labels if n != labels[n]), key=len, reverse=True)
        if not changed:
            return message
        interfaces = "|".join(re.escape(n) for n in changed)
        # Keep longer identifiers intact, including dotted interface names.
        pattern = r"(?<![\w.-])(?:" + interfaces + r")(?![\w-]|\.[\w-])"
        return re.sub(pattern, lambda match: labels[match.group()], message)

    def goto(self, page, pos=0):
        self.page, self.pos = page, pos
        self.dirty = True

    def push(self, page):
        self.stack.append((self.page, self.pos))
        self.goto(page)

    def root(self, page="home", pos=0):
        self.sharing.homes.clear_draft()
        if self.page == "edit":
            self.value = ""
            self.show = False
        self.stack = []
        self.goto(page, pos)

    def back(self):
        if self.page == "home_share_edit":
            self.sharing.homes.clear_draft()
        if self.page == "share_folders":
            self.sharing.leaving_directory()
        if self.page == "edit":
            self.value = ""
            self.show = False
        if self.page == "restore":
            self.exit_after_restore = False
        if self.stack:
            self.goto(*self.stack.pop())
        else:
            self.root()

    def note(self, title, body):
        self.title, self.body = title, body
        self.push("notice")

    def confirm(self, title, body, accept, callback):
        self.title, self.body, self.accept, self.callback = title, body, accept, callback
        self.push("confirm")

    def edit(self, title, hint, limit, callback, value="", secret=False, *, mask_only=False, digits_only=False):
        self.title, self.hint, self.limit, self.callback = title, hint, limit, callback
        self.value, self.secret, self.show = value, secret, False
        self.caret = len(value)
        self.mask_only = mask_only
        self.digits_only = digits_only
        self.edit_time = time.monotonic()
        self.push("edit")

    def task(self, text, fn, callback):
        self.title, self.body = "Travel Router", text
        self.push("busy")
        self.op = callback
        results = self.q = queue.Queue()

        def worker():
            try:
                result = fn()
            except Problem as ex:
                result = ex
            except Exception as ex:  # noqa: BLE001 - all worker failures must return a redacted UI result
                result = Problem("Operation failed (" + type(ex).__name__ + ").")
            results.put(result)

        threading.Thread(target=worker, daemon=True).start()

    def tick(self):
        if self.page == "exit_options":
            self.close_requested = False
            self.sync_exit(status())
            return
        if self.close_requested and not self.waiting_restore and (self.page != "busy" or self.scan_cancel is not None):
            self.close_requested = False
            if self.scan_cancel is not None:
                self.scan_cancel.set()
                self.scan_cancel = self.op = None
                self.root()
            self.open_exit()
            return
        if self.page == "busy":
            if self.scan_cancel is not None:
                current = status()
                if current["phase"] in BUSY:
                    self.scan_cancel.set()
                    self.scan_cancel = self.op = None
                    self.adopt_status(current)
                    self.root()
                    return
            try:
                result = self.q.get_nowait()
            except queue.Empty:
                return
            callback, self.op = self.op, None
            self.scan_cancel = None
            self.back()
            if isinstance(result, Problem):
                self.note("Could not complete", self.status_message(str(result)))
            else:
                callback(result)
            return
        if self.page in ("qr", "key", "edit") and time.monotonic() - self.edit_time > 90:
            self.root()
        s = status()
        if self.waiting_restore:
            self.adopt_status(s)
            if s["phase"] != "Stopping":
                self.finish_restore(s)
            return
        if self.restore_unconfirmed and s.get("restore_complete") is True and not service_owns_network(s):
            self.finish_restore(s)
            return
        if self.restore_unconfirmed and s.get("baseline_released") is True and not service_owns_network(s):
            self.accept_current(s)
            return
        if s != self.s:
            was, session_id = self.s["phase"], self.s.get("session_id")
            self.adopt_status(s)
            s = self.s
            if (
                s["phase"] in ("Starting", "Stopping")
                or was in ("Starting", "Stopping")
                or (s["phase"] == "Running" and (was != "Running" or s.get("session_id") != session_id))
                or (was == "Running" and not self.live)
            ):
                self.root()
            self.dirty = True
        pending = not self.live and network_pending(s)
        if (s["phase"] == "Error" or pending) and self.seen_error != s.get("time", 1):
            self.seen_error = s.get("time", 1)
            self.root()
            if pending:
                self.show_restore(s)
            else:
                self.note(
                    "Router stopped",
                    self.status_message(s.get("message", "Check the network."), session=True),
                )
        if self.need_inventory and self.page == "home" and not self.restore_unconfirmed and not service_owns_network(s):
            self.need_inventory = False
            self.refresh(replan=True)
            return
        if (
            not self.live
            and self.page in ("home", "map")
            and self.escape_since is None
            and time.monotonic() - self.hardware_time > 8
        ):
            self.hardware_time = time.monotonic()
            w = self.c["wan"]
            self.idle = link(w, self.d[w]["wifi"]) if w in self.d else {}
            self.dirty = True

    def settings_rows(self):
        c, d, s = self.c, self.d, self.s
        w, h, e = c["wan"], c["ap"], c["wire"]
        labels = ("Wi-Fi labels", RADIO_STYLES[c["wifi_labels"]])
        mode = ("Network mode", MODE_NAMES["bridge" if self.bridge_mode else "router"], BLUE)
        filtering = self.active_policy("ad_block") if self.live else c.get("ad_block") is True
        ad_block = ("Ad blocking", "On" if filtering else "Off", MINT if filtering else MUTED)
        file_sharing = ("File sharing", share_ui.MODES.get((s if self.live else c).get("share_mode"), "Off"), BLUE)
        if self.live:
            return {
                "network_mode": mode,
                "review": ("Stop and restore", "Stop", YELLOW),
                "wan_details": ("Internet", "Details", BLUE),
                "devices": ("My devices", "View"),
                "qr": ("Private Wi-Fi", "QR code" if s.get("ap") else "Off"),
                "adapters": ("Adapter details", "View", PURPLE),
                "vpn": ("Home VPN", self.vpn_status(), PURPLE if self.active_policy("vpn") else MUTED),
                "theme": ("Color scheme", c["theme"]),
                "about": ("About", "Version and credits"),
                "wifi_labels": labels,
                "ad_block": ad_block,
                "check": ("Internet checks", "On" if self.active_policy("check", True) else "Off", YELLOW),
                "file_sharing": file_sharing,
            }
        wifi = d.get(w, {}).get("wifi")
        return {
            "network_mode": mode,
            "wan": ("Internet input", self.adapter_name(w), BLUE),
            "network": ("Network", (c["network"] or "Current / scan") if wifi else "Auto / DHCP", BLUE),
            "ap": ("Hotspot", self.adapter_name(h)),
            "ssid": ("Wi-Fi name", c["ssid"]),
            "key": ("Wi-Fi password", "Edit or show"),
            "band": ("Hotspot band", "Same channel" if h and h == w else c["band"] + " GHz"),
            "wire": ("Wired output", self.adapter_name(e), PURPLE),
            "check": ("Internet checks", "On" if c["check"] else "Off", YELLOW),
            "adapters": ("Adapter details", "View", BLUE),
            "refresh": ("Refresh hardware", "Rescan", BLUE),
            "vpn": (
                "Home VPN",
                (c.get("exit_node") or "Choose exit node") if c.get("vpn") else "Off",
                PURPLE,
            ),
            "review": ("Start sharing", "Review"),
            "theme": ("Color scheme", c["theme"]),
            "about": ("About", "Version and credits"),
            "wifi_labels": labels,
            "ad_block": ad_block,
            "file_sharing": file_sharing,
        }

    def section_rows(self):
        """Return action, displayed row and reason for unavailable controls."""
        rows = self.settings_rows()
        c, s = self.c, self.s
        if self.page == "input":
            if self.live:
                network = (
                    (s.get("waninfo", {}).get("ssid") or "Not joined")
                    if s.get("wifi")
                    else "Bridged Ethernet" if self.bridge_mode else "Ethernet / DHCP"
                )
                return [
                    ("wan_details", ("Internet input", self.iface(s.get("wan")) or "Off", BLUE), ""),
                    ("status", ("Network", network, BLUE), ""),
                    ("portal", ("Portal help", "View", BLUE), ""),
                ]
            actions = ("wan", "network", "refresh")
        elif self.page == "output":
            if self.live:
                ethernet_reason = ""
                if (
                    not s.get("wire")
                    and s.get("wifi") is False
                    and not any(not v["wifi"] and n != s.get("wan") for n, v in self.d.items())
                ):
                    ethernet_reason = "Used for internet"
                return [
                    ("lan", ("Wi-Fi hotspot", self.iface(s.get("ap")) or "Off", MINT), ""),
                    (
                        "lan",
                        (
                            "Ethernet output",
                            ethernet_reason or s.get("wire") or "Off",
                            MUTED if ethernet_reason else PURPLE,
                        ),
                        ethernet_reason,
                    ),
                    ("devices", ("My devices", "View", MINT), ""),
                    ("qr", rows["qr"], "" if s.get("ap") else "Hotspot off"),
                ]
            result = []
            choices = {}
            for field, label, color in (
                ("ap", "Wi-Fi hotspot", MINT),
                ("wire", "Ethernet output", PURPLE),
            ):
                choices[field] = self.adapters(field)[1:]
                reason = self.output_reason(field, choices[field])
                enabled = bool(c[field] and c[field] in choices[field])
                value = ("On / " + self.iface(c[field])) if enabled else "Off"
                result.append(
                    (field + "_toggle", (label, reason or value, MUTED if reason else color),
                     reason or ("Required for bridge" if field == "ap" and self.bridge_mode else ""))
                )
            for field, label in (("ap", "Wi-Fi adapter"), ("wire", "Ethernet adapter")):
                if len(choices[field]) > 1:
                    reason = "" if c[field] else "Output off"
                    result.append(
                        (field + "_select", (label, reason or self.iface(c[field]), BLUE), reason)
                    )
            result.extend((action, rows[action], "") for action in ("ssid", "key", "band"))
            return result
        elif self.page == "options":
            if self.live:
                actions = ("network_mode", "qr", "vpn", "ad_block", "file_sharing", "all")
            else:
                actions = ("network_mode", "check", "vpn", "ad_block", "file_sharing", "all")
        elif self.page == "connection":
            result = []
            if s.get("ap"):
                result.extend([
                    ("qr", ("Join Wi-Fi", "Show QR code", MINT), ""),
                    ("status", ("Wi-Fi name" if self.bridge_mode else "Private Wi-Fi name", s.get("ssid") or "Unavailable", MINT), ""),
                    ("status", ("Hotspot radio", self.iface(s.get("ap")), MINT), ""),
                ])
            if self.bridge_mode:
                result.extend([
                    ("status", ("Network mode", "Transparent bridge", BLUE), ""),
                    ("status", ("Client addresses", "Upstream network", BLUE), ""),
                ])
            else:
                access = share_ui.MODES.get(s.get("share_mode"), "Off")
                result.append(("share_info", ("File share", "Open" if share_ui.active_url(s) else
                               ("Details" if s.get("share_error") else access), BLUE), ""))
                result.extend([
                    ("status", ("Router IP", s.get("gateway") or "Waiting", BLUE), ""),
                    ("status", ("Private Ethernet", s.get("wire") or "Off", PURPLE), ""),
                ])
            if s.get("wire"):
                result.append(("status", ("Cable", "Linked" if s.get("cable") else "Unplugged", PURPLE), ""))
            result.extend([
                ("wan_details", ("Internet details", self.iface(s.get("wan")) or "View", BLUE), ""),
                ("portal", ("Portal help", "View", BLUE), ""),
            ])
            return result
        elif self.page == "settings":
            actions = ("vpn", "ad_block", "check", "file_sharing")
        else:
            actions = tuple(rows)
        rows["all"] = ("All settings", "Open", BLUE)
        result = []
        for action in actions:
            row = rows[action]
            reason = ""
            if action in BRIDGE_DISABLED and self.bridge_mode:
                row = (row[0], "Off in bridge mode", MUTED)
                reason = "Off in bridge mode"
            elif action == "network_mode" and self.live:
                reason = "Stop sharing to change"
            elif action == "network" and self.bridge_mode:
                row = ("Network", "Upstream Ethernet", BLUE)
                reason = "Ethernet input only"
            elif action == "qr" and self.live and not s.get("ap"):
                reason = "Hotspot off"
            result.append((action, row, reason))
        if not self.live and self.page == "setup":
            for field in ("ap", "wire"):
                i = actions.index(field)
                reason = self.output_reason(field, self.adapters(field)[1:])
                if reason:
                    result[i] = (field, (rows[field][0], reason, MUTED), reason)
        return result

    def disabled_reason(self, index):
        if self.page in share_ui.PAGES:
            return self.sharing.disabled_reason(self.page, index)
        if self.page == "pick":
            return "Used for internet" if self.options[index] in self.blocked_options else ""
        if self.page not in SETTINGS_PAGES:
            return ""
        return self.section_rows()[index][2]

    def menu(self):
        c, d, s = self.c, self.d, self.s
        w = c["wan"]
        if self.page in share_ui.PAGES:
            return self.sharing.menu(self.page)
        if self.page == "exit_options":
            footer = [(7, "F/X or arrows", "Choose"), (184, "Enter", "Confirm")]
            if self.exit_wait_release:
                footer = [(7, "Release Esc", "to choose")]
            return "Exit Travel Router?", [(label, "") for _, label in EXIT_CHOICES[self.exit_mode]], footer
        if self.page == "restore":
            rows = [
                ("Retry connection", "Restore", MINT),
                ("Details", "View", BLUE),
                ("Exit without restoring", "Leave app", YELLOW),
            ]
            if may_keep_current(s):
                rows.append(("Use current network", "New trip", BLUE))
            return "Restore previous network", rows, [(7, "F/X", "Move"), (110, "Enter", "Select"), (248, "Esc", "Back")]
        if self.page in SETTINGS_PAGES:
            title = {"input": "Input", "output": "Output", "options": "Connection options", "setup": "All settings",
                     "connection": "Connection info", "settings": "Settings"}[self.page]
            footer = ([(7, "F/X", "Move"), (118, "Enter", "Select"), (248, "Esc", "Back")]
                      if self.page == "connection" else SECTION_NAV)
            return title, [row for action, row, reason in self.section_rows()], footer
        if self.page == "vpn":
            if self.live:
                node = self.staged_exit or self.active_policy("exit_node", "")
                rows = [
                    ("Client internet", self.vpn_status() if self.active_policy("vpn") else "Direct uplink", PURPLE),
                    ("Choose exit node", node or "Find home PC", BLUE),
                    ("Enter node IPv4", "Type address", BLUE),
                    ("Tailscale setup", "Help", MUTED),
                ]
                if self.staged_exit:
                    rows.append(("Use selected node", self.staged_exit, MINT))
                rows.append(("Connection details", "Read", BLUE))
                return "Home VPN", rows, SECTION_NAV
            return (
                "Home VPN",
                [
                    ("Client internet", "Home VPN" if c.get("vpn") else "Direct uplink", PURPLE),
                    ("Choose exit node", c.get("exit_node") or "Find home PC", BLUE),
                    ("Enter node IPv4", "Type address", BLUE),
                    ("Tailscale setup", "Help", MUTED),
                ],
                [(7, "F / X", "Move"), (116, "Enter", "Select"), (247, "Esc", "Back")],
            )
        if self.page == "nodes":
            return (
                "Choose home exit node",
                [
                    (host, address if online else address + " (off)", BLUE if online else MUTED)
                    for host, address, online in self.nodes
                ],
                BACK,
            )
        if self.page == "network":
            return (
                "Wi-Fi input",
                [
                    ("Keep current connection", self.iface(w)),
                    ("Scan & join", "Search", BLUE),
                    ("Hidden network", "WPA2"),
                    ("Hidden network", "Open", YELLOW),
                ],
                BACK,
            )
        if self.page == "pick":
            return (
                self.pick_title,
                [
                    (
                        self.adapter_name(n),
                        (
                            "Used for internet"
                            if n in self.blocked_options else "Same radio"
                            if n and n == w and self.field == "ap"
                            else d[n]["driver"]
                            if n
                            else "Disabled"
                        ),
                        MUTED if n in self.blocked_options else YELLOW if n == w and self.field == "ap" else MINT,
                    )
                    for n in self.options
                ],
                BACK,
            )
        if self.page == "scan":
            return (
                "Join Wi-Fi",
                [
                    (
                        r["network"],
                        r["band"]
                        + "G  "
                        + (
                            "Open"
                            if r["join"] == "open"
                            else "Other"
                            if r["join"] == "unsupported"
                            else "WPA3"
                            if r["join"] == "sae"
                            else "WPA2"
                        )
                        + "  "
                        + str(r["signal"])
                        + "%",
                        YELLOW if r["join"] == "open" else BLUE,
                    )
                    for r in self.found
                ],
                [
                    (6, "F / X", "Move"),
                    (96, "Enter", "Choose"),
                    (198, "S", "Scan"),
                    (261, "Esc", "Back"),
                ],
            )
        if self.page == "keys":
            return (
                "Hotspot password",
                [
                    ("Show QR & password", "View"),
                    ("Set new password", "Type", BLUE),
                    ("Generate random key", "14 chars", PURPLE),
                ],
                BACK,
            )
        if self.page == "adapters":
            items = []
            for n, v in d.items():
                items.append((self.adapter_name(n), v["driver"], BLUE))
                if v["wifi"]:
                    items.append(("Linux interface", n, MUTED))
                items.append(("Hardware address", v["mac"], MUTED))
                if v["wifi"]:
                    items.extend(
                        [
                            ("Bands", "2.4 + 5 GHz" if v["dual"] else "2.4 GHz"),
                            ("Access point", "Yes" if v["ap"] else "No"),
                            ("Client + AP", "Experimental" if v["both"] else "Not advertised", YELLOW),
                        ]
                    )
                else:
                    items.append(("Cable", "Linked" if v["carrier"] else "Unplugged"))
            if self.live and not d:
                # Reopening a sharing session uses its snapshot without probing the radios.
                roles = {}
                for name, role in ((s.get("wan"), "Input"), (s.get("source") or s.get("ap"), "Hotspot"),
                                   (s.get("wire"), "Ethernet output")):
                    if name:
                        roles.setdefault(name, []).append(role)
                for name in dict.fromkeys([*s.get("radios", {}), *roles]):
                    items.append((self.iface(name), " + ".join(roles.get(name, ["Available at start"])), BLUE))
                    items.append(("Linux interface", name, MUTED))
            return "Adapters", items or [("No adapters", "Host mode?", YELLOW)], BACK
        if self.page == "detail":
            r = self.client
            return (
                "Device details",
                [
                    ("Name", r["name"] or "Not provided"),
                    ("Interface", self.iface(r["port"])),
                    ("Address", r["ip"] or ("Not observed" if self.bridge_mode else "Waiting")),
                    ("MAC", r["mac"], BLUE),
                    ("Evidence", r["status"], YELLOW),
                    ("Signal", r["signal"] + " dBm" if r["signal"] else "â€”"),
                    ("TX link", r["rate"] + " Mb/s" if r["rate"] else "â€”"),
                    ("Associated", r["age"] + " s" if r["age"] else "â€”"),
                ],
                BACK,
            )
        if self.page == "wan":
            u = s.get("waninfo", self.idle)
            rate = s.get("speed", [0, 0])
            if self.bridge_mode:
                cable = s.get("cable", u.get("carrier")) if self.live else self.d.get(w, {}).get("carrier")
                return "Ethernet bridge", [
                    ("Input", self.iface(s.get("wan", w)) or "No Ethernet"),
                    ("Cable", "Unknown" if cable is None else "Linked" if cable else "Unplugged"),
                    ("Clients use", "Upstream gateway"),
                    ("Home VPN", "Disabled", MUTED),
                    ("Ad blocking", "Disabled", MUTED),
                    ("Download / upload", f"{rate[0]} / {rate[1]} Mbps"),
                ], BACK
            items = [
                ("Internet", self.status_message(s.get("message", "")) if self.live else "Router off", BLUE),
                ("Input", self.iface(s.get("wan", w))),
                (
                    "Network",
                    u.get("ssid")
                    or ("Not joined" if (s.get("wifi") if self.live else d.get(w, {}).get("wifi")) else "Ethernet"),
                ),
                ("IPv4", u.get("ip") or "â€”"),
                ("Gateway", s.get("upstream") or "â€”"),
                ("Download / upload", f"{rate[0]} / {rate[1]} Mbps"),
                ("Signal", u.get("signal") + " dBm" if u.get("signal") else "â€”"),
                ("Channel", str(u.get("channel") or "â€”")),
                ("BSSID", u.get("bssid") or "â€”"),
                ("Link rate", str(u.get("rate") or "â€”") + " Mb/s"),
                ("Session", str(s.get("uptime", 0) // 60) + " min"),
            ]
            if self.live:
                items.insert(1, ("Home VPN", self.vpn_status(), PURPLE if self.active_policy("vpn") else MUTED))
            return (
                "Internet details",
                items,
                [(7, "F / X", "Scroll"), (102, "P", "Portal help"), (250, "Esc", "Back")],
            )
        if self.bridge_mode:
            return "Bridged network", [
                ("Wi-Fi", s.get("ssid") or c["ssid"]),
                ("AP interface", self.iface(s.get("ap", c["ap"])) or "Off"),
                ("Ethernet input", self.iface(s.get("wan", w)) or "Off", PURPLE),
                ("Client addresses", "Upstream network"),
                ("Home VPN", "Disabled", MUTED),
                ("Ad blocking", "Disabled", MUTED),
            ], BACK
        return (
            "Private network",
            [
                ("Router IP", s.get("gateway") or "Assigned at start"),
                ("Wi-Fi", s.get("ssid") or "Off"),
                ("AP interface", self.iface(s.get("ap")) or "Off"),
                ("Wired port", s.get("wire") or "Off", PURPLE),
                ("Cable", "Linked" if s.get("cable") else "No link"),
                ("Addressing", "IPv4 DHCP / NAT"),
            ],
            BACK,
        )

    def refresh(self, *, replan=False, automatic=False):
        if service_owns_network(self.s):
            return
        cancel = threading.Event() if automatic else None
        self.scan_cancel = cancel

        def done(v):
            self.scan_cancel = None
            latest = status()
            if latest["phase"] in BUSY:
                self.adopt_status(latest)
                self.root()
                return
            self.d, pref, self.idle = v
            prefs = private(self.c)
            self.c = {**pref, **prefs}
            if self.c["ap"] and not self.d[self.c["ap"]]["dual"]:
                self.c["band"] = "2.4"
            self.hardware_time = time.monotonic()
            self.dirty = True

        def detect():
            with self.discovery_lock:
                if cancel is not None and cancel.is_set():
                    return None
                if service_owns_network(status()):
                    raise Problem("Sharing or recovery has started. Check the router status.")
                plan = self.c
                if replan:
                    plan = {"network_mode": "bridge"} if self.bridge_mode else None
                return hardware(plan)

        message = "Checking Wi-Fi and Ethernet. Press Esc to go back." if automatic else "Checking Wi-Fi and Ethernet."
        self.task(message, detect, done)

    def adapters(self, field):
        w = self.c["wan"]
        if field == "wan":
            return [n for n, v in self.d.items() if not self.bridge_mode or not v["wifi"]]
        if field == "wire":
            if self.bridge_mode:
                return [""]
            return [""] + [n for n, v in self.d.items() if not v["wifi"] and n != w]
        wan_phy = self.d.get(w, {}).get("phy")
        return [""] + [
            n for n, v in self.d.items() if v["wifi"] and v["ap"]
            and ((n == w and v["both"]) or (n != w and (not wan_phy or v.get("phy") != wan_phy)))
        ]

    def output_reason(self, field, choices):
        if self.bridge_mode and field == "wire":
            return "Ethernet input only"
        if choices:
            return ""
        wan = self.d.get(self.c["wan"], {})
        if field == "wire":
            return "Used for internet" if wan and not wan["wifi"] else "No Ethernet port"
        if wan.get("wifi") and not wan.get("both"):
            return "No available AP radio"
        return "No hotspot radio"

    def preferred_output(self, field):
        choices = self.adapters(field)[1:]
        previous = self.last_output[field]
        if previous in choices:
            return previous
        return next((n for n in choices if n != self.c["wan"]), choices[0] if choices else "")

    def apply_adapter(self, field, n):
        c = self.c
        if self.live or n not in self.adapters(field):
            return
        if self.bridge_mode and (field == "wire" or (field == "ap" and not n)):
            return
        if field == "wan" and n == c[field]:
            return
        if field != "wan" and (n or c[field]):
            self.last_output[field] = n or c[field]
        c[field] = n
        if field == "wan":
            c.update(join="current", network="", password="", hidden=False, uplink_band="")
            if c["wire"] == n:
                c["wire"] = ""
            if c["ap"] == n:
                choices = self.adapters("ap")[1:]
                c["ap"] = next((other for other in choices if other != n), n if n in choices else "")
            elif c["ap"] and c["ap"] not in self.adapters("ap"):
                c["ap"] = self.preferred_output("ap")
            self.idle = link(n, self.d[n]["wifi"])
        if c["ap"] and not self.d[c["ap"]]["dual"]:
            c["band"] = "2.4"

    def pick(self, field, *, enabled_only=False):
        self.field = field
        self.options = self.adapters(field)
        if enabled_only or (self.bridge_mode and field == "ap"):
            self.options = [n for n in self.options if n]
        self.blocked_options = set()
        wan = self.c["wan"]
        if field == "wire" and wan in self.d and not self.d[wan]["wifi"] and wan not in self.options:
            self.blocked_options.add(wan)
            self.options.append(wan)
        if not self.options or self.options == [""]:
            if self.bridge_mode:
                self.note("Bridge adapter needed", "Connect an Ethernet port for input and an AP-capable Wi-Fi radio for the hotspot, then refresh hardware.")
                return
            self.note(
                "No matching adapter",
                "Check Host mode, Wi-Fi country and drivers. For simultaneous Wi-Fi input and hotspot, use a second radio or a driver that advertises client + AP support.",
            )
            return
        self.pick_title = {"wan": "Internet input", "ap": "Hotspot radio", "wire": "Private Ethernet"}[
            field
        ]
        self.push("pick")
        if self.c[field] in self.options:
            self.pos = self.options.index(self.c[field])

    def network(self, ssid="", kind="current", password="", hidden=False, band=""):
        self.c.update(network=ssid, join=kind, password=password, hidden=hidden, uplink_band=band)
        while self.stack and self.page not in ("input", "setup"):
            self.back()
        if self.page not in ("input", "setup"):
            self.root("input", 1)

    def scan(self):
        def done(rows):
            if not rows:
                return self.note(
                    "No networks found", "Check radio power, country and antenna. Try scanning again."
                )
            self.found = rows
            if self.page != "scan":
                self.push("scan")
            self.pos = 0

        self.task("Scanning on " + self.iface(self.c["wan"]) + "â€¦", lambda: scan(self.c["wan"]), done)

    def join(self, name, kind, hidden=False, band=""):
        valid_name(name)
        if kind == "unsupported":
            self.note(
                "Unsupported login",
                "Use Settings to join this network first, then select Keep current connection.",
            )
        elif kind == "open":
            self.confirm(
                "Open network",
                name
                + "\nThe upstream Wi-Fi is unencrypted. Only join a network you trust and have permission to share.",
                "Use network",
                lambda: self.network(name, kind, "", hidden, band),
            )
        else:

            def passwd(p):
                valid_key(p)
                self.network(name, kind, p, hidden, band)

            self.edit("Internet password", name, 63, passwd, secret=True)

    def join_settings(self):
        if not self.live:
            return {"ssid": self.c["ssid"], "key": self.c["key"]}
        active_ssid = self.s.get("ssid")
        if not self.s.get("ap") or not active_ssid:
            return {}
        # The stored credentials remain private. The session status provides only its SSID.
        saved = get(CONFIG)
        if isinstance(saved, dict) and saved.get("ssid") == active_ssid and saved.get("key"):
            return {"ssid": active_ssid, "key": saved["key"]}
        return {}

    def showqr(self):
        if not (self.s.get("ap") if self.live else self.c["ap"]):
            return self.note("Wi-Fi is off", "Enable the Wi-Fi hotspot in Output.")
        self.edit_time = time.monotonic()
        if not self.join_settings():
            return self.note("Join Wi-Fi", "The saved credentials do not match the active Wi-Fi name. Use your current hotspot password to join manually.")
        self.push("qr")

    def show_restore(self, current, detail=""):
        self.restore_unconfirmed = True
        self.restore_detail = self.status_message(
            detail or current.get("message") or "Reconnect the original adapter or bring the previous network into range, then retry.",
            session=True,
        )
        self.seen_error = current.get("time", 1)
        self.root()
        self.push("restore")

    def accept_current(self, current):
        self.adopt_status(current)
        self.opening_network = None
        self.restore_unconfirmed = self.exit_after_restore = False
        self.need_inventory = False
        self.root()
        self.refresh(replan=True)

    def keep_current(self):
        def release():
            if not may_keep_current(status()):
                raise Problem("The previous connection changed. Check recovery before retrying.")
            cmd(sys.executable, str(Path(__file__).with_name("router.py")), "--keep-current-network", timeout=15)
            return status()

        def done(current):
            if current["phase"] == "Idle" and current.get("baseline_released") is True and not service_owns_network(current):
                self.accept_current(current)
            else:
                self.adopt_status(current)
                self.show_restore(current, "The service has not confirmed the new baseline. Check the previous connection.")

        self.task("Keeping the current network for the next trip.", release, done)

    def finish_restore(self, current, error=""):
        self.adopt_status(current)
        self.waiting_restore = current["phase"] == "Stopping"
        self.root()
        if self.waiting_restore:
            return
        if current["phase"] in BUSY:
            self.note("Router still active", error or "Check the current sharing session and try again.")
        elif current.get("restore_complete") is True and self.start_status is None and not service_owns_network(current):
            self.restore_unconfirmed = False
            self.seen_error = current.get("time", 1)
            if self.exit_after_restore:
                self.exit()
            else:
                self.note("Network restored", current.get("message") or "Your previous network settings are back.")
        else:
            self.show_restore(current, current.get("message") if network_pending(current) else error)

    def restore(self, *, exit_after=False, retry=False):
        self.exit_after_restore = exit_after
        session_id = self.s.get("session_id")
        self.root()

        def perform():
            current = status()
            error = ""
            try:
                if retry:
                    if current["phase"] in BUSY:
                        raise Problem("The router is sharing. Stop it before retrying the previous connection.")
                    cmd(sys.executable, str(Path(__file__).with_name("router.py")), "--retry-network", timeout=105)
                elif current["phase"] in BUSY or self.start_status is not None:
                    if session_id and current.get("session_id") and current["session_id"] != session_id:
                        raise Problem("The sharing session changed. Review the current connection.")
                    cmd("systemctl", "stop", UNIT, timeout=105)
            except Problem as exc:
                error = str(exc)
            return status(), error

        self.task("Reconnecting the previous network." if retry else "Stopping sharing and restoring the previous network.",
                  perform, lambda result: self.finish_restore(*result))

    def review(self):
        c = self.c
        if self.live:
            self.confirm(
                "Stop sharing?",
                "Devices will disconnect. Travel Router will restore the previous network and stay open.",
                "Stop router",
                self.restore,
            )
            return
        if self.restore_unconfirmed or network_pending(self.s):
            self.exit_after_restore = False
            self.show_restore(self.s)
            return
        if self.need_inventory:
            self.need_inventory = False
            self.refresh(replan=True)
            return
        validate(session_config(c), self.d)
        w, h, e = c["wan"], c["ap"], c["wire"]
        if self.bridge_mode:
            self.confirm("Start Ethernet bridge?",
                         f"{self.iface(w)} to {self.iface(h)}\nWi-Fi: {c['ssid']}\n"
                         "Home VPN and ad blocking are disabled. Manage the bridge on the Cardputer. SSH over these ports resumes after stop.",
                         "Start bridge", self.start)
            return
        items = [
            "Input   " + self.iface(w) + "  /  " + (c["network"] or "current or DHCP"),
            "Hotspot   " + (self.iface(h) or "off") + "    Ethernet out   " + (e or "off"),
        ]
        if c.get("vpn"):
            dns_label = " · AdGuard DNS" if c.get("ad_block") is True else " (required)"
            items.append("Home VPN   " + c["exit_node"] + dns_label)
        else:
            items.append(
                "Client internet   Direct uplink"
                + (" · AdGuard DNS" if c.get("ad_block") is True else "")
            )
        if e:
            items.append("Connect " + e + " ONLY to your device. It will serve DHCP.")
        if h == w:
            items.append("Experimental same-channel AP.")
        items.append("SSH may drop. Only share where allowed.")
        self.confirm("Start sharing?", "\n".join(items), "Start router", self.start)

    def start(self):
        c = session_config(self.c)
        c["identities"] = {
            n: self.d[n].get("identity", self.d[n]["mac"]) for n in (c["wan"], c["ap"], c["wire"]) if n
        }
        live_control.save_preferences(CONFIG, private(self.c))
        self.root()

        def launch():
            if service_owns_network(status()):
                raise Problem("Sharing or recovery is active. Check the router status.")
            if self.opening_network is None:
                opening = network_return.capture(self.d)
                if service_owns_network(status()):
                    raise Problem("Sharing or recovery started while reading the previous network.")
                self.opening_network = opening
            c["opening_network"] = self.opening_network
            before = status()
            try:
                run(c)
            except StartPending:
                # A launcher close can arrive after systemd accepted Start, before its first status write.
                self.start_status = before
                raise

        def done(_):
            self.c.update(network="", join="current", password="", hidden=False, uplink_band="")
            self.adopt_status(status())
            self.root()

        self.task("Starting the router serviceâ€¦", launch, done)

    def set_network_mode(self, mode):
        if service_owns_network(status()) or self.live:
            self.note("Network mode", "Stop the connection before changing network mode.")
            return
        c, d = self.c, self.d
        roles = ("wan", "ap", "wire")
        if mode == "bridge":
            # Keep the private port selection only while these adapters match.
            ports = {role: c[role] for role in roles}
            ids = {n: d[n].get("identity", d[n]["mac"]) for n in ports.values() if n in d}
            self.router_ports = ports, ids
            selected = bridge_roles(d, c)
        else:
            selected = choice(d)
            if self.router_ports:
                ports, ids = self.router_ports
                if all(n in d and d[n].get("identity", d[n]["mac"]) == ids.get(n)
                       for n in ports.values() if n):
                    selected = ports
        live_control.save_preferences(CONFIG, {"network_mode": mode})
        c.update({role: selected[role] for role in roles})
        c.update(network_mode=mode, network="", password="", join="current", hidden=False, uplink_band="")
        if c["ap"] and not d[c["ap"]]["dual"]:
            c["band"] = "2.4"
        self.idle = link(c["wan"], d[c["wan"]]["wifi"]) if c["wan"] else {}
        self.dirty = True

    def activate_setting(self, action, direction=1):
        c = self.c

        def setpref(k, v):
            if k == "ssid":
                valid_name(v)
            if k == "key":
                valid_key(v)
            c[k] = v
            live_control.save_preferences(CONFIG, {k: v})

        if action == "network_mode":
            if self.live:
                return
            if self.bridge_mode:
                self.set_network_mode("router")
            else:
                self.confirm("Use transparent bridge?",
                             "Home VPN and ad blocking are disabled for connected devices. File sharing is off. Your hotspot joins the Ethernet network.",
                             "Use bridge", lambda: self.set_network_mode("bridge"))
            return
        if self.bridge_mode and action in BRIDGE_DISABLED:
            return
        if action == "file_sharing":
            self.sharing.setup()
            return
        if action == "share_info":
            self.sharing.info()
            return
        if action == "wifi_labels":
            styles = tuple(RADIO_STYLES)
            index = (styles.index(c["wifi_labels"]) + direction) % len(styles)
            setpref("wifi_labels", styles[index])
            self.dirty = True
            return
        if action == "about":
            self.push("about")
            return
        if action == "theme":
            schemes = tuple(SCHEMES)
            setpref("theme", schemes[(schemes.index(c["theme"]) + direction) % len(schemes)])
            self.dirty = True
            return
        if self.live:
            if action == "review":
                self.review()
            elif action == "wan_details":
                self.push("wan")
            elif action == "devices":
                self.push("devices")
            elif action == "qr":
                self.showqr()
            elif action == "adapters":
                self.push("adapters")
            elif action == "vpn":
                self.push("vpn")
            elif action in ("ad_block", "check"):
                self.apply_live(**{action: not self.active_policy(action, action == "check")})
        elif action in ("wan", "ap", "wire"):
            self.pick(action)
        elif action == "network":
            if self.d.get(c["wan"], {}).get("wifi"):
                self.push("network")
            else:
                self.note(
                    "Ethernet input",
                    "Use a live Ethernet connection. The router keeps an existing IPv4 address or requests DHCP.",
                )
        elif action == "ssid":
            self.edit("Wi-Fi name", "Private hotspot SSID", 32, lambda v: setpref("ssid", v), c["ssid"])
        elif action == "key":
            self.push("keys")
        elif action == "band":
            if not c["ap"] or c["ap"] == c["wan"]:
                self.note("Channel selection", "Choose a separate hotspot radio to change the band.")
            elif self.d[c["ap"]]["dual"]:
                setpref("band", "5" if c["band"] == "2.4" else "2.4")
            else:
                setpref("band", "2.4")
                self.note("2.4 GHz only", "This radio does not advertise 5 GHz.")
        elif action == "check":
            setpref("check", not c["check"])
        elif action == "adapters":
            self.push("adapters")
        elif action == "refresh":
            self.refresh(replan=self.page == "setup")
        elif action == "vpn":
            self.push("vpn")
        elif action == "review":
            self.review()
        elif action == "ad_block":
            setpref("ad_block", c.get("ad_block") is not True)

    def section_action(self, index, direction=None):
        entries = self.section_rows()
        if index >= len(entries):
            return
        action, _, unavailable = entries[index]
        if unavailable or action == "status":
            return
        if action == "all":
            if direction is None:
                self.push("setup")
            return
        if action in ("ap_toggle", "wire_toggle"):
            field = "ap" if action == "ap_toggle" else "wire"
            self.apply_adapter(field, "" if self.c[field] else self.preferred_output(field))
            return
        if action in ("ap_select", "wire_select"):
            field = "ap" if action == "ap_select" else "wire"
            if direction is None:
                self.pick(field, enabled_only=True)
            else:
                self.cycle_adapter(field, direction, enabled_only=True)
            return
        if action == "portal":
            if direction is None:
                self.portal()
            return
        if action == "lan":
            if direction is None:
                self.push("lan")
            return
        if direction is None:
            self.activate_setting(action)
        elif action in ("wan", "ap", "wire"):
            self.cycle_adapter(action, direction)
        elif action in ("theme", "wifi_labels", "check", "ad_block") or (not self.live and action in ("band", "network_mode")):
            self.activate_setting(action, direction)

    def cycle_adapter(self, field, direction, *, enabled_only=False):
        options = self.adapters(field)
        if enabled_only or (self.bridge_mode and field == "ap"):
            options = [n for n in options if n]
        if options:
            current = options.index(self.c[field]) if self.c[field] in options else -1
            self.apply_adapter(field, options[(current + direction) % len(options)])

    def inline_choice(self, direction):
        self.section_action(self.pos, direction)

    def vpn_status(self):
        if not self.active_policy("vpn"):
            return "Off"
        if self.s.get("vpn_state") == "checking":
            return "Checking"
        return "Via home" if self.s.get("vpn_state") == "connected" else "Blocked"

    def choose_node(self, address):
        if self.bridge_mode:
            return
        address = valid_exit_node(address.strip())
        if self.page == "nodes":
            self.back()
        if self.live:
            self.staged_exit = address
            self.pos = 4
        else:
            self.c.update(vpn=True, exit_node=address)
            live_control.save_preferences(CONFIG, {"vpn": True, "exit_node": address})

    def home_share_in_use(self, volume, *, verify=False):
        states = (self.s, status()) if verify else (self.s,)
        for state in states:
            if (state.get("phase") in BUSY and state.get("share_mode", "off") != "off"
                    and (state.get("share_folder") or {}).get("volume") == volume):
                return True
        return False

    def confirm_home_profile_delete(self, record, after):
        ident = record["id"]
        volume = "home:" + ident

        def context():
            self.adopt_status(status())
            return (self.s["phase"], self.s.get("session_id"), self.s.get("revision"),
                    (self.s.get("share_folder") or {}).get("volume"))

        original = context()
        phase, session, revision, selected = original
        if phase in ("Starting", "Stopping"):
            self.note("Connection changing", "Wait for the connection to settle, then reopen Saved PC shares.")
            return
        retire = phase == "Running" and selected == volume

        def changed():
            self.note("Settings changed", "Review the current file share and try again.")

        def delete():
            try:
                home_profiles.remove_profile(ident, config_path=CONFIG)
            except Problem as exc:
                self.note("Delete profile", str(exc))
                return
            except OSError:
                self.note("Delete profile", "Check storage permissions on the Cardputer and try again.")
                return
            if (self.c.get("share_folder") or {}).get("volume") == volume:
                self.c.update(share_folder={}, share_mode="off")
            after()

        def retired():
            # Clearing this folder advances the service revision by one. A
            # later revision can contain another change made during the wait.
            if context() != (phase, session, revision + 1, None) or self.s.get("share_mode") != "off":
                changed()
                return
            delete()

        def confirmed():
            if context() != original:
                changed()
            elif retire:
                self.apply_live(after=retired, retire_home=volume, share_mode="off", share_folder={})
            else:
                delete()

        message = f'Delete "{record["label"]}" and its saved login from this Cardputer?'
        if retire and self.s.get("share_mode", "off") != "off":
            message += " This turns off sharing for this folder."
        self.confirm("Delete PC profile?", message + " Files on the PC stay in place.", "Delete", confirmed)

    def save_share(self, mode, folder, *, port=None, after=None):
        if self.bridge_mode:
            return
        changes = {"share_mode": mode, "share_folder": folder}
        current = self.s if self.live else self.c
        if port is not None and port != current.get("share_port", DEFAULT_SHARE_PORT):
            if mode == current.get("share_mode", "off") and folder == (current.get("share_folder") or {}):
                changes = {}
            changes["share_port"] = port
        if self.live:
            return self.apply_live(after=after, **changes)
        if service_owns_network(status()):
            self.note("Session changed", "Reopen File sharing from the running router.")
            return
        live_control.save_preferences(CONFIG, changes)
        self.c.update(changes)
        if after:
            after()
        else:
            self.note("File sharing saved", "File sharing is off." if mode == "off" else
                      "Private router clients will have " + share_ui.MODES[mode].lower() + " access to this folder.")

    def apply_live(self, *, after=None, **changes):
        if self.bridge_mode:
            return self.note("Ethernet bridge", "These router settings are disabled in bridge mode.")
        if self.s["phase"] != "Running":
            return self.note("Settings", "Live changes require a running connection.")
        snapshot = dict(self.s)

        def change():
            try:
                result = live_control.change(snapshot, **changes)
                return result, "", status()
            except Problem as error:
                return getattr(error, "result", None), str(error), status()

        def done(response):
            result, error, latest = response
            self.adopt_status(latest)
            if self.s.get("session_id") != snapshot.get("session_id") or self.s["phase"] != "Running":
                self.root()
                return self.note("Session changed", error or "The router session ended or restarted.")
            # The service receipt can arrive before the next periodic telemetry sample.
            current_revision = self.s.get("revision", 0)
            matches = result and result.get("session_id") == snapshot.get("session_id")
            paused = matches and result.get("vpn_state") == "blocked"
            share_reply = matches and "share_state" in result and bool(changes.keys() & share_ui.STATUS_KEYS)
            if matches and (result["revision"] > current_revision or
                            ((paused or share_reply) and result["revision"] == current_revision)):
                policy = result["policy"]
                updated = {**self.s, **policy, "policy": policy, "revision": result["revision"]}
                if "share_state" in result:
                    for key in share_ui.STATUS_KEYS:
                        updated.pop(key, None)
                        if key in result:
                            updated[key] = result[key]
                route_changed = policy.get("vpn") != self.active_policy("vpn") or policy.get("exit_node") != self.active_policy("exit_node", "")
                if policy.get("vpn") and (paused or route_changed):
                    updated.update(vpn_state="blocked" if paused or error else "checking",
                                   vpn_detail=error or "Waiting for the router's connection check.")
                self.adopt_status(updated)
                if latest != updated:
                    self.prior_telemetry = latest
            if error:
                return self.note("Settings update", error)
            if after:
                after()
                return
            if "vpn" in changes or "exit_node" in changes:
                self.staged_exit = ""
                self.pos = 0
            if "share_port" in changes and self.sharing.url():
                return self.note("File share address", self.sharing.url())
            self.note("Settings applied", result.get("message") or "The running connection has been updated.")

        self.task("Applying settings to the running router.", change, done)

    def vpn_control(self, i):
        if self.bridge_mode:
            return
        if self.live:
            if i == 0 and self.active_policy("vpn"):
                self.confirm("Use direct internet?",
                             "Clients will leave the home VPN and use the current upstream connection.",
                             "Use direct uplink", lambda: self.apply_live(vpn=False))
                return
            if i == 0 or (i == 4 and self.staged_exit):
                address = self.staged_exit or self.active_policy("exit_node", "")
                if not address:
                    self.pos = 1
                    self.note("Choose home exit node", "Choose the home computer or enter its Tailscale IPv4 address, then select Use selected node.")
                    return
                self.apply_live(vpn=True, exit_node=address)
                return
            if i >= 4:
                if self.active_policy("vpn"):
                    node = self.active_policy("exit_node", "") or "Unavailable"
                    detail = self.s.get("vpn_detail") or self.vpn_status()
                    self.note("VPN connection", f"Home exit node {node}\n{detail}")
                else:
                    self.note("VPN connection", "Clients use the direct uplink.")
                return
        if i == 0:

            def set_mode(enabled):
                self.c["vpn"] = enabled
                live_control.save_preferences(CONFIG, {"vpn": enabled})
                if enabled and not self.c.get("exit_node"):
                    self.pos = 1

            if self.c.get("vpn"):
                self.confirm(
                    "Use direct internet?",
                    "Clients will use the upstream connection without the home VPN when you start sharing.",
                    "Use direct uplink",
                    lambda: set_mode(False),
                )
            else:
                set_mode(True)
        elif i == 1:

            def show_nodes(nodes):
                self.nodes = nodes
                self.push("nodes")
                self.pos = next(
                    (j for j, row in enumerate(nodes) if row[1] == (self.staged_exit or self.c.get("exit_node"))), 0
                )

            self.task("Looking for exit nodes on your tailnet.", exit_nodes, show_nodes)
        elif i == 2:
            self.edit(
                "Home exit node",
                "Home PC's Tailscale IPv4 (100.x.x.x)",
                15,
                self.choose_node,
                self.staged_exit or self.c.get("exit_node", ""),
            )
        else:
            self.note(
                "Set up Tailscale",
                "Sign the Cardputer and home PC into the same tailnet. On the PC, advertise an exit node and approve it in the admin console. Choosing it here sends client internet through home.",
            )

    def select(self):
        p, i, c = self.page, self.pos, self.c
        if p == "exit_options":
            self.confirm_exit()
        elif p == "restore":
            if i == 0:
                self.restore(exit_after=self.exit_after_restore, retry=True)
            elif i == 1:
                self.note("Previous connection", self.restore_detail)
            elif i == 2:
                self.open_exit()
            elif may_keep_current(self.s):
                self.confirm("Use current network?",
                             "Give up retrying the previous connection and keep the Cardputer on its current network. You can then set up a new trip.",
                             "Use current", self.keep_current)
        elif p == "home":
            if i == 3:
                self.review()
            elif self.live:
                self.push(ACTIVE_SECTIONS[i])
            else:
                self.push(SECTIONS[i])
                if i < 2:
                    self.refresh(automatic=True)
        elif p == "map":
            if self.s.get("message") == "Portal?" and i == 0:
                self.portal()
            elif not self.live:
                self.push("input" if i == 0 else "output")
                self.pos = 1 if i == 2 else 0
                self.refresh(automatic=True)
            elif i == 0:
                self.push("wan")
            elif i == 1 and self.s["ap"]:
                self.showqr()
            else:
                self.push("lan")
        elif p in SETTINGS_PAGES:
            self.section_action(i)
        elif p in share_ui.PAGES:
            self.sharing.select(p, i)
        elif p == "vpn":
            self.vpn_control(i)
        elif p == "nodes":
            self.choose_node(self.nodes[i][1])
        elif p == "network":
            if i == 0:
                self.network()
            elif i == 1:
                self.scan()
            else:
                self.edit(
                    "Hidden network",
                    "Enter the exact SSID",
                    32,
                    lambda ss: self.join(ss, "open" if i == 3 else "wpa-psk", True),
                )
        elif p == "pick":
            n = self.options[i]
            if n in self.blocked_options or self.live:
                return
            self.back()
            self.apply_adapter(self.field,n)
        elif p == "scan":
            r = self.found[i]
            self.join(r["network"], r["join"], False, r["band"])
        elif p == "devices":
            if self.s.get("clients"):
                self.client = self.s["clients"][min(i, len(self.s["clients"]) - 1)]
                self.push("detail")
        elif p == "keys":

            def key(v):
                valid_key(v)
                c["key"] = v
                live_control.save_preferences(CONFIG, {"key": v})
                self.showqr()

            if i == 0:
                self.showqr()
            elif i == 1:
                self.edit("Hotspot password", "8â€“63 printable ASCII characters", 63, key, secret=True)
            else:
                self.confirm(
                    "Replace password?",
                    "Devices will need the new Wi-Fi password next time.",
                    "Generate",
                    lambda: key(fresh()),
                )
        elif p == "qr":
            self.push("key")
        elif p == "key":
            self.back()
        elif p == "wan":
            if i == 0:
                self.portal()
            elif self.live and i == 1:
                self.push("vpn")

    def portal(self):
        if self.bridge_mode:
            self.note("Network sign-in", "Each connected device joins the upstream Ethernet network. Open a browser on that device to complete any sign-in.")
            return
        settings = (self.s.get("policy") or self.s) if self.live else self.c
        if self.s.get("phase") == "Running" and self.s.get("session_id") and type(self.s.get("revision")) is int:
            modes = [name for key, name in (("ad_block", "Ad blocking"), ("vpn", "Home VPN")) if settings.get(key)]
            if modes:
                self.note(
                    "Hotel or plane login",
                    "In Settings, turn " + " and ".join(modes) + " off. Reconnect your device and open http://neverssl.com to sign in. Turn " + ("both" if len(modes) == 2 else modes[0]) + " back on and reconnect.",
                )
                return
        if settings.get("ad_block") is True:
            modes = "Ad blocking and Home VPN" if settings.get("vpn") else "Ad blocking"
            self.note(
                "Hotel or plane login",
                f"If sign-in fails, stop sharing and turn {modes} off. Restart sharing, reconnect your device and open http://neverssl.com to sign in. After login, stop sharing, turn {modes} on, restart and reconnect.",
            )
            return
        if settings.get("vpn"):
            self.note(
                "Portal with home VPN",
                "Sign in on the Cardputer, or stop sharing and start a session with Home VPN off. Use a client browser to sign in, then stop that session and start again with Home VPN on.",
            )
            return
        self.note(
            "Hotel or plane login",
            "Join your private hotspot. On your phone, open a browser and visit http://neverssl.com to prompt the provider login. Follow its terms. Some networks limit sharing.",
        )

    def sync_exit(self, latest):
        old_phase = self.s["phase"]
        self.adopt_status(latest)
        if self.live or self.start_status is not None:
            mode = "sharing"
        elif network_pending(self.s) or (self.restore_unconfirmed and
                not (self.s.get("restore_complete") or self.s.get("baseline_released"))):
            mode = "recovery"
        else:
            mode = "idle"
        new_session = self.s.get("session_id")
        changed_session = self.exit_session and new_session and self.exit_session != new_session
        restarting = old_phase == "Running" and self.s["phase"] == "Starting"
        if mode != self.exit_mode or changed_session or restarting:
            if self.page == "exit_options":
                self.stack = [("home", 0)]
            self.exit_mode = mode
            self.pos = -1
            self.exit_frame_ready = False
            self.dirty = True
        if mode != "sharing" or restarting:
            self.exit_session = None
        if new_session and mode == "sharing":
            self.exit_session = new_session

    def open_exit(self, *, released=False):
        if self.page == "exit_options":
            return
        # Remember the origin before checking status. Opening a modal must not
        # change the underlying tile or run a default action.
        origin = self.page, self.pos
        self.exit_session = None
        self.sync_exit(status())
        self.stack.append(origin)
        self.goto("exit_options", -1)
        self.exit_frame_ready = False
        self.exit_wait_release = self.escape_page is not None and not released
        self.escape_since = None

    def displayed(self):
        # Called after the framebuffer write. A batch of already-queued key
        # events cannot confirm a choice which has never been shown.
        if self.page == "exit_options":
            self.exit_frame_ready = True

    def confirm_exit(self):
        self.sync_exit(status())
        if self.exit_wait_release or not self.exit_frame_ready or self.pos < 0:
            return
        action = EXIT_CHOICES[self.exit_mode][self.pos][0]
        self.close_requested = False
        if action == "back":
            self.exit_after_restore = False
            self.back()
        elif action in ("stop", "retry"):
            self.restore(exit_after=True, retry=(action == "retry"))
        else:
            self.exit()

    def held_exit(self, elapsed=None, *, released=False):
        if self.escape_since is None:
            return
        if elapsed is None:
            elapsed = time.monotonic() - self.escape_since
        if self.escape_page != "home" or self.page != "home" or elapsed < LONG_PRESS_S:
            return
        self.open_exit(released=released)

    def key(self, k):
        self.dirty = True
        self.edit_time = time.monotonic()
        p = self.page
        if self.close_requested and p != "exit_options":
            # A launcher close can arrive inside poll(). Input for the previous
            # screen must not activate a tile while we wait to paint the prompt.
            if k.esc():
                self.escape_page = p if k.pressed else None
                self.escape_since = self.escape_stamp = None
            return
        if p == "exit_options":
            if k.esc():
                if k.pressed:
                    self.escape_page = p
                else:
                    self.escape_since = self.escape_page = self.escape_stamp = None
                    self.exit_wait_release = False
                return
            if (not k.pressed or k.repeat or self.escape_page is not None
                    or self.exit_wait_release or not self.exit_frame_ready):
                return
            if k.down() or k.up():
                count = len(EXIT_CHOICES[self.exit_mode])
                if self.pos < 0:
                    self.pos = 0 if k.down() else count - 1
                else:
                    self.pos = (self.pos + (1 if k.down() else -1)) % count
                self.exit_frame_ready = False
            elif k.enter():
                self.confirm_exit()
            return
        if k.esc():
            if k.pressed:
                if self.escape_page is None:
                    self.escape_since = time.monotonic()
                    self.escape_page, self.escape_stamp = p, k.stamp
                    if p == "busy" and self.scan_cancel is not None:
                        self.scan_cancel.set()
                        self.scan_cancel = self.op = None
                        self.back()  # Leave the scan, then return to the tile or map row that opened it.
                        self.back()
                    elif p not in ("home","busy"):
                        self.back()
            else:
                if self.escape_since is not None:
                    duration = (k.stamp - self.escape_stamp if k.stamp is not None
                                and self.escape_stamp is not None else None)
                    self.held_exit(duration, released=True)
                self.escape_since = None
                self.escape_page = self.escape_stamp = None
                self.exit_wait_release = False
            return
        if self.exit_wait_release:
            return
        self.escape_since = None
        if k.code == -1 or p == "busy":
            return
        if p == "home" and k.c == "e":
            self.open_exit()
            return
        if k.repeat and p == "restore":
            return
        if p == "confirm":
            if k.enter() and k.pressed and not k.repeat:
                cb = self.callback
                self.back()
                cb()
            return
        if p == "notice":
            if k.enter():
                self.back()
            return
        if p == "edit":
            pos = min(self.caret, len(self.value))
            if k.enter():
                v = self.value
                self.back()
                self.callback(v)
            elif k.code == KEY_BACKSPACE and pos:
                self.value = self.value[:pos - 1] + self.value[pos:]
                self.caret = pos - 1
            elif k.code == KEY_DELETE:
                self.value = self.value[:pos] + self.value[pos + 1:]
            elif k.code == KEY_LEFT:
                self.caret = max(0, pos - 1)
            elif k.code == KEY_RIGHT:
                self.caret = min(len(self.value), pos + 1)
            elif k.code == KEY_HOME:
                self.caret = 0
            elif k.code == KEY_END:
                self.caret = len(self.value)
            elif k.code == KEY_TAB:
                if not self.mask_only:
                    self.show = not self.show
            elif k.char and len((self.value + k.char).encode()) <= self.limit:
                if self.digits_only and not (k.char.isascii() and k.char.isdecimal()):
                    return
                self.value = self.value[:pos] + k.char + self.value[pos:]
                self.caret = pos + len(k.char)
            return
        if p == "about":
            return
        if p in ("key", "qr", "share_qr"):
            if k.enter():
                self.select()
            return
        main_or_settings = p in (*MAIN_PAGES, *SETTINGS_PAGES)
        if k.c == "r" and main_or_settings:
            if self.s["phase"] != "Stopping":
                self.review()
            return
        if self.s["phase"] in ("Starting", "Stopping"):
            return
        if p in SETTINGS_PAGES and (k.left() or k.right()):
            self.inline_choice(-1 if k.left() else 1)
            return
        if p == "vpn" and self.pos == 0 and (k.left() or k.right()):
            self.vpn_control(0)
            return
        if p == "share_setup" and self.pos in (1, 2) and (k.left() or k.right()):
            change = self.sharing.step if self.pos == 1 else self.sharing.step_port
            change(-1 if k.left() else 1)
            return
        if p in MAIN_PAGES:
            if k.code == KEY_TAB:
                delta = -1 if k.shift else 1
                self.root(MAIN_PAGES[(MAIN_PAGES.index(p) + delta) % len(MAIN_PAGES)])
                return
            if p == "home" and (k.left() or k.right() or k.up() or k.down()):
                self.pos ^= 1 if (k.left() or k.right()) else 2
                return
            if k.left() or k.right():
                delta = -1 if k.left() else 1
                self.root(MAIN_PAGES[(MAIN_PAGES.index(p) + delta) % len(MAIN_PAGES)])
                return
        if k.c == "s" and main_or_settings and p != "setup":
            self.push("setup")
            return
        if p == "scan" and k.c == "s":
            self.scan()
            return
        if k.c == "q" and main_or_settings:
            self.showqr()
            return
        if k.c == "p" and (main_or_settings or p == "wan"):
            self.portal()
            return
        if k.c == "i" and main_or_settings:
            self.push("wan")
            return
        if k.enter():
            self.select()
            return
        if k.down() or k.up():
            count = (
                3
                if p == "map"
                else len(self.s.get("clients", []))
                if p == "devices"
                else len(self.menu()[1])
            )
            self.pos = (self.pos + (1 if k.down() else -1)) % max(1, count)

    def exit(self, *_):
        self.quit = True

    def request_close(self, *_):
        if self.page != "exit_options":
            self.close_requested = True

    def draw(self, now=None):
        frame = Screen(self.c["theme"])
        if self.page == "restore":
            title, rows, foot = self.menu()
            if self.exit_wait_release:
                foot = [(7, "Release Esc", "to choose")]
            frame.rows(title, rows, self.pos, foot, "PENDING", YELLOW)
            y = 30 + len(rows) * 25
            frame.lines(10, y, self.restore_detail, 297, 2 if len(rows) == 3 else 1, 11, YELLOW, 16)
            image = frame.img
        elif self.page == "home" and self.s["phase"] in ("Starting", "Stopping"):
            frame.header("Travel Router", self.s["phase"].upper(), YELLOW)
            frame.lines(12, 51, self.status_message(self.s.get("message", "Please wait")), 295, 4, 14)
            actions = [(7, "R", "Stop")] if self.s["phase"] == "Starting" else []
            frame.foot([*actions, (195, "E", "Exit menu")])
            image=frame.img
        else:
            image=frame.render(self)
        if self.escape_since is not None and self.escape_page == self.page == "home":
            elapsed=(time.monotonic() if now is None else now)-self.escape_since
            return exit_footer(image, frame.color(BG), font(11, True), elapsed/3)
        return image


def main():
    os.umask(0o077)
    a = None
    close_on_open = False

    def launcher_close(*_):
        nonlocal close_on_open
        if a is None:
            close_on_open = True
        else:
            a.request_close()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, launcher_close)
    fb = Framebuffer(find_fb())
    kb = Keyboard()
    try:
        if os.geteuid() != 0 or not kb.fds:
            frame = Screen()
            frame.header("Travel Router", VERSION)
            frame.lines(
                10,
                48,
                "Root access or keyboard unavailable. Launch from APPLaunch with administrator rights.",
                295,
            )
            fb.show(frame.img)
            time.sleep(5)
            return
        frame = Screen()
        frame.header("Travel Router", VERSION)
        frame.lines(10, 48, "Checking Wi-Fi and Ethernetâ€¦", 295)
        fb.show(frame.img)
        a = App(*opening_state())
        if close_on_open:
            a.request_close()
        tick = 0
        while not a.quit:
            now = time.monotonic()
            if now > tick:
                a.tick()
                tick = now + 0.45
            if a.dirty or (a.escape_since is not None and a.page == a.escape_page == "home"):
                fb.show(a.draw(now))
                a.displayed()
                a.dirty = False
            for k in kb.poll(0.12):
                try:
                    a.key(k)
                except Problem as ex:
                    a.note("Check setup", a.status_message(str(ex)))
                except OSError:
                    a.note("Write failed", "Check available storage and permissions.")
            a.held_exit()
    finally:
        kb.close()
        fb.close()


if __name__ == "__main__":
    main()
