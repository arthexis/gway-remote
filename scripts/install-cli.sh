#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
# Normal checkout builds use only the reviewed commit, not working files.
# Installed builds use the manifest of the managed immutable receiver.
# Legacy repair is explicit and cannot claim a committed source identity.
case "$#" in
  0) ;;
  1) test "$1" = --legacy-installed || exit 2 ;;
  *) exit 2 ;;
esac
if test -e "$ROOT/.git"; then
  test "$#" -eq 0 || exit 2
  python3 -I -B "$ROOT/gway_remote/release_artifacts.py" build-cli \
    --source "$ROOT" --output "$TMP/gway-remote"
else
  python3 -I -B "$ROOT/scripts/release-artifacts.py" build-installed-cli \
    --root "$ROOT" --output "$TMP/gway-remote" "$@"
fi
if test -w /usr/local/bin; then
  install -m 755 "$TMP/gway-remote" /usr/local/bin/gway-remote
else
  sudo install -m 755 "$TMP/gway-remote" /usr/local/bin/gway-remote
fi
echo 'Installed /usr/local/bin/gway-remote'
# Stage 2 alias is opt-in until controlled deployment review. Do not overwrite
# an unrelated command. The wrapper follows later gway-remote updates.
if [ "${GWAY_INSTALL_FEED_ALIAS:-0}" = 1 ]; then
  printf '#!/bin/sh\nexec /usr/local/bin/gway-remote feed "$@"\n' > "$TMP/feed"
  if test -e /usr/local/bin/feed || test -L /usr/local/bin/feed; then
    if ! test -f /usr/local/bin/feed || test -L /usr/local/bin/feed || ! cmp -s "$TMP/feed" /usr/local/bin/feed; then
      echo 'feed alias already exists; refusing to replace it' >&2
      exit 1
    fi
  elif test -w /usr/local/bin; then
    install -m 755 "$TMP/feed" /usr/local/bin/feed
  else
    sudo install -m 755 "$TMP/feed" /usr/local/bin/feed
  fi
fi
