"""Fixed, reviewed calls admitted over the private gway-001 HTTPS transport."""
import json
import re
from datetime import datetime
from pathlib import Path

NODE = "gway-001"
AGENTOPS = "agentops_status"
ANDROID = "android_status"
GITHUB = "github_workflow_status"
ASSIGNMENTS = "agentops_assignment_candidates"
TASK_STATUS = "agentops_task_status"
TASK_CANCEL = "agentops_task_cancel"
SCHEDULED_GET = "agentops_scheduled_get"
RECURRING_GET = "agentops_recurring_get"
TASK_LIST = "agentops_task_list"
SCHEDULED_LIST = "agentops_scheduled_list"
RECURRING_LIST = "agentops_recurring_list"
LEDGER_PAGES = frozenset({SCHEDULED_LIST, RECURRING_LIST})
WORKSPACE_STATUS = "agentops_workspace_session_status"
DAILY_HEALTH_STATUS = "agentops_daily_health_status"
OBSERVE_SUMMARY = "agentops_observe_summary"
WORKFLOW_LIST = "github_workflow_list"
REPO_PR = "github_pr"
REPO_ISSUE = "github_issue"
REPO_PRS = "github_issue_prs"
# Exact reviewed gway-repo release containing the bounded timeline page guard.
REPO_PRS_PROVIDER_SHA = "ccbc9ef7f95b2c1f0177f5175f1cbefc0d72e820"
WORKFLOW_HEALTH = "github_workflow_health"
REVIEW_SUMMARY = "github_review_summary"
COMMIT_CHECKS = "github_commit_checks"
WORKFLOW_RUNS = "github_workflow_runs"
BRANCH_RULES = "github_branch_effective_rules"
REPO_CONTEXT_CHECKS = "github_context_checks"
REPO_READS = frozenset({COMMIT_CHECKS, WORKFLOW_RUNS, BRANCH_RULES, REPO_CONTEXT_CHECKS, WORKFLOW_LIST, REPO_PR,
                        REPO_ISSUE, REPO_PRS, WORKFLOW_HEALTH, REVIEW_SUMMARY})

BASE_READS = frozenset({AGENTOPS})
STATUS_READS = BASE_READS | {ANDROID, GITHUB}
PAGE_READS = STATUS_READS | {ASSIGNMENTS}
TASK_READS = PAGE_READS | {TASK_STATUS}

_TOOLS = {
    AGENTOPS: ("agentops", "status"),
    ANDROID: ("android", "status"),
    GITHUB: ("repo", "github_workflow_status"),
    ASSIGNMENTS: ("agentops", "assignment_candidates"),
    TASK_STATUS: ("agentops", "task_status"),
    SCHEDULED_GET: ("agentops", "scheduled_get"),
    RECURRING_GET: ("agentops", "recurring_get"),
    WORKSPACE_STATUS: ("agentops", "workspace_session_status"),
    TASK_LIST: ("agentops", "task_list"),
    SCHEDULED_LIST: ("agentops", "scheduled_list"),
    RECURRING_LIST: ("agentops", "recurring_list"),
    COMMIT_CHECKS: ("repo", "github_commit_checks"),
    WORKFLOW_RUNS: ("repo", "github_workflow_runs"),
    BRANCH_RULES: ("repo", "github_branch_effective_rules"),
    REPO_CONTEXT_CHECKS: ("repo", "context"),
    WORKFLOW_LIST: ("repo", "github_workflow_list"),
    REPO_PR: ("repo", "pr"),
    REPO_ISSUE: ("repo", "issue"),
    REPO_PRS: ("repo", "prs"),
    WORKFLOW_HEALTH: ("repo", "github_workflow_health"),
    REVIEW_SUMMARY: ("repo", "reviews"),
    DAILY_HEALTH_STATUS: ("agentops", "daily_health_status"),
    OBSERVE_SUMMARY: ("agentops", "observe"),
}

# Already-classified direct reads only. Other routes never become eligible by
# adding a client-supplied tool name to the TLS poll.
DIRECT_OPERATIONS = {
    "repo__github_workflow_status": GITHUB,
    "repo__github_commit_checks": COMMIT_CHECKS,
    "repo__github_workflow_runs": WORKFLOW_RUNS,
    "repo__github_branch_effective_rules": BRANCH_RULES,
    "agentops__assignment_candidates": ASSIGNMENTS,
}


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _matches(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def _repo(value):
    return (_matches(value, r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
            and len(value) <= 200 and all(part not in (".", "..") for part in value.split("/")))


def poll_offers(value, *, task_reads=False, task_cancel=False, scheduled_get=False, recurring_get=False,
                repo_reads=frozenset(), workspace_status=False, task_list=False, ledger_pages=frozenset(), daily_health=False, observe_summary=False):
    """A worker offer is a capability hint, never an additional permission."""
    if type(value) is not list or not 1 <= len(value) <= 24 or any(
            not _matches(tag, r"[a-z][a-z0-9_]{0,63}") for tag in value):
        raise ValueError("invalid HTTPS capability offer")
    offered = frozenset(value)
    if len(offered) != len(value) or AGENTOPS not in offered:
        raise ValueError("invalid HTTPS capability set")
    allowed = TASK_READS if task_reads else PAGE_READS
    if scheduled_get:
        allowed = allowed | {SCHEDULED_GET}
    if recurring_get:
        allowed = allowed | {RECURRING_GET}
    if workspace_status:
        allowed = allowed | {WORKSPACE_STATUS}
    if task_list:
        allowed = allowed | {TASK_LIST}
    if daily_health:
        allowed = allowed | {DAILY_HEALTH_STATUS}
    if observe_summary:
        allowed = allowed | {OBSERVE_SUMMARY}
    return offered & (allowed | (repo_reads & REPO_READS) | (ledger_pages & LEDGER_PAGES)
                      | ({TASK_CANCEL} if task_cancel else set()))


def read_request(operation, arguments):
    """Validate before dispatch and again on the node; never take a wire scope."""
    if type(operation) is not str or operation not in _TOOLS or type(arguments) is not dict:
        raise ValueError("unknown HTTPS read")
    keys = set(arguments)
    if operation == GITHUB:
        valid = (keys == {"repository", "run_id"} and _repo(arguments.get("repository"))
                 and _integer(arguments.get("run_id"), 1, 10**18))
    elif operation == REPO_CONTEXT_CHECKS:
        valid = ({"repository", "number", "sections"} <= keys <=
                 {"repository", "number", "sections", "include_workflow_jobs"}
                 and _repo(arguments["repository"]) and _integer(arguments["number"], 1, 2**31 - 1)
                 and type(arguments["sections"]) is list and arguments["sections"] == ["checks"]
                 and arguments.get("include_workflow_jobs", False) is False)
    elif operation == WORKFLOW_HEALTH:
        valid = ({"repository", "limit"} <= keys <= {"repository", "limit", "branch"}
                 and _repo(arguments["repository"])
                 and _integer(arguments["limit"], 1, 20)
                 and ("branch" not in keys or _matches(arguments["branch"], r"[A-Za-z0-9_./-]{1,100}")))
    elif operation == REVIEW_SUMMARY:
        valid = (keys == {"repository", "number", "summary_only"}
                 and _repo(arguments["repository"])
                 and _integer(arguments["number"], 1, 2**31 - 1)
                 and arguments["summary_only"] is True)
    elif operation in (REPO_PR, REPO_ISSUE, REPO_PRS):
        valid = (keys == {"repository", "number"} and _repo(arguments.get("repository"))
                 and _integer(arguments.get("number"), 1, 2**31 - 1))
    elif operation == WORKFLOW_LIST:
        valid = ({"repository", "limit"} <= keys <= {"repository", "limit", "page"}
                 and _repo(arguments.get("repository"))
                 and _integer(arguments.get("limit"), 1, 10)
                 and _integer(arguments.get("page", 1), 1, 50))
    elif operation == OBSERVE_SUMMARY:
        ref, at = arguments.get("ref"), arguments.get("at")
        valid = (keys == {"ref", "at", "summary_only"}
                 and arguments["summary_only"] is True
                 and type(ref) is str and len(ref) <= 220
                 and _matches(ref, r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]{0,9}")
                 and _repo(ref.rsplit("#", 1)[0])
                 and _matches(at, r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,6})?Z"))
        if valid:
            try:
                datetime.fromisoformat(at[:-1] + "+00:00")
            except ValueError:
                valid = False
    elif operation == DAILY_HEALTH_STATUS:
        valid = not arguments
    elif operation == COMMIT_CHECKS:
        valid = (keys == {"repository", "sha"} and _repo(arguments.get("repository"))
                 and _matches(arguments.get("sha"), r"[0-9a-f]{40}"))
    elif operation == BRANCH_RULES:
        branch = arguments.get("branch")
        valid = (keys == {"repository", "branch"} and _repo(arguments.get("repository"))
                 and _matches(branch, r"[A-Za-z0-9_./-]{1,200}")
                 and ".." not in branch and not branch.startswith(("/", ".")))
    elif operation == WORKFLOW_RUNS:
        valid = (
            keys <= {"repository", "branch", "status", "event", "limit", "page", "workflow_id"}
            and _repo(arguments.get("repository"))
            and _integer(arguments.get("limit", 10), 1, 20)
            and _integer(arguments.get("page", 1), 1, 50)
            and ("workflow_id" not in keys or _integer(arguments["workflow_id"], 1, 10**18))
            and all(key not in keys or _matches(arguments[key], r"[A-Za-z0-9_./-]{1,100}")
                    for key in ("branch", "event"))
            and ("status" not in keys or _matches(arguments["status"],
                r"queued|in_progress|completed|success|failure|cancelled|timed_out|neutral"))
        )
    elif operation == ASSIGNMENTS:
        valid = (keys <= {"limit", "cursor"} and _integer(arguments.get("limit", 25), 1, 50)
                 and ("cursor" not in arguments or _matches(arguments["cursor"], r"[A-Za-z0-9_-]{1,768}")))
    elif operation == TASK_STATUS:
        valid = keys == {"task_id"} and _matches(arguments.get("task_id"), r"[0-9a-f]{32}")
    elif operation == SCHEDULED_GET:
        valid = keys == {"schedule_id"} and _matches(arguments.get("schedule_id"), r"[0-9a-f]{64}")
    elif operation == TASK_LIST:
        valid = (keys <= {"limit", "cursor"} and _integer(arguments.get("limit"), 1, 10)
                 and ("cursor" not in keys or _matches(arguments["cursor"],
                      r"v1\.[0-9a-f]{16}\.[0-9a-f]{32}")))
    elif operation in LEDGER_PAGES:
        allowed = {"limit", "cursor"}
        section_ok = True
        if operation == RECURRING_LIST:
            allowed.add("section")
            section_ok = arguments.get("section") in ("definitions", "issues")
        valid = (keys <= allowed and section_ok and _integer(arguments.get("limit"), 1, 10)
                 and ("cursor" not in keys or _matches(arguments["cursor"],
                      r"[A-Za-z0-9_-]{1,768}")))
    elif operation == WORKSPACE_STATUS:
        valid = keys == {"session_id"} and _matches(arguments.get("session_id"), r"[0-9a-f]{32}")
    elif operation == RECURRING_GET:
        valid = keys == {"definition_id"} and _matches(arguments.get("definition_id"), r"[0-9a-f]{64}")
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


def execute_request(operation, arguments, *, trusted_scope):
    """One typed mutation, never an executable, shell or user-supplied scope."""
    if trusted_scope != "execute":
        raise PermissionError("HTTPS execute scope required")
    if (operation != TASK_CANCEL or type(arguments) is not dict
            or set(arguments) != {"task_id"}
            or not _matches(arguments.get("task_id"), r"[0-9a-f]{32}")):
        raise ValueError("invalid HTTPS execute request")
    from .mcp_principal_admission import owner_bound
    if owner_bound("agentops"):
        raise PermissionError("principal_bound_transport_required")
    return {"operation": "provider_call", "provider": "agentops", "tool": "task_cancel",
            "arguments": dict(arguments)}


_OBSERVE_STATES = frozenset({
    "accepted", "awaiting_dispatch", "awaiting_grant", "codex_failed",
    "coordination_unavailable", "external_waiting",
    "finished", "interrupted", "launch_unconfirmed", "preacceptance_failed",
    "provisioning", "quota_resume_queued", "quota_resume_uncertain",
    "quota_suspended", "released", "reported_unknown", "requested", "unknown", "yielded",
})
_OBSERVE_FLAGS = frozenset({
    "delivery_attempted", "delivery_confirmed", "execution_terminal",
    "request_terminal", "segment_terminal", "reported",
})


def observe_summary_evidence(result, arguments, request_id):
    """Check the declared compact result before emitting success evidence."""
    if (type(result) is not dict or set(result) - {"content", "isError"}
            or result.get("isError", False) is not False):
        return False
    content = result.get("content")
    if type(content) is not list or len(content) != 1:
        return False
    item = content[0]
    if type(item) is not dict or set(item) != {"type", "text"} or item["type"] != "text":
        return False
    raw = item["text"]
    if type(raw) is not str or len(raw) > 2048:
        return False
    try:
        value = json.loads(raw)
        expected_at = datetime.fromisoformat(arguments["at"][:-1] + "+00:00").isoformat(
            timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, RecursionError):
        return False
    required = {"schema", "issue", "at", "state", "mcp_trace_id"}
    return (type(value) is dict and required <= value.keys() <= required | _OBSERVE_FLAGS
            and value["schema"] == "agentops/observe-summary/v1"
            and value["issue"] == arguments["ref"] and value["at"] == expected_at
            and value["mcp_trace_id"] == request_id
            and type(value["state"]) is str and value["state"] in _OBSERVE_STATES
            and all(type(value[key]) is bool for key in value.keys() & _OBSERVE_FLAGS))


def repo_prs_provider_compatible(registrations):
    """Only the reviewed, release-pinned installed repo provider may use HTTPS."""
    selected = [registration for registration in registrations
                if registration.source_id == "repo"]
    if len(selected) != 1:
        return False
    registration = selected[0]
    executable = str(Path.home() / ".local/share/gway-repo/releases" /
                     REPO_PRS_PROVIDER_SHA / "bin/gway-repo-mcp")
    return (registration.enabled is True and registration.revision == REPO_PRS_PROVIDER_SHA
            and registration.executable == executable and registration.argv == (executable,))


def repo_prs_evidence(result, arguments):
    """Verify a linked-PR result without changing or logging its contents."""
    if type(result) is not dict or result.get("isError", False) is not False:
        return False
    content = result.get("content")
    if type(content) is not list or len(content) != 1:
        return False
    item = content[0]
    if type(item) is not dict or item.get("type") != "text" or type(item.get("text")) is not str:
        return False
    try:
        value = json.loads(item["text"])
    except (ValueError, RecursionError):
        return False
    if (type(value) is not dict or value.get("kind") != "issue_pull_requests"
            or type(value.get("repository")) is not str
            or value["repository"].lower() != arguments["repository"].lower()
            or type(value.get("issue")) is not int or value["issue"] != arguments["number"]):
        return False
    summary, pulls = value.get("summary"), value.get("pull_requests")
    if type(summary) is not dict or type(pulls) is not list:
        return False
    count, scanned = summary.get("pull_requests"), summary.get("events_scanned")
    if not (_integer(scanned, 0, 300) and _integer(count, 0, scanned)
            and type(summary.get("timeline_truncated")) is bool
            and summary["timeline_truncated"] == (scanned == 300)
            and len(pulls) == min(count, 20)
            and value.get("pull_requests_truncated") is (count > 20)):
        return False
    identities = set()
    for pull in pulls:
        if (type(pull) is not dict or not _repo(pull.get("repository"))
                or not _integer(pull.get("number"), 1, 2**31 - 1)):
            return False
        identity = (pull["repository"].lower(), pull["number"])
        if identity in identities:
            return False
        identities.add(identity)
    return True
