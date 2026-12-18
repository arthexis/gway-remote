"""Coordinate exact-main installations with an orchestration-only parallel lane."""
from concurrent.futures import ThreadPoolExecutor
import os
import ast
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
    if first_activation():
        raise SystemExit("legacy broker requires explicit owner maintenance transition")
    parallel = (watch == "true" and orchestration_only(paths[:-1].decode().split("\0"))
                and run_phase("base") == 0)
    if sys.argv[1:] == ["--plan"]:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
            out.write(f"parallel={'true' if parallel else 'false'}\n")
        return 0
    if sys.argv[1:]:
        raise SystemExit("unknown deployment coordinator argument")
    print(f"Deployment mode: {'parallel' if parallel else 'sequential'}", flush=True)
    results = install_pair(run_phase, watch == "true", parallel)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
        out.write(f"Revision: `{head}`\nMode: {'parallel' if parallel else 'sequential'}\n\n")
        for phase, status in results.items():
            out.write(f"- {phase}: {'passed' if status == 0 else f'failed (exit {status})'}\n")
        if watch == "true" and "verify" not in results:
            out.write("- joint verification: not run because an installation failed\n")
    return int(any(results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
