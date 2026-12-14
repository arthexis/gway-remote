"""Coordinate exact-main installations with an orchestration-only parallel lane."""
from concurrent.futures import ThreadPoolExecutor
import os
import ast
import json
import secrets
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryFile
from threading import Lock

HERE = Path(__file__).resolve().parent
SHA = re.compile(r"[0-9a-f]{40}")
WORKFLOW = ".github/workflows/deploy-backend.yml"
COORDINATOR = "scripts/deploy-backend-pair.py"
OUTPUT_LOCK = Lock()
SAFE = frozenset({
    WORKFLOW, COORDINATOR,
    "scripts/deploy-backend-base.sh", "scripts/deploy-backend-local.sh",
    "scripts/deploy-backend-watchtower.sh", "scripts/deploy-backend-verify.sh",
    "tests/deployment/test_deploy_backend_pair.py",
    "tests/deployment/test_deploy_workflow.py",
    "tests/deployment/test_immutable_stage_contract.py",
    "tests/deployment/test_deploy_impact.py",
    "tests/test_gway001_mcp_autodeploy.py",
    "tests/infrastructure/test_appliance_interleaving_p2.py",
    "tests/infrastructure/test_workflow_separation.py",
    "tests/deployment/test_watchtower_auto_deploy.py",
    "docs/operations/backend-deployment.md",
})


def orchestration_only(changed):
    # Do not infer mixed-version compatibility from an arbitrary runtime diff.
    paths = set(changed)
    return bool(paths & {WORKFLOW, COORDINATOR}) and paths <= SAFE


def install_pair(run, watchtower, parallel):
    if not watchtower:
        return {"local": run("local")}
    if parallel:
        with ThreadPoolExecutor(max_workers=2) as pool:
            local, remote = (pool.submit(run, phase) for phase in ("local", "watchtower"))
            statuses = {"local": local.result(), "watchtower": remote.result()}
    else:
        # Preserve the existing behavior: try Watchtower even if local failed.
        statuses = {phase: run(phase) for phase in ("local", "watchtower")}
    if not any(statuses.values()):
        statuses["verify"] = run("verify")
    return statuses


def gate_version(path):
    """Read the literal capability, never import a candidate as root."""
    if not path.exists():
        return 0
    tree = ast.parse(path.read_text())
    versions = [ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "GATE_CAPABILITY_VERSION"
                    for t in node.targets)]
    if not versions:
        return 1
    if len(versions) != 1 or type(versions[0]) is not int or versions[0] < 2:
        raise ValueError("invalid executor gate capability")
    return versions[0]


ACTIVE_GATE = Path("/opt/gway-remote/gway_remote/node_exec_update_gate.py")


def first_activation():
    target = HERE.parent / "gway_remote/node_exec_update_gate.py"
    return gate_version(target) >= 3 and gate_version(ACTIVE_GATE) < 3


# Fixed operator route, existing gateway account and primary admission ledger.
# The token is an ownership identifier, not authentication. Never log it.
GATE_PROGRAM = """
import json, os, pwd, re, stat, sys
from pathlib import Path
operation, token, expected = sys.argv[1:]
assert operation in ("freeze", "status", "thaw")
assert re.fullmatch("[0-9a-f]{32}", token)
assert pwd.getpwuid(os.geteuid()).pw_name == "gway-mcp-gateway"
root = Path("/opt/gway-mcp/current").resolve(strict=True)
assert root.parent == Path("/opt/gway-mcp/releases")
assert re.fullmatch("[0-9a-f]{40}", root.name)
assert expected == "-" or root.name == expected
for path in (root, root.parent, root.parent.parent, root/"gway_remote"):
    info = path.stat()
    assert stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
sys.path.insert(0, str(root))
from gway_remote.watchtower_exec_transport import RequestLedger
ledger = RequestLedger()
if operation == "freeze":
    report = ledger.freeze_for_legacy_transition(token, profile_aware=True)
elif operation == "status":
    report = ledger.transition_status(token, profile_aware=True)
else:
    ledger.thaw_admission(token, profile_aware=True)
    report = {"thawed": True}
print(json.dumps({"revision": root.name, **report}))
"""


def gateway_gate(operation, token, revision="-"):
    if (operation not in ("freeze", "status", "thaw")
            or not re.fullmatch(r"[0-9a-f]{32}", token)
            or (revision != "-" and not SHA.fullmatch(revision))):
        raise ValueError("invalid gateway gate request")
    command = ("sudo -n -H -u gway-mcp-gateway /usr/bin/python3 -B -I - "
               + operation + " " + token + " " + revision)
    result = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
        "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
        "gelectriic.com", command], input=GATE_PROGRAM, text=True,
        capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise RuntimeError("Watchtower admission gate operation failed")
    report = json.loads(result.stdout)
    if not SHA.fullmatch(report.get("revision", "")):
        raise RuntimeError("invalid gateway gate response")
    if revision != "-" and report["revision"] != revision:
        raise RuntimeError("gateway generation changed")
    if report.get("thawed" if operation == "thaw" else "profile_rollback_ready") is not True:
        raise RuntimeError("Watchtower transition evidence incomplete")
    return report


def guarded_first_activation(run, watchtower, *, gateway=gateway_gate,
                             active_version=lambda: gate_version(ACTIVE_GATE)):
    """Keep old dispatchers behind the existing gateway gate during cutover.

    The caller is the existing serialized backend workflow. Local trusted
    operator routes must be quiesced as documented; this gate cannot prevent
    arbitrary direct commands by the installation owner.
    """
    token = secrets.token_hex(16)
    # On lost acknowledgement or later failure, do not guess whether the
    # ledger is frozen, nor release an admission gate we cannot verify.
    try:
        frozen = gateway("freeze", token)
        revision = frozen["revision"]
        gateway("status", token, revision)
        result = run("local")
        if result != 0:
            return {"legacy-local": result}
        if active_version() < 3:
            raise RuntimeError("local package did not activate the new admission gate")
        gateway("status", token, revision)
        gateway("thaw", token, revision)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print("Legacy admission window unconfirmed; inspect existing Watchtower gate "
              "and local installer journal before explicit recovery.", flush=True)
        return {"legacy-admission": 1}
    results = {"local": 0}
    if watchtower:
        results["watchtower"] = run("watchtower")
        if results["watchtower"] == 0:
            results["verify"] = run("verify")
    return results


def run_phase(phase):
    with OUTPUT_LOCK:
        print(f"Starting {phase}", flush=True)
    # OpenSSH may set O_NONBLOCK on its inherited stdout/stderr. Inherited
    # descriptors in sibling processes would share the same open file
    # descriptions, so a concurrent Ansible process could see the flag.
    # Supply each phase a private blocking file and separately opened stdin.
    try:
        with TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as output:
            code = subprocess.run(
                ["bash", str(HERE / f"deploy-backend-{phase}.sh")],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                check=False,
            ).returncode
            with OUTPUT_LOCK:
                output.seek(0)
                while chunk := output.read(64 * 1024):
                    sys.stdout.write(chunk)
                sys.stdout.flush()
    except OSError:
        code = 125
    with OUTPUT_LOCK:
        print(f"Finished {phase}: exit {code}", flush=True)
    return code


def main():
    before, head = os.environ["PUSH_BEFORE"], os.environ["GITHUB_SHA"]
    watch = os.environ["WATCHTOWER_DEPLOY"]
    if (not all(SHA.fullmatch(sha) and sha != "0" * 40 for sha in (before, head))
            or before == head or watch not in ("true", "false")
            or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != head):
        raise SystemExit("invalid deployment identity")
    subprocess.run(["git", "merge-base", "--is-ancestor", before, head], check=True)
    paths = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", before, head, "--"])
    if not paths.endswith(b"\0"):
        raise SystemExit("unverified change set")
    legacy = first_activation()
    parallel = (not legacy and watch == "true" and orchestration_only(paths[:-1].decode().split("\0"))
                and run_phase("base") == 0)
    print(f"Deployment mode: {'parallel' if parallel else 'sequential'}", flush=True)
    results = (guarded_first_activation(run_phase, watch == "true") if legacy
               else install_pair(run_phase, watch == "true", parallel))
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
        out.write(f"Revision: `{head}`\nMode: {'parallel' if parallel else 'sequential'}\n\n")
        for phase, status in results.items():
            out.write(f"- {phase}: {'passed' if status == 0 else f'failed (exit {status})'}\n")
        if watch == "true" and "verify" not in results:
            out.write("- joint verification: not run because an installation failed\n")
    return int(any(results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
