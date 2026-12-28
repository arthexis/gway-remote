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
* The approved_sources parameter of mcp_bearer_gateway.inspect_rpc is
  unused by the JSON-RPC shape check. Its caller passes the cached mapping.
  make_server and startup still validate configured catalogs. The explicit
  two-argument call in tests/infrastructure/test_mcp_source_federation.py
  exercises compatibility. Remove the unused parameter separately after
  migrating callers and proving malformed names, unknown tools, changed
  declarations and read-only access remain denied at their proper boundaries.
* manual_deploy_async calls manual_deploy_broker.authorize_deploy. The
  broker, manual_deploy_git and manual_deploy_recipe use validate_deployment
  to bind repository, destination and revision on the legacy pilot. This
  limits a different operation from shell execution. quality_deploy and
  repository_retirement import other contracts from the same module.
  Source references do not prove active installations. Require evidence of
  retired callers and reconciled receipts before removing the pilot. Keep
  quality and repository validation covered independently.
* mobile.py dispatches to mobile_deploy_dispatch.dispatch. Its confirm=true
  is explicit intent for an external workflow, independent of authentication.
  mobile_deploy_follow uses observation only. Preserve confirmation, target
  validation and ambiguous-result deduplication. See tests/mobile/test_deploy_dispatch.py.
  Removal would require equivalent explicit intent in every supported client.
* Box owner and timer workflows stay out of this migration. Reconcile
  outstanding receipts, prove replacement acceptance and absence of consumers,
  and preserve media consent and records before retiring auxiliary routes.
