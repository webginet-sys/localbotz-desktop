#!/usr/bin/env python3
"""LocalBotz Office — Quotation & Invoice core.

Original Webginet implementation. Stdlib only; everything lives on
this machine under ``<data_dir>/office/billing/``::

    company.json     company profile (name, logo, currency, terms...)
    quotations.json  quotation records
    invoices.json    invoice records (with payments)
    catalog.json     reusable price-list items
    counters.json    per-year document number sequences
    logo.<ext>       uploaded company logo (png / jpg / svg)

Money math uses :class:`decimal.Decimal` and rounds to 2dp at every
step: line discount first, then the overall discount, then tax on
the discounted amount. ``subtotal`` is the gross sum of
``qty * unit_price``; ``discount_total`` is line discounts plus the
overall discount, so ``subtotal - discount_total + tax_total ==
total`` always holds. Extra breakdown fields (``gross_subtotal``,
``line_discount_total``, ``overall_discount_total``,
``taxable_amount``) are stored alongside for display.

PDF export uses reportlab when it happens to be installed; it is
NOT a dependency — without it :meth:`BillingStore.export_pdf`
returns ``data=None`` with a note and the print-ready HTML export
is the route to PDF (browser print).
"""

from __future__ import annotations

import base64
import binascii
import copy
import csv
import html
import io
import json
import os
import re
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

CENT = Decimal("0.01")
LOGO_MAX_BYTES = 2 * 1024 * 1024
LOGO_EXTS = {"png", "jpg", "jpeg", "svg"}
LOGO_MIME = {"png": "image/png", "jpg": "image/jpeg",
             "jpeg": "image/jpeg", "svg": "image/svg+xml"}

QUOTATION_STATUSES = ("draft", "sent", "accepted", "rejected", "expired")
INVOICE_STATUSES = ("unpaid", "partial", "paid", "overdue")
_KIND_ALIASES = {
    "quotation": "quotation", "quotations": "quotation",
    "quote": "quotation", "quotes": "quotation", "qt": "quotation",
    "invoice": "invoice", "invoices": "invoice", "inv": "invoice",
}
CLIENT_FIELDS = ("name", "company", "contact", "address", "email", "phone")

DEFAULT_TERMS = (
    "Payment terms as agreed. Prices are valid for the validity "
    "period shown on this document. Work begins after written "
    "acceptance; any change in scope will be quoted separately."
)

DEFAULT_COMPANY = {
    "name": "Webginet Enterprise Private Limited",
    "website": "www.webginet.com",
    "logo_path": "",
    "address": "",
    "phone": "",
    "email": "",
    "tax_id": "",
    "bank_details": "",
    "currency": "USD",
    "tax_rate": 0,
    "terms": DEFAULT_TERMS,
    "validity_days": 30,
}


class BillingError(Exception):
    """User-facing billing error (message is safe to show as-is)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ helpers
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_str(value, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


def _money(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _num(value, field: str) -> Decimal:
    """Parse a finite Decimal from int/float/str/Decimal input."""
    if isinstance(value, bool) or value is None:
        raise BillingError(f"{field} must be a number.")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise BillingError(f"{field} must be a number.")
    if not number.is_finite():
        raise BillingError(f"{field} must be a finite number.")
    return number


def _amount(value, field: str, *, minimum=None, maximum=None) -> Decimal:
    number = _num(value, field)
    if minimum is not None and number < minimum:
        raise BillingError(f"{field} must be at least {minimum}.")
    if maximum is not None and number > maximum:
        raise BillingError(f"{field} must be at most {maximum}.")
    return number


def _as_float(number: Decimal) -> float:
    return float(_money(number))


def _int_field(value, field: str, *, minimum=0, maximum=3650) -> int:
    if isinstance(value, bool):
        raise BillingError(f"{field} must be a whole number.")
    try:
        number = int(Decimal(str(value).strip()))
    except (InvalidOperation, ValueError):
        raise BillingError(f"{field} must be a whole number.")
    if str(value).strip() not in (str(number), f"+{number}") \
            and Decimal(str(value).strip()) != number:
        raise BillingError(f"{field} must be a whole number.")
    if not minimum <= number <= maximum:
        raise BillingError(
            f"{field} must be between {minimum} and {maximum}.")
    return number


def _parse_date(value, field: str) -> date:
    text = str(value or "").strip()
    # Accept a full ISO timestamp by keeping its date part.
    if "T" in text:
        text = text.split("T", 1)[0]
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise BillingError(f"{field} must be a date (YYYY-MM-DD).")


def _clean_id_list(value, field: str = "document_ids") -> list:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise BillingError(f"{field} must be a list.")
    out = []
    for entry in value:
        text = _clean_str(entry, 200)
        if text and text not in out:
            out.append(text)
    return out[:200]


def normalize_kind(kind) -> str:
    kind = _KIND_ALIASES.get(str(kind or "").strip().lower())
    if kind is None:
        raise BillingError("kind must be 'quotation' or 'invoice'.")
    return kind


def compute_totals(items: list, discount_percent=0, tax_rate=0) -> dict:
    """Pure money math. ``items`` carry qty/unit_price/
    discount_percent; returns normalised items + total fields.

    Order: line discount -> overall discount -> tax. Every stored
    figure is rounded to 2dp (ROUND_HALF_UP)."""
    overall_pct = _amount(discount_percent, "discount_percent",
                           minimum=0, maximum=100)
    tax_pct = _amount(tax_rate, "tax_rate", minimum=0, maximum=100)
    normalised = []
    gross_subtotal = Decimal("0")
    line_discount_total = Decimal("0")
    for raw in items:
        qty = _amount(raw.get("qty", 1), "qty", minimum=0)
        unit_price = _amount(raw.get("unit_price", 0), "unit_price",
                              minimum=0)
        line_pct = _amount(raw.get("discount_percent", 0),
                            "discount_percent", minimum=0, maximum=100)
        gross = _money(qty * unit_price)
        line_discount = _money(gross * line_pct / 100)
        line_total = gross - line_discount
        gross_subtotal += gross
        line_discount_total += line_discount
        normalised.append({
            "description": _clean_str(raw.get("description"), 1000),
            "qty": float(qty) if qty != qty.to_integral_value()
                   else int(qty),
            "unit": _clean_str(raw.get("unit"), 50),
            "unit_price": _as_float(unit_price),
            "discount_percent": float(line_pct),
            "line_total": _as_float(line_total),
        })
    after_lines = gross_subtotal - line_discount_total
    overall_discount = _money(after_lines * overall_pct / 100)
    taxable = after_lines - overall_discount
    tax_total = _money(taxable * tax_pct / 100)
    total = taxable + tax_total
    return {
        "items": normalised,
        "subtotal": _as_float(gross_subtotal),
        "gross_subtotal": _as_float(gross_subtotal),
        "line_discount_total": _as_float(line_discount_total),
        "overall_discount_total": _as_float(overall_discount),
        "discount_total": _as_float(line_discount_total
                                     + overall_discount),
        "taxable_amount": _as_float(taxable),
        "tax_total": _as_float(tax_total),
        "total": _as_float(total),
    }


def _fmt_money(currency: str, value) -> str:
    amount = _money(_num(value if value is not None else 0, "amount"))
    text = f"{amount:,.2f}"
    return f"{currency} {text}" if currency else text


# ---------------------------------------------------------------- templates
def _tpl_item(description, unit="", qty=0):
    return {"description": description, "qty": qty, "unit": unit,
            "unit_price": 0, "discount_percent": 0}


TEMPLATES = [
    {
        "id": "general",
        "name": "General",
        "description": "Blank quotation with one service line.",
        "title": "",
        "items": [_tpl_item("Services", "lot", qty=1)],
    },
    {
        "id": "cctv-security",
        "name": "CCTV / Security System",
        "description": ("BOQ-style security system quotation: "
                        "cameras, recording, cabling and "
                        "installation, priced per building."),
        "title": "CCTV / Security System",
        "items": [
            _tpl_item("Site survey, design and BOQ preparation "
                      "(per building)", "lot"),
            _tpl_item("Bullet cameras (per BOQ, by building)", "pcs"),
            _tpl_item("Dome cameras (per BOQ, by building)", "pcs"),
            _tpl_item("NVR / recorder with channels as per BOQ", "pcs"),
            _tpl_item("Hard drives / recording storage", "pcs"),
            _tpl_item("Network switches and PoE equipment", "pcs"),
            _tpl_item("Cabling, conduits and accessories", "lot"),
            _tpl_item("Power supplies / UPS", "pcs"),
            _tpl_item("Installation and commissioning", "lot"),
            _tpl_item("Testing, training and handover", "lot"),
        ],
    },
    {
        "id": "it-services",
        "name": "IT Services",
        "description": "Consulting, hardware, software and support.",
        "title": "IT Services",
        "items": [
            _tpl_item("IT consultation and assessment", "hours", qty=1),
            _tpl_item("Hardware supply", "pcs", qty=1),
            _tpl_item("Software and licences", "pcs", qty=1),
            _tpl_item("Network setup", "lot", qty=1),
            _tpl_item("Installation and configuration", "lot", qty=1),
            _tpl_item("Support and maintenance", "months", qty=1),
        ],
    },
    {
        "id": "video-production",
        "name": "Video Production",
        "description": "Concept to delivered video.",
        "title": "Video Production",
        "items": [
            _tpl_item("Concept and script", "lot", qty=1),
            _tpl_item("Shooting / production day", "days", qty=1),
            _tpl_item("Editing and colour grade", "lot", qty=1),
            _tpl_item("Motion graphics and titles", "lot", qty=1),
            _tpl_item("Voiceover and music licensing", "lot", qty=1),
            _tpl_item("Delivery and revisions", "lot", qty=1),
        ],
    },
]


# ------------------------------------------------------------------- store
class BillingStore:
    """Quotations, invoices, catalog and company profile.

    ``sidecar`` (optional) is used only by :meth:`save_to_documents`
    to reach the file library (``sidecar.file_library()`` or a
    ``file_library`` attribute with ``add_item``). ``today_fn`` is an
    injection point for tests (returns a ``datetime.date``)."""

    def __init__(self, data_dir, sidecar=None, today_fn=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "office" / "billing"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._today_fn = today_fn or date.today
        self._lock = threading.RLock()
        self.company_file = self.root / "company.json"
        self.quotations_file = self.root / "quotations.json"
        self.invoices_file = self.root / "invoices.json"
        self.catalog_file = self.root / "catalog.json"
        self.counters_file = self.root / "counters.json"
        with self._lock:
            self._company = self._load_company()
            self._quotations = self._load_list(self.quotations_file,
                                               "quotations")
            self._invoices = self._load_list(self.invoices_file,
                                             "invoices")
            self._catalog = self._load_list(self.catalog_file, "catalog")
            self._counters = self._load_counters()
            self._reconcile_counters()

    # -- storage plumbing ---------------------------------------------
    def _today(self) -> date:
        value = self._today_fn()
        return value.date() if isinstance(value, datetime) else value

    @staticmethod
    def _read_json(path: Path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except Exception:
            raise BillingError(
                f"The billing data file {path.name} could not be "
                "read. It has been left untouched.", status=500)

    @staticmethod
    def _write_json(path: Path, payload) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)  # atomic on the same filesystem

    def _load_company(self) -> dict:
        data = self._read_json(self.company_file)
        company = dict(DEFAULT_COMPANY)
        if isinstance(data, dict):
            for key in DEFAULT_COMPANY:
                if key in data and data[key] is not None:
                    company[key] = data[key]
        return company

    def _load_list(self, path: Path, key: str) -> list:
        data = self._read_json(path)
        if isinstance(data, dict):
            data = data.get(key)
        if not isinstance(data, list):
            return []
        return [row for row in data
                if isinstance(row, dict) and row.get("id")]

    def _load_counters(self) -> dict:
        data = self._read_json(self.counters_file)
        counters = {"quotation": {}, "invoice": {}}
        if isinstance(data, dict):
            for kind in counters:
                rows = data.get(kind)
                if isinstance(rows, dict):
                    for year, seq in rows.items():
                        try:
                            counters[kind][str(int(year))] = int(seq)
                        except (TypeError, ValueError):
                            continue
        return counters

    def _reconcile_counters(self) -> None:
        """Never reuse a number, even if counters.json was lost."""
        pattern = re.compile(r"^(?:QT|INV)-(\d{4})-(\d+)$")
        for kind, rows in (("quotation", self._quotations),
                           ("invoice", self._invoices)):
            for row in rows:
                match = pattern.match(str(row.get("number") or ""))
                if match:
                    year, seq = match.group(1), int(match.group(2))
                    if seq > self._counters[kind].get(year, 0):
                        self._counters[kind][year] = seq

    def _save_company(self):
        self._write_json(self.company_file, self._company)

    def _save_quotations(self):
        self._write_json(self.quotations_file,
                         {"quotations": self._quotations})

    def _save_invoices(self):
        self._write_json(self.invoices_file,
                         {"invoices": self._invoices})

    def _save_catalog(self):
        self._write_json(self.catalog_file, {"catalog": self._catalog})

    def _save_counters(self):
        self._write_json(self.counters_file, self._counters)

    def _next_number(self, kind: str, year: int) -> str:
        seq = self._counters[kind].get(str(year), 0) + 1
        self._counters[kind][str(year)] = seq
        self._save_counters()
        prefix = "QT" if kind == "quotation" else "INV"
        return f"{prefix}-{year}-{seq:04d}"

    # -- company --------------------------------------------------------
    def _public_company(self) -> dict:
        company = copy.deepcopy(self._company)
        company["has_logo"] = bool(self._logo_path())
        company["logo_data_uri"] = self.logo_data_uri()
        return company

    def get_company(self) -> dict:
        with self._lock:
            return {"company": self._public_company()}

    def update_company(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            company = dict(self._company)
            for key, limit in (("name", 200), ("website", 300),
                               ("address", 1000), ("phone", 100),
                               ("email", 200), ("tax_id", 100),
                               ("bank_details", 2000),
                               ("terms", 5000)):
                if key in body:
                    company[key] = _clean_str(body.get(key), limit)
            if not company["name"]:
                raise BillingError("The company needs a name.")
            if "currency" in body:
                currency = _clean_str(body.get("currency"), 8).upper()
                if not re.fullmatch(r"[A-Z]{1,8}", currency or ""):
                    raise BillingError(
                        "currency must be a code like USD or QAR.")
                company["currency"] = currency
            if "tax_rate" in body:
                company["tax_rate"] = float(_amount(
                    body.get("tax_rate"), "tax_rate",
                    minimum=0, maximum=100))
            if "validity_days" in body:
                company["validity_days"] = _int_field(
                    body.get("validity_days"), "validity_days")
            # logo_path is managed by set_logo/remove_logo only.
            self._company = company
            self._save_company()
            return {"company": self._public_company()}

    def _logo_path(self):
        name = Path(str(self._company.get("logo_path") or "")).name
        if not name:
            return None
        path = self.root / name
        return path if path.is_file() else None

    def set_logo(self, filename=None, content_base64=None, **kwargs):
        """Store a company logo. Accepts (filename, base64), a dict
        body, or keyword arguments. png/jpg/svg, at most 2 MB."""
        if isinstance(filename, dict):
            body = filename
            filename = body.get("filename") or body.get("name")
            content_base64 = (body.get("content_base64")
                              or body.get("base64")
                              or body.get("data"))
        content_base64 = (content_base64 or kwargs.get("base64")
                          or kwargs.get("data"))
        name = Path(str(filename or "")).name
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        if ext not in LOGO_EXTS:
            raise BillingError(
                "The logo must be a PNG, JPG or SVG image.")
        encoded = str(content_base64 or "").strip()
        if encoded.startswith("data:") and "," in encoded:
            encoded = encoded.split(",", 1)[1]
        encoded = re.sub(r"\s+", "", encoded)
        if not encoded:
            raise BillingError("No logo image data was provided.")
        if len(encoded) > (LOGO_MAX_BYTES * 4 // 3) + 1024:
            raise BillingError("That logo is too large (limit 2 MB).")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise BillingError("That logo was not valid base64 data.")
        if not data:
            raise BillingError("That logo file is empty.")
        if len(data) > LOGO_MAX_BYTES:
            raise BillingError("That logo is too large (limit 2 MB).")
        if ext == "png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise BillingError("That file is not really a PNG image.")
        if ext in ("jpg", "jpeg") and not data.startswith(b"\xff\xd8"):
            raise BillingError("That file is not really a JPG image.")
        if ext == "svg":
            text = data.decode("utf-8", "replace").lower()
            if "<svg" not in text:
                raise BillingError("That file is not really an SVG.")
            if "<script" in text or "javascript:" in text \
                    or re.search(r"\son\w+\s*=", text):
                raise BillingError(
                    "That SVG contains scripts and was rejected.")
        stored_ext = "jpg" if ext == "jpeg" else ext
        with self._lock:
            for old_ext in ("png", "jpg", "jpeg", "svg"):
                (self.root / f"logo.{old_ext}").unlink(missing_ok=True)
            path = self.root / f"logo.{stored_ext}"
            tmp = self.root / f"logo.{stored_ext}.tmp"
            tmp.write_bytes(data)
            tmp.replace(path)
            self._company["logo_path"] = path.name
            self._save_company()
            return {"company": self._public_company(),
                    "logo_path": path.name,
                    "logo_data_uri": self.logo_data_uri()}

    def remove_logo(self) -> dict:
        with self._lock:
            for ext in ("png", "jpg", "jpeg", "svg"):
                (self.root / f"logo.{ext}").unlink(missing_ok=True)
            self._company["logo_path"] = ""
            self._save_company()
            return {"company": self._public_company()}

    def logo_data_uri(self) -> str:
        path = self._logo_path()
        if path is None:
            return ""
        ext = path.suffix.lower().lstrip(".")
        mime = LOGO_MIME.get(ext, "application/octet-stream")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def get_logo(self) -> dict:
        with self._lock:
            path = self._logo_path()
            return {
                "logo_path": path.name if path else "",
                "path": str(path) if path else "",
                "data_uri": self.logo_data_uri(),
            }

    # -- shared document fields -----------------------------------------
    @staticmethod
    def _clean_client(value) -> dict:
        if isinstance(value, str):
            value = {"name": value}
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise BillingError("client must be an object.")
        limits = {"name": 200, "company": 200, "contact": 200,
                  "address": 1000, "email": 200, "phone": 100}
        return {field: _clean_str(value.get(field), limits[field])
                for field in CLIENT_FIELDS}

    @staticmethod
    def _clean_items(value) -> list:
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            raise BillingError("items must be a list.")
        items = []
        for entry in value:
            if not isinstance(entry, dict):
                raise BillingError("Each item must be an object.")
            if not _clean_str(entry.get("description"), 1000):
                raise BillingError("Each item needs a description.")
            items.append({
                "description": entry.get("description"),
                "qty": entry.get("qty", 1),
                "unit": entry.get("unit", ""),
                "unit_price": entry.get("unit_price", 0),
                "discount_percent": entry.get("discount_percent", 0),
            })
        return items

    def _document_fields(self, body: dict, existing: dict | None):
        """Validate/normalise the fields quotations and invoices
        share. ``existing`` is None on create (company defaults
        apply) or the stored record on update (partial merge)."""
        creating = existing is None
        base = existing or {}
        company = self._company

        def pick(key, default=None):
            if key in body:
                return body.get(key)
            return base.get(key, default)

        client = self._clean_client(pick("client", {}))
        title = _clean_str(
            body.get("title", body.get("project"))
            if ("title" in body or "project" in body)
            else base.get("title", ""), 300)
        currency = _clean_str(
            pick("currency", company.get("currency") or "USD"),
            8).upper()
        if not re.fullmatch(r"[A-Z]{1,8}", currency or ""):
            raise BillingError("currency must be a code like USD.")
        discount_percent = float(_amount(
            pick("discount_percent", 0), "discount_percent",
            minimum=0, maximum=100))
        tax_rate = float(_amount(
            pick("tax_rate", company.get("tax_rate", 0)), "tax_rate",
            minimum=0, maximum=100))
        items = self._clean_items(pick("items", []))
        totals = compute_totals(items, discount_percent, tax_rate)
        issue_raw = pick("issue_date")
        issue = (_parse_date(issue_raw, "issue_date") if issue_raw
                 else self._today())
        fields = {
            "client": client,
            "title": title,
            "project": title,
            "items": totals.pop("items"),
            "discount_percent": discount_percent,
            "tax_rate": tax_rate,
            "currency": currency,
            "issue_date": issue.isoformat(),
            "terms": _clean_str(
                pick("terms", company.get("terms", "")), 5000),
            "notes": _clean_str(pick("notes", ""), 5000),
            "goal_id": _clean_str(pick("goal_id"), 200) or None,
            "sales_id": _clean_str(pick("sales_id"), 200) or None,
            "document_ids": _clean_id_list(pick("document_ids", [])),
            **totals,
        }
        if creating:
            now = _now_iso()
            fields["created_at"] = now
            fields["updated_at"] = now
        else:
            fields["updated_at"] = _now_iso()
        return fields, issue

    # -- quotations -------------------------------------------------------
    def _refresh_quotation(self, quote: dict) -> bool:
        """Auto-expire a sent quotation past its valid_until."""
        if quote.get("status") != "sent":
            return False
        try:
            valid_until = date.fromisoformat(
                str(quote.get("valid_until") or ""))
        except ValueError:
            return False
        if valid_until < self._today():
            quote["status"] = "expired"
            quote["updated_at"] = _now_iso()
            return True
        return False

    def _refresh_quotations(self) -> None:
        if any(self._refresh_quotation(q) for q in self._quotations):
            self._save_quotations()

    @staticmethod
    def _find(rows: list, ident, what: str) -> dict:
        ident = str(ident or "").strip()
        for row in rows:
            if row.get("id") == ident or row.get("number") == ident:
                return row
        raise BillingError(f"No such {what}.", status=404)

    @staticmethod
    def _matches(row: dict, needle: str) -> bool:
        if not needle:
            return True
        client = row.get("client") or {}
        haystack = " ".join(str(v or "") for v in (
            row.get("number"), row.get("title"), row.get("status"),
            client.get("name"), client.get("company"),
            client.get("email"))).lower()
        return needle in haystack

    def list_quotations(self, status: str = "", q: str = "") -> dict:
        with self._lock:
            self._refresh_quotations()
            wanted = str(status or "").strip().lower()
            if wanted and wanted not in QUOTATION_STATUSES:
                raise BillingError(
                    "status must be one of "
                    + ", ".join(QUOTATION_STATUSES) + ".")
            needle = str(q or "").strip().lower()
            rows = [copy.deepcopy(r) for r in self._quotations
                    if (not wanted or r.get("status") == wanted)
                    and self._matches(r, needle)]
            rows.sort(key=lambda r: (r.get("issue_date") or "",
                                     r.get("number") or ""),
                      reverse=True)
            return {"quotations": rows}

    def get_quotation(self, quotation_id) -> dict:
        with self._lock:
            self._refresh_quotations()
            return {"quotation": copy.deepcopy(
                self._find(self._quotations, quotation_id,
                           "quotation"))}

    def create_quotation(self, body: dict = None, **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            fields, issue = self._document_fields(body, None)
            validity = _int_field(
                body.get("validity_days",
                         self._company.get("validity_days", 30)),
                "validity_days")
            valid_until = (
                _parse_date(body["valid_until"], "valid_until")
                if body.get("valid_until")
                else issue + timedelta(days=validity))
            status = str(body.get("status") or "draft").lower()
            if status not in QUOTATION_STATUSES:
                raise BillingError(
                    "status must be one of "
                    + ", ".join(QUOTATION_STATUSES) + ".")
            quote = {
                "id": f"qt_{uuid.uuid4().hex[:16]}",
                "number": self._next_number("quotation", issue.year),
                **fields,
                "validity_days": validity,
                "valid_until": valid_until.isoformat(),
                "status": status,
                "invoice_ids": [],
            }
            self._refresh_quotation(quote)
            self._quotations.append(quote)
            self._save_quotations()
            return {"quotation": copy.deepcopy(quote)}

    def update_quotation(self, quotation_id, body: dict = None,
                         **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            self._refresh_quotations()
            quote = self._find(self._quotations, quotation_id,
                               "quotation")
            fields, issue = self._document_fields(body, quote)
            quote.update(fields)
            if "validity_days" in body:
                quote["validity_days"] = _int_field(
                    body.get("validity_days"), "validity_days")
            if body.get("valid_until"):
                quote["valid_until"] = _parse_date(
                    body["valid_until"], "valid_until").isoformat()
            elif "validity_days" in body or "issue_date" in body:
                quote["valid_until"] = (
                    issue + timedelta(
                        days=int(quote.get("validity_days") or 0))
                ).isoformat()
            if "status" in body:
                status = str(body.get("status") or "").lower()
                if status not in QUOTATION_STATUSES:
                    raise BillingError(
                        "status must be one of "
                        + ", ".join(QUOTATION_STATUSES) + ".")
                quote["status"] = status
            self._refresh_quotation(quote)
            self._save_quotations()
            return {"quotation": copy.deepcopy(quote)}

    def delete_quotation(self, quotation_id) -> dict:
        with self._lock:
            quote = self._find(self._quotations, quotation_id,
                               "quotation")
            self._quotations = [q for q in self._quotations
                                if q["id"] != quote["id"]]
            self._save_quotations()
            return {"deleted": True, "id": quote["id"],
                    "number": quote.get("number")}

    def duplicate_quotation(self, quotation_id) -> dict:
        with self._lock:
            self._refresh_quotations()
            source = self._find(self._quotations, quotation_id,
                                "quotation")
            body = copy.deepcopy(source)
            for key in ("id", "number", "status", "created_at",
                        "updated_at", "invoice_ids", "issue_date",
                        "valid_until"):
                body.pop(key, None)
            return self.create_quotation(body)

    # -- invoices ---------------------------------------------------------
    def _refresh_invoice(self, invoice: dict) -> bool:
        """Recompute paid/balance/status from payments + due date.

        Status precedence: paid > overdue > partial > unpaid;
        ``is_overdue`` and ``payment_status`` keep the detail."""
        total = _money(_num(invoice.get("total", 0), "total"))
        paid = sum((_money(_num(p.get("amount", 0), "amount"))
                    for p in invoice.get("payments") or []),
                   Decimal("0"))
        balance = total - paid
        try:
            due = date.fromisoformat(str(invoice.get("due_date") or ""))
        except ValueError:
            due = None
        overdue = bool(balance > 0 and due and due < self._today())
        if balance <= 0:
            status = "paid"
        elif overdue:
            status = "overdue"
        elif paid > 0:
            status = "partial"
        else:
            status = "unpaid"
        payment_status = ("paid" if balance <= 0
                          else "partial" if paid > 0 else "unpaid")
        changed = (
            invoice.get("status") != status
            or invoice.get("paid_amount") != _as_float(paid)
            or invoice.get("balance") != _as_float(balance)
            or invoice.get("is_overdue") != overdue)
        invoice["paid_amount"] = _as_float(paid)
        invoice["balance"] = _as_float(balance)
        invoice["status"] = status
        invoice["payment_status"] = payment_status
        invoice["is_overdue"] = overdue
        return changed

    def _refresh_invoices(self) -> None:
        if any(self._refresh_invoice(i) for i in self._invoices):
            self._save_invoices()

    def list_invoices(self, status: str = "", q: str = "") -> dict:
        with self._lock:
            self._refresh_invoices()
            wanted = str(status or "").strip().lower()
            if wanted and wanted not in INVOICE_STATUSES:
                raise BillingError(
                    "status must be one of "
                    + ", ".join(INVOICE_STATUSES) + ".")
            needle = str(q or "").strip().lower()
            rows = [copy.deepcopy(r) for r in self._invoices
                    if (not wanted or r.get("status") == wanted)
                    and self._matches(r, needle)]
            rows.sort(key=lambda r: (r.get("issue_date") or "",
                                     r.get("number") or ""),
                      reverse=True)
            return {"invoices": rows}

    def get_invoice(self, invoice_id) -> dict:
        with self._lock:
            self._refresh_invoices()
            return {"invoice": copy.deepcopy(
                self._find(self._invoices, invoice_id, "invoice"))}

    def create_invoice(self, body: dict = None, **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            fields, issue = self._document_fields(body, None)
            due_days = _int_field(body.get("due_days", 30), "due_days")
            due_date = (
                _parse_date(body["due_date"], "due_date")
                if body.get("due_date")
                else issue + timedelta(days=due_days))
            payments = []
            for entry in body.get("payments") or []:
                payments.append(self._clean_payment(entry))
            invoice = {
                "id": f"inv_{uuid.uuid4().hex[:16]}",
                "number": self._next_number("invoice", issue.year),
                **fields,
                "due_days": due_days,
                "due_date": due_date.isoformat(),
                "quotation_id": _clean_str(
                    body.get("quotation_id"), 200) or None,
                "quotation_number": _clean_str(
                    body.get("quotation_number"), 50),
                "payments": payments,
                "paid_amount": 0,
                "balance": fields["total"],
                "status": "unpaid",
                "payment_status": "unpaid",
                "is_overdue": False,
            }
            self._check_payments_fit(invoice)
            self._refresh_invoice(invoice)
            self._invoices.append(invoice)
            self._save_invoices()
            return {"invoice": copy.deepcopy(invoice)}

    def update_invoice(self, invoice_id, body: dict = None,
                       **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            self._refresh_invoices()
            invoice = self._find(self._invoices, invoice_id, "invoice")
            fields, issue = self._document_fields(body, invoice)
            invoice.update(fields)
            if "due_days" in body:
                invoice["due_days"] = _int_field(
                    body.get("due_days"), "due_days")
            if body.get("due_date"):
                invoice["due_date"] = _parse_date(
                    body["due_date"], "due_date").isoformat()
            elif "due_days" in body or "issue_date" in body:
                invoice["due_date"] = (
                    issue + timedelta(
                        days=int(invoice.get("due_days") or 30))
                ).isoformat()
            if "payments" in body:
                invoice["payments"] = [
                    self._clean_payment(p, existing_id=p.get("id"))
                    for p in body.get("payments") or []]
            self._check_payments_fit(invoice)
            self._refresh_invoice(invoice)
            invoice["updated_at"] = _now_iso()
            self._save_invoices()
            return {"invoice": copy.deepcopy(invoice)}

    def delete_invoice(self, invoice_id) -> dict:
        with self._lock:
            invoice = self._find(self._invoices, invoice_id, "invoice")
            self._invoices = [i for i in self._invoices
                              if i["id"] != invoice["id"]]
            self._save_invoices()
            return {"deleted": True, "id": invoice["id"],
                    "number": invoice.get("number")}

    def duplicate_invoice(self, invoice_id) -> dict:
        with self._lock:
            source = self._find(self._invoices, invoice_id, "invoice")
            body = copy.deepcopy(source)
            for key in ("id", "number", "status", "payment_status",
                        "is_overdue", "paid_amount", "balance",
                        "payments", "created_at", "updated_at",
                        "issue_date", "due_date"):
                body.pop(key, None)
            return self.create_invoice(body)

    def convert_quotation(self, quotation_id,
                          body: dict = None, **kwargs) -> dict:
        """Invoice a sent/accepted quotation; marks it accepted."""
        body = {**(body or {}), **kwargs}
        with self._lock:
            self._refresh_quotations()
            quote = self._find(self._quotations, quotation_id,
                               "quotation")
            if quote.get("status") not in ("sent", "accepted"):
                raise BillingError(
                    "Only a sent or accepted quotation can be "
                    f"converted (this one is {quote.get('status')}).")
            invoice_body = {
                key: copy.deepcopy(quote.get(key))
                for key in ("client", "title", "items",
                            "discount_percent", "tax_rate", "currency",
                            "terms", "notes", "goal_id", "sales_id",
                            "document_ids")
            }
            invoice_body["quotation_id"] = quote["id"]
            invoice_body["quotation_number"] = quote.get("number", "")
            for key in ("issue_date", "due_date", "due_days"):
                if body.get(key) is not None:
                    invoice_body[key] = body[key]
            result = self.create_invoice(invoice_body)
            quote["status"] = "accepted"
            quote.setdefault("invoice_ids", []).append(
                result["invoice"]["id"])
            quote["updated_at"] = _now_iso()
            self._save_quotations()
            result["quotation"] = copy.deepcopy(quote)
            return result

    # -- payments ---------------------------------------------------------
    def _clean_payment(self, entry, existing_id=None) -> dict:
        if not isinstance(entry, dict):
            raise BillingError("Each payment must be an object.")
        amount = _amount(entry.get("amount"), "amount", minimum=0)
        if amount <= 0:
            raise BillingError("A payment amount must be above zero.")
        pay_date = (_parse_date(entry["date"], "date")
                    if entry.get("date") else self._today())
        return {
            "id": _clean_str(existing_id or entry.get("id"), 80)
                  or f"pay_{uuid.uuid4().hex[:16]}",
            "date": pay_date.isoformat(),
            "amount": _as_float(amount),
            "method": _clean_str(entry.get("method"), 100),
            "note": _clean_str(entry.get("note"), 1000),
        }

    @staticmethod
    def _check_payments_fit(invoice: dict) -> None:
        total = _money(_num(invoice.get("total", 0), "total"))
        paid = sum((_money(_num(p.get("amount", 0), "amount"))
                    for p in invoice.get("payments") or []),
                   Decimal("0"))
        if paid > total:
            raise BillingError(
                f"Payments ({paid}) exceed the invoice total "
                f"({total}).")

    def add_payment(self, invoice_id, body: dict = None,
                    **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            self._refresh_invoices()
            invoice = self._find(self._invoices, invoice_id, "invoice")
            payment = self._clean_payment(body)
            balance = _money(_num(invoice.get("balance", 0), "balance"))
            if _money(_num(payment["amount"], "amount")) > balance:
                raise BillingError(
                    f"That payment is more than the balance due "
                    f"({balance} {invoice.get('currency', '')}).")
            invoice.setdefault("payments", []).append(payment)
            self._refresh_invoice(invoice)
            invoice["updated_at"] = _now_iso()
            self._save_invoices()
            return {"invoice": copy.deepcopy(invoice),
                    "payment": copy.deepcopy(payment)}

    def delete_payment(self, invoice_id, payment_id) -> dict:
        with self._lock:
            invoice = self._find(self._invoices, invoice_id, "invoice")
            payments = invoice.get("payments") or []
            kept = [p for p in payments if p.get("id") != payment_id]
            if len(kept) == len(payments):
                raise BillingError("No such payment.", status=404)
            invoice["payments"] = kept
            self._refresh_invoice(invoice)
            invoice["updated_at"] = _now_iso()
            self._save_invoices()
            return {"invoice": copy.deepcopy(invoice),
                    "deleted": True, "id": payment_id}

    # -- catalog ------------------------------------------------------------
    @staticmethod
    def _catalog_fields(body: dict, existing: dict | None) -> dict:
        base = existing or {}

        def pick(key, default=None):
            return body.get(key) if key in body else base.get(key,
                                                              default)
        name = _clean_str(pick("name", ""), 300)
        if not name:
            raise BillingError("A catalog item needs a name.")
        return {
            "name": name,
            "description": _clean_str(pick("description", ""), 2000),
            "unit": _clean_str(pick("unit", ""), 50),
            "unit_price": _as_float(_amount(
                pick("unit_price", 0), "unit_price", minimum=0)),
            "category": _clean_str(pick("category", ""), 100)
                        or "General",
        }

    def list_catalog(self, category: str = "", q: str = "") -> dict:
        with self._lock:
            wanted = str(category or "").strip().lower()
            needle = str(q or "").strip().lower()
            rows = []
            for row in self._catalog:
                if wanted and str(row.get("category") or "").lower() \
                        != wanted:
                    continue
                if needle and needle not in " ".join(
                        str(row.get(f) or "") for f in
                        ("name", "description", "category")).lower():
                    continue
                rows.append(copy.deepcopy(row))
            rows.sort(key=lambda r: (str(r.get("category") or ""),
                                     str(r.get("name") or "")))
            categories = sorted({str(r.get("category") or "General")
                                 for r in self._catalog})
            return {"catalog": rows, "items": rows,
                    "categories": categories}

    # Alias matching the other list_* names.
    list_catalog_items = list_catalog

    def get_catalog_item(self, item_id) -> dict:
        with self._lock:
            return {"item": copy.deepcopy(
                self._find(self._catalog, item_id, "catalog item"))}

    def create_catalog_item(self, body: dict = None, **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            now = _now_iso()
            item = {"id": f"cat_{uuid.uuid4().hex[:16]}",
                    **self._catalog_fields(body, None),
                    "created_at": now, "updated_at": now}
            self._catalog.append(item)
            self._save_catalog()
            return {"item": copy.deepcopy(item)}

    create_catalog = create_catalog_item

    def update_catalog_item(self, item_id, body: dict = None,
                            **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        with self._lock:
            item = self._find(self._catalog, item_id, "catalog item")
            item.update(self._catalog_fields(body, item))
            item["updated_at"] = _now_iso()
            self._save_catalog()
            return {"item": copy.deepcopy(item)}

    update_catalog = update_catalog_item

    def delete_catalog_item(self, item_id) -> dict:
        with self._lock:
            item = self._find(self._catalog, item_id, "catalog item")
            self._catalog = [c for c in self._catalog
                             if c["id"] != item["id"]]
            self._save_catalog()
            return {"deleted": True, "id": item["id"]}

    delete_catalog = delete_catalog_item

    # -- templates ----------------------------------------------------------
    def list_templates(self) -> dict:
        return {"templates": copy.deepcopy(TEMPLATES)}

    def get_template(self, template_id) -> dict:
        for template in TEMPLATES:
            if template["id"] == str(template_id or "").strip():
                return {"template": copy.deepcopy(template)}
        raise BillingError("No such template.", status=404)

    def create_from_template(self, template_id,
                             body: dict = None, **kwargs) -> dict:
        body = {**(body or {}), **kwargs}
        template = self.get_template(template_id)["template"]
        quote_body = {
            "title": template.get("title", ""),
            "items": copy.deepcopy(template["items"]),
            "notes": body.pop("notes", "")
                     or f"Created from the {template['name']} template.",
        }
        quote_body.update(body)  # caller fields win
        if "items" not in body:
            quote_body["items"] = copy.deepcopy(template["items"])
        result = self.create_quotation(quote_body)
        result["template"] = template
        return result

    # -- dashboard ------------------------------------------------------------
    def dashboard(self) -> dict:
        with self._lock:
            self._refresh_quotations()
            self._refresh_invoices()

            def bucket():
                return {"count": 0, "value": 0.0}

            quotes_by_status = {s: bucket()
                                for s in QUOTATION_STATUSES}
            accepted_by_currency = {}
            for quote in self._quotations:
                status = quote.get("status") or "draft"
                entry = quotes_by_status.setdefault(status, bucket())
                entry["count"] += 1
                entry["value"] = _as_float(
                    _num(entry["value"], "value")
                    + _num(quote.get("total", 0), "total"))
                if status == "accepted":
                    currency = quote.get("currency") or "USD"
                    accepted_by_currency[currency] = _as_float(
                        _num(accepted_by_currency.get(currency, 0),
                             "value")
                        + _num(quote.get("total", 0), "total"))

            invoices_by_status = {s: bucket()
                                  for s in INVOICE_STATUSES}
            # Outstanding money, by currency: unpaid/partial/overdue
            # balances and the paid total.
            money = {}
            for invoice in self._invoices:
                status = invoice.get("status") or "unpaid"
                entry = invoices_by_status.setdefault(status, bucket())
                entry["count"] += 1
                entry["value"] = _as_float(
                    _num(entry["value"], "value")
                    + _num(invoice.get("total", 0), "total"))
                currency = invoice.get("currency") or "USD"
                slot = money.setdefault(currency, {
                    "unpaid": 0.0, "overdue": 0.0, "paid": 0.0,
                    "outstanding": 0.0, "invoiced": 0.0})
                balance = _num(invoice.get("balance", 0), "balance")
                paid = _num(invoice.get("paid_amount", 0), "paid")
                slot["paid"] = _as_float(_num(slot["paid"], "v")
                                         + paid)
                slot["invoiced"] = _as_float(
                    _num(slot["invoiced"], "v")
                    + _num(invoice.get("total", 0), "total"))
                if balance > 0:
                    slot["outstanding"] = _as_float(
                        _num(slot["outstanding"], "v") + balance)
                    key = "overdue" if status == "overdue" else "unpaid"
                    slot[key] = _as_float(_num(slot[key], "v")
                                          + balance)
            return {
                "quotations": {
                    "total": len(self._quotations),
                    "by_status": quotes_by_status,
                    "accepted_value": quotes_by_status["accepted"]
                                      ["value"],
                    "accepted_by_currency": accepted_by_currency,
                },
                "invoices": {
                    "total": len(self._invoices),
                    "by_status": invoices_by_status,
                    "by_currency": money,
                },
                "catalog_items": len(self._catalog),
            }

    summary = dashboard

    # -- export ---------------------------------------------------------------
    def _get_document(self, kind, ident) -> tuple:
        kind = normalize_kind(kind)
        with self._lock:
            if kind == "quotation":
                self._refresh_quotations()
                return kind, copy.deepcopy(self._find(
                    self._quotations, ident, "quotation"))
            self._refresh_invoices()
            return kind, copy.deepcopy(self._find(
                self._invoices, ident, "invoice"))

    def export_html(self, kind, ident) -> str:
        kind, doc = self._get_document(kind, ident)
        with self._lock:
            company = copy.deepcopy(self._company)
            logo_uri = self.logo_data_uri()
        return _render_html(kind, doc, company, logo_uri)

    def export_csv(self, kind, ident) -> str:
        kind, doc = self._get_document(kind, ident)
        with self._lock:
            company = copy.deepcopy(self._company)
        return _render_csv(kind, doc, company)

    def export_pdf(self, kind, ident) -> dict:
        """PDF bytes via reportlab when available, else a note.

        Returns ``{data, filename, content_type, available, note}``;
        ``data`` is None (never raises) when reportlab is missing."""
        kind, doc = self._get_document(kind, ident)
        filename = f"{doc.get('number') or kind}.pdf"
        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.pdfgen import canvas
        except Exception:
            return {
                "data": None, "filename": filename,
                "content_type": "application/pdf", "available": False,
                "note": ("PDF export needs the optional reportlab "
                         "package, which is not installed. Use the "
                         "HTML export and print it to PDF instead."),
            }
        with self._lock:
            company = copy.deepcopy(self._company)
        lines = _document_lines(kind, doc, company)
        buffer = io.BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=A4)
        width, height = A4
        y = height - 48
        for line in lines:
            if y < 48:
                pdf.showPage()
                y = height - 48
            pdf.setFont("Helvetica-Bold" if line.startswith("# ")
                        else "Helvetica", 13 if line.startswith("# ")
                        else 10)
            pdf.drawString(48, y, line[2:] if line.startswith("# ")
                           else line)
            y -= 16
        pdf.showPage()
        pdf.save()
        return {"data": buffer.getvalue(), "filename": filename,
                "content_type": "application/pdf", "available": True,
                "note": ""}

    def save_to_documents(self, kind, ident) -> dict:
        """Save the HTML export into the file library documents.

        Uses ``sidecar.file_library`` (method or attribute) with
        ``add_item`` when available; otherwise writes the file to
        ``<data_dir>/library/documents/`` directly. Returns a dict
        with ``path`` (and ``document_id`` when the library gave
        one, also recorded on the document)."""
        kind, doc = self._get_document(kind, ident)
        number = doc.get("number") or kind
        filename = f"{number}.html"
        title = f"{kind.capitalize()} {number}"
        if doc.get("title"):
            title += f" — {doc['title']}"
        html_text = self.export_html(kind, doc["id"])

        library = None
        if self.sidecar is not None:
            candidate = getattr(self.sidecar, "file_library", None)
            try:
                library = candidate() if callable(candidate) \
                    else candidate
            except Exception:
                library = None
        if library is not None and hasattr(library, "add_item"):
            try:
                result = library.add_item({
                    "kind": "document",
                    "filename": filename,
                    "title": title,
                    "description": f"LocalBotz Office {kind} {number}",
                    "content_base64": base64.b64encode(
                        html_text.encode("utf-8")).decode("ascii"),
                })
                item = (result or {}).get("item") or {}
                document_id = item.get("id")
                if document_id:
                    self._record_document_id(kind, doc["id"],
                                             document_id)
                return {"path": item.get("path") or "",
                        "filename": item.get("filename") or filename,
                        "document_id": document_id,
                        "item": item, "kind": kind, "number": number,
                        "source": "file_library"}
            except Exception:
                pass  # fall through to the direct write below

        folder = self.data_dir / "library" / "documents"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / filename
        tmp = folder / (filename + ".tmp")
        tmp.write_text(html_text, encoding="utf-8")
        tmp.replace(path)
        return {"path": str(path), "filename": filename,
                "document_id": None, "item": None, "kind": kind,
                "number": number, "source": "library_documents"}

    def _record_document_id(self, kind: str, ident: str,
                            document_id: str) -> None:
        with self._lock:
            rows = (self._quotations if kind == "quotation"
                    else self._invoices)
            try:
                doc = self._find(rows, ident, kind)
            except BillingError:
                return
            ids = doc.setdefault("document_ids", [])
            if document_id not in ids:
                ids.append(document_id)
                doc["updated_at"] = _now_iso()
                if kind == "quotation":
                    self._save_quotations()
                else:
                    self._save_invoices()


# ------------------------------------------------------------------ render
def _esc(value) -> str:
    return html.escape(str(value or ""), quote=True)


def _render_html(kind: str, doc: dict, company: dict,
                 logo_uri: str) -> str:
    label = "Quotation" if kind == "quotation" else "Invoice"
    currency = doc.get("currency") or company.get("currency") or ""
    client = doc.get("client") or {}
    status = str(doc.get("status") or "").capitalize()

    company_lines = [company.get("address"), company.get("phone"),
                     company.get("email"), company.get("website")]
    if company.get("tax_id"):
        company_lines.append(f"Tax ID: {company['tax_id']}")
    company_html = "".join(
        f"<div>{_esc(line)}</div>" for line in company_lines if line)
    logo_html = (f'<img class="logo" src="{logo_uri}" '
                 f'alt="{_esc(company.get("name"))} logo">'
                 if logo_uri else "")

    client_lines = [client.get("name"), client.get("company"),
                    client.get("contact"), client.get("address"),
                    client.get("email"), client.get("phone")]
    client_html = "".join(f"<div>{_esc(line)}</div>"
                          for line in client_lines if line) \
        or "<div>—</div>"

    meta = [("Number", doc.get("number")),
            ("Issue date", doc.get("issue_date"))]
    if kind == "quotation":
        meta.append(("Valid until", doc.get("valid_until")))
    else:
        meta.append(("Due date", doc.get("due_date")))
        if doc.get("quotation_number"):
            meta.append(("Quotation", doc["quotation_number"]))
    meta_html = "".join(
        f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>"
        for k, v in meta if v)

    rows = []
    for index, item in enumerate(doc.get("items") or [], start=1):
        qty = item.get("qty", 0)
        qty_text = (f"{qty:g}" if isinstance(qty, (int, float))
                    else str(qty))
        discount = item.get("discount_percent") or 0
        rows.append(
            "<tr>"
            f"<td>{index}</td>"
            f"<td>{_esc(item.get('description'))}</td>"
            f"<td class='num'>{_esc(qty_text)}</td>"
            f"<td>{_esc(item.get('unit'))}</td>"
            f"<td class='num'>{_esc(_fmt_money(currency, item.get('unit_price')))}</td>"
            f"<td class='num'>{discount:g}%</td>"
            f"<td class='num'>{_esc(_fmt_money(currency, item.get('line_total')))}</td>"
            "</tr>")
    items_html = "".join(rows) or (
        "<tr><td colspan='7'>No items.</td></tr>")

    totals = [("Subtotal", doc.get("subtotal"))]
    if doc.get("discount_total"):
        overall = doc.get("discount_percent") or 0
        label_disc = (f"Discount ({overall:g}% overall)"
                      if overall else "Discount")
        totals.append((label_disc, -float(doc["discount_total"])))
    if doc.get("tax_total") or doc.get("tax_rate"):
        totals.append((f"Tax ({doc.get('tax_rate') or 0:g}%)",
                       doc.get("tax_total")))
    totals_html = "".join(
        f"<tr><th>{_esc(k)}</th>"
        f"<td class='num'>{_esc(_fmt_money(currency, v))}</td></tr>"
        for k, v in totals)
    totals_html += (
        f"<tr class='grand'><th>Total</th>"
        f"<td class='num'>{_esc(_fmt_money(currency, doc.get('total')))}</td></tr>")
    if kind == "invoice":
        totals_html += (
            f"<tr><th>Paid</th><td class='num'>"
            f"{_esc(_fmt_money(currency, doc.get('paid_amount')))}</td></tr>"
            f"<tr class='grand'><th>Balance due</th>"
            f"<td class='num'>{_esc(_fmt_money(currency, doc.get('balance')))}</td></tr>")

    payments_html = ""
    if kind == "invoice" and doc.get("payments"):
        pay_rows = "".join(
            "<tr>"
            f"<td>{_esc(p.get('date'))}</td>"
            f"<td>{_esc(p.get('method'))}</td>"
            f"<td>{_esc(p.get('note'))}</td>"
            f"<td class='num'>{_esc(_fmt_money(currency, p.get('amount')))}</td>"
            "</tr>" for p in doc["payments"])
        payments_html = (
            "<h2>Payments</h2><table><thead><tr><th>Date</th>"
            "<th>Method</th><th>Note</th><th class='num'>Amount</th>"
            f"</tr></thead><tbody>{pay_rows}</tbody></table>")

    sections = []
    if doc.get("notes"):
        sections.append(f"<h2>Notes</h2><p>{_esc(doc['notes'])}</p>")
    if doc.get("terms"):
        sections.append(
            f"<h2>Terms</h2><p>{_esc(doc['terms'])}</p>")
    if company.get("bank_details"):
        sections.append(
            "<h2>Bank details</h2><p>"
            + _esc(company["bank_details"]).replace("\n", "<br>")
            + "</p>")
    title_html = (f"<p class='project'>{_esc(doc['title'])}</p>"
                  if doc.get("title") else "")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{label} {_esc(doc.get('number'))} — {_esc(company.get('name'))}</title>
<style>
  @page {{ margin: 18mm; }}
  body {{ font-family: -apple-system, "Segoe UI", Roboto, Helvetica,
         Arial, sans-serif; color: #1a1a1a; margin: 40px auto;
         max-width: 820px; padding: 0 24px; font-size: 14px;
         line-height: 1.5; }}
  header {{ display: flex; justify-content: space-between;
           align-items: flex-start; gap: 24px;
           border-bottom: 3px solid #1a1a1a; padding-bottom: 16px; }}
  .logo {{ max-height: 64px; max-width: 220px; object-fit: contain;
          display: block; margin-bottom: 8px; }}
  .company-name {{ font-size: 20px; font-weight: 700; }}
  .doc-head {{ text-align: right; }}
  .doc-head h1 {{ margin: 0; font-size: 28px;
                 text-transform: uppercase; letter-spacing: 1px; }}
  .status {{ display: inline-block; margin-top: 6px; padding: 2px 10px;
            border: 1px solid #1a1a1a; border-radius: 999px;
            font-size: 12px; font-weight: 600;
            text-transform: uppercase; }}
  .cols {{ display: flex; justify-content: space-between; gap: 24px;
          margin: 24px 0; }}
  h2 {{ font-size: 13px; text-transform: uppercase;
       letter-spacing: 1px; color: #555; margin: 28px 0 8px; }}
  .project {{ font-size: 16px; font-weight: 600; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0; }}
  th, td {{ text-align: left; padding: 8px 10px;
           border-bottom: 1px solid #ddd; vertical-align: top; }}
  thead th {{ border-bottom: 2px solid #1a1a1a; font-size: 12px;
             text-transform: uppercase; letter-spacing: .5px; }}
  .num {{ text-align: right; white-space: nowrap; }}
  table.meta, table.totals {{ width: auto; margin: 0; }}
  table.meta th, table.totals th {{ border: none; color: #555;
      font-weight: 600; padding: 2px 16px 2px 0; }}
  table.meta td, table.totals td {{ border: none; padding: 2px 0; }}
  .totals-wrap {{ display: flex; justify-content: flex-end; }}
  table.totals .grand th, table.totals .grand td {{
      border-top: 2px solid #1a1a1a; font-size: 16px;
      font-weight: 700; color: #1a1a1a; padding-top: 8px; }}
  footer {{ margin-top: 40px; border-top: 1px solid #ddd;
           padding-top: 12px; color: #777; font-size: 12px;
           text-align: center; }}
  @media print {{ body {{ margin: 0; max-width: none; }} }}
</style>
</head>
<body>
<header>
  <div>
    {logo_html}
    <div class="company-name">{_esc(company.get('name'))}</div>
    {company_html}
  </div>
  <div class="doc-head">
    <h1>{label}</h1>
    <div>{_esc(doc.get('number'))}</div>
    <span class="status">{_esc(status)}</span>
  </div>
</header>
<div class="cols">
  <div><h2>{'Prepared for' if kind == 'quotation' else 'Billed to'}</h2>
  {client_html}</div>
  <table class="meta">{meta_html}</table>
</div>
{title_html}
<table>
  <thead><tr><th>#</th><th>Description</th><th class="num">Qty</th>
  <th>Unit</th><th class="num">Unit price</th>
  <th class="num">Disc.</th><th class="num">Line total</th></tr></thead>
  <tbody>{items_html}</tbody>
</table>
<div class="totals-wrap"><table class="totals">{totals_html}</table></div>
{payments_html}
{''.join(sections)}
<footer>{_esc(company.get('name'))}
{' · ' + _esc(company['website']) if company.get('website') else ''}
</footer>
</body>
</html>
"""


def _render_csv(kind: str, doc: dict, company: dict) -> str:
    label = "Quotation" if kind == "quotation" else "Invoice"
    currency = doc.get("currency") or ""
    client = doc.get("client") or {}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([label, doc.get("number", "")])
    writer.writerow(["Company", company.get("name", "")])
    writer.writerow(["Website", company.get("website", "")])
    writer.writerow(["Client", client.get("name", "")])
    writer.writerow(["Client company", client.get("company", "")])
    writer.writerow(["Client email", client.get("email", "")])
    writer.writerow(["Project", doc.get("title", "")])
    writer.writerow(["Status", doc.get("status", "")])
    writer.writerow(["Issue date", doc.get("issue_date", "")])
    if kind == "quotation":
        writer.writerow(["Valid until", doc.get("valid_until", "")])
    else:
        writer.writerow(["Due date", doc.get("due_date", "")])
    writer.writerow(["Currency", currency])
    writer.writerow([])
    writer.writerow(["#", "Description", "Qty", "Unit", "Unit price",
                     "Discount %", "Line total"])
    for index, item in enumerate(doc.get("items") or [], start=1):
        writer.writerow([index, item.get("description", ""),
                         item.get("qty", ""), item.get("unit", ""),
                         f"{float(item.get('unit_price') or 0):.2f}",
                         item.get("discount_percent", 0),
                         f"{float(item.get('line_total') or 0):.2f}"])
    writer.writerow([])
    writer.writerow(["Subtotal", f"{float(doc.get('subtotal') or 0):.2f}"])
    writer.writerow(["Discount",
                     f"-{float(doc.get('discount_total') or 0):.2f}"])
    writer.writerow([f"Tax ({doc.get('tax_rate') or 0:g}%)",
                     f"{float(doc.get('tax_total') or 0):.2f}"])
    writer.writerow(["Total", f"{float(doc.get('total') or 0):.2f}"])
    if kind == "invoice":
        writer.writerow(["Paid",
                         f"{float(doc.get('paid_amount') or 0):.2f}"])
        writer.writerow(["Balance",
                         f"{float(doc.get('balance') or 0):.2f}"])
        if doc.get("payments"):
            writer.writerow([])
            writer.writerow(["Payments"])
            writer.writerow(["Date", "Method", "Note", "Amount"])
            for payment in doc["payments"]:
                writer.writerow(
                    [payment.get("date", ""), payment.get("method", ""),
                     payment.get("note", ""),
                     f"{float(payment.get('amount') or 0):.2f}"])
    return out.getvalue()


def _document_lines(kind: str, doc: dict, company: dict) -> list:
    """Plain-text lines for the optional reportlab PDF."""
    label = "Quotation" if kind == "quotation" else "Invoice"
    currency = doc.get("currency") or ""
    client = doc.get("client") or {}
    lines = [f"# {label} {doc.get('number', '')}",
             str(company.get("name") or ""),
             f"Client: {client.get('name') or client.get('company') or ''}",
             f"Project: {doc.get('title') or ''}",
             f"Status: {doc.get('status') or ''}",
             f"Issue date: {doc.get('issue_date') or ''}", ""]
    for item in doc.get("items") or []:
        lines.append(
            f"{item.get('description', '')}  x{item.get('qty', '')} "
            f"{item.get('unit', '')} @ "
            f"{_fmt_money(currency, item.get('unit_price'))} = "
            f"{_fmt_money(currency, item.get('line_total'))}")
    lines += ["",
              f"Subtotal: {_fmt_money(currency, doc.get('subtotal'))}",
              f"Discount: {_fmt_money(currency, doc.get('discount_total'))}",
              f"Tax: {_fmt_money(currency, doc.get('tax_total'))}",
              f"# Total: {_fmt_money(currency, doc.get('total'))}"]
    if kind == "invoice":
        lines.append(
            f"Balance due: {_fmt_money(currency, doc.get('balance'))}")
    if doc.get("terms"):
        lines += ["", f"Terms: {doc['terms']}"]
    if company.get("bank_details"):
        lines += ["", f"Bank details: {company['bank_details']}"]
    # Keep lines inside the page width for the simple canvas layout.
    return [line[:110] for line in lines]
