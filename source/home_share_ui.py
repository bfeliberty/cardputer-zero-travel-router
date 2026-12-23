"""On-device setup of Windows share profiles. Only profile IDs enter router settings."""

import home_profiles
from core import Problem
from screen import BLUE, MINT, MUTED, YELLOW

PAGES = ("home_shares", "home_share", "home_share_edit")
FOOT = [(7, "F/X", "Move"), (115, "Enter", "Select"), (250, "Esc", "Back")]
FIELDS = (
    ("label", "Profile name", "A name for this PC folder", 64),
    ("ip", "Tailscale IPv4", "PC address (100.x.x.x)   Sym + key marked .", 15),
    ("share", "Windows share name", "Name in Windows folder sharing", 80),
    ("username", "Windows username", "PC\\user    Sym + key marked \\", 200),
    ("password", "Password", "Windows account password", 512),
)


class HomeShares:
    def __init__(self, sharing):
        self.sharing = sharing
        self.app = sharing.app
        self.records = []
        self.record = {}
        self.clear_draft()

    def clear_draft(self):
        self.draft = {}
        self.password = ""

    def refresh(self):
        self.records = home_profiles.list_profiles()

    def open(self):
        self.refresh()
        self.app.push("home_shares")

    def label(self, volume):
        return next((r["label"] for r in self.records if "home:" + r["id"] == volume), "Home PC")

    def menu(self, page):
        if page == "home_shares":
            rows = [(r["label"], "Unreadable" if r.get("unreadable") else r["share"],
                     YELLOW if r.get("unreadable") else MINT) for r in self.records]
            rows.extend([("Add PC share", "New profile", BLUE), ("Home PC setup", "Help", MUTED)])
            return "Saved PC shares", rows, FOOT
        if page == "home_share":
            delete_row = ("Delete profile", "Delete", YELLOW)
            if self.record.get("unreadable"):
                return self.record["label"], [delete_row], FOOT
            return self.record["label"], [
                ("Use this folder", self.record["share"], MINT),
                ("Edit connection", self.record["ip"], BLUE),
                delete_row,
                ("Home PC setup", "Help", MUTED),
            ], FOOT
        rows = [(title, self.draft.get(field) or "Enter", BLUE) for field, title, _, _ in FIELDS[:-1]]
        password_state = "Entered" if self.password else "Saved" if self.draft.get("id") else "Enter"
        rows.extend([("Password", password_state, BLUE), ("Save profile", "Save", MINT)])
        return "PC share settings", rows, FOOT

    def in_use(self, ident, *, verify=False):
        return bool(ident and self.app.home_share_in_use("home:" + ident, verify=verify))

    def disabled(self, page, index):
        if page == "home_share" and index == 1 and self.in_use(self.record["id"]):
            return "Stop file sharing first"
        return ""

    def editable(self, ident):
        if self.in_use(ident, verify=True):
            self.app.note("Folder is in use", "Turn file sharing off and apply the change before editing this profile.")
            return False
        return True

    def editor(self, record):
        if not self.editable(record.get("id")):
            return
        self.clear_draft()
        self.draft = record.copy()
        self.app.push("home_share_edit")

    def save(self):
        if not self.editable(self.draft.get("id")):
            return
        try:
            saved = home_profiles.save_profile(self.draft, self.password or None)
        except Problem as exc:
            self.app.note("Check PC profile", str(exc))
            return
        self.app.back()
        self.refresh()
        self.record = saved
        if self.app.page == "home_shares":
            self.app.pos = next((i for i, r in enumerate(self.records) if r["id"] == saved["id"]), 0)
            self.app.push("home_share")

    def remove(self):
        ident = self.record["id"]

        def deleted():
            self.records = [r for r in self.records if r["id"] != ident]
            self.record = {}
            if self.sharing.selection.get("volume") == "home:" + ident:
                self.sharing.selection = {}
                self.sharing.mode = "off"
            self.app.back()
            self.app.pos = min(self.app.pos, len(self.records))

        self.app.confirm_home_profile_delete(self.record, deleted)

    def set_field(self, field, value):
        if field == "password":
            self.password = value
        else:
            self.draft[field] = value.strip()

    def select(self, page, index):
        if page == "home_shares":
            if index < len(self.records):
                self.record = self.records[index]
                self.app.push("home_share")
                return
            if index == len(self.records):
                self.editor({})
                return
        elif page == "home_share":
            if self.record.get("unreadable"):
                if index == 0:
                    self.remove()
                return
            if index == 0:
                self.sharing.choose({"volume": "home:" + self.record["id"], "folder": ""})
                return
            if index == 1:
                self.editor(self.record)
                return
            if index == 2:
                self.remove()
                return
        elif page == "home_share_edit":
            if index == len(FIELDS):
                self.save()
            else:
                field, title, hint, limit = FIELDS[index]
                secret = field == "password"
                if secret and self.draft.get("id"):
                    hint = "Blank keeps saved password for this login"
                self.app.edit(title, hint, limit, lambda value: self.set_field(field, value),
                              "" if secret else self.draft.get(field, ""), secret=secret, mask_only=secret)
            return
        self.app.note("Home PC setup", "Share a folder in Windows. Add its share name, the PC's Tailscale IPv4 and a Windows login with access. Turn Home VPN on and keep the PC online while sharing.")
