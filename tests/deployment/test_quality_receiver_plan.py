"""Offline quality receiver plan tests. No real ledger, service or target."""
from types import SimpleNamespace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import quality_receiver_plan as plan


class QualityReceiverPlanTests(unittest.TestCase):
    def setUp(self):
        self.pinned = SimpleNamespace(node="gway-004", wireguard_address="192.0.2.4")
        self.row = {"node": "gway-004", "registered": True,
                    "identity_verified": True, "execute_eligible": True,
                    "reachable": "reachable", "address": "192.0.2.4"}
        mock = patch.object(plan.inventory, "load", return_value={"nodes": [self.row]})
        self.snapshot = mock.start()
        self.addCleanup(mock.stop)

    def test_denied_before_source_access(self):
        with patch.object(plan, "_source") as source:
            for bad in ("main", "a" * 12, "A" * 40, "0" * 40 + "\n"):
                with self.assertRaises(ValueError):
                    plan.prepare(None, bad, pinned=self.pinned)
            self.snapshot.assert_not_called()
            for key, value in (("node", "gway-002"), ("identity_verified", False),
                               ("execute_eligible", False), ("registered", False),
                               ("reachable", "unknown"), ("address", "192.0.2.5")):
                with self.subTest(key=key), patch.dict(self.row, {key: value}):
                    with self.assertRaises(PermissionError):
                        plan.prepare(None, "a" * 40, pinned=self.pinned)
            with self.assertRaises(PermissionError):
                plan.prepare(None, "a" * 40, pinned=SimpleNamespace(
                    node="gway-005", wireguard_address="192.0.2.4"))
            self.snapshot.side_effect = ValueError("stale node inventory")
            with self.assertRaises(ValueError):
                plan.prepare(None, "a" * 40, pinned=self.pinned)
            source.assert_not_called()

    def test_exact_committed_artifacts_and_receipts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.check_output(["git", "-C", folder, *args]).decode().strip()

            git("init", "-q")
            git("remote", "add", "origin", plan.ORIGIN)
            for path in ("quality-deploy", "deploy.sh", "scripts/install-package-archive.py",
                         "ansible/playbooks/quality-registration.yml", "gway_remote/quality_deploy.py",
                         "gway_remote/mcp_deployment_resolver.py", "gway_remote/node_exec_protocol.py"):
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"fixture")
                target.chmod(0o755)
            git("add", ".")
            git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "fixture")
            revision = git("rev-parse", "HEAD")
            (root / "quality-deploy").write_bytes(b"uncommitted")
            record = plan.prepare(root, revision, pinned=self.pinned)
            self.snapshot.assert_called_once_with()
            self.assertFalse(record["dispatch_allowed"])
            self.assertEqual(record["registration"]["quality_runner_sha256"],
                             plan.artifacts.sha256(b"fixture"))
            self.assertNotIn("quality_apply", record["registration"])
            with self.assertRaises(ValueError):
                plan.prepare(root, "1" * 40, pinned=self.pinned)
            git("remote", "set-url", "origin", "https://example.invalid/wrong.git")
            with self.assertRaises(ValueError):
                plan.prepare(root, revision, pinned=self.pinned)

        app = {"application": "gway_remote", "revision": revision, "status": "declared"}
        preview = {"node": plan.NODE, **app, "status": "eligible",
                   "execution": "node-owned-operator"}
        receiver = {"node": plan.NODE, "revision": revision, "sha256": record["receiver_sha256"],
                    "verified": True, "changed": True}
        plan.verify_receiver(record, receiver)
        with self.assertRaises(ValueError):
            plan.verify_receiver(record, {**receiver, "verified": False})
        observations = {"receiver": receiver,
                        "discovery": {"node": plan.NODE, "applications": [app]},
                        "preview": preview}
        self.assertFalse(plan.verify_observations(record, **observations)["dispatch_allowed"])
        for field, change in (("receiver", {**receiver, "sha256": "0" * 64}),
                              ("receiver", {**receiver, "node": "gway-005"}),
                              ("preview", {**preview, "status": "declared"}),
                              ("discovery", {"node": plan.NODE, "applications": [app, app]}),
                              ("discovery", {"node": plan.NODE, "applications": []}),
                              ("preview", {**preview, "node": "gway-005"}),
                              ("preview", {**preview, "revision": "a" * 40})):
            with self.assertRaises(ValueError):
                plan.verify_observations(record, **{**observations, field: change})
