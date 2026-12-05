# Agent Ops MCP — M2 private, read-only transport

This increment implements a **sessionless MCP Streamable HTTP** server for the
four M1 read-only tools. The endpoint is only bound to `127.0.0.1:8770`. No
public listener, internet route, operator credentials, ChatGPT plugin connection
or Agent Ops dispatch capability is created by this PR.

## Installation: opt-in, non-root

The installer is **not** invoked during deploy automatically.

1. Install Gway Remote into the Python environment used by `/usr/bin/python3`.
2. Run `sh scripts/install-mcp.sh` as the Gway Remote operator (not root).
3. Confirm the generated `~/.config/gway-remote/mcp.env` is mode 0600 and the
   directory is 0700. Never print or commit the secret.
4. Inspect `systemctl --user cat gway-remote-mcp.service`, then explicitly
   run `systemctl --user enable --now gway-remote-mcp.service` when ready.
5. Verify listener bound only to loopback and a no-token POST returns 401.
   Use an authenticated request **without logging the token** to test
   `initialize`, `tools/list` and a read-only invocation.
6. Rotate the token by stopping the service, replacing the secret file with a
   freshly generated token, then restarting the service and updating its
   authorized gateway client. Never reuse the Mobile API token.

## Protocol

- POST `/mcp`, `Content-Type: application/json`, and `Accept:
  application/json, text/event-stream`.
- Protocol version `2025-03-26` (other explicit versions are rejected).
- `Authorization: Bearer <private-token>` on every request.
- No incoming browser `Origin` values accepted; this is a machine-to-machine
  endpoint and is not a browser-facing CORS API.
- Single JSON-RPC request or notification per POST. Notifications return HTTP
  202. Responses are `application/json`; no SSE streaming or session support.
- GET `/mcp` returns 405 (no SSE listener).
- Maximum request body 64 KiB; arbitrary tools, malformed parameters, and
  mutating operations are denied.

Read-only tool names: `agent_list_issues`, `agent_status`,
`agent_preview`, `agent_observe`. The downstream adapter injects the
canonical repository allowlist; do not create a separate environment allowlist.
No arbitrary shell commands, GitHub edits, Codex launches or deployments are
exposed through this transport.

## What remains before a working ChatGPT plugin

ChatGPT cannot reach a loopback-only Gway-001 server from a remote plugin.
The **next deployment/integration step** requires verifying a real externally
reachable HTTPS MCP endpoint, choosing an authentication scheme supported by
the actual ChatGPT connection flow, and confirming its gateway can securely
reach Gway-001 across the authenticated private network. Never publish this
port, add a wildcard Nginx proxy route, or expose the existing private Mobile
API to the internet. Do not write a plugin manifest with an invented URL.

Only after a verified HTTPS MCP URL exists should a private plugin package
reference that exact endpoint in `mcp.json`, be connected with user-authorized
credentials, and tested from ChatGPT. Plugin creation does not configure
the gateway or prove end-to-end tool accessibility.

M3 adds `agent_submit` separately with explicit human approval and
server-derived provenance. All checks run on PRs, not on main.

## Limitations

This transport is deliberately minimal. It implements a subset of the
Streamable HTTP protocol suitable for single JSON-RPC messages and read-only
tools; it does not implement batches, streaming, session resumption, SSE or
OAuth/OIDC. Validate the actual connected client's interoperability before
claiming a successful plugin installation.

### Watchtower warm-SSH status pilot

The owner-only **Watchtower MCP routing benchmark** workflow has a manual
`ssh_warm_status_trial` mode. Use it only on an installed, exact revision
containing the pilot. It briefly opts in a single Watchtower process using an
ephemeral systemd drop-in, then restores the previous environment. The existing
cleanup timer is armed before activation. Opening and closing the window each
restart the gateway briefly.

The pilot only applies to the authenticated canonical `agentops__status` request
with exactly `{"node":"gway-001"}`. It keeps one pinned OpenSSH master between
requests, allows up to four active pilot channels, expires after 30 seconds
idle, and stops assigning new channels to a master after two minutes. HTTP
admission, live tool checks, and response correlation are unchanged. Other
requests do not join this master. The channel client cannot fall back to a
different transport; after an attempted RPC failure, the next independent
request may recover, but the failed call is not replayed. The original pinned
fresh path is available only before any attempted dispatch.

For field acceptance, use the same read-only call before and during the window:
compare serial and four-at-once wall times, success rates, p50 and p95, and
check the workflow report for successful `reused` samples (not just SSH attempts
or socket existence). Let the master go idle for more than 30 seconds and test
two more calls: the first must authenticate again and the second should reuse.
Keep a live configuration only if it improves both the latency distribution
and reliability on a representative sample. Do not simulate failure by taking
001 offline. The automatic cleanup and the authenticated gateway check must
pass before closing the field test.

### Non-read-only Android navigation pilot

The same manual Watchtower diagnostic provides `ssh_warm_navigation_trial`.
It is off by default and independent of the AgentOps status pilot. It shares
one warm channel at a time only for OAuth-authorized canonical
`android__key` requests to `gway-001` with `BACK`, `HOME`, or `WAKEUP`.
The live catalog and the Android provider's device, key, and lock checks still
run. Discovery retains its existing transport. The navigation master and its
metrics are isolated from the read master, and uncertain calls are not replayed.

A live trial requires separate approval for the transient gateway restarts and
each physical test sequence on the authorized Galaxy. Check that the device is
available, explicitly unlocked, and on a safe screen before any approved key
presses. Compare the same deliberate actions with the pilot disabled and
enabled; if a response is lost, inspect device state instead of retrying input.
Check the `warm_navigation` aggregate for actual reuse and verify the
diagnostic restored the gateway. Do not use writes against a live device
merely to warm the connection.

### Android provider timings on 001

For exactly `android__status` with `{"node":"gway-001"}`, Watchtower sends one
pinned read RPC after OAuth admission, including for callers with execute
scope. The enrolled receiver validates the installed provider and fresh
read-only declaration before invoking it. Missing/changed declarations or an
unreachable node do not fall back to discovery, other nodes or an execute RPC.
Catalogs, aliases, other nodes and navigation still use fresh route lookup.
On 001, status and BACK, HOME or WAKEUP validate the declaration and invoke
in the same provider process. The node
still requires execute scope for navigation and rejects a missing, duplicate,
malformed or differently classified declaration. Other keys and operations keep
their existing path. Only the release-status handler loads the release dashboard.

With the existing temporary route-timing window enabled, the report includes
`android_path.status` and `android_path.navigation` aggregates. Discovery reports
the time spent on the Android provider's catalog; forwarding distinguishes SSH
round trip, node dispatch, provider initialization, list and handler durations.
USB time includes device enumeration and other device commands; the separate
`usb_input_ms` field measures the navigation input process. These nested timings
overlap and must not be added. The exact one-trip status request reports zero
discovery time and no separate catalog probe. An older receiver may omit node details. The
report has counts, medians and maxima, not request arguments, identities or
screen content. The existing warm SSH flags are independent of these timings.

Android status keeps device selection fresh and batches the five fixed snapshot
probes over one non-interactive USB shell. The fast path therefore uses two ADB
invocations including enumeration, down from six. An unavailable optional
observation stays unknown; a failed, unsupported or malformed batch uses the
existing individual reads after a bounded attempt. Navigation preflight never
uses the batch or cached screen/lock state.

Do not cache provider admission or USB authorization. On 001 with #919, five
isolated catalog-only samples gave medians of 7 ms for installed manifests,
244 ms for provider spawn and handshake, and 1 ms for the tool list exchange
(no phone access). Caching the manifest or tool list would save little and
cannot replace fresh admission. Compare `usb_calls`, `usb_ms`, and the same
end-to-end status test after deploying the batch. Revisit persistent transport
and provider workers in #918 only if timed results still show material startup
or transport cost, or unacceptable higher-percentile latency under concurrency.
