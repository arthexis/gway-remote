"""Offline verification of explicit ABB receiver package transitions."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/abb-relay-package-transition.py"
SPEC = importlib.util.spec_from_file_location("abb_relay_transition", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TransitionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.marker = self.root / "transition.json"
        self.before = MODULE.OLD_LAYOUT.format("a" * 64)
        self.after = MODULE.OLD_LAYOUT.format("b" * 64)
        for rel in (self.before, self.after):
            (self.root / rel).mkdir(parents=True)
        (self.root / "gway_remote").symlink_to(self.before)
        self.record = {"previous": self.before, "target": self.after, "revision": "c" * 40}
        # The CLI separately requires root; simulate owner metadata for path tests.
        original = MODULE.require_root_path
        patcher = patch.object(MODULE, "require_root_path",
                              side_effect=lambda p, k, m=None: original(p, k, m, uid=os.geteuid()))
        self.addCleanup(patcher.stop)
        patcher.start()
        self.real_readlink = os.readlink
        if os.geteuid() != 0:
            # The pointer's uid guard is exercised by the field CLI and immutable installer.
            patcher = patch.object(MODULE, "read_pointer",
                                  side_effect=lambda root: self.real_readlink(root / "gway_remote"))
            self.addCleanup(patcher.stop)
            patcher.start()

    def invoke(self, *, apply=False, rollback=False, postcheck=lambda _: None):
        return MODULE.reconcile(self.root, self.marker, self.record, apply=apply,
                                rollback=rollback,
                                installer=lambda: MODULE.replace_pointer(self.root, self.before, self.after),
                                postcheck=postcheck)

    def test_plan_has_no_writes_and_apply_repeat_and_rollback_are_bound(self):
        self.assertEqual(self.invoke(), "planned")
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.invoke(apply=True), "applied")
        self.assertEqual(self.invoke(apply=True), "verified")
        self.assertEqual(self.real_readlink(self.root / "gway_remote"), self.after)
        self.assertEqual(self.invoke(rollback=True), "rolled_back")
        self.assertEqual(self.real_readlink(self.root / "gway_remote"), self.before)

    def test_failed_health_check_restores_pointer_and_retains_pending_marker(self):
        def bad(_):
            raise ValueError("writer drift")
        with self.assertRaisesRegex(ValueError, "writer drift"):
            self.invoke(apply=True, postcheck=bad)
        self.assertEqual(self.real_readlink(self.root / "gway_remote"), self.before)
        self.assertEqual(json.loads(self.marker.read_text())["state"], "pending")
        with self.assertRaisesRegex(ValueError, "unfinished"):
            self.invoke(apply=True)

    def test_no_substitute_for_wrong_rollback_revision(self):
        self.invoke(apply=True)
        self.record["revision"] = "d" * 40
        with self.assertRaisesRegex(ValueError, "unexpected transition"):
            self.invoke(rollback=True)

    def test_busy_ledger_blocks_and_idle_ledger_reserves_write(self):
        ledger = self.root / "jobs.sqlite3"
        with sqlite3.connect(ledger) as writer:
            writer.execute("CREATE TABLE jobs (status)")
            writer.execute("INSERT INTO jobs VALUES ('queued')")
        with self.assertRaisesRegex(ValueError, "queued or running"):
            with MODULE.idle_ledger(ledger, os.geteuid(), exclusive=True):
                self.fail("busy ledger admitted")
        with sqlite3.connect(ledger) as writer:
            writer.execute("UPDATE jobs SET status='succeeded'")
        with MODULE.idle_ledger(ledger, os.geteuid(), exclusive=True):
            with sqlite3.connect(ledger, timeout=0) as other:
                with self.assertRaises(sqlite3.OperationalError):
                    other.execute("INSERT INTO jobs VALUES ('queued')")

    def test_owner_workflow_only_accepts_protected_main_and_pinned_existing_route(self):
        repo = SCRIPT.parents[1]
        entry = repo / "scripts/abb-csms-relay-owner-workflow.sh"
        workflow = (repo / ".github/workflows/ocpp-abb-csms-relay.yml").read_text()
        subprocess.run(["bash", "-n", str(entry)], check=True)
        shell = entry.read_text()
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertIn('test "$REQUESTED_REVISION" = "$GITHUB_SHA"', workflow)
        self.assertIn("group: ocpp-abb-1-deployment", workflow)
        self.assertIn("env -u GH_TOKEN", workflow)
        self.assertIn("StrictHostKeyChecking=yes", shell)
        self.assertIn('$(id -un)" == ubuntu', shell)
        self.assertIn("--previous-package-sha256", shell)
        self.assertNotIn("systemctl restart", shell)
        self.assertNotIn("sudoers", shell)

    def test_receiver_only_reconciliation_preserves_product_declarations(self):
        repo = SCRIPT.parents[1]
        entry = repo / "scripts/reconcile-abb-deployment-target.sh"
        subprocess.run(["bash", "-n", str(entry)], check=True)
        shell = entry.read_text()
        self.assertIn("receiver-plan|receiver-apply", shell)
        self.assertIn("stage+=(--preserve-reports)", shell)
        self.assertIn("existing application pins changed", shell)
        self.assertIn("pins_before=$(sha256sum /etc/gway-remote/abb-deployments.json)", shell)
        self.assertIn("--guard-executor", shell)
        self.assertIn('[[ $(fingerprint) == "$before" ]]', shell)
        self.assertLess(shell.index("ABB_RECEIVER_UPDATED_NO_APPLICATION_DECLARATION_CHANGE"),
                        shell.index('"${stage[@]}" --apply'))
        self.assertIn('echo ABB_RECEIVER_UPDATED_NO_APPLICATION_DECLARATION_CHANGE\n  exit 0', shell)

    def test_receiver_only_workflow_requires_exact_successful_owner_plan(self):
        import textwrap
        workflow = (SCRIPT.parents[1] / ".github/workflows/abb-receiver-reconcile.yml").read_text()
        self.assertIn("github.actor == 'arthexis'", workflow)
        self.assertIn("group: ocpp-abb-1-deployment", workflow)
        self.assertIn("options: [receiver-plan, receiver-apply]", workflow)
        self.assertIn("test \"$REVIEWED_REVISION\" = \"$GITHUB_SHA\"", workflow)
        self.assertIn("actions/workflows/abb-receiver-reconcile.yml --jq .id", workflow)
        self.assertIn('.event == "workflow_dispatch"', workflow)
        self.assertIn('.actor.login == "arthexis"', workflow)
        self.assertIn('.conclusion == "success" and .display_title == $title', workflow)
        self.assertIn('test -z "$PLAN_RUN_ID"', workflow)
        self.assertIn('env -u GH_TOKEN bash scripts/reconcile-abb-deployment-target.sh "$MODE"', workflow)
        self.assertNotIn("systemctl restart", workflow)
        script = textwrap.dedent(workflow.split("        run: |\n", 1)[1])
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)
