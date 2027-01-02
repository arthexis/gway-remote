# Ansibler adoption inventory

Initial inventory from owner repositories, 2027-01-01. Classification is
based on the committed root launcher and known installed products, not an
assertion of current field health. An existing Ansible playbook does not
by itself mean the autonomous Ansibler contract has been adopted.

| Priority | Repository | Observed state / next step |
| --- | --- | --- |
| Reference | arthexis | Native offline bundle and typed ordinary activation deployed successfully; use as the reference for the shared controller, receipt and migration boundaries. |
| In progress | gway-remote-rust | #93 merged; offline stage and guarded disposable native-service tests passed. Field installer qualification and explicit 004 pilot remain separate. |
| 1 | ocpp-simulator | #32 merged (ad2bb93955ba), shared native controller and CI passed; field installation pending a supported reviewed route. No managed declaration or workflow target on 001. |
| 1 | gway-lcd-sound | #164 merged and deployed on 001 (b29b4055efe9); workflow 53213189319 succeeded, provider pin and active release agreed, health positive. Legacy progress only reports a local SHA prefix. |
| 1 | gway-rfid | #33 merged and deployed on 001 (cd2f99e62679); workflow 53214352506 reports full installed SHA, verified outcome and positive health. |
| 2 | gway-repo | #51 merged `5e654e5`: shared controller under existing owner publication lock, exact helper bytes and unchanged immutable build/permissions; CI passed, field rollout pending. |
| 2 | gway-agent-ops | #278 merged `ea00b3b`: static Ansibler validation and actual privileged publication controller version; existing sudo boundary preserved. Owner packaging and field rollout remain separate. |
| 2 | gway-remote (Python) | #1395 merged: simpler existing ABB product-owned acquisition; receipt/target-ownership transition reviewed in #1396 alongside Rust. |
| 2 | gway-ap-kiosk | #51 merged `d84a07a`: shared controller for existing normal installation and explicit staging, same-revision no-op and portal/host safety unchanged. Field rollout pending. |
| 2 | aeon-score | #25 open: shared native controller under existing owner and render locks, offline principal-bound descriptor. No registration change or field rollout. |
| 3 | ocpp-reports | Existing Ansible role-based installer; protect collector data, service identities, roles and SQLite continuity; use disposable acceptance before field rollout. |
| 3 | ocpp-csms | Existing Ansible installer with multiple explicit modes, operator lock and live charger dependencies; preserve all safety/maintenance behavior and test in laboratory before any authorized field deployment. |
| Later | gway-box / gway-box-rust | No root deploy.sh found in initial review; inventory installed package/backup path and preserve data custody. Do not combine installer changes with a live backup. |
| Later | kindle-postbox / gway-epaper | No root deploy.sh found; inventory actual service/installation surfaces before deciding whether a bundle helps. |
| Later | ocpp-blood | No root deploy.sh found; establish the production lifecycle when its independently reviewed parity work is ready. |
| Later | gway-bastion / gway-android-ops | Current launchers are staging/laboratory-scoped; preserve those boundaries and do not enable device or host operations through migration. |

Not every repository needs an Ansible installer. CI Base, compiler/library
repositories, Windows GUI apps, APK delivery and documentation repositories
should retain their native build/release mechanism unless they have an actual
Linux deployment lifecycle to manage. Odoo Community production is a separate
maintenance project and should not be an early migration candidate.

Begin with at most three independent, low-impact consumers. Before changing a
live installation, require its own reviewed product bundle, scoped local
permission boundary, idempotent repeat, actual health evidence and compatible
backup/recovery. Do not add arbitrary repository execution or new delivery
routes. Keep local install independent of Remote, and Remote acquisition
independent of app-specific Ansible or database mechanics.

## 2027-01-01 — 001 rollout evidence

- Ansibler #50 merged at `96a7240c9905cbea5f381b2058b997cf444fc7d6`;
  14 CI jobs passed, including Bookworm ARM64 and generated installer.
- Before deployment, 001 reported distribution-managed
  `/usr/bin/ansible-playbook`, ansible-core 2.14.18, Python 3.11.2, ARM64.
  Native CLI and imports succeeded.
- LCD workflow [53213189319](https://github.com/arthexis/gway-remote/actions/runs/53213189319)
  completed in 374.8 s; the existing provider convergence checks confirmed
  full active/published revision `b29b4055efe9831e07a4bb5f82de454322c19c48`.
  The legacy progress view reported positive health and only the 12-character
  installed prefix, so its exact-SHA outcome remains unknown.
- RFID workflow [53214352506](https://github.com/arthexis/gway-remote/actions/runs/53214352506)
  completed in 164.6 s; full installed revision
  `cd2f99e62679b71d726c27c73b87a341e3929fed`, health true and verified outcome.
- Both ordinary application launchers completed without a bundled wheelhouse.
  The successful installer output is discarded by Remote's current logging
  policy, so the exact historical controller path/core is not in the durable
  deployment receipt. Do not claim a direct historical observation.
- Simulator was not installed: the existing reviewed deployment interface
  does not offer its 001 target. No alternate execution or permission changes.
  Track the transition in #1396; repository/ref and actual installed revision
  are selection/provenance evidence, with authenticated operator/node authority
  and trusted artifact and recovery checks preserved. Existing Python controls
  remain until reviewed.

P2's shared linter prerequisite is Ansibler #51: the pinned builtin debug
action accepts structured messages; the correction preserves the other
strict argument checks. P2 changes have no field installation yet.

## 2027-01-01 — provider registration as part of Ansibler adoption (#1403)

The target is one product-owned installation lifecycle: native or bundled
Ansible controller, verified release, compatible provider declaration and
local registration (where the product actually exports MCP), independent
health/receipt and recovery. Reuse the existing Remote Rust-owned
`gway.remote.provider_register` collection and versioned effect descriptor
in the consumer's Ansibler bundle once the local registration contract and
artifact custody are qualified. Do not create another provider approval list,
override the current provider authorization boundaries, or assume a
registration proves installation. Products without a provider use the ordinary
installed-release receipt. No remote installation or registration is triggered
by collecting this inventory.

001 read-only discovery on 1 January reported 12 available providers and
166 node tools. Five had a deployment declaration and seven did not.
The current published catalog does not expose the two desktop sources; keep
their discovery and publication states distinct. A provider may share a
repository with another source. The owning installer and exact release must
be confirmed before changing each product.

| Wave | Source(s) | Installer migration / provider registration objective |
| --- | --- | --- |
| P1 | lcd_sound | Native controller already deployed. #165 exact descriptor merged; Rust #95 verified check mode against inert fixture (2 tools). Existing publication unchanged. |
| P2 | repo | #51 controller and #52 exact descriptor merged; Rust #95 verified check mode against inert fixture (29 tools). Existing GitHub authority preserved. |
| P2 | agentops | #278 merged. Complete owner-side packaging, preserve existing privilege boundary. |
| P2 | aeon_score | #25 open: shared native controller, descriptor 12 tools; verified principal binding mandatory. Its 32-hex job-key pattern is not yet recognized by the common schema. No scope-only substitution or registration change. |
| P3 | android, browser, desktop, desktop_artifact | Confirm the owning installer for each source; Remote currently owns multiple publication playbooks. Keep existing publication/visibility and device constraints, and migrate service-specific lifecycle individually. |
| P3 | liturgia, webos | Confirm owning product manifest and autonomous installer; preserve existing read or execute annotations and device behavior. |
| P3 | ocpp | Keep the existing application-specific safety/recovery contract and review the provider separately from active charging services. |
| P3 | odoo | Migrate the 001 provider packaging, not Odoo production or its database. No maintenance or credential changes as part of this work. |

For each product:

1. Confirm native controller compatibility and use an autonomous product
   bundle (including needed collection and effects descriptor); no installed
   Ansibler prerequisite.
2. Export the exact existing code-owned tool descriptor offline. Preserve
   scope classification and schema semantics, including numeric bounds,
   defaults and uniqueness; resolve incompatibilities with the common
   provider manifest schema rather than silently weakening constraints.
3. Qualify the stable installed artifact and local registration behavior in
   a disposable environment. Repeated same-revision apply is idempotent;
   a failed/mismatched registration or interrupted migration retains the
   known-good provider and independent receipt. Compare tool names and
   scopes before and after.
4. Merge after CI; field rollout only on the explicitly authorized node and
   product. Keep the previous supported path until the replacement is
   qualified.

Simulator #32 remains pending its first supported deployment route; do not
invent an MCP provider registration merely to make a non-provider product
installable. Other P1/P2 product migration work continues independently.

## 2027-01-01 19:16 CST — P2 source integration

Repo #51/#52/#35, AP Kiosk #51, AgentOps #278 and Remote #1364/#1405/#1406 are merged; no field rollout is implied. Rust #94/#95 merged; native offline and Ansibler lab passed with the exact LCD and Repo static descriptors in check mode against an inert artifact, with unchanged ledger and catalogue. Aeon Score #25 adapts the existing owner-bound installer without changing its authority, render locks, media runtime or registration. The actual provider publication migration requires independently qualified installed artifacts and principal binding before any field change. Follow-up: #1407 tracks observed 001 faults after the migration. Simulator remains pending its reviewed supported application-specific deployment route.
