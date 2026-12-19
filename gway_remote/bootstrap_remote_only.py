"""Pinned local remote-only managed provisioning; no Collector or provider setup."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from urllib.request import Request, build_opener

from .remote_only_contract import NAMESPACE, PROFILE, STAGES, proof_message, supports_node
from .wireguard_satellite import NoRedirect, _identity, _run, _validate_ssh_host_public_key, read_executor_policy

ROOT = Path(__file__).resolve().parents[1]


def sign(message):
    key = Path("/etc/ssh/ssh_host_ed25519_key")
    info = key.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("existing private host key required")
    return subprocess.run(
        ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE],
        input=message, capture_output=True, check=True, timeout=10,
    ).stdout.decode("ascii")


def post(secret, device, public_key, revision, *, complete=False):
    stages = list(STAGES) if complete else []
    message = proof_message(secret, device, public_key, revision, stages, complete=complete)
    body = {"device": device, "public_key": public_key, "profile": PROFILE,
            "revision": revision, "stages": stages, "signature": sign(message)}
    suffix = "complete" if complete else "relay"
    request = Request("https://register.gelectriic.com/v1/bootstrap/" + secret + "/" + suffix,
                      data=json.dumps(body).encode("ascii"),
                      headers={"Content-Type": "application/json"}, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=60 if complete else 20) as response:
        raw = response.read(4097)
        if response.status != 200 or len(raw) > 4096:
            raise RuntimeError("remote-only request rejected")
    return json.loads(raw)


def read_token(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise PermissionError("private root session file required")
        secret = stream.read(129).decode("ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret):
        raise ValueError("invalid session")
    return secret


def converge(device, secret, revision):
    if os.geteuid() != 0 or not supports_node(device) or _run("hostname", "-s") != device:
        raise PermissionError("remote-only requires the intended root console")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("invalid remote-only revision")
    for directory in (ROOT, ROOT.parent):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("unsafe reviewed source directory")
    if (_run("git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD") != revision
            or _run("git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("remote-only source mismatch")
    config = Path("/etc/wireguard/gway.conf")
    info = config.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe existing tunnel")
    _, public, existing = _identity(config)
    if (existing is None or f"# GWAY Remote Device = {device}" not in existing.splitlines()
            or _run("wg", "show", "gway", "public-key") != public):
        raise ValueError("existing active tunnel required")
    operator = read_executor_policy()
    if not operator or operator in ("root", "gway-relay"):
        raise PermissionError("persisted executor identity required")
    result = post(secret, device, public, revision)
    if not isinstance(result, dict) or set(result) != {"relay_public_key"}:
        raise ValueError("invalid relay response")
    relay_key = _validate_ssh_host_public_key(result["relay_public_key"])
    variables = json.dumps({"bootstrap_node": device, "bootstrap_revision": revision,
                            "gway_remote_exec_run_user": operator,
                            "gway_exec_relay_public_key": relay_key})
    # The reviewed checkout and environment are root-controlled. Neither the
    # session nor private material is passed to Ansible or to the executor.
    subprocess.run(
        ["/usr/bin/ansible-playbook", "-i", "localhost,",
         str(ROOT / "ansible/remote-only-bootstrap.yml"), "-e", variables],
        cwd=str(ROOT), check=True, timeout=600,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "ANSIBLE_NOCOLOR": "1"},
    )
    receipt = post(secret, device, public, revision, complete=True)
    expected = {"complete": True, "profile": PROFILE, "revision": revision,
                "stages": list(STAGES), "local_setup_reported": True,
                "transport_verified": True, "execution_eligible": True,
                "remote_execution_verified": False}
    if receipt != expected:
        raise RuntimeError("remote-only completion rejected")
    print("Remote-only setup reported and restricted transport admitted; terminal execution verification remains separate.")


def main():
    parser = argparse.ArgumentParser(description="Converge pinned remote-only management")
    parser.add_argument("--device", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        converge(args.device, read_token(args.token_file), args.revision)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, "remote-only provisioning failed: " + type(exc).__name__ + "\n")


if __name__ == "__main__":
    main()
