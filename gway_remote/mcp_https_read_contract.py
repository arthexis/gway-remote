"""Fixed, reviewed calls admitted over the private gway-001 HTTPS transport."""
import re

NODE = "gway-001"
AGENTOPS = "agentops_status"
ANDROID = "android_status"
GITHUB = "github_workflow_status"
CHECKS = "github_commit_checks"
ASSIGNMENTS = "agentops_assignment_candidates"

BASE_READS = frozenset({AGENTOPS})
STATUS_READS = BASE_READS | {ANDROID, GITHUB}
PAGE_READS = STATUS_READS | {CHECKS, ASSIGNMENTS}

_TOOLS = {
    AGENTOPS: ("agentops", "status"),
    ANDROID: ("android", "status"),
    GITHUB: ("repo", "github_workflow_status"),
    CHECKS: ("repo", "github_commit_checks"),
    ASSIGNMENTS: ("agentops", "assignment_candidates"),
}

# Already-classified direct reads only. Other routes never become eligible by
# adding a client-supplied tool name to the TLS poll.
DIRECT_OPERATIONS = {
    "repo__github_workflow_status": GITHUB,
    "repo__github_commit_checks": CHECKS,
    "agentops__assignment_candidates": ASSIGNMENTS,
}


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _matches(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _repo(value):
    return (_matches(value, r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
            and len(value) <= 200 and all(part not in (".", "..") for part in value.split("/")))


def poll_offers(value):
    """A worker offer is a capability hint, never an additional permission."""
    if type(value) is not list or not 1 <= len(value) <= 24 or any(
            not _matches(tag, r"[a-z][a-z0-9_]{0,63}") for tag in value):
        raise ValueError("invalid HTTPS capability offer")
    offered = frozenset(value)
    if len(offered) != len(value) or AGENTOPS not in offered:
        raise ValueError("invalid HTTPS capability set")
    return offered & PAGE_READS


def read_request(operation, arguments):
    """Validate before dispatch and again on the node; never take a wire scope."""
    if type(operation) is not str or operation not in _TOOLS or type(arguments) is not dict:
        raise ValueError("unknown HTTPS read")
    keys = set(arguments)
    if operation == GITHUB:
        valid = (keys == {"repository", "run_id"} and _repo(arguments.get("repository"))
                 and _integer(arguments.get("run_id"), 1, 10**18))
    elif operation == CHECKS:
        valid = (keys == {"repository", "sha"} and _repo(arguments.get("repository"))
                 and _matches(arguments.get("sha"), r"[0-9a-f]{40}"))
    elif operation == ASSIGNMENTS:
        valid = (keys <= {"limit", "cursor"} and _integer(arguments.get("limit", 25), 1, 50)
                 and ("cursor" not in arguments or _matches(arguments["cursor"], r"[A-Za-z0-9_-]{1,768}")))
    else:
        valid = not arguments
    if not valid:
        raise ValueError("invalid HTTPS read arguments")
    provider, tool = _TOOLS[operation]
    from .mcp_principal_admission import owner_bound
    if owner_bound(provider):
        raise PermissionError("principal_bound_transport_required")
    return {"operation": "provider_read", "provider": provider, "tool": tool,
            "arguments": dict(arguments)}
