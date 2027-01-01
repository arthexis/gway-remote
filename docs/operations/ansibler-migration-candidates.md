# Ansibler adoption inventory

Initial inventory from owner repositories, 2027-01-01. Classification is
based on the committed root launcher and known installed products, not an
assertion of current field health. An existing Ansible playbook does not
by itself mean the autonomous Ansibler contract has been adopted.

| Priority | Repository | Observed state / next step |
| --- | --- | --- |
| Reference | arthexis | Native offline bundle and typed ordinary activation deployed successfully; use as the reference for the shared controller, receipt and migration boundaries. |
| In progress | gway-remote-rust | Autonomous staging and isolated broker tests; complete installation qualification separately before any field activation. |
| 1 | ocpp-simulator | Small existing native Ansible launcher that currently requires a separately installed controller; good low-impact early consumer. |
| 1 | gway-lcd-sound | Existing local Ansible roles and lock/release helper; adopt the common controller bootstrap and shared lifecycle where compatible. |
| 1 | gway-rfid | Existing Ansible installer, timing and release pruning; retain device identity and no-op behavior while adopting the common bundle. |
| 2 | gway-repo | Provider-owned immutable build using a dedicated launcher; retain its current authorization and reviewed registration boundary; migrate mechanical packaging and receipt handling. |
| 2 | gway-agent-ops | Product-specific Python release deployment; prioritize shared installer dependencies and immutable receipt evidence, not changes to remote execution or permissions. |
| 2 | gway-remote (Python) | Already has Ansible and a complex entrypoint; simplify only necessary acquisition, controller and packaging duplication while Rust replacement proceeds. |
| 2 | gway-ap-kiosk | Existing local Ansible staging and install modes; retain service behavior and qualified same-revision no-op. |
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
