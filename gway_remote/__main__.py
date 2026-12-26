"""Constrained local workload executor for the gway-remote runner."""
import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from .reconcile import TARGETS as DEPLOYMENT_TARGETS

ALLOWED_REPOSITORY = "arthexis/ocpp-csms"
REPORTS_REPOSITORY = "arthexis/ocpp-reports"
LCD_REPOSITORY = "arthexis/gway-lcd-sound"
AGENT_REPOSITORY = "arthexis/gway-agent-ops"
KIOSK_REPOSITORY = "arthexis/gway-ap-kiosk"
RFID_REPOSITORY = "arthexis/gway-rfid"
BASTION_REPOSITORY = "arthexis/gway-bastion"
TASKS = ("system-health", "lcd-sound-deploy", "ocpp-csms-deploy", "ocpp-reports-deploy", "agent-ops-deploy", "ap-kiosk-deploy", "rfid-deploy", "bastion-deploy")


def validate(task: str, repository: str = "", sha: str = "") -> None:
    if task not in TASKS:
        raise ValueError("Unknown task")
    if task == "system-health":
        if repository or sha:
            raise ValueError("Health task takes no repository or sha")
        return
    expected = {"lcd-sound-deploy": LCD_REPOSITORY,
                "agent-ops-deploy": AGENT_REPOSITORY,
                "ap-kiosk-deploy": KIOSK_REPOSITORY,
                "rfid-deploy": RFID_REPOSITORY,
                "bastion-deploy": BASTION_REPOSITORY,
                "ocpp-reports-deploy": REPORTS_REPOSITORY}.get(task, ALLOWED_REPOSITORY)
    # A task admits exactly its reviewed full repository or canonical short
    # selector, not an arbitrary owner's repository with the same basename.
    if repository not in (expected, expected.split("/", 1)[1]):
        raise ValueError("Repository not allowed")
    if len(sha) != 40 or not all(c in "0123456789abcdefABCDEF" for c in sha):
        raise ValueError("A 40-character commit SHA is required")


def run(task: str, repository: str = "", sha: str = "") -> None:
    validate(task, repository, sha)
    if task == "system-health":
        print(json.dumps({
            "node": platform.node(),
            "machine": platform.machine(),
            "system": platform.system(),
            "python": platform.python_version(),
        }, sort_keys=True))
        return

    if task in ("lcd-sound-deploy", "ocpp-csms-deploy", "ocpp-reports-deploy", "agent-ops-deploy", "ap-kiosk-deploy", "rfid-deploy", "bastion-deploy"):
        from .best_effort import manual_execute
        from .github_state import GitHub
        installer = {
            "lcd-sound-deploy": deploy_lcd_sound,
            "ocpp-csms-deploy": deploy_csms,
            "ocpp-reports-deploy": deploy_reports,
            "agent-ops-deploy": deploy_agent_ops,
            "ap-kiosk-deploy": deploy_ap_kiosk,
            "rfid-deploy": deploy_rfid,
            "bastion-deploy": deploy_bastion,
        }[task]
        name = {"lcd-sound-deploy": "gway-lcd-sound",
                "ocpp-csms-deploy": "ocpp-csms",
                "ocpp-reports-deploy": "ocpp-reports",
                "agent-ops-deploy": "gway-agent-ops",
                "ap-kiosk-deploy": "gway-ap-kiosk",
                "rfid-deploy": "gway-rfid",
                "bastion-deploy": "gway-bastion",
                }[task]
        print(json.dumps(manual_execute(GitHub(), name, sha, installer), sort_keys=True))
        return

    raise ValueError("Unknown task")


def deploy_csms(sha: str) -> None:
    """Persistently deploy the approved CSMS main commit via its canonical Ansible wrapper.

    The upstream deployer owns incumbent traffic detection and cutover.
    The upstream deployer owns incumbent traffic detection and cutover.
    """
    with tempfile.TemporaryDirectory(prefix="csms-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/ocpp-csms.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("Checkout SHA mismatch")
        # Never bypass the canonical deployment safety checks or invoke as root.
        subprocess.run(["sh", "./deploy.sh"], cwd=source, check=True, timeout=900)


def _reports_installed_role() -> str:
    """Require the persisted role before Reports owner deployment."""
    marker = Path("/opt/ocpp-reports/role")
    if marker.is_symlink() or not marker.is_file():
        raise RuntimeError("Reports role is not installed; explicit owner preflight required")
    try:
        role = marker.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("Reports role preflight unavailable") from exc
    if role not in ("terminal", "satellite", "watchtower", "control"):
        raise RuntimeError("Reports role preflight invalid")
    return role


def deploy_reports(sha: str) -> None:
    """Deploy pinned Reports main through its canonical wrapper."""
    role = _reports_installed_role()  # Never silently bootstrap the terminal role.
    with tempfile.TemporaryDirectory(prefix="reports-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/ocpp-reports.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("Reports checkout SHA mismatch")
        subprocess.run(["bash", "./deploy.sh", "--" + role], cwd=source, check=True, timeout=900)


def deploy_agent_ops(sha: str, *, before_install=None, verify_live=False) -> str | None:
    """Deploy pinned Agent Ops through its canonical, owner-managed wrapper.

    Remote does not build virtualenvs or switch the agent executable. The owner
    installer serializes activation, maintains rollback links and verifies the
    installed entrypoint. Remote independently verifies the resulting command.
    """
    with tempfile.TemporaryDirectory(prefix="agent-ops-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/gway-agent-ops.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("Agent Ops checkout SHA mismatch")
        if not (source / "deploy.sh").is_file():
            raise RuntimeError("Agent Ops canonical deploy.sh unavailable")
        if before_install is not None:
            before_install()
        command = ["sh", "./deploy.sh", "--expected-sha", sha.lower()]
        if verify_live:
            evidence = subprocess.run(command + ["--verify-live-mcp"], cwd=source,
                                      check=True, timeout=600, stdout=subprocess.PIPE, text=True)
            try:
                receipt = json.loads(evidence.stdout)
                if (not isinstance(receipt, dict) or receipt.get("installed_sha") != sha.lower()
                        or receipt.get("live_mcp_sha") != sha.lower()):
                    raise ValueError("wrong release")
            except ValueError as exc:
                raise RuntimeError("AgentOps MCP active revision not verified") from exc
        else:
            subprocess.run(command, cwd=source, check=True, timeout=600)
        entry = _verify_agent_ops_release(sha, Path.home())
        for option in ("--help", "--version"):
            subprocess.run([str(entry), option], check=True, timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        return sha.lower() if verify_live else None

def _verify_agent_ops_release(sha: str, home: Path) -> Path:
    """Check owner-managed activation without changing either release pointer."""
    root = home / ".local/share/gway-agent-ops"
    active = root / "current"
    release = root / "releases" / sha.lower()
    entry = home / ".local/bin/agent"
    try:
        if release.is_symlink() or not release.is_dir():
            raise RuntimeError("Agent Ops approved release is not an immutable directory")
        if not active.is_symlink() or active.resolve(strict=True) != release:
            raise RuntimeError("Agent Ops active release does not match approved SHA")
        if not entry.is_symlink() or entry.resolve(strict=True) != release / "bin/agent":
            raise RuntimeError("Agent Ops installed command does not match approved SHA")
        for name in ("agent", "agent-mcp"):
            exe = active / "bin" / name
            if (exe.is_symlink() or not exe.is_file() or not os.access(exe, os.X_OK)
                    or exe.resolve(strict=True) != release / "bin" / name):
                raise RuntimeError("Agent Ops active release lacks a verified executable")
    except (OSError, ValueError) as exc:
        raise RuntimeError("Agent Ops active release could not be verified") from exc
    return entry


def deploy_ap_kiosk(sha: str) -> None:
    """Deploy the pinned kiosk main revision via its standalone Ansible wrapper."""
    with tempfile.TemporaryDirectory(prefix="ap-kiosk-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/gway-ap-kiosk.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("AP kiosk checkout SHA mismatch")
        subprocess.run(["bash", "./deploy.sh"], cwd=source, check=True, timeout=600)
        # Reuse the owner's immutable staging entrypoint; do not activate a second time.
        subprocess.run(["bash", "./deploy.sh", "--stage-release"],
                       cwd=source, check=True, timeout=600)


def deploy_rfid(sha: str) -> None:
    """Deploy the approved RFID release using its canonical Ansible wrapper."""
    with tempfile.TemporaryDirectory(prefix="rfid-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/gway-rfid.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("RFID checkout SHA mismatch")
        subprocess.run(["sh", "./deploy.sh"], cwd=source, check=True, timeout=900)



def deploy_bastion(sha: str) -> None:
    """Stage Bastion only; never switch active security commands or services."""
    with tempfile.TemporaryDirectory(prefix="bastion-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/gway-bastion.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("Bastion checkout SHA mismatch")
        subprocess.run(["bash", "./deploy.sh"], cwd=source, check=True, timeout=900)
        revision = Path("/opt/gway-bastion/releases") / sha / "REVISION"
        if not revision.is_file() or revision.is_symlink() or revision.read_text().strip() != sha:
            raise RuntimeError("Bastion staged revision cannot be verified")
        print("Bastion release staged only; active runtime unchanged", flush=True)



def deploy_aeon_mud(sha: str) -> None:
    """Install the reviewed aeon-mud console CLI on gway-001 only.

    Its owner Ansible deployment enforces local host identity, the installed
    operator user, SHA pinning and immutable-release activation/rollback.
    No process, service or scheduled game session is started.
    """
    with tempfile.TemporaryDirectory(prefix="aeon-mud-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/aeon-mud.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("aeon-mud checkout SHA mismatch")
        if not (source / "deploy.sh").is_file():
            raise RuntimeError("aeon-mud canonical deploy.sh unavailable")
        subprocess.run(["sh", "./deploy.sh", "--expected-sha", sha.lower()],
                       cwd=source, check=True, timeout=600)
        from .status import installed_revision
        if installed_revision("aeon-mud") != sha.lower():
            raise RuntimeError("aeon-mud installed revision does not match pinned SHA")
        executable = Path.home() / ".local/bin/aeon-mud"
        subprocess.run([str(executable), "--help"], check=True, timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def user_systemd_env() -> dict[str, str]:
    """Locate the persistent user's systemd bus in a non-login runner service."""
    runtime = Path(f"/run/user/{os.getuid()}")
    bus = runtime / "bus"
    if not bus.is_socket():
        raise RuntimeError(f"User systemd bus unavailable: {bus}")
    return {**os.environ, "XDG_RUNTIME_DIR": str(runtime),
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}"}


def deploy_lcd_sound(sha: str) -> None:
    """Deploy only the server-authorized main SHA, never untrusted PR code.

    Keep the existing observer in shadow mode; do not enable or start it.
    """
    validate("lcd-sound-deploy", LCD_REPOSITORY, sha)
    sha = sha.lower()
    with tempfile.TemporaryDirectory(prefix="lcd-sound-deploy-") as directory:
        source = Path(directory) / "source"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                        "https://github.com/arthexis/gway-lcd-sound.git", str(source)],
                       check=True, timeout=180)
        subprocess.run(["git", "-C", str(source), "checkout", "--detach", sha],
                       check=True, timeout=60)
        actual = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                         text=True, timeout=20).strip()
        if actual.lower() != sha.lower():
            raise ValueError("Checkout SHA mismatch")
        unit = source / "scripts/deploy/systemd/user/gway-app-observer.service"
        if unit.exists() and (
            "ExecStart=%h/.local/bin/gway-app-observer --notification-mode shadow --no-processes"
            not in unit.read_text(encoding="utf-8")
        ):
            raise ValueError("LCD Sound observer unit must remain shadow-only")
        env = {**os.environ, "PYTHONPATH": str(source / "scripts/gway")}
        subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/"],
                       cwd=source, env=env, check=True, timeout=600)
        from .lcd_sound_deploy import converge
        converge(source, sha, user_systemd_env())



def main() -> None:
    if sys.argv[1:2] == ["broker-generation"]:
        from .broker_generation import main as generation_main
        raise SystemExit(generation_main(sys.argv[2:]))
    if sys.argv[1:] == ["box-rehearsal-owner"]:
        from .box_rehearsal import owner
        raise SystemExit(owner())
    if sys.argv[1:2] == ["broker-history"]:
        from .broker_history import main as history_main
        raise SystemExit(history_main(sys.argv[2:]))
    if sys.argv[1:2] == ["agentops-status-channel"]:
        from .agentops_status_channel import worker_main
        raise SystemExit(worker_main(sys.argv[2:]))
    if sys.argv[1:2] == ["observer-renew"]:
        from .observer_provision import main as observer_renew
        raise SystemExit(observer_renew(sys.argv[2:]))
    if sys.argv[1:2] == ["lcd-renew-prepare"]:
        from .lcd_renew_prepare import main as lcd_renew_prepare
        raise SystemExit(lcd_renew_prepare(sys.argv[2:]))
    if sys.argv[1:2] == ["bearer-renewal"]:
        from .bearer_renewal_execute import cli
        raise SystemExit(cli(sys.argv[2:]))
    if sys.argv[1:2] == ['probe-provision']:
        from .probe_provision import main as provision_main
        raise SystemExit(provision_main(sys.argv[2:]))
    if sys.argv[1:2] == ["request"]:
        from .operator_requests_cli import main as request_main
        raise SystemExit(request_main(sys.argv[2:]))
    if sys.argv[1:2] == ["request-mcp"]:
        from .operator_requests_mcp import main as request_mcp
        raise SystemExit(request_mcp(sys.argv[2:]))
    if sys.argv[1:2] == ["notify"]:
        from .notify_cli import main as notify_main
        raise SystemExit(notify_main(sys.argv[2:]))
    if sys.argv[1:2] == ["feed-provision"]:
        from .activity_feed_provision import main as provision_main
        raise SystemExit(provision_main(sys.argv[2:]))
    if sys.argv[1:2] == ["feed-maintenance"]:
        from .activity_feed_maintenance import main as maintenance_main
        raise SystemExit(maintenance_main(sys.argv[2:]))
    # Standalone alias and explicit subcommand share the same implementation.
    if Path(sys.argv[0]).name == "feed" or sys.argv[1:2] == ["feed"]:
        from .activity_feed_cli import main as feed_main
        argv = sys.argv[1:] if Path(sys.argv[0]).name == "feed" else sys.argv[2:]
        raise SystemExit(feed_main(argv))
    # Internal restricted adapter; intentionally not part of public argparse help.
    if len(sys.argv) >= 3 and sys.argv[1] == "--lcd-sound-bridge":
        from .lcd_sound_bridge import main as bridge_main
        raise SystemExit(bridge_main(sys.argv[2:]))
    from .cli.registry import build_parser, dispatch
    parser = build_parser(TASKS, DEPLOYMENT_TARGETS)
    args = parser.parse_args()
    dispatch(args, parser, run_task=run, deployers={
        "ocpp-csms": deploy_csms, "ocpp-reports": deploy_reports,
        "gway-lcd-sound": deploy_lcd_sound, "gway-agent-ops": deploy_agent_ops,
        "gway-ap-kiosk": deploy_ap_kiosk, "gway-rfid": deploy_rfid,
        "gway-bastion": deploy_bastion, "aeon-mud": deploy_aeon_mud,
    })


if __name__ == "__main__":
    main()
