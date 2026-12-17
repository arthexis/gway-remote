"""Reviewed deadlines and telemetry for selected public reads over pinned SSH."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderDeadline:
    stdio_seconds: int
    ssh_seconds: int

    def __post_init__(self):
        # Leave time for SSH setup and cleanup, then for gateway forwarding
        # within the public MCP proxy's 35-second read timeout.
        if not 0 < self.stdio_seconds <= self.ssh_seconds - 5 or self.ssh_seconds > 25:
            raise ValueError("provider deadline exceeds relay or proxy budget")


# Register only reviewed read tools. Entries with the standard deadlines can
# collect evidence before a reviewed change to either limit.
_SSH_READ_DEADLINES = {
    ("repo", "symbols"): ProviderDeadline(stdio_seconds=18, ssh_seconds=25),
    ("repo", "code"): ProviderDeadline(stdio_seconds=10, ssh_seconds=15),
    ("repo", "github_workflow_runs"): ProviderDeadline(stdio_seconds=10, ssh_seconds=15),
}


def ssh_read_deadline(provider, tool):
    if type(provider) is str and type(tool) is str:
        return _SSH_READ_DEADLINES.get((provider, tool))
    return None
