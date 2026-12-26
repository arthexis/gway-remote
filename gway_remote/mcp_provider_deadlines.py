"""Reviewed transport budgets. Provider arguments never select or enlarge limits."""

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

# Exceptions are scoped to the public tool identity. None means the ordinary
# transport limit. Keep exceptional budgets out of discovery and authorization.
_STDIO_SECONDS = {
    ("odoo", "customer_vehicle_batch_apply"): 25,
    ("odoo", "crm_opportunity_create"): 28,
    ("odoo", "crm_opportunity_update"): 28,
    ("odoo", "crm_opportunity_stage_move"): 28,
    ("odoo", "quotation_pdf"): 30,
    ("android", "release_status"): 18,
}


def stdio_timeout(provider, tool, scope, ssh_deadline):
    if (provider, tool) == ("android", "scenario_run"):
        from .android_execution_contract import STDIO_SECONDS
        return STDIO_SECONDS
    if ssh_deadline is not None:
        return ssh_deadline.stdio_seconds
    if (provider, tool, scope) == ("repo", "context", "read"):
        return 18
    return _STDIO_SECONDS.get((provider, tool))


def ssh_timeout(operation, provider, tool):
    if operation == "provider_call" and (provider, tool) == ("android", "scenario_run"):
        from .android_execution_contract import SSH_SECONDS
        return SSH_SECONDS
    if (provider, tool) == ("odoo", "quotation_pdf"):
        return 45
    policy = ssh_read_deadline(provider, tool)
    return policy.ssh_seconds if policy else 15
