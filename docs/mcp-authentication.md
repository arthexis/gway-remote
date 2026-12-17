# MCP operator authentication (#725)

## Target

One human operator, one bearer type, one stable operator identity. Operator
bearers authorize ordinary read and execute MCP operations. Tool effect
classification, node admission, host trust, execution limits, receipt ownership,
OAuth PKCE/client/redirect/resource validation, expiry and revocation remain
enforced. Machine credentials (observer, probe, feed, LCD and requests) retain
their exact existing grants. Legacy read and execute credentials are never
upgraded. The two existing OAuth scope strings remain wire compatibility
metadata; new operator consent has no scope picker and grants both only after
proof of a newly issued operator parent.

## One-time migration (not automatic)

Before any production activation, verify the existing Arthexis ExternalAccount
subject and historical Watchtower execute root using independent authorized
operator administration. The anchor must be an existing root with execute or
combined scope, not an OAuth child, read-only root or machine credential.
An expired/revoked historical execute root can identify history but is not
reactivated. Verify the existing passkey administrator identity independently.
If Arthexis's subject differs, stop: review an explicitly authorized one-time
owner association migration through existing governance, never silently
rewrite receipts or transfer another root's identity. No new association is
needed when the anchor matches the existing owner.

After reviewed rollout and explicit migration authorization, at the trusted
Watchtower root console only:

```sh
sudo gway-remote bearer initialize-operator EXISTING_EXECUTE_ROOT --passkey-principal EXISTING_ADMIN
```

Confirm the exact independently verified identity when prompted. This writes a
singleton identity record, not a credential or grant. It cannot be overwritten
by a second initialization. Existing roots, descendants, receipts and account
rows remain unchanged. Newly issued full operator roots map to that persistent
historical principal, independent of their own expiry. Their access/refresh
descendants must still validate the actual credential lineage. Revoking one
root invalidates its descendants but not the operator or another root. The
historical anchor's revocation does not reactivate or invalidate new roots.

## Read-only preflight checklist and acceptance procedure

This is an operator procedure, not an automatic deployment or enrollment.
Do not run the mutation commands until the paired release and migration
are separately authorized.

1. Confirm the reviewed Watchtower and Arthexis revisions and service health.
   Preserve the existing registry, receipt ledgers, Arthexis database and
   configuration through the normal protected backup procedure. Do not print
   secrets or copy the bearer registry into an issue or chat.
2. In the independently authenticated Arthexis Workbench, inspect **GWay operator
   identity** and record the current owner epoch, association ID, version and
   public subject. The page is read-only unless the owner submits the explicit
   one-time mismatch migration. Do not use the MCP connection to approve it.
3. On Watchtower, identify the actual registry, execution ledger and existing
   administrative passkey database. Verify the running gateway and OAuth link
   use the same credential registry. If an already enabled passkey issuer is
   used, verify its protected configuration also points to that registry
   (the administrative CLI has a different historical default) and the selected
   passkey principal is already allowlisted. Do not enable a disabled issuer or
   create a new passkey administrator for this migration.
4. Inspect only public root IDs, scopes, validity and receipt counts. For the
   installed canonical registry and default request ledger, this is read-only:

```sh
sudo python3 - <<'PY'
import sqlite3
from contextlib import closing

with closing(sqlite3.connect(
    "file:/var/lib/gway-mcp-auth/credentials.sqlite3?mode=ro", uri=True
)) as db, closing(sqlite3.connect(
    "file:/var/lib/gway-mcp-exec/requests.sqlite3?mode=ro", uri=True
)) as ledger:
    for row in db.execute("""
        SELECT c.key_id, c.scope,
               CASE WHEN c.revoked_at IS NOT NULL THEN 'revoked'
                    WHEN c.expires_at <= strftime('%s','now') THEN 'expired'
                    ELSE 'active' END
        FROM credentials c
        WHERE c.scope IN ('gway:execute','gway:execute gway:read')
          AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.key_id=c.key_id)
        ORDER BY c.key_id
    """):
        count = ledger.execute(
            "SELECT count(*) FROM requests WHERE principal=?", (row[0],)
        ).fetchone()[0]
        print(*row, "receipts=", count)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='operator_identity'").fetchone():
        print("enrolled identity:", db.execute(
            "SELECT principal,passkey_principal FROM operator_identity WHERE singleton=1"
        ).fetchone())
PY
```

   Adjust paths only to the verified active service configuration. A missing
   database/table or differing issuer registry is a blocker, not permission
   to create or repair one. For an already configured passkey ledger, inspect
   the existing admin identity using a read-only SQLite connection:

```sh
sudo python3 - <<'PY'
import sqlite3
from contextlib import closing

with closing(sqlite3.connect(
    "file:/var/lib/gway-webauthn/admin.sqlite3?mode=ro", uri=True
)) as db:
    for row in db.execute("""
        SELECT principal, count(*) FROM credentials
        WHERE revoked_at IS NULL GROUP BY principal ORDER BY principal
    """):
        print(*row)
PY
```

   These counts are inventory, not proof of ownership or of allowlist admission.
   Correlate the selected historical root with the existing owner association
   and the exact historical receipts needed for acceptance. If receipt owners
   differ, do not consolidate them or guess an anchor. Stop for separate
   owner review. Verify an active enrolled passkey administrator and the actual
   issuer configuration independently.
5. With explicit approval for initialization, use the command above with the
   verified root and passkey administrator. Type the confirmation phrase
   `initialize-operator` only after checking both values. Run the read-only
   inventory again; the enrolled identity must match, and the receipt counts,
   credential rows and Arthexis epoch/association must remain unchanged.
6. If the existing association matches, no Arthexis mutation is needed.
   If it does not, stop until the owner separately approves the reviewed
   one-time mismatch procedure. The immutable historical receipt principals
   are not changed.
7. Only with authorization to issue a live operator bearer, run the ordinary
   issuance command below. Disconnect/reconnect using the normal OAuth screen;
   enter the bearer privately. Do not record the bearer or OAuth tokens.
   Confirm verified caller admission read=true and execute=true from
   `mcp_source_status`, rather than its legacy classification counts. Verify
   the same owner-bound plan for the existing execution and the owned
   historical request/receipt through authorized read or result operations.
   A subsequent refresh or dispatch requires its own existing admission and
   operational acceptance; do not start a new task for this check.
8. Verify machine credential health independently; retain legacy credentials,
   renewal state and all historical records. Retirement of any specific
   credential or automated full-operator renewal is separate authorization.

## Ordinary operator use (after migration)

```sh
sudo gway-remote bearer issue --days 30
```

The existing trusted console/TTY boundary issues one full operator credential;
the passkey issuer uses the same registry identity only for the enrolled
administrator after its existing signed assertion and receipt checks. No scope
selection is needed. The operator screen accepts the bearer and Connect.
A legacy parent cannot create a new operator OAuth session; existing legacy
OAuth refreshes retain their exact scope until expiry or revocation. Dedicated
machine credentials and explicit legacy CLI scope flags remain supported
during migration. Before initialization the old linking flow still works and
bare operator issuance fails closed rather than issuing or elevating a legacy
token.

Never paste bearer plaintext into chat, logs, issues, URLs or source. Revoke by
the actual credential's public key ID, not the stable principal. No automatic
revocation of old credentials. No second operator identity or arbitrary root
alias API. Do not reset Arthexis's owner epoch for bearer renewal.

The existing automated legacy execute-only renewal stops on explicit operator
initialization, preserving its state and all other renewal policies. Full
operator automatic renewal needs separate reviewed configuration and authority
acceptance; do not silently widen the old scheduler's privileges. Ordinary
operator renewal uses the existing console or passkey flow and reconnects
without changing the Arthexis association.

## Acceptance and rollback

Hermetic tests must verify initial migration fencing, both scope checks, old
read/execute isolation, legacy refresh, dedicated machine scope isolation,
new-root/refresh/reconnect/restart identity stability and revocation of one
root without affecting another. Correlate actual caller admission separately
from catalog classification. Verify historical receipt ownership and actual
Arthexis observation plan, then refresh only under separate live authorization.
No deployment, issuance, live migration or production association change is
authorized by this source PR.

Roll back application code only with a reviewed compatibility plan; the old
verifier does not understand new root-to-identity mapping. Preserve registry
tables and history. Do not delete rows, remap principals or reset the owner
epoch. A rollback after issuance requires independent owner review and
explicit revocation/reconnection decisions.
