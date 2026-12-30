#!/bin/sh
# Explicit one-time maintenance; executed only by the admitted Watchtower runner.
# Never change any other service, policy or credential.
set -eu
umask 077
revision=${1:-}
case "$revision" in *[!0-9a-f]*|'') exit 2 ;; esac
[ "$#" -eq 1 ] && [ "${#revision}" -eq 40 ] || exit 2
[ "$(id -un)" = ubuntu ] && [ "$(id -u)" -ne 0 ] || exit 2
[ "${GITHUB_ACTIONS:-}" = true ] &&
  [ "${GITHUB_REPOSITORY:-}" = arthexis/gway-remote ] &&
  [ "${GITHUB_EVENT_NAME:-}" = workflow_dispatch ] &&
  [ "${GITHUB_ACTOR:-}" = arthexis ] &&
  [ "${GITHUB_TRIGGERING_ACTOR:-}" = arthexis ] &&
  [ "${GITHUB_REF:-}" = refs/heads/main ] &&
  [ "${GITHUB_SHA:-}" = "$revision" ] &&
  [ "${GITHUB_WORKFLOW_REF:-}" = arthexis/gway-remote/.github/workflows/watchtower-enrollment-migrate.yml@refs/heads/main ] || exit 2
source_dir="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
cd "$source_dir"
[ "$(git rev-parse --verify HEAD)" = "$revision" ] &&
  [ -z "$(git status --porcelain --untracked-files=all)" ] || exit 2
case "$(git remote get-url origin)" in
  https://github.com/arthexis/gway-remote|https://github.com/arthexis/gway-remote.git) ;;
  *) exit 2 ;;
esac
sudo -n true
command -v ansible-playbook >/dev/null
. "$source_dir/scripts/operator-deploy-lock.sh"
operator_deploy_lock_acquire

service=gway-remote-watchtower-enroll.service
# Do not revive a service that the operator had already stopped.
systemctl is-enabled --quiet "$service"
systemctl is-active --quiet "$service"
# The enrolled owner is a separate loopback-only service.
systemctl cat "$service" | grep -Fq '/usr/local/sbin/gway-remote-watchtower watchtower serve'
systemctl cat "$service" | grep -Fq -- '--host 127.0.0.1'
systemctl cat "$service" | grep -Fq -- '--port 8788'

preflight() {
  sudo -n /usr/bin/python3 -B -m gway_remote.enrollment_maintenance_preflight "$@"
}
state="$(preflight check)"
case "$state" in legacy|current) ;; *) exit 2 ;; esac

stop_requested=false
migration_attempted=false
refresh_attempted=false
cleanup() {
  rc=$?
  trap - EXIT HUP INT TERM
  if [ "$rc" -ne 0 ] && [ "$stop_requested" = true ]; then
    if [ "$migration_attempted" = false ] && [ "$refresh_attempted" = false ] && [ "$(preflight disposition || :)" = legacy ]; then
      # Only restart before a migration or copy can have started.
      sudo -n systemctl start "$service" || echo "Original enrollment owner needs operator attention." >&2
    else
      # Do not start earlier code against a committed/unknown schema or after a copy.
      echo "Migration or refresh incomplete; preserve backups, inspect schema and owner before any recovery. Do not replay." >&2
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
# Set before ordering stop, so TERM during systemctl is covered.
stop_requested=true
sudo -n systemctl stop "$service"
[ "$(systemctl is-active "$service" || :)" = inactive ]
# Never start the old owner if a second check detects a concurrent schema change.
[ "$(preflight check)" = "$state" ]
if [ "$state" = legacy ]; then
  migration_attempted=true
  ansible-playbook -i watchtower, -c local \
    "$source_dir/ansible/playbooks/watchtower-enrollment-release-migration.yml" \
    -e '{"enrollment_migration_apply":true,"enrollment_writers_quiesced":true}'
fi
[ "$(preflight check)" = current ]
refresh_attempted=true
# An already-current schema is not proof that the running code is current.
ansible-playbook -i localhost, -c local \
  "$source_dir/ansible/playbooks/watchtower-enrollment-refresh.yml" \
  -e '{"enrollment_maintenance_activation":true}'
[ "$(preflight verify-installed)" = verified ]
systemctl is-active --quiet "$service"
stop_requested=false
echo "Both enrollment migrations and reviewed owner activation verified: $revision"
