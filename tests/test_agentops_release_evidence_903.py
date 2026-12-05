"""Regression checks for the shared AgentOps release-path evidence (#903)."""
from gway_remote.inspection_revisions import RELEASES, inspect_revisions
from gway_remote.retention_preview import ROOTS


def test_agentops_revision_inspection_uses_registered_release_root():
    kind, root = ROOTS["gway-agent-ops"]
    assert kind == "home"
    assert RELEASES["gway-agent-ops"] == root + "/current"


def test_agentops_revision_evidence_uses_active_link_not_checkout():
    calls = []

    class Result:
        stdout = "/home/arthe/.local/share/gway-agent-ops/releases/" + "a" * 40 + "\n"

    def runner(argv, **kwargs):
        calls.append(argv)
        return Result()

    rows = inspect_revisions("gway-001", "/tmp/ssh-config", runner=runner)
    row = next(item for item in rows if item["component"] == "gway-agent-ops")
    assert row["installed_sha"] == "a" * 40
    assert row["evidence"] == "release-symlink"
    assert any(argv[-2:] == ["-f", ".local/share/gway-agent-ops/current"] for argv in calls)
