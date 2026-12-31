"""Resolve the official Arthexis main revision for an explicit deployment."""
import re
import subprocess

REPO = "https://github.com/arthexis/arthexis.git"


def admit(run=subprocess.run):
    result = run(["git", "ls-remote", "--exit-code", REPO, "refs/heads/main"],
                 check=True, capture_output=True, text=True, timeout=30)
    match = re.fullmatch(r"([0-9a-f]{40})\trefs/heads/main\n?", result.stdout)
    if not match:
        raise ValueError("invalid or ambiguous Arthexis main revision")
    return match[1]


if __name__ == "__main__":
    print(admit())
