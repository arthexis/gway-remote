# MCP performance: scoped repo reads and list profiling
Both the new checks-only HTTPS route and Watchtower performance samples are
**off by default**. Existing provider permissions, discovery, Odoo routes,
and accepted HTTPS tools remain unchanged. This patch adds no listener,
credential, cache or SSH reuse policy.

## Checks-only repository context
Only explicit `node: "gway-001"`, a repository and PR number, and exactly
`sections: ["checks"]` (optional `include_workflow_jobs: false`) qualify.
The federation still uses the existing discovery and read-scope admission.
Both TLS peers must opt in. Before dispatch only, an unavailable eligible
HTTPS worker falls back to the existing SSH read. A request that was handed
off is never replayed over SSH. Full context, reviews, workflows, and other
nodes are out of scope. The provider must already advertise its supported
`sections` schema (gway-repo #21). The cutover workflow has dedicated
preflight, enable, verify, and rollback phases for this flag.

Benchmark the same small checks-only result before and after the flag.
Record end-to-end median and p95, corroborate HTTPS samples with gateway
receipts, and compare PR metadata plus ordered check identities and states.
Initial SSH reference on #977: 8.428 / 8.845 / 9.419 s (median 8.845 s).
Reconfirm at cutover with a fixed PR and revision and settled CI. Do not extract or log check
messages, arguments, or credentials. Disable the flag if parity or verified
improvement fails. The approval to prepare this PR is not a cutover.

## Watchtower samples
`GWAY_MCP_PERF_PROFILE=1` emits `gway_mcp_perf_v1` JSON lines to the gateway
journal for a finite set of common federated calls. Each line contains only
a static public tool label, transport class, whether SSH followed an
eligible HTTPS worker miss, fixed outcome class, and integer durations.
No repository, node label, argument, response, token, caller, or identifier
is recorded. Per-call state is request-local and discarded on completion.
Turn on only for a reviewed measurement window, use existing journal
retention, and turn off after collecting it. Use the authorized log
operator; do not expose a metrics endpoint. Feed an already authorized
bounded timestamp window of plain journal messages to
`python3 -m gway_remote.mcp_perf_profile` to obtain count, errors,
fallbacks and nearest-rank p95 by tool and transport. Untimed stages are
null, and a window above 100,000 samples is rejected rather than truncated.
Forwarding includes provider execution and upstream API time, not just wire
time. Treat p95 from small samples as descriptive, not a service target.

## AgentOps list observations and migration gates
Three read-only connector samples on 001 (Dec 7 UTC), with no mutations:
- `recurring_list`: 4.959 / 5.098 / 5.667 s, 1 definition, 1 issue,
  6 audit records, ~2.2 KB unwrapped response.
- `scheduled_list`: 4.708 / 5.233 / 5.796 s, 4 schedules,
  ~2.7 KB unwrapped response.

These wall times cannot establish the DB share. An isolated cloud
fixture using AgentOps' SQLite schema and `snapshot` implementation
(9 samples per row-count pair, one definition) measured:

| Issue rows | Audit rows | Snapshot p50 | JSON encode p50 | Serialized size |
|---:|---:|---:|---:|---:|
| 1 | 6 | 0.24 ms | 0.02 ms | 1.9 KB |
| 1,000 | 5,000 | 9.42 ms | 4.83 ms | 1.31 MB |
| 10,000 | 50,000 | 99.08 ms | 49.01 ms | 13.20 MB |

These are synthetic local timings, not ARM64 timings. They show that an
unbounded result can outgrow the provider frame even when scanning the
database is fast; they don't explain the live 5 s result.

Code inspection:
`recurring_store.snapshot` reads three complete tables, including audit
history even when it isn't needed. `scheduler.list_schedules` reads all
rows and then calls the observer for records with relevant in-flight
states. List profiling is included in the common measurement path so real
discovery and forwarding times can be compared with the existing indexed
get calls. No scheduling payloads are retained.

Do not page after the gateway receives these full responses: that would
leave the node's DB work, observer calls, and response unbounded. The
provider owns the database and the public schemas. A subsequent AgentOps
provider change must add optional pagination while preserving its legacy
envelope:
- Schedules: keyset by existing `(run_at, schedule_id)` order, fetch
  `limit + 1`, then observe only the returned page, after ending the
  read transaction. Test ties, insertions, read-only access, and bounded
  observer invocations.
- Recurring: separate explicit definition, issue and audit pages.
  Use their existing ordered keys (`id`, `definition_id/issue`, and
  audit `id`); never fetch the other sections for a paged call. Keep
  queries and serialized bytes bounded and measure indexed-access cost
  separately from transport. A populated second page must be tested in
  synthetic fixtures if production doesn't have one; do not seed
  production state for a benchmark.

Only add the corresponding HTTPS list contracts after those provider
operations are reviewed and installed. Legacy list calls stay on SSH.

## Paged schedule and recurring reads over HTTPS

After AgentOps #199 is installed on 001, this gateway may opt in to two
independent v3 read routes. Each requires an explicit `node: "gway-001"`,
an explicit `limit` from 1 to 10, and an existing discovered read route.
`recurring_list` also requires `section: "definitions"` or `"issues"`.
Audit, unpaged calls, larger pages and other nodes keep the existing SSH
path. The node validates the same typed request and calls only the
declared read-only provider. Invalid cursors are rejected by the provider;
fallback only happens if HTTPS did not hand off the request.

The two flags are off by default. Use the existing typed cutover workflow
to preflight, enable, verify or roll back either route independently.
Benchmark each section and schedules against the same paged call on SSH,
without seeding production. Compare ordering, row identities and the next
cursor. Verify HTTPS receipts before attributing speed gains to HTTPS. If
data changes, take matched samples again; do not conflate paginated reads
with the previously measured whole-ledger response.

## Next three read-only routes on 001

These independent opt-ins keep live discovery, the existing provider's read
permission and the normal pre-dispatch SSH fallback. They add no direct
discovery shortcut or alternate provider, identity, shell or write path.

| Tool | Exact eligible request after selecting 001 | SSH median | Sample response |
| --- | --- | ---: | ---: |
| `repo__github_workflow_list` | Repository, explicit limit 1–10, optional page 1–50 | 5.708 s | 1,349 bytes (5 definitions) |
| `agentops__daily_health_status` | No tool arguments | 4.953 s | 2,365 bytes (13 claims) |
| `repo__pr` | Repository and exact positive PR number | 6.083 s | 2,389 bytes (#977) |

Three serial samples per tool. These are connector wall times with HTTPS
disabled for these routes. The repo lists page at GitHub, and AgentOps
already reads at most 30 recent claims without creating a ledger. The
existing repo response budget, ordering, truncation markers, and payload
remain unchanged. Use fixed, independently reversible runtime phases. Before
leaving any flag on, verify live parity for the same bounded request, HTTPS
receipts, and improved wall time without mixing fallback samples.

## Issue detail, workflow health, and review summaries

Three independent flags are off by default on both TLS peers. All require
the existing discovered read route on explicit `node: "gway-001"`:

- `repo__issue`: exact repository and issue number. Same provider and body bounds.
- `repo__github_workflow_health`: explicit limit 1–20 and optional bounded
  branch. Reuses the provider that already reads one page of workflow runs
  and computes the health summary, with no new upstream query.
- `repo__reviews`: exact repository, PR number, and `summary_only: true`.
  Before enabling, verify that the active gway-repo provider advertises the
  boolean option on `tools/list` and returns a summary without review/comment
  bodies. Full reviews stay on the previous transport.

Use the dedicated preflight, enable, verify, and rollback phases after the
exact runtime has deployed. Measure an identical request before and after;
compare shape and contents with settled upstream values and verify the
typed receipt. Keep the activation off if the provider is not ready or if
parity fails. Nothing in this change restarts services or activates flags
automatically.

## AgentOps invocation summary

Only an explicit call to `agentops__observe` on `gway-001` with
`summary_only: true`, an exact `owner/repo#issue` and a UTC timestamp
qualifies. The full observation keeps its existing route. The new flag is
off by default on both TLS peers; it adds no worker or credential. The
existing read permission, discovery and pre-dispatch-only fallback apply.
The operator preflight checks that the registered AgentOps release is active
and advertises the boolean option before either peer is changed.

Collect the SSH baseline with the route disabled and the same provider
revision installed. Alternate a settled invocation and an absent invocation;
take at least three samples of each. After enabling the opt-in, repeat the
same calls with identical arguments, no other observe-summary test traffic,
and retain only elapsed time and the projected results. Require an exact match
of schema, normalized issue/timestamp, state, and all present boolean flags.
Ignore only the per-call MCP trace identifier when comparing results; unknown
flags must stay absent. The absent case must return `unknown`, not an MCP error.

For HTTPS, require a successful scoped receipt for each benchmark sample
(use a quiet, separate measurement window; a receipt from unrelated traffic
does not count). The channel only emits `outcome=returned` after authenticating
the worker and checking a successful versioned, compact reply that matches
the delivered invocation and its wire trace. Error-shaped or mismatched
responses remain visible to the caller but are not proof and are never replayed.
The workflow verifies transport evidence, not cross-transport equality;
leave the flag off (or roll back the trial) if parity or evidence is missing.
The summary avoids report content and progress snapshots in the response;
it does not eliminate reading the acceptance ledger or underlying reports.

## Linked pull requests for an issue

`repo__prs` can use the private HTTPS worker when explicitly directed at
`gway-001` with an exact repository and issue number. The existing read
admission, provider identity and repository permissions remain unchanged.
The provider still returns up to 20 linked PRs from 300 timeline events,
including both truncation indicators. No response cache is introduced.

`GWAY_REPO_HTTPS_PRS` is off by default. Before a temporary canary, confirm
the installed provider rejects malformed timeline pages, and compare the same
provider revision over SSH and HTTPS. Include an issue with links and an issue
without links. Check the entire response, including counts and truncation,
and separately verify a matching HTTPS timing receipt per call. Do not treat
a transport receipt on its own as proof of success. Preserve the existing
fallback only when the worker has not accepted the call.

The provider prerequisite is a separate rollout: the revision bound by the
active 001 repo manifest must include gway-repo #23
(`ccbc9ef7f95b2c1f0177f5175f1cbefc0d72e820`) or equivalent page-bound validation.
A normal linked-PR reply does not prove this guard. The active 001 manifest on
2026-12-19 was still at `32a5aee13d02943a893a099cfe895dcea5f60f2f`, before the fix.
Do not enable either peer until the installed version is verified; this change
does not stage, roll out, or activate the provider.

The HTTPS worker checks its installed registration before each poll and
only offers `repo__prs` for the exact reviewed release. A changed, missing,
or unreadable registration withdraws this one capability on reconnection;
other offers are unchanged. The node also checks the actual registration
snapshot used for dispatch. If the provider changes during a pending poll,
the delivered request fails closed without invoking the incompatible release
or replaying over SSH; later calls use the existing SSH path until the
reviewed release is available again. A new provider revision must be
reviewed and the runtime pin updated before it becomes HTTPS-eligible.

The owner-only cutover workflow now offers `preflight-github-issue-prs`,
`enable-github-issue-prs`, `verify-github-issue-prs`, and
`rollback-github-issue-prs`. Preflight, enable, and verify on 001 require the
node's exact active runtime to validate the installed provider registry
(including directory, manifest, and executable safety), the reviewed release
pin, and the live `prs` declaration through normal selective MCP discovery.
The check initializes and lists the provider catalog only, with the same
bounded session, identity, and read classification as node discovery.
It refuses unavailable, destructive, or incompatible declarations; it does
not invoke `prs`. Both peers must pass the existing service
and exact sudo preflight before the route can be enabled. If current policy
does not admit the route-specific commands, stop; this PR adds no privileges.
Rollback intentionally works even when the provider has changed.

The pinned gway-repo release's `src/gway_repo/mcp_stdio.py` declares
`prs` through `_tool` with exactly the required `repository` string and
`number` integer (minimum 1), `additionalProperties: false`, and
`readOnlyHint: true`. This source contract matches the preflight validator;
no schema relaxation is needed. Source compatibility is not evidence that
the release is installed or that its live catalog passes preflight.

After successful cutover and SSH/HTTPS parity, HTTPS is the normal first
transport for eligible linked-PR requests. Callers keep the same
`repo__prs` arguments; they do not choose or opt into a transport per request.
Ineligible calls and workers unavailable before handoff keep the SSH path.
Rollback restores the prior preference on both peers.
