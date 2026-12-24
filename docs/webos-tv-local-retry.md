# webOS TV on-demand deployment (gway-001)

The webOS deployment runs only when requested. On gway-001, start the existing
CI-gated service with `sudo systemctl start gway-webos-auto-deploy.service` and
inspect its result with `systemctl status gway-webos-auto-deploy.service` and
`journalctl -u gway-webos-auto-deploy.service`. The legacy timer is retired by the deployment role only if the root-owned unit
matches the previously shipped bytes and has no local overrides. A customized
unit is left untouched and requires operator review. The timer is no longer
installed; the on-demand service remains. GitHub Actions also provides a manual workflow
dispatch; it has no schedule or backend deployment trigger.

Both entry points run `deploy-webos-tv.sh`, which checks the exact main SHA and
successful push CI before changing either installation. The shared lock prevents
simultaneous invocations. The node receipt `deployed.sha` records successful
runtime and bridge checks; `tv-installed-sha` is written only after both TV
apps install and the reviewed SHA is rechecked. A historical receipt does not
prove current TV state.

TV port 3000 being unavailable or Developer Mode SSH being unavailable defers
installation without a TV receipt. Investigate connectivity or Developer Mode,
then request another run. Other failures require inspection of the deployment
log. Never print or copy Developer Mode keys.
