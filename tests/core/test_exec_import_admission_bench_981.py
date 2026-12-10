"""Opt-in matched import-cache and SQLite stage microbenchmark (#981).

Cold means no package bytecode cache; warm means precompiled package imports.
Neither condition flushes kernel page cache. No installed paths are modified.
"""
import json
import os
from pathlib import Path
import shutil
import re
import statistics
import subprocess
import sys
import tempfile
import unittest

LEGACY=os.environ.get("GWAY981_LEGACY_CHECKOUT")
MEASURE=r"""
import time
t0=time.monotonic_ns()
from gway_remote import node_exec_worker as w
import_done=time.monotonic_ns()
import json,sys
from contextlib import contextmanager
from pathlib import Path

w.require_account=lambda:None
w.selected_user=lambda:"synthetic"
w.user_manager_env=lambda:{}
j=w.Jobs(Path(sys.argv[1])/"jobs.sqlite3",max_active=3)
samples=[]
current=[]
real_connect=w.sqlite3.connect
real_schema=w.ensure_schema
real_connection=j.connection

class TimedConnection(w.sqlite3.Connection):
    def execute(self, sql, *args, **kwargs):
        stage = "begin_immediate" if sql.strip().upper()=="BEGIN IMMEDIATE" else None
        start=time.monotonic_ns()
        try:
            return super().execute(sql,*args,**kwargs)
        finally:
            if stage:
                current.append((stage,(time.monotonic_ns()-start)/1e6))
    def __exit__(self,*args):
        start=time.monotonic_ns()
        try:
            return super().__exit__(*args)
        finally:
            current.append(("transaction_exit",(time.monotonic_ns()-start)/1e6))
    def commit(self):
        start=time.monotonic_ns()
        try:
            return super().commit()
        finally:
            current.append(("explicit_commit",(time.monotonic_ns()-start)/1e6))

def connect(*args,**kwargs):
    start=time.monotonic_ns()
    try:
        return real_connect(*args,factory=TimedConnection,**kwargs)
    finally:
        current.append(("connect",(time.monotonic_ns()-start)/1e6))

def schema(*args,**kwargs):
    start=time.monotonic_ns()
    try:
        return real_schema(*args,**kwargs)
    finally:
        current.append(("schema",(time.monotonic_ns()-start)/1e6))

@contextmanager
def connection():
    start=time.monotonic_ns()
    body_end=None
    try:
        with real_connection() as db:
            ready=time.monotonic_ns()
            current.append(("open_total",(ready-start)/1e6))
            try:
                yield db
            finally:
                body_end=time.monotonic_ns()
                current.append(("sql_body",(body_end-ready)/1e6))
    finally:
        if body_end is not None:
            current.append(("commit_close",(time.monotonic_ns()-body_end)/1e6))

w.sqlite3.connect=connect
w.ensure_schema=schema
j.connection=connection
for digit in ("1","2"):
    current=[]
    start=time.monotonic_ns()
    j.submit("gway-001","true",request_id=digit*32,execute=lambda *a,**k:None)
    finish=time.monotonic_ns()
    result={"admission":(finish-start)/1e6,"begin_immediate":0,"transaction_exit":0,"explicit_commit":0}
    for name,value in current:
        result[name]=result.get(name,0)+value
    result["connections"]=sum(name=="connect" for name,_ in current)
    samples.append(result)
print(json.dumps({"import_ms":(import_done-t0)/1e6,"fresh_db":samples[0],"warm_db":samples[1]}))
"""

def dist(values):
    values=sorted(values)
    return {"n":len(values),"median_ms":round(statistics.median(values),3),
            "p95_ms":round(values[(len(values)*95+99)//100-1],3),
            "max_ms":round(values[-1],3)}


@unittest.skipUnless(LEGACY and os.environ.get("GWAY981_IMPORT_BENCH")=="1",
                     "explicit isolated benchmark required")
class ImportAdmission981(unittest.TestCase):
    def test_matched_cold_warm_imports_and_sqlite(self):
        candidate=Path(__file__).resolve().parents[2]
        roots={"baseline":Path(LEGACY).resolve(),"candidate":candidate}
        # Copy only the package to a fresh disposable directory. No installed
        # code or checkout bytecode is deleted, nor is OS cache dropped.
        with tempfile.TemporaryDirectory(prefix="gway981-import-bench-") as d:
            base=Path(d)
            for name,root in roots.items():
                dest=base/name
                dest.mkdir()
                shutil.copytree(root/"gway_remote",dest/"gway_remote",
                                ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
            rows={}
            condition_arg=os.environ.get("GWAY981_IMPORT_CONDITION")
            conditions=("cold_bytecode","warm_bytecode")
            if condition_arg is not None:
                if condition_arg not in conditions:
                    raise ValueError("invalid benchmark condition")
                conditions=(condition_arg,)
            rounds=int(os.environ.get("GWAY981_IMPORT_ROUNDS","3"))
            if not 1<=rounds<=3:
                raise ValueError("bounded rounds must be 1..3")
            trace=os.environ.get("GWAY981_STORAGE_TRACE")=="1"
            if trace and not shutil.which("strace"):
                self.skipTest("strace not installed; no attempt to install it")
            for condition in conditions:
                if condition=="warm_bytecode":
                    for name in roots:
                        root=base/name
                        subprocess.run([sys.executable,"-c",
                           "from gway_remote import node_exec_worker,periodic_health_contract"],
                           cwd=root,env=dict(os.environ,PYTHONPATH=str(root),PYTHONDONTWRITEBYTECODE=""),
                           check=True,timeout=5,capture_output=True)
                for name in ("baseline","candidate","candidate","baseline")*rounds:
                    root=base/name
                    with tempfile.TemporaryDirectory(dir=base) as db:
                        start=__import__("time").monotonic_ns()
                        argv=[sys.executable,"-c",MEASURE,db]
                        trace_path=Path(db)/"storage.trace"
                        if trace:
                            # Only trace our synthetic child, never attach to
                            # installed processes or weaken OS restrictions.
                            argv=["strace","-qq","-T","-yy","-e",
                                  "trace=fsync,fdatasync,pwrite64,fcntl",
                                  "-o",str(trace_path),*argv]
                        proc=subprocess.run(argv,
                            cwd=root,env=dict(os.environ,PYTHONPATH=str(root),PYTHONDONTWRITEBYTECODE="1"),
                            capture_output=True,text=True,check=True,timeout=8)
                        elapsed=(__import__("time").monotonic_ns()-start)/1e6
                        data=json.loads(proc.stdout)
                        data["process_ms"]=elapsed
                        if trace:
                            values={name:[] for name in ("fsync","fdatasync","pwrite64","fcntl")}
                            for line in trace_path.read_text().splitlines():
                                match=re.match(r"(fsync|fdatasync|pwrite64|fcntl)[(].*<([0-9.]+)>$",line)
                                if match and (str(db)+"/jobs.sqlite3" in line or
                                              (match[1] in ("fsync","fdatasync") and "<"+str(db)+">" in line)):
                                    values[match[1]].append(float(match[2])*1000)
                            syncs=values["fsync"]+values["fdatasync"]
                            if not syncs:
                                raise AssertionError("no SQLite sync syscalls observed; no durability inference")
                            data["storage"]={"sync_count":len(syncs),"sync_total_ms":sum(syncs),
                                "sync_max_ms":max(syncs),"write_total_ms":sum(values["pwrite64"]),
                                "fcntl_total_ms":sum(values["fcntl"])}
                        rows.setdefault((condition,name),[]).append(data)
            for (condition,name),items in rows.items():
                metrics={key:dist([r[key] for r in items]) for key in ("import_ms","process_ms")}
                for stage in ("fresh_db","warm_db"):
                    for key in items[0][stage]:
                        metrics[stage+"_"+key]=dist([r[stage][key] for r in items])
                if trace:
                    for key in items[0]["storage"]:
                        metrics["storage_"+key]=dist([r["storage"][key] for r in items])
                print(json.dumps({"condition":condition,"version":name,"metrics":metrics,
                                  "syscall_traced":trace}),flush=True)


if __name__=="__main__":
    unittest.main()
