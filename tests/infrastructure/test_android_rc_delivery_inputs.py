"""The Android delivery boundary after the last mirror."""
import unittest
from unittest.mock import Mock, patch

from gway_remote.android_release_candidate import RepositoryCandidate
from gway_remote.android_rc_external import DELIVERY_INPUTS, require_delivery_inputs


class DeliveryInputTests(unittest.TestCase):
    def setUp(self):
        self.c = RepositoryCandidate("a"*40, "b"*40, 824, "0.2.824")
        self.external = Mock()
        self.backend = Mock()
        self.entries = [dict(type="blob", mode="100644", path=name, sha=sha)
                        for name, sha in DELIVERY_INPUTS.items()]
        self.entries.append(dict(type="blob", mode="100644",
                                 path="app/src/main/java/Feature.kt", sha="c"*40))
        self.tree = dict(truncated=False, sha=self.c.source_tree, tree=self.entries)
        self.external.api.return_value = self.tree

    def verify(self):
        require_delivery_inputs(self.external, self.c, self.backend, "d"*40)
        self.backend.api.assert_not_called()

    def test_only_the_reviewed_android_tree_is_needed(self):
        self.verify()
        self.external.api.assert_called_once_with("git/trees/" + self.c.source_tree + "?recursive=1")
        self.entries[-1]["sha"] = "e"*40
        self.verify()

    def test_unreviewed_build_inputs_or_incomplete_listing_block_signing(self):
        for change in (dict(truncated=True), dict(sha="f"*40), dict(tree=self.entries[1:]),
                       dict(tree=self.entries + self.entries[:1])):
            with self.subTest(keys=list(change)), self.assertRaises(ValueError):
                self.external.api.return_value = {**self.tree, **change}
                self.verify()
        self.external.api.return_value = self.tree
        for entry, change in [(self.entries[0], dict(sha="f"*40)),
                              (self.entries[-1], dict(mode="120000")),
                              (self.entries[-1], dict(path="buildSrc/new.kt")),
                              (self.entries[-1], dict(path="app/src/release/AndroidManifest.xml"))]:
            with patch.dict(entry, change), self.assertRaises(ValueError):
                self.verify()

    def test_last_mirrored_release_still_requires_exact_match(self):
        old = RepositoryCandidate("a"*40, "b"*40, 823, "0.2.823")
        with patch("gway_remote.android_rc_external._tree_path", side_effect=["a"*40, "b"*40]):
            with self.assertRaisesRegex(ValueError, "external_application_compatibility_unverified"):
                require_delivery_inputs(self.external, old, self.backend, "d"*40)
        self.external.api.assert_not_called()
