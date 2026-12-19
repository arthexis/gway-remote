"""Opt-in bounded real short-job and local polling benchmark for #981."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from gway_remote import node_exec_worker as w


def distribution(values):
    s = sorted(values)
    return {"n":len(s),"median_ms":round(statistics.median(s),3),
            "p95_ms":round(s[(95*len(s)+99)//100-1],3),"max_ms":round(s[-1],3)}


@unittest.skipUnless(os.environ.get("GWAY981_REAL_BENCH") == "1", "explicit bounded benchmark required")
class Bench981(unittest.TestCase):
    def test_short_jobs_and_polling(self):
        env=w.user_manager_env()
        root=Path(w.__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory(prefix="gway981-bench-") as d:
            j=w.Jobs(Path(d)/"jobs.sqlite3",max_active=3)
            short=[]; stage=[]; poll=[]; final=[]
            for _ in range(8):
                key=uuid.uuid4().hex
                captured=[]
                start=time.monotonic()
                j.submit("gway-001","printf synthetic",request_id=key,execute=lambda argv,**kw:captured.append(list(argv)))
                argv=["--setenv=PYTHONPATH="+str(root) if a.startswith("--setenv=PYTHONPATH=")
                      else "--working-directory="+d if a.startswith("--working-directory=")
                      else "--property=RuntimeMaxSec=8s" if a.startswith("--property=RuntimeMaxSec=")
                      else a for a in captured[0]]
                argv[1:1]=["--wait","--quiet"]
                proc=subprocess.Popen(argv,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                first=None
                try:
                    deadline=start+8
                    while time.monotonic()<deadline:
                        record=j.cleanup_record(key)
                        if first is None and record and record["outcome"] is not None:
                            first=time.monotonic()
                        t=time.perf_counter_ns()
                        result=j.result(key)
                        poll.append((time.perf_counter_ns()-t)/1e6)
                        if result["status"]=="succeeded":
                            end=time.monotonic()
                            self.assertEqual(result["stdout"],"synthetic")
                            short.append((end-start)*1000)
                            if first is not None: stage.append((end-first)*1000)
                            break
                        time.sleep(.02)
                    else:
                        self.fail("short job did not finish within fixture bound")
                    self.assertEqual(proc.wait(timeout=3),0)
                    t=time.perf_counter_ns()
                    j.result(key)
                    final.append((time.perf_counter_ns()-t)/1e6)
                finally:
                    subprocess.run(["systemctl","--user","stop",w.unit_name(key)],env=env,
                                   capture_output=True,timeout=3)
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)
            def reader(_):
                values=[]
                for _ in range(20):
                    t=time.perf_counter_ns()
                    result=j.result(key)
                    values.append((time.perf_counter_ns()-t)/1e6)
                    self.assertEqual(result["status"],"succeeded")
                return values
            out={"short":distribution(short),"active_poll":distribution(poll),
                 "terminal_poll":distribution(final),"staged_to_terminal":distribution(stage) if stage else None}
            for readers in (1,3):
                with ThreadPoolExecutor(max_workers=readers) as pool:
                    values=[v for group in pool.map(reader,range(readers)) for v in group]
                out["terminal_poll_readers_"+str(readers)]=distribution(values)
            self.assertTrue(j.rollback_ready()["ready"])
            print(json.dumps(out),flush=True)


if __name__=="__main__":
    unittest.main()
