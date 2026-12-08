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
    if args.operation == "freeze":
        result = ledger.freeze_for_legacy_transition(args.token)
    elif args.operation == "status":
        result = ledger.transition_status(args.token)
    elif args.operation == "owner":
        result = ledger.transition_owner_status(args.token)
    else:
        ledger.thaw_admission(args.token)
        result = {"thawed": True}
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
