# Single-owner MCP authentication (#725)

## Normal operator use

On the trusted Watchtower console, after separately authorized release:

```sh
sudo gway-remote bearer issue --days 30
```

Enter the bearer privately in the GWay Remote Connect screen. There is no scope
picker or separate initialization command. The first issuance initializes the
single stable operator principal and the credential in one transaction. Further
issuances preserve the principal. The console does not require a passkey.
If an existing optional passkey issuer is enabled, it retains signed assertion,
allowlist, rate limit and receipt checks and issues the same operator type.
A single existing allowlisted administrator may bind on first signed issuance;
an ambiguous allowlist fails closed, without creating or enrolling an admin.

## Compatibility (first issuance only)

A fresh registry creates a stable random principal, distinct from the bearer ID.
If exactly one historical execute/combined root exists, it is automatically
preserved as the stable principal, even if the old credential expired or was
revoked. Neither that credential nor its original scope is reactivated.
If multiple historical execute roots exist, the registry cannot determine
which already owns the Arthexis association. It issues nothing and prints a
short diagnostic. Select the existing owner-associated public root once, from
independent owner administration, without comparing secret material:

```sh
sudo gway-remote bearer issue --days 30 --adopt-existing-root EXISTING_OWNER_SUBJECT
```

The optional selector accepts only an actual historical execute/combined root,
never a read-only, machine or OAuth child credential. It is refused after
initialization. Other historical roots retain their exact receipt ownership;
there is no blanket aliasing or transfer. Existing owner association matching
the stable ID remains unchanged. Only an exceptional mismatch uses the
independent owner Workbench migration in Arthexis #816. The receiver continues
to require an authenticated principal and scope, not a caller assertion.

## Security and compatibility

Legacy read-only credentials are never elevated. Legacy refreshes retain their
original scope until expiry/revocation; stale consent and code exchanges cannot
cross the initialization transaction. Machine-specific observer, probe, feed,
LCD and request credentials retain their exact grants. Existing wire scope
names remain compatible; the normal operator UI authorizes both. Internal tool
effect classification, node eligibility, pinned trust, receipt ownership,
OAuth PKCE/client/redirect/resource validation, expiry and revocation remain.
Revoking a credential invalidates its descendants, not other operator bearers.
Retain the historical receipt and association records. Never paste secrets in
chat, source, logs or issues.

Existing legacy renewal stops after operator initialization. The existing
private renewal policy may explicitly opt into operator renewal with
`operator = true` only after installing an already-authorized operator
credential and reconciling the existing state. It checks stable principal
continuity before sending or promoting a replacement; no new sudo grant or
scheduler is implied. See [renewal policy](bearer-renewal.md).

## Release and acceptance

Source tests are hermetic. No production deployment, live issuance, migration
or association change is authorized by this PR. Before rollout, confirm the
paired revisions and current provider health. Preserve existing private
registry, ledger and Arthexis backups using normal approved procedures. The
gateway and OAuth service must share the active credential registry. The
optional existing passkey issuer must use that same registry if enabled; its
historical default differs. Do not enable a disabled issuer.

After separately authorized first issuance, check actual caller admission
(read=true and execute=true) using `mcp_source_status`, the existing owner
association and historical receipt access. Verify the observation plan before
refresh; never dispatch a new task as a diagnostic. If the owner-associated
root is ambiguous or not present, report the specific mismatch rather than
guess, silently link another subject, or rewrite receipts. Rollback after
issuance requires reviewed compatibility handling; retain the identity tables
and historical records.
