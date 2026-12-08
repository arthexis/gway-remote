"""Opt-in interleaved legacy/candidate short-job benchmark, no deployed changes."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import unittest

LEGACY = os.environ.get("GWAY981_LEGACY_CHECKOUT")
# Instrumentation is installed only in the isolated fixture interpreter.
# Both revisions use the same wrappers; no production telemetry or writes.
WORKER_TRACE = r"""
import time,sys
entry=time.monotonic_ns()
path=sys.argv.pop(1)
from gway_remote import node_exec_worker as w
imported=time.monotonic_ns()
from contextlib import contextmanager
import json
events=[]
def wrap(owner,name):
    original=getattr(owner,name)
    def measured(*args,**kwargs):
        start=time.monotonic_ns()
        try:
            return original(*args,**kwargs)
        finally:
            events.append((name,start,time.monotonic_ns()))
    setattr(owner,name,measured)
for name in ("require_account","_capture_cgroup","_permit_profile_transition","command_environment"):
    wrap(w,name)
for name in ("__init__","row"):
    wrap(w.Jobs,name)
original=w.Jobs.connection
@contextmanager
def connection(self):
    start=time.monotonic_ns()
    with original(self) as db:
        ready=time.monotonic_ns()
        events.append(("connection_open",start,ready))
        try:
            yield db
        finally:
            events.append(("connection_body",ready,time.monotonic_ns()))
w.Jobs.connection=connection
wrap(w.subprocess,"Popen")
main_start=time.monotonic_ns()
try:
    code=w.main()
finally:
    end=time.monotonic_ns()
    with open(path,"w") as f:
        json.dump({"entry":entry,"imported":imported,"main_start":main_start,
                   "end":end,"events":events},f)
sys.exit(code)
"""
MEASURE = r"""
import json, os, pathlib, subprocess, sys, tempfile, time, uuid, threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime,timezone
from gway_remote import node_exec_worker as w
root=pathlib.Path(w.__file__).resolve().parent.parent
env=w.user_manager_env()
key=uuid.uuid4().hex
with tempfile.TemporaryDirectory(prefix="gway981-compare-") as d:
    j=w.Jobs(pathlib.Path(d)/"jobs.sqlite3",max_active=3)
    captured=[]
    connection_samples=[]
    original_connection=j.connection
    @contextmanager
    def measured_connection():
        begin=time.monotonic_ns()
        with original_connection() as db:
            opened=time.monotonic_ns()
            sql=[0]
            def trace(statement):
                sql[0]+=1
            db.set_trace_callback(trace)
            try:
                yield db
            finally:
                db.set_trace_callback(None)
                connection_samples.append({"phase":"reader" if threading.current_thread() is not threading.main_thread() else "main",
                    "open_schema_ms":(opened-begin)/1e6,"sql_body_ms":(time.monotonic_ns()-opened)/1e6,
                    "body_statements":sql[0]})
    j.connection=measured_connection
    wall0=datetime.now(timezone.utc)
    t0=time.monotonic()
    j.submit("gway-001","sleep .2; printf synthetic",request_id=key,
             execute=lambda argv,**kw:captured.append(list(argv)))
    t_reserved=time.monotonic()
    argv=["--setenv=PYTHONPATH="+str(root) if a.startswith("--setenv=PYTHONPATH=")
          else "--working-directory="+d if a.startswith("--working-directory=")
          else "--property=RuntimeMaxSec=8s" if a.startswith("--property=RuntimeMaxSec=")
          else a for a in captured[0]]
    trace_path=pathlib.Path(d)/"startup.json"
    if os.environ.get("GWAY981_STARTUP_TRACE")=="1":
        index=argv.index("-m")
        assert argv[index+1]=="gway_remote.node_exec_worker"
        argv[index:index+2]=["-c",os.environ["GWAY981_TRACE_CODE"],str(trace_path)]
    argv[1:1]=["--wait","--quiet"]
    before_spawn_ns=time.monotonic_ns()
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
        receipt=j.result(key)
        claimed=(datetime.fromisoformat(receipt["started_at"])-wall0).total_seconds()*1000
        out={"claim_wall_ms":claimed,"claim_after_spawn_wall_est_ms":claimed-(t_spawn-t0)*1000,
             "connection_samples":connection_samples,"reserve_ms":(t_reserved-t0)*1000,"spawn_ms":(t_spawn-t_reserved)*1000,
             "running_ms":(min(running)-t0)*1000,
             "terminal_ms":(min(terminals)-t0)*1000,
             "last_reader_ms":(max(terminals)-t0)*1000,
             "unit_wait_observed_ms":(t_unit-t0)*1000,
             "polls":[v for values,_,_ in observations for v in values],
             "load":os.getloadavg()[0]}
        if trace_path.exists():
            trace=json.loads(trace_path.read_text())
            events=trace["events"]
            popen=next(e for e in events if e[0]=="Popen")
            def elapsed(name):
                return sum((b-a)/1e6 for n,a,b in events if n==name and a<popen[1])
            out["startup"]={
                "launch_to_python_ms":(trace["entry"]-before_spawn_ns)/1e6,
                "worker_import_ms":(trace["imported"]-trace["entry"])/1e6,
                "instrumentation_ms":(trace["main_start"]-trace["imported"])/1e6,
                "main_to_popen_ms":(popen[1]-trace["main_start"])/1e6,
                "popen_ms":(popen[2]-popen[1])/1e6,
                "identity_ms":elapsed("require_account"),
                "jobs_init_ms":elapsed("__init__"),
                "jobs_init_count":sum(n=="__init__" and a<popen[1] for n,a,b in events),
                "cgroup_ms":elapsed("_capture_cgroup"),
                "connection_open_ms":elapsed("connection_open"),
                "connection_body_ms":elapsed("connection_body"),
                "profile_transition_count":sum(n=="_permit_profile_transition" and a<popen[1] for n,a,b in events),
                "command_environment_ms":elapsed("command_environment")}
        elif os.environ.get("GWAY981_STARTUP_TRACE")=="1":
            raise AssertionError("missing fixture startup trace")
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
        rounds=int(os.environ.get("GWAY981_COMPARE_ROUNDS","2"))
        if not 1<=rounds<=3:
            raise ValueError("bounded benchmark rounds must be 1..3")
        order=("legacy","candidate","candidate","legacy")*rounds
        for name in order:
            root=roots[name]
            proc=subprocess.run([sys.executable,"-c",MEASURE],cwd=root,
                                env=dict(os.environ,PYTHONPATH=str(root),GWAY981_TRACE_CODE=WORKER_TRACE),
                                capture_output=True,text=True,check=True,timeout=13)
            rows[name].append(json.loads(proc.stdout))
        for name,samples in rows.items():
            metrics={key:distribution([r[key] for r in samples]) for key in
                     ("reserve_ms","spawn_ms","running_ms","terminal_ms","last_reader_ms",
                      "unit_wait_observed_ms","claim_wall_ms","claim_after_spawn_wall_est_ms")}
            active=[v for r in samples for state,v in r["polls"] if state in ("queued","running")]
            terminal=[v for r in samples for state,v in r["polls"] if state=="succeeded"]
            metrics["active_poll"]=distribution(active)
            metrics["terminal_poll"]=distribution(terminal)
            for phase in ("main","reader"):
                connections=[c for r in samples for c in r["connection_samples"] if c["phase"]==phase]
                for metric in ("open_schema_ms","sql_body_ms"):
                    metrics[phase+"_"+metric]=distribution([c[metric] for c in connections])
                metrics[phase+"_body_statements"]={"n":len(connections),
                    "total":sum(c["body_statements"] for c in connections)}
            if "startup" in samples[0]:
                for key in samples[0]["startup"]:
                    metrics["startup_"+key]=distribution([r["startup"][key] for r in samples])
            print(json.dumps({"version":name,"metrics":metrics,"jobs":[
                {k:round(v,3) for k,v in r.items() if k not in ("polls","connection_samples","startup")} for r in samples]}),flush=True)


if __name__=="__main__":
    unittest.main()
