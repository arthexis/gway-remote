"""Real owner lock, converge, systemd and promotion with a disposable sample release."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from gway_remote import lcd_sound_deploy as lcd
from tests.support.legacy_box import box_capture_scope as scope


def run(*args):
    subprocess.run(args, check=True, timeout=30)


def blocked(path, prefix=""):
    try:
        scope._pending_units(path, os.getuid(), prefix)
    except ValueError as exc:
        assert "manager-effect-pending" in str(exc)
        return
    raise AssertionError("missed a pending unit")


def main():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.getuid() != 0
    home = Path.home()
    share = home / ".local/share"
    blocked(share / "gway-agent-ops/dispatch/requests/unit-effects")
    root = share / "gway-lcd-sound"
    assert not root.exists()
    helper = "/usr/local/sbin/gway-promote-sound"
    target = "/usr/local/libexec/gway-home-tools/sound.sh"
    for name in (target, helper, "/usr/local/bin/sound", "/usr/local/bin/sound.sh"):
        assert not os.path.lexists(name)
    run("sudo", "-n", "install", "-Dm755", "scripts/gway-promote-sound", helper)
    run("sudo", "-n", "install", "-Dm644", "/dev/null", target)
    for name in ("sound", "sound.sh"):
        run("sudo", "-n", "ln", "-s", target, "/usr/local/bin/" + name)
    unit = home / ".config/systemd/user/lcd-lockfile.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    with unit.open("x") as f:
        f.write("[Service]\nExecStart=/usr/bin/sleep 300\nKillMode=control-group\n")
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "start", unit.name)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "scripts").mkdir()
            shutil.copy("rehearsal/gway-lcd-sound/scripts/deployment_lock.py", src / "scripts")
            (src / "deploy.sh").write_text("""set -eu
if [ "$1" = "--verify" ]; then exit 0; fi
root="$HOME/.local/share/gway-lcd-sound"
dest="$root/releases/$(git rev-parse HEAD | cut -c1-12)"
mkdir -p "$dest/scripts/gway"
printf '#!/bin/sh\\necho --motif\\n' > "$dest/scripts/gway/sound.sh"
chmod 755 "$dest/scripts/gway/sound.sh"
ln -sfn "$dest" "$root/current"
systemctl --user restart lcd-lockfile.service
""".replace('"$1"', '"${1:-}"'))
            run("git", "-C", tmp, "init", "-q")
            run("git", "-C", tmp, "add", ".")
            run("git", "-C", tmp, "-c", "user.email=ci@example.invalid", "-c", "user.name=CI",
                "commit", "-qm", "sample release")
            sha = subprocess.check_output(["git", "-C", tmp, "rev-parse", "HEAD"], text=True).strip()
            lcd.converge(src, sha, dict(os.environ))
            intent, = root.glob(".renderer-*.intent")
            before = json.loads(intent.read_bytes())["before"]
            after = json.loads(intent.with_suffix(".settled").read_bytes())["after"]
            assert before[1] != after[1]
            scope._pending_units(root, os.getuid(), ".renderer-")
            (src / "deploy.sh").write_text("exit 9\n")
            run("git", "-C", tmp, "-c", "user.email=ci@example.invalid", "-c", "user.name=CI",
                "commit", "-qam", "interrupted sample release")
            bad = subprocess.check_output(["git", "-C", tmp, "rev-parse", "HEAD"], text=True).strip()
            try:
                lcd.converge(src, bad, dict(os.environ))
            except subprocess.CalledProcessError as exc:
                assert exc.returncode == 9
            blocked(root, ".renderer-")
            print("Real LCD convergence, restart, privileged promotion and refusal after failure verified")
    finally:
        run("systemctl", "--user", "stop", unit.name)


if __name__ == "__main__":
    main()
