"""Coordinate exact-main installations with an orchestration-only parallel lane."""
import os
import ast
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SHA = re.compile(r"[0-9a-f]{40}")
WORKFLOW = ".github/workflows/deploy-backend.yml"
COORDINATOR = "scripts/deploy-backend-pair.py"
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


def manual_plan():
    """Multiple queued merges have no trustworthy push baseline; use sequential."""
    head = os.environ["GITHUB_SHA"]
    if (not SHA.fullmatch(head) or head == "0" * 40
            or (os.environ.get("REQUESTED_MODE", "deploy"), os.environ["WATCHTOWER_DEPLOY"])
            not in (("deploy", "true"), ("deploy-gway-001-only", "false"))
            or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != head):
        raise SystemExit("invalid deployment identity")
    if first_activation():
        raise SystemExit("legacy broker requires explicit owner maintenance transition")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        out.write("local_baseline=not-checked\nparallel=false\n")
    return 0


def main():
    if sys.argv[1:] == ["--manual-plan"]:
        return manual_plan()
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
    if sys.argv[1:] != ["--plan"]:
        raise SystemExit("expected --plan")
    eligible = watch == "true" and orchestration_only(paths[:-1].decode().split("\0"))
    local_baseline = "not-checked"
    if eligible:
        local_baseline = "true" if subprocess.run(
            ["bash", str(HERE / "deploy-backend-base.sh"), "local"], check=False).returncode == 0 else "false"
    parallel = eligible and local_baseline == "true" and os.environ.get("WATCHTOWER_BASELINE") == "true"
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        out.write(f"local_baseline={local_baseline}\n")
        out.write(f"parallel={'true' if parallel else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
