"""Deterministic, offline UI sample. No hardware probes or network activity."""

import sys
from pathlib import Path

from PIL import Image

from app import App
from core import choice, merge_clients


def demo():
    d = {}
    for n, kind, driver, phy in [
        ("wlan0", "Built-in", "brcmfmac", "phy0"),
        ("wlan1", "USB", "aic8800_fdrv", "phy1"),
        ("eth0", "Ethernet", "smsc95xx", ""),
    ]:
        d[n] = {
            "kind": kind,
            "wifi": bool(phy),
            "phy": phy,
            "ap": bool(phy),
            "both": phy == "phy0",
            "driver": driver,
            "carrier": True,
            "dual": phy == "phy1",
            "channels": {1: 2412, 6: 2437, 11: 2462, 36: 5180},
            "mac": "02:12:34:56:00:0" + str(len(d)),
        }
    c = choice(d)
    c.update(ssid="Travel Hotspot", key="Example1584Wifi", wire="eth0")
    clients = merge_clients(
        "wlan0",
        "eth0",
        "Station 0a:a1:22:33:44:55 (on wlan0)\n\tsignal: -47 dBm\n\ttx bitrate: 65.0 MBit/s\n\tconnected time: 82 seconds\nStation 3a:42:24:15:16:17 (on wlan0)\n\tsignal: -61 dBm",
        "02:11:22:33:44:55 dev eth0 master tr-lan",
        "192.168.73.20 lladdr 02:11:22:33:44:55 REACHABLE",
        "0 02:11:22:33:44:55 192.168.73.20 Laptop *\n0 0a:a1:22:33:44:55 192.168.73.21 Phone *\n0 3a:42:24:15:16:17 192.168.73.22 Tablet *",
        100,
    )
    u = {
        "name": "wlan1",
        "ip": "10.24.6.82",
        "ssid": "Harbor Hotel",
        "channel": 36,
        "signal": "-52",
        "rate": "433.3",
        "bssid": "02:22:33:44:55:66",
        "mode": "managed",
        "carrier": True,
    }
    s = {
        "phase": "Running",
        "message": "Online",
        "wan": "wlan1",
        "ap": "wlan0",
        "source": "wlan0",
        "wire": "eth0",
        "ssid": c["ssid"],
        "channel": 6,
        "waninfo": u,
        "clients": clients,
        "gateway": "192.168.73.1",
        "upstream": "10.24.6.1",
        "speed": [12.6, 1.4],
        "cable": True,
        "uptime": 1580,
        "wifi": True,
    }
    return App(d, c, u, s)


def render(dest):
    a = demo()
    a.s = {"phase": "Idle"}
    a.root("home", 3)
    frames = [a.draw()]
    a = demo()
    for page in ["home", "map", "devices"]:
        a.root(page)
        frames.append(a.draw())
    # Keep the join code in row three, left column for the release decoder.
    a.s = {"phase": "Idle"}
    a.root("qr")
    frames.append(a.draw())
    a = demo()
    for page in ["connection", "settings"]:
        a.root(page)
        frames.append(a.draw())
    # Show how a wired input reserves this single Ethernet port.
    a.s = {"phase": "Idle"}
    a.c.update(wan="eth0", wire="")
    a.root("output", 1)
    frames.append(a.draw())
    wall = Image.new("RGB", (670, 10 + ((len(frames) + 1) // 2) * 180), "#26374a")
    for i, im in enumerate(frames):
        wall.paste(im, (10 + (i % 2) * 330, 10 + (i // 2) * 180))
    wall.resize((wall.width * 2, wall.height * 2), Image.Resampling.NEAREST).save(dest)


if __name__ == "__main__":
    render(Path(sys.argv[1] if len(sys.argv) > 1 else "TravelRouter-Preview.png"))
