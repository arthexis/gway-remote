"""Watchtower enrollment, identity and security CLI contracts."""
import getpass
import json
import os
import re
import stat
import subprocess
import sys
import time
import warnings
from pathlib import Path

def register(subparsers, names):
    if "bearer" in names:
        bearer_parser = subparsers.add_parser("bearer", help="Local MCP bearer administration")
        bearer_ops = bearer_parser.add_subparsers(dest="bearer_action", required=True)
        bearer_issue = bearer_ops.add_parser("issue", help="Generate an operator bearer at the local console")
        bearer_issue.add_argument("--days", type=int, default=30)
        from ..mcp_bearer import REQUEST_SCOPES
        bearer_issue.add_argument("--scope", choices=("gway:read", "gway:execute", *sorted(REQUEST_SCOPES)),
                                  default=None, help="Legacy or dedicated credential compatibility only.")
        bearer_issue.add_argument("--adopt-existing-root", metavar="PUBLIC_ID",
                                  help="First issuance only, if historical owner identity is ambiguous.")
        bind = bearer_ops.add_parser("bind-requests", help="Bind existing request producer and responder principals")
        bind.add_argument("producer_id")
        bind.add_argument("responder_id", help="Dedicated public ID or mobile for existing mobile inbox")
        bind.add_argument("--allow-local-reply", action="store_true", help="Permit the enrolled producer to answer its own questions via LCD")
        probe = bearer_ops.add_parser("issue-health-probe", help="Issue isolated renewable probe identity at Watchtower console")
        probe.add_argument("--days", type=int, default=30)
        observer = bearer_ops.add_parser(
            "install-observer", help="Install a read-only bearer on the local MCP monitor")
        observer.add_argument(
            "--days", type=int, default=29,
            help="Remaining bearer validity to record conservatively (8..89 days; default: 29)")
        bearer_revoke = bearer_ops.add_parser("revoke", help="Revoke an issued bearer by public ID")
        bearer_revoke.add_argument("key_id")
    if "exec" in names:
        exec_parser = subparsers.add_parser("exec", help="Root-only Watchtower execution eligibility")
        exec_actions = exec_parser.add_subparsers(dest="exec_action", required=True)
        for action in ("grant", "revoke", "status"):
            exec_action = exec_actions.add_parser(action, help=f"{action} enrollment execution eligibility")
            exec_action.add_argument("node", help="enrolled gway node name")
    if "host-key" in names:
        subparsers.add_parser("host-key", help="Print local SSH ED25519 host public key for independent verification")
    if "wireguard" in names:
        wg_parser = subparsers.add_parser("wireguard", help="WireGuard registration origin and local public identity")
        wg_parser.add_argument("action", choices=("endpoint", "public-key"))
        wg_parser.add_argument("operation", nargs="?", choices=("show", "set"))
        wg_parser.add_argument("value", nargs="?")
    if "inspection-host-rotate" in names:
        rotate_parser = subparsers.add_parser("inspection-host-rotate", help="Operator-authorized SSH host identity rotation")
        rotate_parser.add_argument("--node", required=True)
        rotate_parser.add_argument("--known-hosts", type=Path, required=True)
        rotate_parser.add_argument("--ssh-config", type=Path, default=Path("/etc/gway-remote/inspection-ssh.conf"))
        rotate_parser.add_argument("--authorize-rotation", action="store_true")
    if "inspection-host-pin" in names:
        pin_parser = subparsers.add_parser("inspection-host-pin", help="Explicitly pin attested SSH host identity")
        pin_parser.add_argument("--node", required=True, help="Approved satellite node")
        pin_parser.add_argument("--known-hosts", type=Path, required=True, help="Existing dedicated private known_hosts file")
        pin_parser.add_argument("--ssh-config", type=Path, default=Path("/etc/gway-remote/inspection-ssh.conf"))
        pin_parser.add_argument("--authorize-initial", action="store_true",
                                help="Operator-authorized first pin; never replaces a mismatched host key")
    if "register" in names:
        register_parser = subparsers.add_parser("register", help="Private Watchtower bootstrap URL issuance")
        register_parser.add_argument("target", help="node, status, history, renew, revoke, or reset")
        register_parser.add_argument("session_id", nargs="?", help="node filter or legacy revoke session ID")
        register_parser.add_argument("--dry-run", action="store_true", help="inspect reset without changing enrollment")
        register_parser.add_argument("--confirm-reset", action="store_true", help="authorize destructive node reset")
        register_parser.add_argument("--json", action="store_true", help="machine-readable registration metadata")
        register_parser.add_argument("--all", action="store_true", help="include historical bootstrap sessions")
        register_parser.add_argument("--minutes", type=int, default=15)
        register_parser.add_argument("--profile", choices=("ocpp-satellite", "ocpp-satellite-collector", "remote-only", "windows"),
                                     help="full satellite, Collector continuation, or managed remote-only bootstrap")
        register_parser.add_argument("--windows-public-key", help="approved WireGuard public key for the Windows profile")
        register_parser.add_argument("--collector-config-stdin", action="store_true",
                                     help="import existing authorized forwarder TOML privately from stdin")
        register_parser.add_argument("--replace", action="store_true", help="issue a server-authorized replacement URL")
        register_parser.add_argument("--repair", dest="repair_host_identity", action="store_true",
                                     help="issue an explicit one-time attestation repair bootstrap")
        register_parser.add_argument("--settings", type=Path, default=Path("/etc/gway-remote/watchtower.json"))
    if "watchtower" in names:
        watchtower_parser = subparsers.add_parser("watchtower", help="Root-only Watchtower enrollment administration")
        watchtower_parser.add_argument("action", choices=("resources", "serve", "invite", "register", "revoke", "revoke-bootstrap", "bootstrap-status", "status", "snapshot", "recover", "revoke-host", "rotate-host", "adopt", "attest", "relay-public-key"))
        watchtower_parser.add_argument("--json", action="store_true", dest="resources_json")
        watchtower_parser.add_argument("node", nargs="?", help="node ID for adopt or attest")
        watchtower_parser.add_argument("--settings", type=Path, default=Path("/etc/gway-remote/watchtower.json"), help="root-owned Watchtower settings for adopt")
        watchtower_parser.add_argument("--ledger", help="root-owned SQLite enrollment ledger")
        watchtower_parser.add_argument("--public-key", help="independently verified existing WireGuard peer public key")
        watchtower_parser.add_argument("--dry-run", action="store_true", help="inspect without writing ledger")
        watchtower_parser.add_argument("--attest", action="store_true", help="attest SSH host identity atomically during adopt")
        watchtower_parser.add_argument("--host-key-file", type=Path, help="independently verified ED25519 SSH host public key file")
        watchtower_parser.add_argument("--host-key", help="independently verified ED25519 SSH public key (or - for stdin)")
        watchtower_parser.add_argument("--rotate", action="store_true", help="explicit host-key rotation; requires unused invitation token file")
        watchtower_parser.add_argument("--network", help="approved IPv4 allocation CIDR")
        watchtower_parser.add_argument("--gateway", help="approved hub IPv4 address")
        watchtower_parser.add_argument("--config", help="root-owned WireGuard configuration")
        watchtower_parser.add_argument("--backup-dir", help="root-only WireGuard rollback directory")
        watchtower_parser.add_argument("--device")
        watchtower_parser.add_argument("--invitation-id")
        watchtower_parser.add_argument("--session-id")
        watchtower_parser.add_argument("--prior-host-key-file", type=Path)
        watchtower_parser.add_argument("--next-host-key-file", type=Path)
        watchtower_parser.add_argument("--rotation-token-file", type=Path)
        watchtower_parser.add_argument("--authorize-rotation", action="store_true")
        watchtower_parser.add_argument("--minutes", type=int, default=15)
        watchtower_parser.add_argument("--repair", dest="repair_host_identity", action="store_true")
        watchtower_parser.add_argument("--replace", action="store_true")
        watchtower_parser.add_argument("--host", default="127.0.0.1")
        watchtower_parser.add_argument("--port", type=int, default=8788)
        watchtower_parser.add_argument("--public-url", help="approved public HTTPS enrollment URL")
        watchtower_parser.add_argument("--wireguard-endpoint", help="approved public UDP host:port")
        watchtower_parser.add_argument("--read-only-stage", action="store_true", help="serve health and reject enrollment without opening ledger/config/WireGuard")

_OBSERVER_INSTALLER = Path("/usr/local/libexec/gway-mcp-external-health")
_OBSERVER_BEARER = re.compile(r"gwr_[0-9a-f]{24}_[A-Za-z0-9_-]{43}")


def _install_observer_bearer(args, parser):
    if not 8 <= args.days <= 89:
        parser.error("bearer install-observer --days must be 8..89")
    if os.geteuid() != 0 or not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
        parser.exit(1, "gway-remote: installing an observer bearer requires a root interactive console\n")
    try:
        installer = _OBSERVER_INSTALLER.lstat()
        if (not stat.S_ISREG(installer.st_mode) or installer.st_uid != 0
                or stat.S_IMODE(installer.st_mode) != 0o755):
            raise PermissionError("unsafe monitor installer")
    except OSError:
        parser.exit(1, "gway-remote: install the managed MCP monitor before configuring its bearer\n")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            bearer = getpass.getpass("Read-only observer bearer: ")
        if not _OBSERVER_BEARER.fullmatch(bearer):
            raise ValueError("invalid bearer")
        state = {"bearer": bearer, "expires_at": int(time.time()) + args.days * 86400}
        completed = subprocess.run(
            [str(_OBSERVER_INSTALLER), "--install-read-bearer"],
            input=json.dumps(state).encode("utf-8"), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=45, check=False)
        if completed.returncode != 0:
            raise ValueError("installer refused")
    except (OSError, ValueError, EOFError, KeyboardInterrupt, getpass.GetPassWarning,
            subprocess.SubprocessError):
        parser.exit(1, "gway-remote: read-only observer bearer was not installed\n")
    print("Read-only observer bearer installed.")
    return True


def dispatch(args, parser):
    if args.command == "exec":
        from ..watchtower_exec_eligibility import run_action
        try:
            result = run_action(args.exec_action, args.node)
        except (OSError, ValueError, PermissionError, RuntimeError) as exc:
            parser.exit(1, "gway-remote: execution eligibility unavailable: " +
                        type(exc).__name__ + "\\n")
        print(json.dumps(result, sort_keys=True))
        return True
    if args.command == "register":
        from ..watchtower_enrollment import Ledger
        from ..watchtower_enrollment_ledger import FreshDeviceRequired, RegistrationLifecycleError, EnrollmentFailure
        import sqlite3
        from ..wireguard_enrollment_contract import DEVICE
        try:
            if os.geteuid() != 0:
                raise PermissionError("Watchtower registration requires root")
            if getattr(args, "windows_public_key", None) and args.profile != "windows":
                parser.error("--windows-public-key requires --profile windows")
            path = args.settings
            if path.is_symlink() or not path.is_file():
                raise ValueError("Watchtower operator settings missing or unsafe")
            stat = path.stat()
            if stat.st_uid != 0 or stat.st_mode & 0o077:
                raise PermissionError("Watchtower operator settings must be root-owned 0600")
            settings = json.loads(path.read_text())
            ledger = Ledger(Path(settings["ledger"]), network=settings["network"],
                            gateway=settings["gateway"],
                            read_only=args.target in ("status", "history") or args.dry_run)
            if (args.dry_run or args.confirm_reset) and args.target != "reset":
                parser.error("reset flags require register reset NODE")
            if args.target in ("status", "history"):
                if (args.repair_host_identity or args.replace or args.profile or args.collector_config_stdin
                        or (args.session_id and not DEVICE.fullmatch(args.session_id))):
                    parser.error("register inspection accepts only a node filter, --json and --all")
                if args.target == "history" and not args.session_id:
                    parser.error("register history requires a node")
                from ..registration_status import next_action, render_history, render_status
                if args.target == "history" or args.all or (args.json and not args.session_id):
                    rows = ledger.bootstrap_status(args.session_id, all_rows=args.all or args.target == "history")
                    print(json.dumps(rows, sort_keys=True) if args.json else render_history(rows))
                else:
                    rows = ledger.registration_status(args.session_id)
                    from ..node_reachability import observe
                    observed = observe(ledger.path)
                    for row in rows:
                        row["reachability"] = observed.get(row["device"], {}).get("reachable", "unknown")
                        row["next_action"] = next_action(row)
                    print(json.dumps(rows, sort_keys=True) if args.json else render_status(rows))
            elif args.target == "revoke":
                if not args.session_id or args.repair_host_identity or args.replace or args.profile or args.collector_config_stdin or args.all:
                    parser.error("register revoke requires a node or session ID")
                if re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", args.session_id):
                    print(json.dumps({"revoked": ledger.revoke_bootstrap(args.session_id)}, sort_keys=True))
                elif DEVICE.fullmatch(args.session_id):
                    print(json.dumps({"node": args.session_id, "revoked_sessions": ledger.revoke_node_bootstraps(args.session_id)}, sort_keys=True))
                else:
                    parser.error("register revoke requires a node or session ID")
            elif args.target in ("renew", "reset"):
                if (not args.session_id or not DEVICE.fullmatch(args.session_id) or args.all
                        or args.profile or args.replace or args.repair_host_identity or args.collector_config_stdin):
                    parser.error("register renew/reset requires exactly one node")
                if args.target == "renew":
                    if args.json:
                        parser.error("renew prints a private bootstrap command, not JSON")
                    issued = ledger.renew_bootstrap(args.session_id, minutes=args.minutes,
                                                    public_url=settings["public_url"])
                    url = issued["url"]
                    print("curl -fsSL '{}' | sudo sh".format(url))
                else:
                    if args.dry_run == args.confirm_reset:
                        parser.error("reset requires exactly one of --dry-run or --confirm-reset")
                    from ..watchtower_enrollment import Provisioner, SubprocessWireGuard
                    from ..watchtower_settings import adopt_settings
                    from ..node_registry_inventory import build, publish
                    config = Path(adopt_settings(path)["config"])
                    if config.is_symlink() or not config.is_file() or config.stat().st_uid != 0 or config.stat().st_mode & 0o077:
                        raise PermissionError("unsafe Watchtower configuration")
                    provisioner = Provisioner(ledger, config, ledger.path.parent / "backups", SubprocessWireGuard())
                    result = provisioner.reset(args.session_id, dry_run=args.dry_run,
                        authorized=args.confirm_reset,
                        publish_inventory=lambda: publish(build(ledger.path, probe=True)))
                    print(json.dumps(result, sort_keys=True))
            else:
                if args.session_id or args.all or args.json or not DEVICE.fullmatch(args.target):
                    parser.error("register requires exactly one valid node identifier")
                if args.collector_config_stdin and args.profile not in ("ocpp-satellite", "ocpp-satellite-collector"):
                    raise ValueError("Collector credential requires a satellite profile")
                if args.profile:
                    if args.repair_host_identity or args.replace:
                        raise ValueError("profile cannot repair or replace enrollment")
                if args.profile in ("ocpp-satellite", "ocpp-satellite-collector"):
                    from ..bootstrap_collector import CollectorLookupUnavailable, ensure_staged_config, stage_config
                    if args.collector_config_stdin:
                        stage_config(ledger, args.target, sys.stdin.buffer.read(4097))
                    else:
                        try:
                            ensure_staged_config(ledger, args.target)
                        except CollectorLookupUnavailable:
                            parser.exit(1, "gway-remote: Collector credential lookup unavailable\n")
                if args.profile == "windows":
                    from ..native_package import PROFILE
                    if not sys.stdout.isatty() or not args.windows_public_key:
                        parser.error("Windows registration requires a private console and --windows-public-key")
                    print(ledger.register(args.target, minutes=args.minutes, public_url=settings["public_url"],
                                          profile=PROFILE, windows_public_key=args.windows_public_key)["url"])
                    return True
                if args.profile == "ocpp-satellite-collector":
                    url = ledger.register_collector_continuation(
                        args.target, minutes=args.minutes, public_url=settings["public_url"],
                        profile="ocpp-satellite-collector-v2")["url"]
                else:
                    from ..bootstrap_script import REMOTE_ONLY_PROFILE, SATELLITE_PROFILE_V5
                    profiles = {"remote-only": REMOTE_ONLY_PROFILE, "ocpp-satellite": SATELLITE_PROFILE_V5}
                    profile_options = {"profile": profiles[args.profile]} if args.profile else {}
                    url = ledger.register(args.target, minutes=args.minutes,
                                          public_url=settings["public_url"],
                                          repair_host_identity=args.repair_host_identity, replace=args.replace,
                                          **profile_options)["url"]
                print(f"curl -fsSL '{url}' | sudo sh")
        except FreshDeviceRequired:
            parser.exit(1, "gway-remote: full-profile registration requires a fresh enrollment; "
                        "inspect register status NODE. Revoking an unused URL is not an enrollment reset.\n")
        except RegistrationLifecycleError as exc:
            parser.exit(1, "gway-remote: " + str(exc) + "\n")
        except EnrollmentFailure:
            parser.exit(1, "gway-remote: enrollment reconciliation incomplete; inspect register status NODE and review register reset NODE --dry-run if pending\n")
        except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
            parser.exit(1, "gway-remote: Watchtower registration unavailable: "
                        + type(exc).__name__ + "\n")
        return True
    if args.command == "bearer":
        if args.bearer_action == "install-observer":
            return _install_observer_bearer(args, parser)
        # CLI-exclusive operator action. Never registered in MCP, mobile API, or
        # Agent Ops adapters. Issue requires an interactive console to avoid
        # leaking the one-time plaintext token to CI, log capture, or agents.
        if args.bearer_action in ("issue", "issue-health-probe", "bind-requests") and not (sys.stdin.isatty() and sys.stdout.isatty()):
            parser.exit(1, "gway-remote: issuing a bearer requires an interactive console\\n")
        from ..mcp_bearer import REQUEST_SCOPES
        if args.bearer_action == "bind-requests":
            from ..operator_request_enrollment import bind_requests
            if os.geteuid() != 0:
                parser.exit(1, "gway-remote: request binding requires root on Watchtower\n")
            if input("Type bind-requests to authorize this producer/responder binding: ") != "bind-requests":
                parser.exit(1, "request binding cancelled\n")
            try:
                changed = bind_requests(args.producer_id, args.responder_id, local_reply=args.allow_local_reply)
            except (OSError, ValueError, RuntimeError, PermissionError, __import__("sqlite3").Error):
                parser.exit(1, "gway-remote: request binding unavailable or denied\n")
            print(json.dumps({"bound": True, "changed": changed}))
            return True
        if args.bearer_action == "issue" and args.scope in REQUEST_SCOPES:
            if input("Type " + args.scope + " to authorize this dedicated credential: ") != args.scope:
                parser.exit(1, "request credential issuance cancelled\n")
        if args.bearer_action == "issue-health-probe":
            if not 1 <= args.days <= 30:
                parser.error("probe lifetime must be 1..30 days")
            if input("Type gway-001 to authorize an isolated health probe: ") != "gway-001":
                parser.exit(1, "probe issuance cancelled\n")
        if args.bearer_action == "issue" and getattr(args, "adopt_existing_root", None) is not None:
            if args.scope is not None:
                parser.error("historical adoption is for first operator issuance only")
            if os.geteuid() != 0:
                parser.exit(1, "gway-remote: historical adoption requires root on Watchtower\n")
        from ..mcp_bearer_cli import assume_auth_identity, BearerAdminError
        try:
            assume_auth_identity()
        except BearerAdminError as exc:
            parser.exit(1, "gway-remote: " + str(exc) + "\n")
        from ..mcp_bearer import BearerRegistry
        registry = BearerRegistry("/var/lib/gway-mcp-auth/credentials.sqlite3")
        try:
            if args.bearer_action == "issue":
                if not 1 <= args.days <= 90:
                    parser.error("bearer issue --days must be 1..90")
                if args.scope is None:
                    if args.days > 30:
                        parser.error("operator bearer lifetime must be 1..30 days")
                    options = ({"adopt_existing_root": args.adopt_existing_root}
                               if getattr(args, "adopt_existing_root", None) is not None else {})
                    token = registry.issue_operator(lifetime=args.days * 86400,
                                                    operator_approved=True, **options)
                    principal = registry.operator_identity()[0]
                    print(token)
                    print("Persistent operator ID: " + principal, file=sys.stderr)
                else:
                    print(registry.issue(scope=args.scope, lifetime=args.days * 86400,
                                         operator_approved=(args.scope == "gway:execute" or args.scope in REQUEST_SCOPES)))
                print("Save the credential securely; this value will not be shown again.", file=sys.stderr)
            elif args.bearer_action == "issue-health-probe":
                print(json.dumps(registry.issue_health_probe_pair(lifetime=args.days*86400,operator_approved=True)))
                print("Install privately on gway-001; revoke using parent_id. Never paste credentials into chat.",file=sys.stderr)
            elif not registry.revoke(args.key_id):
                parser.exit(1, "gway-remote: bearer not found or already revoked\\n")
            else:
                print("Bearer revoked")
        except (OSError, ValueError, PermissionError) as exc:
            if str(exc) == "operator_history_ambiguous":
                parser.exit(1, "gway-remote: multiple historical execute roots; no bearer issued. "
                            "Use the existing owner-associated public ID with --adopt-existing-root once.\n")
            parser.exit(1, "gway-remote: local bearer administration unavailable: " + type(exc).__name__ + "\\n")
        return True
    if args.command == "watchtower":
        if getattr(args, "resources_json", False) and args.action != "resources":
            parser.error("--json requires resources")
        from ..watchtower_enrollment import Ledger, Provisioner, SubprocessWireGuard, serve
        from ..wireguard_enrollment_contract import DEVICE
        try:
            if args.read_only_stage:
                if args.action == "status":
                    print(json.dumps({"mode": "read_only_stage", "wireguard_mutation": False}, sort_keys=True))
                    return True
                if args.action != "serve" or not args.public_url or not args.wireguard_endpoint:
                    parser.error("read-only stage only supports serve/status with public endpoint configuration")
                serve(None, host=args.host, port=args.port, public_url=args.public_url,
                      wireguard_endpoint=args.wireguard_endpoint, read_only_stage=True)
                return True
            if os.geteuid() != 0:
                parser.exit(1, "gway-remote: Watchtower administration requires root or sudo\n")
            if args.action == "resources":
                if args.node is not None:
                    parser.error("resources accepts no node")
                from ..watchtower_status import snapshot, display
                report = snapshot()
                print(json.dumps(report) if args.resources_json else display(report))
                return True
            if args.action == "relay-public-key":
                if not args.node:
                    parser.error("watchtower relay-public-key requires a configured node")
                from ..watchtower_relay_public_key import export_public_key
                try:
                    result = export_public_key(args.node)
                except (OSError, ValueError, RuntimeError, TypeError, KeyError):
                    # Do not expose private key locations or exception payloads.
                    parser.exit(1, "gway-remote: relay public key unavailable\n")
                print(json.dumps(result, sort_keys=True))
                return True
            if args.action in ("adopt", "attest"):
                from ..watchtower_settings import adopt_settings
                settings = adopt_settings(args.settings)
                args.ledger = args.ledger or settings["ledger"]
                args.network = args.network or settings["network"]
                args.gateway = args.gateway or settings["gateway"]
                args.config = args.config or settings["config"]
            if not args.ledger or not args.network or not args.gateway:
                parser.error("active Watchtower administration requires --ledger, --network, and --gateway")
            ledger = Ledger(Path(args.ledger), network=args.network, gateway=args.gateway,
                            read_only=args.action in ("adopt", "attest") and args.dry_run)
            if args.action == "adopt":
                if not args.node or not args.public_key or not args.config:
                    parser.error("watchtower adopt requires node, --public-key and --config")
                if not args.attest and args.host_key_file is not None:
                    parser.error("--host-key-file requires --attest for adopt")
                if args.attest and args.host_key_file is None:
                    from ..watchtower_attest import host_key_path
                    args.host_key_file = host_key_path(args.node)
                from ..watchtower_adopt import adopt
                result = adopt(ledger, node=args.node, public_key=args.public_key,
                               config=Path(args.config), dry_run=args.dry_run,
                               host_key_file=args.host_key_file)
                print(json.dumps(result, sort_keys=True))
                return True
            if args.action == "attest":
                if not args.node:
                    parser.error("watchtower attest requires node")
                if args.attest or args.public_key:
                    parser.error("watchtower attest takes neither --attest nor --public-key")
                from ..watchtower_attest import attest, host_key_path
                if args.rotate:
                    if args.host_key is None or args.host_key_file is not None:
                        parser.error("--rotate requires --host-key (not --host-key-file)")
                    from ..watchtower_attest import rotate_verified_host_key, rotation_token_path
                    if args.rotation_token_file is None:
                        args.rotation_token_file = rotation_token_path(args.node)
                    key = sys.stdin.readline().strip() if args.host_key == "-" else args.host_key
                    print(json.dumps(rotate_verified_host_key(ledger, args.node, key,
                        token_file=args.rotation_token_file, dry_run=args.dry_run), sort_keys=True))
                    return True
                if args.host_key is not None and args.host_key_file is not None:
                    parser.error("--host-key and --host-key-file are mutually exclusive")
                if args.host_key is not None:
                    from ..watchtower_attest import provision_host_key
                    key = sys.stdin.readline().strip() if args.host_key == "-" else args.host_key
                    args.host_key_file = provision_host_key(args.node, key, dry_run=args.dry_run)
                if args.host_key_file is None:
                    args.host_key_file = host_key_path(args.node)
                if args.dry_run and args.host_key is not None and not args.host_key_file.is_file():
                    from ..watchtower_attest import validate_public_key, attest_in_transaction
                    from ..watchtower_enrollment import Ledger
                    with ledger._connect() as db:
                        state = attest_in_transaction(db, args.node, validate_public_key(" ".join(key.split()[:2])), dry_run=True)
                    print(json.dumps({"node": args.node, "state": state, "identity_verified": False, "execute_available": False}, sort_keys=True))
                    return True
                if not args.host_key_file.is_file():
                    parser.exit(1, f"gway-remote: verified SSH host key missing: {args.host_key_file}\n"
                                f"On {args.node}, run: gway-remote host-key\n"
                                "Verify the output through an independent trusted channel, then provision "
                                "that public key as a protected file on Watchtower and retry with "
                                "--host-key-file PATH (or the default path). Never trust network discovery alone.\n")
                print(json.dumps(attest(ledger, node=args.node,
                                        host_key_file=args.host_key_file,
                                        dry_run=args.dry_run), sort_keys=True))
                return True
            if args.action == "snapshot":
                print(json.dumps(ledger.inspection_snapshot(), sort_keys=True))
                return True
            if args.action == "invite":
                if not args.device or not DEVICE.fullmatch(args.device):
                    parser.error("watchtower invite requires a valid --device")
                print(json.dumps(ledger.invite(args.device, minutes=args.minutes), sort_keys=True))
                return True
            if args.action == "register":
                if not args.device or not args.public_url:
                    parser.error("watchtower register requires --device and --public-url")
                print(json.dumps(ledger.register(args.device, minutes=args.minutes,
                                                 public_url=args.public_url,
                                                 repair_host_identity=args.repair_host_identity, replace=args.replace), sort_keys=True))
                return True
            if args.action == "revoke-bootstrap":
                if not args.session_id:
                    parser.error("watchtower revoke-bootstrap requires --session-id")
                print(json.dumps({"revoked": ledger.revoke_bootstrap(args.session_id)}, sort_keys=True))
                return True
            if args.action == "revoke-host":
                if not args.device or not DEVICE.fullmatch(args.device):
                    parser.error("watchtower revoke-host requires --device")
                print(json.dumps({"revoked": ledger.revoke_host_identity(args.device)}))
                return True
            if args.action == "rotate-host":
                if not args.device or not DEVICE.fullmatch(args.device):
                    parser.error("watchtower rotate-host requires --device")
                files = (args.prior_host_key_file, args.next_host_key_file, args.rotation_token_file)
                if any(value is None for value in files):
                    parser.error("rotate-host requires both host key files and rotation token file")
                from ..inspection_ssh_trust import trusted_file
                for value in files:
                    trusted_file(value, secret=True)
                prior, following, token = (value.read_text().strip() for value in files)
                transition = ledger.rotate_host_identity(
                    args.device, previous_key=prior, next_key=following,
                    invitation_token=token, authorized=args.authorize_rotation,
                )
                print(json.dumps({"rotated": True, "transition": transition}, sort_keys=True))
                return True
            if args.action == "bootstrap-status":
                print(json.dumps(ledger.bootstrap_status(), sort_keys=True))
                return True
            if args.action == "revoke":
                if not args.invitation_id:
                    parser.error("watchtower revoke requires --invitation-id")
                print(json.dumps({"revoked": ledger.revoke(args.invitation_id)}, sort_keys=True))
                return True
            if args.action == "status":
                print(json.dumps(ledger.status(), sort_keys=True))
                return True
            if not args.config or not args.backup_dir:
                parser.error(f"watchtower {args.action} requires --config and --backup-dir")
            provisioner = Provisioner(ledger, Path(args.config), Path(args.backup_dir), SubprocessWireGuard())
            if args.action == "recover":
                print(json.dumps({"recovered": provisioner.recover()}, sort_keys=True))
                return True
            if not args.public_url or not args.wireguard_endpoint:
                parser.error("watchtower serve requires --public-url and --wireguard-endpoint")
            serve(provisioner, host=args.host, port=args.port, public_url=args.public_url,
                  wireguard_endpoint=args.wireguard_endpoint)
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(1, f"gway-remote: Watchtower operation unavailable: {exc}\n")
        return True
    if args.command == "inspection-host-rotate":
        from ..deployment_policy import INVENTORY
        from ..host_trust import rotate_from_watchtower
        try:
            proc = subprocess.run(
                ["ansible-inventory", "-i", str(INVENTORY), "--host", args.node],
                check=True, capture_output=True, text=True, timeout=15,
            )
            hostvars = json.loads(proc.stdout)
            approved = {args.node} if hostvars.get("remote_inspection_allowed") is True else set()
            if not approved:
                raise ValueError("inspection target not approved")
            changed = rotate_from_watchtower(
                args.node, approved, args.known_hosts,
                authorize_rotation=args.authorize_rotation, ssh_config=args.ssh_config,
            )
        except (ValueError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            parser.exit(1, "gway-remote: host rotation denied: " + type(exc).__name__ + "\n")
        print(json.dumps({"node": args.node, "rotated": changed}, sort_keys=True))
        return True
    if args.command == "inspection-host-pin":
        from ..deployment_policy import INVENTORY
        from ..host_trust import pin_from_watchtower
        try:
            proc = subprocess.run(
                ["ansible-inventory", "-i", str(INVENTORY), "--host", args.node],
                check=True, capture_output=True, text=True, timeout=15,
            )
            hostvars = json.loads(proc.stdout)
            approved = {args.node} if hostvars.get("remote_inspection_allowed") is True else set()
            if not approved:
                raise ValueError("inspection target not approved")
            changed = pin_from_watchtower(
                args.node, approved, args.known_hosts,
                authorize_initial=args.authorize_initial, ssh_config=args.ssh_config,
            )
        except (ValueError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            parser.exit(1, "gway-remote: host pin denied: " + type(exc).__name__ + "\\n")
        print(json.dumps({"node": args.node, "pin_created": changed}, sort_keys=True))
        return True
    if args.command == "host-key":
        from ..wireguard_satellite import _ssh_host_public_key
        try:
            print(_ssh_host_public_key())
        except (OSError, ValueError) as exc:
            parser.exit(1, f"gway-remote: SSH host public key unavailable: {exc}\n")
        return True
    if args.command == "wireguard":
        if args.action == "public-key":
            if args.operation or args.value:
                parser.error("wireguard public-key takes no arguments")
            from ..wireguard_identity import public_key
            try:
                print(public_key())
            except (ValueError, OSError, RuntimeError) as exc:
                parser.exit(1, f"gway-remote: local WireGuard public key unavailable: {exc}\\n")
            return True
        if not args.operation:
            parser.error("wireguard endpoint requires show or set")
        from ..wireguard_endpoint import endpoint, set_endpoint
        if args.operation == "set" and not args.value:
            parser.error("wireguard endpoint set requires an HTTPS origin")
        if args.operation == "show" and args.value:
            parser.error("wireguard endpoint show takes no value")
        try:
            result = set_endpoint(args.value) if args.operation == "set" else endpoint()
        except (ValueError, OSError) as exc:
            parser.exit(1, f"gway-remote: WireGuard endpoint unavailable: {exc}\\n")
        print(json.dumps(result, sort_keys=True))
        return True
    return False
