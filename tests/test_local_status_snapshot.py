from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import local_status_snapshot as snapshots


def report(at="2026-01-01T00:00:00+00:00", depth="deep"):
    return {"schema": "gway-remote/status/v1", "depth": depth, "node": "gway-001.local",
            "checked_at": at, "components": [{"name": "gway-remote", "log": "private",
              "deployment_evidence": {"schema_version": 1, "installation_state": "activated",
                                      "runtime_state": "healthy", "errors": ["private"]}}]}


class LocalStatusSnapshotTests(unittest.TestCase):
    def test_projection_contains_only_public_state(self):
        value = snapshots.project(report())
        self.assertEqual(value, {"schema": snapshots.SCHEMA, "node": "gway-001",
            "observed_at": "2026-01-01T00:00:00+00:00",
            "components": [{"name": "gway-remote", "installation_state": "activated",
                            "runtime_state": "healthy"}]})
        with self.assertRaises(ValueError):
            snapshots.project(report(depth="quick"))

    def test_atomic_publish_and_newer_observation_wins(self):
        with tempfile.TemporaryDirectory() as root, patch.object(
                snapshots, "runtime_directory", return_value=Path(root)):
            self.assertTrue(snapshots.publish(report("2026-01-01T00:05:00+00:00")))
            p = Path(root) / snapshots.NAME
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertFalse(snapshots.publish(report()))
            self.assertEqual(json.loads(p.read_text())["observed_at"],
                             "2026-01-01T00:05:00+00:00")
            self.assertFalse(snapshots.publish(report(depth="quick")))

    def test_invalid_and_missing_runtime_nonfatal(self):
        with patch.object(snapshots, "runtime_directory", side_effect=FileNotFoundError):
            self.assertFalse(snapshots.publish(report()))
        with tempfile.TemporaryDirectory() as root, patch.object(
                snapshots, "runtime_directory", return_value=Path(root)):
            r = report()
            r["components"][0]["deployment_evidence"]["runtime_state"] = "invented"
            self.assertFalse(snapshots.publish(r))
            self.assertFalse((Path(root) / snapshots.NAME).exists())

    def test_never_overwrite_symlink_target(self):
        with tempfile.TemporaryDirectory() as root, patch.object(
                snapshots, "runtime_directory", return_value=Path(root)):
            p = Path(root) / "unrelated"
            p.write_text("preserve")
            (Path(root) / snapshots.NAME).symlink_to(p)
            self.assertFalse(snapshots.publish(report()))
            self.assertEqual(p.read_text(), "preserve")
