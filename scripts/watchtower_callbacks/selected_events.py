"""Only enabled inside the pinned Watchtower transaction."""
import os
from pathlib import Path
import re
import runpy

from ansible.plugins.callback import CallbackBase


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "gway_selected_events"
    CALLBACK_NEEDS_WHITELIST = False

    def __init__(self):
        super().__init__()
        stage = runpy.run_path(str(Path(__file__).resolve().parents[1] / "stage-mcp-runtime.py"))
        self.emit = stage["deployment_event"]
        self.labels = stage["reviewed_watchtower_task_names"]()
        attempt = os.environ.get("GWAY_MCP_TRANSACTION_ATTEMPT", "")
        revision = os.environ.get("GWAY_MCP_EVENT_REVISION", "")
        self.attempt = attempt
        self.pattern = stage["TASK_EVENT"]
        self.compatible = None
        if stage["TOKEN"].fullmatch(attempt) and stage["SHA"].fullmatch(revision):
            self.compatible = f"gway_mcp_compatible {attempt} {revision}"

    def v2_runner_on_ok(self, result):
        if (self.compatible and result._task.name == "Identify the verified forward compatible transaction in the local journal"
                and result._result.get("msg") == self.compatible):
            self.emit(f'    "msg": "{self.compatible}"')

    def v2_runner_on_failed(self, result, ignore_errors=False):
        if not ignore_errors:
            self.failure(result, "task_failed")

    def v2_runner_on_unreachable(self, result):
        self.failure(result, "unreachable")

    def failure(self, result, status):
        label = result._task.name
        if (label == "Report only validated gateway admission diagnostics"
                and not result._task.no_log and not result._result.get("_ansible_no_log")):
            msg = result._result.get("msg")
            gate = re.fullmatch(r"watchtower_gate (owner|freeze) ([a-z_]+)(?: .*)?", msg) if isinstance(msg, str) else None
            if gate and re.fullmatch(self.pattern, f"gway_mcp_task_v1 {self.attempt} gate_{gate[1]}_{gate[2]} unknown"):
                status = f"gate_{gate[1]}_{gate[2]}"
        event = f"gway_mcp_task_v1 {self.attempt} {status} {label if label in self.labels else 'unknown'}"
        if re.fullmatch(self.pattern, event):
            self.emit(event)
