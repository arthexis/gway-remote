"""Regression tests for exact discovery and manifest-only ABB recovery."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch

from gway_remote.node_exec_contract import (ABB_ARTHEXIS_CATALOGS, ABB_ARTHEXIS_SCOPES,
                                           ABB_ARTHEXIS_CURRENT_SCOPES, ABB_ARTHEXIS_TRAIN_SETUP_CATALOG)

ROOT = Path(__file__).resolve().parents[2]
TASKS = (ROOT / "deploy/abb/arthexis-drive.yml").read_text()
SCRIPT = (ROOT / "scripts/reconcile-arthexis-main.sh").read_text()
WORKFLOW = (ROOT / ".github/workflows/arthexis-abb-auto.yml").read_text()
RECOVERY = (ROOT / "deploy/abb/arthexis-provider-reconcile.yml").read_text()


def declarations(scopes):
    return [{"name": name, "annotations": {"readOnlyHint": scope == "read",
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
    def test_installer_matches_all_exact_federated_catalog_versions(self):
        for scopes in ABB_ARTHEXIS_CATALOGS:
            with self.subTest(count=len(scopes)):
                validate_discovery(declarations(scopes))
                if len(scopes) not in (20, 28, 31, 33, 37, 38):
                    with self.assertRaises(AssertionError):
                        validate_discovery(declarations(scopes), "webhook")
        validate_discovery(declarations(ABB_ARTHEXIS_SCOPES), "webhook")
        validate_discovery(declarations(ABB_ARTHEXIS_CURRENT_SCOPES), "webhook")

    def test_installer_rejects_partial_duplicate_or_misannotated_webhooks(self):
        tools = declarations(ABB_ARTHEXIS_SCOPES)
        for bad in (tools[:-1], tools + [tools[-1]]):
            with self.assertRaises(AssertionError):
                validate_discovery(bad)
        for tool in tools:
            if not tool["name"].startswith("arthexis_webhook_"):
                continue
            for key, value in tool["annotations"].items():
                with self.subTest(tool=tool["name"], key=key):
                    bad = copy.deepcopy(tools)
                    changed = next(t for t in bad if t["name"] == tool["name"])
                    changed["annotations"][key] = not value
                    with self.assertRaises(AssertionError):
                        validate_discovery(bad)
                    changed["annotations"].pop(key)
                    with self.assertRaises((AssertionError, KeyError)):
                        validate_discovery(bad)

    def test_installer_rejects_partial_or_misannotated_release_train(self):
        tools = declarations(ABB_ARTHEXIS_CURRENT_SCOPES)
        for bad in (tools[1:], tools + [tools[-1]]):
            with self.assertRaises(AssertionError):
                validate_discovery(bad)
        for tool in tools:
            if not tool["name"].startswith(("arthexis_drive_release_train_", "arthexis_drive_issue_", "arthexis_observation_")):
                continue
            for key, value in tool["annotations"].items():
                bad = copy.deepcopy(tools)
                changed = next(t for t in bad if t["name"] == tool["name"])
                changed["annotations"][key] = not value
                with self.assertRaises(AssertionError):
                    validate_discovery(bad)

    def test_installer_admits_exact_execute_only_browser_pairing_catalog(self):
        previous = declarations(ABB_ARTHEXIS_TRAIN_SETUP_CATALOG)
        current = declarations(ABB_ARTHEXIS_CURRENT_SCOPES)
        self.assertEqual(len(previous), 37)
        self.assertEqual(len(current), 38)
        for mode in ("compatible", "webhook"):
            validate_discovery(previous, mode)
            validate_discovery(current, mode)
            tool = next(t for t in current if t["name"] == "arthexis_browser_authenticate")
            for key, value in tool["annotations"].items():
                for missing in (False, True):
                    bad = copy.deepcopy(current)
                    changed = next(t for t in bad if t["name"] == tool["name"])
                    if missing:
                        changed["annotations"].pop(key)
                    else:
                        changed["annotations"][key] = not value
                    with self.assertRaises((AssertionError, KeyError)):
                        validate_discovery(bad, mode)
            bad = copy.deepcopy(current)
            next(t for t in bad if t["name"] == tool["name"])["name"] = "arthexis_browser_enroll"
            with self.assertRaises(AssertionError):
                validate_discovery(bad, mode)

    def test_manifest_recovery_owner_only_and_distinct_from_install(self):
        self.assertIn("reconcile_active_provider:", WORKFLOW)
        self.assertIn('[[ -z "$RETRY_FAILED_REQUEST" ]]', WORKFLOW)
        branch = SCRIPT.split('if [[ "$provider_only" == 1 ]]; then', 1)[1].split(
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
