"""Read-only opportunity projection; no partner-only quotation matching."""
import json
import re
import os
import stat
from pathlib import Path
from datetime import datetime, timezone
from html import unescape
from .mobile_odoo_quotations import _run, quotation_record_url

def _query(model, domain, fields, limit, offset=0):
    raw = _run("odoo-domain", ["--model", model, "--domain", json.dumps(domain),
               "--fields", fields, "--limit", str(limit), "--offset", str(offset), "--order", "id asc"])
    try:
        rows = json.loads(raw)
        if type(rows) is not list or len(rows) > limit or any(type(r) is not dict for r in rows):
            raise ValueError()
        return rows
    except (ValueError, TypeError):
        raise RuntimeError("odoo_response_invalid") from None

def _rel(row, field):
    value = row.get(field)
    return value[0] if isinstance(value, list) and len(value) == 2 and type(value[0]) is int else None

def _text(row, field):
    value = row.get(field)
    return value.strip() if isinstance(value, str) else ""

def _porsche_ticket(lead):
    name = re.match(r"^Porsche #([0-9]{1,12}): ", _text(lead, "name"))
    description = unescape(re.sub(r"<[^>]*>", "", re.sub(r"<br\s*/?>", "\n", _text(lead, "description"), flags=re.I))).strip()
    markers = re.findall(r"(?m)^Porsche Ticket: ([0-9]{1,12})[ \t]*$", description)
    tickets = set(markers) | ({name[1]} if name else set())
    return next(iter(tickets)) if len(tickets) == 1 else None

def _stage_name(lead):
    stage = lead.get("stage_id")
    return stage[1].strip() if _rel(lead, "stage_id") and isinstance(stage[1], str) else None

def _customer_name(lead):
    partner = lead.get("partner_id")
    if _rel(lead, "partner_id") and isinstance(partner[1], str) and partner[1].strip():
        return partner[1].strip()
    return _text(lead, "partner_name") or _text(lead, "contact_name")


def _stage_timing(lead, now):
    if not _rel(lead, "stage_id"):
        return None, None
    try:
        changed = datetime.strptime(_text(lead, "date_last_stage_update"),
                                    "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None, None
    if changed > now:
        return None, None
    return changed.isoformat(), int((now - changed).total_seconds())


def _request_type(description):
    # Imported CRM descriptions start with a verified normalized priority and type.
    text = unescape(re.sub(r"<[^>]*>", "", description)).strip()
    match = re.match(r"^(?:Urgente|Alta|Normal|Baja)\s+-\s+(Nueva|Desmontado y Montado)\s+-\s+", text, re.I)
    if not match:
        return ""
    return "new" if match[1].lower() == "nueva" else "remove_and_install"

def _consent_bindings():
    """Operator-maintained evidence only; never infer consent from a customer."""
    path = Path.home() / ".local/state/gway-remote/odoo-consents.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 262144:
                raise ValueError("unsafe evidence store")
            data = json.load(stream)
            if type(data) is not dict:
                raise ValueError("invalid evidence store")
            return data
    except (OSError, ValueError, UnicodeError):
        raise RuntimeError("odoo_consent_store_invalid") from None

def _consent_url(bindings, ident, partner_id, ticket):
    record = bindings.get(str(ident))
    if not ticket or type(partner_id) is not int or type(record) is not dict:
        return None
    if type(record.get("partner_id")) is not int or record["partner_id"] != partner_id or record.get("ticket") != ticket:
        return None
    file_id = record.get("file_id")
    if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,150}", file_id):
        return None
    return "https://drive.google.com/file/d/" + file_id + "/view"

def search(arguments):
    if type(arguments) is not dict or set(arguments) - {"page", "limit"}:
        raise ValueError("invalid_arguments")
    page, limit = arguments.get("page", 1), arguments.get("limit", 10)
    if type(page) is not int or not 1 <= page <= 1000 or type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("invalid_pagination")
    leads = _query("crm.lead", [["type", "=", "opportunity"], ["active", "=", True]],
                   "id,name,partner_id,partner_name,contact_name,priority,description,probability,"
                   "stage_id,date_last_stage_update,order_ids,phone,mobile,street,street2,city,state_id,zip,country_id",
                   limit + 1, (page - 1) * limit)
    bindings = _consent_bindings()
    # Preserve raw lead pagination and quote association. All related reads
    # are bounded by the page size, never by the number of customers.
    active = {}
    seen = set()
    for lead in leads[:limit]:
        ident = lead.get("id")
        if type(ident) is not int or ident <= 0 or ident in seen:
            raise RuntimeError("odoo_response_invalid")
        seen.add(ident)
        if lead.get("probability", 0) != 100:
            active[ident] = lead

    orders_by_lead = {}
    # sale_crm exposes linked order IDs in the lead read. Only an explicit
    # empty list proves there are no related quotes; otherwise verify in one batch.
    quote_leads = {ident for ident, lead in active.items() if lead.get("order_ids") != []}
    if quote_leads:
        orders = _query("sale.order", [["opportunity_id", "in", sorted(quote_leads)],
                        ["state", "!=", "cancel"]], "id,name,state,opportunity_id", len(quote_leads) + 1)
        for order in orders:
            ident = _rel(order, "opportunity_id")
            if ident not in quote_leads:
                raise RuntimeError("odoo_response_invalid")
            # A saturated result necessarily contains duplicate associations.
            # Never select a current quote based on ordering or partner.
            if ident in orders_by_lead:
                raise RuntimeError("odoo_current_quotation_ambiguous")
            orders_by_lead[ident] = order
    pending = []
    for ident, lead in active.items():
        order = orders_by_lead.get(ident, {})
        state = _text(order, "state")
        if state in ("sent", "sale", "done"):
            continue
        if state not in ("", "draft"):
            raise RuntimeError("odoo_response_invalid")
        pending.append((ident, lead, order, state, _rel(lead, "partner_id"), _porsche_ticket(lead)))

    now = datetime.now(timezone.utc)
    origin = os.getenv("GWAY_REMOTE_ODOO_ORIGIN", "")
    rows = []
    for ident, lead, order, state, partner_id, ticket in pending:
        stage_since, stage_age = _stage_timing(lead, now)
        order_id = order.get("id")
        if order and (type(order_id) is not int or order_id <= 0):
            raise RuntimeError("odoo_response_invalid")
        address = [_text(lead, k) for k in ("street", "street2", "city", "zip")]
        for key in ("state_id", "country_id"):
            val = lead.get(key)
            if isinstance(val, list) and len(val) == 2 and isinstance(val[1], str):
                address.append(val[1])
        rows.append({"id": ident, "disposition": "pending",
                     "title": _text(lead, "name"),
                     "customer": _customer_name(lead),
                     "stage_id": _rel(lead, "stage_id"), "stage_name": _stage_name(lead),
                     "stage_since": stage_since, "stage_age_seconds": stage_age,
                     "phone": _text(lead, "phone") or _text(lead, "mobile"),
                     "complete_address": ", ".join(filter(None, address)),
                     "priority": {"3": "Urgente", "2": "Alta", "1": "Normal"}.get(_text(lead, "priority"), ""),
                     "request_type": _request_type(_text(lead, "description")),
                     "consent_url": _consent_url(bindings, ident, partner_id, ticket), "quotation_name": _text(order, "name") or None,
                     "quotation_state": state or None, "quotation_id": order_id,
                     "quotation_url": quotation_record_url(order_id, origin) if order_id is not None else None})
    return {"opportunities": rows, "has_next": len(leads) > limit}
