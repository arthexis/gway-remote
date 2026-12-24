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


## Diagnostics Android — P4.4a (read-only, staged)

Diagnostics is available in the CSMS charger detail. It discovers only
canonical ocpp_controller__diagnostic_targets, ocpp_controller__diagnostic_history
and ocpp_controller__diagnostic_analysis, from provider ocpp_controller,
with explicit node advertisement, gway:read and no legacy alias.
If any route is missing, no diagnostic provider call is made.

Proposed companion provider contract:
- targets: node and charger_id; reply has schema
  ocpp-controller/diagnostic-targets/v1, node, charger_id, source_ids.
- history: node, source_id, charger_id, page, event_page; returns the
  Reports history envelope with an additional authenticated node field.
- analysis: node, source_id, charger_id, sha256; returns the Reports
  analysis envelope with an additional authenticated node field.

The provider must own admitted node/source/charger bindings. Android never
infers a source from a node. Multiple sources require explicit selection.
Only validated bounded evidence is rendered; no raw logs, paths, URLs,
capabilities or credentials. Changing selection discards previous results.
No writes, polling, SSH or fallback. This is a staged client contract,
not an installed provider. The companion provider must integrate existing
Watchtower principal admission and reviewed service bindings before activation.
ABB relay policy remains unchanged. A later increment adds preview,
explicit confirmation and persistent request identity recovery.

Field acceptance, after separate authorization: lab evidence on 001;
missing/denied catalog leaves diagnostics unavailable; switch node/source
during a read; compare history and findings with Reports; verify no OCPP
wire command is sent. No device security changes.


P4.4b companion: arthexis/ocpp-controller#2 implements the three staged
read tools over the existing owner-bound provider protocol. GWay Remote
classifies ocpp_controller as owner-bound, so legacy calls cannot bypass
the verified principal path. No manifest is installed; no new route is
advertised or granted merely by this classification. The provider launcher,
existing Reports session resolver and operator/CP bindings still need
reviewed host configuration and lab acceptance before activation.


### P4.4c — Request preview and explicit confirmation

If both canonical diagnostic_preview and diagnostic_submit are advertised
with gway:execute for the selected node, the app checks readiness using a
fresh UUID and shows the exact node, origin, charger and Collector
destination in a confirmation dialog. Cancel sends no GetDiagnostics.
The preview is held only in memory and bound to the current access token;
a changed or refreshed token fails closed rather than switching identity.
Before submit, the app synchronously commits the non-secret request ID
to a private per-target ledger, then makes one typed call. A lost response,
process interruption or cancellation does not generate another ID or
automatically retry. No credentials, raw receipts or log contents are stored.
A reserved target is intentionally blocked until P4.4d exact recovery.
Accepted means direct acknowledgement, not Collector receipt.
Provider #2 advertises write tools only with an explicit host submitter;
read-only hosts expose neither. No production grant, installation,
long-running worker or new credential is added.


### P4.4d — Recovery and terminal closure

New submission now additionally requires exact diagnostic_status read
advertisement. The private per-target ledger recovers the saved ID when
reopening the screen or restarting Android. It performs one read after
submission/re-entry and on explicit Consultar progreso; no repeating
worker or automatic submit is used. The server checks receipt ownership
before accessing CSMS. Missing claims, revoked access and failures retain
the local block. Exact verified Collector terminal states or a durable
confirmed pre-dispatch rejection without contradictory evidence allow
explicit closure; closure compares the saved ID again before deleting it.
A received digest links to the existing bounded findings viewer.
If a send never reached Controller, absence is not proof of rejection:
operator reconciliation is required; there is intentionally no force-clear.
No production activation or physical device test is implied.

### Synthetic diagnostics lab entry

The OCPP CSMS screen offers a separate, explicitly labelled gway-001 lab
entry only if the canonical read identity declaration exclusively names 001
and all three diagnostic read declarations admit that node. It does not
add the synthetic charge point to normal CSMS evidence or alter field nodes.
The operator expands the entry to request their own verified identity over
the existing OAuth session; the exact schema, node, read scope and 24-hex
identifier are checked, with no token or local fallback. The identifier is
shown in memory only, not persisted. Once verified, the existing diagnostics
screen queries SIM-DIAG-001; the server still decides all access. No automatic
account creation, write grants, or submission. Physical acceptance requires
the reviewed Android release and the actual bound Watchtower operator.
