# GWay Box inactive recovery runtime delivery

The dedicated `gway-box-timer-deploy.yml` workflow retains its existing
identity and owner-dispatch path. It targets the existing gway-001 runner,
never the backend or Watchtower. The existing Box runtime transaction,
host/account identity, current Remote main and exact Box release checks
remain mandatory.

Supply the exact current GWay Box main merge SHA and its merged
same-repository PR number. Hosted and node-side admission require the
merge tree to equal the tested head tree (normal or squash merge associated with that PR) and all thirteen exact-head offline
jobs to succeed, including `box-operator-policy`. The node clones only the fixed public repository. Before
any install it checks that the Box-owned recovery closure declaration is
exactly 34 runtime paths and three profile tool paths. Any expansion or drift
requires source review. It then invokes only the fixed
`packaging/ansible/install-recovery-runtime.yml` with the existing Ansible
authority, no new privileges or configurable paths.

Both `box_timer_install` and `box_profile_tools` are fixed to true.
This installs the passive commands without calling profile init or update.
If the existing operator policy refuses this argument list, stop there.
This workflow does not modify that policy or use a fallback.

After installation all 37 files must match the checked-out reviewed source
byte-for-byte, with canonical paths, root:root ownership, mode 0644, a
single hard link and stable regular-file identity. A successful
`BOX_RECOVERY_RUNTIME_INSTALLED` receipt records the exact Box revision,
tested head and tree, CI run, file count, canonical manifest SHA-256 and monotonic elapsed
seconds for initial admission, checkout/closure validation, final
admission, Ansible, installed verification and the entire installer.
Workflow job/step durations are separately measured by GitHub Actions;
the installer duration excludes runner queue, checkout of Remote and
pre-install canary checks.

This workflow stages **inactive recovery runtime only**. It neither
installs nor enables timer/service units, configures a private policy or
provider, migrates the legacy timer, mounts or writes a card, starts a
backup, restarts services, nor claims operational acceptance. Box's
preflight and inactive-unit checks remain in force. The separate Box deployment provider, registration and
isolated operator policy are outside this workflow. Its owner-only runner
path does not rely on Watchtower or resolve any pending backend outcome.
A merged Box release containing changes absent from its tested head needs
a subsequent reviewed PR based on current main. Never substitute the
merge commit for the tested head or accept a partial tree comparison.
