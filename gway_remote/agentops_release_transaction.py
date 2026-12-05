"""Transport-neutral AgentOps release transaction.

The caller owns privileged filesystem operations and MCP broker integration.
Only an observed healthy response after isolated renewal commits the release.
"""
from dataclasses import dataclass
from typing import Callable

from gway_remote.deployment_timing import DeploymentTiming


@dataclass(frozen=True)
class ReleaseActions:
    stage: Callable[[], None]
    activate: Callable[[], None]
    publish: Callable[[], None]
    renew_agentops: Callable[[], None]
    probe_agentops: Callable[[], bool]
    restore_previous: Callable[[], None]


class ReleaseRecoveryError(RuntimeError):
    """Deployment failed and recovery could not be confirmed."""


class ReleaseDeploymentError(RuntimeError):
    """Deployment failed; carries timing evidence even after rollback."""

    def __init__(self, message, *, receipt):
        super().__init__(message)
        self.receipt = receipt


def deploy_agentops(actions: ReleaseActions, *, timing=None):
    """Run the transaction without touching unrelated MCP sessions.

    The host must implement stage/activate/restore as atomic two-slot operations.
    A failed probe is never reported as successful recovery.
    """
    timer = timing if timing is not None else DeploymentTiming()
    activated = False
    try:
        actions.stage()
        activated = True  # activation may partially change the active pointer
        actions.activate()
        actions.publish()
        timer.begin_critical()
        actions.renew_agentops()
        if not actions.probe_agentops():
            raise RuntimeError("AgentOps MCP health probe failed")
        timer.confirm_recovered(healthy=True)
        return {"status": "deployed", "timing": _finish(timer)}
    except Exception as original:
        if not activated:
            receipt = _finish(timer)
            raise ReleaseDeploymentError("AgentOps staging failed", receipt=receipt) from original
        try:
            actions.restore_previous()
            if timer.critical_started_monotonic is None:
                timer.begin_critical()
            actions.renew_agentops()
            if not actions.probe_agentops():
                raise RuntimeError("previous AgentOps release did not recover")
            timer.confirm_recovered(healthy=True)
        except Exception as recovery:
            receipt = _finish(timer)
            failure = ReleaseRecoveryError(
                "AgentOps deployment failed and rollback health is unconfirmed"
            )
            failure.receipt = receipt
            raise failure from recovery
        receipt = _finish(timer)
        raise ReleaseDeploymentError(
            "AgentOps deployment failed; previous release restored", receipt=receipt
        ) from original


def _finish(timer):
    timer.finish()
    return timer.receipt()
