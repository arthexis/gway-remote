#!/bin/bash
# Install reviewed code and units only. No identity issuance or activation.
set -euo pipefail
[[ $(id -u) == 0 && $(hostname -s) == gway-001 && $# == 1 && $1 =~ ^[a-f0-9]{40}$ ]]
revision=$1
repo=$(cd "$(dirname "$0")/../.." && pwd -P)
[[ $(git -C "$repo" rev-parse HEAD) == "$revision" ]]
[[ -z $(git -C "$repo" status --porcelain --untracked-files=all) ]]
[[ $(git -C "$repo" ls-remote --exit-code https://github.com/arthexis/gway-remote.git refs/heads/main | cut -f1) == "$revision" ]]
umask 077
if ! getent passwd gway-mail >/dev/null; then
    useradd --system --user-group --home-dir /var/lib/gway-mail --shell /usr/sbin/nologin gway-mail
fi
install -d -m 0755 /opt/gway-mail /opt/gway-mail/releases
release=/opt/gway-mail/releases/$revision
[[ ! -e "$release" && ! -L "$release" ]]
install -d -m 0755 "$release/gway_remote"
for module in __init__ mail_service mail_http mail_smtp mail_daemon; do
    install -m 0644 "$repo/gway_remote/$module.py" "$release/gway_remote/"
done
install -d -m 0750 -o root -g gway-mail /etc/gway-mail
for unit in gway-mail.service gway-mail-abb-tunnel.service; do
    target=/etc/systemd/system/$unit
    [[ ! -e "$target" && ! -L "$target" ]] || cmp -s "$repo/deploy/mail/$unit" "$target"
    install -m 0644 "$repo/deploy/mail/$unit" "$target"
done
[[ ! -e /opt/gway-mail/current && ! -L /opt/gway-mail/current ]]
ln -s "$release" /opt/gway-mail/current
systemctl daemon-reload
echo "Mail runtime installed; activation and identities remain separate."
