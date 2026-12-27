"""Read-only Watchtower preparation for an enrolled quality receiver.

Internal source checks only. A prepared record is never a dispatch capability.
"""
import subprocess

from . import node_registry_inventory as inventory
from . import release_artifacts as artifacts
from .manual_deploy_policy import quality_repository
from .mcp_deployment_contract import validate_deployment

NODE = "gway-004"
APP = "gway_remote"
ORIGIN = "https://github.com/arthexis/gway-remote.git"


def _check_inventory(execution_enabled):
    # Read the existing root-owned, short-lived projection. Never probe or enroll.
    if execution_enabled is not True:
        raise PermissionError("execute scope unavailable")
    row = inventory.capabilities(NODE, execution_enabled=execution_enabled)
    meta = row["operational_metadata"]
    if (row["node"] != NODE or row["registered"] is not True
            or row["identity_verified"] is not True or row["reachable"] != "reachable"
            or row["execute_available"] is not True
            or meta.get("source") != "watchtower-owner-declaration"
            or meta.get("status") != "owner-declared"
            or meta.get("environment") != "staging"
            or set(meta.get("roles", ())) != {"quality", "field-validation"}
            or meta.get("maintenance_policy") != "explicit-approval-required"):
        raise PermissionError("quality receiver inventory mismatch")
    inventory._age(row["observed_at"])


def _source(source, revision):
    """Use a trusted controller checkout, never source supplied by a node."""
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], timeout=15)

    if git("config", "--get-all", "remote.origin.url").decode().splitlines() != [ORIGIN]:
        raise ValueError("unexpected origin")
    if git("rev-parse", "--verify", "HEAD").decode().strip() != revision:
        raise ValueError("source revision mismatch")
    files = ("quality-deploy", "deploy.sh", "scripts/install-package-archive.py",
             "ansible/playbooks/quality-registration.yml")
    digests = {}
    for path in files:
        mode = git("ls-tree", revision, "--", path).split()
        if (len(mode) != 4 or mode[1] != b"blob" or mode[3] != path.encode()
                or mode[0] not in (b"100755", b"100644")
                or (path in files[:2] and mode[0] != b"100755")):
            raise ValueError("missing or invalid committed bootstrap input")
        digests[path] = artifacts.sha256(git("cat-file", "blob", mode[2].decode()))
    _, archive = artifacts.committed_archive(source, revision)
    package = artifacts.archive_files(archive)
    for name in ("quality_deploy", "mcp_deployment_resolver", "node_exec_protocol"):
        if not package.get("gway_remote/" + name + ".py"):
            raise ValueError("incomplete receiver")
    return artifacts.sha256(archive), digests


def prepare(source, revision, *, execution_enabled=False):
    """Bind the receiver and first registration to one externally reviewed SHA."""
    if type(revision) is not str or not artifacts.SHA.fullmatch(revision):
        raise ValueError("exact reviewed revision required")
    _check_inventory(execution_enabled)
    package, digests = _source(source, revision)
    checkout = "/home/arthe/.local/share/gway-remote/checkouts/" + revision
    declaration = validate_deployment({"schema": 1, "revision": revision,
                                       "checkout": checkout, "runner": checkout + "/quality-deploy"})
    return {
        "schema": "quality-receiver-plan/v1", "node": NODE,
        "repository": quality_repository(APP, NODE), "receiver_sha256": package,
        "source_sha256": digests, "deployment": declaration,
        "registration": {"quality_application": APP, "quality_revision": revision,
                         "quality_runner_sha256": digests["quality-deploy"]},
        "dispatch_allowed": False,
        "blocked_by": ["independent_owner_transport_required", "backend_acceptance_required"],
    }


def verify_observations(plan, *, receiver_sha256, discovery, preview):
    """Compare sanitized evidence. Never turn an observation into a grant."""
    expected = plan["registration"]["quality_revision"]
    matches = [item for item in discovery["applications"] if item.get("application") == APP]
    if (plan["node"] != NODE or plan["dispatch_allowed"] is not False
            or receiver_sha256 != plan["receiver_sha256"]
            or discovery["node"] != NODE or len(matches) != 1
            or matches[0].get("status") != "declared" or matches[0].get("revision") != expected
            or preview.get("node") != NODE or preview.get("application") != APP
            or preview.get("status") != "declared" or preview.get("revision") != expected):
        raise ValueError("quality receiver evidence mismatch")
    return {"node": NODE, "revision": expected, "observations_match": True,
            "dispatch_allowed": False}
