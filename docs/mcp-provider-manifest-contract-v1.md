# Node-owned MCP manifest contract (v1)

This documents the **existing** backward-compatible on-disk contract. `MANIFEST_SCHEMA_VERSION=1` is a parser constant; v1 manifests have no `schema` key. Introducing a new key requires a separate migration.

- Installation directory `/etc/gway-mcp-providers` is root-owned, not group/other writable, and never symlinked. Only `<source_id>.json` manifests are read. `agentops.runtime.json` is policy, not a provider.
- Root-owned manifest is a regular non-symlink file, maximum 8192 bytes, not group/other writable. Exact fields: `source_id`, `revision`, `executable`, `argv`. Unknown fields fail closed.
- Source ID matches filename and registry syntax; revision is a full 40-character lowercase hex SHA. Executable is an absolute normalized non-symlink regular file, executable but not group/other writable. Fixed argv starts with executable.
- Installer must create immutable release first, publish a complete correctly owned temporary manifest, and atomically rename it. Rollback atomically restores prior manifest pointing at prior release. Identical content and permissions must yield Ansible `changed=0` on second run.
- Provider owns tool declarations. Read requires explicit safe MCP annotations; ambiguous/destructive tools require execute. Watchtower enforces bearer scopes and routes over authenticated transport, without a per-tool approval registry.
- Invalid manifests fail closed; runtime provider failures return typed non-secret codes. Never disclose paths, tokens, stderr or command arguments in public errors.

#474/PR #488 validates isolated Ansible convergence, rollback and missing/timeout errors. #487 D+E will expand rendered deployment and release checks.

## Rust-style local provider preflight (#1396, block 2)

The new local topic `provider` starts with the offline structural-validation
operation from Rust's R9a workflow. It reads a bounded Rust-style manifest
v1 declaration and returns only a sanitized structural report.

```sh
gway-remote provider validate provider.json
gway-remote provider validate --manifest provider.json -j -M
gway-remote provider validate - -j -t < provider.json
```

The selected manifest can be a regular file or standard input, not a link,
device or pipe on disk. A duplicate positional/flag source is an error.
Unknown envelope, tool and schema fields, duplicate JSON keys or tool names,
invalid types, oversized input and unbounded schemas are refused. Classification
of read and execute annotations is reporting only. It does not grant scope.
Timing is written to stderr; JSON is a single report on stdout. All operations
in this increment are non-mutating.

This is a **structural preflight only**. The report explicitly says
`artifact_verification: not_checked`, `registered: false`, `changed: false`.
The command does not open or hash the manifest's named executable, run it,
scan arbitrary checkouts, publish an installed manifest, or change the live
catalog. The structural digest is not artifact integrity or authorization.
The Rust model of verified product-owned local registration and atomic catalog
generation is the next increment. Keep the existing root-installed manifest
boundary and existing authenticated transport until a compatible migration
has been reviewed. There is no remote provider registration operation here.

The structural checker retains numeric minimum/maximum bounds (exact signed
64-bit integer declarations; interoperable finite number bounds), boolean
uniqueItems, default annotations, the reviewed repository/digest and fixed key/cursor patterns
and the UUID format. Opaque ASCII cursor declarations require explicit bounds
within 1–768 characters. Other patterns/formats are rejected. Defaults are
preserved, not inserted. This operation does not check invocation values,
register providers or alter runtime authorization.

For the existing bounded workflow-input metadata, a homogeneous object
with `additionalProperties: {"type":"string"}` and no named properties
or required keys is structurally recognized. The offline checker does not
authorize or invoke the operation. Other schema-valued maps remain excluded.
Existing handler authorization, reviewed branch and input checks are unchanged.


## Installed-binding evidence (#1403)

The local operation `provider verify-installed` compares a v1 declaration
with the existing administrator-installed provider registration, including
the exact source, full revision and immutable argument binding. The declared
stable executable must resolve to that installed artifact. It streams and
checks the digest of the already-registered regular executable without
running it and rechecks the binding. It returns only sanitized evidence.

```sh
gway-remote provider verify-installed provider.json -j -M
```

`registered: true` describes the existing registration, not a new grant;
`changed: false` and `runtime_catalog_verification: not_checked` are explicit.
Missing, mismatching or changed bindings fail without changing discovery,
transport, scope or installation state. This closes the artifact verification
step; registration publication remains a separately reviewed migration.

## Local registration: first read-only CSMS adapter

`provider register` is a node-local administrative operation; no new MCP
operation is exposed. The initial adapter accepts only the existing CSMS
read-only tool declaration, matches the fixed installed active service and
data directory, and requires its existing administrator-owned enabled,
read-only policy. It verifies the installed artifact digest and publishes
the same protected legacy `ocpp.json` contract atomically when absent.
An identical registration is unchanged; different registrations (including
deployment/execute declarations) are refused, not replaced. The product's
existing activation/withdrawal and recovery controls remain required.
No executable is launched by registration.

`-M` verifies eligibility without publication. The report is local evidence,
not runtime catalog attestation. This first adapter does not admit arbitrary
executables or sources. Other product adapters and the removal of legacy
discovery must follow reviewed parity and recovery validation.

The same local topic also provides `provider list` (all currently protected
registrations; source and revision only, no executable paths or claims about
live tools) and `provider unregister` (the first adapter's exact read-only
CSMS registration by source and recorded revision). Both support JSON and
timing; withdrawal supports `-M` preview, does not stop services, touch data
or alter product policy. An absent registration (including an absent registry directory on first installation) is an unchanged success;
a different revision, execute or legacy deployment declaration is not
removed. The product installer must serialize withdrawal with its existing
activation lock and perform withdrawal before removing the runtime.

## Product-neutral reconciliation of installed providers

An already administrator-published source can use the same register CLI to
reconcile an exact existing binding, including declarations of execute tools.
The shared reconciliation engine does not name products or invoke the
executable, grant scope, create an unapproved registration, or replace a
different revision. It accepts the current read/execute declarations as
metadata only and returns `already_registered`, `changed: false`,
`authority_changed: false` and `runtime_catalog_verification: not_checked`.
It does not use annotations as authorization or change the existing
authenticated transport. A missing/conflicting binding requires the owning
product's established privileged publication lifecycle.

The earlier scoped CSMS read-only publication adapter remains a temporary
compatibility path until its consumer migration is complete; it is not part
of the product-neutral reconciliation engine. Other product installers retain
their approved publication and withdrawal until their specific lifecycle and
parity are reviewed. Never interpret a caller-supplied executable declaration
as new authority.
