#!/bin/bash
# Invoked only from the root-owned broker declaration, never from a user checkout.
set -euo pipefail
[[ $EUID == 0 && $(hostname -s) == ocpp-abb-1 && $# == 1 && $1 =~ ^[a-f0-9]{40}$ ]] || exit 2
umask 022
work=$(mktemp -d /root/arthexis-source.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
source="$work/source"
GIT_TERMINAL_PROMPT=0 timeout 60 git clone -q --depth=1 --single-branch --branch main https://github.com/arthexis/arthexis.git "$source"
[[ $(git -C "$source" rev-parse HEAD) == "$1" ]] || exit 4
[[ -z $(git -C "$source" status --porcelain --untracked-files=all) ]] || exit 4
# Current releases must own both acquisition preparation and installation.
# Refuse an older layout; do not reimplement its dependency policy here.
[[ -f "$source/bootstrap/prepare-production-bundle.sh" && ! -L "$source/bootstrap/prepare-production-bundle.sh" ]] || exit 4
[[ -f "$source/deploy.sh" && ! -L "$source/deploy.sh" && -x "$source/deploy.sh" ]] || exit 4
mkdir "$source/bundle" "$source/bundle/application"
printf '%s\n' "$1" >"$source/bundle/revision"
/usr/bin/python3 -m venv "$work/acquire"
# The application owns the exact controller and application wheel contract.
# Acquisition may access trusted sources; deploy.sh remains entirely offline.
/bin/bash "$source/bootstrap/prepare-production-bundle.sh" "$work/acquire/bin/python" "$work/controller-source"
"$source/deploy.sh" install-local "$1" ocpp-abb-1
