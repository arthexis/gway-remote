# Integrated satellite bootstrap (initially gway-003)

Opt-in draft workflow, not a deployed service. Existing registration URLs,
repair URLs, 002/005, and enrollment authority remain unchanged. The plan
binds one fresh gway-003 enrollment session to exactly four reviewed Git
revisions, the approved Watchtower relay public key, Audi San Pedro and
its independent Collector source. It contains no credentials.

## Before issuing the URL

At the trusted Watchtower console verify no active, historical, unmanaged
or archived 003 peer/source conflict. Review exact CI and compatible
releases. Make a root-owned nonwritable JSON plan with schema=2,
node/source_id=gway-003, site="Audi San Pedro",
collector="https://collector.gelectriic.com/api/replication", revisions
(object with gway-remote, ocpp-csms, ocpp-reports and gway-agent-ops full commit SHAs),
agentops_repositories (nonempty explicit subset of the four exact arthexis/ repository names; no wildcards),
relay_public_key (canonical ED25519 client public key exported from the
existing approved relay transport). Use the canonical export command
`sudo gway-remote watchtower relay-public-key gway-001`; no private key.

```sh
sudo gway-remote register gway-003 --satellite-plan /root/gway-003-plan.json
```

The short-lived URL is printed only at the operator console. Run the
printed command on the freshly imaged Pi, hostname gway-003, existing
non-root sudo operator arthe with home /home/arthe and separate management uplink; eth0 disconnected.
Never log/share the URL. The original enrollment and host attestation
precede ACK and local installers. No token is needed for subsequent
provisioning. The root-owned runner and receipts are bound to machine ID,
WG/SSH keys, session, exact plan and runner digest. It invokes canonical
local installers as the original non-root sudo user; no remote shell.
Discover DHCP/direct recovery and CSMS MCP registration stay disabled.
No forwarder activation or experimental runtime profiles.

```sh
sudo python3 /var/lib/gway-satellite-bootstrap/runner.py status
sudo python3 /var/lib/gway-satellite-bootstrap/runner.py resume
```

Resume skips successful phases; uncertain/running/failed phases block.
Reconcile actual canonical installer journal and release health before
any authorized recovery. No automatic replay. Lost ACK: verify the
matching completed attested session at Watchtower before operator
reconciling the local ack; do not reissue a fresh identity.

## Watchtower execution authorization

Find the non-secret session ID with the canonical registration status.
On the trusted root console, verify the session-bound committed enrollment,
current host attestation and actual Pi host key independently. Then:
```sh
sudo gway-remote register satellite-status SESSION_ID
sudo gway-remote register satellite-pin-preview SESSION_ID
sudo gway-remote register satellite-pin-stage SESSION_ID
sudo gway-remote register satellite-pin-apply SESSION_ID
```
Staging retains the exact prior config hash, candidate, dedicated 003 pin
and backup; apply only during an exclusive operator maintenance window.
Other entries remain unchanged. The pin uses the existing authorized
relay private identity on Watchtower only. Never copy it to the satellite.
A mismatched pin or concurrent config change requires reconciliation,
not overwrite. No gateway restart or grant is performed by pin apply.
Review the installed node relay, reload/restart only the gateway with
separate authorization and verify existing satellites. Then explicitly:
```sh
sudo gway-remote register satellite-grant SESSION_ID
```
This grants eligibility to the exact attested key only. Canonical periodic
inventory refresh retains reachability ownership. Wait for fresh inventory,
verify strict-pinned limits, then a separately authorized terminal receipt.
No change to bearer scope, command authorization, provider routing or
remote deployment grants. Do not report healthy until these checks pass.

## Collector and charger commissioning

On the actual Collector owner (currently ocpp-abb-1), independently verify
the Watchtower session and absence of 003 source history, including any
archives. From the trusted root console with this reviewed package:
```sh
sudo python3 -m gway_remote.satellite_collector stage SESSION_ID
sudo python3 -m gway_remote.satellite_collector apply SESSION_ID
```
The source token is created once in a protected per-session directory,
never printed; staged candidate appends only gway-003, preserving other
sources and bytes. Apply requires unchanged config and no 003 history.
Reconcile partial/ambiguous files, never rotate or recreate another token.
Coordinate Collector reload separately. Transfer only the protected
forwarder.toml to 003 via the authorized secret channel; install with
root:ocpp 0640 and verify canonical config. No other site credentials.
On 003 run:
```sh
sudo python3 /var/lib/gway-satellite-bootstrap/runner.py forward
```
This checks live authenticated readiness, TLS, exact source and zero cursor,
then prompts for permission and invokes the canonical Reports satellite
installer. Installer success is not replication acceptance. Verify ingestion,
ACK, dashboard source, charger-specific isolated network, private diagnostics,
actual charge, reboot and all existing satellites. Provider registration and
site network remain separate approvals. #1014 isolated runtime acceptance
precedes production commissioning; do not enable profiles on production 003.

## Acceptance limits

All code must first pass exact-head CI, then disposable clean-image tests
including interruption at each publication, real SSH/Ansible/TLS/Collector
acceptance and actual receipt reconciliation. No live bootstrap URL, secret,
enrollment, config, grant or service change is authorized by this document.

## Explicit recovery and serialized publications

The integrated registration prints a complete-download command without
redirects; legacy registration retains its existing output. The local
precheck precedes enrollment and refuses historical install state and
charger/default-route conflicts. The local binding includes operator UID.

Pin staging, apply and grant share a nonblocking lock. The grant requires
the published pin receipt and rechecks the original committed enrollment
session in the same transaction that writes eligibility. Collector staging
uses a single-source lock and excludes concurrent or unresolved sessions;
its stage and apply receipts bind the candidate hash. Reconcile a lost apply
receipt by repeating the reviewed publication only if all bytes and identity
still match. Other config writers and daemon reloads must be excluded by
an independently approved maintenance window.

For a lost ACK or uncertain installer, use root-console
`runner.py reconcile /root/reconciliation.json`. The root-private JSON
must contain session, identity (exact local binding), phase (ack, one of
the four repository names, or forwarder), decision (verified or
not_started_or_rolled_back; ACK accepts only verified), and evidence_sha256.
The operator must independently verify actual evidence (including
Watchtower's session/identity for lost ACK) and retain it securely. The
hash is an operator reference, not automatic proof of health. The previous
receipt and decision are persisted together; no automatic uncertain replay.

## Physical readiness gate (003 pilot)

Before issuing a real URL, re-review the exact merged/published release
and CI for all four repositories. Audit snapshots are not deployment
approvals. Confirm the full OS hostname is exactly gway-003 (not an FQDN);
if node.toml exists, require a protected regular file with exactly
[node] id = "gway-003". Fresh installation refuses pre-existing
warehouse and forwarder cursor databases. Never reset a cursor to zero
to conceal history. The Collector history gate rejects even a retained
003 cursor with sequence zero.

Field evidence required in order:
- Supported fresh Pi OS (Python 3.11+), nonroot sudo operator, independent
  management uplink, disconnected charger port and no eth0 default route.
- Independently reconcile historical ledger, peers, archives and source;
  verify machine identity and key fingerprints. No identity replacement
  or source reuse through this pilot.
- Before production commissioning, isolate #1014 executor acceptance
  with disposable stores and gateway, compatible rollback and no
  production runtime profile policy. Restore a clean commissioning image.
- Issue a new short-lived node-bound URL only after explicit approval;
  confirm actual TLS, enrollment, handshake, attestation, local receipt
  binding and installer health. Reconcile any ambiguous result.
- Review and authorize pin, separately reload gateway and grant
  eligibility. Verify fresh inventory, strict relay and bounded receipt.
- Review Collector source history, authorize protected staging/apply,
  reload separately, install only 003's credential, verify authenticated
  zero-cursor readiness and explicitly enable forwarding.
- Verify local CSMS/Discover/Reports services, immutable source identity,
  actual replication ACK, dashboard, charger identity/topology, authorized
  charging and reboot convergence. Compare 002/005 before and after.
  No deployment grants, unapproved provider activation or experimental profiles.

The offline suite and canonical schema checks are not field acceptance.
Other configuration writers must be excluded during publication.


## AgentOps — required satellite installation, separate activation

The fourth phase runs the owning repository's canonical
`sh ./deploy.sh --expected-sha FULL_SHA` as arthe, only after the first
three phases and explicit INSTALL AGENTOPS gway-003 confirmation.
The publisher verifies the exact installed revision and live local MCP
ping. The runner checks the selected node executor, active release and
manifest (no broker deployment declaration). Failed/interrupted AgentOps
installation has the same durable phase receipt and reconciliation rule
as other installers. No AgentOps credentials are copied or created.

The current reviewed AgentOps revision 938ccf476326ef9a39eb2cf993cd53751fce4f1a
does not enforce the legacy GWAY_AGENT_ALLOWED_REPOS variable. On 003 the
GWay Remote MCP ingress therefore permits only status until a separately
approved root-owned policy exists. Prepare the canonical private workspace,
owner-local Codex CLI and authentication using independent scoped
credentials. Verify actual GitHub access is restricted to the approved
repositories and retain operator evidence. Never copy controller credentials.

After installation and independent credential review, at the local trusted
console supply root-private JSON with session, repositories (exact plan
list), credential_scope_verified=true, evidence_sha256 (reference to retained
review evidence), codex_executable (absolute reviewed path ending in codex).
Then run:
```sh
sudo python3 /var/lib/gway-satellite-bootstrap/runner.py agentops-authorize /root/agentops-approval.json
```
This requires explicit AUTHORIZE AGENTOPS gway-003 confirmation and publishes
the canonical root-managed runtime policy first, then the session/revision/
repository/runtime-hash authorization. The latter is the commit point.
A lost receipt can be recovered only by verifying identical publication.
No broader deployment rights, automatic pickup, timers, scheduling,
recurring work, arbitrary background tasks or workspace-session mutation
are enabled by this pilot. MCP submit requires gway:execute, canonical
trusted-issue admission, and an exact authorized repo; preview/observe/report
are likewise repo-scoped. Existing bearer and Watchtower pin/eligibility
requirements remain in force. Changes to approved scope require separate
review. This is an MCP ingress restriction, not an OS sandbox or enforcement
of GitHub credential permissions inside a running agent or node_exec.
Do not activate without independently verified scoped credentials.
003 provider discovery and actual owner-local execution must be verified
in the field; no live authorization follows from offline tests.
