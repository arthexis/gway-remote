"""Coordinate one source-bound LCD/Sound replacement over Bastion SSH."""
import errno
import importlib.resources
import json
import os
import pty
import re
import select
import shlex
import subprocess
import time
from pathlib import Path
from . import bearer_renewal_feed as coordinator

HOSTS={'ocpp-abb-1':'ocpp-abb-1','gelectriic.com':'watchtower'}
TOKEN=re.compile(r'gwr_([0-9a-f]{24})_[A-Za-z0-9_-]{43}\Z')
ID=re.compile(r'[0-9a-f]{24}\Z')
SSH=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10']


def validate(entry):
    if (type(entry) is not dict or set(entry)!={'origin','days','lead_days'}
            or entry['origin'] not in HOSTS or type(entry['days']) is not int
            or type(entry['lead_days']) is not int or not 1<=entry['lead_days']<entry['days']<=90):
        raise ValueError('invalid LCD source policy')
    return entry


def source_call(origin,payload,*,run=subprocess.run):
    # The fixed, reviewed source is embedded in the installed zipapp. No
    # credential enters argv, environment, logs, or a shell interpolation.
    code=importlib.resources.files('gway_remote').joinpath('lcd_renew_source.py').read_text(encoding='utf-8')
    result=run(SSH+[HOSTS[origin],'python3','-c',shlex.quote(code)],
               input=json.dumps(payload).encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
               timeout=40,check=False)
    if result.returncode or len(result.stdout)>1024:raise RuntimeError('source outcome uncertain')
    value=json.loads(result.stdout)
    if type(value) is not dict or value.get('origin')!=origin:raise ValueError('uncorrelated source receipt')
    return value


def prepare(entry,current_id,*,force=False):
    args=SSH[:1]+['-tt']+SSH[1:]+['watchtower','sudo','-n','gway-remote','lcd-renew-prepare',entry['origin'],current_id,
                                    '--days',str(entry['days']),'--renew-before-days',str(entry['lead_days'])]
    if force:args.append('--force')
    master,slave=pty.openpty();proc=subprocess.Popen(args,stdin=slave,stdout=slave,stderr=slave,close_fds=True);os.close(slave)
    data=b'';confirmed=False
    try:
        deadline=time.monotonic()+45
        while time.monotonic()<deadline:
            ready,_,_=select.select([master],[],[],1)
            if ready:
                try:chunk=os.read(master,4096)
                except OSError as exc:
                    if exc.errno==errno.EIO:break
                    raise
                if not chunk:break
                data+=chunk
                if len(data)>8192:raise RuntimeError('unbounded console output')
                if not confirmed and b'Type the source name to confirm LCD renewal:' in data:
                    os.write(master,(entry['origin']+'\n').encode('ascii'));confirmed=True
            elif proc.poll() is not None:break
        try:rc=proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill();proc.wait();raise RuntimeError('LCD issuance uncertain')
        if rc or not confirmed:raise RuntimeError('LCD issuance uncertain')
        records=[]
        for line in data.decode('utf-8','replace').splitlines():
            try:value=json.loads(line)
            except ValueError:continue
            if isinstance(value,dict):records.append(value)
        if len(records)!=1 or records[0].get('origin')!=entry['origin'] or records[0].get('renewal') not in ('not_due','prepared'):
            raise RuntimeError('invalid LCD issuance receipt')
        return records[0]
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
        os.close(master)


def renew(entry,*,source=source_call,issue=prepare,force=False):
    origin=entry['origin']
    before=source(origin,{'operation':'status','origin':origin})
    current=before.get('credential_id')
    if type(current) is not str or not ID.fullmatch(current):raise ValueError('invalid current source receipt')
    result=issue(entry,current,force=force) if force else issue(entry,current)
    if result['renewal']=='not_due':return 'not_due'
    token=result.get('credential');match=TOKEN.fullmatch(token) if type(token) is str else None
    if not match or result.get('previous_id')!=current:raise ValueError('invalid prepared source identity')
    receipt=source(origin,{'operation':'install','origin':origin,'expected_id':current,'credential':token})
    if receipt!={'origin':origin,'credential_id':match[1],'delivered':True}:
        raise RuntimeError('source installation uncertain')
    return 'rotated'


def run(entry,state_dir,*,bastion=None,runner=None,force=False):
    validate(entry)
    fake={'node':'gway-001','days':30,'lead_days':1}
    return coordinator.run(fake,Path(state_dir)/('lcd-'+entry['origin']),probe=True, identity='lcd:' + entry['origin'],bastion=bastion,
                           runner=runner or (lambda _:renew(entry,force=force)))
