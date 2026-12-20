"""Hermetic receiver profile rollout: no real host, SSH, sudo or worker writes."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import types

import pytest

from gway_remote import node_exec_profile_policy as policy

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "satellite_profile_reconcile", ROOT / "scripts/reconcile-satellite-runtime-profile.py")
maint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(maint)


def put(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o644)


def enable(node, path):
    return policy._enable_standard(node, path, expected_uid=os.geteuid())


def test_policy_preserves_existing_opt_ins_and_is_idempotent(tmp_path):
    path = tmp_path / "profiles.json"
    put(path, {"nodes": {"gway-001": ["extended", "standard"], "gway-002": ["extended"]}})
    assert enable("gway-005", path)
    assert enable("gway-002", path)
    expected = {"nodes": {"gway-001": ["extended", "standard"],
                          "gway-002": ["extended", "standard"], "gway-005": ["standard"]}}
    assert json.loads(path.read_text()) == expected
    inode = path.stat().st_ino
    assert not enable("gway-005", path)
    assert path.stat().st_ino == inode
    assert path.stat().st_mode & 0o777 == 0o644


def test_missing_policy_only_enables_requested_node(tmp_path):
    path = tmp_path / "profiles.json"
    assert enable("gway-005", path)
    assert json.loads(path.read_text()) == {"nodes": {"gway-005": ["standard"]}}
    assert path.stat().st_nlink == 1


@pytest.mark.parametrize("raw", [
    '{"nodes":{},"nodes":{"gway-001":["standard"]}}',
    '{"nodes":{"gway-001":["standard","standard"]}}',
    '{"nodes":{"gway-001":["other"]}}',
    '{"nodes":{"ocpp-abb-1":["standard"]}}',
    '{"nodes":{},"extra":true}',
])
def test_bad_policy_never_replaced(tmp_path, raw):
    path = tmp_path / "profiles.json"
    path.write_text(raw)
    with pytest.raises(ValueError):
        enable("gway-005", path)
    assert path.read_text() == raw


def test_denies_symlink_writable_hardlink_and_relay(tmp_path):
    path = tmp_path / "profiles.json"
    target = tmp_path / "external"
    put(target, {"nodes": {}})
    path.symlink_to(target)
    with pytest.raises(OSError):
        enable("gway-005", path)
    assert json.loads(target.read_text()) == {"nodes": {}}
    path.unlink()
    put(path, {"nodes": {}})
    path.chmod(0o666)
    with pytest.raises(PermissionError):
        enable("gway-005", path)
    path.chmod(0o644)
    os.link(path, tmp_path / "duplicate")
    with pytest.raises(PermissionError):
        enable("gway-005", path)
    with pytest.raises(PermissionError):
        enable("ocpp-abb-1", path)


def test_concurrent_lock_fails_without_writing(tmp_path):
    import fcntl
    path = tmp_path / "profiles.json"
    lock = tmp_path / ".profiles.json.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            enable("gway-005", path)
        assert not path.exists()
    finally:
        os.close(fd)


def test_independent_context_and_target_are_enforced():
    maint.require_independent("0::/user.slice/user-1000.slice/session-12.scope\n")
    with pytest.raises(PermissionError):
        maint.require_independent("0::/user.slice/gway-exec-" + "0" * 32 + ".service\n")
    with pytest.raises(RuntimeError):
        maint.require_independent("2:cpu:/\n")
    with pytest.raises(PermissionError):
        maint.require_node("gway-002", "gway-005")
    with pytest.raises(PermissionError):
        maint.require_node("gway-001", "gway-001")


def reply_for(request):
    return {"node": request["node"], "request_id": request["request_id"],
            "profile_version": 2, "memory_profile_version": 3,
            "profiles": {"standard": 300}, "profile_memory_bytes": {"standard": 536870912},
            "profile_slot_costs": {"default": 1, "standard": 2, "extended": 3},
            "slot_capacity": 3, "concurrent_jobs_per_node": 3,
            "memory_capacity_bytes": 2**30}


@pytest.mark.parametrize("override", [
    {"node": "gway-002"}, {"request_id": "wrong"}, {"memory_profile_version": 2},
    {"profiles": {}}, {"profile_memory_bytes": {"standard": 134217728}},
    {"profile_slot_costs": {"standard": 3}}, {"slot_capacity": 2},
    {"memory_capacity_bytes": 536870912}, {"concurrent_jobs_per_node": 4},
])
def test_wrong_capability_is_denied(override):
    request = maint.request_for("gway-005")
    reply = reply_for(request)
    assert maint.verify_capability(reply, request)["profile_version"] == 3
    with pytest.raises(RuntimeError):
        maint.verify_capability({**reply, **override}, request)


def test_node_plan_and_apply_reuse_guarded_installer(monkeypatch, tmp_path):
    calls = []
    current = tmp_path / ("a" * 64)
    target = tmp_path / ("b" * 64)
    selected = types.SimpleNamespace(selected_user=lambda: "operator")
    worker = types.SimpleNamespace(configured_max_active=lambda: 4,
                                   profile_memory_capacity=lambda: 2**30)
    monkeypatch.setitem(sys.modules, "gway_remote.node_exec_identity", selected)
    monkeypatch.setitem(sys.modules, "gway_remote.node_exec_worker", worker)
    monkeypatch.setattr(maint.socket, "gethostname", lambda: "gway-005")
    monkeypatch.setattr(maint, "live_package", lambda: target if "install" in calls else current)
    monkeypatch.setattr(maint, "fingerprint", lambda: ("unchanged", "unchanged"))
    monkeypatch.setattr(policy, "allowed_profiles", lambda node: {})
    monkeypatch.setattr(policy, "enable_standard", lambda node: calls.append("policy") or True)
    def run(argv, **kw):
        if "install-package-archive.py" in Path(argv[3]).name:
            assert "--guard-executor" in argv and "--maintenance-transition" in argv
            calls.append("install")
            return json.dumps({"sha256": target.name, "changed": True})
        return ""
    monkeypatch.setattr(maint, "run", run)
    def as_user(user, source, code, payload=None):
        if payload is None:
            assert source == current
            return True
        assert source == target and calls == ["install", "policy"]
        return reply_for(payload)
    monkeypatch.setattr(maint, "run_as", as_user)
    assert maint.node_reconcile("gway-005", "c" * 40, apply=False)["phase"] == "node-plan"
    assert calls == []
    report = maint.node_reconcile("gway-005", "c" * 40, apply=True)
    assert calls == ["install", "policy"]
    assert report["package"] == target.name and not report["gateway_verified"]


def test_gateway_requires_real_remote_profile_before_policy_change(monkeypatch, tmp_path):
    changes = []
    active = tmp_path / ("d" * 40)
    monkeypatch.setitem(sys.modules, "gway_remote.managed_satellite",
                        types.SimpleNamespace(_gateway_probe_source=lambda: active))
    monkeypatch.setattr(maint.socket, "gethostname", lambda: "watchtower")
    monkeypatch.setattr(maint, "run", lambda args, **kw: "gway-mcp")
    monkeypatch.setattr(policy, "enable_standard", lambda node: changes.append(node) or True)
    monkeypatch.setattr(maint, "run_as", lambda user, source, code, payload:
                        {**reply_for(payload), "memory_profile_version": 2})
    with pytest.raises(RuntimeError):
        maint.gateway_reconcile("gway-005", active.name)
    assert changes == []
    def good(user, source, code, payload):
        assert user == "gway-mcp" and source == active
        if isinstance(payload, str):
            return {"standard": 300}
        return reply_for(payload)
    monkeypatch.setattr(maint, "run_as", good)
    report = maint.gateway_reconcile("gway-005", active.name)
    assert changes == ["gway-005"]
    assert report["remote_capability"]["profile_version"] == 3
    assert not report["terminal_execution_verified"]


def test_workflow_is_explicit_reviewed_fixed_and_independent():
    wf = (ROOT / ".github/workflows/satellite-runtime-profile.yml").read_text()
    shell = (ROOT / "scripts/satellite-runtime-profile-root.sh").read_text()
    assert "workflow_dispatch:" in wf and "push:" not in wf
    assert "github.actor == 'arthexis'" in wf and "refs/heads/main" in wf
    assert "head_sha == $revision" in wf and 'conclusion == "success"' in wf
    assert "StrictHostKeyChecking=yes" in wf and "UpdateHostKeys=no" in wf
    assert "StrictHostKeyChecking=no" not in wf and "UserKnownHostsFile=/dev/null" not in wf
    assert "runs-on: [self-hosted, Linux, watchtower]" in wf
    assert "gway-exec-[0-9a-f]{32}" in shell
    assert 'rev-parse --verify HEAD) == "$revision"' in shell
