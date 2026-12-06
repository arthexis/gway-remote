"""Fixed, reviewed calls admitted over the private gway-001 HTTPS transport."""
import re

NODE = "gway-001"
AGENTOPS = "agentops_status"
ANDROID = "android_status"
GITHUB = "github_workflow_status"

_TOOLS = {
    AGENTOPS: ("agentops", "status"),
    ANDROID: ("android", "status"),
    GITHUB: ("repo", "github_workflow_status"),
}


def read_request(operation, arguments):
    """Validate before dispatch and again on the node; never take a wire scope."""
    if type(operation) is not str or operation not in _TOOLS or type(arguments) is not dict:
        raise ValueError("unknown HTTPS read")
    if operation == GITHUB:
        repository = arguments.get("repository")
        run_id = arguments.get("run_id")
        if (set(arguments) != {"repository", "run_id"} or type(repository) is not str
                or len(repository) > 200 or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
                or any(part in (".", "..") for part in repository.split("/"))
                or type(run_id) is not int or not 1 <= run_id <= 10**18):
            raise ValueError("invalid HTTPS workflow status arguments")
    elif arguments:
        raise ValueError("status accepts no HTTPS arguments")
    provider, tool = _TOOLS[operation]
    from .mcp_principal_admission import owner_bound
    if owner_bound(provider):
        raise PermissionError("principal_bound_transport_required")
    return {"operation": "provider_read", "provider": provider, "tool": tool,
            "arguments": dict(arguments)}
