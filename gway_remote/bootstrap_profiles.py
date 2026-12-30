"""Reviewed installation catalog for the draft #1361 Linux profile split.

The catalog is declarative metadata. It cannot make an unsupported recipe
executable or change the authorized enrollment protocol. No live migration.
"""
from pathlib import Path

DEFAULT_PROFILE = "remote-wireguard"
DEFAULT_IMPLEMENTATION = "python"


class BootstrapProfileUnavailable(NotImplementedError):
    """A static, operator-safe rejection before bootstrap issuance."""


# Match an approved, implemented adapter; a database row alone cannot turn
# arbitrary text into an installer. The existing exact recipe remains pinned.
IMPLEMENTED = {
    ("remote-wireguard", "python"): ("linux", "managed-wireguard", "remote-only-v1"),
    ("remote-only", "python"): ("linux", "existing-wireguard", "remote-only-existing-v1"),
    ("windows", "python"): ("windows", "existing-wireguard", "windows-user-v1"),
}


def catalog_sql() -> str:
    return Path(__file__).with_name("migrations").joinpath("002_bootstrap_profiles.sql").read_text(encoding="utf-8")


def select_profile(connection, profile: str, implementation: str):
    row = connection.execute(
        "SELECT platform,connectivity,recipe,enabled FROM bootstrap_profiles "
        "WHERE profile=? AND implementation=?", (profile, implementation),
    ).fetchone()
    expected = IMPLEMENTED.get((profile, implementation))
    if row is None or not row[3] or expected is None or tuple(row[:3]) != expected:
        raise BootstrapProfileUnavailable("bootstrap profile/implementation not implemented or disabled")
    return expected[2]
