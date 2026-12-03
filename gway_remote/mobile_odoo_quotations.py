"""Read-only Odoo quotation catalogue and native PDF bridge for the mobile API.

Bastion credentials remain on gway-001. Only fixed local CLI programs are
invoked; no command strings, paths or report template names are user-supplied.
"""
from __future__ import annotations

import json
import os
import time
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path("/opt/odoo-gelectriic/current/bin")
MAX_PDF = 20 * 1024 * 1024
MAX_RESULTS = 30
MAX_PAGE = 1000
QUERY_LIMIT = 80


def _run(executable, args, timeout=30):
    script = ROOT / executable
    if not script.is_file():
        raise RuntimeError("odoo_cli_unavailable")
    try:
        done = subprocess.run(
            [str(script), *args], timeout=timeout, capture_output=True,
            check=False, text=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("odoo_cli_unavailable") from exc
    if done.returncode:
        # Never propagate CLI stdout/stderr: Odoo may embed customer or auth data.
        raise RuntimeError("odoo_operation_failed")
    return done.stdout


def _valid_id(order_id):
    if type(order_id) is not int or not 1 <= order_id <= 2_147_483_647:
        raise ValueError("invalid_quotation_id")
    return order_id


# Only recognized vehicle makes in the actual quotation template qualify.
# Generic EVSE/industrial templates have no vehicle brand.
_VEHICLE_BRANDS = ("Mini Cooper", "Porsche", "Audi", "Tesla", "BMW", "BYD",
                   "Zeeker", "Zeekr", "Mini", "Mitsubishi", "Changan",
                   "JAC", "Geely", "Cupra")

def suggested_pdf_filename(row):
    template = row.get("sale_order_template_id")
    partner = row.get("partner_id")
    name = row.get("name")
    if (not isinstance(template, list) or len(template) != 2 or
            type(template[0]) is not int or template[0] <= 0 or
            not isinstance(template[1], str) or not isinstance(partner, list) or
            len(partner) != 2 or type(partner[0]) is not int or partner[0] <= 0 or
            not isinstance(partner[1], str) or not isinstance(name, str)):
        return None
    folio = re.match(r"^([A-Za-z]+[0-9]+)(?:\s|$)", name)
    label = re.sub(r"^(?:Instalación|Inst\.)\s+", "", template[1].strip(), flags=re.I)
    brand = next((make for make in _VEHICLE_BRANDS
                  if re.match(re.escape(make) + r"(?:\s|$)", label, re.I)), None)
    # Strip diacritics; select one letter from each name word, never path characters.
    normalized = unicodedata.normalize("NFKD", partner[1])
    words = re.findall(r"[A-Za-z]+", "".join(ch for ch in normalized
                                             if not unicodedata.combining(ch)))
    initials = "".join(word[0].upper() for word in words)
    if not folio or not brand or not 1 <= len(initials) <= 16:
        return None
    return f"Cotización {folio[1]} {initials} - {brand}.pdf"


def quotation_record_url(order_id, origin):
    order_id = _valid_id(order_id)
    if not isinstance(origin, str) or any(ch.isspace() or ch == "\\" for ch in origin):
        return None
    try:
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/") or parsed.query
                or parsed.fragment or parsed.port not in (None, 443)
                or "?" in origin or "#" in origin):
            return None
    except ValueError:
        return None
    return f"https://{parsed.netloc}/web#id={order_id}&model=sale.order&view_type=form"


def _vehicle_brands(orders, until):
    """Use only exact Odoo order → opportunity → (partner,ticket) evidence."""
    from .mobile_odoo_opportunities import _porsche_ticket, _rel, _text

    def query(model, domain, fields, limit):
        remaining = min(4, until - time.monotonic())
        if remaining < 0.1:
            raise RuntimeError("odoo_metadata_deadline")
        raw = _run("odoo-domain", ["--model", model, "--domain", json.dumps(domain),
                   "--fields", fields, "--limit", str(limit)], timeout=remaining)
        rows = json.loads(raw)
        if type(rows) is not list or len(rows) > limit or any(type(row) is not dict for row in rows):
            raise RuntimeError("odoo_response_invalid")
        return rows

    ids = {row["id"]: _rel(row, "partner_id") for row in orders if row.get("state") in ("draft", "sent")}
    if not ids:
        return {}
    links = query("sale.order", [["id", "in", sorted(ids)]], "id,partner_id,opportunity_id", len(ids))
    candidates = {}
    for link in links:
        order_id, partner, lead = link.get("id"), _rel(link, "partner_id"), _rel(link, "opportunity_id")
        if type(order_id) is not int or order_id not in ids or order_id in candidates:
            return {}
        candidates[order_id] = (partner, lead) if partner == ids[order_id] and partner and lead else None
    lead_ids = sorted({item[1] for item in candidates.values() if item is not None})
    if not lead_ids:
        return {}
    leads = query("crm.lead", [["id", "in", lead_ids]], "id,partner_id,name,description", len(lead_ids))
    by_lead = {}
    for lead in leads:
        ident = lead.get("id")
        if type(ident) is not int or ident not in lead_ids or ident in by_lead:
            return {}
        by_lead[ident] = (_rel(lead, "partner_id"), _porsche_ticket(lead))
    order_pairs = {}
    for order_id, candidate in candidates.items():
        if candidate is None:
            continue
        partner, lead = candidate
        pair = by_lead.get(lead)
        if pair and pair[0] == partner and pair[1]:
            order_pairs[order_id] = pair
    pairs = set(order_pairs.values())
    if not pairs:
        return {}
    domain = ["|"] * (len(pairs) - 1)
    for partner, ticket in sorted(pairs):
        domain.extend(["&", ["partner_id", "=", partner], ["porsche_ticket", "=", ticket]])
    limit = 2 * len(pairs) + 1
    vehicles = query("gelectriic.customer.vehicle", domain, "id,partner_id,porsche_ticket,brand", limit)
    if len(vehicles) >= limit:
        return {}
    matched = {}
    for vehicle in vehicles:
        pair = (_rel(vehicle, "partner_id"), _text(vehicle, "porsche_ticket"))
        if pair not in pairs:
            return {}
        brand = _text(vehicle, "brand")
        if not (0 < len(brand) <= 64 and all(ch.isprintable() for ch in brand)):
            brand = None
        matched.setdefault(pair, []).append(brand)
    return {order_id: matched[pair][0] for order_id, pair in order_pairs.items()
            if len(matched.get(pair, ())) == 1 and matched[pair][0]}


def search(arguments):
    if type(arguments) is not dict or set(arguments) - {"query", "limit", "page", "details"}:
        raise ValueError("invalid_arguments")
    details = arguments.get("details", False)
    if type(details) is not bool:
        raise ValueError("invalid_quotation_details")
    until = time.monotonic() + 26
    query = arguments.get("query", "")
    limit = arguments.get("limit", 10)
    page = arguments.get("page", 1)
    if type(query) is not str or len(query) > QUERY_LIMIT or any(ord(ch) < 32 for ch in query):
        raise ValueError("invalid_quotation_query")
    if type(limit) is not int or not 1 <= limit <= MAX_RESULTS:
        raise ValueError("invalid_quotation_limit")
    if type(page) is not int or not 1 <= page <= MAX_PAGE:
        raise ValueError("invalid_quotation_page")
    query = query.strip()
    # Explicit OR between quotation reference and partner display name.
    quote_states = ["state", "in", ["draft", "sent"]]
    domain = ["&", quote_states, "|", ["name", "ilike", query],
              ["partner_id", "ilike", query]] if query else [quote_states]
    raw = _run("odoo-domain", [
        "--model", "sale.order", "--domain", json.dumps(domain),
        "--fields", "id,name,state,partner_id,date_order,amount_total,currency_id,sale_order_template_id",
        "--order", "date_order desc,id desc", "--limit", str(limit + 1),
        "--offset", str((page - 1) * limit)], timeout=20 if details else 30)
    try:
        records = json.loads(raw)
        if type(records) is not list or len(records) > limit + 1:
            raise ValueError("unexpected Odoo response")
        result = []
        if any(type(row) is not dict or type(row.get("id")) is not int for row in records[:limit]):
            raise ValueError("unexpected Odoo row")
        brands = {}
        if details:
            try:
                brands = _vehicle_brands(records[:limit], until)
            except (RuntimeError, ValueError, TypeError, KeyError):
                pass  # optional evidence cannot make an otherwise valid quotation unavailable
        origin = os.getenv("GWAY_REMOTE_ODOO_ORIGIN", "") if details else ""
        for row in records[:limit]:
            if type(row) is not dict or type(row.get("id")) is not int:
                raise ValueError("unexpected Odoo row")
            if row.get("state") not in ("draft", "sent"):
                continue
            result.append({
                "id": row["id"], "name": row["name"],
                "customer": row.get("partner_id", ["", ""])[1],
                "date": row.get("date_order") or "",
                "total": row.get("amount_total", 0),
                "currency": row.get("currency_id", ["", ""])[1],
                "state": row["state"],
                "suggested_pdf_filename": suggested_pdf_filename(row),
                **({"vehicle_brand": brands.get(row["id"]),
                    "odoo_record_url": quotation_record_url(row["id"], origin)} if details else {}),
            })
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise RuntimeError("odoo_response_invalid") from exc
    return {"quotations": result, "count": len(result), "limit": limit,
            "page": page, "has_next": len(records) > limit}


def _pdf_filename(name):
    if type(name) is not str or not name.strip() or len(name) > 130:
        raise RuntimeError("odoo_pdf_name_invalid")
    if any(ch in name for ch in ("/", "\\", "\r", "\n", "\x00")):
        raise RuntimeError("odoo_pdf_name_invalid")
    return name.strip() + ".pdf"


def download(order_id):
    _valid_id(order_id)
    script = ROOT / "odoo-quotation-pdf"
    if not script.is_file():
        raise RuntimeError("odoo_cli_unavailable")
    with tempfile.TemporaryDirectory(prefix="gway-odoo-pdf-") as directory:
        _run("odoo-quotation-pdf", [
            "--order-id", str(order_id), "--credential-profile", "quotation",
            "--output-dir", directory], timeout=100)
        outputs = list(Path(directory).glob("*.pdf"))
        if len(outputs) != 1:
            raise RuntimeError("odoo_pdf_unavailable")
        path = outputs[0]
        size = path.stat().st_size
        if not 1024 <= size <= MAX_PDF:
            raise RuntimeError("odoo_pdf_invalid")
        document = path.read_bytes()
        if not document.startswith(b"%PDF-") or b"%%EOF" not in document[-2048:]:
            raise RuntimeError("odoo_pdf_invalid")
        return _pdf_filename(path.stem), document


def filename_headers(filename):
    """Content-Disposition with safe ASCII fallback and RFC5987 UTF-8 name."""
    from urllib.parse import quote
    if not filename.endswith(".pdf") or any(ord(c) < 32 for c in filename):
        raise ValueError("invalid_filename")
    plain = re.sub(r"[^A-Za-z0-9_. -]", "_", filename)
    plain = plain.replace('"', "_").replace("\\", "_")
    return f'attachment; filename="{plain}"; filename*=UTF-8\'\'{quote(filename, safe="")}'
