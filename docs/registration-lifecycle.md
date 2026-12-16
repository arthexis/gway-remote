# Watchtower registration lifecycle

Run on the authorized Watchtower root console. Status/history never show URL bearers,
credential material or hashes. The bootstrap command itself is private; do not paste it
into issue comments or logs.

- `gway-remote register status`: compact one-row-per-node view.
- `gway-remote register status NODE`: node-specific enrollment, attestation, recent
  authenticated WireGuard handshake (unknown if absent), ledger execution eligibility,
  bootstrap profile/expiry and reset state. Eligibility is not proof of live execution.
- `gway-remote register status --json`: legacy unfiltered session array for automation.
  `status NODE --json` returns the node overview; `status NODE --all --json` and
  `history NODE --json` return session arrays.
- `gway-remote register renew NODE --minutes 60`: renews the exact outstanding
  unconsumed, unrevoked profile. Explicitly revoked/consumed sessions are not revived.
  Committed full-profile enrollment requires the separately authorized continuation
  or an explicit reviewed reset. No credential is minted by renewal.
- `gway-remote register revoke NODE`: invalidate outstanding bootstrap URLs for only
  this node. Standalone invitations are unchanged; existing session-ID revocation remains supported.
- `gway-remote register reset NODE --dry-run`: inspect before any destructive action.
- `gway-remote register reset NODE --confirm-reset`: explicit destructive intent;
  invalidates unused URLs, removes only an exact enrollment-owned WireGuard block
  and matching runtime peer, preserves former ledger identity/eligibility in the
  journal, and retains all original invitation, session and operation receipts.
  Explicit revoked identities and disabled execution eligibility block reset.
  Unexpected/unmanaged peer or configuration changes require operator review.
  If interrupted, repeat the same confirmed reset. A pending reset fences issuance.
  Collector authorization and independently pinned SSH trust are not modified.
  A fresh profile bootstrap is a separate operator action; do not automatically
  re-pin a changed host key or grant additional access.

Field acceptance requires actual console bootstrap, Collector verification and
scoped execution checks; a completed reset or a green test suite is not field acceptance.
