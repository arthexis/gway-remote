"""Existing owned receipt is the sole source of verified financial observations."""
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from gway_remote.financial_receipt import command, scope, verify, digest
from gway_remote.watchtower_exec_transport import _digest

RID = "a"*32
PRINCIPAL = "b"*24
HOST = "c"*64
NOW = 1797206800
STAMP = datetime.fromtimestamp(NOW, timezone.utc).isoformat()


class FinancialReceiptTests(unittest.TestCase):
    def setUp(self):
        cmd = command("odoo", 1, "payables", 2)
        self.row = dict(request_id=RID, node="gway-001", principal=PRINCIPAL,
            host_key_sha256=HOST, command=cmd, command_sha256=_digest("gway-001",cmd,PRINCIPAL,HOST),
            created_at=STAMP, state="succeeded")
        self.receipt = dict(schema=1, request_id=RID, node="gway-001", status="succeeded",
            stdout=json.dumps([dict(id=7, company_id=[1,"private"], currency_id=[2,"MXN"],
                state="posted", move_type="in_invoice", amount_residual="13.25", payment_state="partial")]),
            stderr="", truncated=False, cursor=None, exit_code=0, started_at=STAMP, finished_at=STAMP)
        self.execution = Mock()
        self.execution._owned.return_value = self.row
        self.reader = Mock(return_value=self.receipt)

    def call(self):
        return json.loads(verify(execution=self.execution, principal=PRINCIPAL, request_id=RID,
                                 result_reader=self.reader, now=NOW))

    def test_owned_receipt_projects_exact_observation(self):
        result = self.call()
        self.reader.assert_called_once_with(RID)
        self.execution._owned.assert_called_with(PRINCIPAL,RID)
        self.assertEqual(result["rows"][0]["residual_cents"],1325)
        self.assertNotIn("private",json.dumps(result))
        self.assertIsNone(result["settled_unspent_cash_cents"])
        self.assertEqual(result["digest"],digest({k:v for k,v in result.items() if k!="digest"}))

    def test_ownership_and_command_fail_before_receipt_read(self):
        for field, value in (("principal","d"*24), ("node","gway-005"), ("command_sha256","0"*64)):
            original=self.row[field]
            self.row[field]=value
            with self.assertRaises(ValueError):
                self.call()
            self.row[field]=original
        self.row["command"] += "; true"
        self.row["command_sha256"] = _digest("gway-001",self.row["command"],PRINCIPAL,HOST)
        with self.assertRaises(ValueError):
            self.call()
        self.reader.assert_not_called()

    def test_incomplete_and_foreign_receipts_rejected(self):
        for field, value in (("status","uncertain"),("truncated",True),("cursor","1"),
                             ("exit_code",1),("node","gway-005"),("request_id","c"*32),
                             ("finished_at",datetime.fromtimestamp(NOW-301,timezone.utc).isoformat())):
            original=self.receipt[field]
            self.receipt[field]=value
            with self.assertRaises(ValueError):
                self.call()
            self.receipt[field]=original

    def test_exact_command_variants(self):
        for args in (("contadigital",7072,"E",1,"01-11-2026","30-11-2026"),
                     ("odoo",1,"liquidity",2,None,None)):
            self.assertEqual(scope(command(*args)),args)
        with self.assertRaises(ValueError):
            scope(command("odoo",1,"liquidity",2)+" | cat")


class FinancialGatewayTests(unittest.TestCase):
    def test_gateway_only_enrichment(self):
        from gway_remote.mcp_gateway_federation import FederatedProviders
        tool = "arthexis_financial_evidence_verify"
        name = "arthexis__" + tool
        route = ("ocpp-abb-1", "arthexis", tool, "execute", True)
        routes = {name: (*route, {"ocpp-abb-1": route})}
        transport = Mock()
        federation = FederatedProviders(transport=transport, nodes=lambda: ("ocpp-abb-1",))
        reader = Mock(return_value='{"bounded":"observation"}')
        args = {"node": "ocpp-abb-1", "source_request_id": RID}
        for bad, mode, callback in ((args,"read",reader), (args,"execute",None),
                                    ({**args,"document_json":"forged"},"execute",reader)):
            with self.assertRaises(PermissionError):
                federation.call(name,bad,authorized_scope=mode,routes=routes,
                                verified_principal=PRINCIPAL,financial_receipt_reader=callback)
        reader.assert_not_called()
        transport.invoke_principal.assert_not_called()
        federation.call(name,args,authorized_scope="execute",routes=routes,
                        verified_principal=PRINCIPAL,financial_receipt_reader=reader)
        reader.assert_called_once_with(RID)
        self.assertEqual(transport.invoke_principal.call_args.args[1]["arguments"],
                         {"source_request_id":RID,"document_json":reader.return_value})
        self.assertEqual(transport.invoke_principal.call_args.kwargs["verified_principal"],PRINCIPAL)
