"""Bridge-specific labels on the Cardputer framebuffer."""

import unittest
from unittest.mock import patch

from PIL import ImageColor

from preview import demo
from screen import START_TILE, Screen


class BridgeDisplay(unittest.TestCase):
    def setUp(self):
        self.ui = demo()
        self.ui.c.update(network_mode="bridge", wan="eth0", ap="wlan0", wire="", vpn=True, ad_block=True)
        self.ui.s = {"phase": "Idle"}

    def show(self, page):
        self.ui.root(page)
        labels = []
        draw_text = Screen.txt

        def record(frame, x, y, value, *args, **kwargs):
            labels.append(str(value))
            draw_text(frame, x, y, value, *args, **kwargs)

        with patch.object(Screen, "txt", record):
            image = self.ui.draw()
        self.assertEqual(image.size, (320, 170))
        return image, labels

    def sharing(self):
        self.ui.s = dict(demo().s, network_mode="bridge", message="Bridged", wifi=False,
                         wan="eth0", wire="", cable=True, clients=[], waninfo={"rate": "100"})

    def test_idle_home_shows_bridge_and_cable_requirement(self):
        ready, labels = self.show("home")
        self.assertIn("Ethernet bridge", labels)
        self.assertNotIn("Home VPN", " ".join(labels))
        self.assertNotIn("AdGuard", " ".join(labels))
        self.assertEqual(ready.getpixel((300, 135)), ImageColor.getrgb(START_TILE))
        self.ui.d["eth0"]["carrier"] = False
        unready, labels = self.show("home")
        self.assertIn("Plug in Ethernet", labels)
        self.assertNotEqual(unready.getpixel((300, 135)), ImageColor.getrgb(START_TILE))

    def test_map_depicts_upstream_lan_and_hotspot(self):
        self.sharing()
        # Display a reopened bridge from the service's snapshot.
        self.ui.d = {}
        self.ui.c["network_mode"] = "router"
        _, labels = self.show("map")
        for text in ("Ethernet LAN", "Network details", "Gateway and DNS from upstream", self.ui.s["ssid"]):
            self.assertIn(text, labels)
        self.assertNotIn("Private LAN", " ".join(labels))
        self.assertNotIn("Port used for internet", labels)
        self.ui.s.update(cable=False, message="No Ethernet")
        _, labels = self.show("map")
        self.assertIn("NO ETHERNET", labels)
        self.assertIn("No link", labels)
        self.assertIn("Reconnect Ethernet for addressing", labels)

    def test_devices_distinguish_unobserved_client_ip_from_dhcp_wait(self):
        self.sharing()
        _, labels = self.show("devices")
        self.assertIn("ETHERNET", labels)
        self.assertNotIn("private network", " ".join(labels))
        client = next(r for r in demo().s["clients"] if r["port"] == "wlan0")
        self.ui.s["clients"] = [dict(client, ip="")]
        _, labels = self.show("devices")
        self.assertIn("IP not observed", " ".join(labels))
        self.assertNotIn("Awaiting IP", " ".join(labels))

    def test_wifi_qr_keeps_credentials_but_names_the_network_mode(self):
        bridge, labels = self.show("qr")
        self.assertIn("BRIDGED NETWORK", labels)
        self.ui.c["network_mode"] = "router"
        router, labels = self.show("qr")
        self.assertIn("PRIVATE NETWORK", labels)
        self.assertEqual(bridge.crop((0, 0, 154, 170)).tobytes(), router.crop((0, 0, 154, 170)).tobytes())
