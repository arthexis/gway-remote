# Android fleet access through Watchtower

The mobile API credential is not a Watchtower credential. It stays scoped to
the saved mobile endpoint. The stable Android application can link a separate
session in its browser using the existing Watchtower operator proof, public
client `gway-remote-android`, PKCE S256 and the exact verified HTTPS app link
`https://remote.arthexis.com/oauth/android/callback`. No key issuer is added to
the app. Watchtower derives the same root principal from the linked child and
enforces its existing grants and live node declarations.

## Activation checklist

- Install a reviewed backend including the optional Android OAuth client.
  Activate it only with `GWAY_MCP_ANDROID_OAUTH_ENABLED=1` in the existing
  reviewed Watchtower link service configuration, not in the mobile API.
- Review the three exact paths in
  `deploy/mcp-bearer/nginx-android-oauth.conf.disabled`. Only include this
  fragment in the existing HTTPS vhost after the operator verifies the
  installed link-service revision. Do not log query strings or token bodies.
- Independently check the published production APK's asset digest and use
  `apksigner verify --verbose --print-certs` on those bytes. Compare the
  single certificate against the release signing evidence, not a debug or
  USB canary build. Offline, render a new staged file using
  `python3 scripts/render-passkey-assetlinks.py --app-links-only --signing-cert-sha256 VERIFIED_CERT --output STAGED_FILE`.
  This mode grants no passkey relation. It binds only
  `com.arthexis.gwayremote`; the app manifest still limits the claimed URL
  to the exact HTTPS callback. Validate JSON, mode, the existing TLS vhost,
  and the one expected certificate before activating.
- There must be exactly one owner of
  `https://remote.arthexis.com/.well-known/assetlinks.json`. If an existing
  association has statements, do not overwrite it or enable duplicate Nginx
  locations. Review how to preserve those statements first. Snapshot and
  restore only the newly managed Android routes, static file and link-service
  opt-in on failure; never reset the existing OAuth registry. Verify Nginx
  syntax before reloading. A successful safe preflight serves the static JSON
  and a no-store fallback on a GET of the fixed callback without parameters.
  `/connect/android` is POST-only; its GET intentionally returns 404 and is
  not an activation signal. An unauthenticated request must not mint anything.
  Prove the App Link resolves to the signed app.
- Verify the original registered client still links and refreshes. No mobile
  identity may be synthesized from the mobile API key.
- Android stores the rotating child separately. If a response is uncertain it
  does not retry the spent refresh token. Disconnect on Android removes
  local material; revoke the parent on Watchtower if server-side revocation
  is needed. Existing Watchtower policies determine scope and expiration.

## Read-only release gate

Use a reviewed authorized Watchtower principal and only fixed reads:

1. On Android link in Configuración; do not enter credentials into an agent
   chat or a test script. Verify a denied scope never produces an enabled
   control.
2. Compare Nodos against `node_list` and `node_capabilities`. Pull to refresh,
   switch selection while loading and verify stale data cannot move to the
   new selection. Unknown reachability is not offline.
3. Find the real CSMS provider nodes through `mcp_catalog_inspect`; verify
   `ocpp__charger_list` and bounded stored-evidence detail per target using
   the same principal. No OCPP wire commands, live RFID or status claims
   outside the provider's declared projection.
4. Resolve deployment repositories by exact node-owned declared alias, not
   by similar tool names. Compare discovery and read-only preview; do not
   actually deploy during Android navigation. A declaration SHA is not an
   installed SHA. Show an unconfirmed request without restarting it.
5. Inspect LCD and sound capabilities only. The current direct provider path
   originates at Watchtower and must not label a different node as the
   origin. If true node-to-node forwarding requires its separately scoped
   ingress grant, leave it unavailable rather than repurposing execute
   authorization or a local API token.
6. For Cotizaciones confirm the non-secret canonical HTTPS
   `GWAY_REMOTE_ODOO_ORIGIN` in the existing mobile API service configuration
   and the per-order vehicle evidence. Do not infer from a template.
7. After publishing the exact signed APK, install in the USB lab Android via
   the built-in updater; use scope `published` in the acceptance workflow to
   verify the installed digest, signer, version and the read-only screen walk.
   Do not change device security settings or acceptance gates to force a pass.
