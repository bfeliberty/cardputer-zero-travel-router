"""Rebuild with Python 3.11+ and Pillow. The Debian archive is architecture independent."""

import gzip
import hashlib
import sys
import tarfile
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from core import DEBIAN_VERSION, VERSION

ROOT = Path(__file__).resolve().parent
PKG = f"travelrouter_{DEBIAN_VERSION}_all.deb"
CONTROL = f"""Package: travelrouter
Version: {DEBIAN_VERSION}
Architecture: all
Section: net
Priority: optional
Maintainer: Travel Router <travelrouter@localhost>
Depends: python3 (>= 3.11), python3-pil (>= 9.2), python3-qrcode, python3-dbus, iproute2, iw, network-manager, dnsmasq-base, hostapd, nftables, curl, sudo, systemd, util-linux, udisks2, cifs-utils
Recommends: python3-numpy
Suggests: tailscale
Description: Private Wi-Fi and Ethernet router for Cardputer Zero
 On-device controls for a temporary travel network with IPv4 sharing,
 browser access to a selected folder, client status, and Wi-Fi QR codes.
"""


def icon(size):
    im = Image.new("RGBA", (400, 400))
    d = ImageDraw.Draw(im)
    mint = "#46e3bd"
    blue = "#76baff"
    fg = "#ecf6ff"
    d.rounded_rectangle((6, 6, 393, 393), 82, "#101c2d", mint, 9)
    for r in (55, 105, 155):
        d.arc((200 - r, 204 - r, 200 + r, 204 + r), 222, 318, fill=blue, width=23)
    d.ellipse((182, 185, 218, 221), fill=fg)
    d.rounded_rectangle((86, 249, 314, 337), 23, mint)
    for x in (114, 151, 188):
        d.ellipse((x, 284, x + 18, 302), fill="#101c2d")
    d.rounded_rectangle((241, 278, 288, 308), 5, "#101c2d")
    b = BytesIO()
    im.resize((size, size), Image.Resampling.LANCZOS).save(b, format="PNG")
    return b.getvalue()


def archive(data):
    out = BytesIO()
    with tarfile.open(mode="w", fileobj=out, format=tarfile.GNU_FORMAT) as tar:
        paths = set()
        for path in data:
            parts = path.split("/")
            paths.update("/".join(parts[:i]) for i in range(1, len(parts)))
        for path in sorted(paths) + sorted(data):
            ti = tarfile.TarInfo("./" + path)
            ti.uname = ti.gname = "root"
            if path in paths:
                ti.mode = 0o755
                ti.type = tarfile.DIRTYPE
                tar.addfile(ti)
            else:
                content, ti.mode = data[path]
                ti.size = len(content)
                tar.addfile(ti, BytesIO(content))
    return gzip.compress(out.getvalue(), mtime=0)


def build(dest):
    data = {}
    base = "usr/lib/travelrouter/"
    launch = "usr/share/APPLaunch/"

    def put(src, path, mode=0o644):
        b = (ROOT / src).read_bytes()
        if not src.endswith((".ttf", ".png")):
            b = b.replace(b"\r\n", b"\n")
        data[path] = (b, mode)

    for n in [
        "app.py", "core.py", "router.py", "vpn.py", "live_control.py", "network_return.py",
        "share_storage.py", "share_web.py", "share_ui.py", "share_service.py",
        "home_profiles.py", "home_storage.py", "home_share_ui.py", "home_relay.py",
        "check.py", "screen.py", "board.py", "style_ui.py", "about_view.py", "chatgpt-mark.png",
    ]:
        put(n, base + n)
    for n in ["Inter-Regular.ttf", "Inter-Bold.ttf", "LICENSE-Inter.txt", "Apache-2.0.txt"]:
        put("fonts/" + n, base + "fonts/" + n)
    for n in ["README.md", "Windows-Home-Share-Setup.md", "LICENSE-DualRadio"]:
        put(n, "usr/share/doc/travelrouter/" + n)
    put("../LICENSE", "usr/share/doc/travelrouter/LICENSE")
    put("../THIRD-PARTY-NOTICES.md", "usr/share/doc/travelrouter/THIRD-PARTY-NOTICES.md")
    put("packaging/travelrouter.desktop", launch + "applications/travelrouter.desktop")
    put("packaging/travelrouter.service", "usr/lib/systemd/system/travelrouter.service")
    put(
        "packaging/travelrouter-vpn-restore.service",
        "usr/lib/systemd/system/travelrouter-vpn-restore.service",
    )
    put("packaging/travelrouter.sudoers", "etc/sudoers.d/travelrouter", 0o440)
    put("packaging/launch", base + "launch", 0o755)
    for n in ("travelrouter", "travelrouter-check"):
        put("packaging/" + n, "usr/bin/" + n, 0o755)
    for n, size in [("", 100), ("_100", 100), ("_80", 80)]:
        data[launch + "share/images/travelrouter" + n + ".png"] = (icon(size), 0o644)
    sums = "".join(hashlib.md5(b).hexdigest() + "  " + p + "\n" for p, (b, _) in sorted(data.items()))
    control = {"control": (CONTROL.encode(), 0o644), "md5sums": (sums.encode(), 0o644)}
    for name in ("postinst", "prerm", "postrm"):
        control[name] = ((ROOT / "packaging" / name).read_bytes().replace(b"\r\n", b"\n"), 0o755)
    with dest.open("wb") as out:
        out.write(b"!<arch>\n")
        for n, b in (
            ("debian-binary", b"2.0\n"),
            ("control.tar.gz", archive(control)),
            ("data.tar.gz", archive(data)),
        ):
            head = f"{n + '/':16s}{0:<12d}{0:<6d}{0:<6d}{'100644':8s}{len(b):<10d}" + chr(96) + "\n"
            out.write(head.encode() + b + b"\n" * (len(b) % 2))
    return dest


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / PKG))
