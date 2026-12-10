"""Hermetic tests for profile selection, preservation and staged application."""

import importlib.util
import ipaddress
from pathlib import Path
import unittest
from unittest.mock import patch


SOURCE = (
    Path(__file__).resolve().parents[2]
    / "ansible/roles/nm_uplink/files/nm-uplink.py"
)
SPEC = importlib.util.spec_from_file_location("nm_uplink", SOURCE)
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)

ETHERNET = "ecaa8ad0-4a17-4576-abde-4a17149dbb48"
WIFI = "f8cec35d-82d8-4a96-a0ab-9784900585fa"
DIRECT = "e1fbed31-0637-4ac9-9e07-33757987010b"


class NetworkManagerUplinkTests(unittest.TestCase):
    def setUp(self):
        self.values = {
            "connection.type": "802-11-wireless",
            "connection.interface-name": "wlan1",
            "802-11-wireless.mode": "infrastructure",
            "ipv4.method": "auto",
            "ipv6.method": "auto",
            "ipv4.route-metric": "75",
            "ipv6.route-metric": "-1",
        }
        self.nm = self.enterContext(patch.object(POLICY, "nm", return_value=WIFI))
        self.enterContext(patch.object(
            POLICY, "get", side_effect=lambda _uuid, key: self.values.get(key, ""),
        ))
        self.addresses = self.enterContext(patch.object(POLICY, "addresses", return_value={}))
        self.config = {"ethernet_uuid": ETHERNET, "wifi": {"wlan1": {"uuid": WIFI}}}

    def test_new_ethernet_and_selected_client_preserve_metric_override(self):
        changes, _ = POLICY.plan(self.config)
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[1], (WIFI, "wlan1", {"ipv6.route-metric": "50"}, False))
        self.assertEqual(changes[0][0:2], (ETHERNET, "eth0"))
        settings = changes[0][2]
        for family in ("ipv4", "ipv6"):
            self.assertEqual(settings[f"{family}.method"], "auto")
            self.assertEqual(settings[f"{family}.route-metric"], "200")
            self.assertEqual(settings[f"{family}.never-default"], "no")
            self.assertEqual(settings[f"{family}.ignore-auto-routes"], "no")
            self.assertEqual(settings[f"{family}.ignore-auto-dns"], "no")
        self.nm.assert_called_once_with("-g", "UUID", "connection", "show")

    def test_ap_and_shared_wifi_are_rejected_before_writes(self):
        for mode, ipv4 in (("ap", "shared"), ("infrastructure", "shared")):
            with self.subTest(mode=mode):
                self.values.update({"802-11-wireless.mode": mode, "ipv4.method": ipv4})
                with self.assertRaisesRegex(ValueError, "client|Shared"):
                    POLICY.plan(self.config)
        self.assertTrue(all(call.args[-1] == "show" for call in self.nm.call_args_list))

    def test_direct_address_overlap_is_rejected_before_writes(self):
        self.addresses.return_value = {"wlan0": [ipaddress.ip_interface("192.0.2.99/24")]}
        self.config.update(direct_address="192.0.2.2/24", direct_uuid=DIRECT)
        with self.assertRaisesRegex(ValueError, "overlaps wlan0"):
            POLICY.plan(self.config)
        self.nm.assert_not_called()

    def test_apply_without_checkpoint_has_no_effect(self):
        with patch.object(POLICY, "run", return_value="ao 0"):
            with self.assertRaisesRegex(ValueError, "requires an active"):
                POLICY.apply([(ETHERNET, "eth0", {"ipv4.method": "auto"}, True)], None)
        self.nm.assert_not_called()

    def test_active_alias_blocks_ethernet_reactivation_before_writes(self):
        self.addresses.return_value = {"eth0": [ipaddress.ip_interface("192.0.2.5/32")]}
        with patch.object(POLICY, "run", return_value='ao 1 "/checkpoint"'):
            with self.assertRaisesRegex(ValueError, "IPv4 /32 ownership"):
                POLICY.apply([(ETHERNET, "eth0", {"ipv4.method": "auto"}, True)], None)
        self.nm.assert_not_called()

    def test_routed_peer_rejects_wifi_return_path(self):
        source = ipaddress.ip_interface("192.0.2.2/24")
        peer = ipaddress.ip_address("203.0.113.10")
        with patch.object(POLICY, "run", return_value='[{"dev": "wlan1"}]') as run:
            with self.assertRaisesRegex(ValueError, "does not use eth0"):
                POLICY.verify_route((peer, source.ip), {"eth0": [source]})
        run.assert_called_once_with("ip", "-j", "route", "get", str(peer), "from", str(source.ip))
