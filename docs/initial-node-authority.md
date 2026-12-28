# Initial node authority

Watchtower authenticates the principal and requires the live execute scope.
The operator's initial eligibility decision is bound to a registered host key.
An enrollment record, reachability, a read credential or an RPC identifier
alone cannot authorize execution. Both admission and final SSH delivery read
the current protected inventory through the same rule. A grant withdrawn in
the published snapshot between checks stops delivery. Visibility of revocation
depends on snapshot publication and freshness. Already running work is not
retroactively cancelled.

Use the existing node_exec path for administration. The pinned SSH connection
uses the restricted relay key and sshd ForceCommand. The fixed sudoers rule
selects the configured nonroot installation account. The receiver checks the
transition context and the effective account from root-controlled policy.
SSH and sudoers are the OS trust boundary. Environment values are consistency
checks only and cannot isolate the installation account from its own processes.
Only that account's existing local permissions apply. An OS denial remains a
denial. Do not add a root receiver, tool grants or an application exception.

Provider calls retain catalog, read/execute, principal and input checks.
The ordinary execute relay carries the existing request ID as the tools/call
JSON-RPC ID for correlation. It conveys no privilege or replay permission.
External authorities, capacity, deadlines, request binding and receipts stay
in effect. Relay-only and Windows targets retain their own restrictions.

## Migration and rollback

No data migration, token reissue, bootstrap, sudoers change or new manifest
field. Before rollout verify the current enrollment projection and SSH pins,
the installed forced command, the selected nonroot UID and provider support
for string JSON-RPC IDs. Direct launches without the relay transition fail
closed. Hold incompatible hosts for review. Never infer grants from local
sudo capability. Validate with an isolated test target before fleet rollout.

To roll back, restore the previous reviewed Remote package through the manual
deployment path on the affected components. Keep inventory, identity policy,
revocations and request ledgers intact. Reconcile in-flight receipts by ID
before considering a new request. Never replay an uncertain write.

## Secondary decision inventory after #1315 and #1316

* Standard receiver maintenance now verifies both existing settings from
  one reviewed apply. See [rollout and recovery](satellite-runtime-profile-rollout.md).
  This does not authorize a new host or raise a resource limit.
* Removed the unused approved_sources argument from inspect_rpc and its
  per-server copy. The only production caller was the HTTP handler. Internal
  callers now pass just the wire payload. Startup still composes the catalog
  and make_server validates the supplied mapping. JSON-RPC syntax alone
  grants nothing. tests/infrastructure/test_mcp_source_federation.py covers
  valid and malformed names, mismatched and destructive entries, disabled
  routes and successful backend dispatch. tests/test_workspace_inspect_mcp.py
  exercises the HTTP handler without a catalog attribute.
* Removed the duplicate pilot target table. manual_deploy_policy now binds
  exactly arthexis/ocpp-reports on gway-001 and ocpp-abb-1 to their original
  fixed executables. No recipe is inferred from enrollment or installed files.
  manual_deploy_async calls manual_deploy_broker.authorize_deploy, which
  checks registration, identity, reachability and resolved revision. The
  executor checks the same binding again and requires an immutable SHA.
  tests/core/test_manual_deploy_recipe.py verifies both paths, the request
  shape and negative cases. The Git resolver had an unused policy import,
  now removed. Its fixed URL protects a separate network boundary. Keep
  quality_repository for gway-004 and REPOSITORY_RE for repository_retirement.
  Retiring the pilot requires evidence of inactive consumers and reconciled
  receipts. No second human grant was found in the pilot.
* Retained confirm=true. mobile.py forwards the dispatch arguments to
  mobile_deploy_dispatch.dispatch. Neither the target nor the request ID
  establishes intent to POST appliance-deploy.yml. The GitHub credential
  identifies the sender. Observation through mobile_deploy_follow is separate.
  tests/mobile/test_deploy_dispatch.py covers absent consent, replay and
  uncertain results. Preserve this check until all clients express the same
  explicit intent elsewhere.
* Box owner and timer workflows stay out of this migration. Reconcile
  outstanding receipts, prove replacement acceptance and absence of consumers,
  and preserve media consent and records before retiring auxiliary routes.
