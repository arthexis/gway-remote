#!/usr/bin/env python3
import os
from pathlib import Path
import re
import sys

def main():
    if len(sys.argv) != 4 or os.geteuid() == 0:
        return
    attempt, revision, event = sys.argv[1:]
    if not re.fullmatch(r"[0-9a-f]{32}", attempt) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        return
    home = Path.home()
    directory = home / ".config/gway-lcd-sound"
    if not all((directory / name).is_file() for name in ("server-source.json", "server-source.token")):
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gway_remote.deployment_sound import DeploymentSound
    os.environ["GWAY_DEPLOY_LCD_NOTIFICATIONS"] = "1"
    DeploymentSound("gway-remote", attempt, revision=revision,
                    node="watchtower", origin_node="watchtower")(event)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
