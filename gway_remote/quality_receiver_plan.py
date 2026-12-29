"""Prepare and compare evidence for an enrolled quality receiver."""
import subprocess

from . import node_registry_inventory as inventory
from . import release_artifacts as artifacts
from .manual_deploy_policy import quality_repository
from .mcp_deployment_contract import validate_deployment

NODE = "gway-004"
APP = "gway_remote"
ORIGIN = "https://github.com/arthexis/gway-remote.git"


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
            raise ValueError("missing or invalid committed receiver input")
        digests[path] = artifacts.sha256(git("cat-file", "blob", mode[2].decode()))
    _, archive = artifacts.committed_archive(source, revision)
    package = artifacts.archive_files(archive)
    for name in ("quality_deploy", "mcp_deployment_resolver", "node_exec_protocol"):
        if not package.get("gway_remote/" + name + ".py"):
            raise ValueError("incomplete receiver")
    return artifacts.sha256(archive), digests


def prepare(source, revision, *, pinned):
    """Prepare evidence after existing Watchtower principal and scope admission."""
    if type(revision) is not str or not artifacts.SHA.fullmatch(revision):
        raise ValueError("exact reviewed revision required")
    inventory.require_execution(NODE, pinned)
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
        "revision": revision,
    }


def verify_receiver(plan, receiver):
    """Check the terminal installer payload before any application discovery."""
    if (plan["node"] != NODE or plan["dispatch_allowed"] is not False
            or receiver.get("node") != NODE or receiver.get("revision") != plan["revision"]
            or receiver.get("sha256") != plan["receiver_sha256"]
            or receiver.get("verified") is not True or type(receiver.get("changed")) is not bool):
        raise ValueError("receiver receipt mismatch")


def verify_observations(plan, *, receiver, discovery, preview):
    """Compare sanitized evidence. Never turn an observation into a grant."""
    verify_receiver(plan, receiver)
    expected = plan["revision"]
    matches = [item for item in discovery["applications"] if item.get("application") == APP]
    if (discovery["node"] != NODE or len(matches) != 1
            or matches[0].get("status") != "declared" or matches[0].get("revision") != expected
            or preview.get("node") != NODE or preview.get("application") != APP
            or preview.get("status") != "eligible"
            or preview.get("execution") != "node-owned-operator" or preview.get("revision") != expected):
        raise ValueError("quality receiver evidence mismatch")
    return {"node": NODE, "revision": expected, "observations_match": True,
            "dispatch_allowed": False}
