"""Watchtower operator-only retirement of an exact missing health probe claim."""
import argparse
import json
import os
import pwd
import sqlite3
import sys

from .mcp_health_probe_execution import ProbeExecution
from .watchtower_exec_service import load_service


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--confirm-unknown', action='store_true', required=True)
    parser.parse_args()
    try:
        if os.geteuid() == 0 or os.geteuid() != pwd.getpwnam('gway-mcp-gateway').pw_uid:
            raise PermissionError('gateway service account required')
        raw = sys.stdin.buffer.read(513)
        if len(raw) > 512:
            raise ValueError('input too large')
        claim = json.loads(raw)
        if type(claim) is not dict or set(claim) != {'parent_id', 'request_id'}:
            raise ValueError('expected monitor pending claim')
        report = ProbeExecution(load_service()).retire_missing(claim['parent_id'], claim['request_id'])
    except (KeyError, OSError, ValueError, RuntimeError, sqlite3.Error):
        print('Probe recovery refused or unavailable.', file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
