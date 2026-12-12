# Health storage policy (inventory only)

Run the standalone Ansible playbook with a deliberately selected host and
appliance account. It never deletes files, changes quotas or configures timers.
Quota excess is advisory, not reclaimable space. Artifact age is modification
age, not proof of inactivity. Only the fixed cache roots and the designated
GWay temporary-artifact staging root are inventoried. Existing arbitrary
/tmp trees, Codex sessions, projects, backups, ledgers, journals, and release
trees are excluded; use the existing owner-specific release preview separately.
Any future apply mode requires owner and active-work proof plus revalidation.
