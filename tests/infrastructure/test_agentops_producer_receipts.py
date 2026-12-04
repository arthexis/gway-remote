import hashlib
import json
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest.mock import Mock
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from gway_remote import agentops_producer_receipts as p
from gway_remote.watchtower_exec_transport import _digest

EPOCH="a"*32
SRC="gway-001"
DST="gway-004"
PRINCIPAL="b"*24
KEY="c"*32
WATCH="d"*32
RID="e"*32
REV="f"*40
NOW=datetime(2026,12,3,tzinfo=timezone.utc)

def grant(kind):
    spec={"kind":kind,"repository":"arthexis/example"}
    row={"source":SRC,"target":DST,"principal":PRINCIPAL,"watch_id":WATCH,
         "spec":spec,"expires_at":"2026-12-04T00:00:00Z"}
    if kind=="ansible":
        spec.update(application="agent-ops",request_id=RID,revision=REV)
    else:
        spec.update(job_id=hashlib.sha256((PRINCIPAL+":"+KEY).encode()).hexdigest()[:32],midi_sha256="1"*64)
        row["render_key"]=KEY
    return row

def fixture(test,kind):
    g=grant(kind)
    spec=g["spec"]
    source=Mock()
    target=Mock()
    target.node=SimpleNamespace(host_key_sha256="2"*64)
    applied=[]
    def source_invoke(payload):
        result={k:payload[k] for k in ("epoch","node","watch_id","spec_digest")}
        if payload["operation"]=="agentops_receipt_query":
            result.update(state="terminal") if applied else result.update(state="pending",spec=spec)
        else:
            applied.append(payload["receipt"])
            result.update(state="terminal")
        return {"node":SRC,"request_id":payload["request_id"],"result":result}
    source.invoke.side_effect=source_invoke
    test.replace(p,"pinned_transport",lambda tr,node:source if node==SRC else target)
    service=Mock()
    binding="deployment:"+json.dumps(["agent-ops",REV],separators=(",",":"))
    service._owned.return_value={"node":DST,"principal":PRINCIPAL,"command":binding,
        "host_key_sha256":"2"*64,"command_sha256":_digest(DST,binding,PRINCIPAL,"2"*64),"state":"dispatched"}
    target.invoke.return_value={"node":DST,"request_id":RID,"result":{"application":"agent-ops",
        "request_id":RID,"revision":REV,"declaration_sha256":"3"*64,"state":"succeeded",
        "exit_code":0,"finished_at":"2026-12-03T00:00:00Z"}}
    provider=Mock()
    if kind=="render":
        provider.invoke_principal.return_value={"key":KEY,"job":spec["job_id"],"midi_sha256":spec["midi_sha256"],"state":"succeeded"}
    test.replace(p,"ProviderTransport",lambda tr:provider)
    data={"schema":1,"epoch":EPOCH,"grants":[g]}
    return data,service,source,target,provider,applied

def run(data,service):
    return p.poll(service,EPOCH,[SRC,DST],data,clock=lambda:NOW)

class ProducerReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def replace(self,module,name,value):
        patcher=patch.object(module,name,value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_ansible_terminal(self):
        self.check_read_only_exact_terminal_and_duplicate("ansible")

    def test_render_terminal(self):
        self.check_read_only_exact_terminal_and_duplicate("render")

    def check_read_only_exact_terminal_and_duplicate(self,kind):
        data,service,source,target,provider,applied=fixture(self,kind)
        assert run(data,service)=={"observed":1,"terminal":1,"unavailable":0}
        assert applied[0]["state"]=="succeeded"
        assert PRINCIPAL not in str(applied) and KEY not in str(applied)
        if kind=="ansible":
            service._owned.assert_called_once_with(PRINCIPAL,RID)
            assert target.invoke.call_args.args[0]["operation"]=="deployment_status"
            service.deployment.assert_not_called()
        else:
            provider.invoke_principal.assert_called_once_with(DST,{"provider":"aeon_score","tool":"status","arguments":{"key":KEY}},trusted_scope="read",verified_principal=PRINCIPAL)
        assert run(data,service)["observed"]==0

    def test_wrong_source_and_expiry_do_not_read_producer(self):
        data,service,source,target,provider,applied=fixture(self,"ansible")
        source.invoke.side_effect=lambda payload:{"node":SRC,"request_id":payload["request_id"],"result":{}}
        assert run(data,service)["unavailable"]==1
        target.invoke.assert_not_called()
        data["grants"][0]["expires_at"]="2026-12-02T00:00:00Z"
        assert run(data,service)=={"observed":0,"terminal":0,"unavailable":0}

    def test_wrong_owner_or_revision_never_applied(self):
        data,service,source,target,provider,applied=fixture(self,"ansible")
        service._owned.return_value["principal"]="9"*24
        assert run(data,service)["unavailable"]==1
        target.invoke.assert_not_called()
        assert applied==[]

    def test_render_pending_and_wrong_digest(self):
        data,service,source,target,provider,applied=fixture(self,"render")
        provider.invoke_principal.return_value["state"]="uncertain"
        assert run(data,service)=={"observed":1,"terminal":0,"unavailable":0}
        provider.invoke_principal.return_value["midi_sha256"]="5"*64
        assert run(data,service)["unavailable"]==1
        assert applied==[]

    def test_grant_exact_and_no_config(self):
        data,service,source,target,provider,applied=fixture(self,"render")
        data["grants"][0]["principal"]="9"*24
        with self.assertRaises(ValueError):
            run(data,service)
        assert p.poll_configured(service,EPOCH,[SRC,DST],path=Path(self.tmp.name)/"missing.json") is None
        source.invoke.assert_not_called()
