# MCP authentication and bearer provisioning

This document describes the existing operator authentication workflow for GWay Remote. It is not a deployment or enrollment runbook. Follow the currently installed CLI and runtime declarations for supported commands, scopes, and operational behavior.

## Existing authorization model

- The public OAuth/MCP boundary distinguishes `gway:read` and `gway:execute`. Read-only access must not dispatch execute operations.
- An authorized operator needs a combined parent and an explicitly consented combined OAuth grant for operations requiring both read and execute. Legacy single-scope parents remain unchanged. Scope enforcement, node eligibility, pinned identity and existing execution safeguards remain in effect.
- No separate authentication step, approval workflow, new service account, or new MCP tool is introduced by these instructions.
- Do not interpret credential issuance as permission to enable nodes, change SSH trust, or deploy services.

## Issuing and protecting an operator bearer

The console CLI issues legacy **single-scope** credentials. From an appropriately authorized Watchtower session, this example grants execute only (not read):

```sh
sudo gway-remote bearer issue --scope gway:execute --days 90
```

For a deliberately read-only client, use `--scope gway:read` instead. For both scopes use the existing passkey-controlled [Watchtower administrator issuer](android-v2-stage-c-watchtower.md), when already enabled and authorized. Do not issue a combined token through an ad hoc script, database edit or alternative issuer. The example is not a requirement to issue or rotate a token for an already-authorized connection.

The current issuance CLI requires TTY input and output. Authorized automation or an operator may use a **protected pseudoterminal** to transfer the one-time credential directly into an owner-only secret destination. This is an implementation detail of the *existing* issuance path, not an extra approval or credential mechanism.

Never place bearer plaintext in shell logs, CI logs, issues, chat or agent transcripts, URLs, or repository files. Do not display a credential merely to prove a deployment. Keep existing credentials until their normal expiration or revocation; no new token is needed per command.

Revoke a bearer using its public key identifier, **not** its secret:

```sh
sudo gway-remote bearer revoke <key-id>
```

## OAuth connection behavior

Use the existing OAuth browser-link flow and the operator bearer of the appropriate scope. Choose **Read and execute** with a combined bearer to authorize both permissions. A legacy execute-only bearer cannot satisfy explicit combined consent. A deliberately read-only connection must remain read-only and must not be silently elevated. The legacy execute selection remains available for compatibility.

Refreshing tool discovery is not credential issuance or a permission change. Reconnection, where required by the existing OAuth access-token lifetime, reuses a still-valid operator bearer; it does not create a new per-command approval.

## Owner-bound credential rotation (P0)

The parent bearer ID is the federated principal; OAuth refresh or reconnection with the same valid parent preserves it, while issuing another parent does not. Combined consent resolves both scopes to the same parent. Never infer a new principal is the old owner, extend an expired parent, alias roots, or accept a caller-provided owner identity. A new parent alone is not proof of an Arthexis association.

Before a planned rotation, inventory existing scope, expiry, owner epoch, external-account association and dependent receipt ownership through authorized read-only interfaces. Prefer reconnecting with a still-valid already-associated combined parent. If it is unavailable, stop until independent owner administration is available. The existing Arthexis governance `link_account` and `revoke_account` services require the authenticated current owner and emit audited account events; use an existing reviewed owner-authenticated interface, not raw SQL, a shell impersonation, or an MCP association bypass. Explicit owner approval is required for a replacement association; it must preserve the current owner and epoch, existing execution bindings and historical observations. Do not invoke owner recovery merely to rotate a bearer: recovery changes the epoch and invalidates existing associations and grants.

A separately approved rotation must verify the new root and both scopes against the authenticated issuer, then use the current-owner Workbench replacement contract staged in arthexis/arthexis#816. The local association is replaced atomically under its current version and owner epoch; the retired row stays historical. There is no overlap for the selected association. Reconnect normally and test the same owner-bound read plan before any refresh. Independently authorize retirement of the old provider parent only after accepted readback; if readback fails, stop for owner review, never automatically reactivate the old association. Prior receipt ownership must remain fenced to its historical principal; no arbitrary transfer of execution receipts. If an owner-authenticated association interface or stable rotation contract is unavailable, report the blocker rather than inventing a new one. Do not revoke the previous parent or modify production in this procedure's implementation/CI. #1092 and arthexis/arthexis#814 require live acceptance separately.

## Acceptance boundary

OAuth and scope isolation are centralized gateway contracts. Revalidate live
independent OAuth authorization when that boundary changes (including token
validation, scope classification/enforcement or authorization transport).
Ordinary feature changes inherit the existing authorization contract and must
pass applicable gateway and provider scope regression tests, authenticated
functional acceptance and receipt reconciliation when relevant. Do not require
new credentials, manual token export or a separate live OAuth acceptance client
for each feature merely because it consumes the shared authorization path.
This policy does not relax scope enforcement or release/publication gates.

## Historical implementation material

The retired `docs/m3-b2b3-activation.md` described an M3 milestone, early gway-001-specific relay setup, and field acceptance steps. Its original contents remain in Git history and **must not** be treated as current deployment instructions. For node enrollment, relay configuration, identity and deploy operations, consult the relevant current implementation and dedicated operational guidance rather than reviving milestone-specific steps.
