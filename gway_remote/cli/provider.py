"""Local provider declaration, evidence and bounded registration."""
import json
import os
import stat
import subprocess
import sys
import time


def register(subparsers, names):
    topic = subparsers.add_parser("provider", help="Validate provider installation metadata locally")
    actions = topic.add_subparsers(dest="provider_action", required=True)
    for name, help_text in (
        ("validate", "Check structure only; no execution or registration"),
        ("verify-installed", "Verify an existing installed binding and artifact digest"),
        ("register", "Register the existing locally authorized read-only CSMS provider"),
    ):
        check = actions.add_parser(name, help=help_text)
        add_arguments(check)


def add_arguments(check):
    check.add_argument("manifest", nargs="?", help="Manifest file or - for stdin")
    check.add_argument("--manifest", dest="manifest_flag")
    check.add_argument("-j", "--json", action="store_true")
    check.add_argument("-M", "--no-mutate", action="store_true")
    check.add_argument("-t", "--timed", action="store_true")


def dispatch(args, parser):
    if args.command != "provider":
        return False
    from ..provider_manifest import LIMIT, validate
    start = time.monotonic()
    try:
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
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, KeyError, subprocess.SubprocessError):
        parser.exit(2, "gway-remote: provider verification failed\n" if args.provider_action == "verify-installed"
                    else "gway-remote: provider registration refused\n" if args.provider_action == "register"
                    else "gway-remote: invalid provider manifest\n")
    finally:
        if args.timed:
            print(f"provider {args.provider_action}: {time.monotonic() - start:.3f}s", file=sys.stderr)
    return True
