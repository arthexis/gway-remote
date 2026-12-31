# Manual Arthexis deployment to ABB

Only the owner can start Reconcile Arthexis main on ABB from GitHub Actions
on the Remote main branch. The historical filename is retained for existing
dispatch clients. There is no scheduled reconciliation. A manual request must resolve the current main to one owner-merged,
same-repository PR with an exact base, tested tree and squash or merge
parentage. Owner merge is the authorization under the current zero-review
ruleset. A policy change requires a fresh review of this adapter. Require
the three effective GitHub Actions contexts plus clean installation,
classification, Python 3.12 tests and Gitleaks within seven days.
Only the latest exact PR evidence is eligible. Duplicate, partial, skipped
or ambiguous evidence prevents admission. Before the scanner emits its
exact PR marker, all four legacy push workflows must also pass.

Roll out this adapter first, after review and separate authorization.
Verify the public GitHub read permissions and exact evidence through the
hosted admission step before authorizing the consumer cutover. A missing
revision means stop. Never use a real deployment as a test. Both admission
and the existing last-minute recheck must agree on the current main SHA.

## Evidence deadline and recovery readiness

Before merging, record the earliest UTC job start across all four required
workflows, including classification, installation and scanning. Add exactly
seven days to that start. Both admission checks must finish within the
window. At the exact deadline the time check still passes. Immediately
afterward the revision is ineligible. Leave margin for review, queues and
the second check. A job that starts Monday at 10:00 UTC and merges Sunday
at 22:00 UTC leaves at most twelve hours, even if it completed much later
than it started.

Do not rerun a merged PR to renew evidence. The guard reads the current
run attempt and requires the run update and job completion to be no later
than the merge. A post-merge rerun can invalidate previously valid evidence
even when it succeeds. An older green attempt cannot restore admission.
If evidence expires or changes, stop and request owner review. Do not
dispatch a deployment to test eligibility or edit timestamps or receipts.

### Cutover blocker for active releases

The hosted gate precedes every mode, including preview, retries and
`reconcile_active_provider`. The second gate also precedes the provider
branch on the runner. Even an unchanged, healthy, already installed main
cannot receive manifest repair through this workflow after expiry. An
empty revision can skip the deployment job without a failed workflow.
Confirm the explicit operation receipt before reporting a repair.

Before consumer cutover, agree on a separately reviewed recovery path.
Proposed scope only, currently unavailable:

- Use a dedicated manual owner-only request with fresh approval bound to
  the active SHA, immutable release digest, prior successful deployment
  receipt and a single expiring request ID. Require the current Remote
  revision, current Arthexis main and installed revision to agree.
- Under both existing locks, recheck identity, provenance, service health,
  cleanup and receipt state. Reject races or ambiguous evidence. Limit
  changes to the existing provider manifest, with verified scope ceiling,
  rollback and durable outcome. Forbid staging, switching releases,
  migrations, retries, restarts or arbitrary commands.
- Treat first installation or upgrade after expiry separately. It needs
  newly authorized, complete exact-tree verification and an independent
  admission contract. A provider repair receipt cannot authorize it.
  Keep the current gate closed until a reviewed alternative exists.

## Deployment execution

Hosted CI admission stays on GitHub. The deployment lane runs directly
on the `ocpp-abb-1` Linux X64 runner as the existing ABB owner account,
with no gway-001 or SSH hop. Staging changes only the Arthexis pin, preserving the existing Reports
declaration even when its upstream changes. Existing shared locks,
root-owned recipes and the node-local durable deployment broker remain
authoritative. The request ID is deterministic per SHA; failed or
uncertain receipts are never automatically replayed. Check the receipt,
activation journal and active release before any manual recovery.

Ordinary deployments of already-active healthy revisions are no-ops. A successful rollout
requires exact activation, local health and unchanged OCPP service
process identities. The canonical activation recipe provides a SQLite
backup and rollback; a pending activation blocks subsequent deployments.
No DNS, ingress, runner registration, provider activation or new secrets.

Use an owner-only dispatch with `preview_only=true` and no recovery inputs
to verify the local route without staging or changing anything. See
[ABB-local deployments](../abb-direct-deploy.md) for the cutover sequence.

## Persistent email and default administrator

The root-owned /etc/arthexis/site.env is independent of product revisions.
For an explicitly public web installation set ARTHEXIS_PUBLIC_WEB=1,
ARTHEXIS_RECOVERY_ORIGIN to the canonical HTTPS origin and
ARTHEXIS_DEFAULT_ADMIN_EMAIL to the owner's registered address. The
deployment seed provisions admin only when configured and absent; an
existing owner or account mismatch requires explicit operator reconciliation.

Use a dedicated authorized SMTP sending identity. Configure the separately
owned /etc/arthexis/mail.env (root:root, 0600) locally with sudoedit, never
through command arguments, Git, chat, or CI secrets/output:

- ARTHEXIS_EMAIL_ENABLED=1
- ARTHEXIS_RECOVERY_EMAIL_ENABLED=1 (enable password setup/recovery)
- ARTHEXIS_EMAIL_HOST, ARTHEXIS_EMAIL_PORT
- ARTHEXIS_EMAIL_SECURITY=starttls or ssl
- ARTHEXIS_EMAIL_USER, ARTHEXIS_EMAIL_PASSWORD, ARTHEXIS_EMAIL_FROM

Do not enable delivery with placeholder credentials. SMTP settings are not
copied from OCPP and are never generated or overwritten by deployments.
Both the runtime service and transient schema maintenance process load these
files. For GWay Mail use ARTHEXIS_MAIL_PROVIDER_MODE=gway and configure the
independently provisioned private HTTPS origin and client identity paths
(ARTHEXIS_GWAY_MAIL_ORIGIN, ARTHEXIS_GWAY_MAIL_CA, ARTHEXIS_GWAY_MAIL_CERT,
ARTHEXIS_GWAY_MAIL_KEY). Set the sender address and enable recovery only
after the provider is authorized. No remote SMTP credential copy is needed.

Arthexis startup, deployment migrations, health and web requests perform no
relay network operation in GWay mode. The deployment schedules a separate
oneshot worker via arthexis-mail.timer, never waits for message delivery.
One invocation processes at most one intent, starts at boot after 60s or
60s after the prior worker becomes inactive, and is bounded to 45s by
systemd including DNS/TLS stalls. A failed short reachability probe leaves
pending intents untouched. A delivery with uncertain outcome is not
automatically replayed. Expired ordinary message bodies are cleared;
recovery intents contain no token and expire locally after 25 minutes.
Stop the worker before backup and migration; do not restore its old
attempting state as a new pending send.

The SMTP alternative remains independently configured. No mail is sent
by the deployment itself. Explicit operator mail status with --connect
is a diagnostic, not an application readiness gate.

## Explicit recovery of a clean failed deployment

A failed ordinary attempt is never automatically replayed. After reviewing
the cause, confirm the exact current Arthexis main pin has green hosted CI,
the previous release remains healthy, the activation journal is absent,
and the failed broker receipt has verified cleanup. Correct and review the
GWay installer through its ordinary PR process.

The existing owner-only workflow dispatch accepts an optional
`retry_failed_request` containing the exact 32-hex predecessor receipt ID.
It must be in the deterministic chain for the admitted current Arthexis
revision, terminal failed with a nonzero exit code and verified cleanup.
The new ID is derived from the application revision and predecessor; repeated
dispatches of the same predecessor reconcile the existing child, never
launch it twice. A subsequent manual run observes the latest recorded
attempt without automatically initiating another. Uncertain or independent
same-revision receipts require reconciliation instead.

Only for this explicit retry, the root-owned staging script may replace
`arthexis.yml` for the same pin, after preserving the old bytes in
`.failed-<request-id>.arthexis.yml`. All other pinned assets must be identical.
A differing archive, activation pending marker, changed pin or existing
child receipt blocks restaging. Reports recipes and policy are preserved.
The installer still rejects incomplete application releases; this is not a
mechanism for bypassing activation recovery or changing historical receipts.

## Private webhook configuration

The optional root-owned 0600 site.env accepts the existing legacy webhook
signing setting and the explicitly scoped key-store and legacy-scope
settings. The key-store path, when set, must be
`/var/lib/arthexis/webhook-keys`. The legacy scope binds the numeric
repository identity, owner epoch and canonical arthexis repository name.
Configuration is validated without logging values. Deployment does not
generate, copy, rotate, delete or enable webhook credentials, change
site.env, or provision subscriptions. Activate the scoped store only
through separately authorized Arthexis lifecycle operations.

## Reconcile the active provider without reinstalling

If activation has succeeded but post-activation discovery failed, retain
both the deployment receipt and activation backup. After correcting the
installer contract, the owner may dispatch the existing main-only workflow
with `reconcile_active_provider=true` and no `retry_failed_request`. This
requires the exact admitted application main already active, a complete
root-owned release, correct Git identity, a healthy process and loopback
listener, and drained deployment receipts (verified cleanup for failed
attempts of that revision). It holds the ordinary ABB reconciliation and
deployment locks, clones the reviewed GWay main, and runs only the provider
reconciliation playbook. The already running private socket is verified,
not reinstalled or restarted. No release staging, migration, backup,
application restart, broker accept or receipt rewrite is needed.
OCPP and Arthexis process identity must remain unchanged.

The installer validates the live catalog schema and the federated receiver enforces the installed provider’s scope ceiling. Individual tool additions and removals do not require a Remote release.
The provider owns its webhook operation names and contracts. Its release
tests verify webhook behavior; the Remote installer rejects malformed or
duplicate declarations but does not require a particular version or tool
count. An unavailable socket still fails the discovery gate before manifest
publication.
Owner binding and existing authenticated scopes still apply. No new
OAuth grant, generic provider call or subscription is created.
An ordinary reconciliation of an already active release refuses a stale
manifest instead of falsely reporting full success.

## Manual Intercaller attachment

Only for active Arthexis a0690ea38ad3c5beb0e009fd43e41fef57939cf4.
Select **Reconcile Arthexis main on ABB** from Remote main. Enable only
`install_intercaller`. Do not combine with preview, retry or provider repair.
This mode shares both ABB locks, checks receipts and requires a healthy,
already active exact release. It does not stage an application, migrate
data, alter the MCP catalog, or install any compiler on the server.

The pinned public ZIP for c68889f4d4f508620cafb597a6993f586877e202
is 39,136,689 bytes with SHA-256
`f4d446ff88c3ebffcd30a072f71109d1bb71b8db87b54b3f0987b8f551422d74`.
The helper verifies the byte pin, member paths, types, size budget, CRCs
and required members without extraction. It installs the root-owned 0444
archive under /opt/arthexis and a service-specific 0444 systemd drop-in
named 60-intercaller.conf. No edit to site.env or runtime.env is required.

On the first attachment only Arthexis restarts. If activation or local
checks fail, the helper removes its new override, reloads systemd, restarts
Arthexis and checks that the routes closed again before removing new
assets. A matching healthy installation is a no-op. Unknown files,
inconsistent state, failed rollback or interrupted activation require
owner review. Do not overwrite or bypass them. The versioned pin persists
across Arthexis restarts. Review the pin again before changing the worker.

Check the Actions log for INTERCALLER_VERIFIED and
ARTHEXIS_INTERCALLER_ACCEPTED with both repository revisions. Confirm
the public homepage and /1967, then run a real example on /intercal and
/uranus in Chromium. A green local route probe alone cannot certify
browser execution or the external proxy.
