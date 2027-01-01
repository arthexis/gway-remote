#!/bin/bash
# Invoked only from the root-owned broker declaration, never from a user checkout.
set -euo pipefail
[[ $EUID == 0 && $(hostname -s) == ocpp-abb-1 && $# == 1 && $1 =~ ^[a-f0-9]{40}$ ]] || exit 2
umask 022
work=$(mktemp -d /root/arthexis-source.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
source="$work/source"
GIT_TERMINAL_PROMPT=0 git clone -q --depth=1 --single-branch --branch main https://github.com/arthexis/arthexis.git "$source"
[[ $(git -C "$source" rev-parse HEAD) == "$1" ]] || exit 4
[[ -z $(git -C "$source" status --porcelain --untracked-files=all) ]] || exit 4
mkdir "$source/bundle" "$source/bundle/application"
printf '%s\n' "$1" >"$source/bundle/revision"
/usr/bin/python3 -m venv "$work/acquire"
"$work/acquire/bin/python" -m pip download --isolated --disable-pip-version-check \
    --only-binary=:all: --require-hashes -r "$source/deployment/production/application.lock" \
    --dest "$source/bundle/application"
"$source/deploy.sh" install-local "$1" ocpp-abb-1
