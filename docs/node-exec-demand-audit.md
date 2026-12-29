# Watchtower node_exec demand audit

The existing owner-only reliability projection reports ledger outcomes and
receipt latency. The public node result operation resolves one owned request.
The Rust migration exporter is designed for offline migration of private
material. The file and artifact APIs transfer bytes. These contracts do not
provide a bounded, aggregate sequence measurement.

This owner-local reporting operation reuses RequestLedger.read_connection on
the installation's fixed Watchtower ledger. That reader requires the ledger
owner's OS identity and private directory and file modes, rejects symbolic
links, and uses SQLite mode=ro and query_only. Use the existing reviewed
owner job identity. There is no caller-selected path, SQL, program, principal
scope or node filter. The command never opens an SSH session, changes a ledger
or DDL, or registers an MCP endpoint. The existing Reports and source-status
paths are untouched.

## Execute through the fixed owner job

In a dedicated audited Python environment install
requirements/node-exec-demand-audit.txt. These dependencies are opt-in and
stay outside the gateway's runtime dependency set. The fixed executable
invocation is:

    python3 -B -m gway_remote.node_exec_demand_audit --end-date YYYY-MM-DD --days 60

The job accepts only the half-open UTC day window ending at the supplied
exclusive date, up to 62 days. Deliver only the complete stdout JSON to the
already authorized private report destination. A nonzero result supplies no
accepted report. Before scheduling, bind those fixed arguments and the
destination to the existing owner authorization, run a single job at a
time and enforce an external process deadline with finite kill escalation.
Do not register it as a generic shell, file, SQL or download operation.
No job registration or remote ingress is included here.

## Coverage, cost and privacy

A single SQLite read transaction supplies all keyset pages. There is no
public pagination cursor. The maximum is 50,000 matching rows, 128 rows per
page, 64 KiB per command, five million SQLite VM instructions, 50 ms on
lock contention, and a sampled monotonic deadline of 15 seconds. Exceeding
the whole-report budget emits no partial JSON. The SQL input uses stored UTC ISO 8601 creation dates and retains the
correct day even within a microsecond of midnight. Other timestamps have
no attributable window in this report. Payloads
beyond the per-command cap are counted as unavailable to the parser. The
SQLite deadline and row checks are independent. Process scheduling must
bound an individual parser call or blocking OS operation externally. Use a
reviewed quiet job window rather than attaching the work to request serving.

The legacy table joins execution and deployment history. A deployment-like
prefix is excluded and explicitly counted as ambiguous; it does not prove
that the row was a deployment. Periodic, fixed health and other paths held
in separate tables are outside this census. The profile version does not
determine the shell grammar. The legacy /bin/sh input is inspected with the
Bash grammar and tagged as an approximation. Unsupported or opaque syntax
does not establish how many commands ran. Lifecycle state is per request.

The public shape contains only fixed categories, counts, UTC dates, a
classifier version and at most 25 closed-taxonomy family combinations
with at least five requests each. It contains no original IDs, text,
arguments, node names, principals, keys or output. Keep the whole report
private. The classifier never executes or expands shell text. A candidate
is a syntactic hypothesis about argv separation, not a proof of behavior.

The isolated CI workflow uses synthetic ledgers to verify permission
refusal, unchanged bytes, pagination across a competing committed write,
caps and aggregate privacy. Installing, approving and scheduling the fixed
owner-side job is a separate operational decision. The multiple-command
proposal remains independent.

