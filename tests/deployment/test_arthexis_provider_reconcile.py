"""Regression tests for exact discovery and manifest-only ABB recovery."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TASKS = (ROOT / "deploy/abb/arthexis-drive.yml").read_text()
SCRIPT = (ROOT / "scripts/reconcile-arthexis-main.sh").read_text()
WORKFLOW = (ROOT / ".github/workflows/arthexis-abb-auto.yml").read_text()
RECOVERY = (ROOT / "deploy/abb/arthexis-provider-reconcile.yml").read_text()


def declarations(scopes):
    return [{"name": name, "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": scope == "read",
            "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}}
            for name, scope in scopes.items()]


def validate_discovery(tools, mode="compatible"):
    task = TASKS.split("Verify actual private socket discovery before advertising Drive", 1)[1]
    code = textwrap.dedent(task.split("      - |\n", 1)[1].split('      - "{{ source }}', 1)[0])
    rows = [{"id": 1, "result": {"protocolVersion": "2025-03-26"}},
            {"id": 2, "result": {"tools": tools}}]
    output = "\n".join(json.dumps(row) for row in rows)
    with patch.object(sys, "argv", ["-c", "/fixture/bridge", mode]), patch.object(
            subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=output)) as run:
        exec(compile(code, "<discovery>", "exec"), {})
        request = run.call_args.kwargs["input"]
        assert [json.loads(line)["method"] for line in request.splitlines()] == [
            "initialize", "notifications/initialized", "tools/list"]


class ProviderReconcileTests(unittest.TestCase):
    def test_installer_accepts_changed_catalogs(self):
        a = declarations({"new_read": "read", "new_write": "execute"})
        for tools in (a, a[:1], a[1:], [], declarations({"renamed": "read"})):
            validate_discovery(tools)

    def test_installer_rejects_malformed_catalog(self):
        tools = declarations({"new_read": "read"})
        invalid = [tools + tools, [{"name": "bad/name", "inputSchema": {"type": "object"}}],
                   [{"name": "new_read", "inputSchema": {"type": "array"}}],
                   [{**tools[0], "annotations": {"readOnlyHint": "true"}}]]
        for bad in invalid:
            with self.assertRaises(AssertionError):
                validate_discovery(bad)

    def test_manifest_recovery_owner_only_and_distinct_from_install(self):
        self.assertIn("reconcile_active_provider:", WORKFLOW)
        self.assertIn('[[ "$TARGET" == active && -z "$RETRY_FAILED_REQUEST" ]]', WORKFLOW)
        branch = SCRIPT.split('if [[ "$provider_only" == 1 || "$pair" == 1 ]]; then', 1)[1].split(
            'if [[ "$active" ==', 1)[0]
        for required in ('deployments_drained()', 'request_status(', 'flock -n 9',
                         'arthexis-provider-reconcile.yml', 'app_before', 'exit 0'):
            self.assertIn(required, branch)
        for forbidden in ('accept(', 'stage-abb-deployments', 'arthexis.yml', 'retry_failed_request'):
            self.assertNotIn(forbidden, branch)
        self.assertIn("arthexis_provider_only: true", RECOVERY)
        self.assertIn("activation.ready(source)", RECOVERY)
        self.assertNotIn("activation.activate(", RECOVERY)
        self.assertNotIn("migrate", RECOVERY)
        self.assertEqual(TASKS.count("when: not (arthexis_provider_only | default(false) | bool)"), 2)
        self.assertIn("active provider manifest stale", SCRIPT)


    def test_stable_metadata_resolves_only_at_discovery(self):
        import os
        import tempfile
        import yaml
        from gway_remote import mcp_installed_providers as installed

        tasks = yaml.safe_load(TASKS)
        writes = [task["ansible.builtin.copy"] for task in tasks if "ansible.builtin.copy" in task
                  and "when" not in task]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0]["dest"], "/etc/gway-mcp-providers/arthexis.json")
        from jinja2 import Environment, StrictUndefined
        env = Environment(undefined=StrictUndefined)
        env.filters["to_json"] = json.dumps
        template = env.from_string(writes[0]["content"])
        for body in (TASKS, RECOVERY, SCRIPT, (ROOT / "deploy/abb/arthexis.yml").read_text()):
            self.assertNotIn("mcp_installed_providers", body)
        data = dict(installed.ARTHEXIS_MANIFEST)
        self.assertEqual(data, installed.ARTHEXIS_MANIFEST)
        self.assertEqual(set(data), {"source_id", "executable", "argv"})
        self.assertNotIn("ls-remote", RECOVERY)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifests = root / "manifests"
            manifests.mkdir()
            manifest = manifests / "arthexis.json"
            manifest.write_text(json.dumps(data))
            raw = manifest.read_bytes()
            link = root / "current"
            real = Path.lstat

            def owned(path):
                info = list(real(path))
                info[4] = 0
                if path == Path("/tmp"):
                    info[0] &= ~0o022
                return os.stat_result(info)

            with patch.object(installed, "ARTHEXIS_ROOT", root), patch.object(Path, "lstat", owned):
                for revision in ("a"*40, "b"*40):
                    source = root / "releases" / revision / "source"
                    bridge = source / "scripts/drive-provider-bridge.py"
                    bridge.parent.mkdir(parents=True)
                    bridge.write_bytes(b"never executed")
                    bridge.chmod(0o755)
                    legacy = json.loads(template.render(source=str(source), arthexis_revision=revision))
                    self.assertEqual(legacy, dict(source_id="arthexis", revision=revision,
                                                  executable=str(bridge), argv=[str(bridge)]))
                    manifest.write_text(json.dumps(legacy))
                    pinned, = installed.discover_installed_providers(manifests)
                    self.assertEqual(pinned.revision, revision)
                    self.assertEqual(pinned.argv, (str(bridge),))
                    for label in ("PYREADBACK", "PYMANIFEST"):
                        code = SCRIPT.split("<<'" + label + "'\n")[1].split("\n" + label)[0]
                        code = code.replace("/opt/arthexis/", str(root) + "/").replace(
                            "/etc/gway-mcp-providers/arthexis.json", str(manifest))
                        with patch.object(sys, "argv", ["-", revision]):
                            exec(code, {})
                            manifest.write_bytes(raw)
                            with self.assertRaises(RuntimeError):
                                exec(code, {})
                            manifest.write_text(json.dumps(legacy))
                    for invalid in (dict(data, revision=revision), dict(legacy, revision="c"*40),
                                    dict(legacy, revision=True), dict(legacy, deployment=None),
                                    dict(legacy, argv=[str(bridge), "--admin"]),
                                    dict(legacy, argv=data["argv"])):
                        manifest.write_text(json.dumps(invalid))
                        with self.assertRaisesRegex(ValueError, "invalid legacy Arthexis"):
                            installed.discover_installed_providers(manifests)
                    manifest.write_bytes(raw)
                    (source.parent / ".complete").write_text(revision + "\n")
                    link.unlink(missing_ok=True)
                    link.symlink_to(source)
                    registration, = installed.discover_installed_providers(manifests)
                    self.assertEqual(registration.revision, revision)
                    self.assertEqual(registration.argv, (str(bridge),))
                    self.assertIsNone(registration.deployment)
                    self.assertEqual(manifest.read_bytes(), raw)
                for extra in ({"argv": [data["executable"], "--admin"]}, {"tools": []},
                              {"scope": "execute"}, {"deployment": {}}, {"source_id": "other"}):
                    manifest.write_text(json.dumps(dict(data, **extra)))
                    with self.assertRaises(ValueError):
                        installed.discover_installed_providers(manifests)
                manifest.write_bytes(raw)
                bridge.chmod(0o777)
                with self.assertRaises(ValueError):
                    installed.discover_installed_providers(manifests)
                bridge.chmod(0o755)
                (root / ".activation-pending").touch()
                with self.assertRaises(ValueError):
                    installed._active_arthexis()
                other = dict(source_id="other", revision="c"*40, executable=str(bridge), argv=[str(bridge)])
                (manifests / "other.json").write_text(json.dumps(other))
                visible, = installed.discover_installed_providers(manifests)
                self.assertEqual(visible.source_id, "other")

    def test_workflow_only_metadata_can_skip_admission(self):
        import yaml
        spec = yaml.load(WORKFLOW, Loader=yaml.BaseLoader)
        step = spec["jobs"]["deploy"]["steps"][-1]["run"]
        body = "set -eu\n" + step[step.index('if [[ "$RECONCILE_ACTIVE_PROVIDER"'):]
        # Intercept the final exec in a disposable shell, with no network or node.
        body = body.replace("exec bash scripts/reconcile-arthexis-main.sh", "exec printf '%s '")
        body = body.replace("python3 scripts/arthexis-main-admission.py", "echo guarded >&2; exit 42")
        env = dict(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="arthexis",
                   GITHUB_SHA="a"*40, TARGET="active", RETRY_FAILED_REQUEST="", PREVIEW_ONLY="0",
                   INSTALL_INTERCALLER="0", RECONCILE_ACTIVE_PROVIDER="1")
        def run(**changes):
            return subprocess.run(["bash", "-c", body], env=dict(env, **changes),
                                  capture_output=True, text=True)
        self.assertEqual(run().stdout, "a"*40 + " active  1 0 0 ")
        for changes in ({"TARGET": "a"*40}, {"GITHUB_ACTOR": "other"}, {"PREVIEW_ONLY": "1"},
                        {"INSTALL_INTERCALLER": "1"}, {"RETRY_FAILED_REQUEST": "1"*32},
                        {"RECONCILE_ACTIVE_PROVIDER": "0"}):
            self.assertNotEqual(run(**changes).returncode, 0)
        self.assertEqual(run(RECONCILE_ACTIVE_PROVIDER="0", TARGET="b"*40).returncode, 42)

    def test_metadata_never_finalizes_pending_receipts(self):
        import os
        import tempfile
        from gway_remote import mcp_deployment_broker as broker
        code = SCRIPT.split("<<'PYDRAIN'\n", 1)[1].split("\nPYDRAIN", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / broker.LOCK_NAME).touch(mode=0o600)
            pending = state / "pending-cleanup-arthexis.json"
            pending.write_bytes(b"{}")
            with patch.object(broker, "STATE_DIR", state), patch.object(broker, "_finalize_pending") as finalize, \
                    patch.object(sys, "path", sys.path[:]), patch.object(sys, "argv", ["-", "a"*40, "1"]):
                namespace = {}
                try:
                    with self.assertRaisesRegex(RuntimeError, "cleanup pending"):
                        exec(compile(code, "<drain>", "exec"), namespace)
                finally:
                    for fd in namespace.get("locks", ()):
                        os.close(fd)
                finalize.assert_not_called()
                self.assertEqual(pending.read_bytes(), b"{}")
