"""Read-only exact GitHub selection with an isolated fake transport."""
import unittest
from unittest.mock import Mock

from gway_remote.deployment_source import resolve_source

REPO = "example-org/demo"
PREFIX = "repos/" + REPO
SHA, TAG, OTHER = "a" * 40, "b" * 40, "c" * 40
META = {"id": 123, "full_name": REPO, "default_branch": "trunk"}


class SourceSelectionTests(unittest.TestCase):
    def fixture(self, *responses):
        return Mock(get=Mock(side_effect=responses))

    def test_latest_resolves_actual_default_not_main(self):
        client = self.fixture(META, {"name": "trunk", "commit": {"sha": SHA}},
                              {"sha": SHA}, META)
        result = resolve_source(client, "Example-Org/Demo", kind="latest")
        self.assertEqual(result, dict(repository=REPO, repository_id=123,
                                      selector_kind="latest", selector_ref=None,
                                      resolved_ref="refs/heads/trunk", selected_revision=SHA))
        self.assertEqual([c.args[0] for c in client.get.call_args_list],
                         [PREFIX, PREFIX + "/branches/trunk", PREFIX + "/commits/" + SHA, PREFIX])

    def test_branch_with_slash_is_an_exact_path_segment(self):
        client = self.fixture(META, {"name": "feature/one", "commit": {"sha": SHA}},
                              {"sha": SHA}, META)
        self.assertEqual(resolve_source(client, REPO, kind="branch", ref="feature/one")["resolved_ref"],
                         "refs/heads/feature/one")
        self.assertEqual(client.get.call_args_list[1].args[0], PREFIX + "/branches/feature%2Fone")

    def test_full_commit_is_verified_in_repository(self):
        client = self.fixture(META, {"sha": SHA}, META)
        result = resolve_source(client, REPO, kind="commit", ref=SHA.upper())
        self.assertEqual(result["selected_revision"], SHA)
        self.assertIsNone(result["resolved_ref"])
        self.assertEqual(client.get.call_count, 3)

    def test_annotated_tag_is_peeled_without_following_remote_urls(self):
        client = self.fixture(META, {"ref": "refs/tags/v1", "object": {"type": "tag", "sha": TAG,
            "url": "https://unrelated.invalid/secret"}},
            {"sha": TAG, "object": {"type": "commit", "sha": SHA}},
            {"sha": SHA}, META)
        result = resolve_source(client, REPO, kind="tag", ref="v1")
        self.assertEqual(result["selected_revision"], SHA)
        self.assertEqual(result["resolved_ref"], "refs/tags/v1")
        self.assertEqual([c.args[0] for c in client.get.call_args_list], [
            PREFIX, PREFIX + "/git/ref/tags/v1", PREFIX + "/git/tags/" + TAG,
            PREFIX + "/commits/" + SHA, PREFIX])

    def test_lightweight_tag_and_default_branch_are_separate(self):
        client = self.fixture(META, {"ref": "refs/tags/trunk", "object": {"type": "commit", "sha": OTHER}},
                              {"sha": OTHER}, META)
        result = resolve_source(client, REPO, kind="tag", ref="trunk")
        self.assertEqual(result["selected_revision"], OTHER)
        self.assertEqual(result["resolved_ref"], "refs/tags/trunk")

    def test_invalid_paths_do_not_make_any_requests(self):
        for repo, kind, ref in [
            ("https://example.invalid/repo", "default", None), ("owner/..", "default", None),
            ("a/b/c", "default", None), (REPO, "default", "main"),
            (REPO, "branch", "../main"), (REPO, "branch", "a?query=1"),
            (REPO, "tag", "a/%2f"), (REPO, "tag", "a.lock"),
            (REPO, "commit", "abcd"), (REPO, "branch", "a//b"),
            (REPO, "run", "main"),
        ]:
            with self.subTest(repo=repo, kind=kind, ref=ref):
                client = Mock()
                with self.assertRaises(ValueError):
                    resolve_source(client, repo, kind=kind, ref=ref)
                client.get.assert_not_called()

    def test_mismatched_identity_commit_or_ref_fails_closed(self):
        for responses in [
            [dict(META, full_name="another/demo")],
            [META, {"name": "new-branch", "commit": {"sha": SHA}}],
            [META, {"name": "trunk", "commit": {"sha": SHA}}, {"sha": OTHER}],
            [META, {"name": "trunk", "commit": {"sha": SHA}}, {"sha": SHA}, dict(META, id=124)],
        ]:
            with self.subTest(responses=responses):
                client = self.fixture(*responses)
                with self.assertRaises(ValueError):
                    resolve_source(client, REPO)

    def test_tag_cycle_and_non_commit_ref_fail_closed(self):
        for rows in [
            [META, {"ref": "refs/tags/v1", "object": {"type": "tree", "sha": TAG}}],
            [META, {"ref": "refs/tags/v1", "object": {"type": "tag", "sha": TAG}},
             {"sha": TAG, "object": {"type": "tag", "sha": TAG}}],
        ]:
            client = self.fixture(*rows)
            with self.assertRaises(ValueError):
                resolve_source(client, REPO, kind="tag", ref="v1")

    def test_read_denial_is_not_retried_or_fallback(self):
        client = self.fixture(PermissionError("credential does not allow repository"))
        with self.assertRaises(PermissionError):
            resolve_source(client, REPO)
        client.get.assert_called_once_with(PREFIX)


if __name__ == "__main__":
    unittest.main()
