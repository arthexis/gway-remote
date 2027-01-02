"""Local provider declaration, evidence and bounded registration."""
import json
import os
import stat
import sqlite3
import subprocess
import sys
import time


def register(subparsers, names):
    topic = subparsers.add_parser("provider", help="Validate provider installation metadata locally")
    actions = topic.add_subparsers(dest="provider_action", required=True)
    for name, help_text in (
        ("validate", "Check structure only; no execution or registration"),
        ("verify-installed", "Verify an existing installed binding and artifact digest"),
        ("register", "Reconcile an administratively installed provider; local compatibility adapter when applicable"),
    ):
        check = actions.add_parser(name, help=help_text)
        add_arguments(check)
        if name == "register":
            add_declaration_db(check)
    listing = actions.add_parser("list", help="List existing protected registrations")
    add_flags(listing)
    add_declaration_db(listing)
    listing.add_argument("--compare-installed", action="store_true", help="Compare declaration coverage to existing protected registry; no invocation")
    withdrawal = actions.add_parser("unregister", help="Withdraw the exact local read-only CSMS registration")
    withdrawal.add_argument("source_id", nargs="?")
    withdrawal.add_argument("--source-id", dest="source_flag")
    withdrawal.add_argument("revision", nargs="?")
    withdrawal.add_argument("--revision", dest="revision_flag")
    add_flags(withdrawal)
    add_declaration_db(withdrawal)
    withdrawal.add_argument("--if-event", type=int, help="Optional current declaration event for isolated automated cleanup")



def add_declaration_db(check):
    check.add_argument("--declaration-db", help="Explicit isolated SQLite declaration catalog; no runtime registration")


def add_arguments(check):
    check.add_argument("manifest", nargs="?", help="Manifest file or - for stdin")
    check.add_argument("--manifest", dest="manifest_flag")
    add_flags(check)


def add_flags(check):
    check.add_argument("-j", "--json", action="store_true")
    check.add_argument("-M", "--no-mutate", action="store_true")
    check.add_argument("-t", "--timed", action="store_true")


def dispatch(args, parser):
    if args.command != "provider":
        return False
    from ..provider_manifest import LIMIT, validate
    start = time.monotonic()
    try:
        if args.provider_action == "list":
            if getattr(args, "declaration_db", None):
                from ..provider_declaration_store import list_declarations, open_declaration_fixture
                with open_declaration_fixture(args.declaration_db, read_only=True) as db:
                    rows = list_declarations(db)
                result = {"declarations": rows, "runtime_catalog": False}
                if args.compare_installed:
                    from ..provider_declaration_store import compare_installed_declarations
                    from ..provider_local_registration import list_registered
                    installed = list_registered()
                    result["coverage"] = compare_installed_declarations(rows, installed["providers"])
                if args.json:
                    print(json.dumps(result, sort_keys=True))
                else:
                    print(f"{len(rows)} declared providers (not runtime registrations).")
                    for row in rows:
                        print(f"{row['source_id']} {row['revision']} {len(row['tools'])} tools")
                    if args.compare_installed:
                        for item in result["coverage"]["providers"]:
                            print(f"{item['source_id']}: {item['status']}")
                return True
            if getattr(args, "compare_installed", False):
                raise ValueError("coverage comparison requires declaration database")
            from ..provider_local_registration import list_registered
            result = list_registered()
            if args.json:
                print(json.dumps(result, sort_keys=True))
            else:
                print(f"{result['count']} registered providers.")
                for row in result["providers"]:
                    print(f"{row['source_id']} {row['revision']}")
            return True
        if args.provider_action == "unregister":
            if getattr(args, "declaration_db", None):
                if (args.no_mutate or (args.source_id is None) == (args.source_flag is None)
                        or args.revision is not None or args.revision_flag is not None):
                    raise ValueError("one declaration source required")
                from ..provider_declaration_store import open_declaration_fixture, unregister_declaration
                with open_declaration_fixture(args.declaration_db, read_only=False) as db:
                    result = unregister_declaration(db, args.source_id or args.source_flag, expected_event=args.if_event)
                print(json.dumps(result, sort_keys=True) if args.json else
                      f"Declaration {result['source_id']}: {result['status']}; changed={result['declaration_changed']}; no runtime change.")
                return True
            if getattr(args, "if_event", None) is not None:
                raise ValueError("event precondition requires declaration database")
            from ..provider_local_registration import unregister_local
            if ((args.source_id is None) == (args.source_flag is None)
                    or (args.revision is None) == (args.revision_flag is None)):
                raise ValueError("one source and revision required")
            result = unregister_local(args.source_id or args.source_flag,
                                      args.revision or args.revision_flag,
                                      no_mutate=args.no_mutate)
            if args.json:
                print(json.dumps(result, sort_keys=True))
            else:
                print(f"Provider {result['source_id']}: {result['status']}; changed={result['changed']}.")
            return True
        if (args.manifest is None) == (args.manifest_flag is None):
            raise ValueError("one manifest required")
        name = args.manifest or args.manifest_flag
        if name == "-":
            raw = sys.stdin.buffer.read(LIMIT + 1)
        else:
            # Do not follow supplied symlinks, FIFOs or devices.
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                    raise ValueError("invalid manifest input")
                raw = stream.read(LIMIT + 1)
        if args.provider_action == "verify-installed":
            from ..provider_registration_evidence import verify_installed
            result = verify_installed(raw)
        elif args.provider_action == "register":
            if getattr(args, "declaration_db", None):
                if args.no_mutate:
                    raise ValueError("declaration mutation refused in no-mutate mode")
                from ..provider_declaration_store import open_declaration_fixture, register_declaration
                with open_declaration_fixture(args.declaration_db, read_only=False) as db:
                    result = register_declaration(db, raw)
                print(json.dumps(result, sort_keys=True) if args.json else
                      f"Declaration {result['source_id']}: changed={result['declaration_changed']}; no runtime change.")
                return True
            from ..provider_local_registration import register_local
            result = register_local(raw, no_mutate=args.no_mutate)
        else:
            result = validate(raw)
        if args.json:
            print(json.dumps(result, sort_keys=True))
        elif args.provider_action == "verify-installed":
            print(f"Provider {result['source_id']}: installed binding and digest verified; unchanged.")
        elif args.provider_action == "register":
            print(f"Provider {result['source_id']}: {result['status']}; changed={result['changed']}.")
        else:
            print(f"Provider {result['source_id']}: structure valid, "
                  f"{result['tool_count']} tools. Artifact not checked; not registered.")
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, KeyError, sqlite3.Error, subprocess.SubprocessError):
        parser.exit(2, "gway-remote: provider verification failed\n" if args.provider_action == "verify-installed"
                    else "gway-remote: provider registration refused\n" if args.provider_action == "register"
                    else "gway-remote: provider withdrawal refused\n" if args.provider_action == "unregister"
                    else "gway-remote: provider inventory unavailable\n" if args.provider_action == "list"
                    else "gway-remote: invalid provider manifest\n")
    finally:
        if args.timed:
            print(f"provider {args.provider_action}: {time.monotonic() - start:.3f}s", file=sys.stderr)
    return True
