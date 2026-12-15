"""Owner-run, resumable orchestration of the existing single-candidate pipeline.

No allocation, environment approval, publication, PR merge,
device actions or credential issuance. Existing protected workflows own those actions.
"""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import time

from gway_remote.android_release_candidate import (
    Candidate, RepositoryCandidate, legacy_only, CandidateLedger, SHA, SignedArtifact, require, _private_artifact_dir,
    dispatch_candidate, reconcile_artifact, compatible_revision, validate_signing_revision,
)
from gway_remote.android_rc_contracts import (successful_run, reconcile, protected_review_main,
                                            premerge_review, reconcile_fast_review)
from gway_remote.android_rc_acceptance import identity, WORKFLOW as ACCEPT
from gway_remote.android_rc_promotion import read_full_receipt, verify_release_asset, verify_owner_ready
from gway_remote.android_rc_metrics import PipelineGate, measure

BUILD = "android-release-candidate.yml"
SIGN = "android-release-candidate-sign.yml"
INSTALL = "android-release-candidate-install.yml"
CI = "ci.yml"
COMPOSE = "android-compose-ui.yml"
JOBS = {BUILD:"build", SIGN:"sign", INSTALL:"physical", ACCEPT:"physical",
        CI:"CI", COMPOSE:"compose-ui"}
ENV = "android-release-signing"
ACTIVE = {"queued", "in_progress", "waiting", "pending", "requested"}

def outcome(status, **kw):
    return {"status":status, "publication_admission":False, **kw}

def read_intent(ledger, candidate, stage):
    row = ledger.db.execute("SELECT run_id,inputs FROM dispatch_intent WHERE candidate_id=? AND stage=?",
                            (candidate.candidate_id,stage)).fetchone()
    return (row[0],json.loads(row[1])) if row else None

def setup(ledger):
    # Outer workflow requests live in the SAME ledger as the inner install intent.
    # Separate keys avoid claiming the install's physical mutation before it starts.
    ledger.db.execute("""CREATE TABLE IF NOT EXISTS coordinator_run (
        candidate_id TEXT NOT NULL REFERENCES candidate(id),
        stage TEXT NOT NULL, spec TEXT NOT NULL, run_id INTEGER,
        PRIMARY KEY(candidate_id,stage))""")

def tracked(ledger, candidate, stage):
    row = ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coordinator_run'").fetchone()
    if not row:
        return None
    row = ledger.db.execute("SELECT spec,run_id FROM coordinator_run WHERE candidate_id=? AND stage=?",
                           (candidate.candidate_id,stage)).fetchone()
    return (json.loads(row[0]),row[1]) if row else None

def verified_run(gate, workflow, run_id, revision, *, run=None):
    require(type(run_id) is int and run_id > 0, "invalid_run_id")
    if run is None:
        run = gate.api(f"actions/runs/{run_id}")
    gate.verify_run_identity(run, workflow, run_id, "workflow_dispatch", revision)
    require(run.get("run_attempt")==1 and (run.get("actor") or {}).get("login")==gate.OWNER
            and (run.get("triggering_actor") or {}).get("login")==gate.OWNER,
            "workflow_owner_or_attempt_unverified")
    require(run.get("status") in ACTIVE | {"completed"}, "unknown_workflow_state")
    return run

def list_runs(gate, workflow, revision):
    data = gate.api(f"actions/workflows/{workflow}/runs?event=workflow_dispatch&head_sha={revision}&per_page=100")
    rows = data["workflow_runs"]
    require(data.get("total_count")==len(rows) and len(rows)<100, "workflow_listing_incomplete")
    return rows

def reserve(ledger, candidate, stage, spec, existing=None):
    # The reservation precedes dispatch. A lost response stays NULL and blocks replay.
    ledger.db.execute("BEGIN IMMEDIATE")
    try:
        old = tracked(ledger,candidate,stage)
        if old:
            require(old[0]==spec and (existing is None or old[1]==existing), "coordinator_intent_conflict")
            ledger.db.commit()
            return False,old[1]
        ledger.db.execute("INSERT INTO coordinator_run VALUES (?,?,?,?)",
                          (candidate.candidate_id,stage,ledger.encode(spec),existing))
        ledger.db.commit()
        return True,existing
    except BaseException:
        ledger.db.rollback()
        raise

def bind(ledger,candidate,stage,spec,run_id):
    require(type(run_id) is int and run_id>0,"invalid_run_id")
    ledger.db.execute("BEGIN IMMEDIATE")
    try:
        row=tracked(ledger,candidate,stage)
        require(row is not None and row[0]==spec and row[1] in (None,run_id),"coordinator_run_conflict")
        ledger.db.execute("UPDATE coordinator_run SET run_id=? WHERE candidate_id=? AND stage=?",
                          (run_id,candidate.candidate_id,stage))
        ledger.db.commit()
    except BaseException:
        ledger.db.rollback()
        raise

def pick_run(gate,workflow,revision,*,title=None,adopt=None,exclude=()):
    if adopt is not None:
        require(adopt not in exclude,"cannot_adopt_failed_predecessor")
        r=verified_run(gate,workflow,adopt,revision)
        require(title is None or r.get("display_title")==title,"adopted_run_title_mismatch")
        return adopt
    rows=[r for r in list_runs(gate,workflow,revision) if r["id"] not in exclude]
    if title is not None:
        rows=[r for r in rows if r.get("display_title")==title]
    # Generic legacy acceptance names cannot identify a candidate. Never guess.
    if workflow==ACCEPT and rows:
        raise ValueError("existing_acceptance_run_requires_explicit_adoption")
    if workflow==INSTALL and rows:
        raise ValueError("existing_install_run_requires_explicit_adoption")
    eligible=[r for r in rows if r.get("run_attempt")==1
              and (r.get("actor") or {}).get("login")==gate.OWNER
              and (r.get("triggering_actor") or {}).get("login")==gate.OWNER]
    require(len(eligible)==len(rows),"foreign_or_retried_workflow_requires_review")
    active=[r for r in eligible if r.get("status") in ACTIVE]
    require(len(active)<=1,"multiple_active_workflows")
    if active:
        return active[0]["id"]
    if eligible:
        # Reuse the newest exact owner run; a failed result is not silently replayed.
        return max(eligible,key=lambda r:r["id"])["id"]
    return None

def workflow_step(ledger,candidate,gate,stage,workflow,revision,inputs,*,adopt=None,title=None,exclude=()):
    # Compose may only be adopted from an explicit operator dispatch.
    if workflow == COMPOSE:
        require(type(adopt) is int and adopt > 0, "manual_emulator_run_required")
    spec={"workflow":workflow,"revision":revision,"inputs":inputs}
    old=tracked(ledger,candidate,stage)
    if old:
        require(old[0]==spec and (adopt is None or old[1] in (None,adopt)),"coordinator_intent_conflict")
        run_id=old[1]
        if run_id is None and adopt is not None:
            # Explicitly reconcile a lost response by identity; never redispatch.
            r=verified_run(gate,workflow,adopt,revision)
            require(title is None or r.get("display_title")==title,"adopted_run_title_mismatch")
            bind(ledger,candidate,stage,spec,adopt)
            run_id=adopt
    else:
        run_id=pick_run(gate,workflow,revision,title=title,adopt=adopt,exclude=exclude)
        require(run_id is not None or gate.api("branches/main")["commit"]["sha"]==revision,
                "historical_evidence_missing_or_main_moved")
        new,run_id=reserve(ledger,candidate,stage,spec,run_id)
        if new and run_id is None:
            require(gate.api("branches/main")["commit"]["sha"]==revision,"candidate_superseded")
            # A manual CI run may have appeared between discovery and reservation.
            if workflow == CI:
                run_id=pick_run(gate,workflow,revision,title=title,exclude=exclude)
            if run_id is not None:
                bind(ledger,candidate,stage,spec,run_id)
            else:
                run_id=gate.create_run(workflow,**inputs)
                bind(ledger,candidate,stage,spec,run_id)
                gate.await_dispatch_visibility(workflow,run_id,revision)
    require(run_id is not None,"dispatch_uncertain_reconcile_before_retry")
    run=verified_run(gate,workflow,run_id,revision)
    require(title is None or run.get("display_title")==title,"workflow_title_mismatch")
    if run["status"]!="completed":
        return run_id,outcome("waiting",stage=stage,run_id=run_id)
    require(run.get("conclusion")=="success",f"{stage}_failed_review_before_retry")
    successful_run(gate,workflow,run_id,revision,JOBS[workflow])
    return run_id,None

def pin(gate,name):
    row=gate.api(f"environments/{ENV}/variables/{name}")
    require(row.get("name")==name and isinstance(row.get("value"),str),"signing_pin_unverified")
    return row["value"]

def signing_pins(candidate,built,revision):
    return {"RC_APPROVED_SOURCE_SHA":candidate.source_sha,"RC_APPROVED_WORKFLOW_SHA":revision,
            "RC_APPROVED_UNSIGNED_SHA256":built["unsigned_sha256"],
            "RC_APPROVED_BUILD_RUN":str(built["run_id"]),"RC_APPROVED_ARTIFACT_ID":str(built["artifact_id"]),
            "RC_APPROVED_VERSION_CODE":str(candidate.version_code)}

def automatic_review_signing_enabled(gate):
    rows = gate.api(f"environments/{ENV}/variables?per_page=100")
    require(rows.get("total_count")==len(rows["variables"]) and len(rows["variables"])<100,
            "signing_policy_listing_incomplete")
    values = [r.get("value") for r in rows["variables"]
              if r.get("name")=="ANDROID_RC_AUTOMATIC_REVIEW_SIGNING"]
    require(len(values)<=1 and all(v in {"true","false"} for v in values),
            "automatic_signing_policy_unverified")
    return values==["true"]


def signing_snapshot(gate, names):
    """Fresh, complete environment listing; never cache mutable authorization."""
    rows=gate.api(f"environments/{ENV}/variables?per_page=100")
    values=rows.get("variables")
    require(isinstance(values,list) and rows.get("total_count")==len(values)<100
            and all(isinstance(r,dict) and isinstance(r.get("name"),str)
                    and isinstance(r.get("value"),str) for r in values)
            and len({r["name"] for r in values})==len(values),
            "signing_policy_listing_incomplete")
    return {r["name"]:r["value"] for r in values if r["name"] in names}


def _signing_grant_matches(gate,pins):
    values=signing_snapshot(gate, set(pins)|{"ANDROID_RC_SIGNING_ENABLED"})
    return values.get("ANDROID_RC_SIGNING_ENABLED")=="true" and all(values.get(k)==v for k,v in pins.items())


def _auto_review_pins_batched(gate,candidate,built,revision):
    """Keep switch closed during writes; verify all exact pins together."""
    from gway_remote.android_rc_compatibility import delivery_compatible
    policy="ANDROID_RC_AUTOMATIC_REVIEW_SIGNING"
    switch="ANDROID_RC_SIGNING_ENABLED"
    pins=signing_pins(candidate,built,revision)
    names=set(pins)|{policy,switch}
    values=signing_snapshot(gate,names)
    require(values.get(policy)=="true","automatic_signing_policy_disabled")
    require(values.get(switch) in {"true","false"},"signing_switch_unknown")
    def no_active():
        for status in sorted(ACTIVE):
            rows=gate.api(f"actions/workflows/{SIGN}/runs?status={status}&per_page=100")
            require(rows.get("total_count")==0 and rows.get("workflow_runs")==[],
                    "another_signing_run_active")
    def write(name,value):
        gate.gh("variable","set",name,"--repo",gate.REPO,"--env",ENV,"--body",value)
    if values[switch]=="true":
        if all(values.get(k)==v for k,v in pins.items()):
            return
        prior=values.get("RC_APPROVED_WORKFLOW_SHA")
        delivery_compatible(gate,prior,revision)
        old=signing_pins(candidate,built,prior)
        require(all(values.get(k)==v for k,v in old.items()),"signing_authorization_changed")
        require(not list_runs(gate,SIGN,prior),"existing_sign_run_requires_reconciliation")
        no_active()
        write(switch,"false")
        values=signing_snapshot(gate,names)
        require(values.get(switch)=="false" and values.get(policy)=="true"
                and all(values.get(k)==v for k,v in old.items()),"signing_switch_restore_unverified")
    no_active()
    for name,value in pins.items():
        if values.get(name)!=value:
            write(name,value)
    branch=gate.api("branches/main")
    require(branch.get("protected") is True and branch["commit"]["sha"]==revision,"candidate_superseded")
    values=signing_snapshot(gate,names)
    require(values.get(policy)=="true" and values.get(switch)=="false"
            and all(values.get(k)==v for k,v in pins.items()),"signing_authorization_changed")
    write(switch,"true")
    values=signing_snapshot(gate,names)
    require(values.get(policy)=="true" and values.get(switch)=="true"
            and all(values.get(k)==v for k,v in pins.items()),"signing_pin_write_unverified")


def auto_review_pins(gate, candidate, built, revision, *, compatible_review=False):
    """Authorize one verified candidate under standing owner policy."""
    branch = gate.api("branches/main")
    require(branch.get("protected") is True and branch["commit"]["sha"] == revision
            and (compatible_review or revision == candidate.source_sha), "automatic_signing_requires_protected_main")
    env = gate.api(f"environments/{ENV}")
    require(env.get("deployment_branch_policy") ==
            {"protected_branches": False, "custom_branch_policies": True},
            "signing_environment_branch_policy_unverified")
    rules = gate.api(f"environments/{ENV}/deployment-branch-policies")
    require(rules.get("total_count") == 1 and len(rules["branch_policies"]) == 1
            and rules["branch_policies"][0].get("name") == "main"
            and rules["branch_policies"][0].get("type") == "branch",
            "signing_environment_branch_policy_unverified")
    if compatible_review:
        return _auto_review_pins_batched(gate,candidate,built,revision)
    require(pin(gate, "ANDROID_RC_AUTOMATIC_REVIEW_SIGNING") == "true",
            "automatic_signing_policy_disabled")
    pins = signing_pins(candidate, built, revision)
    enabled = pin(gate, "ANDROID_RC_SIGNING_ENABLED")
    require(enabled in {"true", "false"}, "signing_switch_unknown")
    if enabled == "true":
        if all(pin(gate,k)==v for k,v in pins.items()):
            return
        # Only retire our own exact unconsumed grant after a compatible advance.
        require(compatible_review, "signing_authorization_changed")
        from gway_remote.android_rc_compatibility import delivery_compatible
        prior=pin(gate,"RC_APPROVED_WORKFLOW_SHA")
        delivery_compatible(gate,prior,revision)
        old=signing_pins(candidate,built,prior)
        require(all(pin(gate,k)==v for k,v in old.items()), "signing_authorization_changed")
        require(not list_runs(gate,SIGN,prior), "existing_sign_run_requires_reconciliation")
        for status in sorted(ACTIVE):
            active=gate.api(f"actions/workflows/{SIGN}/runs?status={status}&per_page=100")
            require(active.get("total_count")==0 and active.get("workflow_runs")==[],
                    "another_signing_run_active")
        gate.gh("variable","set","ANDROID_RC_SIGNING_ENABLED","--repo",gate.REPO,
                "--env",ENV,"--body","false")
        require(pin(gate,"ANDROID_RC_SIGNING_ENABLED")=="false", "signing_switch_restore_unverified")
    for status in sorted(ACTIVE):
        rows = gate.api(f"actions/workflows/{SIGN}/runs?status={status}&per_page=100")
        require(rows.get("total_count")==0 and rows.get("workflow_runs")==[],
                "another_signing_run_active")
    def write(name, value):
        gate.gh("variable","set",name,"--repo",gate.REPO,"--env",ENV,"--body",value)
        require(pin(gate,name)==value,"signing_pin_write_unverified")
    for name,value in pins.items():
        write(name,value)
    require(gate.api("branches/main")["commit"]["sha"] == revision,
            "candidate_superseded")
    require(pin(gate,"ANDROID_RC_AUTOMATIC_REVIEW_SIGNING")=="true"
            and pin(gate,"ANDROID_RC_SIGNING_ENABLED")=="false"
            and all(pin(gate,k)==v for k,v in pins.items()), "signing_authorization_changed")
    write("ANDROID_RC_SIGNING_ENABLED","true")


def prepare_build_recovery(ledger,candidate,gate,revision,request_id):
    """Explicit, one-shot recovery of a confirmed orphan; archive the old intent."""
    import re
    import subprocess
    from gway_remote.node_exec_worker import Jobs, unit_name, user_manager_env
    from gway_remote.android_rc_compatibility import candidate_build_runs, reviewed_delivery
    require(re.fullmatch(r"[0-9a-f]{32}",request_id) is not None,"invalid_recovery_request")
    require(set(ledger.read(candidate.candidate_id))=={"allocated"},"build_recovery_stage_changed")
    old=read_intent(ledger,candidate,"built")
    base={"expected_sha":candidate.source_sha,"version_code":str(candidate.version_code)}
    require(old is not None and old[0] is None and
            {k:v for k,v in old[1].items() if k!="workflow_sha"}==base,
            "build_recovery_intent_unverified")
    jobs=Jobs()
    require(jobs.reconcile(request_id)=="unknown","build_recovery_job_not_orphaned")
    row=jobs.row(request_id)
    command=row["command"]
    require(row["status"]=="unknown" and row["node"]=="gway-001"
            and candidate.source_sha in command and "gway_remote.android_rc_coordinator" in command
            and re.search(r"--version\s+"+str(candidate.version_code)+r"(?:\s|$)",command)
            and "--review-only" in command and "--execute" in command,
            "build_recovery_job_identity_unverified")
    unit=subprocess.run(["systemctl","--user","show",unit_name(request_id),"--property=ActiveState","--value"],
                        env=user_manager_env(),check=True,capture_output=True,text=True,timeout=5)
    require(unit.stdout.strip() in ("inactive","failed"),"build_recovery_worker_active")
    protected_review_main(gate,candidate,revision=revision)
    reviewed_delivery(gate,candidate,revision)
    premerge_review(gate,candidate)
    require(not candidate_build_runs(gate,candidate),"existing_build_or_sign_run_requires_reconciliation")
    updated={**base,"workflow_sha":revision}
    ledger.db.execute("""CREATE TABLE IF NOT EXISTS build_dispatch_recovery (
        candidate_id TEXT PRIMARY KEY REFERENCES candidate(id), request_id TEXT UNIQUE NOT NULL,
        old_inputs TEXT NOT NULL, new_inputs TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0)""")
    ledger.db.execute("BEGIN IMMEDIATE")
    try:
        require(read_intent(ledger,candidate,"built")==old,"build_recovery_intent_changed")
        require(ledger.db.execute("SELECT 1 FROM build_dispatch_recovery WHERE candidate_id=?",
                                 (candidate.candidate_id,)).fetchone() is None,"build_recovery_already_authorized")
        ledger.db.execute("INSERT INTO build_dispatch_recovery VALUES (?,?,?,?,0)",
                          (candidate.candidate_id,request_id,ledger.encode(old[1]),ledger.encode(updated)))
        ledger.db.execute("UPDATE dispatch_intent SET inputs=? WHERE candidate_id=? AND stage='built' AND run_id IS NULL",
                          (ledger.encode(updated),candidate.candidate_id))
        ledger.db.commit()
    except BaseException:
        ledger.db.rollback()
        raise
    return outcome("build_recovery_authorized",version_code=candidate.version_code,workflow_sha=revision)


def dispatch_recovered_build(ledger,candidate,gate,revision,inputs):
    from gway_remote.android_rc_compatibility import candidate_build_runs, delivery_compatible
    table=ledger.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='build_dispatch_recovery'").fetchone()
    if not table:
        return None
    row=ledger.db.execute("SELECT new_inputs,consumed FROM build_dispatch_recovery WHERE candidate_id=?",
                          (candidate.candidate_id,)).fetchone()
    if not row or row[1]!=0:
        return None
    require(json.loads(row[0])==inputs,"build_recovery_intent_changed")
    delivery_compatible(gate,inputs["workflow_sha"],revision)
    require(not candidate_build_runs(gate,candidate),"existing_build_or_sign_run_requires_reconciliation")
    ledger.db.execute("BEGIN IMMEDIATE")
    try:
        require(read_intent(ledger,candidate,"built")== (None,inputs),"build_recovery_intent_changed")
        cur=ledger.db.execute("UPDATE build_dispatch_recovery SET consumed=1 WHERE candidate_id=? AND consumed=0",
                              (candidate.candidate_id,))
        require(cur.rowcount==1,"build_recovery_already_consumed")
        ledger.db.commit()
    except BaseException:
        ledger.db.rollback()
        raise
    run_id=gate.create_run(BUILD,**inputs)
    ledger.bind_dispatch(candidate.candidate_id,"built",run_id)
    return run_id


def artifact_step(ledger,candidate,gate,stage,revision,artifact_dir,*,review_evidence=None,compatible_review=False):
    state=ledger.read(candidate.candidate_id)
    if stage in state:
        return None
    intent=read_intent(ledger,candidate,stage)
    workflow=BUILD if stage=="built" else SIGN
    expected=candidate.source_sha if stage=="built" and not compatible_review else revision
    if intent:
        run_id,inputs=intent
        expected=inputs.get("workflow_sha",candidate.source_sha if stage=="built" else None)
        if run_id is None and stage=="built" and compatible_review:
            run_id=dispatch_recovered_build(ledger,candidate,gate,revision,inputs)
        require(run_id is not None,"dispatch_uncertain_reconcile_before_retry")
    else:
        if stage=="signed":
            if compatible_review:
                from gway_remote.android_rc_compatibility import source_compatible, delivery_compatible
                source_compatible(gate,candidate,revision)
                delivery_compatible(gate,state["built"].get("workflow_sha",candidate.source_sha),revision)
            else:
                validate_signing_revision(candidate,revision,gate)
            pins=signing_pins(candidate,state["built"],revision)
            if review_evidence is not None and automatic_review_signing_enabled(gate):
                require(review_evidence.get("build_run")==state["built"]["run_id"],
                        "automatic_signing_evidence_mismatch")
                require(not list_runs(gate,workflow,expected),"existing_build_or_sign_run_requires_reconciliation")
                with measure(gate,"sign_authorization"):
                    auto_review_pins(gate,candidate,state["built"],revision,compatible_review=compatible_review)
            # Full physical mode retains explicit candidate authorization.
            grant = (_signing_grant_matches(gate,pins) if compatible_review else
                     pin(gate,"ANDROID_RC_SIGNING_ENABLED")=="true" and all(pin(gate,k)==v for k,v in pins.items()))
            if not grant:
                return outcome("operator_signing_authorization_required",stage=stage,required_pins=pins)
        if stage=="built" and compatible_review:
            from gway_remote.android_rc_compatibility import candidate_build_runs
            require(not candidate_build_runs(gate,candidate),"existing_build_or_sign_run_requires_reconciliation")
        else:
            require(not list_runs(gate,workflow,expected),"existing_build_or_sign_run_requires_reconciliation")
        b=state.get("built",{})
        run_id=dispatch_candidate(ledger,candidate,stage,artifact_id=b.get("artifact_id"),
                                  build_run_id=b.get("run_id"),workflow_sha=expected,gate=gate,compatible_review=compatible_review)
    requested=expected
    if compatible_review:
        from gway_remote.android_rc_compatibility import actual_delivery_revision
        row=gate.api(f"actions/runs/{run_id}")
        expected=actual_delivery_revision(gate,workflow,run_id,expected,run=row)
        run=verified_run(gate,workflow,run_id,expected,run=row)
    else:
        run=verified_run(gate,workflow,run_id,expected)
    if run["status"]!="completed":
        if stage=="signed" and run["status"] in {"waiting","pending"}:
            return outcome("operator_signing_approval_required",stage=stage,run_id=run_id)
        return outcome("waiting",stage=stage,run_id=run_id)
    if stage=="signed":
        # Restore only the exact authorization belonging to this candidate.
        enabled=pin(gate,"ANDROID_RC_SIGNING_ENABLED")
        require(enabled in {"true","false"},"signing_switch_unknown")
        if enabled=="true":
            pins=signing_pins(candidate,state["built"],requested)
            require((_signing_grant_matches(gate,pins) if compatible_review else all(pin(gate,k)==v for k,v in pins.items())),
                    "signing_authorization_changed")
            gate.gh("variable","set","ANDROID_RC_SIGNING_ENABLED","--repo",gate.REPO,
                    "--env",ENV,"--body","false")
            require(pin(gate,"ANDROID_RC_SIGNING_ENABLED")=="false","signing_switch_restore_unverified")
    require(run.get("conclusion")=="success",f"{stage}_failed_review_before_retry")
    if compatible_review and isinstance(gate,PipelineGate):
        successful_run(gate,workflow,run_id,expected,JOBS[workflow],run=run)
        observed={"observed_run":run}
    else:
        successful_run(gate,workflow,run_id,expected,JOBS[workflow])
        observed={}
    with measure(gate,"sign_reconcile" if stage=="signed" else "build_reconcile"):
        reconcile_artifact(ledger,candidate,stage,pinned_certificate=pin(gate,"RC_PRODUCTION_CERT_SHA256") if stage=="signed" else None,
                           artifact_dir=artifact_dir,gate=gate,**observed)
    return None

def local_artifact(ledger,candidate,artifact_dir):
    from gway_remote.android_canary_certificate import certificate_sha256
    state=ledger.read(candidate.candidate_id)
    signed=state["signed"]
    a=SignedArtifact(candidate,signed["apk_sha256"],signed["certificate_sha256"],
                     signed["artifact_id"],signed["run_id"])
    apk=_private_artifact_dir(artifact_dir)/f"{candidate.candidate_id}.apk"
    require(apk.is_file() and not apk.is_symlink() and apk.stat().st_uid==os.getuid()
            and apk.stat().st_mode & 0o077==0 and 10000<apk.stat().st_size<104857600,
            "local_candidate_unverified")
    require(hashlib.sha256(apk.read_bytes()).hexdigest()==a.apk_sha256
            and certificate_sha256(apk)==a.certificate_sha256,"local_candidate_mismatch")
    return a

def historical(ledger,candidate,gate,artifact_dir):
    state=ledger.read(candidate.candidate_id)
    if "review_ready" in state:
        from gway_remote.android_rc_promotion import _verify_owner_ready, verify_lab_review
        lab_run = state["review_ready"].get("lab_install_run")
        extra = {"lab_install_run": lab_run} if lab_run is not None else {}
        verify = verify_lab_review if lab_run is not None else _verify_owner_ready
        ready,a=verify(ledger,candidate,gate,artifact_dir,review_sign_run=state["signed"]["run_id"], **extra)
        if "published" not in state:
            return outcome("signed_ready_for_owner_review",version_code=candidate.version_code,
                           artifact_id=a.artifact_id,sign_run=a.signing_run_id,apk_sha256=a.apk_sha256,
                           certificate_sha256=a.certificate_sha256,
                           physical_acceptance="owner_tested" if extra else "not_run")
        published=state["published"]; tag=f"android-v{candidate.version_name}"
        release=gate.api("releases/tags/"+tag)
        verify_release_asset(a,release,draft=False,acceptance_run=None,review_sign_run=a.signing_run_id, **extra)
        require(gate.api("commits/"+tag)["sha"]==candidate.source_sha,"published_tag_mismatch")
        require(published=={"tag":tag,"source_sha":candidate.source_sha,"apk_sha256":a.apk_sha256,
                           "certificate_sha256":a.certificate_sha256,"review_sign_run":a.signing_run_id,
                           "review_mode":"owner_review_v1","approval_run":state["approved"]["approval_run"],
                           **extra, "release_id":release["id"]},"published_ledger_mismatch")
        import tempfile
        from gway_remote.android_canary_certificate import certificate_sha256
        with tempfile.TemporaryDirectory() as tmp:
            gate.gh("release","download",tag,"-R",gate.REPO,"--pattern","gway-remote.apk","--dir",tmp)
            downloaded=Path(tmp)/"gway-remote.apk"
            require(downloaded.is_file() and not downloaded.is_symlink()
                    and hashlib.sha256(downloaded.read_bytes()).hexdigest()==a.apk_sha256
                    and certificate_sha256(downloaded)==a.certificate_sha256,"published_artifact_mismatch")
        return outcome("published_verified",artifact_id=a.artifact_id,release_id=release["id"],
                       tag=tag,review_mode="owner_review_v1",replayed=False)
    if "accepted" not in state:
        return None
    a=local_artifact(ledger,candidate,artifact_dir)
    require(identity(ledger,candidate)==a,"upgrade_chain_mismatch")
    receipt=read_full_receipt(a,state["accepted"]["run_id"],gate,build_run=state["built"]["run_id"])
    require(receipt==state["accepted"],"historical_acceptance_mismatch")
    if "published" not in state:
        return outcome("accepted",acceptance_run=receipt["run_id"],artifact_id=a.artifact_id,
                       compatibility=receipt.get("compatibility"),replayed=False)
    published=state["published"]; tag=f"android-v{candidate.version_name}"
    release=gate.api("releases/tags/"+tag)
    verify_release_asset(a,release,draft=False,acceptance_run=receipt["run_id"])
    require(gate.api("commits/"+tag)["sha"]==candidate.source_sha,"published_tag_mismatch")
    require(published=={"tag":tag,"source_sha":candidate.source_sha,"apk_sha256":a.apk_sha256,
                       "certificate_sha256":a.certificate_sha256,"acceptance_run":receipt["run_id"],
                       "approval_run":state["approved"]["approval_run"],"release_id":release["id"]},
            "published_ledger_mismatch")
    import tempfile
    from gway_remote.android_canary_certificate import certificate_sha256
    with tempfile.TemporaryDirectory() as tmp:
        gate.gh("release","download",tag,"-R",gate.REPO,"--pattern","gway-remote.apk","--dir",tmp)
        downloaded=Path(tmp)/"gway-remote.apk"
        require(downloaded.is_file() and not downloaded.is_symlink()
                and hashlib.sha256(downloaded.read_bytes()).hexdigest()==a.apk_sha256
                and certificate_sha256(downloaded)==a.certificate_sha256,"published_artifact_mismatch")
    return outcome("published_verified",acceptance_run=receipt["run_id"],artifact_id=a.artifact_id,
                   release_id=release["id"],tag=tag,compatibility=receipt.get("compatibility"),
                   replayed=False)

def acceptance_attempt(ledger,candidate,gate,retry_run):
    """Append a new read-only acceptance attempt only after explicit failure review.

    Retain every predecessor. The same retry authorization resumes its child,
    never creates another child, and cannot retry a successful/uncertain run.
    """
    stage="acceptance"
    predecessors=[]
    for _ in range(20):
        row=tracked(ledger,candidate,stage)
        if not row or row[1] is None:
            require(retry_run is None or retry_run in predecessors,"retry_run_not_tracked")
            return stage,tuple(predecessors)
        run_id=row[1]
        child=f"acceptance-retry:{run_id}"
        if tracked(ledger,candidate,child):
            predecessors.append(run_id)
            stage=child
            continue
        if retry_run==run_id and retry_run not in predecessors:
            r=verified_run(gate,ACCEPT,run_id,row[0]["revision"])
            require(r["status"]=="completed" and r.get("conclusion")=="failure",
                    "acceptance_retry_requires_terminal_failure")
            listing=gate.api(f"actions/runs/{run_id}/artifacts?per_page=100")
            require(listing.get("total_count")==len(listing["artifacts"])
                    and not any(x.get("name")==f"android-rc-full-{run_id}" for x in listing["artifacts"]),
                    "acceptance_receipt_exists_or_unknown")
            return child,tuple(predecessors+[run_id])
        require(retry_run is None or retry_run in predecessors,"retry_run_not_tracked")
        return stage,tuple(predecessors)
    raise ValueError("acceptance_attempt_limit")


def recover_install(ledger,candidate,gate,*,revision,inputs,retry_run,title):
    """Explicitly reserve a replacement only before any physical install intent.

    Archive the failed outer reservation in the same transaction. The active
    install key retains the existing release-status and receipt contracts.
    An unknown new dispatch stays reserved with a NULL id, never replayed.
    """
    if retry_run is None:
        return
    require(type(retry_run) is int and retry_run > 0, "invalid_install_retry")
    spec={"workflow":INSTALL,"revision":revision,"inputs":inputs}
    ledger.db.execute("""CREATE TABLE IF NOT EXISTS coordinator_install_history (
        candidate_id TEXT NOT NULL REFERENCES candidate(id),
        run_id INTEGER NOT NULL, spec TEXT NOT NULL, successor_spec TEXT NOT NULL,
        PRIMARY KEY(candidate_id,run_id))""")
    old=tracked(ledger,candidate,"install")
    history=ledger.db.execute(
        "SELECT successor_spec FROM coordinator_install_history WHERE candidate_id=? AND run_id=?",
        (candidate.candidate_id,retry_run)).fetchone()
    if history:
        require(old and old[0]==spec and json.loads(history[0])==spec,
                "install_retry_intent_conflict")
        return
    require(old and old[1]==retry_run and old[0]["workflow"]==INSTALL,
            "install_retry_not_tracked")
    require(old[0]["revision"]!=revision,"install_retry_requires_reviewed_revision")
    for key in ("source_sha","source_tree","version_code","mode","artifact_id","apk_sha256","certificate_sha256"):
        require(old[0]["inputs"].get(key)==inputs.get(key),"install_retry_candidate_mismatch")
    def no_physical_intent():
        state=ledger.read(candidate.candidate_id)
        require(set(state)=={"allocated","built","signed"}
                and read_intent(ledger,candidate,"installed") is None
                and ledger.read_upgrade_health(candidate.candidate_id) is None,
                "installation_uncertain_reconcile_before_retry")
    no_physical_intent()
    run=verified_run(gate,INSTALL,retry_run,old[0]["revision"])
    require(run["status"]=="completed" and run.get("conclusion")=="failure"
            and run.get("display_title")==title,"install_retry_requires_terminal_failure")
    jobs=gate.api(f"actions/runs/{retry_run}/jobs?per_page=100")
    rows=jobs["jobs"]
    require(jobs.get("total_count")==len(rows)==1 and rows[0].get("name")=="physical"
            and rows[0].get("conclusion")=="failure","install_retry_job_unverified")
    steps=rows[0].get("steps",[])
    for name,result in (
        ("Verify exact signed candidate and physical prerequisites","failure"),
        ("Preserve sanitized physical receipt","skipped"),
        ("Reject blocked preflight","skipped"),
    ):
        require(len([s for s in steps if s.get("name")==name and s.get("conclusion")==result])==1,
                "install_retry_step_unverified")
    listing=gate.api(f"actions/runs/{retry_run}/artifacts?per_page=100")
    require(listing.get("total_count")==0 and listing.get("artifacts")==[],
            "install_retry_receipt_exists_or_unknown")
    require(not list_runs(gate,INSTALL,revision),"existing_install_run_requires_reconciliation")
    require(gate.api("branches/main")["commit"]["sha"]==revision,"candidate_superseded")
    ledger.db.execute("BEGIN IMMEDIATE")
    try:
        no_physical_intent()
        require(tracked(ledger,candidate,"install")==old,"install_retry_intent_conflict")
        ledger.db.execute("INSERT INTO coordinator_install_history VALUES (?,?,?,?)",
                          (candidate.candidate_id,retry_run,ledger.encode(old[0]),ledger.encode(spec)))
        ledger.db.execute("UPDATE coordinator_run SET spec=?,run_id=NULL WHERE candidate_id=? AND stage='install'",
                          (ledger.encode(spec),candidate.candidate_id))
        ledger.db.commit()
    except BaseException:
        ledger.db.rollback()
        raise
    require(gate.api("branches/main")["commit"]["sha"]==revision,"candidate_superseded")
    run_id=gate.create_run(INSTALL,**inputs)
    bind(ledger,candidate,"install",spec,run_id)
    gate.await_dispatch_visibility(INSTALL,run_id,revision)


def advance(ledger,candidate,gate,artifact_dir,*,revision,backend_run=None,ci_run=None,
            compose_run=None,revision_ci_run=None,install_run=None,acceptance_run=None,
            retry_acceptance=None,retry_install=None,review_only=False,compatible_review=False):
    legacy_only(candidate)
    require(not review_only or all(v is None for v in (install_run, acceptance_run, retry_acceptance, retry_install)),
            "review_mode_disallows_physical_operations")
    state=ledger.read(candidate.candidate_id)
    require(state.get("allocated")==asdict(candidate),"candidate_not_allocated")
    prior=historical(ledger,candidate,gate,artifact_dir)
    if prior:
        return prior
    require(gate.api("branches/main")["commit"]["sha"]==revision,"candidate_superseded")
    require(gate.api(f"git/commits/{candidate.source_sha}")["tree"]["sha"]==candidate.source_tree,
            "source_tree_mismatch")
    require((review_only and compatible_review) or revision==candidate.source_sha or "signed" in state,"unsigned_candidate_superseded")
    original=candidate.source_sha
    if review_only:
        require((compatible_review or revision==original) and all(v is None for v in (ci_run, compose_run, revision_ci_run, backend_run)),
                "fast_review_disallows_postmerge_test_options")
        if compatible_review:
            from gway_remote.android_rc_compatibility import reviewed_delivery, delivery_compatible
            protected_review_main(gate,candidate,revision=revision)
            reviewed_delivery(gate,candidate,revision)
            for stage in ("built","signed"):
                if stage in state:
                    delivery_compatible(gate,state[stage].get("workflow_sha",original),revision)
        else:
            protected_review_main(gate,candidate)
        premerge_review(gate,candidate)
        ci=compose=None
    else:
        # Full acceptance can adopt a manually launched emulator run, never start one.
        # Validate it before requesting any other hosted work.
        compose,wait=workflow_step(ledger,candidate,gate,"compose",COMPOSE,original,{"profile":"phone"},adopt=compose_run)
        if wait: return wait
        ci,wait=workflow_step(ledger,candidate,gate,"ci",CI,original,{},adopt=ci_run)
        if wait: return wait
    with measure(gate,"build"):
        wait=artifact_step(ledger,candidate,gate,"built",revision,artifact_dir,compatible_review=compatible_review and review_only)
    if wait: return wait
    state=ledger.read(candidate.candidate_id)
    hosted=None
    if review_only:
        require(compatible_review or revision==original,"owner_review_requires_exact_main")
        require("installed" not in state and read_intent(ledger,candidate,"installed") is None
                and tracked(ledger,candidate,"install") is None,
                "physical_install_already_reserved")
        # Verify pre-merge CI and exact build BEFORE opening signing authorization.
        hosted=reconcile_fast_review(gate,candidate,build_run=state["built"]["run_id"], **({"build_workflow_sha":state["built"].get("workflow_sha",original)} if compatible_review else {}))
    with measure(gate,"sign"):
        wait=artifact_step(ledger,candidate,gate,"signed",revision,artifact_dir,review_evidence=hosted,compatible_review=compatible_review and review_only)
    if wait: return wait
    state=ledger.read(candidate.candidate_id)
    a=local_artifact(ledger,candidate,artifact_dir)
    if hosted is None:
        hosted=reconcile(gate,candidate,ci_run=ci,compose_run=compose,build_run=state["built"]["run_id"])
    extra={}
    if revision!=original and not (review_only and compatible_review):
        require(type(backend_run) is int and backend_run>0,"compatible_backend_evidence_required")
        rci,wait=workflow_step(ledger,candidate,gate,"revision-ci:"+revision,CI,revision,{},adopt=revision_ci_run)
        if wait: return wait
        compatible_revision(candidate,revision,gate,revision_ci_run=rci,backend_run=backend_run)
        extra={"revision_ci_run":str(rci),"backend_run":str(backend_run)}
    else:
        require(backend_run is None and revision_ci_run is None,"unexpected_compatibility_evidence")
    if review_only:
        require(compatible_review or revision==original,"owner_review_requires_exact_main")
        require("installed" not in state and read_intent(ledger,candidate,"installed") is None
                and tracked(ledger,candidate,"install") is None,
                "physical_install_already_reserved")
        require(gate.api("branches/main")["commit"]["sha"]==revision,"candidate_superseded")
        ready={"scope":"owner_review_ready_v2","candidate_id":candidate.candidate_id,
               "artifact_id":a.artifact_id,"apk_sha256":a.apk_sha256,
               "certificate_sha256":a.certificate_sha256,"signing_run_id":a.signing_run_id,
               "hosted_evidence":hosted,"source_sha":original}
        if compatible_review:
            ready["delivery_policy"]="compatible_delivery_v1"
            ready["signing_workflow_sha"]=state["signed"]["workflow_sha"]
        with measure(gate,"review_ready"):
            ledger.record(candidate.candidate_id,"review_ready",ready)
        return outcome("signed_ready_for_owner_review",version_code=candidate.version_code,
                       artifact_id=a.artifact_id,sign_run=a.signing_run_id,apk_sha256=a.apk_sha256,
                       certificate_sha256=a.certificate_sha256,premerge_ci_run=hosted["ci_run"],
                       emulator_acceptance="not_run",
                       physical_acceptance="not_run")
    inputs={"source_sha":original,"source_tree":candidate.source_tree,"version_code":str(candidate.version_code)}
    if "installed" not in state:
        inner=read_intent(ledger,candidate,"installed")
        outer=tracked(ledger,candidate,"install")
        if inner:
            require(inner[0] is not None and (outer is None or outer[1]==inner[0]),
                    "installation_uncertain_reconcile_before_retry")
            if install_run is not None: require(install_run==inner[0],"install_run_conflict")
            install_run=inner[0]
        title=f"Android RC install version {candidate.version_code} artifact {a.artifact_id}"
        install_inputs={**inputs,"mode":"install","workflow_sha":revision,"artifact_id":str(a.artifact_id),
                        "apk_sha256":a.apk_sha256,"certificate_sha256":a.certificate_sha256,**extra}
        if retry_install is not None:
            require(revision!=original,"install_retry_requires_reviewed_revision")
            recover_install(ledger,candidate,gate,revision=revision,inputs=install_inputs,
                            retry_run=retry_install,title=title)
        run,wait=workflow_step(ledger,candidate,gate,"install",INSTALL,revision,
            install_inputs,adopt=install_run,title=title)
        if wait: return wait
        state=ledger.read(candidate.candidate_id)
        require(state.get("installed",{}).get("install_run_id")==run,"install_receipt_missing")
    else:
        run=state["installed"]["install_run_id"]
        require(install_run in (None,run),"install_run_conflict")
        row=read_intent(ledger,candidate,"installed")
        require(row and row[0]==run,"install_intent_missing")
        successful_run(gate,INSTALL,run,row[1]["workflow_sha"],"physical")
    require(identity(ledger,candidate)==a,"authenticated_upgrade_missing")
    # Existing acceptance workflow performs all physical checks and issues the receipt.
    stage,predecessors=acceptance_attempt(ledger,candidate,gate,retry_acceptance)
    run,wait=workflow_step(ledger,candidate,gate,stage,ACCEPT,revision,
        {**inputs,"scope":"full","ci_run":str(ci),"compose_run":str(compose),**extra},
        adopt=acceptance_run,exclude=predecessors)
    if wait: return wait
    receipt=read_full_receipt(a,run,gate,build_run=state["built"]["run_id"])
    require(receipt["hosted_evidence"]["ci_run"]==ci and receipt["hosted_evidence"]["compose_run"]==compose
            and (receipt.get("compatibility") or {}).get("revision",original)==revision,
            "coordinator_acceptance_evidence_mismatch")
    require(gate.api("branches/main")["commit"]["sha"]==revision,"candidate_superseded")
    ledger.record(candidate.candidate_id,"accepted",receipt)
    return outcome("accepted",acceptance_run=run,artifact_id=a.artifact_id,compatibility=receipt.get("compatibility"))

def wait_current(gate,result,deadline,*,clock=time.monotonic,pause=time.sleep,interval=15):
    """Poll only the active run; full reconciliation happens on its terminal result."""
    require(interval in (5,15),"invalid_poll_interval")
    while clock()<deadline:
        pause(min(interval,max(0,deadline-clock())))
        r=gate.api("actions/runs/"+str(result["run_id"]))
        require(r.get("id")==result["run_id"] and r.get("status") in ACTIVE | {"completed"},
                "workflow_poll_identity_unverified")
        if r["status"]=="completed" or (result["stage"]=="signed" and r["status"] in {"waiting","pending"}):
            return True
    return False


def main():
    import fcntl
    import socket
    from gway_remote import android_release_gate as gate
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger",type=Path,required=True); p.add_argument("--artifact-dir",type=Path,required=True)
    p.add_argument("--sha",required=True); p.add_argument("--tree",required=True); p.add_argument("--version",type=int,required=True)
    p.add_argument("--revision")
    for name in ("backend-run","ci-run","compose-run","revision-ci-run","install-run","acceptance-run"):
        p.add_argument("--"+name,type=int)
    p.add_argument("--recover-build-request",help="Explicitly prepare one recovery of an orphaned build dispatch; does not dispatch")
    p.add_argument("--retry-install",type=int,help="Explicitly reconcile a failed tracked install before physical intent on a reviewed compatible revision")
    p.add_argument("--retry-acceptance",type=int,help="Explicitly authorize one new read-only attempt after reviewing this failed tracked acceptance run")
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--review-only",action="store_true",help="Default: verified signed APK; no post-merge tests")
    mode.add_argument("--full-acceptance",action="store_true",help="Explicit diagnostic mode: hosted and physical acceptance")
    p.add_argument("--execute",action="store_true",help="Owner authorization to advance this allocated candidate through acceptance only")
    p.add_argument("--wait-seconds",type=int,default=3600)
    p.add_argument("--require-review-ready",action="store_true",help="Return nonzero when the requested owner continuation is incomplete")
    mode.add_argument("--external-build-only", action="store_true",
                      help="Use the same ledger for a repository-bound unsigned build; no signing")
    mode.add_argument("--external-sign", action="store_true", help="Explicitly advance an already built v2 candidate with existing exact signing pins")
    mode.add_argument("--external-install", action="store_true", help="Explicitly advance an already signed v2 candidate through the existing lab installer")
    p.add_argument("--external-adopt-build-run", type=int,
                   help="Reconcile an existing external build intent by exact run ID; never redispatch")
    args=p.parse_args()
    require(args.external_adopt_build_run is None or (args.external_build_only and args.execute),
            "external_adoption_requires_execution")
    if args.external_build_only or args.external_sign or args.external_install:
        from gway_remote.android_rc_external import canonical_ledger, ExternalGate, advance_unsigned, advance_signed, advance_install
        canonical_ledger(args.ledger)
        require(not any(v is not None for v in (args.recover_build_request, args.retry_install, args.retry_acceptance,
            args.backend_run, args.ci_run, args.compose_run, args.revision_ci_run, args.acceptance_run))
            and (args.external_install or args.install_run is None)
            and not args.require_review_ready, "external_build_options_invalid")
        c=RepositoryCandidate(args.sha,args.tree,args.version,f"0.2.{args.version}")
        if args.execute:
            require(args.external_sign or args.external_install or args.revision==args.sha, "external_delivery_revision_mismatch")
            fd=os.open(args.ledger.parent/"coordinator.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
            try:
                st=os.fstat(fd)
                require(st.st_uid==os.getuid() and st.st_mode & 0o077==0,"insecure_coordinator_lock")
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                ledger=CandidateLedger(args.ledger)
                try:
                    if args.external_install:
                        result=advance_install(ledger,c,gate,args.artifact_dir,revision=args.revision,adopt=args.install_run)
                    elif args.external_sign:
                        result=advance_signed(ledger,c,gate,args.artifact_dir,revision=args.revision)
                    else:
                        result=advance_unsigned(ledger,c,ExternalGate(gate),adopt_run=args.external_adopt_build_run)
                finally: ledger.close()
            finally: os.close(fd)
        else:
            ledger=CandidateLedger(args.ledger,read_only=True)
            try: result=outcome("external_unsigned_plan",evidence=ledger.read(c.candidate_id))
            finally: ledger.close()
        print(json.dumps(result,sort_keys=True))
        return
    if args.execute and args.full_acceptance and not (args.compose_run and args.compose_run > 0):
        p.error("--full-acceptance needs --compose-run from a manually dispatched Android Compose UI Tests run")
    c=Candidate(args.sha,args.tree,args.version,f"0.2.{args.version}")
    require(0<=args.wait_seconds<=5400,"invalid_wait_budget")
    require(args.ledger.is_absolute() and args.ledger.is_file() and not args.ledger.is_symlink()
            and args.ledger.stat().st_uid==os.getuid() and args.ledger.stat().st_mode & 0o077==0
            and args.ledger.parent.stat().st_uid==os.getuid() and args.ledger.parent.stat().st_mode & 0o077==0,
            "insecure_ledger_path")
    os.umask(0o077)
    require(args.recover_build_request is None or (args.execute and not args.full_acceptance),"recovery_requires_owner_review_execution")
    require(not args.require_review_ready or (args.execute and not args.full_acceptance and args.recover_build_request is None),
            "terminal_review_requirement_needs_owner_execution")
    if not args.execute:
        ledger=CandidateLedger(args.ledger,read_only=True)
        try:
            require(ledger.read(c.candidate_id).get("allocated")==asdict(c),"candidate_not_allocated")
            result=historical(ledger,c,gate,args.artifact_dir)
            print(json.dumps(result or outcome("execution_not_authorized",recorded_stages=sorted(ledger.read(c.candidate_id))),sort_keys=True))
        finally: ledger.close()
        return
    require(socket.gethostname().split(".")[0]=="gway-001","wrong_coordinator_host")
    require(gate.gh("api","user","--jq",".login")==gate.OWNER,"coordinator_owner_unverified")
    require(isinstance(args.revision,str) and SHA.fullmatch(args.revision),"reviewed_revision_required")
    lock=args.ledger.parent/"coordinator.lock"
    fd=os.open(lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        st=os.fstat(fd); require(st.st_uid==os.getuid() and st.st_mode & 0o077==0,"insecure_coordinator_lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        ledger=CandidateLedger(args.ledger)
        try:
            setup(ledger); deadline=time.monotonic()+args.wait_seconds
            if not args.full_acceptance and args.recover_build_request is None:
                gate=PipelineGate(gate,ledger,c)
            if args.recover_build_request is not None:
                from gway_remote.android_rc_compatibility import delivery_compatible
                revision=gate.api("branches/main")["commit"]["sha"]
                delivery_compatible(gate,args.revision,revision)
                print(json.dumps(prepare_build_recovery(ledger,c,gate,revision,args.recover_build_request),sort_keys=True),flush=True)
                return
            compatible_retries=0
            while True:
                revision=gate.api("branches/main")["commit"]["sha"] if not args.full_acceptance else args.revision
                if not args.full_acceptance:
                    from gway_remote.android_rc_compatibility import delivery_compatible
                    delivery_compatible(gate,args.revision,revision)
                if isinstance(gate,PipelineGate):
                    gate.new_tick()
                try:
                    with measure(gate,"advance"):
                        result=advance(ledger,c,gate,args.artifact_dir,revision=revision,backend_run=args.backend_run,
                            ci_run=args.ci_run,compose_run=args.compose_run,revision_ci_run=args.revision_ci_run,
                            install_run=args.install_run,acceptance_run=args.acceptance_run,retry_acceptance=args.retry_acceptance,retry_install=args.retry_install,review_only=not args.full_acceptance,compatible_review=not args.full_acceptance)
                except ValueError as exc:
                    # Retry only a proven compatible main advance, never an
                    # uncertain dispatch, failed workflow or changed policy.
                    if (args.full_acceptance or str(exc)!="candidate_superseded"
                            or compatible_retries>=3 or time.monotonic()>=deadline):
                        raise
                    current=gate.api("branches/main")["commit"]["sha"]
                    if current==revision or any((intent:=read_intent(ledger,c,stage)) is not None and intent[0] is None
                                               for stage in ("built","signed")):
                        raise
                    from gway_remote.android_rc_compatibility import delivery_compatible
                    delivery_compatible(gate,revision,current)
                    compatible_retries+=1
                    print(json.dumps(outcome("compatible_main_advanced",revision=current),sort_keys=True),flush=True)
                    continue
                print(json.dumps(result,sort_keys=True),flush=True)
                if result["status"]!="waiting" or time.monotonic()>=deadline: break
                with measure(gate,"wait"):
                    completed=wait_current(gate,result,deadline,interval=15 if args.full_acceptance else 5)
                if not completed: break
            if args.require_review_ready:
                require(result["status"] in {"signed_ready_for_owner_review","published_verified"},
                        "owner_review_continuation_incomplete")
        finally: ledger.close()
    finally: os.close(fd)

if __name__=="__main__":
    main()
