"""Opt-in sanitized samples and bounded aggregation for the Watchtower MCP path."""
import contextvars
import json
import math
import sys
import time

PREFIX = "gway_mcp_perf_v1 "
TOOLS = frozenset({
    "agentops__status", "agentops__assignment_candidates", "agentops__task_status",
    "agentops__task_list", "agentops__scheduled_get", "agentops__scheduled_list",
    "agentops__recurring_get", "agentops__recurring_list",
    "agentops__workspace_session_status", "agentops__daily_health_status",
    "repo__context", "repo__github_workflow_list", "repo__pr",
    "repo__issue", "repo__prs", "repo__github_workflow_health", "repo__reviews", "agentops__observe",
    "repo__github_workflow_status", "repo__github_workflow_runs",
    "repo__github_commit_checks", "repo__github_branch_effective_rules",
    "odoo__quotation_search", "odoo__crm_opportunity_search", "android__status",
})
TRANSPORTS = frozenset({"none", "ssh", "https", "local"})
OUTCOMES = frozenset({"ok", "provider_error", "not_forwarded", "transport_error"})
MILLISECONDS = ("total_ms", "discovery_ms", "forwarding_ms")
MAX_MS = 300_000
MAX_ROWS = 100_000
_CURRENT = contextvars.ContextVar("mcp_perf", default=None)


def start(name, enabled):
    if not enabled or name not in TOOLS:
        return None
    return _CURRENT.set({"tool": name, "transport": "none", "ssh_fallback": False,
                         "miss": False, "start": time.monotonic_ns()})


def transport(kind):
    row = _CURRENT.get()
    if row is not None and kind in TRANSPORTS:
        row["transport"] = kind
        row["ssh_fallback"] = kind == "ssh" and row["miss"]


def no_https_worker():
    row = _CURRENT.get()
    if row is not None:
        row["miss"] = True


def _millis(value):
    return None if value is None else max(0, min(MAX_MS, value))


def finish(token, outcome, discovery_ms, forwarding_ms, *, emit=None):
    if token is None:
        return
    row = _CURRENT.get()
    _CURRENT.reset(token)
    output = {key: row[key] for key in ("tool", "transport", "ssh_fallback")}
    output.update(outcome=outcome, discovery_ms=_millis(discovery_ms),
                  forwarding_ms=_millis(forwarding_ms),
                  total_ms=_millis((time.monotonic_ns() - row["start"]) // 1_000_000))
    try:
        (emit or (lambda line: print(line, file=sys.stderr, flush=True)))(
            PREFIX + json.dumps(output, separators=(",", ":"), sort_keys=True))
    except (OSError, ValueError):
        pass  # No measurement can change the tool outcome.


def summarize(lines):
    """Aggregate a bounded journal window; count malformed events, never echo them."""
    tables = {}
    accepted = rejected = 0
    for line in lines:
        if not line.startswith(PREFIX):
            continue
        if accepted + rejected >= MAX_ROWS:
            raise ValueError("sample limit exceeded; select a shorter journal window")
        try:
            if len(line) > 512:
                raise ValueError("oversized event")
            row = json.loads(line[len(PREFIX):])
            if (type(row) is not dict
                    or set(row) != {"tool", "transport", "ssh_fallback", "outcome", *MILLISECONDS}
                    or type(row["tool"]) is not str or row["tool"] not in TOOLS
                    or type(row["transport"]) is not str or row["transport"] not in TRANSPORTS
                    or type(row["outcome"]) is not str or row["outcome"] not in OUTCOMES
                    or type(row["ssh_fallback"]) is not bool
                    or (row["ssh_fallback"] and row["transport"] != "ssh")
                    or type(row["total_ms"]) is not int
                    or any(row[k] is not None and
                           (type(row[k]) is not int or not 0 <= row[k] <= MAX_MS)
                           for k in MILLISECONDS)):
                raise ValueError("invalid event")
        except (ValueError, RecursionError):
            rejected += 1
            continue
        accepted += 1
        key = (row["tool"], row["transport"])
        data = tables.setdefault(key, {"calls": 0, "ssh_fallbacks": 0, "errors": 0,
                                       **{field: [] for field in MILLISECONDS}})
        data["calls"] += 1
        data["ssh_fallbacks"] += int(row["ssh_fallback"])
        data["errors"] += int(row["outcome"] != "ok")
        for field in MILLISECONDS:
            if row[field] is not None:
                data[field].append(row[field])
    reports = []
    for (tool, path), data in sorted(tables.items()):
        report = {"tool": tool, "transport": path, **{k: data[k] for k in
                  ("calls", "ssh_fallbacks", "errors")}}
        for field in MILLISECONDS:
            samples = sorted(data[field])
            report["p95_" + field] = samples[math.ceil(len(samples) * .95) - 1] if samples else None
        reports.append(report)
    return {"samples": accepted, "rejected": rejected, "tools": reports}


def main():
    try:
        print(json.dumps(summarize(sys.stdin), sort_keys=True))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
