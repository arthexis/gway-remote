#!/bin/bash
set -euo pipefail
umask 022
[[ ! -e /opt/arthexis && ! -e /var/lib/arthexis && ! -e /etc/arthexis && ! -e /etc/gway-mcp-providers ]]
[[ $(hostname -s) != ocpp-abb-1 ]]
id ubuntu || useradd -m ubuntu
useradd --system --user-group arthexis
install -d /opt/arthexis/releases /etc/gway-mcp-providers /etc/arthexis
install -d -m700 /var/lib/arthexis-backups
install -d -m700 -o arthexis -g arthexis /var/lib/arthexis
echo "ARTHEXIS_SECRET_KEY=$(printf 'synthetic%.0s' {1..8})" >/etc/arthexis/runtime.env
chmod 600 /etc/arthexis/runtime.env
old=c4331a80ca0bbc2229beb9a54f763d542f311873
new=$(git -C product rev-parse HEAD)
for rev in "$old" "$new"; do
  src=/opt/arthexis/releases/$rev/source
  mkdir -p "$src"
  git -C product archive "$rev" | tar --no-same-permissions -xf - -C "$src"
  echo "$rev" >"$src/../.complete"
  /usr/bin/python3 -m venv "$src/.venv"
  "$src/.venv/bin/pip" install -q --only-binary=:all: -r "$src/requirements.txt"
done
mkdir -p "$src/bundle/application"
echo "$new" >"$src/bundle/revision"
if [[ -f "$src/bootstrap/prepare-production-bundle.sh" ]]; then
    controller_root=$(mktemp -d)
    /bin/bash "$src/bootstrap/prepare-production-bundle.sh" "$src/.venv/bin/python" "$controller_root/source"
    rm -rf -- "$controller_root"
else
    "$src/.venv/bin/python" -m pip download -q --isolated --only-binary=:all: --require-hashes -r "$src/deployment/production/application.lock" --dest "$src/bundle/application"
fi
touch /opt/arthexis/.managed-ingress
ln -s /opt/arthexis/releases/$old/source /opt/arthexis/current
cp deploy/abb/arthexis-drive.socket deploy/abb/arthexis-drive@.service "$src"/ansible/assets/systemd/arthexis-mail.* /etc/systemd/system/
sed 's|/bin/arthexis-web 8888|/.venv/bin/daphne -b 127.0.0.1 -p 8888 arthexis.asgi:application|' "$src/ansible/assets/systemd/arthexis.service" >/etc/systemd/system/arthexis.service
systemctl daemon-reload
systemd-run --unit=arthexis-deployment --wait --pipe --collect --working-directory="$PWD" /usr/bin/python3 tests/fixtures/abb-cutover/exercise.py "$new"
