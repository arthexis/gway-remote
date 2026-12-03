"""Fixed private installer for the root-owned execution observer."""
import json
import subprocess
import stat
from pathlib import Path

HELPER=Path('/usr/local/libexec/gway-mcp-external-health')


def deliver(operation, credential=None, expected_parent=None, *, run=subprocess.run):
    for path in (HELPER,*HELPER.parents):
        st=path.lstat()
        if st.st_uid!=0 or st.st_mode&0o022 or (not stat.S_ISREG(st.st_mode) if path==HELPER else not stat.S_ISDIR(st.st_mode)):
            raise PermissionError('untrusted observer installer')
    if operation=='probe_provision_status' and credential is None and expected_parent is None:
        flag='--probe-provision-status';raw=b''
    elif operation=='probe_renewal_status' and credential is None and expected_parent is None:
        flag='--probe-renewal-status';raw=b''
    elif operation=='probe_provision_install' and type(credential) is dict and expected_parent is None:
        flag='--probe-provision-install';raw=json.dumps(credential,separators=(',',':')).encode('ascii')
    elif operation=='probe_provision_replace' and type(credential) is dict and type(expected_parent) is str:
        flag='--probe-provision-replace';raw=json.dumps({'credential':credential,'expected_parent':expected_parent},separators=(',',':')).encode('ascii')
    elif operation=='observer_provision_status' and credential is None and expected_parent is None:
        flag='--observer-provision-status';raw=b''
    elif operation=='observer_provision_install' and type(credential) is dict and expected_parent is None:
        flag='--observer-provision-install';raw=json.dumps(credential,separators=(',',':')).encode('ascii')
    else:raise ValueError('invalid provisioning operation')
    if len(raw)>4096:raise ValueError('oversized private payload')
    try:
        timeout=60 if operation=='observer_provision_install' else 10
        result=run(['/usr/bin/sudo','-n','/usr/bin/python3','-I',str(HELPER),flag],input=raw,capture_output=True,check=True,timeout=timeout)
        if len(result.stdout)>1024:raise ValueError('invalid provisioning receipt')
        return json.loads(result.stdout)
    except (OSError,ValueError,subprocess.SubprocessError):raise PermissionError('private observer delivery failed') from None
