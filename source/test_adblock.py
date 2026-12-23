"""Private-client DNS selection and USB recovery."""

import unittest
from unittest.mock import patch

import router
import test_router


class AdGuardDNS(unittest.TestCase):
    def test_both_transports_advertise_only_adguard(self):
        for vpn in (False, True):
            with self.subTest(vpn=vpn):
                args = router.dns_args("wlan1", "192.168.73", "10.0.0.2", home_vpn=vpn, ad_block=True)
                self.assertEqual(
                    [arg for arg in args if arg.startswith("--dhcp-option=6,")],
                    ["--dhcp-option=6,94.140.14.14,94.140.15.15"],
                )
                self.assertIn("--port=0", args)
                self.assertIn("--no-resolv", args)
                self.assertFalse(any(arg.startswith("--server=") for arg in args))
                self.assertIn("--dhcp-option=3,192.168.73.1", args)

    def test_off_preserves_direct_and_vpn_defaults(self):
        args = router.dns_args("wlan1", "192.168.73", "10.0.0.2")
        self.assertIn("--dhcp-option=6,192.168.73.1", args)
        self.assertIn("--server=10.0.0.2@wlan1", args)
        self.assertNotIn("--port=0", args)
        self.assertEqual(
            router.dns_args("wlan1", "192.168.73", "", home_vpn=True), router.vpn.dhcp(args)
        )

    def test_upstream_dns_change_does_not_replace_adguard_on_usb_recovery(self):
        device = test_router.SimulatedService()
        device.setUp()
        self.addCleanup(device.doCleanups)
        device.a.c["ad_block"] = True
        device.prepare_usb()
        dns = device.session.kids[-1]
        self.assertIn("--dhcp-option=6,94.140.14.14,94.140.15.15", device.session.dns)
        device.drop()
        device.resolver = "192.0.2.2"
        device.watch([device.replug])
        self.assertEqual(device.session.usb.index, "9")
        self.assertEqual([frame["ad_block"] for _, frame in device.samples], [True, True])
        dns.terminate.assert_not_called()
        self.assertIs(device.session.kids[-1], dns)
        self.assertEqual(device.session.close(), [])

    def test_filtered_vpn_recovery_never_reads_uplink_resolver(self):
        session = router.Session()
        session.home_vpn = session.ad_block = True
        with patch.object(router, "nmfield", side_effect=AssertionError("looked up uplink DNS")):
            session.refresh_dns("wlan1", "192.168.73")

    def test_gateway_dns_access_follows_private_dns_listener(self):
        direct = router.sharing("wlan1", "192.168.73")
        filtered = router.sharing("wlan1", "192.168.73", ad_block=True)
        expected = "".join(
            line for line in direct.splitlines(keepends=True) if "dport 53 accept" not in line
        )
        self.assertEqual(filtered, expected)
        self.assertIn('iifname "tr-lan" drop', filtered)
        self.assertIn('oifname "wlan1" ip saddr 192.168.73.0/24 masquerade', filtered)
