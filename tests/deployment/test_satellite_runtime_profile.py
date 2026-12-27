"""Hermetic receiver profile rollout: no real host, SSH, sudo or worker writes."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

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


def reply_for(request):
    return {"node": request["node"], "request_id": request["request_id"],
            "profile_version": 2, "memory_profile_version": 3,
            "profiles": {"standard": 300}, "profile_memory_bytes": {"standard": 536870912},
            "profile_slot_costs": {"default": 1, "standard": 2, "extended": 3},
            "slot_capacity": 3, "concurrent_jobs_per_node": 3,
            "memory_capacity_bytes": 2**30}


class SatelliteRuntimeProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.path = self.tmp / "profiles.json"

    def patch(self, obj, name, value):
        patch = mock.patch.object(obj, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def patch_module(self, name, value):
        patch = mock.patch.dict(sys.modules, {name: value})
        patch.start()
        self.addCleanup(patch.stop)

    def test_policy_preserves_existing_opt_ins_and_is_idempotent(self):
        put(self.path, {"nodes": {"gway-001": ["extended", "standard"], "gway-002": ["extended"]}})
        self.assertTrue(enable("gway-005", self.path))
        self.assertTrue(enable("gway-002", self.path))
        expected = {"nodes": {"gway-001": ["extended", "standard"],
                              "gway-002": ["extended", "standard"], "gway-005": ["standard"]}}
        self.assertEqual(json.loads(self.path.read_text()), expected)
        inode = self.path.stat().st_ino
        self.assertFalse(enable("gway-005", self.path))
        self.assertEqual(self.path.stat().st_ino, inode)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)

    def test_missing_policy_only_enables_requested_node(self):
        self.assertTrue(enable("gway-005", self.path))
        self.assertEqual(json.loads(self.path.read_text()), {"nodes": {"gway-005": ["standard"]}})
        self.assertEqual(self.path.stat().st_nlink, 1)

    def test_bad_policy_never_replaced(self):
        for raw in (
            '{"nodes":{},"nodes":{"gway-001":["standard"]}}',
            '{"nodes":{"gway-001":["standard","standard"]}}',
            '{"nodes":{"gway-001":["other"]}}',
            '{"nodes":{"ocpp-abb-1":["standard"]}}',
            '{"nodes":{},"extra":true}',
        ):
            with self.subTest(raw=raw):
                self.path.write_text(raw)
                with self.assertRaises(ValueError):
                    enable("gway-005", self.path)
                self.assertEqual(self.path.read_text(), raw)

    def test_denies_symlink_writable_hardlink_and_relay(self):
        target = self.tmp / "external"
        put(target, {"nodes": {}})
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            enable("gway-005", self.path)
        self.assertEqual(json.loads(target.read_text()), {"nodes": {}})
        self.path.unlink()
        put(self.path, {"nodes": {}})
        self.path.chmod(0o666)
        with self.assertRaises(PermissionError):
            enable("gway-005", self.path)
        self.path.chmod(0o644)
        os.link(self.path, self.tmp / "duplicate")
        with self.assertRaises(PermissionError):
            enable("gway-005", self.path)
        with self.assertRaises(PermissionError):
            enable("ocpp-abb-1", self.path)

    def test_concurrent_lock_fails_without_writing(self):
        import fcntl
        lock = self.tmp / ".profiles.json.lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                enable("gway-005", self.path)
            self.assertFalse(self.path.exists())
        finally:
            os.close(fd)

    def test_independent_context_and_target_are_enforced(self):
        maint.require_independent("0::/user.slice/user-1000.slice/session-12.scope\n")
        with self.assertRaises(PermissionError):
            maint.require_independent("0::/user.slice/gway-exec-" + "0" * 32 + ".service\n")
        with self.assertRaises(RuntimeError):
            maint.require_independent("2:cpu:/\n")
        with self.assertRaises(PermissionError):
            maint.require_node("gway-002", "gway-005")
        with self.assertRaises(PermissionError):
            maint.require_node("gway-001", "gway-001")

    def test_003_requires_independent_console_and_verified_gateway(self):
        maint.require_node("gway-003", "gway-003")
        with self.assertRaises(PermissionError):
            maint.require_node("gway-003", "gway-002")
        with self.assertRaises(PermissionError):
            maint.require_node("gway-004", "gway-004")
        wf = (ROOT / ".github/workflows/satellite-runtime-profile.yml").read_text()
        admission, rest = wf.split("  satellite:\n")
        satellite, gateway = rest.split("  gateway:\n")
        self.assertIn('gway-003) [[ "$PHASE" == gateway-apply ]] || exit 2', admission)
        self.assertIn("inputs.node != 'gway-003'", satellite)
        self.assertIn('case "$NODE" in gway-002|gway-005)', satellite)
        self.assertIn('gway-002|gway-005|gway-003)', gateway)
        for name in ("satellite-receiver-ssh-dispatch.py", "provision-satellite-receiver-ssh.py"):
            self.assertNotIn("gway-003", (ROOT / "scripts" / name).read_text())

    def test_wrong_capability_is_denied(self):
        request = maint.request_for("gway-005")
        reply = reply_for(request)
        self.assertEqual(maint.verify_capability(reply, request)["profile_version"], 3)
        for override in (
            {"node": "gway-002"}, {"request_id": "wrong"}, {"memory_profile_version": 2},
            {"profiles": {}}, {"profile_memory_bytes": {"standard": 134217728}},
            {"profile_slot_costs": {"standard": 3}}, {"slot_capacity": 2},
            {"memory_capacity_bytes": 536870912}, {"concurrent_jobs_per_node": 4},
        ):
            with self.subTest(override=override), self.assertRaises(RuntimeError):
                maint.verify_capability({**reply, **override}, request)

    def test_node_plan_and_apply_reuse_guarded_installer(self):
        calls = []
        current = self.tmp / ("a" * 64)
        target = self.tmp / ("b" * 64)
        self.patch_module("gway_remote.node_exec_identity",
                          types.SimpleNamespace(selected_user=lambda: "operator"))
        delegated = mock.Mock(return_value=False)
        self.patch(maint.pwd, "getpwnam", lambda user: types.SimpleNamespace(pw_uid=1002))
        self.patch_module("gway_remote.node_exec_worker",
                          types.SimpleNamespace(configured_max_active=lambda: 4,
                                                memory_delegated=delegated,
                                                profile_memory_capacity=lambda: 2**30))
        self.patch(maint.socket, "gethostname", lambda: "gway-005")
        self.patch(maint, "live_package", lambda: target if "install" in calls else current)
        self.patch(maint, "fingerprint", lambda: ("unchanged", "unchanged"))
        self.patch(policy, "allowed_profiles", lambda node: {})
        self.patch(policy, "enable_standard", lambda node: calls.append("policy") or True)
        def run(argv, **kw):
            if "install-package-archive.py" in Path(argv[3]).name:
                self.assertIn("--guard-executor", argv)
                self.assertIn("--maintenance-transition", argv)
                calls.append("install")
                return json.dumps({"sha256": target.name, "changed": True})
            return ""
        self.patch(maint, "run", run)
        def as_user(user, source, code, payload=None):
            if payload is None:
                self.assertEqual(source, current)
                return True
            self.assertEqual(source, target)
            self.assertEqual(calls, ["install", "policy"])
            return reply_for(payload)
        self.patch(maint, "run_as", as_user)
        with self.assertRaisesRegex(RuntimeError, "memory controller"):
            maint.node_reconcile("gway-005", "c" * 40, apply=True)
        delegated.assert_called_once_with(1002)
        self.assertEqual(calls, [])
        delegated.return_value = True
        self.assertEqual(maint.node_reconcile("gway-005", "c" * 40, apply=False)["phase"], "node-plan")
        self.assertEqual(calls, [])
        report = maint.node_reconcile("gway-005", "c" * 40, apply=True)
        self.assertEqual(calls, ["install", "policy"])
        self.assertEqual(report["package"], target.name)
        self.assertFalse(report["gateway_verified"])

    def test_gateway_requires_real_remote_profile_before_policy_change(self):
        changes = []
        active = self.tmp / ("d" * 40)
        self.patch_module("gway_remote.managed_satellite",
                          types.SimpleNamespace(_gateway_probe_source=lambda: active))
        self.patch(maint.socket, "gethostname", lambda: "watchtower")
        self.patch(maint, "run", lambda args, **kw: "gway-mcp")
        self.patch(policy, "enable_standard", lambda node: changes.append(node) or True)
        self.patch(maint, "run_as", lambda user, source, code, payload:
                   {**reply_for(payload), "memory_profile_version": 2})
        with self.assertRaises(RuntimeError):
            maint.gateway_reconcile("gway-005", active.name)
        self.assertEqual(changes, [])
        def good(user, source, code, payload):
            self.assertEqual(user, "gway-mcp")
            self.assertEqual(source, active)
            if isinstance(payload, str):
                return {"standard": 300}
            return reply_for(payload)
        self.patch(maint, "run_as", good)
        report = maint.gateway_reconcile("gway-005", active.name)
        self.assertEqual(changes, ["gway-005"])
        self.assertEqual(report["remote_capability"]["profile_version"], 3)
        self.assertFalse(report["terminal_execution_verified"])

        # The policy file can commit while a different runtime goes live.
        revisions = iter((active, active, self.tmp / ("e" * 40)))
        self.patch_module("gway_remote.managed_satellite",
                          types.SimpleNamespace(_gateway_probe_source=lambda: next(revisions)))
        with self.assertRaisesRegex(RuntimeError, "runtime changed during policy verification"):
            maint.gateway_reconcile("gway-005", active.name)
        self.assertEqual(changes, ["gway-005", "gway-005"])

    def test_workflow_is_explicit_reviewed_fixed_and_independent(self):
        wf = (ROOT / ".github/workflows/satellite-runtime-profile.yml").read_text()
        shell = (ROOT / "scripts/satellite-runtime-profile-root.sh").read_text()
        for marker in ("workflow_dispatch:", "github.actor == 'arthexis'", "refs/heads/main",
                       "head_sha == $revision", 'conclusion == "success"',
                       "StrictHostKeyChecking=yes", "UpdateHostKeys=no",
                       "runs-on: [self-hosted, Linux, watchtower]"):
            self.assertIn(marker, wf)
        for marker in ("push:", "StrictHostKeyChecking=no", "UserKnownHostsFile=/dev/null"):
            self.assertNotIn(marker, wf)
        self.assertIn("gway-exec-[0-9a-f]{32}", shell)
        self.assertIn('rev-parse --verify HEAD) == "$revision"', shell)


if __name__ == "__main__":
    unittest.main()
