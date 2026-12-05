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


_REQUEST_LABELS = "Nueva|Desmontado y Montado"
_PRIORITY_LABELS = "Urgente|Alta|Normal|Baja"
_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}", re.ASCII)


def _description_lines(description):
    # Preserve HTML line boundaries so a label cannot consume the next field.
    if len(description) > 32768:
        return []
    text = re.sub(r"<(?:br\b[^>]*|/(?:p|div|li)\s*)>", "\n", description, flags=re.I)
    text = unescape(re.sub(r"<[^>]*>", "", text))
    return [re.sub(r"[ \t\u00a0]+", " ", line.strip()) for line in text.splitlines()]


def _unique_field(values, *, limit):
    if not values or any(not v or len(v) > limit or not v.isprintable() for v in values):
        return ""
    return values[0] if len({v.casefold() for v in values}) == 1 else ""


def _description_metadata(description, *, porsche_import=False):
    kinds, models, legacy_models, vins, addresses = [], [], [], [], []
    for line in _description_lines(description):
        request = (
            re.match(rf"^(?:{_PRIORITY_LABELS})\s+-\s+({_REQUEST_LABELS})\s+-\s+", line, re.I)
            or re.fullmatch(rf"(?:Tipo de solicitud|Solicitud):\s*({_REQUEST_LABELS})", line, re.I)
            or re.fullmatch(
                rf"Solicitud de instalaci[oó]n\s+({_REQUEST_LABELS})"
                rf"(?:\s+\([^()\n]{{1,80}}\))?[,;]?\s+prioridad\s+(?:{_PRIORITY_LABELS})\.?",
                line, re.I,
            )
            or re.fullmatch(
                rf"(?:La solicitud (?:es|es de tipo)|Se trata de una solicitud)\s+"
                rf"({_REQUEST_LABELS})(?:[,.]?\s+(?:con\s+|de\s+)?prioridad\s+(?:{_PRIORITY_LABELS}))?\.?",
                line, re.I,
            )
        )
        if request:
            kinds.append("new" if request[1].lower() == "nueva" else "remove_and_install")
        model = re.fullmatch(
            r"(?:(?:Modelo(?: del veh[ií]culo)?|Veh[ií]culo):\s*|(?:El )?modelo(?: del veh[ií]culo)? "
            r"(?:es|corresponde a)\s+)(.*)", line, re.I,
        )
        if model:
            models.append(model[1].strip().removesuffix("."))
        elif porsche_import:
            # Older intake prose puts the make/model before a comma and a model
            # year after it. Only accept this shape on an exact Porsche ticket.
            legacy = re.match(
                r"^(Porsche(?: [A-Za-z0-9-]{1,20}){1,5}),[^,.;]{0,48}\bmodelo\s+"
                r"(?:19|20)\d{2}(?=\s|[.,;]|$)", line, re.I,
            )
            if legacy:
                legacy_models.append(legacy[1])
        vin = re.fullmatch(r"(?:VIN(?: del veh[ií]culo)?|N[uú]mero de (?:serie|identificaci[oó]n vehicular)):\s*(.*)", line, re.I)
        if vin:
            value = vin[1].upper()
            vins.append(value if _VIN.fullmatch(value) else "")
        address = re.fullmatch(r"Domicilio de instalaci[oó]n:\s*(.*)", line, re.I)
        if address:
            addresses.append(address[1])
    return (_unique_field(kinds, limit=32), _unique_field(models or legacy_models, limit=100),
            _unique_field(vins, limit=17), _unique_field(addresses, limit=240))


def _request_type(description):
    return _description_metadata(description)[0]


def _installation_address(lead, fallback):
    parts = [_text(lead, key) for key in ("street", "street2", "city", "zip")]
    if not any(parts[:2]):
        return fallback
    for key in ("state_id", "country_id"):
        value = lead.get(key)
        if _rel(lead, key) and isinstance(value[1], str):
            parts.append(value[1].strip())
    return ", ".join(filter(None, parts))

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
        request_type, vehicle_model, vin, address = _description_metadata(
            _text(lead, "description"), porsche_import=ticket is not None,
        )
        rows.append({"id": ident, "disposition": "pending",
                     "title": _text(lead, "name"),
                     "customer": _customer_name(lead),
                     "stage_id": _rel(lead, "stage_id"), "stage_name": _stage_name(lead),
                     "stage_since": stage_since, "stage_age_seconds": stage_age,
                     "phone": _text(lead, "phone") or _text(lead, "mobile"),
                     "complete_address": _installation_address(lead, address),
                     "priority": {"3": "Urgente", "2": "Alta", "1": "Normal"}.get(_text(lead, "priority"), ""),
                     "request_type": request_type, "vehicle_model": vehicle_model, "vin": vin,
                     "consent_url": _consent_url(bindings, ident, partner_id, ticket), "quotation_name": _text(order, "name") or None,
                     "quotation_state": state or None, "quotation_id": order_id,
                     "quotation_url": quotation_record_url(order_id, origin) if order_id is not None else None})
    return {"opportunities": rows, "has_next": len(leads) > limit}
