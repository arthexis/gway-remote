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
