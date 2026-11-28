# Watchtower Artifact Store — opt-in desktop canary

Integrated independently of #797; #300 remains separate. Central storage lives in the existing
Watchtower gateway process, not a new service or public URL. Both receiver
and gateway must support the existing owner-bound authenticated relay
protocol for the new internal desktop_artifact provider. No new credentials.
The legacy #797 desktop capture remains unchanged when the feature is disabled.

## Contract

Enable only with reviewed provisioning of a private dedicated directory at
/var/lib/gway-mcp-exec/artifacts and GWAY_ARTIFACT_STORE_ENABLED=1 on the existing
gateway. Use the explicit watchtower-artifact-store.yml staging playbook (no restart or
activation); the directory must be owned by its existing OS identity, mode 0700,
not a symlink; the path deliberately reuses the existing gateway writable sandbox. Pillow is needed for JPEG preview. Do not enable against an
unreviewed live gateway. The producer must use the existing arthe identity on
gway-001, with a private /var/lib/gway-desktop-artifacts directory, existing
root-managed compositor grant, and pinned stdio registration. No new listener,
shell browser action or public download endpoint. The raw producer methods
are internal, not part of public tools/list. Existing OAuth root principal
binds every object and stable request ID; possession of an ID grants nothing.

1. desktop__capture(node=gway-001, request_id=32 hex) returns an opaque central
   artifact ID immediately after staging (or an unconfirmed receipt).
   Same request never captures twice. A lost reply reconciles by repeating the
   request ID and using artifact__collect, not by generating another capture.
2. artifact__collect(artifact_id) pulls one bounded 64 KiB chunk over the
   pinned owner-bound relay, verifying manifest and offset. Repeat only
   pending transfer until available. Final SHA-256, PNG dimensions and length
   must match before any bytes become readable. This explicit resumable
   operation avoids long HTTP calls, background jobs and a new scheduler.
3. artifact__info/list/download/preview are owner-scoped read operations;
   delete and collect require execute. Download works with text-only MCP
   clients and a SHA-256 check. Preview is a bounded JPEG through the existing
   gateway; raw full PNG is never embedded in one response.
4. Delete revokes and removes the central file, with best-effort source discard.
   Capture consent is separately revocable and required before and after
   capture. Revoking it does not retroactively revoke an already authorized
   stored image; use artifact__delete. Source spool expires after 15 minutes.

Limits: PNG only for first producer; original compositor output scale, up to 16 MiB and
32 million pixels; no fallback resize on capture. Central quota 1 GiB,
source quota 64 MiB, central TTL 24h, source TTL 15min, 128 records per
owner, 4096 global. Pending objects reserve maximum size before capture.
Expired receipts are inaccessible regardless of cleanup. Central physical cleanup
uses the existing gateway serve_forever loop at most once per minute, in batches
of 64, plus cleanup on store activity; there is no new daemon or scheduler.
Source cleanup runs on transfer completion, explicit discard, store activity and the already-authenticated five-minute gway-001 periodic health submission; bounded best-effort pruning cannot change the health outcome. Before activation confirm actual disk budget and source cleanup. No backups of
private pixel data by default. This increment intentionally excludes generic
uploads, audio/PDF producers, public URLs, cross-owner sharing and OCPP.

## Acceptance

First verify isolated integration including wrong owner, wrong scope, stale
or revoked capture consent, lost response, duplicate request, out-of-order or
corrupt chunk, quota, expiry and deletion. Then review exact CI and existing
receiver/gateway deployment admission; do not silently alter the production
gateway. On gway-001 validate pinned producer, disabled-by-default capture,
one explicit short-lived grant, actual original image staging and central
collection, independent SHA, preview, revoke and delete. Verify direct
external ChatGPT discovery and download, without publishing private pixels.
The current ChatGPT connector does not yet expose the previous desktop tool;
do not treat internal catalog discovery as end-to-end client acceptance.
