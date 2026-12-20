# GWay Box inactive timer runtime delivery

The dedicated `gway-box-timer-deploy.yml` workflow is owner-dispatched on
GWay Remote main only and targets the existing `gway-001` runner. It is not
part of `appliance-deploy` or `all`, does not add a node/provider permission,
and does not trigger backend or Watchtower deployment when merged alone.
The existing owner deployment lock is required before acquisition/install.

Inputs are the exact current `arthexis/gway-box` main merge SHA and its merged
same-repository PR number. Hosted admission and node-side revalidation
require the merge tree to equal its second-parent tested head tree, and the
latest exact-head offline workflow and all twelve jobs to succeed. No old,
pending, fork, branch or arbitrary SHA/path/command can use this recipe.
Public evidence reads require no repository secrets; unavailable evidence
fails closed. The node clones only the fixed public repository, verifies its
tree and current-main evidence, then invokes only the Box-owned
`packaging/ansible/install-timer-runtime.yml` with the existing installation
owner's Ansible escalation. No new sudo grant is introduced. The result is
checked against the exact five installed runtime sources, not merely Git HEAD.

This workflow deploys **timer-only code and schema**, not an enabled timer,
private selections or policy, legacy timer migration, backup runner, media
write, reboot or P2/P5 acceptance. Configuration is the separately reviewed
Box-owned `install-timer.yml` operation with a protected owner-selected
policy and inactive unit verification. Do not pass private policy data through
workflow inputs. A successful runtime receipt is not a scheduled backup.
