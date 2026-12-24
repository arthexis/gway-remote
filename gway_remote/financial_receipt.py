"""Verify bounded financial reads from existing owned execution receipts."""
import hashlib
import json
import shlex
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from .watchtower_exec_transport import _digest
from .node_exec_worker import validate_request_id

TOOL = "arthexis_financial_evidence_verify"
NODE = "gway-001"
LIMIT = 5
MAX_CENTS = 10**12 - 1


def require(condition):
    if not condition:
        raise ValueError("financial_receipt_unverified")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def positive(value):
    require(type(value) is int and 0 < value <= 2**53-1)
    return value


def _date(value):
    date = datetime.strptime(value, "%d-%m-%Y").date()
    require(date.strftime("%d-%m-%Y") == value)
    return date


def command(provider, company_id, kind, limit, start=None, end=None):
    positive(company_id)
    require(type(limit) is int and 1 <= limit <= LIMIT)
    if provider == "contadigital":
        require(kind in ("E", "R") and 0 <= (_date(end)-_date(start)).days <= 31)
        argv = ["/usr/local/bin/contadigital", "search", "--company-id", str(company_id),
                "--from", start, "--to", end, "--type", kind, "--limit", str(limit)]
    else:
        require(provider == "odoo" and kind in ("payables", "liquidity") and start is end is None)
        domain = [["company_id", "=", company_id]]
        if kind == "payables":
            model = "account.move"
            domain += [["state", "=", "posted"], ["move_type", "in", ["in_invoice", "in_refund", "in_receipt"]],
                       ["amount_residual", ">", 0]]
            fields = "id,company_id,currency_id,state,move_type,amount_residual,payment_state"
        else:
            model = "account.move.line"
            domain += [["parent_state", "=", "posted"], ["account_id.account_type", "=", "asset_cash"]]
            fields = "id,company_id,company_currency_id,account_id,parent_state,balance"
        argv = ["/usr/local/bin/odoo-domain", "--model", model, "--domain", json.dumps(domain),
                "--fields", fields, "--limit", str(limit), "--order", "id asc"]
    return shlex.join(argv)


def scope(raw):
    argv = shlex.split(raw)
    if len(argv) == 12 and argv[0] == "/usr/local/bin/contadigital":
        provider, company, kind, limit, start, end = "contadigital", int(argv[3]), argv[9], int(argv[11]), argv[5], argv[7]
    else:
        require(len(argv) == 11 and argv[0] == "/usr/local/bin/odoo-domain")
        domain = json.loads(argv[4])
        company = domain[0][2]
        provider, kind, limit, start, end = "odoo", {"account.move": "payables", "account.move.line": "liquidity"}[argv[2]], int(argv[8]), None, None
    require(raw == command(provider, company, kind, limit, start, end))
    return provider, company, kind, limit, start, end


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def cents(value, minimum):
    require(type(value) in (Decimal, int, str))
    amount = Decimal(value)*100
    require(amount.is_finite() and minimum <= amount <= MAX_CENTS and amount == amount.to_integral_value())
    return int(amount)


def relation(value):
    require(type(value) is list and len(value) == 2 and type(value[1]) is str)
    return positive(value[0]), value[1]


def project(row, provider, company, kind):
    require(type(row) is dict)
    if provider == "contadigital":
        require(type(row.get("IdEmpresa")) is int and row["IdEmpresa"] == company)
        pk = positive(row["Id"])
        identity = str(UUID(row["UUID"]))
        currency = "MXN" if row.get("Moneda") in ("MXN", "PESOS") else None
        return dict(reference="contadigital:"+digest(dict(company_id=company, uuid=identity)),
                    invoice_id=pk, currency=currency,
                    gross_cents=cents(row["Total"], 0) if currency else None,
                    status={"TIMBRADA":"stamped","CANCELADA":"cancelled"}.get(str(row.get("Estatus")), "unknown"),
                    document_kind={"ingreso":"income","egreso":"credit_note","pago":"payment"}.get(
                        str(row.get("TipoComprobante")).lower(), "unknown"), unpaid_cents=None)
    require(relation(row["company_id"])[0] == company)
    pk = positive(row["id"])
    reference = "odoo:"+digest(dict(company_id=company, kind=kind, id=pk))
    if kind == "payables":
        require(row["state"] == "posted" and row["move_type"] in ("in_invoice","in_refund","in_receipt"))
        currency = "MXN" if relation(row["currency_id"])[1] == "MXN" else None
        return dict(reference=reference, currency=currency,
                    residual_cents=cents(row["amount_residual"], 1) if currency else None,
                    direction="credit" if row["move_type"] == "in_refund" else "payable",
                    payment_state=row["payment_state"] if row["payment_state"] in
                    ("not_paid","partial","in_payment","paid","reversed") else "unknown")
    require(row["parent_state"] == "posted")
    currency = "MXN" if relation(row["company_currency_id"])[1] == "MXN" else None
    return dict(reference=reference, currency=currency,
                account_reference="odoo:"+digest(dict(company_id=company, account_id=relation(row["account_id"])[0])),
                ledger_balance_cents=cents(row["balance"], -MAX_CENTS) if currency else None)


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    require(stamp.tzinfo is not None)
    return int(stamp.timestamp())


def verify(*, execution, principal, request_id, result_reader, now=None):
    """Read only an existing owned receipt; never submit a command or retry."""
    validate_request_id(request_id)
    row = execution._owned(principal, request_id)
    require(row["node"] == NODE and row["principal"] == principal
            and row["command_sha256"] == _digest(NODE, row["command"], principal, row["host_key_sha256"]))
    provider, company, kind, limit, start, end = scope(row["command"])
    receipt = result_reader(request_id)
    require(type(receipt) is dict and type(receipt.get("schema")) is int and receipt["schema"] == 1
            and receipt.get("request_id") == request_id and receipt.get("node") == NODE
            and receipt.get("status") == "succeeded" and type(receipt.get("exit_code")) is int
            and receipt["exit_code"] == 0 and receipt.get("truncated") is False
            and "cursor" in receipt and receipt["cursor"] is None and receipt.get("stderr") == "")
    finished, started = _stamp(receipt["finished_at"]), _stamp(receipt["started_at"])
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    require(_stamp(row["created_at"])-5 <= started <= finished and now-300 <= finished <= now+5)
    require(execution._owned(principal, request_id)["state"] == "succeeded")
    require(type(receipt["stdout"]) is str and len(receipt["stdout"]) <= 16384)
    raw = json.loads(receipt["stdout"], parse_float=Decimal, object_pairs_hook=_pairs)
    require(type(raw) is list and len(raw) <= limit)
    rows = [project(r, provider, company, kind) for r in raw]
    require(len({r["reference"] for r in rows}) == len(rows))
    document = dict(version=1, provider=provider, company_id=company, limit=limit,
                    observed_at=finished, source_read_succeeded=True,
                    completeness_verified=False, spending_authorized=False)
    if provider == "contadigital":
        require(len({r["invoice_id"] for r in rows}) == len(rows))
        document.update(start=start, end=end, direction=kind, invoices=rows, unpaid_balance_verified=False)
    else:
        document.update(kind=kind, started_at=started, rows=rows, outstanding_payables_cents=None,
                        settled_unspent_cash_cents=None)
    payload = canonical({**document, "digest": digest(document)})
    require(payload.isascii() and len(payload) <= 2800)
    return payload
