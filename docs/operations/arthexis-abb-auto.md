# Arthexis automatic deployment to ABB

The owner authorizes automatic reconciliation of Arthexis main on
ocpp-abb-1. Arthexis runs quality, package, compatibility and secret scan
on GitHub-hosted runners for each main push. GWay's main-only workflow
runs every five minutes (GitHub scheduling is best effort), or on an
owner manual dispatch. It admits only the current exact SHA with all
four successful push workflows. A newer main supersedes an older one;
the workflow does not install stale intermediate revisions.

The deployment lane runs only on the existing gway-001 trusted runner.
No Arthexis source executes on the bastion. The pinned ABB SSH owner
route stages only the Arthexis pin, preserving the existing Reports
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
files. After activation commits, the local administrator_account command
claims pending setup intents; never replay uncertain external sends. Failed
or unconfigured mail does not roll back the healthy release. Once a provider
is configured, verify an authenticated TLS connection with manage.py
mail_status --connect under the same supervised identity and environment,
then run administrator_account --deliver-pending --confirm-local-operator.
Explicit password reset uses --reset USERNAME --confirm-local-operator and
only the recorded email; it never accepts a password or arbitrary recipient.
