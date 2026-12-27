# Watchtower preparation for an already enrolled quality receiver

This is a source-only step for #1286 and #641. No workflow, shell entry point,
new MCP operation, grant, enrollment or installer is enabled by this module.
The current state is **blocked for execution**.

## Route audit

* Watchtower enrollment and identity are authoritative in the existing
  enrollment ledger. Read its protected snapshot. Do not enroll an existing
  node again. [Remote-only](remote-only-bootstrap.md) covers fresh devices.
* [Appliance Deploy](../.github/workflows/appliance-deploy.yml) lists 004
  but rejects any target other than 001. The generic managed repository list
  for 004 must remain empty. [Backend](../.github/workflows/deploy-backend.yml)
  updates the controller and gateway, not the quality receiver.
* [Satellite maintenance](satellite-runtime-profile-rollout.md) requires a
  separate restricted route. Its node operations only admit 002 and 005.
  The historical 004 owner transport in #620 is outside this workflow.
* [Quality registration](quality-manual-deploy.md) assumes a trusted checkout
  and an updated receiver. A node without that receiver cannot publish its
  own first declaration through deployment_run. The existing local repair
  playbook is not a Watchtower transport. Never activate the receiver inside
  an executor transient unit or detach a process to escape the update gate.

## Preparation contract

A future authorized Watchtower handler can call
`quality_receiver_plan.prepare` with a trusted controller checkout, the exact
externally reviewed Remote SHA and the existing authenticated execute decision.
Do not pass a caller-supplied path or trust an execute field from a request.
The default denies access. This check does not authenticate a caller or decide
whether main, CI, owner approval or a maintenance window is acceptable.

The plan binds the canonical receiver Git archive and committed installer,
playbook and runner digests. Its registration object supplies the three
preview inputs for quality-registration.yml. No apply flag is emitted.
The plan cannot be used as an authorization token.

Before any live work, the backend owner must reconcile the original unresolved
receipt without replay. Establish whether an independent authorized
Watchtower maintenance transport already exists on the installed receiver.
If absent, report that prerequisite to the owner. Do not silently substitute
a general shell, alternate runner, profile grant, or new credential.

Only a separately reviewed implementation of that transport could stage
the exact checkout, check charging and service state, invoke the guarded
installer outside the executor, and return a correlated terminal receipt.
Compare the observed installed archive SHA-256 and the node-bound discovery
and preview projections with `verify_observations`. An observation match does
not establish health or authorize a subsequent rollout. Preserve all
transaction, Discover, receipt and backend gates. This preparation covers
Remote alone.
