# GWay Box inactive recovery runtime delivery

The dedicated `gway-box-timer-deploy.yml` workflow retains its existing
identity and owner-dispatch path. It targets the existing gway-001 runner,
never the backend or Watchtower. The existing operator deployment lock,
host/account identity, current Remote main and exact Box release checks
remain mandatory.

Supply the exact current GWay Box main merge SHA and its merged
same-repository PR number. Hosted and node-side admission require the
merge tree to equal the tested head tree (normal or squash merge associated with that PR) and all twelve exact-head offline
jobs to succeed. The node clones only the fixed public repository. Before
any install it checks that the Box-owned recovery closure declaration is
exactly the 34 independently reviewed fixed paths; any expansion or drift
requires source review. It then invokes only the fixed
`packaging/ansible/install-recovery-runtime.yml` with the existing Ansible
authority, no new privileges or configurable paths.

After installation all 34 files must match the checked-out reviewed source
byte-for-byte, with canonical paths, root:root ownership, mode 0644, a
single hard link and stable regular-file identity. A successful
`BOX_RECOVERY_RUNTIME_INSTALLED` receipt records the exact Box revision,
CI run, file count, canonical manifest SHA-256 and monotonic elapsed
seconds for initial admission, checkout/closure validation, final
admission, Ansible, installed verification and the entire installer.
Workflow job/step durations are separately measured by GitHub Actions;
the installer duration excludes runner queue, checkout of Remote and
operator-lock acquisition.

This workflow stages **inactive recovery runtime only**. It neither
installs nor enables timer/service units, configures a private policy or
provider, migrates the legacy timer, mounts or writes a card, starts a
backup, restarts services, nor claims operational acceptance. Box's
preflight and inactive-unit checks remain in force. The original owner
policy, provider, capacity/enrollment/independent prior and separately
authorized activation are still prerequisites.
