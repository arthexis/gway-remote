"""Explicit Watchtower policy for manual MCP deployments.

This is a pure validation contract. It does not grant shell execution or
automatically schedule deployment on customer nodes.
"""
from __future__ import annotations

import re

from .wireguard_satellite import DEVICE_RE

REPOSITORY_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*/[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z")
REVISION_RE = re.compile(r"(?:[0-9a-f]{40}|main)\Z")

# Node-local broker only. Never route these through the legacy recipe broker.
QUALITY_APPLICATIONS = {
    "gway_remote": "arthexis/gway-remote",
    "gway_remote_rust": "arthexis/gway-remote-rust",
    "ocpp": "arthexis/ocpp-csms",
    "ocpp_reports": "arthexis/ocpp-reports",
}


def quality_repository(application, node):
    if node != "gway-004" or application not in QUALITY_APPLICATIONS:
        raise PermissionError("quality deployment denied")
    return QUALITY_APPLICATIONS[application]


# Only explicit entries here authorize pilot targets. Never discover paths.
# Recipes must be installed root-owned by Ansible; caller cannot choose a path.
_APPROVED_RECIPES = {
    ("arthexis/ocpp-reports", "gway-001"): (
        "/usr/local/libexec/gway-deploy-ocpp-reports-gway-001",),
    ("arthexis/ocpp-reports", "ocpp-abb-1"): (
        "/usr/local/libexec/gway-deploy-ocpp-reports-ocpp-abb-1",),
}


def validated_recipe(repository: str, node: str, revision: str) -> tuple[str, ...]:
    """Bind the pilot target to its fixed executable at each trust boundary."""
    if type(node) is not str or not DEVICE_RE.fullmatch(node):
        raise ValueError("invalid deployment node")
    if type(repository) is not str or not REPOSITORY_RE.fullmatch(repository):
        raise ValueError("invalid deployment repository")
    recipe = _APPROVED_RECIPES.get((repository, node))
    if recipe is None:
        raise PermissionError("repository is not approved for deployment on node")
    if type(revision) is not str or not REVISION_RE.fullmatch(revision):
        raise ValueError("deployment revision must be main or a full commit SHA")
    return recipe


def validate_deployment(repository: str, node: str, revision: str = "main") -> dict:
    """Keep the broker request separate from local executable paths."""
    validated_recipe(repository, node, revision)
    return {"node": node, "repository": repository, "revision": revision}
