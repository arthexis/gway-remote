"""Opt-in interleaved legacy/candidate short-job benchmark, no deployed changes."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import unittest

LEGACY = os.environ.get("GWAY981_LEGACY_CHECKOUT")
MEASURE = r"""
import json, os, pathlib, subprocess, sys, tempfile, time, uuid, threading
from concurrent.futures import ThreadPoolExecutor
from gway_remote import node_exec_worker as w
root=pathlib.Path(w.__file__).resolve().parent.parent
env=w.user_manager_env()
key=uuid.uuid4().hex
with tempfile.TemporaryDirectory(prefix="gway981-compare-") as d:
    j=w.Jobs(pathlib.Path(d)/"jobs.sqlite3",max_active=3)
    captured=[]
    t0=time.monotonic()
    j.submit("gway-001","sleep .2; printf synthetic",request_id=key,
             execute=lambda argv,**kw:captured.append(list(argv)))
    t_reserved=time.monotonic()
    argv=["--setenv=PYTHONPATH="+str(root) if a.startswith("--setenv=PYTHONPATH=")
          else "--working-directory="+d if a.startswith("--working-directory=")
          else "--property=RuntimeMaxSec=8s" if a.startswith("--property=RuntimeMaxSec=")
          else a for a in captured[0]]
    argv[1:1]=["--wait","--quiet"]
    proc=subprocess.Popen(argv,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    t_spawn=time.monotonic()
    stop=threading.Event()
    def reader():
        values=[]
        first_running=None
        first_terminal=None
        try:
            while not stop.is_set() and time.monotonic()<t0+9:
                start=time.monotonic()
                receipt=j.result(key)
                end=time.monotonic()
                status=receipt["status"]
                values.append([status,(end-start)*1000])
                if status=="running" and first_running is None:
                    first_running=end
                if status=="succeeded":
                    assert receipt["stdout"]=="synthetic" and receipt["exit_code"]==0
                    first_terminal=end
                    break
                assert status in ("queued","running"),status
                time.sleep(.025)
            return values,first_running,first_terminal
        except Exception:
            stop.set()
            raise
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            observations=list(pool.map(lambda _:reader(),range(3)))
        terminals=[t for _,_,t in observations if t is not None]
        running=[t for _,t,_ in observations if t is not None]
        assert len(terminals)==3 and len(running)==3
        assert proc.wait(timeout=3)==0
        t_unit=time.monotonic()
        out={"reserve_ms":(t_reserved-t0)*1000,"spawn_ms":(t_spawn-t_reserved)*1000,
             "running_ms":(min(running)-t0)*1000,
             "terminal_ms":(min(terminals)-t0)*1000,
             "last_reader_ms":(max(terminals)-t0)*1000,
             "unit_wait_observed_ms":(t_unit-t0)*1000,
             "polls":[v for values,_,_ in observations for v in values],
             "load":os.getloadavg()[0]}
        print(json.dumps(out))
    finally:
        stop.set()
        subprocess.run(["systemctl","--user","stop",w.unit_name(key)],env=env,
                       capture_output=True,timeout=3)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
"""


def distribution(values):
    seq=sorted(values)
    return {"n":len(seq),"median_ms":round(statistics.median(seq),3),
            "p95_ms":round(seq[(95*len(seq)+99)//100-1],3),"max_ms":round(seq[-1],3)}


@unittest.skipUnless(LEGACY and os.environ.get("GWAY981_COMPARE")=="1",
                     "explicit isolated legacy and real benchmark required")
class Compare981(unittest.TestCase):
    def test_interleaved_active_polling(self):
        candidate=Path(__file__).resolve().parents[2]
        roots={"legacy":Path(LEGACY).resolve(),"candidate":candidate}
        rows={"legacy":[],"candidate":[]}
        # ABBA balances the first/second position, with fixed workload.
        order=("legacy","candidate","candidate","legacy")*2
        for name in order:
            root=roots[name]
            proc=subprocess.run([sys.executable,"-c",MEASURE],cwd=root,
                                env=dict(os.environ,PYTHONPATH=str(root)),
                                capture_output=True,text=True,check=True,timeout=13)
            rows[name].append(json.loads(proc.stdout))
        for name,samples in rows.items():
            metrics={key:distribution([r[key] for r in samples]) for key in
                     ("reserve_ms","spawn_ms","running_ms","terminal_ms","last_reader_ms",
                      "unit_wait_observed_ms")}
            active=[v for r in samples for state,v in r["polls"] if state in ("queued","running")]
            terminal=[v for r in samples for state,v in r["polls"] if state=="succeeded"]
            metrics["active_poll"]=distribution(active)
            metrics["terminal_poll"]=distribution(terminal)
            print(json.dumps({"version":name,"metrics":metrics,"jobs":[
                {k:round(v,3) for k,v in r.items() if k!="polls"} for r in samples]}),flush=True)


if __name__=="__main__":
    unittest.main()
