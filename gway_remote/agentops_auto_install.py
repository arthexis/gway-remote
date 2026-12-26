"""Connect exact AgentOps admission to the existing local appliance installer.

This is not an Actions trigger or a new installer. The owner installer owns
MCP verification and recovery under its existing activation lock.
"""
from pathlib import Path

from .agentops_auto_admission import REPOSITORY, _sha, check
from .attempts import DEFAULT_DIR, read_attempt
from .best_effort import _run_locked_attempt, component_publication
from .deployment_policy import require_local_deployment
from .github_state import main_head


def execute(client, sha, *, directory=DEFAULT_DIR):
    """Install once within the component transaction and require exact live MCP evidence."""
    _sha(sha)
    name = "gway-agent-ops"
    require_local_deployment(name)
    directory = Path(directory)
    prior = read_attempt(directory, name)
    if prior and prior["sha"] == sha:
        return {"decision": "idle", "reason": "SHA already attempted"}
    admission = check(client, expected_sha=sha)
    if admission["status"] != "ready":
        return {"decision": "blocked", **admission}
    with component_publication(directory, name) as handle:
        if read_attempt(directory, name) != prior:
            return {"decision": "idle", "reason": "attempt changed during preflight"}

        def install_and_verify(revision):
            from .__main__ import deploy_agent_ops

            def fence():
                if main_head(client, REPOSITORY) != revision:
                    raise RuntimeError("AgentOps main changed before installation")

            if deploy_agent_ops(revision, before_install=fence, verify_live=True) != revision:
                raise RuntimeError("AgentOps MCP active revision not verified")

        return {**_run_locked_attempt(name, sha, install_and_verify, directory, handle),
                "ci_run_id": admission["ci_run_id"]}


def main(argv=None):
    """Dedicated entry from the existing AgentOps Appliance Deploy job."""
    import argparse
    import json
    from .github_state import GitHub

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sha")
    args = parser.parse_args(argv)
    try:
        result = execute(GitHub(), args.sha)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"AgentOps automatic deployment refused: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return int(result["decision"] == "blocked" and result.get("status") != "superseded")


if __name__ == "__main__":
    raise SystemExit(main())
