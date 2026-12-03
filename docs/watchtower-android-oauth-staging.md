# Watchtower Android OAuth staging

This backend-only prerequisite installs support for a separate Android OAuth
client, disabled by default. It adds no issuer, grants, credentials or active
Nginx route. The existing main-branch deployment stages the reviewed runtime.
Android APK changes are tracked separately.

## Review before activating

- Confirm the exact link runtime revision and check the original OAuth
  client's authorize URL and token flow. Never log proof, codes, tokens, or
  query strings on the new callback.
- Verify the published production APK's digest and its single signer with
  `apksigner verify --verbose --print-certs`. Render a staged association:
  `python3 scripts/render-passkey-assetlinks.py --app-links-only --signing-cert-sha256 VERIFIED_CERT --output STAGED_FILE`.
  This adds no passkey permission.
- In the existing `remote.arthexis.com` TLS vhost, verify that the three exact
  paths in `deploy/mcp-bearer/nginx-android-oauth.conf.disabled` have one owner
  each. If an assetlinks document already exists, preserve its statements;
  do not include a second Nginx location or overwrite its contents.
- Prepare rollback of the exact changed paths and link-service environment.
  Install the staged JSON, validate `nginx -t`, and apply only the reviewed
  routes. Enable `GWAY_MCP_ANDROID_OAUTH_ENABLED=1` only in the existing
  isolated link service. The approval for CSMS read registration does not
  grant charger commands, deploy authority, or a new Watchtower principal.
- Confirm the association returns the verified production signer and the
  callback without query parameters returns a no-store fallback. GET
  `/connect/android` is intentionally 404; the route accepts POST only.
  Confirm unchanged original OAuth behavior and test Android linking using
  the existing operator principal. If any check fails, restore the previous
  routes and link-service environment without resetting the OAuth registry.
