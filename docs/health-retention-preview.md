# Health storage policy (inventory only)

Run the standalone Ansible playbook with a deliberately selected host and
appliance account, using `gway_retention_target` (one exact inventory hostname)
and `gway_retention_owner`. For example, a read-only run against an explicitly
approved host uses the canonical inventory:

```sh
ansible-playbook -i ansible/inventory/deployment.yml \
  ansible/playbooks/health-retention-preview.yml \
  -e gway_retention_target=HOST -e gway_retention_owner=ACCOUNT
```

Replace HOST and ACCOUNT with the authorized values; require the advisory
inventory result, not just a successful Ansible exit. The script rejects UID 0
and derives the home directory from the account database. It never deletes
files, changes quotas or configures timers.
Quota excess is advisory, not reclaimable space. Artifact age is modification
age, not proof of inactivity. Only the fixed cache roots and the designated
GWay temporary-artifact staging root are inventoried. Existing arbitrary
/tmp trees, Codex sessions, projects, backups, ledgers, journals, and release
trees are excluded; use the existing owner-specific release preview separately.
Any future apply mode requires owner and active-work proof plus revalidation.
