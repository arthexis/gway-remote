"""Operator-only real-duration acceptance; never invoke through node_exec.

This is a foreground test on an isolated checkout and temporary ledger. It
does not enable MCP profiles, install a service, or modify the installed
executor. An independently authorized local operator must run it as the
selected executor outside every gway-exec transient unit. The existing
remote worker's 60s cap must not be bypassed by starting this test from it.
"""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import uuid

from gway_remote import node_exec_worker as w
from gway_remote.node_exec_contract import experimental_runtime_seconds


def require_operator_context():
    groups = Path("/proc/self/cgroup").read_text().splitlines()
    unified = [line[3:] for line in groups if line.startswith("0::")]
    if len(unified) != 1 or not unified[0].startswith("/"):
        raise PermissionError("operator cgroup context unavailable")
    if any(re.fullmatch(r"gway-exec-[0-9a-f]{32}\.service", part)
           for part in unified[0].split("/")):
        raise PermissionError("real-duration soak cannot run inside a remote executor job")
    w.require_account()
    w._cgroup_identity()


class OperatorGuard981(unittest.TestCase):
    def test_refuses_nested_executor_context(self):
        from unittest.mock import patch
        with patch.object(Path,"read_text",return_value=
                          "0::/user.slice/gway-exec-"+"a"*32+".service/child\n"), \
             patch.object(w,"require_account") as account:
            with self.assertRaisesRegex(PermissionError,"cannot run inside"):
                require_operator_context()
            account.assert_not_called()

    def test_refuses_missing_unified_context(self):
        from unittest.mock import patch
        with patch.object(Path,"read_text",return_value="2:cpu:/legacy\n"), \
             patch.object(w,"require_account") as account:
            with self.assertRaisesRegex(PermissionError,"context unavailable"):
                require_operator_context()
            account.assert_not_called()


@unittest.skipUnless(os.environ.get("GWAY981_REAL_SOAK") == "1",
                     "explicit independently authorized operator acceptance required")
class RealDuration981(unittest.TestCase):
    def test_operator_foreground_soak(self):
        require_operator_context()
        profile = os.environ.get("GWAY981_SOAK_PROFILE")
        budget = experimental_runtime_seconds(profile)
        node = socket.gethostname()
        if not re.fullmatch(r"gway-[0-9]+", node):
            raise PermissionError("authorized managed test node required")
        root = Path(w.__file__).resolve().parent.parent
        if root == Path("/opt/gway-remote").resolve() or Path("/opt/gway-remote").resolve() in root.parents:
            raise PermissionError("isolated checkout required")
        env = w.user_manager_env()
        directory = Path(tempfile.mkdtemp(prefix="gway981-soak-"))
        jobs = w.Jobs(directory / "jobs.sqlite3", max_active=3)
        key = uuid.uuid4().hex
        unit = w.unit_name(key)
        started = time.monotonic()
        admitted = False
        complete = False

        def launch(argv, **kwargs):
            # Preserve actual unit budgets, identity, resource caps and ACK.
            args = ["--setenv=PYTHONPATH=" + str(root) if x.startswith("--setenv=PYTHONPATH=")
                    else "--working-directory=" + str(directory) if x.startswith("--working-directory=")
                    else x for x in argv]
            assert "--property=RuntimeMaxSec=" + str(budget + 10) in args
            return subprocess.run(args, **kwargs)

        try:
            jobs.submit(node, "exec /bin/sleep " + str(budget + 3),
                        request_id=key, experimental_profile=profile, execute=launch)
            admitted = True
            running = False
            survived_60 = False
            next_report = 0
            while time.monotonic() - started <= budget + 25:
                receipt = jobs.result(key)
                elapsed = time.monotonic() - started
                status = receipt["status"]
                if status == "running":
                    running = True
                    survived_60 |= elapsed >= 65
                    self.assertIsNone(receipt["exit_code"])
                    self.assertIsNone(receipt["finished_at"])
                if elapsed >= next_report:
                    print(json.dumps({"profile":profile,"elapsed_s":round(elapsed,3),
                                      "status":status}),flush=True)
                    next_report += 60
                if status not in ("queued","running"):
                    self.assertEqual(status,"timed_out")
                    self.assertTrue(running and survived_60)
                    self.assertGreaterEqual(elapsed,budget-1)
                    self.assertIsNone(jobs.cleanup_record(key))
                    self.assertEqual(jobs.result(key),receipt)
                    self.assertEqual(w.Jobs(jobs.path,max_active=3).result(key),receipt)
                    self.assertEqual(jobs.runtime_profile_binding(key),budget)
                    self.assertTrue(jobs.rollback_ready()["ready"])
                    print(json.dumps({"profile":profile,"budget_s":budget,
                        "terminal_s":round(elapsed,3),"status":status}),flush=True)
                    complete = True
                    break
                time.sleep(1)
            self.assertTrue(complete,"bounded soak did not reach confirmed terminal receipt")
        finally:
            # Stop only our unique fixture. If evidence is incomplete, keep
            # the temporary ledger for operator reconciliation, not replay.
            stop = subprocess.run(["systemctl","--user","stop",unit],env=env,
                                  capture_output=True,timeout=5)
            if complete:
                shutil.rmtree(directory)
            else:
                print(json.dumps({"fixture_directory":str(directory),"unit":unit,
                                  "admitted":admitted,"stop_returncode":stop.returncode}),flush=True)


if __name__=="__main__":
    unittest.main()
