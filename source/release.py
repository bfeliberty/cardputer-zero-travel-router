"""Optional release verification. Requires bashlex, python-debian, zxing-cpp, Pillow and qrcode."""

import ast
import hashlib
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import bashlex
import zxingcpp
from debian.debfile import DebFile
from PIL import Image

from build import DEBIAN_VERSION, PKG, ROOT, VERSION, build
from preview import demo, render
from screen import qrtext


def windows_launcher(out):
    template = ROOT / "packaging" / "Install-on-BFCZ.cmd.in"
    source = template.read_text(encoding="ascii").replace("@PACKAGE@", PKG).replace("@VERSION@", VERSION)
    path = out / "Install-on-BFCZ.cmd"
    path.write_bytes(source.replace("\n", "\r\n").encode("ascii"))
    return path


def release(out):
    out.mkdir(exist_ok=True, parents=True)
    subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=ROOT, check=True)
    path = build(out / PKG)
    launcher = windows_launcher(out)
    preview = out / "TravelRouter-Preview.png"
    render(preview)
    expected = demo().c
    payload = zxingcpp.read_barcode(Image.open(preview).crop((20, 740, 660, 1080)))
    assert payload.text == qrtext(expected["ssid"], expected["key"])
    pkg = DebFile(str(path))
    assert pkg.debcontrol()["Version"] == DEBIAN_VERSION
    archive = pkg.data.tgz()
    lines = pkg.control.get_content("md5sums").decode().splitlines()
    assert len(lines) == sum(m.isfile() for m in archive.getmembers())
    for line in lines:
        md, name = line.split("  ", 1)
        entry = archive.getmember("./" + name)
        assert entry.uid == entry.gid == 0 and entry.mode & 0o022 == 0
        b = archive.extractfile(entry).read()
        assert hashlib.md5(b).hexdigest() == md
        if name.endswith(".py"):
            ast.parse(b, feature_version=(3, 11))
            assert b == (ROOT / Path(name).name).read_bytes().replace(b"\r\n", b"\n")
        if b.startswith(b"#!/bin/sh"):
            assert entry.mode == 0o755
            bashlex.parse(b.decode())
        if name.startswith("etc/sudoers"):
            assert entry.mode == 0o440 and b.endswith(b"\n")
    for n in ["postinst", "postrm", "prerm"]:
        assert pkg.control.tgz().getmember("./" + n).mode == 0o755
        bashlex.parse(pkg.control.get_content(n).decode())
    print("Verified", len(lines), "installed files, shell syntax, QR payload and package control.")
    bundle = out / f"TravelRouter-v{VERSION}-Windows.zip"
    files = [n for n in ROOT.iterdir() if n.is_file() and n.suffix in (".py", ".md")]
    files.extend((ROOT / "packaging").iterdir())
    files.extend((ROOT / "fonts").iterdir())
    files.append(ROOT / "LICENSE-DualRadio")
    files.append(ROOT / "chatgpt-mark.png")
    files.append(ROOT / "Set-Up-Home-Share.ps1")
    project = ROOT.parent
    public_docs = [project / name for name in ("README.md", "LICENSE", "THIRD-PARTY-NOTICES.md")]
    public_docs.extend(sorted(p for p in (project / "docs").rglob("*") if p.is_file()))
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(files):
            z.write(f, "source/" + f.relative_to(ROOT).as_posix())
        for f in [preview, path, launcher]:
            z.write(f, f.name)
        for f in public_docs:
            z.write(f, f.relative_to(project).as_posix())
        z.write(ROOT / "Windows-Home-Share-Setup.md", "Windows-Home-Share-Setup.md")
        z.write(ROOT / "Set-Up-Home-Share.ps1", "Set-Up-Home-Share.ps1")
        z.writestr("SHA256SUMS.txt", hashlib.sha256(path.read_bytes()).hexdigest() + "  " + PKG + "\n")
    with zipfile.ZipFile(bundle) as z:
        assert z.testzip() is None
        assert z.read(PKG) == path.read_bytes()
        assert z.read(launcher.name) == launcher.read_bytes()
        for extra in ("Set-Up-Home-Share.ps1", "Windows-Home-Share-Setup.md"):
            assert z.read(extra) == z.read("source/" + extra)
        assert f'set "PKG={PKG}"'.encode("ascii") in z.read(launcher.name)
        assert b"Install-on-BFCZ.cmd" in z.read("README.md")
        assert f"# Travel Router {VERSION} for Cardputer Zero".encode() in z.read("source/README.md")
        assert PKG.encode() in z.read("source/README.md")
        for f in files:
            assert z.read("source/" + f.relative_to(ROOT).as_posix()) == f.read_bytes()
        with tempfile.TemporaryDirectory() as temp:
            unpacked = Path(temp)
            for name in z.namelist():
                if name.startswith("source/") or name in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
                    z.extract(name, unpacked)
            rebuilt = unpacked / PKG
            subprocess.run([sys.executable, "build.py", str(rebuilt)], cwd=unpacked / "source", check=True)
            assert rebuilt.read_bytes() == path.read_bytes(), "The bundled source must recreate the Debian package"
    checksums = out / "SHA256SUMS.txt"
    checksums.write_bytes("".join(
        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in (path, bundle)
    ).encode("ascii"))
    for f in [path, bundle, checksums]:
        print(f.name, f.stat().st_size, hashlib.sha256(f.read_bytes()).hexdigest())


if __name__ == "__main__":
    release(Path(sys.argv[1] if len(sys.argv) > 1 else "dist").resolve())
