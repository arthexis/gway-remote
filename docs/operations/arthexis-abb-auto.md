# Arthexis automatic deployment to ABB

The owner authorizes automatic reconciliation of Arthexis main on
ocpp-abb-1. Arthexis runs quality, package, compatibility and secret scan
on GitHub-hosted runners for each main push. GWay's main-only workflow
runs every five minutes (GitHub scheduling is best effort), or on an
owner manual dispatch. It admits only the current exact SHA with all
four successful push workflows. A newer main supersedes an older one;
the workflow does not install stale intermediate revisions.

Hosted CI admission stays on GitHub. The deployment lane runs directly
on the `ocpp-abb-1` Linux X64 runner as the existing ABB owner account,
with no gway-001 or SSH hop. Staging changes only the Arthexis pin, preserving the existing Reports
declaration even when its upstream changes. Existing shared locks,
root-owned recipes and the node-local durable deployment broker remain
authoritative. The request ID is deterministic per SHA; failed or
uncertain receipts are never automatically replayed. Check the receipt,
activation journal and active release before any manual recovery.

Already-active healthy revisions are no-ops. A successful rollout
requires exact activation, local health and unchanged OCPP service
process identities. The canonical activation recipe provides a SQLite
backup and rollback; a pending activation blocks subsequent automation.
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
launch it twice. A subsequent scheduled run observes the latest recorded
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
The 20-tool contract adds `arthexis_webhook_status` (read) and
`arthexis_webhook_enable` / `arthexis_webhook_disable` (execute);
their readOnlyHint, destructiveHint, idempotentHint and openWorldHint
must be the expected boolean values. The manifest-only webhook recovery
requires the full 20-tool catalog. Missing, duplicate, unknown or
misannotated webhook tools fail closed before manifest publication.
Owner binding and existing authenticated scopes still apply. No new
OAuth grant, generic provider call or subscription is created.
An ordinary reconciliation of an already active release refuses a stale
manifest instead of falsely reporting full success.
