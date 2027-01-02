"""Exercise generic lifecycle decisions without a registry, filesystem or tool execution."""
import json
import unittest

from gway_remote.provider_declaration_lifecycle import (
    Declaration, list_declarations, plan_registration, plan_withdrawal,
)


def manifest(source="fixture", revision="a" * 40, read=True):
    return json.dumps({
        "schema_version": 1, "source_id": source, "revision": revision,
        "transport": {"type": "stdio", "executable": "/inert/fixture",
                      "argv": ["/inert/fixture"], "executable_sha256": "0" * 64},
        "tools": [{"name": "status", "description": "Synthetic metadata",
                   "inputSchema": {"type": "object"},
                   "annotations": {"readOnlyHint": read}}],
    }).encode()


class DeclarationLifecycleTests(unittest.TestCase):
    def test_generic_initial_publication_and_existing_metadata(self):
        for source in ("fixture", "another_fixture"):
            for read in (True, False):
                with self.subTest(source=source, read=read):
                    raw = manifest(source, read=read)
                    candidate = Declaration.from_manifest(raw)
                    self.assertEqual(plan_registration(raw)["action"], "publication_required")
                    receipt = plan_registration(raw, (candidate,))
                    self.assertEqual(receipt["action"], "declaration_unchanged")
                    self.assertFalse(receipt["authority_changed"])
                    self.assertFalse(receipt["registered"])
                    self.assertEqual(receipt["runtime_catalog_verification"], "not_checked")

    def test_conflicting_revision_or_declaration_requires_review(self):
        raw = manifest()
        candidate = Declaration.from_manifest(raw)
        for changed in (manifest(revision="b" * 40), manifest(read=False)):
            self.assertEqual(plan_registration(changed, (candidate,))["action"],
                             "conflict_requires_review")
            self.assertEqual(plan_withdrawal(changed, (candidate,))["action"],
                             "conflict_requires_review")

    def test_withdrawal_absent_or_exact(self):
        raw = manifest()
        candidate = Declaration.from_manifest(raw)
        self.assertEqual(plan_withdrawal(raw)["action"], "declaration_absent")
        self.assertEqual(plan_withdrawal(raw, (candidate,))["action"], "withdrawal_requires_review")

    def test_list_is_deterministic_and_contains_no_invocation_metadata(self):
        first = Declaration.from_manifest(manifest("fixture"))
        second = Declaration.from_manifest(manifest("another_fixture", read=False))
        result = list_declarations((first, second))
        self.assertEqual([row["source_id"] for row in result], ["another_fixture", "fixture"])
        self.assertNotIn("/inert/fixture", json.dumps(result))
        self.assertTrue(all(not row["registered"] and not row["authority_changed"] for row in result))

    def test_duplicate_metadata_is_rejected(self):
        raw = manifest()
        candidate = Declaration.from_manifest(raw)
        for function in (plan_registration, plan_withdrawal):
            with self.assertRaises(ValueError):
                function(raw, (candidate, candidate))
