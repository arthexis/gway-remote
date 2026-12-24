"""Renew the local read-only MCP observer through its protected installer."""
from pathlib import Path
from . import bearer_renewal_feed as coordinator


def validate(entry):
    if (type(entry) is not dict or set(entry) != {'days', 'lead_days'}
            or type(entry['days']) is not int or type(entry['lead_days']) is not int
            or not 7 < entry['lead_days'] < entry['days'] <= 89):
        raise ValueError('invalid observer renewal policy')
    return entry


def run(entry, state_dir, *, bastion=None, runner=None, force=False):
    validate(entry)
    fake = {'node':'gway-001', 'days':30, 'lead_days':1}
    def invoke(_):
        remote = {'node':'gway-001', **entry}
        return coordinator.invoke(remote, observer=True, force=force)
    return coordinator.run(fake, Path(state_dir) / 'observer', probe=True, identity='observer',
                           bastion=bastion, runner=runner or invoke)
