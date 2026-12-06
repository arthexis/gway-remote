import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

FILE = Path(__file__).resolve().parents[2] / "scripts/agentops-status-https-cutover.py"
SPEC = importlib.util.spec_from_file_location("task_status_cutover", FILE)
cutover = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cutover)
RUNTIME = cutover.TASK_GATEWAY_RUNTIME


class TaskStatusCutoverTests(unittest.TestCase):
    def test_provider_preflight_precedes_any_change(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_task_provider", side_effect=RuntimeError),
              patch.object(cutover, "task_flag_policy", return_value=True),
              patch.object(cutover, "remote") as remote,
              patch.object(cutover, "task_status_config") as config):
            with self.assertRaises(RuntimeError):
                cutover.task_status_phase("enable-task-status", RUNTIME)
        remote.assert_not_called()
        config.assert_not_called()

    def test_worker_waits_for_watchtower_confirmation(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_task_provider"),
              patch.object(cutover, "task_flag_policy", return_value=True),
              patch.object(cutover, "remote", return_value=b"wrong"),
              patch.object(cutover, "task_status_config") as config):
            with self.assertRaises(RuntimeError):
                cutover.task_status_phase("enable-task-status", RUNTIME)
        config.assert_not_called()

    def test_rolls_back_watchtower_if_worker_fails(self):
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_task_provider"),
              patch.object(cutover, "task_flag_policy", return_value=True),
              patch.object(cutover, "remote", return_value=b"task_status_https_watchtower=enabled\n") as remote,
              patch.object(cutover, "task_status_config", side_effect=RuntimeError) as config):
            with self.assertRaises(RuntimeError):
                cutover.task_status_phase("enable-task-status", RUNTIME)
        config.assert_called_once_with("node", RUNTIME, True)
        self.assertEqual([c.args[0] for c in remote.call_args_list],
                         ["watchtower-enable-task-status", "watchtower-rollback-task-status"])

    def test_task_flags_are_separate_and_receipt_required(self):
        for role in ("node", "watchtower"):
            self.assertNotEqual(cutover.task_drop(role), cutover.v3_drop(role))
        with (patch.object(cutover, "verify_runtime"),
              patch.object(cutover, "require_task_provider"),
              patch.object(cutover, "check_task_service"),
              patch.object(cutover, "task_flag_policy", return_value=True),
              patch.object(cutover, "remote", return_value=b"task_status_https_returned=0")):
            with self.assertRaises(RuntimeError):
                cutover.task_status_phase("verify-task-status", RUNTIME)
