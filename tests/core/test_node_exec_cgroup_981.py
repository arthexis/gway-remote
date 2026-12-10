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
    def test_real_experimental_unit_runtime_properties(self):
        # Short, self-expiring commands, NOT 5/15-minute real soak tests.
        env = w.user_manager_env()
        root = Path(w.__file__).resolve().parent.parent
        for profile, budget in (("standard", 300), ("extended", 900)):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory(prefix="gway981-profile-") as d:
                directory = Path(d)
                jobs = w.Jobs(directory / "jobs.sqlite3", max_active=3)
                key = uuid.uuid4().hex
                unit = w.unit_name(key)
                captured = []
                jobs.submit("gway-001", "sleep 2; printf synthetic", request_id=key,
                            experimental_profile=profile,
                            execute=lambda argv, **kw: captured.append(list(argv)))
                argv = [
                    "--setenv=PYTHONPATH=" + str(root) if x.startswith("--setenv=PYTHONPATH=")
                    else "--working-directory=" + d if x.startswith("--working-directory=")
                    else x for x in captured[0]
                ]
                argv[1:1] = ["--wait", "--quiet"]
                proc = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 7
                    runtime = None
                    while time.monotonic() < deadline and proc.poll() is None:
                        r = subprocess.run(["systemctl", "--user", "show", unit,
                                            "--property=RuntimeMaxUSec", "--value"],
                                           env=env, capture_output=True, text=True, timeout=2)
                        value = r.stdout.strip()
                        if r.returncode == 0 and value and value != "infinity":
                            runtime = value
                            break
                        time.sleep(.05)
                    self.assertIsNotNone(runtime)
                    # systemd renders a human-readable duration; verify
                    # against its own parser, rather than a locale assumption.
                    parsed = subprocess.run(["systemd-analyze", "timespan", runtime],
                                            capture_output=True, text=True, check=True, timeout=2)
                    expected = (budget + 10) * 1000000
                    micros = [line.split(":", 1)[1].strip().replace("us", "").replace("µs", "").strip()
                              for line in parsed.stdout.splitlines() if line.strip().startswith("μs:")]
                    # RuntimeMaxUSec is usually '5min 10s' / '15min 10s'.
                    self.assertTrue(str(expected) in parsed.stdout.replace(",", ""),
                                    parsed.stdout)
                    self.assertEqual(proc.wait(timeout=6), 0)
                    result = jobs.result(key)
                    self.assertEqual((result["status"], result["stdout"]), ("succeeded", "synthetic"))
                    self.assertEqual(jobs.row(key)["runtime_seconds"], budget)
                    print(json.dumps({"profile":profile,"reserved_seconds":budget,
                                      "unit_runtime":runtime,"status":result["status"]}), flush=True)
                finally:
                    subprocess.run(["systemctl", "--user", "stop", unit], env=env,
                                   capture_output=True, timeout=3)
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)

    def test_real_unit_death_at_stage_commit(self):
        """SIGKILL the actual main process in the bound transient unit."""
        env = w.user_manager_env()
        root = Path(w.__file__).resolve().parent.parent
        script = """
import os, signal, sys
from contextlib import contextmanager
from unittest.mock import patch
from gway_remote import node_exec_worker as w
path, key, phase = sys.argv[1:]
j = w.Jobs(path, max_active=3)
original = j.connection
class Connection:
    def __init__(self, db):
        self.db = db
        self.hit = False
    def execute(self, sql, *args):
        result = self.db.execute(sql, *args)
        if "UPDATE job_cleanup SET outcome=" in sql:
            self.hit = True
            if phase == "before":
                os.kill(os.getpid(), signal.SIGKILL)
        return result
@contextmanager
def fault():
    with original() as db:
        proxy = Connection(db)
        yield proxy
    if proxy.hit and phase == "after":
        os.kill(os.getpid(), signal.SIGKILL)
with patch.object(w, "Jobs", return_value=j), patch.object(j, "connection", side_effect=fault):
    w.worker(path, key, managed=True)
"""
        for phase in ("before", "after"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory(prefix="gway981-crash-") as d:
                directory = Path(d)
                marker = directory / "child.json"
                jobs = w.Jobs(directory / "jobs.sqlite3", max_active=3)
                key = uuid.uuid4().hex
                unit = w.unit_name(key)
                child = ("import os,signal,time,pathlib,sys,json;"
                         "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                         "pathlib.Path(sys.argv[1]).write_text(json.dumps([os.getpid(),"
                         "pathlib.Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]]));"
                         "time.sleep(12)")
                parent = ("import subprocess as s,sys,time,pathlib;"
                          "p=s.Popen([sys.executable,'-c'," + repr(child) + ",sys.argv[1]],"
                          "start_new_session=True,stdin=s.DEVNULL,stdout=s.DEVNULL,stderr=s.DEVNULL);"
                          "deadline=time.monotonic()+3\n"
                          "while not pathlib.Path(sys.argv[1]).exists() and time.monotonic()<deadline:"
                          "time.sleep(.01)\nassert pathlib.Path(sys.argv[1]).exists()\nprint('synthetic')")
                command = "exec " + shlex.join([sys.executable, "-c", parent, str(marker)])
                jobs.submit("gway-001", command, request_id=key, execute=lambda *a, **kw: None)
                argv = ["systemd-run", "--wait", "--quiet", "--user", "--collect",
                        "--unit=" + unit, "--property=RuntimeMaxSec=15s",
                        "--property=TimeoutStopSec=2s", "--property=KillMode=control-group",
                        "--property=Restart=no", "--setenv=PYTHONPATH=" + str(root),
                        "--working-directory=" + d, sys.executable, "-c", script,
                        str(jobs.path), key, phase]
                started = time.monotonic()
                proc = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                def live():
                    if not marker.exists():
                        return False
                    pid, start = json.loads(marker.read_text())
                    try:
                        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                        return fields[19] == start and fields[0] != "Z"
                    except FileNotFoundError:
                        return False
                saw_live = False
                try:
                    deadline = started + 18
                    while proc.poll() is None and time.monotonic() < deadline:
                        saw_live |= live()
                        result = jobs.result(key)
                        if live():
                            self.assertEqual(result["status"], "running")
                        time.sleep(.04)
                    self.assertNotEqual(proc.wait(timeout=3), 0)
                    self.assertTrue(saw_live)
                    self.assertFalse(live())
                    reopened = w.Jobs(jobs.path, max_active=3)
                    with reopened.connection() as db:
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    if phase == "before":
                        self.assertEqual(reopened.result(key)["status"], "running")
                        # Simulate passage of the existing 90s stale margin,
                        # without extending the real 60s execution budget.
                        from datetime import datetime, timezone, timedelta
                        with reopened.connection() as db:
                            db.execute("UPDATE jobs SET created_at=? WHERE id=?",
                                       ((datetime.now(timezone.utc)-timedelta(seconds=120)).isoformat(), key))
                        expected = "unknown"
                    else:
                        expected = "succeeded"
                    result = reopened.result(key)
                    self.assertEqual(result["status"], expected)
                    self.assertEqual(result["stdout"], "synthetic\n" if phase == "after" else "")
                    self.assertEqual(result, reopened.result(key))
                    self.assertIsNone(reopened.cleanup_record(key))
                    from unittest.mock import Mock
                    duplicate = Mock()
                    reopened.submit("gway-001", command, request_id=key, execute=duplicate)
                    duplicate.assert_not_called()
                    print(json.dumps({"phase":phase,"receipt":expected,
                                      "elapsed_ms":round((time.monotonic()-started)*1000,1),
                                      "child_alive":live()}), flush=True)
                finally:
                    subprocess.run(["systemctl", "--user", "stop", unit], env=env,
                                   capture_output=True, timeout=4)
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)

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
