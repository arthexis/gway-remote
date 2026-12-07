"""Opt-in real systemd/cgroup acceptance on an authorized Linux executor.

Run against an isolated checkout: GWAY981_REAL_CGROUP=1 PYTHONPATH=. python3
-m unittest discover -s tests/core -p test_node_exec_cgroup_981.py -v
No services are installed. Only uniquely named transient fixture units are used.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from gway_remote import node_exec_worker as w


@unittest.skipUnless(os.environ.get("GWAY981_REAL_CGROUP") == "1",
                     "explicit real user-systemd acceptance required")
class RealCgroup981(unittest.TestCase):
    def test_receipt_waits_for_separate_session_and_releases_capacity(self):
        env = w.user_manager_env()
        root = Path(w.__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(prefix="gway981-real-") as d:
            directory = Path(d)
            marker = directory / "child.json"
            jobs = w.Jobs(directory / "jobs.sqlite3", max_active=3)
            key = uuid.uuid4().hex
            unit = w.unit_name(key)
            child = (
                "import os,signal,time,pathlib,sys,json;"
                "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                "pathlib.Path(sys.argv[1]).write_text(json.dumps([os.getpid(),os.getsid(0),"
                "pathlib.Path('/proc/self/cgroup').read_text(),"
                "pathlib.Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]]));"
                "time.sleep(10)"
            )
            parent = (
                "import subprocess as s,sys,time,pathlib;"
                "p=s.Popen([sys.executable,'-c'," + repr(child) + ",sys.argv[1]],"
                "start_new_session=True,stdin=s.DEVNULL,stdout=s.DEVNULL,stderr=s.DEVNULL);"
                "deadline=time.monotonic()+3\n"
                "while not pathlib.Path(sys.argv[1]).exists() and time.monotonic()<deadline:"
                "time.sleep(.01)\nassert pathlib.Path(sys.argv[1]).exists()"
            )
            command = "exec " + shlex.join([sys.executable, "-c", parent, str(marker)])
            # Capture the real launcher argv but change only checkout path and
            # fixture runtime cap; never call the installed worker or real DB.
            captured = []
            jobs.submit("gway-001", command, request_id=key,
                        execute=lambda argv, **kw: captured.append(list(argv)))
            argv = captured[0]
            self.assertIn("--property=RuntimeMaxSec=70", argv)
            self.assertIn("--property=TimeoutStopSec=2s", argv)
            argv = [
                "--setenv=PYTHONPATH=" + str(root) if a.startswith("--setenv=PYTHONPATH=")
                else "--property=RuntimeMaxSec=15s" if a.startswith("--property=RuntimeMaxSec=")
                else "--working-directory=" + str(directory) if a.startswith("--working-directory=")
                else a for a in argv
            ]
            argv[1:1] = ["--wait", "--quiet"]
            started = time.monotonic()
            proc = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            saw_live = False
            saw_staged_live = False
            staged_ms = None
            terminal_ms = None

            def child_live():
                if not marker.exists():
                    return False
                pid, sid, group, start = json.loads(marker.read_text())
                self.assertEqual(pid, sid)
                self.assertIn(unit, group)
                try:
                    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                    return fields[19] == start and fields[0] != "Z"
                except FileNotFoundError:
                    return False

            try:
                deadline = started + 18
                while time.monotonic() < deadline:
                    live = child_live()
                    saw_live |= live
                    staged = jobs.cleanup_record(key)
                    if staged and staged["outcome"] is not None:
                        if staged_ms is None:
                            staged_ms = (time.monotonic() - started) * 1000
                        saw_staged_live |= live
                    result = jobs.result(key)
                    if result["status"] in ("queued", "running"):
                        self.assertIsNone(result["exit_code"])
                        self.assertIsNone(result["finished_at"])
                    else:
                        terminal_ms = (time.monotonic() - started) * 1000
                        self.assertFalse(child_live(), "terminal result before descendant cleanup")
                        self.assertEqual((result["status"], result["exit_code"]), ("succeeded", 0))
                        self.assertEqual(result, jobs.result(key))
                        self.assertIsNone(jobs.cleanup_record(key))
                        break
                    time.sleep(.03)
                self.assertTrue(saw_live)
                self.assertTrue(saw_staged_live)
                self.assertIsNotNone(terminal_ms, "no terminal receipt")
                self.assertIsNotNone(staged_ms)
                unit_exit = proc.wait(timeout=4)
                print(json.dumps({"stage_ms": round(staged_ms, 1),
                                  "terminal_ms": round(terminal_ms, 1),
                                  "cleanup_observation_ms": round(terminal_ms - staged_ms, 1),
                                  "unit_exit": unit_exit,
                                  "child_alive_after": child_live()}), flush=True)
                self.assertFalse(child_live())
            finally:
                subprocess.run(["systemctl", "--user", "stop", unit], env=env,
                               capture_output=True, timeout=4)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)


if __name__ == "__main__":
    unittest.main()
