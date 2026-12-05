"""Connect exact AgentOps admission to the existing local appliance installer.

This is not an Actions trigger or a new installer. The owner installer owns
MCP verification and recovery under its existing activation lock.
"""
from pathlib import Path

from .agentops_auto_admission import REPOSITORY, _sha, check
from .attempts import DEFAULT_DIR, attempted_shas
from .best_effort import _run_locked_attempt, appliance_lock
from .deployment_policy import require_local_deployment
from .github_state import main_head


def execute(client, sha, *, directory=DEFAULT_DIR):
    """Install once under the shared lock and require exact live MCP evidence."""
    _sha(sha)
    name = "gway-agent-ops"
    require_local_deployment(name)
    directory = Path(directory)
    with appliance_lock(directory / "appliance.lock"):
        if attempted_shas(directory).get(name) == sha:
            return {"decision": "idle", "reason": "SHA already attempted"}
        admission = check(client, expected_sha=sha)
        if admission["status"] != "ready":
            return {"decision": "blocked", **admission}

        def install_and_verify(revision):
            from .__main__ import deploy_agent_ops

            def fence():
                if main_head(client, REPOSITORY) != revision:
                    raise RuntimeError("AgentOps main changed before installation")

            if deploy_agent_ops(revision, before_install=fence, verify_live=True) != revision:
                raise RuntimeError("AgentOps MCP active revision not verified")

        return {**_run_locked_attempt(name, sha, install_and_verify, directory),
                "ci_run_id": admission["ci_run_id"]}
