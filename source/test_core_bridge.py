import unittest
from unittest.mock import patch

import core
from preview import demo


class BridgePlans(unittest.TestCase):
    def setUp(self):
        sample = demo()
        self.devices = sample.d
        self.private = sample.c.copy()
        self.bridge = dict(self.private, network_mode="bridge", wan="eth0", ap="wlan0", wire="")

    def test_old_config_and_new_default_both_use_private_router(self):
        self.assertEqual(core.choice(self.devices)["network_mode"], "router")
        self.private.pop("network_mode", None)
        self.assertTrue(core.validate(self.private, self.devices))
        with self.assertRaises(core.Problem):
            core.validate(dict(self.private, network_mode="wds"), self.devices)

    def test_suggest_connected_ethernet_and_ap_capable_radio(self):
        self.devices["eth1"] = dict(self.devices["eth0"])
        self.devices["eth0"]["carrier"] = False
        self.devices["wlan0"]["ap"] = False
        self.assertEqual(core.bridge_roles(self.devices, self.private),
                         {"wan": "eth1", "ap": "wlan1", "wire": ""})
        selected = {"wan": "eth0", "ap": "wlan1", "wire": ""}
        self.assertEqual(core.bridge_roles(self.devices, selected), selected)
        self.assertEqual(core.bridge_roles({}, self.private), {"wan": "", "ap": "", "wire": ""})

    def test_bridge_requires_wired_input_and_hotspot_only(self):
        self.assertTrue(core.validate(self.bridge, self.devices))
        for change in ({"wan": "wlan1"}, {"wan": ""}, {"ap": ""}, {"ap": "eth0"}, {"wire": "eth0"},
                       {"join": "open"}, {"key": "short"}):
            with self.subTest(change=change), self.assertRaises(core.Problem):
                core.validate(self.bridge | change, self.devices)
        self.devices["wlan0"]["ap"] = False
        with self.assertRaises(core.Problem):
            core.validate(self.bridge, self.devices)

    def test_bridge_can_start_with_remembered_private_settings(self):
        self.assertTrue(core.validate(self.bridge | {"vpn": True, "exit_node": "", "ad_block": True}, self.devices))
        with self.assertRaises(core.Problem):
            core.validate(self.private | {"vpn": True, "exit_node": ""}, self.devices)

    def test_only_hotspot_mac_addresses_appear_as_bridged_clients(self):
        client, gateway, expired = ("02:11:22:33:44:55", "02:22:33:44:55:66", "02:33:44:55:66:77")
        station = f"Station {client} (on wlan0)\n\tsignal: -42 dBm"
        fdb = f"{client} dev wlan0 master tr-lan\n{gateway} dev eth0 master tr-lan"
        neighbors = f"10.1.1.50 lladdr {client} REACHABLE\n10.1.1.1 lladdr {gateway} REACHABLE"
        leases = f"0 {expired} 192.168.73.25 Former-client *"
        result = core.merge_clients("wlan0", "", station, fdb, neighbors, leases, 100, bridged=True)
        self.assertEqual([(r["mac"], r["ip"]) for r in result], [(client, "10.1.1.50")])
        with patch.object(core, "ask", side_effect=[station, fdb, neighbors]), patch.object(core, "read") as read:
            self.assertEqual(core.clients("wlan0", "", bridged=True), result)
            read.assert_not_called()
