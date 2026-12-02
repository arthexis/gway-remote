"""Split owner-review continuation. Local ticks do not poll remote workflows.

Hosted jobs may only observe a known run; owner mutations remain in the
existing protected coordinator. No retry or direct publication here.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from gway_remote.android_release_candidate import require
from gway_remote import android_release_gate as gate

WORKFLOWS={"built":"android-release-candidate.yml","signed":"android-release-candidate-sign.yml"}
READY={"signed_ready_for_owner_review","published_verified","publication_dispatched"}
ACTIVE={"queued","in_progress","requested","waiting","pending"}


def output_from_tick(stdout, *, plan=False, final=False):
    rows=[]
    for line in stdout.splitlines():
        try:
            value=json.loads(line)
        except ValueError:
            continue
        if isinstance(value,dict) and isinstance(value.get("status"),str):
            rows.append(value)
    require(bool(rows),"split_tick_result_missing")
    row=rows[-1]
    status=row["status"]
    if status in READY or (plan and status=="execution_not_authorized"):
        return {"status":"ready" if status in READY else "planned","stage":"","run_id":""}
    require(not plan and not final and status=="waiting" and row.get("stage") in WORKFLOWS
            and type(row.get("run_id")) is int and row["run_id"]>0,"split_tick_incomplete")
    return {"status":"waiting","stage":row["stage"],"run_id":str(row["run_id"])}


def observe(stage, run_id, *, api=gate.api, clock=time.monotonic, pause=time.sleep, seconds=300):
    require(stage in WORKFLOWS and type(run_id) is int and run_id>0 and 0<seconds<=300,
            "invalid_split_wait")
    deadline=clock()+seconds
    while clock()<deadline:
        try:
            row=api(f"actions/runs/{run_id}",timeout=min(15,max(.1,deadline-clock())))
        except subprocess.CalledProcessError as exc:
            if "HTTP 404" not in (exc.stderr or ""):
                raise
        else:
            gate.verify_run_identity(row,WORKFLOWS[stage],run_id,"workflow_dispatch")
            require(row.get("run_attempt")==1 and (row.get("actor") or {}).get("login")==gate.OWNER
                    and (row.get("triggering_actor") or {}).get("login")==gate.OWNER,"split_run_owner_unverified")
            if row.get("status")=="completed":
                # A failed signing run must also be reconciled by the local
                # coordinator so it can close its own exact signing grant.
                require(row.get("conclusion") in {"success","failure","cancelled","timed_out","action_required","neutral","skipped","stale","startup_failure"},"split_run_conclusion_unknown")
                return row["conclusion"]
            require(row.get("status") in ACTIVE,"split_run_status_unknown")
            if stage=="signed" and row["status"] in {"waiting","pending"}:
                return "approval_pending"
        if clock()<deadline:
            pause(min(5,deadline-clock()))
    raise ValueError("split_wait_budget_exhausted")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    tick=sub.add_parser("tick")
    for name in ("sha","tree","version","revision","mode","output"):
        tick.add_argument("--"+name,required=True)
    tick.add_argument("--final",action="store_true")
    w=sub.add_parser("observe")
    w.add_argument("--stage",required=True,choices=sorted(WORKFLOWS))
    w.add_argument("--run-id",required=True,type=int)
    a=p.parse_args()
    if a.action=="observe":
        print(json.dumps({"conclusion":observe(a.stage,a.run_id)}),flush=True)
        return
    require(a.mode in {"PLAN_ONLY","PREPARE_SIGNED_APK_SPLIT","PREPARE_REVIEW_ONLY_APK_SPLIT"},"invalid_split_mode")
    require(all(re.fullmatch(r"[0-9a-f]{40}",v) for v in (a.sha,a.tree,a.revision))
            and re.fullmatch(r"[1-9][0-9]{0,9}",a.version),"invalid_split_candidate")
    state=Path.home()/".local/state/gway-android-rc"
    cmd=[sys.executable,"-B","-m","gway_remote.android_rc_coordinator",
         "--ledger",str(state/"ledger.sqlite"),"--artifact-dir",str(state/"artifacts"),
         "--sha",a.sha,"--tree",a.tree,"--version",a.version,"--revision",a.revision]
    plan=a.mode=="PLAN_ONLY"
    if not plan:
        cmd+=["--execute","--review-only","--wait-seconds","0"]
    if a.mode=="PREPARE_SIGNED_APK_SPLIT":
        cmd+=["--auto-publish"]
    env=dict(os.environ)
    for key in ("GH_TOKEN","GITHUB_TOKEN"):
        env.pop(key,None)
    result=subprocess.run(cmd,env=env,stdout=subprocess.PIPE,text=True,check=False,timeout=170)
    print(result.stdout,end="",flush=True)
    require(result.returncode==0,"split_coordinator_failed")
    out=output_from_tick(result.stdout,plan=plan,final=a.final)
    with open(a.output,"a",encoding="utf-8") as dest:
        for key,value in out.items():
            dest.write(f"{key}={value}\n")


if __name__=="__main__":
    main()
