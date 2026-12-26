"""Converge LCD/Sound through the provider's pinned Ansible lifecycle."""
import json
import re
import secrets
from .appliance_publication import append, sync
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

from .mcp_installed_providers import discover_installed_providers
from .public_sound import PLAYER, promote


def _provider(root):
    """Only an existing root-installed broker declaration permits publication."""
    for entry in discover_installed_providers():
        if entry.source_id != "lcd_sound":
            continue
        if not entry.enabled or not entry.deployment:
            raise RuntimeError("LCD Sound provider needs an operator-provisioned broker")
        pin = entry.deployment["revision"]
        checkout = root / "checkouts" / pin
        executable = root / "mcp-releases" / entry.revision / "scripts/gway/lcd-sound-mcp"
        if (entry.executable != str(executable) or entry.argv != (str(executable),)
                or entry.deployment["checkout"] != str(checkout)
                or entry.deployment["runner"] != str(checkout / "broker-deploy.sh")):
            raise RuntimeError("Unexpected LCD Sound provider or broker path")
        return entry.revision, pin
    return None


def _checkout(source, root, sha):
    """Never publish the temporary pytest tree or overwrite a referenced checkout."""
    parent = root / "checkouts"
    if parent.resolve() != parent:
        raise ValueError("Unsafe LCD Sound checkout directory")
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = parent.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError("Unsafe LCD Sound checkout ownership or permissions")
    target = parent / sha
    if target.is_symlink():
        raise ValueError("Linked LCD Sound checkout")
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=parent) as temp:
            staged = Path(temp) / "source"
            subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", "--no-checkout",
                            str(source), str(staged)], check=True, timeout=90)
            subprocess.run(["git", "remote", "set-url", "origin",
                            "https://github.com/arthexis/gway-lcd-sound.git"],
                           cwd=staged, check=True, timeout=20)
            subprocess.run(["git", "checkout", "--quiet", "--detach", sha],
                           cwd=staged, check=True, timeout=60)
            staged.rename(target)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=target, text=True, timeout=30).strip()

    if (target.stat().st_uid != os.geteuid() or target.stat().st_mode & 0o022
            or not (target / ".git").is_dir() or (target / ".git").is_symlink()
            or git("rev-parse", "HEAD") != sha or git("rev-parse", "--abbrev-ref", "HEAD") != "HEAD"
            or git("status", "--porcelain", "--untracked-files=all")):
        raise RuntimeError("Expected clean detached LCD Sound checkout at " + sha)
    return target


def _renderer(env):
    state = subprocess.check_output(
        ["systemctl", "--user", "show", "lcd-lockfile.service", "-p", "ActiveState", "-p", "MainPID",
         "-p", "InvocationID", "-p", "KillMode", "-p", "ControlGroup", "-p", "Job"],
        text=True, env=env, timeout=15)
    fields = dict(line.split("=", 1) for line in state.splitlines() if "=" in line)
    if fields.get("Job") or fields.get("KillMode") not in ("control-group", "mixed"):
        raise RuntimeError("LCD renderer transition unverified")
    if fields.get("ActiveState") == "inactive" and fields.get("MainPID") == "0" and not fields.get("ControlGroup"):
        return None
    if fields.get("ActiveState") != "active" or int(fields["MainPID"]) <= 0:
        raise RuntimeError("LCD renderer is not in a stable state")
    group = fields["ControlGroup"]
    pid = int(fields["MainPID"])
    if (not re.fullmatch("[a-f0-9]{32}", fields["InvocationID"])
            or not group.startswith("/") or not group.endswith("/lcd-lockfile.service")
            or ".." in group.split("/")
            or Path(f"/proc/{pid}/cgroup").read_text().splitlines() != ["0::" + group]):
        raise RuntimeError("LCD renderer identity unverified")
    procs = Path("/sys/fs/cgroup" + group)
    if (any(child.is_dir() for child in procs.iterdir())
            or (procs / "cgroup.procs").read_text().split() != [str(pid)]):
        raise RuntimeError("LCD renderer has unverified descendants")
    return pid, fields["InvocationID"], procs.stat().st_ino


def converge(source, sha, env):
    if len(sha) != 40 or any(char not in "0123456789abcdef" for char in sha):
        raise ValueError("Expected a pinned LCD Sound SHA")
    home = Path.home()
    root = home / ".local/share/gway-lcd-sound"
    owner_lock = runpy.run_path(str(source / "scripts/deployment_lock.py"))["owner_lock"]
    with owner_lock(home):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.resolve(strict=True) != root or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o022:
            raise RuntimeError("Unsafe LCD deployment root")
        provisioned = _provider(root) is not None
        nonce = secrets.token_hex(16)
        pending = root / (".renderer-" + nonce + ".pending")
        before = _renderer(env)
        intent = dict(nonce=nonce, revision=sha, before=before, unit="lcd-lockfile.service",
                      uid=os.getuid(), node=os.uname().nodename,
                      boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip())
        append(pending, json.dumps(intent, sort_keys=True).encode())
        target = _checkout(source, root, sha)
        changing = (root / "current").resolve() != root / "releases" / sha[:12]
        script = "broker-deploy.sh" if provisioned else "deploy.sh"
        subprocess.run(["/bin/sh", str(target / script)], cwd=target, env=env,
                       check=True, timeout=600)
        subprocess.run(["/bin/sh", str(target / "deploy.sh"), "--verify"],
                       cwd=target, env=env, check=True, timeout=90)
        if _provider(root) != ((sha, sha) if provisioned else None):
            raise RuntimeError("LCD Sound provider and broker did not converge")
        subprocess.run(["systemctl", "--user", "daemon-reload"], env=env, check=True, timeout=20)
        after = _renderer(env)
        if (before is None) != (after is None) or (changing and before and before == after):
            raise RuntimeError("LCD renderer did not follow release activation")
    # The root helper takes its own exclusive flock and validates current
    # under that lock. Never wait for it while holding the owner's lock.
    checksum = promote(sha)
    with owner_lock(home):
        release = root / "releases" / sha[:12]
        if ((root / "current").resolve(strict=True) != release
                or PLAYER.resolve(strict=True) != release / "scripts/gway/sound.sh"
                or _provider(root) != ((sha, sha) if provisioned else None)
                or _renderer(env) != after):
            raise RuntimeError("LCD Sound deployment changed during public sound promotion")
        if json.loads(pending.read_bytes()) != json.loads(json.dumps(intent)):
            raise RuntimeError("LCD deployment intent changed")
        append(pending.with_suffix(".settled"), json.dumps(dict(operation=nonce, after=after,
                                                    sha256=checksum, revision=sha), sort_keys=True).encode())
        pending.rename(pending.with_suffix(".intent"))
        sync(root)
        print(f"Public sound player: sha256={checksum} release={sha}")
