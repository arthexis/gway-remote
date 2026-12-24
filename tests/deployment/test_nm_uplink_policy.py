"""Hermetic tests for profile selection, preservation and staged application."""

import importlib.util
import ipaddress
import json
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

    def test_shared_prefix_requires_selected_interface_and_unique_addresses(self):
        eth = ipaddress.ip_interface("192.0.2.100/24")
        shared = ("wlan1", eth)
        wifi = ipaddress.ip_interface("192.0.2.101/24")
        POLICY.check_overlap([eth], {"wlan1": [wifi]}, shared)
        with self.assertRaisesRegex(ValueError, "duplicates"):
            POLICY.check_overlap([eth], {"wlan1": [eth]}, shared)
        with self.assertRaisesRegex(ValueError, "overlaps wlan0"):
            POLICY.check_overlap([eth], {"wlan0": [wifi]}, shared)

    def test_pending_trial_blocks_apply_before_network_calls(self):
        with patch.object(Path, "exists", return_value=True):
            with self.assertRaisesRegex(ValueError, "pending uplink trial"):
                POLICY.start_trial(self.config, [], None, Path("/pending"))
        self.nm.assert_not_called()

    def test_active_alias_blocks_ethernet_reactivation_before_writes(self):
        self.addresses.return_value = {"eth0": [ipaddress.ip_interface("192.0.2.5/32")]}
        with self.assertRaisesRegex(ValueError, "IPv4 /32 ownership"):
            POLICY.guard_activation([(ETHERNET, "eth0", {"ipv4.method": "auto"}, True)])
        self.nm.assert_not_called()

    def test_explicit_legacy_migration_preserves_other_profile_fields(self):
        self.nm.return_value = f"{ETHERNET}\n{DIRECT}"
        self.config.pop("wifi")
        self.config.update(legacy_static_uuid=DIRECT, restore_auto_routes=True)
        values = {
            "connection.type": "802-3-ethernet", "connection.interface-name": "eth0",
            "ipv6.method": "disabled", "ipv4.route-metric": "230", "ipv6.route-metric": "240",
            "ipv4.dad-timeout": "-1", "ipv4.dhcp-timeout": "0", "ipv6.dhcp-timeout": "0",
            "ipv4.never-default": "yes", "ipv4.ignore-auto-routes": "yes",
        }

        def read(profile, key):
            if key == "ipv4.method":
                return "manual" if profile == DIRECT else "auto"
            return values.get(key, "")

        with patch.object(POLICY, "get", side_effect=read):
            changes, _ = POLICY.plan(self.config)
        self.assertEqual(changes[0][2]["ipv4.never-default"], "no")
        self.assertEqual(changes[0][2]["ipv4.ignore-auto-routes"], "no")
        self.assertNotIn("ipv4.route-metric", changes[0][2])
        self.assertNotIn("ipv6.method", changes[0][2])
        self.assertEqual(changes[1], (DIRECT, "eth0", {"connection.autoconnect": "no"}, False))

    def test_confirmation_refuses_missing_checkpoint_and_keeps_journal(self):
        with (
            patch.object(Path, "read_text", return_value=json.dumps({"checkpoint": "/trial"})),
            patch.object(POLICY, "checkpoint_present", return_value=False),
            patch.object(POLICY, "bus") as bus,
            patch.object(Path, "unlink") as unlink,
        ):
            with self.assertRaisesRegex(ValueError, "run rollback"):
                POLICY.finish_trial(Path("/pending"), "confirm")
        bus.assert_not_called()
        unlink.assert_not_called()

    def test_routed_peer_rejects_wifi_return_path(self):
        source = ipaddress.ip_interface("192.0.2.2/24")
        peer = ipaddress.ip_address("203.0.113.10")
        with patch.object(POLICY, "run", return_value='[{"dev": "wlan1"}]') as run:
            with self.assertRaisesRegex(ValueError, "does not use eth0"):
                POLICY.verify_route((peer, source.ip), {"eth0": [source]})
        run.assert_called_once_with("ip", "-j", "route", "get", str(peer), "from", str(source.ip))
