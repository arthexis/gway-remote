"""Read-only cutover check for the reviewed linked-PR HTTPS provider."""

from .mcp_https_read_contract import NODE, REPO_PRS_PROVIDER_SHA, repo_prs_provider_compatible
from .mcp_installed_providers import discover_installed_providers
from .mcp_node_providers import provider_list
from .mcp_tool_scope import required_scope


def require_repo_prs_provider():
    """Validate the same installed registration and catalog used by node reads."""
    registrations = discover_installed_providers()
    if not repo_prs_provider_compatible(registrations):
        raise RuntimeError("repo provider does not match the reviewed linked-PR release")

    # Reuse selective node discovery: trusted registry, fixed argv, minimal
    # provider environment, bounded initialized MCP session and scope validation.
    entries = provider_list(registrations, node_id=NODE, selection=["repo"])["providers"]
    if (len(entries) != 1 or entries[0]["provider"] != "repo"
            or entries[0]["node"] != NODE or entries[0]["revision"] != REPO_PRS_PROVIDER_SHA
            or entries[0]["status"] != "available"
            or entries[0]["supports_provider_read"] is not True):
        raise RuntimeError("reviewed repo provider unavailable")
    selected = [tool for tool in entries[0]["tools"] if tool["name"] == "prs"]
    if len(selected) != 1 or required_scope(selected[0]) != "read":
        raise RuntimeError("read-only repo prs is not installed")
    schema = selected[0]["inputSchema"]
    properties = schema.get("properties")
    if (type(properties) is not dict or set(properties) != {"repository", "number"}
            or schema.get("required") not in (["repository", "number"], ["number", "repository"])
            or schema.get("additionalProperties") is not False
            or type(properties["repository"]) is not dict
            or properties["repository"].get("type") != "string"
            or type(properties["number"]) is not dict
            or properties["number"].get("type") != "integer"
            or isinstance(properties["number"].get("minimum"), bool)
            or properties["number"].get("minimum") != 1):
        raise RuntimeError("repo prs argument contract does not match")
