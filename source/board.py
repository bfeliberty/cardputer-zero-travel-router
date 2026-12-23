# LCD and keyboard adapted from DualRadio 1.4.2
# Copyright (c) 2026 Ricardo (RIAL0), MIT. See LICENSE-DualRadio.
import glob
import os
import select
import struct
import time
from pathlib import Path

from PIL import Image

try:
    import fcntl
except ImportError:  # The release builder also renders previews on Windows.
    fcntl = None

try:
    import numpy as np
except ImportError:
    np = None
W, H = 320, 170
BG = (0, 0, 0)
LONG_PRESS_S = 3.0
EV_FMT = "llHHi"
EV_SIZE = struct.calcsize(EV_FMT)
KEY_ESC, KEY_BACKSPACE, KEY_TAB, KEY_ENTER, KEY_KPENTER = 1, 14, 15, 28, 96
KEY_LEFTSHIFT, KEY_RIGHTSHIFT, KEY_CAPSLOCK = 42, 54, 58
KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT = 103, 108, 105, 106
KEY_PAGEUP, KEY_PAGEDOWN, KEY_HOME, KEY_END = 104, 109, 102, 107
KEY_DELETE = 111
_BASE = {
    2: "1",
    3: "2",
    4: "3",
    5: "4",
    6: "5",
    7: "6",
    8: "7",
    9: "8",
    10: "9",
    11: "0",
    12: "-",
    13: "=",
    16: "q",
    17: "w",
    18: "e",
    19: "r",
    20: "t",
    21: "y",
    22: "u",
    23: "i",
    24: "o",
    25: "p",
    26: "[",
    27: "]",
    30: "a",
    31: "s",
    32: "d",
    33: "f",
    34: "g",
    35: "h",
    36: "j",
    37: "k",
    38: "l",
    39: ";",
    40: "'",
    41: "`",
    43: "\\",
    44: "z",
    45: "x",
    46: "c",
    47: "v",
    48: "b",
    49: "n",
    50: "m",
    51: ",",
    52: ".",
    53: "/",
    57: " ",
    55: "*",
    71: "7",
    72: "8",
    73: "9",
    74: "-",
    75: "4",
    76: "5",
    77: "6",
    78: "+",
    79: "1",
    80: "2",
    81: "3",
    82: "0",
    83: ".",
}
_SHIFT = {
    "1": "!",
    "2": "@",
    "3": "#",
    "4": "$",
    "5": "%",
    "6": "^",
    "7": "&",
    "8": "*",
    "9": "(",
    "0": ")",
    "-": "_",
    "=": "+",
    "[": "{",
    "]": "}",
    ";": ":",
    "'": '"',
    "`": "~",
    "\\": "|",
    ",": "<",
    ".": ">",
    "/": "?",
}
_KEYPAD = {55, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83}
# The TCA8418 driver selects the Sym layer before emitting EV_KEY. Both
# M5Stack keycode sets have been shipped. Entries pair their codes by legend.
# Several of the low codes mean something else on a standard USB keyboard.
_SYMBOL_LEGENDS = {
    "exclam": ("!", 26, 183), "at": ("@", 27, 184),
    "numbersign": ("#", 39, 185), "dollar": ("$", 40, 186),
    "percent": ("%", 41, 187), "asciicircum": ("^", 43, 188),
    "ampersand": ("&", 51, 189), "asterisk": ("*", 52, 190),
    "parenleft": ("(", 53, 191), "parenright": (")", 94, 192),
    "asciitilde": ("~", 55, 193), "grave": ("`", 69, 194),
    "underscore": ("_", 70, 212), "minus": ("-", 71, 196),
    "plus": ("+", 72, 195), "equal": ("=", 73, 209),
    "bracketleft": ("[", 74, 201), "bracketright": ("]", 75, 202),
    "braceleft": ("{", 76, 199), "braceright": ("}", 77, 200),
    "semicolon": (";", 79, 211), "colon": (":", 80, 210),
    "apostrophe": ("'", 81, 216), "quotedbl": ('"', 82, 217),
    "less": ("<", 83, 214), "greater": (">", 85, 215),
    "backslash": ("\\", 86, 198), "bar": ("|", 89, 233),
    "comma": (",", 90, 231), "period": (".", 91, 232),
    "slash": ("/", 92, 197), "question": ("?", 93, 213),
}
SYMBOL_KEYMAP = Path("/usr/share/keymaps/tca8418_keypad_m5stack_keymap.map")
INTERNAL_KEYBOARDS = ("/dev/input/by-path/platform-3f804000.i2c-event", "/dev/input/cardputer-zero-internal")
EVIOCGRAB = 0x40044590


def cardputer_symbols(path):
    symbols = {code: char for char, low, high in _SYMBOL_LEGENDS.values() for code in (low, high)}
    try:
        lines = path.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return symbols
    for line in lines:
        fields = line.partition("#")[0].split()
        if len(fields) < 4 or fields[0] != "keycode" or fields[2] != "=" or not fields[1].isdecimal():
            continue
        code = int(fields[1])
        legend = fields[3]
        # One earlier image used 54 (otherwise right Shift) for the closing parenthesis.
        if legend in _SYMBOL_LEGENDS and (code in symbols or (code == KEY_RIGHTSHIFT and legend == "parenright")):
            symbols[code] = _SYMBOL_LEGENDS[legend][0]
    return symbols


def is_internal_keyboard(real):
    if real in {os.path.realpath(path) for path in INTERNAL_KEYBOARDS}:
        return True
    # Some images expose only /dev/input/eventN. The event number can change
    # when a USB keyboard is attached, so use the kernel's input device name.
    try:
        name = (Path("/sys/class/input") / Path(real).name / "device/name").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return name.strip().lower().startswith("tca8418")


class Backlight:
    """Keep wake gestures available to the user while we own the keyboard."""

    def __init__(self, root=Path("/sys/class/backlight/backlight")):
        self.root = root
        self.level = self.last_visible = self.lit_at = None
        self.next_sample = 0
        self.sample()

    def sample(self, force=False):
        now = time.monotonic()
        if not force and now < self.next_sample:
            return
        self.next_sample = now + 0.25
        try:
            level = int((self.root / "brightness").read_text())
        except (OSError, ValueError):
            return
        if level > 0:
            if self.level == 0:
                self.lit_at = time.time()
            self.last_visible = level
        self.level = level

    def wake_press(self, stamp):
        self.sample(force=True)
        if self.level != 0:
            # ZeroPower can wake via IRQ before we read the triggering press.
            woke = self.lit_at is not None and stamp <= self.lit_at
            self.lit_at = None
            return woke
        try:
            level = self.last_visible or max(1, int((self.root / "max_brightness").read_text()) // 2)
            (self.root / "brightness").write_text(str(level) + "\n")
            self.level = self.last_visible = level
        except (OSError, ValueError):
            pass
        self.lit_at = None
        return True


class Key:
    __slots__ = ("char", "code", "pressed", "repeat", "shift", "stamp")

    def __init__(self, code, char, down=True, shift=False, stamp=None, repeat=False):
        self.pressed, self.shift, self.stamp = down, shift, stamp
        self.code, self.char = code, char
        self.repeat = repeat

    @property
    def c(self):
        return (self.char or "").lower()

    # Cardputer arrows without Fn: F up, X down, Z left, C right (j/k kept as aliases)
    def up(self):
        return self.code == KEY_UP or self.c in ("f", "k")

    def down(self):
        return self.code == KEY_DOWN or self.c in ("x", "j")

    def left(self):
        return self.code == KEY_LEFT or self.c == "z"

    def right(self):
        return self.code == KEY_RIGHT or self.c == "c"

    def enter(self):
        return self.code in (KEY_ENTER, KEY_KPENTER)

    def esc(self):
        return self.code == KEY_ESC


class Keyboard:
    def __init__(self):
        self.fds, seen = [], set()
        self.internal_fds = set()
        self.grabbed_fd = None
        self.backlight = None
        self.wake_keys = set()
        preferred = [os.environ.get("TRAVELROUTER_INPUT", ""), *INTERNAL_KEYBOARDS]
        for p in preferred + sorted(glob.glob("/dev/input/event*")):
            if not p:
                continue
            real = os.path.realpath(p)
            if real in seen or not os.path.exists(real):
                continue
            seen.add(real)
            try:
                self.fds.append(os.open(real, os.O_RDONLY | os.O_NONBLOCK))
            except OSError:
                continue
            if is_internal_keyboard(real):
                self.internal_fds.add(self.fds[-1])
            if p in preferred:
                # APPLaunch has a separate reader that terminates external apps
                # on a three-second Esc hold. Own only its built-in keyboard.
                if fcntl and self.fds[-1] in self.internal_fds:
                    try:
                        fcntl.ioctl(self.fds[-1], EVIOCGRAB, 1)
                    except OSError:
                        pass
                    else:
                        self.grabbed_fd = self.fds[-1]
                        self.backlight = Backlight()
                break
        self.symbols = cardputer_symbols(SYMBOL_KEYMAP) if self.internal_fds else {}
        self.shift = self.caps = False
        self.down_keys = set()
        self.dropped = set()
        
    def poll(self, timeout):
        out = []
        if self.backlight:
            self.backlight.sample()
        if not self.fds:
            time.sleep(timeout)
            return out
        try:
            ready, _, _ = select.select(self.fds, [], [], timeout)
        except (OSError, ValueError):
            return out
        for fd in ready:
            try:
                data = os.read(fd, EV_SIZE * 64)
            except OSError:
                continue
            for off in range(0, len(data) - EV_SIZE + 1, EV_SIZE):
                seconds, micros, et, code, val = struct.unpack(EV_FMT, data[off : off + EV_SIZE])
                if et == 0 and code == 3:  # evdev lost input; cancel the pending hold
                    self.dropped.add(fd)
                    self.down_keys = {key for key in self.down_keys if key[0] != fd}
                    self.shift = self._shift_held()
                    self.wake_keys.clear()
                    out.append(Key(-1, None))
                    continue
                if fd in self.dropped:
                    if et == 0 and code == 0:  # first SYN_REPORT after SYN_DROPPED
                        self.dropped.remove(fd)
                    continue
                if et != 1:
                    continue
                if self.wake_keys:
                    if val == 0:
                        self.wake_keys.discard(code)
                    else:
                        self.wake_keys.add(code)
                    continue
                if self.backlight and val == 1 and self.backlight.wake_press(seconds + micros / 1_000_000):
                    self.wake_keys = {held for _, held in self.down_keys} | {code}
                    self.down_keys.clear()
                    self.shift = False
                    out.append(Key(-1, None))
                    continue
                key = (fd, code)
                if val == 0:
                    self.down_keys.discard(key)
                elif val == 1:
                    if key in self.down_keys:
                        continue
                    self.down_keys.add(key)
                symbol = self.symbols.get(code) if fd in self.internal_fds else None
                if symbol is not None:
                    if val == 1:
                        out.append(Key(code, symbol, shift=self.shift))
                elif code in (KEY_LEFTSHIFT, KEY_RIGHTSHIFT):
                    self.shift = self._shift_held()
                elif code == KEY_CAPSLOCK:
                    if val == 1:
                        self.caps = not self.caps
                elif code == KEY_ESC:
                    if val == 0 and any(held == KEY_ESC for _, held in self.down_keys):
                        continue
                    if val in (0, 1):
                        out.append(Key(code, None, bool(val), self.shift, seconds + micros / 1_000_000))
                elif val == 1 or (val == 2 and code in (KEY_UP, KEY_DOWN, KEY_BACKSPACE)):
                    out.append(Key(code, self._char(code), shift=self.shift, repeat=(val == 2)))
        return out

    def _shift_held(self):
        return any(code in (KEY_LEFTSHIFT, KEY_RIGHTSHIFT)
                   and not (fd in self.internal_fds and code in self.symbols)
                   for fd, code in self.down_keys)

    def _char(self, code):
        c = _BASE.get(code)
        if c is None:
            return None
        if code in _KEYPAD:
            return c
        if c.isalpha():
            return c.upper() if self.shift != self.caps else c
        return _SHIFT.get(c, c) if self.shift else c

    def close(self):
        if self.grabbed_fd is not None:
            try:
                fcntl.ioctl(self.grabbed_fd, EVIOCGRAB, 0)
            except OSError:
                pass
            self.grabbed_fd = None
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds.clear()


# ================================================================ framebuffer
def find_fb():
    env = os.environ.get("TRAVELROUTER_FB") or os.environ.get("LV_LINUX_FBDEV_DEVICE")
    if env:
        return env
    try:
        with open("/proc/fb") as f:
            for line in f:
                parts = line.split(None, 1)
                if len(parts) == 2 and "st7789" in parts[1].lower():
                    return f"/dev/fb{parts[0]}"
    except OSError:
        pass
    for dev in sorted(glob.glob("/sys/class/graphics/fb*")):
        try:
            with open(os.path.join(dev, "virtual_size")) as f:
                if f.read().strip() in ("320,170", "170,320"):
                    return "/dev/" + os.path.basename(dev)
        except OSError:
            continue
    return "/dev/fb0"


class Framebuffer:
    def __init__(self, path):
        self.path = path
        sysd = f"/sys/class/graphics/{os.path.basename(path)}"

        def rd(n, d):
            try:
                with open(os.path.join(sysd, n)) as f:
                    return f.read().strip()
            except OSError:
                return d

        vw, vh = (int(x) for x in rd("virtual_size", f"{W},{H}").split(","))
        self.fw, self.fh = vw, vh
        self.bpp = int(rd("bits_per_pixel", "16"))
        self.rotate = (vw, vh) == (H, W)
        self.stride = int(rd("stride", str(vw * self.bpp // 8)))
        self.f = open(path, "r+b", buffering=0)  # noqa: SIM115 - framebuffer is closed by the event loop

    def show(self, img):
        if self.rotate:
            img = img.transpose(Image.Transpose.ROTATE_90)
        if img.size != (self.fw, self.fh):
            c = Image.new("RGB", (self.fw, self.fh), BG)
            c.paste(img, (0, 0))
            img = c
        row = self.fw * self.bpp // 8
        if self.bpp == 16:
            if np is not None:
                a = np.asarray(img, dtype=np.uint16)
                raw = (
                    (((a[:, :, 0] & 0xF8) << 8) | ((a[:, :, 1] & 0xFC) << 3) | (a[:, :, 2] >> 3))
                    .astype("<u2")
                    .tobytes()
                )
            else:
                buf = bytearray(self.fw * self.fh * 2)
                for i, (r, g, b) in enumerate(img.getdata()):
                    v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
                    buf[2 * i], buf[2 * i + 1] = v & 0xFF, v >> 8
                raw = bytes(buf)
        else:
            raw = img.convert("RGBA").tobytes("raw", "BGRA")
        if self.stride != row:
            pad = b"\x00" * (self.stride - row)
            raw = b"".join(raw[y * row : (y + 1) * row] + pad for y in range(self.fh))
        self.f.seek(0)
        self.f.write(raw)

    def close(self):
        try:
            self.show(Image.new("RGB", (W, H), (0, 0, 0)))
            self.f.close()
        except OSError:
            pass


# ================================================================ drawing helpers
