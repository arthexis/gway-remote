"""Unittest-compatible hermetic fleet target and debounce behavior."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import fleet_lcd_notifications as fleet

NOW = datetime(2026, 11, 24, 7, 0, tzinfo=timezone.utc)


class FleetNotificationTests(unittest.TestCase):
    def test_fixed_pinned_ssh_target_and_safe_allowlist(self):
        seen = []
        def run(args, **kwargs):
            seen.append(args)
            return SimpleNamespace(returncode=0)
        self.assertEqual(fleet.probe("ocpp-abb-1", "ocpp-reports-ingest.service",
                                     run=run), "healthy")
        self.assertEqual(seen[0][0], "ssh")
        self.assertIn("StrictHostKeyChecking=yes", seen[0])
        self.assertEqual(seen[0][-4:],
                         ["ubuntu@ocpp-abb-1", "/usr/bin/systemctl", "is-active",
                          "--quiet", "ocpp-reports-ingest.service"][-4:])
        with self.assertRaises(ValueError):
            fleet.probe("unknown-node", "sshd.service", run=run)
        with self.assertRaises(ValueError):
            fleet.probe("ocpp-abb-1", "bash -c evil", run=run)

    def test_offline_nodes_are_not_monitored(self):
        for node in ("gway-002", "gway-004", "gway-005"):
            with self.subTest(node=node), self.assertRaises(ValueError):
                fleet.probe(node, "node-ssh")

    def test_ssh_and_service_failures_are_distinct(self):
        for code, state in ((0, "healthy"), (3, "down"), (255, "probe_unavailable"),
                            (4, "degraded")):
            with self.subTest(code=code):
                found = fleet.probe("gelectriic.com", "nginx.service",
                                    run=lambda *a, **kw: SimpleNamespace(returncode=code))
                self.assertEqual(found, state)

    def test_two_failures_and_two_recoveries_same_episode(self):
        current, event = fleet.update(None, "healthy", NOW)
        self.assertIsNone(event)
        current, event = fleet.update(current, "down", NOW)
        self.assertIsNone(event)
        current, event = fleet.update(current, "down", NOW + timedelta(minutes=1))
        self.assertEqual(event, "down")
        self.assertEqual(current["active"], "down")
        identity = current["episode"]
        current, event = fleet.update(current, "down", NOW + timedelta(minutes=2))
        self.assertIsNone(event)
        self.assertEqual(current["episode"], identity)
        current, event = fleet.update(current, "healthy", NOW + timedelta(minutes=3))
        self.assertIsNone(event)
        current, event = fleet.update(current, "healthy", NOW + timedelta(minutes=4))
        self.assertEqual(event, "recovered")
        self.assertIsNone(current["active"])
        self.assertEqual(current["episode"], identity)

    def test_unreachable_does_not_claim_service_down(self):
        first, _ = fleet.update(None, "unreachable", NOW)
        second, event = fleet.update(first, "unreachable", NOW + timedelta(minutes=1))
        self.assertEqual(event, "unreachable")
        doc = fleet.event_document("ocpp-abb-1", "ocpp-reports-ingest.service",
                                   event, second["episode"])
        self.assertEqual(doc["target_node"], "ocpp-abb-1")
        self.assertEqual(doc["origin_node"], "gway-001")
        self.assertEqual(doc["state"], "unreachable")
        self.assertEqual(doc["reason_code"], "NODE_UNREACHABLE")
        self.assertEqual(doc["severity"], "error")

    def test_end_to_end_cycle_has_no_rotation_audio(self):
        with tempfile.TemporaryDirectory() as d, patch.object(
                fleet.socket, "gethostname", return_value="gway-001"):
            path = Path(d) / "fleet.json"
            statuses = {("ocpp-abb-1", "ocpp-reports-ingest.service"): "down"}
            observed = []
            def monitor(node, service):
                return statuses.get((node, service), "healthy")
            def sender(document, *, sound):
                observed.append((document, sound))
            fleet.cycle(state=path, now=NOW, monitor=monitor, sender=sender, identity_check=lambda: True)
            self.assertEqual(observed, [])
            fleet.cycle(state=path, now=NOW + timedelta(minutes=1),
                        monitor=monitor, sender=sender, identity_check=lambda: True)
            self.assertEqual(len(observed), 1)
            self.assertEqual(observed[-1][1], "critical")
            fleet.cycle(state=path, now=NOW + timedelta(minutes=2),
                        monitor=monitor, sender=sender, identity_check=lambda: True)
            self.assertEqual(len(observed), 2)
            self.assertIsNone(observed[-1][1])
            statuses.clear()
            fleet.cycle(state=path, now=NOW + timedelta(minutes=3),
                        monitor=monitor, sender=sender, identity_check=lambda: True)
            fleet.cycle(state=path, now=NOW + timedelta(minutes=4),
                        monitor=monitor, sender=sender, identity_check=lambda: True)
            self.assertEqual(observed[-1][0]["state"], "recovered")
            self.assertEqual(observed[-1][1], "ok")
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_refuses_other_host(self):
        with tempfile.TemporaryDirectory() as d, patch.object(
                fleet.socket, "gethostname", return_value="laptop"):
            with self.assertRaises(PermissionError):
                fleet.cycle(state=Path(d) / "state", monitor=lambda *args: "healthy")

    def test_auth_and_host_key_failures_are_not_reported_as_node_down(self):
        for stderr, expected in ((b"Permission denied (publickey).", "probe_unavailable"),
                                 (b"Host key verification failed.", "degraded"),
                                 (b"Connection refused", "probe_unavailable")):
            with self.subTest(stderr=stderr):
                got = fleet.probe("gelectriic.com", "nginx.service",
                                  run=lambda *a, **k: SimpleNamespace(returncode=255, stderr=stderr))
                self.assertEqual(got, expected)

    def test_watchtower_and_customer_probes_use_pinned_tunnel(self):
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0)
        fleet.probe("gelectriic.com", "nginx.service", run=run)
        fleet.probe("ocpp-abb-1", "ocpp-csms.service", run=run)
        self.assertIn("ubuntu@10.90.0.1", calls[0])
        self.assertIn("HostKeyAlias=gelectriic.com", calls[0])
        proxy = next(x for x in calls[1] if x.startswith("ProxyCommand="))
        self.assertIn("StrictHostKeyChecking=yes", proxy)
        self.assertIn("HostKeyAlias=gelectriic.com", proxy)
        self.assertEqual(calls[1][-4:], ["/usr/bin/systemctl", "is-active", "--quiet", "ocpp-csms.service"])

    def test_missing_bastion_does_not_alert_or_infer_recovery(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fleet.socket, "gethostname", return_value="gway-001"):
            path = Path(d) / "state"
            previous = {"active": "down", "last": "down", "bad_count": 2,
                        "good_count": 0, "episode": "existing"}
            fleet.save(path, {"gelectriic.com|nginx.service": previous})
            monitor = unittest.mock.Mock(side_effect=AssertionError("must not probe without credentials"))
            sender = unittest.mock.Mock()
            result = fleet.cycle(state=path, monitor=monitor, sender=sender,
                                 identity_check=lambda: False)
            self.assertEqual(result["probe_unavailable"], 5)
            sender.assert_not_called()
            saved = fleet.load(path)["gelectriic.com|nginx.service"]
            self.assertEqual(saved["active"], "down")
            self.assertEqual(saved["last"], "probe_unavailable")

    def test_unreachable_transport_never_emits_node_offline_notice(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fleet.socket, "gethostname", return_value="gway-001"):
            path = Path(d) / "state"
            sender = unittest.mock.Mock()
            for _ in range(3):
                fleet.cycle(state=path, monitor=lambda *_: "unreachable", sender=sender,
                            identity_check=lambda: True)
            sender.assert_not_called()

    def test_retired_node_is_neither_probed_nor_reported_recovered(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fleet.socket, "gethostname", return_value="gway-001"):
            path = Path(d) / "state"
            previous = {"active": "unreachable", "last": "unreachable", "bad_count": 2,
                        "good_count": 0, "episode": "existing"}
            fleet.save(path, {"gway-004|node-ssh": previous})
            seen = []
            fleet.cycle(state=path, monitor=lambda n, s: seen.append(n) or "healthy",
                        sender=lambda *a, **k: None, identity_check=lambda: True)
            self.assertNotIn("gway-004", seen)
            self.assertEqual(fleet.load(path)["gway-004|node-ssh"], previous)


if __name__ == "__main__":
    unittest.main()
