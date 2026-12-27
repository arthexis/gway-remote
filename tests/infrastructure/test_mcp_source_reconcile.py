from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from gway_remote.mcp_source_policy import classify_source_catalog, propose_readonly_catalog

from gway_remote.mcp_source_reconcile import build_readonly_source_entry, policy_payload, reconcile_sources, stage_policy
from gway_remote.mcp_source_registry import SourceRegistration


class SourceReconcileTests(unittest.TestCase):
    def setUp(self):
        path = "/opt/odoo-gelectriic/releases/" + "a" * 40 + "/bin/odoo-mcp"
        self.registration = SourceRegistration("odoo", "a" * 40, path, (path,), "arthe", enabled=True)
        self.read = {"name": "customer_get", "inputSchema": {"type": "object"},
                     "annotations": {"readOnlyHint": True, "destructiveHint": False}}
        self.write = {"name": "customer_create", "inputSchema": {"type": "object"},
                      "annotations": {"readOnlyHint": False}}

    def test_read_published_write_classified(self):
        entry, pending = build_readonly_source_entry(
            self.registration, discover=lambda _: [self.write, self.read])
        self.assertEqual(["customer_get"], [x["name"] for x in entry["tools"]])
        self.assertEqual(("customer_create",), pending)
        self.assertEqual(self.registration.revision, entry["registration"]["revision"])

    def test_digest_is_stable(self):
        entry, _ = build_readonly_source_entry(self.registration, discover=lambda _: [self.read])
        payload, digest = policy_payload([entry])
        self.assertEqual(payload, policy_payload([entry])[0])
        self.assertEqual(json.loads(payload)["sources"][0], entry)
        self.assertEqual(len(digest), 64)

    def test_duplicate_source_denied(self):
        entry, _ = build_readonly_source_entry(self.registration, discover=lambda _: [self.read])
        with self.assertRaises(ValueError):
            policy_payload([entry, entry])

    def test_discovery_failure_is_not_silently_ignored(self):
        def fail(_):
            raise RuntimeError("provider offline")
        with self.assertRaises(RuntimeError):
            build_readonly_source_entry(self.registration, discover=fail)

    def test_failed_source_is_isolated(self):
        path = "/opt/other/releases/" + "b" * 40 + "/bin/mcp"
        other = SourceRegistration("other", "b" * 40, path, (path,), "other", enabled=True)

        def discover(registration):
            if registration.source_id == "other":
                raise RuntimeError("offline")
            return [self.read, self.write]

        result = reconcile_sources([other, self.registration], discover=discover)
        sources = json.loads(result["policy"])["sources"]
        self.assertEqual(["odoo"], [x["registration"]["source_id"] for x in sources])
        self.assertEqual({"other": "RuntimeError"}, result["failures"])
        self.assertEqual(("customer_create",), result["execute_required"]["odoo"])
        self.assertEqual(result["sha256"], policy_payload(sources)[1])

    def test_disabled_source_not_discovered(self):
        disabled = replace(self.registration, enabled=False)
        result = reconcile_sources([disabled], discover=lambda _: self.fail("unexpected discovery"))
        self.assertEqual([], json.loads(result["policy"])["sources"])

    def test_staging_requires_root(self):
        with patch("gway_remote.mcp_source_reconcile.os.geteuid", return_value=1000):
            with self.assertRaises(PermissionError):
                stage_policy("/etc/gway-mcp-gateway/sources.json", b"{}", "0" * 64)

    def test_staging_rejects_bad_digest_and_path(self):
        with patch("gway_remote.mcp_source_reconcile.os.geteuid", return_value=0):
            with self.assertRaises(ValueError):
                stage_policy("/tmp/sources.json", b"{}", "0" * 64)
            with self.assertRaises(ValueError):
                stage_policy("/etc/gway-mcp-gateway/sources.json", b"{}", "0" * 64)

    def test_all_read_tools_discovered_without_name_allowlist(self):
        self.assertEqual([self.read], propose_readonly_catalog(
            self.registration, [self.read, self.write]))

    def test_duplicate_discovered_name_rejected(self):
        with self.assertRaises(ValueError):
            propose_readonly_catalog(self.registration, [self.read, self.read])

    def test_malformed_catalog_rejected(self):
        with self.assertRaises(ValueError):
            propose_readonly_catalog(self.registration, [{"name": "invalid"}])

    def test_read_only_ceiling_excludes_write(self):
        self.assertEqual([], propose_readonly_catalog(self.registration, [self.write]))

    def test_unregistered_source_rejected(self):
        disabled = replace(self.registration, enabled=False)
        with self.assertRaises(ValueError):
            propose_readonly_catalog(disabled, [self.read])

    def test_execute_tools_are_discovered_but_not_activated(self):
        result = classify_source_catalog(self.registration, [self.read, self.write])
        self.assertEqual(["customer_get"], [t["name"] for t in result["read"]])
        self.assertEqual(["customer_create"], [t["name"] for t in result["execute_required"]])

    def test_missing_annotation_defaults_to_execute_required(self):
        unknown = {"name": "unknown", "inputSchema": {"type": "object"}}
        result = classify_source_catalog(self.registration, [unknown])
        self.assertEqual([], result["read"])
        self.assertEqual([unknown], result["execute_required"])


if __name__ == "__main__":
    unittest.main()
