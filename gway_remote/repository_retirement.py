"""Read-only retirement evidence; no deployment exclusion or delete authority."""
from datetime import datetime, timezone
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from .manual_deploy_policy import REPOSITORY_RE
from .node_registry_inventory import public_nodes
from .github_state import GitHub
from .catalog_shadow import load_catalog

SCHEMA = "gway-remote/repository-retirement/v1"
MAX_NODES = 32
NODE = re.compile(r"[a-z0-9][a-z0-9.-]{0,79}\Z")
ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError)


def _fresh(stamp, now):
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return value.tzinfo is not None and 0 <= (now - value).total_seconds() <= 120


def _identity(name, repository_id, client):
    row = client.get(f"repos/{name}")
    return (type(row) is dict and type(row.get("id")) is int
            and row["id"] == repository_id and row.get("full_name") == name)


def _declarations(node, discover, aliases):
    result = discover(node=node)
    if type(result) is not dict or result.get("node") != node:
        raise ValueError("uncorrelated declaration")
    rows = result["applications"]
    if type(rows) is not list or len(rows) > 32:
        raise ValueError("invalid declaration list")
    matched, invalid, seen = False, False, set()
    for row in rows:
        app, alias, status = row["application"], row["alias"], row["status"]
        if (type(app) is not str or app in seen or
                alias is not None and type(alias) is not str or status not in
                ("declared", "not_enabled", "no_declaration", "declaration_invalid")):
            raise ValueError("invalid declaration")
        seen.add(app)
        matched |= status == "declared" and (app in aliases or alias in aliases)
        invalid |= status == "declaration_invalid"
    return "matched" if matched else "invalid" if invalid else "no_match"


def collect(repository, repository_id, *, tracked_nodes, discover, registry=public_nodes,
            client=None, now=None):
    """Combine existing attested reads without inferring absence from missing evidence."""
    if (type(repository) is not str or not REPOSITORY_RE.fullmatch(repository)
            or type(repository_id) is not int or not 0 < repository_id < 2**53
            or type(tracked_nodes) is not list or len(tracked_nodes) > MAX_NODES
            or not all(type(n) is str and NODE.fullmatch(n) for n in tracked_nodes)
            or len(set(tracked_nodes)) != len(tracked_nodes)):
        raise ValueError("invalid retirement identity or scope")
    now = now or datetime.now(timezone.utc)
    blockers = set()
    nodes = set(tracked_nodes)
    enrolled = {}
    try:
        snapshot = registry() if nodes else {"source": "watchtower-enrollment-ledger",
                                             "generated_at": now.isoformat(), "nodes": []}
        if snapshot["source"] != "watchtower-enrollment-ledger" or not _fresh(snapshot["generated_at"], now):
            raise ValueError("stale enrollment")
        for row in snapshot["nodes"]:
            name = row["node"]
            if (type(name) is not str or not NODE.fullmatch(name) or name in enrolled
                    or row["registered"] is not True):
                raise ValueError("invalid enrollment")
            enrolled[name] = row
    except ERRORS:
        blockers.add("enrollment_unavailable")
        enrolled = {}
    if len(nodes) > MAX_NODES:
        raise ValueError("retirement scope exceeds bounded scan")
    try:
        verified = _identity(repository, repository_id, client or GitHub())
    except ERRORS:
        verified = False
    if not verified:
        blockers.add("repository_identity_unverified")
    aliases = {repository.split("/")[1], repository.split("/")[1].replace("-", "_")}
    for target in load_catalog().targets:
        if target.repository == repository:
            aliases.add(target.id)

    def observe(node):
        row = enrolled.get(node, {})
        state = "unavailable"
        if row.get("identity_verified") is True and row.get("reachable") == "reachable":
            try:
                state = _declarations(node, discover, aliases)
            except ERRORS:
                state = "unavailable"
        return {"node": node, "declaration": state, "installed": "unknown",
                "pending": "unknown", "complete": False}

    with ThreadPoolExecutor(max_workers=4) as pool:
        observations = list(pool.map(observe, sorted(nodes)))
    if nodes:
        blockers.update(("deployment_exclusion_unavailable", "installed_pending_inventory_incomplete"))
    return {"schema": SCHEMA, "repository": repository, "repository_id": repository_id,
            "identity_verified": verified, "captured_at": now.isoformat(),
            "scope": "repository_assigned_systems", "nodes": observations,
            "blockers": sorted(blockers), "deletion_authority": False}
