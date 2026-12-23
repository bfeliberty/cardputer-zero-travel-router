"""320 x 170 LCD screens. All coordinates are display pixels."""

import textwrap
from functools import lru_cache
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFont

from about_view import about_frame
from style_ui import glyph, setting_row

BG = "#0b111b"
CARD = "#151f2e"
SELECT = "#1c3048"
TEXT = "#f3f7ff"
MUTED = "#acbdd1"
GRAY = "#60748b"
BLUE = "#76baff"
MINT = "#46e3bd"
YELLOW = "#ffcc68"
RED = "#ff8c84"
PURPLE = "#c8acff"
START_TILE = "#137342"
STOP_TILE = "#ad343e"
ACTION_TEXT = "#ffffff"


SCHEMES = {
    "Teal": {BG:"#010908",CARD:"#0d211e",SELECT:"#17473e",TEXT:"#eefaf7",MUTED:"#a7c4bd",
             BLUE:"#8ceade",MINT:"#52e3cc",GRAY:"#718c86"},
    "Amber": {BG:"#0c0903",CARD:"#231d12",SELECT:"#46371c",TEXT:"#fff6e8",MUTED:"#d7c6ab",
              BLUE:"#ffe3aa",MINT:"#ffc66d",GRAY:"#99876c"},
    "Ice blue": {BG:"#03090e",CARD:"#111e2c",SELECT:"#233c54",TEXT:"#eef7ff",MUTED:"#b2c7db",
                 BLUE:"#c4e6ff",MINT:"#a7d7ff",GRAY:"#788da2"},
    "Lavender": {BG:"#090610",CARD:"#1c1727",SELECT:"#392d4e",TEXT:"#f7f2ff",MUTED:"#c8bdd9",
                 BLUE:"#e2d0ff",MINT:"#c9b2ff",GRAY:"#8e819c"},
    "Original": {},
}


def scheme_name(value):
    return value if isinstance(value,str) and value in SCHEMES else "Teal"


@lru_cache(None)
def font(size, bold=False):
    return ImageFont.truetype(
        str(Path(__file__).parent / "fonts" / ("Inter-Bold.ttf" if bold else "Inter-Regular.ttf")), size
    )


def fit(s, f, width):
    s = " ".join(str(s).splitlines())
    if f.getlength(s) <= width:
        return s
    while s and f.getlength(s + "…") > width:
        s = s[:-1]
    return s + "…"


def qrtext(ssid, key):
    def escape(t):
        return "".join(("\\" if ch in '\\;,:"' else "") + ch for ch in t)

    return "WIFI:T:WPA;S:" + escape(ssid) + ";P:" + escape(key) + ";;"


@lru_cache(2)
def qr_image(payload):
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L, border=4, box_size=1)
    q.add_data(payload, optimize=0)
    q.make(fit=True)
    size = q.modules_count + 8
    k = 148 // size
    return q.make_image().convert("RGB").resize((size * k, size * k), Image.Resampling.NEAREST)


def qr(ssid, key):
    return qr_image(qrtext(ssid, key))


class Screen:
    def __init__(self, scheme="Teal"):
        self.palette = SCHEMES[scheme_name(scheme)]
        self.img = Image.new("RGB", (320, 170), self.color(BG))
        self.d = ImageDraw.Draw(self.img)

    def color(self, role):
        return self.palette.get(role, role)

    def txt(self, x, y, s, size=12, color=TEXT, b=False, width=315, right=False):
        f = font(size, b)
        s = fit(s, f, width)
        self.d.text((x, y), s, font=f, anchor="rm" if right else "lm", fill=self.color(color))

    def box(self, x, y, r, b, fill, edge=None, rad=6):
        self.d.rounded_rectangle((x, y, r, b), rad, self.color(fill), self.color(edge))

    def badge(self, y, s, c):
        w = round(font(10, True).getlength(s)) + 14
        self.box(315 - w, y - 8, 315, y + 8, c, rad=8)
        self.txt(308, y, s, 10, BG, True, right=True)

    def icon(self, x, y, kind, color):
        d = self.d
        color = self.color(color)
        if kind == "WAN":
            d.ellipse((x - 9, y - 9, x + 9, y + 9), outline=color, width=2)
            d.ellipse((x - 4, y - 9, x + 4, y + 9), outline=color)
            for i in [-3, 3]:
                d.line((x - 8, y + i, x + 8, y + i), color, 1)
        elif kind == "LAN":
            for r in (5, 10, 15):
                d.arc((x - r, y + 7 - r, x + r, y + 7 + r), 220, 320, fill=color, width=2)
            d.ellipse((x - 1, y + 5, x + 1, y + 7), fill=color)
        elif kind == "ETH":
            self.box(x - 10, y - 8, x + 10, y + 8, None, color, 2)
            for i in range(-6, 7, 4):
                d.line((x + i, y - 4, x + i, y - 1), color, 2)
            d.line((x - 4, y + 4, x + 4, y + 4), color, 2)
        else:
            d.line((x, y - 5, x, y, x - 6, y, x - 6, y + 5), color, 2)
            d.line((x, y, x + 6, y, x + 6, y + 5), color, 2)
            for i, j in [(0, -6), (-6, 5), (6, 5)]:
                self.box(x + i - 2, y + j - 2, x + i + 2, y + j + 2, color, rad=1)

    def header(self, title, tag="", color=MINT):
        symbol = "settings" if title in ("Setup", "Settings", "Router controls", "All settings", "Connection options") else "activity" if title=="My devices" else "router"
        glyph(self.d,symbol,16,12,self.color(MINT))
        self.txt(30, 11, title, 14, TEXT, True, 188)
        if tag:
            self.badge(11, tag, color)

    def foot(self, items):
        self.d.line((5, 150, 314, 150), "#2a394c")
        for x, k, label in items:
            self.txt(x, 160, k, 10, MINT, True)
            self.txt(x + round(font(10, True).getlength(k)) + 4, 160, label, 10, MUTED)

    def lines(self, x, y, text, width, n=6, size=12, color=MUTED, step=17):
        import re

        arr = []
        for part in text.splitlines():
            row = ""
            for unit in re.findall(r"\S+\s*", part):
                if font(size).getlength(row + unit) > width and row:
                    arr.append(row.rstrip())
                    row = ""
                while font(size).getlength(unit) > width:
                    cut = len(unit) - 1
                    while cut > 1 and font(size).getlength(unit[:cut]) > width:
                        cut -= 1
                    arr.append(unit[:cut])
                    unit = unit[cut:]
                row += unit
            if row:
                arr.append(row.rstrip())
        for i, s in enumerate(arr[:n]):
            self.txt(x, y + step * i, s, size, color, width=width)

    def connection_header(self, title, s):
        live = s.get("phase") == "Running"
        state = s.get("message", "") if live else s.get("phase", "Idle")
        color = (
            MINT
            if state == "Online"
            else RED
            if state == "Error"
            else YELLOW
            if live or state != "Idle"
            else MUTED
        )
        tag = state.upper()
        if live and s.get("network_mode") == "bridge":
            color = MINT if s.get("cable") else YELLOW
        elif live and s.get("policy", {}).get("vpn", s.get("vpn")):
            connected = s.get("vpn_state") == "connected"
            tag, color = ("VPN VIA HOME", MINT) if connected else ("VPN BLOCKED", RED)
        self.header(title, tag, color)

    def home(self, a):
        self.connection_header("Travel Router", a.s)
        live = a.s.get("phase") == "Running"
        bridge = a.bridge_mode
        c = a.s if live else a.c
        wan, ap, wired = (c.get(key, "") for key in ("wan", "ap", "wire"))
        if bridge:
            options = "Ethernet bridge"
        else:
            vpn_on = a.active_policy("vpn") if live else c.get("vpn")
            filtering = a.active_policy("ad_block") if live else c.get("ad_block")
            mode = "Home VPN" if vpn_on else "Direct"
            options = mode + (" · AdGuard" if filtering else " · Filter off")
        ready = bool(wan and (ap or wired))
        if live:
            minutes = max(0, c.get("uptime", 0)) // 60
            uptime = f"Running {minutes} min" if minutes else "Running <1 min"
            if ap:
                join = "QR · " + (c.get("ssid") or "Join hotspot")
            else:
                join = "Ethernet · " + (c.get("gateway") or "Private LAN")
            count = len(c.get("clients", []))
            rate = c.get("speed")
            devices = (f"↓ {rate[0]:g}   ↑ {rate[1]:g} Mb/s" if rate and len(rate) == 2
                       else "Waiting for traffic sample")
            tiles = [
                ("Connection info", join, "info", BLUE),
                ("Settings", options, "settings", PURPLE),
                ("Devices & info", devices, "activity", MINT),
                ("Stop connection", uptime, "stop", RED),
            ]
        else:
            source = a.iface(wan) if wan else "Choose input"
            if wan and a.d.get(wan, {}).get("wifi"):
                ssid = a.c.get("network")
                if a.c.get("join") == "current":
                    ssid = a.idle.get("ssid") if a.idle.get("name") == wan else ""
                if ssid:
                    source += " · " + ssid
            outputs = [a.iface(ap)] if ap else []
            if wired:
                outputs.append("Ethernet")
            action = "Review and start" if ready else "Choose input" if not wan else "Choose output"
            if bridge:
                ethernet = a.d.get(wan, {})
                if not ethernet or ethernet.get("wifi"):
                    ready, action = False, "Choose Ethernet input"
                elif not ethernet.get("carrier"):
                    ready, action = False, "Plug in Ethernet"
                elif not a.d.get(ap, {}).get("ap") or wired:
                    ready, action = False, "Choose Wi-Fi output"
            tiles = [
                ("Input", source, "WAN", BLUE),
                ("Output", " + ".join(outputs) or "Choose output", "router", MINT),
                ("Connection options", options, "settings", PURPLE),
                ("Start connection", action, "start", MINT),
            ]
        for index, (title, detail, symbol, accent) in enumerate(tiles):
            x, y = 5 + 157 * (index % 2), 25 + 62 * (index // 2)
            focused = a.pos == index
            action = symbol in ("start", "stop")
            available = live or ready
            panel = SELECT if focused else CARD
            title_ink, detail_ink = TEXT, MUTED
            if action:
                if available:
                    panel = STOP_TILE if live else START_TILE
                    title_ink = detail_ink = accent = ACTION_TEXT
                else:
                    title_ink = detail_ink = accent = MUTED
            self.d.rounded_rectangle(
                (x, y, x + 152, y + 57), radius=7, fill=self.color(panel),
                outline=self.color(TEXT if focused else panel if action and available else GRAY),
                width=3 if focused else 1,
            )
            if focused:
                self.d.rounded_rectangle((x+3, y+3, x+149, y+54), radius=4, outline=self.color(BG))
            ink = self.color(accent)
            cx, cy = x + 18, y + 18
            if symbol == "WAN":
                self.icon(cx, cy, "WAN", accent)
            elif symbol == "start":
                self.d.polygon([(cx - 5, cy - 8), (cx + 8, cy), (cx - 5, cy + 8)], fill=ink)
            elif symbol == "stop":
                self.d.rounded_rectangle((cx - 6, cy - 6, cx + 6, cy + 6), radius=2, fill=ink)
            else:
                glyph(self.d, symbol, cx, cy, ink)
            self.txt(x + 34, cy, title, 13 if action else 12, title_ink, True, width=114)
            if symbol == "activity":
                self.txt(x + 11, y + 33, f"{count} listed", 10, detail_ink, width=132)
                self.txt(x + 11, y + 47, detail, 11, TEXT, True, width=132)
            else:
                self.txt(x + 11, y + 41, detail, 11, detail_ink, width=132)
        self.foot([(5,"F/X Z/C","Move"),(84,"Enter","Open"),(150,"Tab","Map"),
                   (201,"S","Settings"),(255,"E","Exit menu")])

    def dash(self, a):
        s = a.s
        live = s.get("phase") == "Running"
        bridge = a.bridge_mode
        state = s.get("message", "") if live else s.get("phase", "Idle")
        self.connection_header("Connection map", s)
        c = s if live else a.c
        w, h, e = c["wan"], c["ap"], c["wire"]
        u = s.get("waninfo", {}) if live else a.idle
        iw = s["wifi"] if live else a.d.get(w, {}).get("wifi", False)
        ch = u.get("channel", 0)
        label = u.get("ssid", "") if iw else "Ethernet" if w else "No input"
        if bridge:
            label = "Ethernet LAN" if w and not iw else "Choose Ethernet input"
        if not live and not bridge and a.c["join"] != "current":
            label = a.c["network"]
            u = {}
            ch = 0
        desc = [a.iface(w) or "Choose input"]
        if ch:
            desc += ["5 GHz" if ch > 14 else "2.4 GHz"]
        if u.get("ip"):
            desc += [u["ip"]]
        signal = u.get("signal")
        rtext = (
            (signal + " dBm")
            if signal
            else (
                (u["rate"] + " Mb/s")
                if not iw and u.get("rate", "") not in ("", "-1")
                else ("In use" if live else "Input")
            )
        )
        if bridge and live and not s.get("cable"):
            rtext = "No link"
        if live and s.get("recovering"):
            missing = state == "USB lost"
            if missing and s["recovering"] > 65:
                label = "Waiting for USB Wi-Fi"
                desc = ["Allow time for the driver to reconnect"]
            elif missing:
                label = "Replug USB Wi-Fi once"
                desc = ["Unplug for 10s, reconnect, then wait"]
            else:
                label = "Rejoining Wi-Fi"
                desc = ["Waiting for the original network"]
            rtext = str(s["recovering"]) + "s left"
        clients = s.get("clients", []) if live else []

        def count(n):
            num = len([r for r in clients if r["port"] == n and r["status"] != "Lease"])
            return f"{num} device" + ("s" if num != 1 else "")

        band = (
            ("5 GHz" if s.get("channel", 0) > 14 else "2.4 GHz")
            if live
            else ("Shared" if h == w else a.c["band"] + " GHz")
        )
        apdesc = "  ·  ".join([a.iface(h), band, ("ch " + str(s["channel"])) if live else "WPA2"])
        edesc = (
            "  ·  ".join([e, "Cable linked" if s.get("cable") else "No carrier"])
            if live
            else e + "  ·  Private LAN"
        )
        rows = [
            ("ETH" if bridge else "WAN", BLUE, label or "Select Wi-Fi", "  ·  ".join(desc), rtext),
            (
                "LAN",
                MINT,
                c.get("ssid") if h else "Hotspot off",
                apdesc if h else "Choose a hotspot in Output",
                count(h) if h and live else "Wi-Fi" if h else "",
            ),
            (
                "ETH",
                PURPLE,
                "Ethernet" if e else "Ethernet off",
                edesc
                if e
                else "Port used for internet"
                if w and not iw
                else "Choose Ethernet in Output",
                count(e) if e and live else "Wired" if e else "",
            ),
        ]
        if bridge and live:
            detail = "Gateway and DNS from upstream" if s.get("cable") else "Reconnect Ethernet for addressing"
            rows[2] = ("NET", PURPLE, "Network details", detail, "Info")
        elif bridge:
            rows[2] = ("ETH", GRAY, "Wired output off", "Ethernet is the bridge input", "")
        for i, (kind, col, name, detail, side) in enumerate(rows):
            y = [24, 68, 110][i]
            selected = i == a.pos
            if i and not side:
                col = GRAY
            self.box(4, y, 315, y + 37, SELECT if selected else CARD, col if selected else None)
            self.icon(22, y + 13, kind, col)
            self.txt(10, y + 29, kind, 10, col, True)
            self.txt(44, y + 11, name, 13, TEXT if col != GRAY else MUTED, True, 181)
            self.txt(44, y + 27, detail, 11, MUTED, width=264)
            self.txt(307, y + 11, side, 11, col, True, 80, True)
        self.d.line((22, 62, 22, 67), self.color(BLUE), 2)
        self.d.polygon([(18, 64), (25, 64), (22, 67)], fill=self.color(BLUE))
        self.foot(
            [
                (6, "F/X", "Move"),
                (81, "Enter", "Info"),
                (157, "Tab", "Devices"),
                (250, "Esc", "Home"),
            ]
        )

    def settings(self, title, rows, index, disabled):
        self.header(title, f"{index+1} / {len(rows)}")
        self.d.line((7,26,312,26),fill=self.color(GRAY))
        start=max(0,min(index-2,len(rows)-6))
        for j,(label,value,*rest) in enumerate(rows[start:start+6]):
            blocked = bool(disabled(start+j))
            setting_row(self.d,j,label,value,start+j==index,self.color(CARD),self.color(CARD if blocked else SELECT),
                        self.color(GRAY),self.color(GRAY if blocked else MINT),
                        self.color(GRAY if blocked else TEXT),font(12,True),font(12))
        self.foot([(8,"F/X","Move"),(83,"Z/C","Change"),(177,"Enter","Open"),(257,"Esc","Back")])

    def rows(self, title, rows, idx, footer, tag="", color=MINT, disabled=None):
        pos = min(max(-1, idx), max(0, len(rows) - 1))
        self.header(title, tag or f"{pos + 1} / {len(rows)}", color)
        off = max(0, min(pos - 2, len(rows) - 5))
        for i, (k, v, *more) in enumerate(rows[off : off + 5]):
            y = 24 + i * 25
            selected = i + off == pos
            blocked = bool(disabled and disabled(i + off))
            if selected:
                self.box(4, y, 315, y + 23, CARD if blocked else SELECT, GRAY if blocked else BLUE)
            col = GRAY if blocked else more[0] if more else MINT
            valw = min(175, round(font(12, True).getlength(str(v))) + 3)
            self.txt(11, y + 11, k, 12, GRAY if blocked else TEXT if selected else MUTED, selected, 287 - valw)
            self.txt(307, y + 11, v, 12, col, True, valw, True)
        self.foot(footer)

    def devices(self, a):
        rows = a.s.get("clients", [])
        self.header("My devices", str(len(rows)) + " LISTED", BLUE)
        live = a.s.get("phase") == "Running"
        top = 24
        if live:
            rate = a.s.get("speed")
            self.box(4, 24, 315, 46, CARD, rad=4)
            self.txt(10, 35, "ETHERNET" if a.bridge_mode else "UPLINK", 10, MUTED, True)
            if rate and len(rate) == 2:
                self.txt(62, 35, f"Down {rate[0]:g} Mb/s", 12, BLUE, True, width=126)
                self.txt(192, 35, f"Up {rate[1]:g} Mb/s", 12, MINT, True, width=117)
            else:
                self.txt(62, 35, "Waiting for traffic sample", 12, MUTED)
            top = 49
        if not rows:
            self.icon(22, top + 21, "router", MINT)
            self.txt(43, top + 21, "No devices yet", 15, TEXT, True)
            self.lines(
                43,
                top + 44,
                "Devices appear here as they join the Wi-Fi hotspot." if a.bridge_mode else
                "Devices appear here as they join the private network and send traffic.",
                253,
                3,
            )
        pos = min(a.pos, max(0, len(rows) - 1))
        off = max(0, min(pos - 1, len(rows) - 3))
        for i, r in enumerate(rows[off : off + 3]):
            y = top + i * (33 if live else 42)
            wifi = r["port"] == a.s.get("ap")
            unknown = r["port"] == "?"
            col = GRAY if unknown else MINT if wifi else PURPLE
            self.box(
                4, y, 315, y + (31 if live else 38), SELECT if i + off == pos else CARD, BLUE if i + off == pos else None
            )
            self.icon(21, y + 16, "?" if unknown else "LAN" if wifi else "ETH", col)
            connection = "Unknown" if unknown else a.iface(r["port"]) if wifi else "Ethernet"
            connection_width = min(156, round(font(11, True).getlength(connection)) + 2)
            self.txt(42, y + 9, r["name"] or r["mac"], 13, TEXT, True,
                     width=min(198, 306 - 42 - connection_width - 5))
            port_text = r["signal"] + " dBm" if r["signal"] else "" if unknown or wifi else r["port"]
            side_width = min(130, round(font(11).getlength(port_text)) + 2)
            address = r["ip"] or ("IP not observed" if a.bridge_mode else "Awaiting IP")
            self.txt(
                42, y + 23, address + "   ·   " + r["status"], 11, MUTED,
                width=min(203, 306 - 42 - side_width - 5),
            )
            self.txt(
                306,
                y + 9,
                connection,
                11,
                col,
                True,
                width=connection_width,
                right=True,
            )
            self.txt(
                306, y + 23, port_text, 11, MUTED, width=side_width, right=True
            )
        self.foot(
            [(6, "F/X", "Move"), (77, "Enter", "Details"), (167, "I", "Internet"), (260, "Esc", "Back")]
        )

    def join(self, c, *, bridge=False):
        if not c:
            self.header("Join Wi-Fi", "INFO", BLUE)
            self.lines(10, 44, "The join code for this hotspot is unavailable.", 285, color=TEXT)
            self.foot([(8, "Esc", "Back")])
            return
        img = qr(c["ssid"], c["key"])
        m = img.width
        self.img.paste(img, ((154 - m) // 2, (170 - m) // 2))
        self.txt(160, 20, "Join Wi-Fi", 16, MINT, True)
        self.txt(160, 46, "BRIDGED NETWORK" if bridge else "PRIVATE NETWORK", 10, MUTED, True)
        self.lines(160, 63, c["ssid"], 154, 3, 12, TEXT, 15)
        self.txt(160, 111, "WPA2 Personal", 11, MUTED)
        self.txt(160, 134, "Enter   Show key", 12, BLUE, True)
        self.txt(160, 155, "Esc      Back", 11, MUTED)

    def file_share(self, url):
        if not url:
            self.header("File share", "OFFLINE", YELLOW)
            self.lines(10, 48, "The share is no longer available. Check the drive and the File sharing settings.", 293)
            self.foot([(8, "Esc", "Back")])
            return
        img = qr_image(url)
        self.img.paste(img, ((154 - img.width) // 2, (170 - img.height) // 2))
        self.txt(160, 20, "Open file share", 16, MINT, True)
        self.txt(160, 47, "PRIVATE NETWORK", 10, MUTED, True)
        self.lines(160, 66, url, 154, 3, 12, TEXT, 16)
        self.lines(160, 114, "Scan from a connected device.", 150, 2, 11)
        self.txt(160, 155, "Esc      Back", 11, MUTED)

    def render(self, a):
        page = a.page
        if page == "about":
            return about_frame(self.color(BG), self.color(TEXT), self.color(MINT),
                               font(18, True), font(13), font(12))
        if page == "home":
            self.home(a)
        elif page == "map":
            self.dash(a)
        elif page == "devices":
            self.devices(a)
        elif page == "qr":
            self.join(a.join_settings(), bridge=a.bridge_mode)
        elif page == "share_qr":
            self.file_share(a.sharing.url())
        elif page == "key":
            self.header("Wi-Fi password", "PRIVATE", YELLOW)
            for i, line in enumerate(
                textwrap.wrap(
                    a.join_settings().get("key") or "Key unavailable",
                    width=21,
                    drop_whitespace=False,
                    replace_whitespace=False,
                    break_on_hyphens=False,
                )
            ):
                self.txt(9, 44 + i * 23, line, 14, TEXT, True, width=302)
            self.foot([(8, "Esc", "Hide password")])
        elif page == "edit":
            self.header(a.title, str(len(a.value.encode())) + " / " + str(a.limit), BLUE)
            self.txt(10, 47, a.hint, 12, MUTED, width=300)
            self.box(6, 68, 313, 106, SELECT, BLUE)
            v = a.value if not a.secret or a.show else "•" * len(a.value)
            caret = min(a.caret, len(v))
            f = font(15, True)
            start, end = 0, len(v)
            while f.getlength(v[start:caret]) > 281:
                start += 1
            while f.getlength(v[start:end]) > 288:
                end -= 1
            self.txt(14, 87, v[start:end], 15, TEXT, True, width=294)
            caret_x = 14 + round(f.getlength(v[start:caret]))
            self.d.line((caret_x, 78, caret_x, 96), fill=self.color(TEXT), width=1)
            hint = "Password hidden" if a.mask_only else "Tab   Show / hide" if a.secret else "Shift for capitals"
            self.txt(9, 127, hint + "    Sym for symbols", 11, MUTED)
            self.foot([(7, "Enter", "Save"), (102, "Backspace", "Delete"), (250, "Esc", "Cancel")])
        elif page in ("confirm", "notice", "busy"):
            self.header(
                a.title,
                "WAIT" if page == "busy" else "REVIEW" if page == "confirm" else "INFO",
                YELLOW if page == "confirm" else BLUE,
            )
            self.lines(10, 38, a.body, 300, 7, 12, TEXT, 16)
            if page == "confirm":
                self.foot([(7, "Enter", a.accept), (244, "Esc", "Cancel")])
            elif page == "notice":
                self.foot([(8, "Enter / Esc", "Back")])
            else:
                self.foot([(8, "", "Please wait for the operation to finish")])
        else:
            title, items, foot = a.menu()
            if page == "exit_options":
                self.rows(title, items, a.pos, foot, tag="CHOOSE")
            elif page=="setup":
                self.settings(title,items,a.pos,a.disabled_reason)
            elif page in ("input", "output", "options", "connection", "settings", "pick", "share_info", "share_folders", "home_share"):
                self.rows(title,items,a.pos,foot,disabled=a.disabled_reason)
            else:
                self.rows(title, items, a.pos, foot)
        return self.img
