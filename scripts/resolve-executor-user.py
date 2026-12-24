#!/usr/bin/env python3
"""Executor provisioning entrypoint; ordinary binding never migrates existing identity."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gway_remote.wireguard_satellite import resolve_executor_user


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--installer", default="")
    parser.add_argument("--override", default="")
    parser.add_argument("--abb-empty-legacy-cutover", action="store_true")
    ordinary = parser.add_mutually_exclusive_group()
    ordinary.add_argument("--ordinary-plan", action="store_true")
    ordinary.add_argument("--ordinary-bind")
    ordinary.add_argument("--ordinary-verify")
    parser.add_argument("--root", type=Path, default=Path("/opt/gway-remote"))
    args = parser.parse_args()
    try:
        if args.ordinary_plan or args.ordinary_bind is not None or args.ordinary_verify is not None:
            if args.abb_empty_legacy_cutover or os.geteuid() != 0:
                raise PermissionError("ordinary provisioning requires root and excludes cutover")
            from gway_remote import executor_provisioning
            if args.ordinary_plan:
                print(json.dumps(executor_provisioning.plan(args.root, args.installer, args.override)))
            elif args.ordinary_bind is not None:
                selection = json.loads(args.ordinary_bind)
                if (type(selection) is not dict or set(selection) != {"user", "existing", "legacy_required", "relay_present"}
                        or type(selection["user"]) is not str
                        or any(type(selection[key]) is not bool for key in ("existing", "legacy_required", "relay_present"))):
                    raise ValueError("invalid ordinary provisioning plan")
                print("bound" if executor_provisioning.bind(args.root, selection) else "unchanged")
            else:
                executor_provisioning.verify(args.root, args.ordinary_verify)
                print("verified")
        elif args.abb_empty_legacy_cutover:
            if (args.installer, args.override) != ("ubuntu", "ubuntu"):
                raise PermissionError("ABB identity is fixed")
            from gway_remote.abb_relay_provision import resolve_abb_user
            print(resolve_abb_user(allow_empty_legacy=True))
        else:
            print(resolve_executor_user(args.installer, args.override))
    except (OSError, ValueError, PermissionError) as exc:
        parser.exit(1, "executor provisioning denied: " + type(exc).__name__ + "\n")


if __name__ == "__main__":
    main()
