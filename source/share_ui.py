"""File sharing controls for the Cardputer screen."""

import textwrap
from ipaddress import IPv4Address

import home_share_ui
import share_storage
from core import DEFAULT_SHARE_PORT, Problem, valid_share_port
from screen import BLUE, MINT, MUTED, YELLOW

MODES = {"off": "Off", "ro": "Read only", "rw": "Upload & download"}
MENU_FOOT = [(7, "F/X", "Move"), (115, "Enter", "Select"), (250, "Esc", "Back")]
PAGES = ("share_setup", "share_volumes", "share_folders", "share_info", "share_path", *home_share_ui.PAGES)
STATUS_KEYS = ("share_mode", "share_folder", "share_port", "share_state", "share_error", "share_url", "share_label", "share_free")


def active_url(status):
    if (status.get("phase") != "Running" or status.get("network_mode") == "bridge"
            or status.get("share_state") != "active" or not status.get("gateway")):
        return ""
    volume = (status.get("share_folder") or {}).get("volume", "")
    if volume.startswith("home:") and (
        not (status.get("policy") or status).get("vpn") or status.get("vpn_state") != "connected"
    ):
        return ""
    url = status.get("share_url", "")
    try:
        gateway = IPv4Address(status["gateway"])
        port = valid_share_port(status.get("share_port", DEFAULT_SHARE_PORT))
    except (ValueError, Problem):
        return ""
    expected = f"http://{gateway}:{port}"
    return url if url in (expected, expected + "/") else ""


def folder_name(selection, home_label="Home PC"):
    if not selection or not selection.get("volume"):
        return "Choose folder"
    if selection["volume"].startswith("home:"):
        return home_label
    kind = "SD" if selection["volume"] == "sd" else "USB"
    return kind + " / " + (selection.get("folder") or "Drive root")


class FileSharing:
    def __init__(self, app):
        self.app = app
        self.homes = home_share_ui.HomeShares(self)

    def url(self):
        return active_url(self.app.s)

    def load_home_names(self, selection):
        if selection.get("volume", "").startswith("home:"):
            # Metadata may disappear while the selected PC is offline. The
            # share can still be turned off or replaced with a different source.
            try:
                self.homes.refresh()
            except (OSError, Problem):
                self.homes.records = []

    def info(self):
        self.load_home_names(self.app.s.get("share_folder") or {})
        self.app.push("share_info")

    def setup(self):
        app = self.app
        if app.bridge_mode:
            return
        source = app.s if app.live and "share_mode" in app.s else app.c
        mode, selection = source.get("share_mode"), source.get("share_folder")
        self.mode = mode if isinstance(mode, str) and mode in MODES else "off"
        self.selection = selection if share_storage.valid_selection(selection) else {}
        try:
            self.port = valid_share_port(source.get("share_port", DEFAULT_SHARE_PORT))
        except Problem:
            self.port = DEFAULT_SHARE_PORT
        self.load_home_names(self.selection)
        app.push("share_setup")

    def sources(self):
        def discover():
            try:
                return share_storage.volumes(), ""
            except Problem as exc:
                return [], str(exc)

        def loaded(result):
            self.volumes, self.storage_error = result
            self.history = []
            if self.app.page != "share_volumes":
                self.app.push("share_volumes")
            self.app.pos = 0
        self.app.task("Looking for storage.", discover, loaded)

    def directory(self, selection, *, mount=False):
        def read():
            if mount:
                share_storage.prepare_volume(selection["volume"])
            return share_storage.browse(selection)

        def opened(names):
            if self.app.page == "share_folders":
                self.history.append((self.location, self.names))
            self.location, self.names = selection, names
            self.app.push("share_folders")
            if not share_storage.valid_selection(selection) and names:
                self.app.pos = 1

        self.app.task("Opening storage folder.", read, opened)

    def leaving_directory(self):
        if self.app.stack and self.app.stack[-1][0] == "share_folders":
            self.location, self.names = self.history.pop()

    def step(self, direction):
        modes = tuple(MODES)
        self.mode = modes[(modes.index(self.mode) + direction) % len(modes)]

    def step_port(self, direction):
        self.port = max(1024, min(65535, self.port + direction))

    def choose(self, selection):
        self.selection = selection.copy()
        while self.app.stack and self.app.page != "share_setup":
            self.app.back()
        self.app.pos = 1

    def disabled_reason(self, page, index):
        if page in home_share_ui.PAGES:
            return self.homes.disabled(page, index)
        if page == "share_folders" and index == 0 and not share_storage.valid_selection(self.location):
            return "Choose a subfolder"
        if page == "share_info" and index in (0, 1) and not self.url():
            return "Unavailable"
        return ""

    def menu(self, page):
        if page in home_share_ui.PAGES:
            return self.homes.menu(page)
        if page == "share_setup":
            label = self.homes.label(self.selection.get("volume", ""))
            rows = [("Choose folder", folder_name(self.selection, label) if self.selection else "Browse", BLUE),
                    ("Access mode", MODES[self.mode], MINT),
                    ("Browser port", str(self.port), BLUE),
                    ("Apply settings", "Apply", BLUE),
                    ("Saved PC shares", "Manage", BLUE)]
            if self.selection.get("volume", "").startswith("home:"):
                rows.append(("Home PC access", "Home VPN required", BLUE))
            if self.selection.get("volume", "").startswith("usb:"):
                rows.append(("Eject USB volume", "Eject", YELLOW))
            if self.app.live and self.app.s.get("share_error"):
                rows.append(("File share status", "Details", YELLOW))
            return "File sharing", rows, [(7, "F/X", "Move"), (76, "Z/C", "Change"),
                                           (165, "Enter", "Select"), (251, "Esc", "Back")]
        if page == "share_volumes":
            rows = [(v.label, ("Browse" if v.writable else "Browse read only") if v.mounted else "Mount & browse",
                     BLUE) for v in self.volumes]
            rows.extend([("Home PC (Tailscale)", "Saved folders", BLUE), ("Refresh drives", "Rescan", MINT)])
            if self.storage_error:
                rows.append(("SD / USB status", "Details", YELLOW))
            return "Choose storage", rows, MENU_FOOT
        if page == "share_folders":
            allowed = share_storage.valid_selection(self.location)
            name = self.location["folder"].rsplit("/", 1)[-1] or (
                "SD card" if self.location["volume"] == "sd" else "USB drive")
            rows = [("Use this folder", name if allowed else "Choose a subfolder", MINT if allowed else MUTED)]
            rows.extend((n, "Open", BLUE) for n in self.names)
            return name, rows, MENU_FOOT

        folder = self.app.s.get("share_folder") or {}
        volume = folder.get("volume", "")
        home = next((r for r in self.homes.records if "home:" + r["id"] == volume), {})
        if page == "share_path":
            title = self.app.s.get("share_label") or ("Home PC" if volume.startswith("home:") else
                                                      "SD card" if volume == "sd" else "USB drive")
            lines = textwrap.wrap(home.get("share") or folder.get("folder") or "/", width=20, replace_whitespace=False,
                                  drop_whitespace=False, break_on_hyphens=False)
            return "Shared folder", [("Storage", title, BLUE), *((line, "") for line in lines)], MENU_FOOT

        s = self.app.s
        url = active_url(s)
        rows = [("Show QR code", "Scan to open" if url else "Unavailable", BLUE if url else MUTED),
                ("Address", url or "Unavailable", BLUE if url else MUTED),
                ("Access mode", MODES.get(s.get("share_mode"), "Off"), MINT),
                ("Folder", home.get("share") or (folder.get("folder") or "").rsplit("/", 1)[-1] or
                 (s.get("share_label") or ("Drive root" if s.get("share_folder") else "None")), MINT)]
        if url and isinstance(s.get("share_free"), int):
            rows.append(("Free space", f"{s['share_free'] / (1024 ** 3):.2f} GiB", MINT))
        if s.get("share_error"):
            rows.append(("File share status", "Details", YELLOW))
        rows.append(("File sharing settings", "Open", BLUE))
        return "File share", rows, MENU_FOOT

    def apply(self):
        if self.mode != "off" and not share_storage.valid_selection(self.selection):
            self.app.note("Choose a folder", "Select a folder on the SD card, a USB drive or a home PC before enabling browser access.")
            return
        self.app.save_share(self.mode, self.selection, port=self.port)

    def edit_port(self):
        def staged(value):
            try:
                self.port = valid_share_port(int(value) if value.isascii() and value.isdecimal() else None)
            except Problem as exc:
                self.app.note("Browser port", str(exc))

        self.app.edit("Browser port", "1024-65535. Try 8081, then Apply settings.", 5, staged, str(self.port),
                      digits_only=True)

    def eject(self):
        app, key = self.app, self.selection["volume"]
        def unmount():
            app.task("Unmounting the USB volume.", lambda: share_storage.eject_volume(key),
                     lambda _: app.note("USB volume ejected", "Selected volume unmounted. Eject any other volumes on this drive before unplugging."))

        def confirmed():
            active = app.s if app.live else app.c
            if (active.get("share_folder") or {}).get("volume") == key and active.get("share_mode", "off") != "off":
                self.mode = "off"
                app.save_share("off", active["share_folder"], after=unmount)
            else:
                unmount()
        app.confirm("Eject USB volume?", "File sharing from this volume will stop before it is unmounted.",
                    "Eject", confirmed)

    def select(self, page, index):
        app = self.app
        if page == "share_info":
            if index == len(self.menu(page)[1]) - 1:
                self.setup()
            elif index == 0 and active_url(app.s):
                app.push("share_qr")
            elif index == 1 and active_url(app.s):
                app.note("File share address", active_url(app.s))
            elif index == 3 and app.s.get("share_folder"):
                app.push("share_path")
            elif index >= 4 and app.s.get("share_error"):
                app.note("File share status", app.s["share_error"])
            return
        if page == "share_path" or app.bridge_mode:
            return
        if page in home_share_ui.PAGES:
            self.homes.select(page, index)
            return
        if page == "share_setup":
            if index == 0:
                self.sources()
            elif index == 1:
                self.step(1)
            elif index == 2:
                self.edit_port()
            elif index == 3:
                self.apply()
            elif index == 4:
                self.homes.open()
            elif index == 5 and self.selection.get("volume", "").startswith("usb:"):
                self.eject()
            elif index == 5 and self.selection.get("volume", "").startswith("home:"):
                app.note("Home PC access", "Turn Home VPN on and keep the selected PC online. Uploads and downloads use the Windows folder directly.")
            elif app.s.get("share_error"):
                app.note("File share status", app.s["share_error"])
        elif page == "share_volumes":
            if index < len(self.volumes):
                self.directory({"volume": self.volumes[index].key, "folder": ""}, mount=True)
            elif index == len(self.volumes):
                self.homes.open()
            elif index == len(self.volumes) + 1:
                self.sources()
            elif self.storage_error:
                app.note("SD / USB status", self.storage_error)
        elif index == 0:
            if share_storage.valid_selection(self.location):
                self.choose(self.location)
        else:
            prefix = self.location["folder"]
            name = self.names[index - 1]
            self.directory({**self.location, "folder": prefix + "/" + name if prefix else name})
