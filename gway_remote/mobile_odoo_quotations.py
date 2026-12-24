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
ORDER_FIELDS = "id,name,state,partner_id,date_order,amount_total,currency_id,sale_order_template_id"
BRAND_FIELD = "gelectriic_vehicle_brand"
_OPTIONAL_FIELD_QUERY_ERRORS = frozenset({
    "odoo-domain: rpc_unavailable",
    "odoo-domain: access_denied",
})


class _OptionalBrandQueryFailed(RuntimeError):
    """The read including optional brand could not be completed."""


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
        # Accept only sanitized CLI markers, never return upstream output.
        if (executable == "odoo-domain" and done.returncode == 2
                and "--fields" in args
                and BRAND_FIELD in args[args.index("--fields") + 1].split(",")
                and done.stderr.strip() in _OPTIONAL_FIELD_QUERY_ERRORS):
            raise _OptionalBrandQueryFailed("odoo_optional_brand_unavailable")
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


def _quotation_brand(value):
    if not isinstance(value, str):
        return None
    brand = value.strip()
    return brand if 0 < len(brand) <= 64 and brand.isprintable() else None


def search(arguments):
    if type(arguments) is not dict or set(arguments) - {"query", "limit", "page", "details"}:
        raise ValueError("invalid_arguments")
    details = arguments.get("details", False)
    if type(details) is not bool:
        raise ValueError("invalid_quotation_details")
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
    def query_orders(fields, timeout):
        return _run("odoo-domain", [
            "--model", "sale.order", "--domain", json.dumps(domain),
            "--fields", fields, "--order", "date_order desc,id desc",
            "--limit", str(limit + 1), "--offset", str((page - 1) * limit),
        ], timeout=timeout)

    if details:
        deadline = time.monotonic() + 26
        try:
            raw = query_orders(f"{ORDER_FIELDS},{BRAND_FIELD}", 20)
        except _OptionalBrandQueryFailed:
            # Older/field-restricted Odoo installations can still list quotes.
            # Retry the identical scope once, with only the optional field removed.
            remaining = deadline - time.monotonic()
            if remaining < 0.1:
                raise
            raw = query_orders(ORDER_FIELDS, remaining)
    else:
        raw = query_orders(ORDER_FIELDS, 30)
    try:
        records = json.loads(raw)
        if type(records) is not list or len(records) > limit + 1:
            raise ValueError("unexpected Odoo response")
        result = []
        if any(type(row) is not dict or type(row.get("id")) is not int for row in records[:limit]):
            raise ValueError("unexpected Odoo row")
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
                **({"vehicle_brand": _quotation_brand(row.get(BRAND_FIELD)),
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
