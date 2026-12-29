# Preparing the enrolled gway-004 receiver

gway-004 is the quality node selected for the first Rust canary. This contract
prepares evidence for its current Python Remote receiver. The Rust rollout
has its own implementation and acceptance criteria.

## Authority and normal route

Use Watchtower's authenticated execute service and existing pinned node
transport. The preparation helper takes the pin already selected by that
service after principal and scope admission. It reuses the current registry
eligibility check from #1315. The caller supplies the trusted controller
checkout and reviewed commit. Neither caller data from an MCP request nor
operational role metadata authorizes execution.

The application broker resolves a local declaration before dispatch in
`mcp_deployment_resolver.resolve_deployment`. That path can update registered
applications. Its checkout and runner describe executable material. They
do not determine the installation account's administrative authority.

For the Remote receiver itself use the existing Watchtower node_exec channel.
The guarded archive installer already supports same-epoch switches. The
live-update option binds that mode to the requested node and artifact.
An incompatible transition needs an operator outside the draining executor.
The legacy satellite workflow targets other machines. Fresh enrollment and
host identity repair address different lifecycle events.

## Historical backend evidence

* [Run 52358321461](https://github.com/arthexis/gway-remote/actions/runs/52358321461)
  reported unresolved Watchtower recovery after provisioning the supervisor.
  Joint acceptance was skipped. Keep the historical outcome unresolved and
  preserve the no-replay disposition.
* [Inspect run 52364269548](https://github.com/arthexis/gway-remote/actions/runs/52364269548)
  observed the retained transition and the original pointer.
* [Run 52369529657](https://github.com/arthexis/gway-remote/actions/runs/52369529657)
  failed inside the supervised Watchtower transaction.
* [Inspect run 52372343636](https://github.com/arthexis/gway-remote/actions/runs/52372343636)
  reported an absent journal and the verified active runtime at
  `8463712ebeb3b2ba366a5848fe2164755944c505`. Its latest supervisor failure
  details were unavailable. This records the runtime observed at inspection.

## Compatible receiver update

1. Reconcile backend health and ownership of historical requests first.
   Confirm active Watchtower eligibility, installed account, current package
   digest and live epoch. Confirm the field node can tolerate the operation
   and charging is idle. Use an approved clean checkout of the reviewed
   Remote commit, with the installer and imported helper bytes verified
   against the reviewed source before privileged execution. Stop on missing
   local authority, incompatible epochs, insufficient time or missing files.
2. Compute the target archive digest with release_artifacts.committed_archive
   over gway_remote. The 004 plan records this digest and the separate
   application registration metadata. An installed deployment declaration
   is optional for receiver maintenance.
3. Preview and submit this fixed installer invocation from the verified
   checkout through the usual execute channel. Replace fields with the
   authenticated node, selected account, exact reviewed commit and digests.
   Keep a single durable request ID and the ordinary execution deadline.

       sudo -n /usr/bin/python3 -IB scripts/install-package-archive.py --source . --root /opt/gway-remote --guard-executor --expected-executor ACCOUNT --live-update NODE REVISION TARGET_ARCHIVE_SHA256 CURRENT_ARCHIVE_SHA256

4. The existing package lock serializes activation. A stale pointer fails
   unless it already selects the expected target. A compatible update keeps
   the old immutable package for running workers. Failed import verification
   restores and checks the previous pointer. A process loss during switching
   requires inspection of the selected pointer, request and job cleanup.
   Query node_result with the original ID. Never replay uncertain execution.
5. Require a successful terminal receipt and verify the node, commit, digest
   and verified flag with verify_receiver. Confirm the selected pointer and
   a fresh authenticated health result independently. If a subsequent
   rollback is needed, review the previous release and authorize a separate
   compatible transaction using the observed active digest. Keep its receipt.
6. After optional quality registration, verify discovery and the public
   preview with verify_observations. This is separate application evidence.
   Active receiver health alone cannot establish a successful field rollout.

## Separate Rust pilot declaration

The quality broker recognizes `gway_remote_rust` and the existing
`quality-registration.yml` playbook selects its own checkout. The existing
owner, target, exact revision, runner preview and SHA-256 checks apply.
Continue to send the deployment request to the Python receiver on its
existing SSH route. A separate enrolled listener carries only Rust
pilot execution.

Registration requires a reviewed `quality-deploy` runner in the pinned
Rust checkout. Its preview must produce the exact schema 1 declaration.
Before publishing with `quality_apply`, the approved runner must verify
the exact merged ARM64 archive and checksum, activate only the pilot
units and preserve the previous release and Rust ledger during
rollback. The owner must also have a way to verify the installed
revision and health independently of the runner's exit status. This
catalog change supplies no privileged package installation entry point
and does not publish a declaration on a node.
