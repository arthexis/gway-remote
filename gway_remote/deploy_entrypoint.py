"""Internal preflight and verification for the operator's deploy.sh.

The shell retains the existing operator lock and owns Ansible and the
Watchtower supervisor handoff. These helpers never install or activate a
service. The deployment marker remains a local hint, not a controller receipt.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile

# Invoked directly with the system interpreter in isolated mode: import the
# reviewed checkout, not an installed or ambient PYTHONPATH package.
ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from gway_remote.controller_release import installed_package_matches
from gway_remote.node_exec_identity import required_selected_user

CLI = Path("/usr/local/bin/gway-remote")
PACKAGE_ROOT = Path("/opt/gway-remote")
WATCHTOWER_ROOT = Path("/opt/gway-mcp")
WATCHTOWER_LINK = Path("/etc/gway-mcp-gateway/link.env")
WATCHTOWER_UNIT = Path("/etc/systemd/system/gway-mcp-link.service")
PREVIEWS = frozenset(("--check", "-C", "--syntax-check", "--list-hosts",
                      "--list-tasks", "--list-tags", "--help", "-h", "--version"))
LOCAL_FLAGS = frozenset(("-v", "-vv", "-vvv", "-vvvv", "--verbose", "--diff", "-D"))
EXTRA_VARS = frozenset((
    "gway_remote_executor_override", "gway_remote_exec_max_active",
    "gway_remote_minimal_bootstrap", "gway_exec_transport_prepare",
    "gway_exec_relay_public_key", "gway_remote_maintenance_transition",
    "gway_remote_force_cli_repair", "gway_mcp_sources",
    "nm_uplink_provision_plan", "nm_uplink", "nm_uplink_action", "nm_uplink_apply",
))
USAGE = ("Usage: ./deploy.sh [--stage-release | [--check|--syntax-check|"
         "--list-hosts|--list-tasks|--list-tags] [-e VARS] [-v]]")


class DeploymentError(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def validate_extra_vars(value):
    try:
        if value.lstrip().startswith("{"):
            values = json.loads(value)
        else:
            key, sep, val = value.partition("=")
            if not sep or not val or any(ch.isspace() for ch in val):
                raise ValueError("expected JSON object or single key=value")
            values = {key: val}
        if type(values) is not dict or not values or not values.keys() <= EXTRA_VARS:
            raise ValueError("unsupported local deployment extra variable")
    except (ValueError, TypeError):
        raise DeploymentError(
            "Unsupported deployment extra variables; use reviewed local provisioning variables"
        ) from None


def deployment_mode(arguments):
    arguments = tuple(arguments)
    if arguments == ("--stage-release",):
        return "stage"
    mode = "ordinary"
    items = iter(arguments)
    for arg in items:
        if arg in PREVIEWS:
            if mode != "ordinary":
                raise DeploymentError(USAGE)
            mode = "preview"
        elif arg in ("-e", "--extra-vars"):
            value = next(items, None)
            if value is None:
                raise DeploymentError(USAGE)
            validate_extra_vars(value)
        elif arg.startswith("--extra-vars="):
            validate_extra_vars(arg.split("=", 1)[1])
        elif arg not in LOCAL_FLAGS:
            raise DeploymentError(USAGE)
    return mode


def ansible_version(first_line):
    match = re.search(r"(?:core |ansible-playbook )([0-9]+)\.([0-9]+)", first_line)
    return tuple(map(int, match.groups())) if match else None


def preflight(arguments):
    # Syntax errors are diagnosed before touching even the Ansible executable.
    mode = deployment_mode(arguments)
    if os.getuid() == 0:
        raise DeploymentError("Run as the GWAY operator, not root.", 1)
    if not shutil.which("ansible-playbook"):
        raise DeploymentError(
            "ansible-playbook is required; on Ubuntu 22.04 install it with: sudo apt install ansible-core", 1)
    version = None
    try:
        result = subprocess.run(["ansible-playbook", "--version"], check=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, timeout=30)
        version = ansible_version(result.stdout.split("\n", 1)[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if version is None or version < (2, 12):
        detected = ".".join(map(str, version)) if version is not None else "unknown"
        raise DeploymentError(
            f"Ansible Core 2.12 or newer is required (detected: {detected}).\n"
            "On Ubuntu 22.04 use: sudo apt install ansible-core (not the ansible metapackage).", 1)
    return mode


def pending(path):
    return os.path.lexists(path)


def ordinary_profile(arguments):
    """Called only for ordinary mode, after the shell acquires fd 9."""
    if pending(WATCHTOWER_ROOT / ".runtime-transition.json"):
        raise DeploymentError(
            "Unfinished Watchtower runtime transition; explicit recovery required.", 3)
    if pending(PACKAGE_ROOT / ".executor-update.json"):
        raise DeploymentError(
            "Unfinished executor package transaction; explicit installer recovery required.", 3)
    if (os.environ.get("GWAY_REMOTE_SKIP_MCP") == "1"
            or not WATCHTOWER_LINK.is_file() or not WATCHTOWER_UNIT.is_file()):
        return "local"
    try:
        result = subprocess.run(["systemctl", "is-enabled", "gway-mcp-link.service"],
                                check=False, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise DeploymentError("Cannot determine existing Watchtower service state", 3) from None
    state = result.stdout.strip()
    if result.returncode != 0 and state in ("disabled", "masked", "masked-runtime"):
        return "local"
    if result.returncode != 0 or state not in ("enabled", "enabled-runtime"):
        raise DeploymentError("Cannot determine existing Watchtower service state", 3)
    if arguments:
        raise DeploymentError(
            "Watchtower activation requires a no-argument deployment; "
            "use GWAY_REMOTE_SKIP_MCP=1 for explicit local provisioning")
    if os.environ.get("GWAY_REMOTE_DEPLOY_LOCK_INHERITED") == "1":
        raise DeploymentError("Watchtower transaction requires its standalone operator lock", 3)
    return "watchtower"


def verify_node_worker_import():
    """Read installed identity, never fall back to checkout or default UID."""
    try:
        node = subprocess.check_output(["hostname", "-s"], text=True, timeout=15).strip()
        if not re.fullmatch(r"gway-[0-9]+", node):
            return True
        selected = required_selected_user()
        operator = pwd.getpwuid(os.geteuid()).pw_name
        # Isolated interpreter and fixed path prevent a checkout or PYTHONPATH
        # from shadowing the installed receiver. Never write Python caches.
        code = ("import sys; from pathlib import Path; "
                "sys.path.insert(0, '/opt/gway-remote'); "
                "import gway_remote.node_exec_worker as worker; "
                "assert Path(worker.__file__).resolve() == "
                "Path('/opt/gway-remote/gway_remote/node_exec_worker.py').resolve()")
        command = ["/usr/bin/python3", "-I", "-B", "-c", code]
        if selected != operator:
            command = ["sudo", "-n", "-u", selected, *command]
        return subprocess.run(command, cwd="/", stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=60, check=False).returncode == 0
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False


def marker_path():
    return Path(os.environ["HOME"]) / ".local/state/gway-remote/deployed-commit"


def verify_installed_source(revision):
    return installed_package_matches(ROOT, revision)


def can_skip(revision):
    if (pending(PACKAGE_ROOT / ".executor-identity-transition.json")
            or os.environ.get("GWAY_REMOTE_FORCE_CLI_REPAIR") == "1"):
        return False
    try:
        if (marker_path().read_text().rstrip("\n") != revision
                or not os.access(CLI, os.X_OK) or not verify_installed_source(revision)):
            return False
        status = subprocess.run([str(CLI), "status", "--json"], check=True,
                                stdout=subprocess.PIPE, text=True, timeout=60)
        return (json.loads(status.stdout)["schema"] == "gway-remote/status/v1"
                and verify_node_worker_import())
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False


def record_installed_revision(revision):
    """Atomically replace the operator's hint only after exact byte verification."""
    if not verify_installed_source(revision):
        raise DeploymentError("Installed CLI/package does not match committed source", 3)
    marker = marker_path()
    # deploy.sh already validated the parent and holds the existing lock.
    # Direct invocation may not create a deployment state directory.
    descriptor = os.fstat(9)
    lock = (marker.parent / "deploy.lock").lstat()
    if (not stat.S_ISREG(lock.st_mode) or lock.st_uid != os.geteuid()
            or lock.st_mode & 0o077 or lock.st_nlink != 1
            or (descriptor.st_dev, descriptor.st_ino) != (lock.st_dev, lock.st_ino)):
        raise DeploymentError("Deployment lock required for result publication", 3)
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fd, name = tempfile.mkstemp(prefix=".deployed-commit-", dir=marker.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(revision + "\n")
        os.replace(name, marker)
    finally:
        Path(name).unlink(missing_ok=True)


def main(arguments):
    try:
        if not arguments:
            raise DeploymentError(USAGE)
        action, *rest = arguments
        if action == "preflight":
            print(preflight(rest))
        elif action == "ordinary-profile":
            print(ordinary_profile(rest))
        elif action in ("installed-match", "can-skip", "record") and len(rest) == 1:
            if action == "installed-match":
                return 0 if verify_installed_source(rest[0]) else 1
            if action == "can-skip":
                return 0 if can_skip(rest[0]) else 1
            record_installed_revision(rest[0])
        else:
            raise DeploymentError(USAGE)
    except DeploymentError as exc:
        print(exc, file=sys.stderr)
        return exc.code
    except OSError as exc:
        # Publication failures are not successful deployment evidence.
        print(f"Deployment helper failed: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
