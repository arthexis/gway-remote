"""Explicit local Watchtower execution-ledger transition gate.

Run as the existing gateway service account from a verified immutable
runtime. No new authority, network calls, receipt rewrites, or service actions.
The caller must verify the selected release and service health before thaw.
"""
import argparse
import json
import os
import pwd

from .watchtower_exec_transport import RequestLedger, DEFAULT_LEDGER


def configured_auxiliary_ledgers():
    from . import agentops_coordination as c
    result={}
    for name,config,database in (("coordination",c.CONFIG,c.DATABASE),
                                 ("coordination_canary",c.CANARY_CONFIG,c.CANARY_DATABASE)):
        if not os.path.lexists(config) and not os.path.lexists(database):
            continue
        cfg=c.load_config(config)
        ledger=c.Ledger(database,epoch=cfg["epoch"],members=cfg["members"],
            external_enabled=cfg.get("external_repository_leases",False),
            quota_enabled=cfg.get("quota_probe_coordination",False))
        ledger._check()
        result[name]=ledger
    return result


def transition_all(ledger, auxiliaries, operation, token):
    names=sorted(auxiliaries)
    # Separate SQLite transactions: a partial acquisition deliberately
    # retains acquired gates, and same-token resume is idempotent.
    if operation=="freeze":
        report=ledger.freeze_for_legacy_transition(token)
        for aux in auxiliaries.values():
            aux.transition_gate("freeze",token)
    elif operation=="status":
        report=ledger.transition_status(token)
        for aux in auxiliaries.values():
            aux.transition_gate("status",token)
    elif operation=="owner":
        report=ledger.transition_owner_status(token)
        aux_states=[aux.transition_gate("owner",token)["frozen"] for aux in auxiliaries.values()]
        report["frozen"]=report["frozen"] or any(aux_states)
    elif operation=="thaw":
        # Validate all ownership before releasing any gate.
        gateway=ledger.transition_owner_status(token)
        for aux in auxiliaries.values():
            aux.transition_gate("owner",token)
        for aux in auxiliaries.values():
            aux.transition_gate("thaw",token)
        if gateway["frozen"]:
            ledger.thaw_admission(token)
        report={"thawed":True}
    else:
        raise ValueError("invalid transition operation")
    return {**report,"auxiliary":names}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("freeze", "status", "owner", "thaw"))
    parser.add_argument("token")
    args = parser.parse_args()
    if os.geteuid() != pwd.getpwnam("gway-mcp-gateway").pw_uid or os.geteuid() == 0:
        raise PermissionError("existing gateway service account required")
    if not DEFAULT_LEDGER.is_file() or DEFAULT_LEDGER.is_symlink():
        raise RuntimeError("existing gateway ledger required")
    ledger = RequestLedger()
    result = transition_all(ledger,configured_auxiliary_ledgers(),args.operation,args.token)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
