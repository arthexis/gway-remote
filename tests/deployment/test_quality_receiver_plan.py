"""Offline quality receiver plan tests. No real ledger, service or target."""
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import quality_receiver_plan as plan


class QualityReceiverPlanTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "node": "gway-004", "registered": True, "identity_verified": True,
            "reachable": "reachable", "execute_available": True,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "operational_metadata": {
                "source": "watchtower-owner-declaration", "status": "owner-declared",
                "environment": "staging", "roles": ["quality", "field-validation"],
                "maintenance_policy": "explicit-approval-required",
            },
        }
        mock = patch.object(plan.inventory, "capabilities", return_value=self.row)
        self.capabilities = mock.start()
        self.addCleanup(mock.stop)

    def test_denied_before_source_access(self):
        with patch.object(plan, "_source") as source:
            for bad in ("main", "a" * 12, "A" * 40, "0" * 40 + "\n"):
                with self.assertRaises(ValueError):
                    plan.prepare(None, bad, execution_enabled=True)
            with self.assertRaises(PermissionError):
                plan.prepare(None, "a" * 40)
            self.capabilities.assert_not_called()
            for key, value in (("node", "gway-002"), ("identity_verified", False),
                               ("execute_available", False), ("registered", False),
                               ("reachable", "unknown"), ("observed_at", "2001-01-01T00:00:00+00:00")):
                with self.subTest(key=key), patch.dict(self.row, {key: value}):
                    with self.assertRaises((ValueError, PermissionError)):
                        plan.prepare(None, "a" * 40, execution_enabled=True)
            for key, value in (("roles", ["quality", "production"]), ("environment", "production"),
                               ("maintenance_policy", "lab-eligible")):
                with patch.dict(self.row["operational_metadata"], {key: value}):
                    with self.assertRaises(PermissionError):
                        plan.prepare(None, "a" * 40, execution_enabled=True)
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
            record = plan.prepare(root, revision, execution_enabled=True)
            self.capabilities.assert_called_once_with("gway-004", execution_enabled=True)
            self.assertFalse(record["dispatch_allowed"])
            self.assertEqual(record["registration"]["quality_runner_sha256"],
                             plan.artifacts.sha256(b"fixture"))
            self.assertNotIn("quality_apply", record["registration"])
            with self.assertRaises(ValueError):
                plan.prepare(root, "1" * 40, execution_enabled=True)
            git("remote", "set-url", "origin", "https://example.invalid/wrong.git")
            with self.assertRaises(ValueError):
                plan.prepare(root, revision, execution_enabled=True)

        app = {"application": "gway_remote", "revision": revision, "status": "declared"}
        observations = {"receiver_sha256": record["receiver_sha256"],
                        "discovery": {"node": plan.NODE, "applications": [app]},
                        "preview": {"node": plan.NODE, **app}}
        self.assertFalse(plan.verify_observations(record, **observations)["dispatch_allowed"])
        for field, change in (("receiver_sha256", "0" * 64),
                              ("discovery", {"node": plan.NODE, "applications": [app, app]}),
                              ("discovery", {"node": plan.NODE, "applications": []}),
                              ("preview", {**app, "node": "gway-005"}),
                              ("preview", {"node": plan.NODE, **app, "revision": "a" * 40})):
            with self.assertRaises(ValueError):
                plan.verify_observations(record, **{**observations, field: change})
