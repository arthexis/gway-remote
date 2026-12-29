# Preparing the enrolled gway-004 receiver

gway-004 is the quality node selected for the first Rust canary. This contract
prepares evidence for its current Python Remote receiver. The Rust rollout
has its own implementation and acceptance criteria.

## Authority and normal route

Use Watchtower's authenticated execute service and existing pinned node
transport. The preparation helper takes the pin already selected by that
service after principal and scope admission. It reuses the current registry
eligibility check from #1315. The caller supplies the trusted controller
checkout and reviewed commit. Neither caller data from an MCP request nor
operational role metadata authorizes execution.

The existing deployment broker reaches enrolled nodes through that same
transport. It needs a node-owned application declaration before preview can
succeed. The quality declaration requires the updated receiver and a verified
checkout. The managed broker launches the runner inside an executor unit.
The canonical receiver installer drains executor units, so the rollout needs
an independent maintenance context for the initial receiver activation.
The documented satellite workflow admits 002 and 005 for maintenance.
Appliance Deploy admits 001. Remote-only enrollment is for fresh nodes.

## Historical backend evidence

* [Run 52358321461](https://github.com/arthexis/gway-remote/actions/runs/52358321461)
  reported unresolved Watchtower recovery after provisioning the supervisor.
  Joint acceptance was skipped. Keep the historical outcome unresolved and
  preserve the no-replay disposition.
* [Inspect run 52364269548](https://github.com/arthexis/gway-remote/actions/runs/52364269548)
  observed the retained transition and the original pointer.
* [Run 52369529657](https://github.com/arthexis/gway-remote/actions/runs/52369529657)
  failed inside the supervised Watchtower transaction.
* [Inspect run 52372343636](https://github.com/arthexis/gway-remote/actions/runs/52372343636)
  reported an absent journal and the verified active runtime at
  `8463712ebeb3b2ba366a5848fe2164755944c505`. Its latest supervisor failure
  details were unavailable. This records the runtime observed at inspection.

## Preparation and acceptance

`quality_receiver_plan.prepare` binds the exact committed Python receiver
archive and registration inputs. It emits the three preview variables for
[quality-registration.yml](../ansible/playbooks/quality-registration.yml).
The controller's release process supplies CI and review evidence. The plan
has no apply flag and carries no dispatch authority.

Once the backend owner confirms current backend acceptance and an existing
Watchtower maintenance context outside the executor drain for 004, validate
the installed receiver using a node-bound revision and archive digest.
Use deployment discovery with status `declared` and the public Watchtower
preview with status `eligible`, both for `gway_remote` and the reviewed SHA.
Then confirm field health and correlate the terminal receipt through the
normal owner-bound workflow. Keep CSMS and Discover field gates for a later
rollout. If the independent context is absent, escalation is to the
Watchtower owner for architecture review under the same authority.
