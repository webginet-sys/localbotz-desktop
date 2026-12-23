"""Outreach / Lead Generation — backend core (no HTTP here).

Original Webginet Team implementation for LocalBotz. Compliant
outreach only, by design:

* Companies come from OpenStreetMap (free, Overpass API), a CSV the
  user imports, or a paid source whose estimated cost is shown and
  confirmed before anything runs (placeholder adapters — no charge
  is ever made from here).
* Buying signals are read from the company's own public website,
  robots.txt-respecting and rate-limited, with no model cost. A
  signal is only ever a suggestion until the user confirms it.
* Decision makers are people named as owner/manager/etc. on the
  company's own pages (max 2 per company, source URL saved).
* Email addresses carry a status: verified / risky / guess /
  invalid. Only ``verified`` (published on the company site, a
  verifier API result, a reply from that address, or the user's own
  confirmation) may be sent to.
* NOTHING sends without the user's approval. Drafts sit in the
  Outbox; each send is approved by the user (autopilot is opt-in
  with its own daily cap and the same guardrails). Pre-send checks
  block unresolved merge tags, banned phrases, too many/shortened
  links, over-long copy, undeliverable or suppressed addresses, a
  paused kill switch, the daily limit and sends outside the
  office-hours window. Unsubscribe / opt-out is honoured
  immediately and forever (suppression list).
* Sending reuses the existing Office email configuration
  (Gmail / Microsoft 365 / any SMTP) via the sidecar; replies are
  classified and answer drafts wait for approval too.

Storage (atomic JSON writes under ``<data_dir>/outreach/``):
companies, people, messages (outbox), replies, inbound,
suppression, sequences, meetings, settings.

Injectables (all optional, used by tests): ``http(url, data=None,
headers=None) -> str|dict``, ``chat_fn(messages) -> str|dict``,
``mx_lookup(domain) -> bool``, ``sender_fn(to, subject, body)``,
``sleep(seconds)``, ``now_fn() -> datetime``.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

EMAIL_STATUSES = ("verified", "risky", "guess", "invalid", "unknown")
REPLY_CLASSES = ("interested", "objection", "auto_reply", "opt_out",
                 "other")
BANNED_PHRASES = (
    "guaranteed", "100% free", "act now", "limited time offer",
    "make money fast", "risk-free", "no obligation", "winner",
    "cash bonus", "double your", "miracle", "urgent!!!",
    "buy now!!!", "free money", "work from home and earn",
)
ROLE_LOCALPARTS = {
    "info", "sales", "hello", "contact", "support", "admin",
    "office", "enquiries", "inquiries", "team", "mail", "general",
    "reception", "bookings", "orders", "service", "help",
}
DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com",
    "tempmail.com", "throwaway.email", "yopmail.com",
}
SHORTENER_HOSTS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl",
                   "ow.ly", "rb.gy", "cutt.ly", "shorturl.at"}
# Category -> OpenStreetMap tag filter (key=value). Anything else
# falls back to a name search inside the city area.
OSM_CATEGORIES = {
    "dentist": "amenity=dentist", "doctor": "amenity=doctors",
    "clinic": "amenity=clinic", "pharmacy": "amenity=pharmacy",
    "restaurant": "amenity=restaurant", "cafe": "amenity=cafe",
    "bar": "amenity=bar", "hotel": "tourism=hotel",
    "gym": "leisure=fitness_centre", "salon": "shop=hairdresser",
    "beauty salon": "shop=beauty", "plumber": "craft=plumber",
    "electrician": "craft=electrician", "carpenter": "craft=carpenter",
    "lawyer": "office=lawyer", "accountant": "office=accountant",
    "real estate": "office=estate_agent", "insurance": "office=insurance",
    "car repair": "shop=car_repair", "bakery": "shop=bakery",
    "florist": "shop=florist", "optician": "shop=optician",
    "vet": "amenity=veterinary", "school": "amenity=school",
    "kindergarten": "amenity=kindergarten",
    "photographer": "craft=photographer",
    "cleaning": "craft=cleaning", "roofer": "craft=roofer",
    "painter": "craft=painter", "locksmith": "craft=locksmith",
}
# Paid lead sources are placeholders: the UI shows the estimated
# cost and asks for confirmation before a run, and a run without a
# configured adapter/key stops with a plain explanation. LocalBotz
# never charges the user itself.
PAID_SOURCES = {
    "apollo": {"label": "Apollo.io (paid)", "cost_per_record": 0.05,
               "currency": "USD"},
    "hunter": {"label": "Hunter.io (paid)", "cost_per_record": 0.04,
               "currency": "USD"},
    "zoominfo": {"label": "ZoomInfo (paid)", "cost_per_record": 0.30,
                 "currency": "USD"},
}
ROLE_WORDS = (
    "owner", "founder", "co-founder", "director", "manager",
    "principal", "partner", "proprietor", "ceo", "managing director",
    "practice manager", "head of",
)
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+"
    r"(\.[A-Za-z0-9-]+)+$")
_EMAIL_FIND_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+"
    r"(?:\.[A-Za-z0-9-]+)+")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_NAME_RE = r"([A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?:\s+[A-Z][a-z]+){1,2})"

_SETTINGS_DEFAULTS = {
    "daily_limit": 20,
    "office_start": "09:00",
    "office_end": "17:00",
    "weekdays": [0, 1, 2, 3, 4],          # Mon-Fri
    "autopilot": False,
    "autopilot_max_per_day": 5,
    "paused": False,                       # sending kill switch
    "sender_name": "",
    "sender_company": "",
    "sender_address": "",                  # physical postal address
    "offer": "",                           # what the user sells
    "unsubscribe_text": (
        "Don't want emails like this? Reply \"unsubscribe\" and "
        "we will not contact you again."),
    "verifier_provider": "none",           # none|reoon|zerobounce
    "public_base_url": "",                 # for unsubscribe links
    "banned_phrases_extra": [],
    "inbound_token_hash": "",
    "unsubscribe_secret": "",
}
_STORES = ("companies", "people", "messages", "replies", "inbound",
           "suppression", "sequences", "meetings")


class OutreachError(ValueError):
    """Bad input or missing record (routes: 400, or 404 if
    'not found' is in the message)."""


# ---------------------------------------------------------------- helpers

def _now(now_fn=None) -> datetime:
    if now_fn is not None:
        value = now_fn()
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(
                tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_dt(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(
            tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(
        tzinfo=timezone.utc)


def _clean(value, limit=500) -> str:
    return _WS_RE.sub(" ", str(value or "")).strip()[:limit].strip()


def _new_id(prefix) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def domain_of(value) -> str:
    text = str(value or "").strip().lower()
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    if "://" in text:
        text = urllib.parse.urlparse(text).netloc or text
    text = text.split("/")[0].split(":")[0]
    return text[4:] if text.startswith("www.") else text


def _strip_html(html_text, limit=20000) -> str:
    import html as html_mod
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ",
                  str(html_text or ""))
    text = html_mod.unescape(_TAG_RE.sub(" ", text))
    return _WS_RE.sub(" ", text).strip()[:limit]


# ------------------------------------------------------------- MX lookup

def dns_mx_exists(domain, server="8.8.8.8", timeout=4.0) -> bool:
    """Minimal DNS MX query over UDP (stdlib only)."""
    domain = domain_of(domain)
    if not domain or "." not in domain:
        return False
    txid = secrets.randbits(16)
    header = struct.pack(">HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    qname = b"".join(struct.pack("B", len(part)) + part.encode()
                     for part in domain.split(".")) + b"\x00"
    packet = header + qname + struct.pack(">HH", 15, 1)  # MX, IN
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(packet, (server, 53))
            data, _ = sock.recvfrom(2048)
    except OSError:
        return False
    if len(data) < 12:
        return False
    _tx, _flags, _qd, answers, _ns, _ar = struct.unpack(
        ">HHHHHH", data[:12])
    return answers > 0


# --------------------------------------------------------- email patterns

def _name_parts(name):
    parts = [re.sub(r"[^a-z]", "", p.lower())
             for p in str(name or "").split()]
    parts = [p for p in parts if p]
    if not parts:
        return "", ""
    return parts[0], (parts[-1] if len(parts) > 1 else "")


def pattern_of(email, name) -> str:
    """Which address pattern an email follows for a person's name."""
    local = str(email or "").split("@")[0].lower()
    first, last = _name_parts(name)
    if not first:
        return "unknown"
    candidates = {
        "first.last": f"{first}.{last}" if last else "",
        "firstlast": f"{first}{last}" if last else "",
        "first": first,
        "flast": f"{first[0]}{last}" if last else "",
        "f.last": f"{first[0]}.{last}" if last else "",
        "firstl": f"{first}{last[0]}" if last else "",
        "last.first": f"{last}.{first}" if last else "",
        "last": last,
    }
    for pattern, value in candidates.items():
        if value and local == value:
            return pattern
    return "unknown"


def email_for_pattern(name, domain, pattern) -> str:
    first, last = _name_parts(name)
    domain = domain_of(domain)
    if not first or not domain:
        return ""
    local = {
        "first.last": f"{first}.{last}" if last else first,
        "firstlast": f"{first}{last}",
        "first": first,
        "flast": f"{first[0]}{last}" if last else first,
        "f.last": f"{first[0]}.{last}" if last else first,
        "firstl": f"{first}{last[0]}" if last else first,
        "last.first": f"{last}.{first}" if last else first,
        "last": last or first,
    }.get(pattern, "")
    return f"{local}@{domain}" if local else ""


PATTERN_RANK = ("first.last", "first", "flast", "firstlast",
                "f.last", "firstl", "last.first")


# ------------------------------------------------------- reply classifier

_OPT_OUT_RE = re.compile(
    r"\b(unsubscribe|opt[\s-]?out|remove me|stop emailing|"
    r"do not contact|don't contact|take me off)\b", re.I)
_AUTO_RE = re.compile(
    r"\b(out of office|automatic reply|auto[\s-]?reply|"
    r"away from (the )?office|on (annual )?leave|"
    r"will return on|currently unavailable)\b", re.I)
_INTERESTED_RE = re.compile(
    r"\b(interested|sounds good|tell me more|book a|schedule|"
    r"call me|let'?s talk|send (me )?(details|pricing|a quote)|"
    r"how much|price|demo|meeting)\b", re.I)
_OBJECTION_RE = re.compile(
    r"\b(not interested|no thanks|already have|too expensive|"
    r"no budget|not (right )?now|we'?re (happy|sorted|covered)|"
    r"please stop|spam)\b", re.I)


def classify_reply(text) -> str:
    body = str(text or "")
    if _OPT_OUT_RE.search(body):
        return "opt_out"
    if _AUTO_RE.search(body):
        return "auto_reply"
    if _OBJECTION_RE.search(body):
        return "objection"
    if _INTERESTED_RE.search(body):
        return "interested"
    return "other"


# ------------------------------------------------------------ OSM parsing

def build_overpass_query(category, city, limit=50) -> str:
    category = _clean(category, 80).lower()
    city = _clean(city, 80)
    if not category or not city:
        raise OutreachError("Give a category and a city to search.")
    limit = max(1, min(int(limit or 50), 200))
    area = f'area["name"="{city}"]["boundary"="administrative"]->.a;'
    tag = OSM_CATEGORIES.get(category)
    if tag:
        key, value = tag.split("=", 1)
        selector = f'nwr["{key}"="{value}"](area.a);'
    else:
        safe = re.escape(category)
        selector = f'nwr["name"~"{safe}",i](area.a);'
    return (f"[out:json][timeout:25];{area}({selector});"
            f"out center tags {limit};")


def parse_overpass(payload, category="", city="") -> list:
    """Overpass JSON -> company dicts (name required)."""
    if isinstance(payload, (str, bytes)):
        payload = json.loads(payload)
    companies = []
    for element in (payload or {}).get("elements") or []:
        tags = element.get("tags") or {}
        name = _clean(tags.get("name"), 160)
        if not name:
            continue
        website = _clean(tags.get("website")
                         or tags.get("contact:website"), 300)
        email = _clean(tags.get("email")
                       or tags.get("contact:email"), 200).lower()
        address_bits = [tags.get("addr:housenumber"),
                        tags.get("addr:street"), tags.get("addr:city"),
                        tags.get("addr:postcode")]
        companies.append({
            "name": name,
            "category": _clean(category, 80),
            "city": _clean(tags.get("addr:city") or city, 80),
            "address": _clean(" ".join(
                str(b) for b in address_bits if b), 240),
            "phone": _clean(tags.get("phone")
                            or tags.get("contact:phone"), 60),
            "website": website,
            "domain": domain_of(website or email),
            "source": "openstreetmap",
            "source_ref": (f"{element.get('type', 'node')}/"
                           f"{element.get('id', '')}"),
            "_osm_email": email,
        })
    return companies


# ------------------------------------------------------------- the store

class OutreachStore:
    def __init__(self, data_dir, sidecar=None, http=None, chat_fn=None,
                 mx_lookup=None, sender_fn=None, sleep=None,
                 now_fn=None, min_fetch_interval=2.0):
        self.dir = Path(data_dir) / "outreach"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._http = http
        self._chat_fn = chat_fn
        self._mx_lookup = mx_lookup or dns_mx_exists
        self._sender_fn = sender_fn
        self._sleep = sleep or time.sleep
        self._now_fn = now_fn
        self.min_fetch_interval = float(min_fetch_interval)
        self._last_fetch = {}          # domain -> monotonic time
        self._lock = threading.RLock()

    # -- plumbing ---------------------------------------------------
    def _now(self):
        return _now(self._now_fn)

    def _path(self, name):
        return self.dir / f"{name}.json"

    def _load(self, name, default):
        path = self._path(name)
        if not path.exists():
            return copy.deepcopy(default)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return copy.deepcopy(default)

    def _save(self, name, value):
        path = self._path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _rows(self, name):
        rows = self._load(name, [])
        return rows if isinstance(rows, list) else []

    def _find(self, rows, row_id, label):
        for row in rows:
            if row.get("id") == row_id:
                return row
        raise OutreachError(f"{label} not found: {row_id}")

    def _secret(self, name):
        getter = getattr(self.sidecar, "get_secret", None) \
            if self.sidecar is not None else None
        if getter is None:
            return None
        try:
            return getter(name) or None
        except Exception:
            return None

    def _http_get(self, url, data=None, headers=None, timeout=20):
        """Injectable HTTP. Returns (status, text)."""
        hdrs = {"User-Agent": "LocalBotz-Outreach/1.0 "
                              "(+https://localbotz.io)"}
        hdrs.update(headers or {})
        if self._http is not None:
            result = self._http(url, data=data, headers=hdrs)
            if isinstance(result, dict):
                body = result.get("body", result.get("text", ""))
                if isinstance(body, (dict, list)):
                    body = json.dumps(body)
                return int(result.get("status", 200)), str(body or "")
            if isinstance(result, tuple):
                return int(result[0]), str(result[1] or "")
            return 200, str(result or "")
        request = urllib.request.Request(
            url, data=data.encode() if isinstance(data, str) else data,
            headers=hdrs)
        try:
            with urllib.request.urlopen(request,
                                        timeout=timeout) as resp:
                raw = resp.read(2_000_000)
                return resp.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(200_000).decode(
                "utf-8", "replace")

    def _chat(self, messages):
        if self._chat_fn is not None:
            result = self._chat_fn(messages)
            if isinstance(result, dict):
                return str(result.get("text") or "").strip()
            return str(result or "").strip()
        if self.sidecar is not None:
            try:
                import hub_client
            except ImportError:  # pragma: no cover - package import
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(self.sidecar, "hub-cheap",
                                          messages)
            return str(result.get("text") or "").strip()
        raise OutreachError("No model is connected yet.")

    # -- settings -----------------------------------------------------
    def get_settings(self) -> dict:
        stored = self._load("settings", {})
        settings = dict(_SETTINGS_DEFAULTS)
        for key in _SETTINGS_DEFAULTS:
            if key in stored:
                settings[key] = stored[key]
        out = {k: v for k, v in settings.items()
               if k not in ("inbound_token_hash",
                            "unsubscribe_secret")}
        out["inbound_configured"] = bool(settings["inbound_token_hash"])
        out["verifier_key_set"] = bool(
            self._secret("outreach-verifier-api-key"))
        out["paid_sources"] = PAID_SOURCES
        return out

    def _raw_settings(self):
        stored = self._load("settings", {})
        settings = dict(_SETTINGS_DEFAULTS)
        for key in _SETTINGS_DEFAULTS:
            if key in stored:
                settings[key] = stored[key]
        return settings

    def update_settings(self, data=None, **kwargs) -> dict:
        payload = dict(data or {})
        payload.update(kwargs)
        with self._lock:
            settings = self._raw_settings()
            for key, value in payload.items():
                if key not in _SETTINGS_DEFAULTS or key in (
                        "inbound_token_hash", "unsubscribe_secret"):
                    continue
                if key in ("daily_limit", "autopilot_max_per_day"):
                    try:
                        value = int(value)
                    except (TypeError, ValueError):
                        raise OutreachError(f"{key} must be a number.")
                    value = max(0, min(value, 500))
                elif key in ("autopilot", "paused"):
                    value = bool(value)
                elif key in ("office_start", "office_end"):
                    value = _clean(value, 5)
                    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d",
                                        value):
                        raise OutreachError(
                            "Office hours must look like 09:00.")
                elif key == "weekdays":
                    value = sorted({int(d) for d in (value or [])
                                    if str(d).isdigit()
                                    and 0 <= int(d) <= 6})
                elif key == "verifier_provider":
                    value = _clean(value, 20).lower()
                    if value not in ("none", "reoon", "zerobounce"):
                        raise OutreachError(
                            "Verifier must be none, reoon or "
                            "zerobounce.")
                elif key == "banned_phrases_extra":
                    value = [_clean(v, 80).lower()
                             for v in (value or []) if _clean(v, 80)]
                else:
                    value = _clean(value, 500)
                settings[key] = value
            self._save("settings", settings)
        return self.get_settings()

    def set_paused(self, paused=True) -> dict:
        """The sending kill switch."""
        return self.update_settings({"paused": bool(paused)})

    # -- companies & people ------------------------------------------
    def list_companies(self, q="", status="", category="") -> list:
        rows = self._rows("companies")
        needle = _clean(q, 120).lower()
        out = []
        people = self._rows("people")
        for row in rows:
            if status and row.get("status") != status:
                continue
            if category and row.get("category") != category:
                continue
            if needle and needle not in (
                    f"{row.get('name','')} {row.get('city','')} "
                    f"{row.get('domain','')}").lower():
                continue
            item = copy.deepcopy(row)
            item["people_count"] = sum(
                1 for p in people if p.get("company_id") == row["id"])
            out.append(item)
        return out

    def get_company(self, company_id) -> dict:
        company = copy.deepcopy(self._find(
            self._rows("companies"), company_id, "Company"))
        company["people"] = [p for p in self._rows("people")
                             if p.get("company_id") == company_id]
        return company

    @staticmethod
    def _dedupe_key(company):
        domain = domain_of(company.get("domain")
                           or company.get("website"))
        if domain:
            return f"domain:{domain}"
        return ("name:" + _clean(company.get("name"), 160).lower()
                + "|" + _clean(company.get("city"), 80).lower())

    def add_companies(self, candidates, source="manual") -> dict:
        """Insert companies, skipping duplicates (domain, else
        name+city). Returns {added, duplicates, companies}."""
        added, duplicates = [], 0
        with self._lock:
            companies = self._rows("companies")
            people = self._rows("people")
            seen = {self._dedupe_key(c) for c in companies}
            now = _iso(self._now())
            for candidate in candidates or []:
                if not isinstance(candidate, dict):
                    continue
                name = _clean(candidate.get("name"), 160)
                if not name:
                    continue
                company = {
                    "id": _new_id("co"), "name": name,
                    "category": _clean(candidate.get("category"), 80),
                    "city": _clean(candidate.get("city"), 80),
                    "address": _clean(candidate.get("address"), 240),
                    "phone": _clean(candidate.get("phone"), 60),
                    "website": _clean(candidate.get("website"), 300),
                    "domain": domain_of(candidate.get("domain")
                                        or candidate.get("website")),
                    "source": _clean(candidate.get("source")
                                     or source, 40),
                    "source_ref": _clean(
                        candidate.get("source_ref"), 200),
                    "signals": candidate.get("signals") or [],
                    "status": "new",
                    "notes": _clean(candidate.get("notes"), 1000),
                    "created_at": now, "updated_at": now,
                }
                key = self._dedupe_key(company)
                if key in seen:
                    duplicates += 1
                    continue
                seen.add(key)
                companies.append(company)
                added.append(company)
                osm_email = _clean(candidate.get("_osm_email")
                                   or candidate.get("email"),
                                   200).lower()
                if osm_email and _EMAIL_RE.match(osm_email):
                    people.append(self._person_row(
                        company["id"], "", "Published contact",
                        osm_email, "unknown",
                        candidate.get("source") or source, ""))
            self._save("companies", companies)
            self._save("people", people)
        return {"added": len(added), "duplicates": duplicates,
                "companies": added}

    def update_company(self, company_id, data) -> dict:
        with self._lock:
            companies = self._rows("companies")
            company = self._find(companies, company_id, "Company")
            for key in ("name", "category", "city", "address",
                        "phone", "website", "notes", "status"):
                if key in (data or {}):
                    company[key] = _clean(data[key], 1000)
            company["domain"] = domain_of(
                company.get("website") or company.get("domain"))
            company["updated_at"] = _iso(self._now())
            self._save("companies", companies)
            return copy.deepcopy(company)

    def delete_company(self, company_id) -> dict:
        with self._lock:
            companies = self._rows("companies")
            self._find(companies, company_id, "Company")
            self._save("companies", [c for c in companies
                                     if c["id"] != company_id])
            self._save("people", [p for p in self._rows("people")
                                  if p.get("company_id")
                                  != company_id])
        return {"ok": True}

    def _person_row(self, company_id, name, role, email, status,
                    source, source_url, pattern=""):
        now = _iso(self._now())
        return {
            "id": _new_id("person"), "company_id": company_id,
            "name": _clean(name, 120), "role": _clean(role, 120),
            "email": _clean(email, 200).lower(),
            "email_status": status if status in EMAIL_STATUSES
            else "unknown",
            "email_source": _clean(source, 60),
            "source_url": _clean(source_url, 400),
            "pattern": pattern or (
                pattern_of(email, name) if email and name else ""),
            "opted_out": False,
            "created_at": now, "updated_at": now,
        }

    def list_people(self, company_id="", email_status="") -> list:
        companies = {c["id"]: c for c in self._rows("companies")}
        out = []
        for person in self._rows("people"):
            if company_id and person.get("company_id") != company_id:
                continue
            if email_status and person.get(
                    "email_status") != email_status:
                continue
            item = copy.deepcopy(person)
            company = companies.get(person.get("company_id")) or {}
            item["company_name"] = company.get("name", "")
            out.append(item)
        return out

    def add_person(self, data) -> dict:
        data = data or {}
        company = self.get_company(_clean(data.get("company_id"), 60))
        email = _clean(data.get("email"), 200).lower()
        status = _clean(data.get("email_status"), 20).lower() \
            or "unknown"
        if status == "verified" and not data.get("confirmed"):
            # Verified is earned (published / verifier / reply /
            # explicit user confirmation), never just typed in.
            status = "unknown"
        with self._lock:
            people = self._rows("people")
            person = self._person_row(
                company["id"], data.get("name"), data.get("role"),
                email, status, data.get("source") or "manual",
                data.get("source_url"))
            people.append(person)
            self._save("people", people)
            return copy.deepcopy(person)

    def update_person(self, person_id, data) -> dict:
        with self._lock:
            people = self._rows("people")
            person = self._find(people, person_id, "Person")
            for key in ("name", "role", "email", "source_url"):
                if key in (data or {}):
                    person[key] = _clean(data[key], 400)
                    if key == "email":
                        person["email"] = person["email"].lower()
            if (data or {}).get("confirmed") and person.get("email"):
                person["email_status"] = "verified"
                person["email_source"] = "user-confirmed"
            person["updated_at"] = _iso(self._now())
            self._save("people", people)
            return copy.deepcopy(person)

    def delete_person(self, person_id) -> dict:
        with self._lock:
            people = self._rows("people")
            self._find(people, person_id, "Person")
            self._save("people", [p for p in people
                                  if p["id"] != person_id])
        return {"ok": True}

    # -- discovery -----------------------------------------------------
    def discover_osm(self, category, city, limit=50) -> dict:
        query = build_overpass_query(category, city, limit)
        status, text = self._http_get(
            "https://overpass-api.de/api/interpreter",
            data="data=" + urllib.parse.quote(query),
            headers={"Content-Type":
                     "application/x-www-form-urlencoded"})
        if status != 200:
            raise OutreachError(
                f"OpenStreetMap search failed (HTTP {status}). "
                "Try again in a minute.")
        try:
            payload = json.loads(text)
        except ValueError:
            raise OutreachError(
                "OpenStreetMap returned an unreadable answer.")
        found = parse_overpass(payload, category, city)
        result = self.add_companies(found, source="openstreetmap")
        result["found"] = len(found)
        result["cost"] = 0
        result["source"] = "OpenStreetMap (free)"
        return result

    def import_csv(self, text) -> dict:
        """Manual CSV import: company,name,category,city,website,
        phone,email,person,role (flexible headers)."""
        reader = csv.DictReader(io.StringIO(str(text or "")))
        if not reader.fieldnames:
            raise OutreachError("That CSV has no header row.")
        headers = {(_clean(h, 60).lower()): h
                   for h in reader.fieldnames if h}

        def pick(row, *names):
            for name in names:
                if name in headers:
                    return _clean(row.get(headers[name]), 400)
            return ""

        candidates, contacts = [], []
        for row in reader:
            name = pick(row, "company", "company name", "business",
                        "name")
            if not name:
                continue
            candidates.append({
                "name": name,
                "category": pick(row, "category", "industry", "type"),
                "city": pick(row, "city", "town", "location"),
                "address": pick(row, "address"),
                "phone": pick(row, "phone", "telephone"),
                "website": pick(row, "website", "url", "web"),
                "email": pick(row, "email", "company email"),
                "source": "csv-import",
            })
            person = pick(row, "person", "contact", "contact name",
                          "decision maker")
            person_email = pick(row, "person email", "contact email")
            if person:
                contacts.append((name, person,
                                 pick(row, "role", "title"),
                                 person_email))
        result = self.add_companies(candidates, source="csv-import")
        by_name = {c["name"].lower(): c
                   for c in self._rows("companies")}
        people_added = 0
        for company_name, person, role, email in contacts:
            company = by_name.get(company_name.lower())
            if not company:
                continue
            self.add_person({
                "company_id": company["id"], "name": person,
                "role": role, "email": email, "source": "csv-import"})
            people_added += 1
        result["people_added"] = people_added
        result["found"] = len(candidates)
        return result

    def paid_source_quote(self, provider, count) -> dict:
        provider = _clean(provider, 40).lower()
        info = PAID_SOURCES.get(provider)
        if not info:
            raise OutreachError(
                "Unknown paid source. Choose one of: "
                + ", ".join(sorted(PAID_SOURCES)))
        try:
            count = max(1, min(int(count), 5000))
        except (TypeError, ValueError):
            raise OutreachError("How many records?")
        return {
            "provider": provider, "label": info["label"],
            "count": count,
            "estimated_cost": round(
                count * info["cost_per_record"], 2),
            "currency": info["currency"],
            "note": ("Estimate only — your provider account is "
                     "charged by the provider, never by LocalBotz. "
                     "Confirm before running."),
            "requires_confirmation": True,
        }

    def paid_source_run(self, provider, category, city, count,
                        confirmed=False) -> dict:
        quote = self.paid_source_quote(provider, count)
        if not confirmed:
            raise OutreachError(
                f"Confirm the estimated cost first: "
                f"{quote['currency']} {quote['estimated_cost']} for "
                f"{quote['count']} records from {quote['label']}.")
        if not self._secret(f"outreach-{provider}-api-key"):
            raise OutreachError(
                f"No {quote['label']} API key is saved yet. Add it "
                f"in Set up (secret outreach-{provider}-api-key) "
                "— nothing was charged.")
        raise OutreachError(
            f"The {quote['label']} adapter is a placeholder in this "
            "version — export a CSV from the provider and import it "
            "here instead. Nothing was charged.")

    # -- website signals & decision makers -----------------------------
    def _rate_limit(self, domain):
        last = self._last_fetch.get(domain, 0.0)
        wait = self.min_fetch_interval - (time.monotonic() - last)
        if wait > 0:
            self._sleep(wait)
        self._last_fetch[domain] = time.monotonic()

    def _robots_allows(self, base_url, path="/") -> bool:
        """Respect robots.txt for * and LocalBotz agents."""
        robots_url = urllib.parse.urljoin(base_url, "/robots.txt")
        try:
            status, text = self._http_get(robots_url, timeout=10)
        except Exception:
            return True
        if status != 200:
            return True
        applies, disallowed = False, []
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                applies = value in ("*", "localbotz",
                                    "localbotz-outreach")
            elif key == "disallow" and applies and value:
                disallowed.append(value)
        return not any(path.startswith(rule) for rule in disallowed)

    def fetch_company_pages(self, company) -> list:
        """Homepage + about/team/contact/careers (same domain,
        robots-respecting, rate-limited). Returns [{url, html,
        text}]."""
        website = _clean(company.get("website"), 300)
        if not website:
            raise OutreachError(
                "This company has no website saved yet.")
        if "://" not in website:
            website = "https://" + website
        domain = domain_of(website)
        if not self._robots_allows(website, "/"):
            raise OutreachError(
                "The site's robots.txt asks automated tools not to "
                "read it, so LocalBotz will not. Add what you know "
                "manually instead.")
        pages, seen = [], set()
        candidates = [website]
        for suffix in ("/about", "/about-us", "/team", "/contact",
                       "/careers", "/jobs"):
            candidates.append(urllib.parse.urljoin(website, suffix))
        for url in candidates:
            if len(pages) >= 5 or url in seen:
                continue
            seen.add(url)
            path = urllib.parse.urlparse(url).path or "/"
            if pages and not self._robots_allows(website, path):
                continue
            self._rate_limit(domain)
            try:
                status, text = self._http_get(url, timeout=15)
            except Exception:
                continue
            if status != 200 or not text:
                continue
            if domain_of(url) != domain:
                continue
            pages.append({"url": url, "html": text[:500_000],
                          "text": _strip_html(text)})
            if len(pages) == 1:
                # Follow same-domain about/team/contact links only.
                for href in re.findall(
                        r'href=["\']([^"\']+)["\']', text, re.I):
                    joined = urllib.parse.urljoin(url, href)
                    low = joined.lower()
                    if domain_of(joined) == domain and any(
                            word in low for word in (
                                "about", "team", "contact",
                                "career", "jobs", "people")):
                        if joined not in candidates:
                            candidates.append(joined)
        if not pages:
            raise OutreachError(
                "Could not read the company website (it may be "
                "down or blocking automated reads).")
        return pages

    @staticmethod
    def detect_signals(pages, website="") -> list:
        """Buying-signal suggestions from the company's own pages.
        No model cost. Each signal needs user confirmation."""
        html_all = "\n".join(p.get("html", "") for p in pages)
        text_all = " ".join(p.get("text", "") for p in pages)
        low = text_all.lower()
        first_url = pages[0]["url"] if pages else website
        signals = []

        def add(kind, label, evidence, url=""):
            signals.append({
                "type": kind, "label": label,
                "evidence": _clean(evidence, 240),
                "source_url": url or first_url,
                "confirmed": None})

        booking_words = ("book online", "book now", "book an "
                         "appointment", "schedule online",
                         "online booking", "reserve online",
                         "book a table", "calendly", "booksy",
                         "fresha", "treatwell", "opentable")
        if not any(word in low or word in html_all.lower()
                   for word in booking_words):
            add("no_online_booking",
                "No online booking found on the website",
                "No booking link or booking words on the pages read")
        hiring = re.search(
            r"(we'?re hiring|now hiring|join our team|vacanc|"
            r"careers|job opening|work with us)", low)
        if hiring:
            add("hiring", "Looks like they are hiring",
                f"\"{hiring.group(0)}\" on the website")
        if re.search(r"(fbq\(|connect\.facebook\.net|gtag\(|"
                     r"googletagmanager|googleadservices)",
                     html_all, re.I):
            add("ads_pixel",
                "Ad tracking pixel on site (may be running ads)",
                "Meta/Google ad tag found in the page code")
        outdated = []
        if pages and "viewport" not in pages[0]["html"].lower():
            outdated.append("no mobile viewport")
        years = [int(y) for y in re.findall(
            r"(?:©|copyright)\s*(?:\d{4}\s*[-–]\s*)?(\d{4})",
            text_all, re.I)]
        current_year = datetime.now(timezone.utc).year
        if years and max(years) <= current_year - 3:
            outdated.append(f"copyright {max(years)}")
        if website and website.lower().startswith("http://"):
            outdated.append("no HTTPS")
        if outdated:
            add("outdated_site", "Website looks outdated",
                ", ".join(outdated))
        if not re.search(r"(instagram\.com|facebook\.com|"
                         r"linkedin\.com)", html_all, re.I):
            add("no_social_links", "No social media links on site",
                "No Instagram/Facebook/LinkedIn link found")
        return signals

    def research_company(self, company_id) -> dict:
        """Read the website once: signals + decision makers +
        published emails. Suggestions only — user confirms."""
        company = self.get_company(company_id)
        pages = self.fetch_company_pages(company)
        signals = self.detect_signals(pages, company.get("website"))
        makers = self.extract_decision_makers(pages, company)
        published = []
        for page in pages:
            for email in _EMAIL_FIND_RE.findall(page["html"]):
                email = email.lower().rstrip(".")
                if _EMAIL_RE.match(email) and email not in published:
                    published.append(email)
        with self._lock:
            companies = self._rows("companies")
            row = self._find(companies, company_id, "Company")
            previous = {s.get("type"): s.get("confirmed")
                        for s in row.get("signals") or []}
            for signal in signals:
                if signal["type"] in previous:
                    signal["confirmed"] = previous[signal["type"]]
            row["signals"] = signals
            row["status"] = "researching" if row.get(
                "status") == "new" else row.get("status")
            row["updated_at"] = _iso(self._now())
            self._save("companies", companies)
            people = self._rows("people")
            existing = {(p.get("name", "").lower(),
                         p.get("email", ""))
                        for p in people
                        if p.get("company_id") == company_id}
            added_people = []
            for maker in makers[:2]:
                key = (maker["name"].lower(), maker.get("email", ""))
                if key in existing:
                    continue
                status = "verified" if maker.get(
                    "email") in published else "unknown"
                person = self._person_row(
                    company_id, maker["name"], maker["role"],
                    maker.get("email", ""), status,
                    "company-website" if status == "verified"
                    else "website-name",
                    maker.get("source_url", ""))
                people.append(person)
                added_people.append(person)
            # Published generic emails become a contact too.
            for email in published[:3]:
                if any(p.get("email") == email for p in people
                       if p.get("company_id") == company_id):
                    continue
                person = self._person_row(
                    company_id, "", "Published contact", email,
                    "verified", "company-website", pages[0]["url"])
                people.append(person)
                added_people.append(person)
            self._save("people", people)
        return {"company": self.get_company(company_id),
                "signals": signals, "decision_makers": makers[:2],
                "published_emails": published,
                "people_added": added_people,
                "pages_read": [p["url"] for p in pages]}

    @staticmethod
    def extract_decision_makers(pages, company=None) -> list:
        """Owner/manager names from the company's own pages.
        Max 2, each with its source URL."""
        found, seen = [], set()
        domain = domain_of((company or {}).get("website")
                           or (company or {}).get("domain"))
        role_alt = "|".join(re.escape(r) for r in ROLE_WORDS)
        patterns = (
            re.compile(rf"\b(?:{role_alt})\b\s*[:\-–—]\s*{_NAME_RE}",
                       re.I),
            re.compile(rf"{_NAME_RE}\s*[,(\-–—]\s*(?:the\s+)?"
                       rf"(?:{role_alt})\b", re.I),
            re.compile(rf"\b(?:founded|run|owned|led) by\s+"
                       rf"{_NAME_RE}", re.I),
            re.compile(rf"\bmeet\s+{_NAME_RE}\b[^.]{{0,60}}"
                       rf"\b(?:{role_alt})\b", re.I),
        )
        stop = {"contact us", "about us", "our team", "read more",
                "book now", "opening hours", "privacy policy"}
        for page in pages:
            text = page.get("text", "")
            emails = [e.lower().rstrip(".")
                      for e in _EMAIL_FIND_RE.findall(
                          page.get("html", ""))]
            for pattern in patterns:
                for match in pattern.finditer(text):
                    name = _clean(match.group(1), 80)
                    if (not name or name.lower() in stop
                            or name.lower() in seen):
                        continue
                    role_match = re.search(
                        rf"\b({role_alt})\b", match.group(0), re.I)
                    role = (role_match.group(1).title()
                            if role_match else "Owner / Manager")
                    email = ""
                    for candidate in emails:
                        if pattern_of(candidate, name) != "unknown":
                            email = candidate
                            break
                    seen.add(name.lower())
                    found.append({
                        "name": name, "role": role, "email": email,
                        "source_url": page["url"],
                        "domain": domain})
                    if len(found) >= 2:
                        return found
        return found

    def confirm_signal(self, company_id, signal_type,
                       confirmed=True) -> dict:
        with self._lock:
            companies = self._rows("companies")
            company = self._find(companies, company_id, "Company")
            hit = False
            for signal in company.get("signals") or []:
                if signal.get("type") == signal_type:
                    signal["confirmed"] = bool(confirmed)
                    hit = True
            if not hit:
                raise OutreachError(
                    f"Signal not found: {signal_type}")
            company["updated_at"] = _iso(self._now())
            self._save("companies", companies)
            return copy.deepcopy(company)

    # -- email checking --------------------------------------------------
    def company_pattern(self, company_id) -> str:
        """The address pattern this company already uses, learned
        from known name+email pairs."""
        for person in self._rows("people"):
            if person.get("company_id") != company_id:
                continue
            pattern = pattern_of(person.get("email"),
                                 person.get("name"))
            if pattern != "unknown":
                return pattern
        return ""

    def suggest_email(self, person_id) -> dict:
        """Best-guess address from the company pattern. A guess is
        never sendable until verified."""
        with self._lock:
            people = self._rows("people")
            person = self._find(people, person_id, "Person")
            company = self.get_company(person["company_id"])
            domain = company.get("domain") or domain_of(
                company.get("website"))
            if not person.get("name") or not domain:
                raise OutreachError(
                    "Need the person's name and the company domain "
                    "to suggest an address.")
            pattern = self.company_pattern(company["id"]) \
                or "first.last"
            email = email_for_pattern(person["name"], domain, pattern)
            alternatives = [
                email_for_pattern(person["name"], domain, p)
                for p in PATTERN_RANK if p != pattern]
            if not person.get("email"):
                person["email"] = email
                person["email_status"] = "guess"
                person["email_source"] = f"pattern:{pattern}"
                person["pattern"] = pattern
                person["updated_at"] = _iso(self._now())
                self._save("people", people)
            return {"person": copy.deepcopy(person),
                    "suggested": email, "pattern": pattern,
                    "alternatives": [a for a in alternatives if a],
                    "note": ("A guess from the company pattern — "
                             "verify before sending.")}

    def verify_email(self, email, person_id="") -> dict:
        """Syntax + MX + role/disposable checks, plus the optional
        verifier API (user's own key). Updates the person when
        person_id is given."""
        email = _clean(email, 200).lower()
        result = {"email": email, "status": "invalid",
                  "checks": {}, "deliverable": False}
        if not _EMAIL_RE.match(email):
            result["checks"]["syntax"] = "failed"
            result["reason"] = "That is not a valid email address."
            return self._apply_verification(person_id, result)
        result["checks"]["syntax"] = "ok"
        local, _, domain = email.partition("@")
        mx_ok = bool(self._mx_lookup(domain))
        result["checks"]["mx"] = "ok" if mx_ok else "no MX record"
        if not mx_ok:
            result["reason"] = ("The domain has no mail server "
                                "(no MX record).")
            return self._apply_verification(person_id, result)
        settings = self._raw_settings()
        provider = settings.get("verifier_provider", "none")
        key = self._secret("outreach-verifier-api-key")
        if provider in ("reoon", "zerobounce") and key:
            verdict = self._verifier_api(provider, email, key)
            result["checks"]["verifier"] = verdict
            result["status"] = verdict
            result["deliverable"] = verdict == "verified"
            result["reason"] = {
                "verified": f"{provider} says deliverable.",
                "risky": f"{provider} flags this address as risky.",
                "invalid": f"{provider} says undeliverable.",
            }.get(verdict, "")
            return self._apply_verification(person_id, result)
        if local in ROLE_LOCALPARTS:
            result["status"] = "risky"
            result["reason"] = ("Role address (info@, sales@…) — "
                                "often filtered; prefer a named "
                                "person.")
        elif domain in DISPOSABLE_DOMAINS:
            result["status"] = "risky"
            result["reason"] = "Disposable email domain."
        else:
            # Syntax + MX alone cannot prove a mailbox exists.
            person = None
            if person_id:
                person = next((p for p in self._rows("people")
                               if p["id"] == person_id), None)
            if person and person.get("email_status") == "verified":
                result["status"] = "verified"
                result["deliverable"] = True
                result["reason"] = (
                    "Already verified ("
                    + (person.get("email_source") or "known") + ").")
            else:
                result["status"] = "guess" if person and str(
                    person.get("email_source", "")).startswith(
                        "pattern:") else "risky"
                result["reason"] = (
                    "Domain accepts mail, but the mailbox is not "
                    "proven. Use a verifier API or confirm it "
                    "yourself before sending.")
        return self._apply_verification(person_id, result)

    def _verifier_api(self, provider, email, key) -> str:
        try:
            if provider == "reoon":
                url = ("https://emailverifier.reoon.com/api/v1/"
                       "verify?email="
                       + urllib.parse.quote(email)
                       + "&key=" + urllib.parse.quote(key)
                       + "&mode=quick")
                status, text = self._http_get(url, timeout=20)
                data = json.loads(text) if status == 200 else {}
                verdict = str(data.get("status") or "").lower()
                if verdict in ("safe", "valid"):
                    return "verified"
                if verdict in ("invalid", "disabled", "disposable"):
                    return "invalid"
                return "risky"
            url = ("https://api.zerobounce.net/v2/validate?api_key="
                   + urllib.parse.quote(key) + "&email="
                   + urllib.parse.quote(email))
            status, text = self._http_get(url, timeout=20)
            data = json.loads(text) if status == 200 else {}
            verdict = str(data.get("status") or "").lower()
            if verdict == "valid":
                return "verified"
            if verdict in ("invalid", "spamtrap", "abuse",
                           "do_not_mail"):
                return "invalid"
            return "risky"
        except Exception:
            return "risky"

    def _apply_verification(self, person_id, result):
        if person_id:
            with self._lock:
                people = self._rows("people")
                person = self._find(people, person_id, "Person")
                if person.get("email") == result["email"]:
                    # Never downgrade a proven address on a
                    # syntax/MX-only recheck.
                    if not (person.get("email_status") == "verified"
                            and result["status"] in ("risky",
                                                     "guess")):
                        person["email_status"] = result["status"]
                    person["updated_at"] = _iso(self._now())
                    self._save("people", people)
                result["person"] = copy.deepcopy(person)
        return result

    # -- suppression / opt-out ------------------------------------------
    def list_suppression(self) -> list:
        return copy.deepcopy(self._rows("suppression"))

    def suppress(self, email="", domain="", reason="opt-out") -> dict:
        email = _clean(email, 200).lower()
        domain = domain_of(domain or email)
        if not email and not domain:
            raise OutreachError("Give an email or a domain.")
        with self._lock:
            rows = self._rows("suppression")
            entry = {"id": _new_id("sup"), "email": email,
                     "domain": domain if not email else "",
                     "reason": _clean(reason, 200),
                     "created_at": _iso(self._now())}
            if not any(r.get("email") == email and email
                       or (not email
                           and r.get("domain") == domain)
                       for r in rows):
                rows.append(entry)
                self._save("suppression", rows)
            if email:
                people = self._rows("people")
                for person in people:
                    if person.get("email") == email:
                        person["opted_out"] = True
                self._save("people", people)
                companies = self._rows("companies")
                hit = {p.get("company_id") for p in people
                       if p.get("email") == email}
                for company in companies:
                    if company["id"] in hit:
                        company["status"] = "opted_out"
                self._save("companies", companies)
            return entry

    def unsuppress(self, suppression_id) -> dict:
        with self._lock:
            rows = self._rows("suppression")
            self._find(rows, suppression_id, "Suppression entry")
            self._save("suppression",
                       [r for r in rows if r["id"] != suppression_id])
        return {"ok": True}

    def is_suppressed(self, email) -> bool:
        email = _clean(email, 200).lower()
        domain = domain_of(email)
        for row in self._rows("suppression"):
            if row.get("email") and row["email"] == email:
                return True
            if row.get("domain") and row["domain"] == domain:
                return True
        person = next((p for p in self._rows("people")
                       if p.get("email") == email), None)
        return bool(person and person.get("opted_out"))

    def unsubscribe_token(self, email) -> str:
        settings = self._raw_settings()
        secret = settings.get("unsubscribe_secret")
        if not secret:
            secret = secrets.token_hex(24)
            settings["unsubscribe_secret"] = secret
            with self._lock:
                self._save("settings", settings)
        return hmac.new(secret.encode(),
                        _clean(email, 200).lower().encode(),
                        hashlib.sha256).hexdigest()[:32]

    def handle_unsubscribe(self, email, token) -> dict:
        expected = self.unsubscribe_token(email)
        if not hmac.compare_digest(expected, str(token or "")):
            raise OutreachError("That unsubscribe link is not valid.")
        self.suppress(email=email, reason="unsubscribe-link")
        return {"ok": True,
                "message": "You have been unsubscribed. "
                           "We will not contact you again."}

    # -- sequences & drafts ----------------------------------------------
    def list_sequences(self) -> list:
        rows = self._rows("sequences")
        if not rows:
            rows = [self._default_sequence()]
            with self._lock:
                self._save("sequences", rows)
        return copy.deepcopy(rows)

    @staticmethod
    def _default_sequence():
        return {
            "id": "seq_default", "name": "Friendly intro (3 steps)",
            "steps": [
                {"delay_days": 0,
                 "subject": "Quick idea for {{company}}",
                 "body": ("Hi {{first_name}},\n\n"
                          "I noticed {{signal}} at {{company}}. "
                          "We help businesses like yours with "
                          "{{offer}}.\n\n"
                          "Open to a short call this week to see "
                          "if it fits?\n\nBest regards")},
                {"delay_days": 3,
                 "subject": "Re: Quick idea for {{company}}",
                 "body": ("Hi {{first_name}},\n\n"
                          "Just floating this back up — happy to "
                          "share a short example of what we did "
                          "for a similar business.\n\n"
                          "Worth a look?\n\nBest regards")},
                {"delay_days": 7,
                 "subject": "Should I close the loop?",
                 "body": ("Hi {{first_name}},\n\n"
                          "If {{offer}} is not a priority right "
                          "now, no problem at all — just let me "
                          "know and I will close the loop.\n\n"
                          "Best regards")},
            ]}

    def save_sequence(self, data) -> dict:
        data = data or {}
        steps = []
        for step in data.get("steps") or []:
            if not isinstance(step, dict):
                continue
            steps.append({
                "delay_days": max(0, min(
                    int(step.get("delay_days") or 0), 90)),
                "subject": _clean(step.get("subject"), 200),
                "body": str(step.get("body") or "")[:6000]})
        if not steps:
            raise OutreachError("A sequence needs at least one step.")
        with self._lock:
            rows = self.list_sequences()
            seq_id = _clean(data.get("id"), 60)
            existing = next((r for r in rows if r["id"] == seq_id),
                            None)
            record = {"id": seq_id or _new_id("seq"),
                      "name": _clean(data.get("name"), 120)
                      or "Sequence", "steps": steps}
            if existing:
                rows[rows.index(existing)] = record
            else:
                rows.append(record)
            self._save("sequences", rows)
            return copy.deepcopy(record)

    def _render(self, template, person, company, settings):
        first = (person.get("name") or "").split(" ")[0] or "there"
        confirmed = [s for s in company.get("signals") or []
                     if s.get("confirmed")]
        signal_text = (confirmed[0]["label"].lower()
                       if confirmed else "your website")
        values = {
            "first_name": first,
            "name": person.get("name") or first,
            "company": company.get("name") or "your business",
            "city": company.get("city") or "",
            "category": company.get("category") or "",
            "signal": signal_text,
            "offer": settings.get("offer") or "growing enquiries",
            "sender_name": settings.get("sender_name") or "",
            "sender_company": settings.get("sender_company") or "",
        }
        text = str(template or "")
        for key, value in values.items():
            text = text.replace("{{" + key + "}}", value)
            text = text.replace("{{ " + key + " }}", value)
        return text

    def draft_sequence(self, person_id, sequence_id="",
                       offer="", use_model=True) -> dict:
        """Personal sequence drafts into the Outbox. Drafts only —
        nothing sends without approval."""
        person = self._find(self._rows("people"), person_id,
                            "Person")
        company = self.get_company(person["company_id"])
        settings = self._raw_settings()
        if offer:
            settings = {**settings, "offer": _clean(offer, 300)}
        sequences = self.list_sequences()
        sequence = next((s for s in sequences
                         if s["id"] == sequence_id), sequences[0])
        steps = sequence["steps"]
        ai_used = False
        if use_model:
            try:
                steps = self._model_steps(person, company, settings,
                                          sequence) or steps
                ai_used = steps is not sequence["steps"]
            except Exception:
                steps = sequence["steps"]
        created = []
        base = self._now()
        with self._lock:
            messages = self._rows("messages")
            for index, step in enumerate(steps):
                when = base + timedelta(
                    days=int(step.get("delay_days") or 0))
                message = {
                    "id": _new_id("msg"),
                    "person_id": person["id"],
                    "company_id": company["id"],
                    "sequence_id": sequence["id"],
                    "step": index + 1,
                    "to": person.get("email", ""),
                    "subject": self._render(step.get("subject"),
                                            person, company,
                                            settings),
                    "body": self._render(step.get("body"), person,
                                         company, settings),
                    "status": "draft",
                    "scheduled_at": _iso(when),
                    "approved_at": "", "sent_at": "",
                    "checks": [], "error": "",
                    "created_at": _iso(base),
                    "updated_at": _iso(base),
                }
                message["checks"] = self.pre_send_check(message)
                messages.append(message)
                created.append(copy.deepcopy(message))
            self._save("messages", messages)
        return {"messages": created, "ai_used": ai_used,
                "note": ("Drafts are in the Outbox. Nothing sends "
                         "until you approve each one.")}

    def _model_steps(self, person, company, settings, sequence):
        confirmed = [s["label"] for s in company.get("signals") or []
                     if s.get("confirmed")]
        prompt = (
            "Write a short, honest B2B outreach email sequence "
            f"({len(sequence['steps'])} steps) as strict JSON: "
            '{"steps":[{"delay_days":0,"subject":"...","body":'
            '"..."}]}. No hype, no false claims, no pressure. '
            "Use merge tags {{first_name}}, {{company}}, "
            "{{signal}}, {{offer}} where natural.\n"
            f"Recipient: {person.get('name')} "
            f"({person.get('role')}) at {company.get('name')}, "
            f"{company.get('category')} in {company.get('city')}.\n"
            f"Confirmed signals: {', '.join(confirmed) or 'none'}.\n"
            f"Offer: {settings.get('offer') or 'our service'}.\n"
            f"Sender: {settings.get('sender_name')} at "
            f"{settings.get('sender_company')}.")
        text = self._chat([
            {"role": "system", "content":
             "You write compliant, personal outreach emails. "
             "Reply with strict JSON only."},
            {"role": "user", "content": prompt}])
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return None
        data = json.loads(match.group(0))
        steps = []
        for index, step in enumerate(data.get("steps") or []):
            if not isinstance(step, dict):
                continue
            fallback = sequence["steps"][min(
                index, len(sequence["steps"]) - 1)]
            steps.append({
                "delay_days": int(step.get(
                    "delay_days", fallback["delay_days"]) or 0),
                "subject": _clean(step.get("subject"), 200)
                or fallback["subject"],
                "body": str(step.get("body") or "")[:6000]
                or fallback["body"]})
        return steps or None

    # -- pre-send checks & sending ----------------------------------------
    def sent_today(self, now=None) -> int:
        day = (now or self._now()).date()
        count = 0
        for message in self._rows("messages"):
            sent = _parse_dt(message.get("sent_at"))
            if sent and sent.date() == day:
                count += 1
        return count

    def _in_office_hours(self, settings, now) -> bool:
        if now.weekday() not in (settings.get("weekdays")
                                 or [0, 1, 2, 3, 4]):
            return False
        start = settings.get("office_start") or "09:00"
        end = settings.get("office_end") or "17:00"
        current = now.strftime("%H:%M")
        return start <= current < end

    def pre_send_check(self, message, now=None) -> list:
        """Guardrails. Any 'block' issue stops the send."""
        settings = self._raw_settings()
        now = now or self._now()
        issues = []

        def block(code, text):
            issues.append({"level": "block", "code": code,
                           "message": text})

        def warn(code, text):
            issues.append({"level": "warn", "code": code,
                           "message": text})

        subject = str(message.get("subject") or "")
        body = str(message.get("body") or "")
        to = _clean(message.get("to"), 200).lower()
        if "{{" in subject or "{{" in body or "}}" in body:
            block("merge_tags",
                  "Unresolved merge tags ({{...}}) are still in "
                  "the email.")
        banned = list(BANNED_PHRASES) + list(
            settings.get("banned_phrases_extra") or [])
        hit = [p for p in banned if p and p in
               (subject + " " + body).lower()]
        if hit:
            block("banned_phrase",
                  "Banned phrase(s): " + ", ".join(hit[:3]))
        links = re.findall(r"https?://([^\s/)]+)", body)
        if len(links) > 3:
            block("too_many_links",
                  f"{len(links)} links — keep outreach to at most "
                  "3 links.")
        short = [h for h in links
                 if domain_of(h) in SHORTENER_HOSTS]
        if short:
            block("shortened_link",
                  "Shortened links look like spam: "
                  + ", ".join(short[:2]))
        if len(subject) > 90:
            warn("subject_long", "Subject is over 90 characters.")
        if not subject.strip():
            block("no_subject", "The email has no subject.")
        words = len(body.split())
        if words > 250:
            block("too_long",
                  f"Body is {words} words — keep outreach under "
                  "250 words.")
        if words < 15:
            warn("too_short", "Body is very short.")
        if subject.isupper() and len(subject) > 8:
            warn("shouting", "Subject is ALL CAPS.")
        person = next((p for p in self._rows("people")
                       if p["id"] == message.get("person_id")), None)
        if not to or not _EMAIL_RE.match(to):
            block("bad_address", "Recipient address is missing or "
                                 "invalid.")
        elif person is not None and person.get(
                "email_status") != "verified":
            block("undeliverable",
                  f"Address is '{person.get('email_status')}' — "
                  "only verified addresses can be sent to.")
        if to and self.is_suppressed(to):
            block("suppressed",
                  "This address opted out / is on the suppression "
                  "list.")
        if settings.get("paused"):
            block("paused", "Sending is paused (kill switch on).")
        if self.sent_today(now) >= int(
                settings.get("daily_limit") or 0):
            block("daily_limit",
                  f"Daily limit reached "
                  f"({settings.get('daily_limit')} sends).")
        if not self._in_office_hours(settings, now):
            block("outside_hours",
                  "Outside the office-hours window "
                  f"({settings.get('office_start')}–"
                  f"{settings.get('office_end')}, weekdays "
                  f"{settings.get('weekdays')}).")
        if not settings.get("sender_address"):
            block("no_postal_address",
                  "Add your physical postal address in Set up — "
                  "outreach email must identify the sender.")
        if not settings.get("sender_name") or not settings.get(
                "sender_company"):
            warn("sender_identity",
                 "Sender name/company not set in Set up.")
        return issues

    @staticmethod
    def _blocked(issues):
        return [i for i in issues if i["level"] == "block"]

    def list_messages(self, status="") -> list:
        people = {p["id"]: p for p in self._rows("people")}
        companies = {c["id"]: c for c in self._rows("companies")}
        out = []
        for message in self._rows("messages"):
            if status and message.get("status") != status:
                continue
            item = copy.deepcopy(message)
            person = people.get(message.get("person_id")) or {}
            company = companies.get(message.get("company_id")) or {}
            item["person_name"] = person.get("name", "")
            item["company_name"] = company.get("name", "")
            item["email_status"] = person.get("email_status", "")
            out.append(item)
        out.sort(key=lambda m: m.get("scheduled_at") or "")
        return out

    def update_message(self, message_id, data) -> dict:
        with self._lock:
            messages = self._rows("messages")
            message = self._find(messages, message_id, "Message")
            if message.get("status") == "sent":
                raise OutreachError("That email was already sent.")
            for key in ("subject", "body", "scheduled_at"):
                if key in (data or {}):
                    message[key] = str(data[key] or "")[:6000]
            if message.get("status") in ("approved", "scheduled"):
                message["status"] = "draft"
                message["approved_at"] = ""
            message["checks"] = self.pre_send_check(message)
            message["updated_at"] = _iso(self._now())
            self._save("messages", messages)
            return copy.deepcopy(message)

    def approve_message(self, message_id, scheduled_at="") -> dict:
        with self._lock:
            messages = self._rows("messages")
            message = self._find(messages, message_id, "Message")
            if message.get("status") == "sent":
                raise OutreachError("That email was already sent.")
            message["status"] = "approved"
            message["approved_at"] = _iso(self._now())
            if scheduled_at:
                when = _parse_dt(scheduled_at)
                if not when:
                    raise OutreachError("Bad schedule time.")
                message["scheduled_at"] = _iso(when)
                message["status"] = "scheduled"
            message["checks"] = self.pre_send_check(message)
            message["updated_at"] = _iso(self._now())
            self._save("messages", messages)
            return copy.deepcopy(message)

    def cancel_message(self, message_id) -> dict:
        with self._lock:
            messages = self._rows("messages")
            message = self._find(messages, message_id, "Message")
            if message.get("status") != "sent":
                message["status"] = "cancelled"
            self._save("messages", messages)
            return copy.deepcopy(message)

    def _footer(self, settings, to) -> str:
        lines = ["", "—",
                 f"{settings.get('sender_name')} · "
                 f"{settings.get('sender_company')}",
                 settings.get("sender_address") or "",
                 settings.get("unsubscribe_text") or ""]
        base = _clean(settings.get("public_base_url"), 300)
        if base:
            token = self.unsubscribe_token(to)
            lines.append(
                f"Unsubscribe: {base.rstrip('/')}"
                f"/outreach/unsubscribe?email="
                f"{urllib.parse.quote(to)}&token={token}")
        return "\n".join(line for line in lines if line.strip())

    def _deliver(self, to, subject, body):
        if self._sender_fn is not None:
            self._sender_fn(to, subject, body)
            return
        office = getattr(self.sidecar, "office_store", None) \
            if self.sidecar is not None else None
        if not callable(office):
            raise OutreachError(
                "Email sending is not configured. Set up SMTP "
                "(Gmail / Microsoft 365 / your server) in Office "
                "Email settings first.")
        store = office()
        draft = store.create_draft(
            {"to": to, "subject": subject, "body": body})
        store.send_draft(draft["id"])

    def send_message(self, message_id, now=None) -> dict:
        """Send one approved message. Approval + every guardrail
        are re-checked at send time."""
        now = now or self._now()
        with self._lock:
            messages = self._rows("messages")
            message = self._find(messages, message_id, "Message")
            if message.get("status") not in ("approved",
                                             "scheduled"):
                raise OutreachError(
                    "Nothing sends without your approval — approve "
                    "this draft in the Outbox first.")
            issues = self.pre_send_check(message, now=now)
            message["checks"] = issues
            blocked = self._blocked(issues)
            if blocked:
                message["status"] = "blocked"
                message["error"] = blocked[0]["message"]
                self._save("messages", messages)
                raise OutreachError(
                    "Pre-send check blocked this email: "
                    + "; ".join(i["message"] for i in blocked))
            settings = self._raw_settings()
            body = (str(message.get("body") or "").rstrip()
                    + "\n" + self._footer(settings,
                                          message.get("to", "")))
            try:
                self._deliver(message["to"], message["subject"],
                              body)
            except Exception as exc:
                message["status"] = "failed"
                message["error"] = _clean(exc, 400)
                self._save("messages", messages)
                raise OutreachError(
                    f"Sending failed: {_clean(exc, 300)}")
            message["status"] = "sent"
            message["sent_at"] = _iso(now)
            message["error"] = ""
            self._save("messages", messages)
            companies = self._rows("companies")
            for company in companies:
                if company["id"] == message.get("company_id") \
                        and company.get("status") in (
                            "new", "researching", "ready"):
                    company["status"] = "contacted"
            self._save("companies", companies)
            return copy.deepcopy(message)

    def run_due(self, now=None) -> dict:
        """Send due approved/scheduled messages, and (only if the
        user opted in) autopilot-approve clean drafts up to its
        own cap. Guardrails apply either way."""
        now = now or self._now()
        settings = self._raw_settings()
        sent, blocked, errors = [], [], []
        if settings.get("autopilot") and not settings.get("paused"):
            cap = int(settings.get("autopilot_max_per_day") or 0)
            already = sum(
                1 for m in self._rows("messages")
                if m.get("autopilot")
                and (_parse_dt(m.get("sent_at")) or now).date()
                == now.date() and m.get("sent_at"))
            for message in self.list_messages(status="draft"):
                if already >= cap:
                    break
                when = _parse_dt(message.get("scheduled_at"))
                if when and when > now:
                    continue
                if self._blocked(self.pre_send_check(message,
                                                     now=now)):
                    continue
                with self._lock:
                    messages = self._rows("messages")
                    row = self._find(messages, message["id"],
                                     "Message")
                    row["status"] = "approved"
                    row["approved_at"] = _iso(now)
                    row["autopilot"] = True
                    self._save("messages", messages)
                already += 1
        for message in self.list_messages():
            if message.get("status") not in ("approved",
                                             "scheduled"):
                continue
            when = _parse_dt(message.get("scheduled_at"))
            if when and when > now:
                continue
            try:
                sent.append(self.send_message(message["id"],
                                              now=now))
            except OutreachError as exc:
                if "blocked" in str(exc) or "check" in str(exc):
                    blocked.append({"id": message["id"],
                                    "error": str(exc)})
                else:
                    errors.append({"id": message["id"],
                                   "error": str(exc)})
        return {"sent": len(sent), "blocked": blocked,
                "errors": errors,
                "sent_today": self.sent_today(now),
                "daily_limit": settings.get("daily_limit"),
                "paused": bool(settings.get("paused"))}

    # -- replies ------------------------------------------------------------
    def add_reply(self, data) -> dict:
        data = data or {}
        from_email = _clean(data.get("from_email")
                            or data.get("from"), 200).lower()
        match = _EMAIL_FIND_RE.search(from_email)
        if match:
            from_email = match.group(0).lower()
        body = str(data.get("body") or data.get("snippet")
                   or "")[:8000]
        classification = classify_reply(
            f"{data.get('subject','')}\n{body}")
        person = next((p for p in self._rows("people")
                       if p.get("email") == from_email), None)
        reply = {
            "id": _new_id("reply"),
            "person_id": person["id"] if person else "",
            "company_id": person.get("company_id") if person else "",
            "from_email": from_email,
            "subject": _clean(data.get("subject"), 240),
            "body": body, "classification": classification,
            "status": "new", "draft_answer": "",
            "received_at": _clean(data.get("received_at"), 40)
            or _iso(self._now()),
            "created_at": _iso(self._now()),
        }
        with self._lock:
            replies = self._rows("replies")
            replies.append(reply)
            self._save("replies", replies)
        if person:
            # A reply proves the mailbox; an opt-out suppresses
            # immediately and permanently.
            with self._lock:
                people = self._rows("people")
                row = self._find(people, person["id"], "Person")
                if classification != "opt_out":
                    row["email_status"] = "verified"
                    row["email_source"] = "replied"
                self._save("people", people)
            if classification == "opt_out":
                self.suppress(email=from_email,
                              reason="reply-opt-out")
                self._cancel_pending_for(person["id"])
            elif classification == "interested":
                companies = self._rows("companies")
                for company in companies:
                    if company["id"] == person.get("company_id"):
                        company["status"] = "replied"
                with self._lock:
                    self._save("companies", companies)
        return copy.deepcopy(reply)

    def _cancel_pending_for(self, person_id):
        with self._lock:
            messages = self._rows("messages")
            for message in messages:
                if message.get("person_id") == person_id and \
                        message.get("status") in (
                            "draft", "approved", "scheduled",
                            "blocked"):
                    message["status"] = "cancelled"
            self._save("messages", messages)

    def list_replies(self, classification="") -> list:
        people = {p["id"]: p for p in self._rows("people")}
        companies = {c["id"]: c for c in self._rows("companies")}
        out = []
        for reply in self._rows("replies"):
            if classification and reply.get(
                    "classification") != classification:
                continue
            item = copy.deepcopy(reply)
            person = people.get(reply.get("person_id")) or {}
            company = companies.get(reply.get("company_id")) or {}
            item["person_name"] = person.get("name", "")
            item["company_name"] = company.get("name", "")
            out.append(item)
        out.sort(key=lambda r: r.get("received_at") or "",
                 reverse=True)
        return out

    def import_replies_from_inbox(self, limit=30) -> dict:
        office = getattr(self.sidecar, "office_store", None) \
            if self.sidecar is not None else None
        if not callable(office):
            raise OutreachError(
                "Inbox is not configured. Set up IMAP in Office "
                "Email settings, or paste a reply manually.")
        known = {(r.get("from_email"), r.get("subject"))
                 for r in self._rows("replies")}
        imported = 0
        for item in office().inbox_list(limit=limit):
            from_email = _clean(item.get("from"), 200).lower()
            match = _EMAIL_FIND_RE.search(from_email)
            address = match.group(0) if match else from_email
            if (address, item.get("subject")) in known:
                continue
            self.add_reply({
                "from_email": address,
                "subject": item.get("subject"),
                "body": item.get("snippet"),
                "received_at": item.get("date")})
            imported += 1
        return {"imported": imported}

    def draft_reply_answer(self, reply_id, use_model=True) -> dict:
        with self._lock:
            replies = self._rows("replies")
            reply = self._find(replies, reply_id, "Reply")
        settings = self._raw_settings()
        person = next((p for p in self._rows("people")
                       if p["id"] == reply.get("person_id")), {})
        company = next((c for c in self._rows("companies")
                        if c["id"] == reply.get("company_id")), {})
        first = (person.get("name") or "").split(" ")[0] or "there"
        templates = {
            "interested": (
                f"Hi {first},\n\nThanks for getting back to me. "
                "Would a short call this week suit you? I can "
                "share examples and pricing for "
                f"{company.get('name') or 'your business'}.\n\n"
                "Best regards"),
            "objection": (
                f"Hi {first},\n\nUnderstood — thanks for letting "
                "me know. If things change, we are here. I will "
                "not chase this further.\n\nBest regards"),
            "auto_reply": (
                f"Hi {first},\n\nThanks — I will follow up when "
                "you are back.\n\nBest regards"),
            "other": (
                f"Hi {first},\n\nThanks for your reply. Happy to "
                "help with next steps whenever you are ready.\n\n"
                "Best regards"),
        }
        answer = templates.get(reply.get("classification"),
                               templates["other"])
        ai_used = False
        if use_model and reply.get("classification") != "opt_out":
            try:
                text = self._chat([
                    {"role": "system", "content":
                     "Draft a short, polite reply to this outreach "
                     "response. Plain text only, no hype."},
                    {"role": "user", "content":
                     f"Classification: "
                     f"{reply.get('classification')}\n"
                     f"From: {person.get('name')} at "
                     f"{company.get('name')}\n"
                     f"Offer: {settings.get('offer')}\n"
                     f"Their reply:\n{reply.get('body')}"}])
                if text:
                    answer, ai_used = text[:4000], True
            except Exception:
                pass
        with self._lock:
            replies = self._rows("replies")
            row = self._find(replies, reply_id, "Reply")
            row["draft_answer"] = answer
            row["status"] = "draft_ready"
            self._save("replies", replies)
            return {**copy.deepcopy(row), "ai_used": ai_used}

    def send_reply_answer(self, reply_id, approved=False) -> dict:
        if not approved:
            raise OutreachError(
                "Approve the answer draft before sending.")
        with self._lock:
            replies = self._rows("replies")
            reply = self._find(replies, reply_id, "Reply")
        if reply.get("classification") == "opt_out":
            raise OutreachError(
                "They opted out — do not reply with marketing. "
                "The address is suppressed.")
        if not reply.get("draft_answer"):
            raise OutreachError("Draft an answer first.")
        settings = self._raw_settings()
        if settings.get("paused"):
            raise OutreachError(
                "Sending is paused (kill switch on).")
        if self.is_suppressed(reply.get("from_email")):
            raise OutreachError("That address is suppressed.")
        subject = reply.get("subject") or "Re: your reply"
        if not subject.lower().startswith("re:"):
            subject = "Re: " + subject
        body = (reply["draft_answer"].rstrip() + "\n"
                + self._footer(settings, reply["from_email"]))
        self._deliver(reply["from_email"], subject, body)
        with self._lock:
            replies = self._rows("replies")
            row = self._find(replies, reply_id, "Reply")
            row["status"] = "answered"
            self._save("replies", replies)
            return copy.deepcopy(row)

    def book_meeting(self, data) -> dict:
        data = data or {}
        meeting = {
            "id": _new_id("meet"),
            "title": _clean(data.get("title"), 200)
            or "Outreach meeting",
            "person_id": _clean(data.get("person_id"), 60),
            "company_id": _clean(data.get("company_id"), 60),
            "starts_at": _clean(data.get("starts_at"), 40),
            "notes": _clean(data.get("notes"), 1000),
            "created_at": _iso(self._now()),
        }
        if not _parse_dt(meeting["starts_at"]):
            raise OutreachError("Give the meeting a date and time.")
        with self._lock:
            rows = self._rows("meetings")
            rows.append(meeting)
            self._save("meetings", rows)
            if meeting["company_id"]:
                companies = self._rows("companies")
                for company in companies:
                    if company["id"] == meeting["company_id"]:
                        company["status"] = "meeting"
                self._save("companies", companies)
        return copy.deepcopy(meeting)

    # -- inbound leads -------------------------------------------------------
    def generate_inbound_token(self) -> dict:
        token = secrets.token_urlsafe(24)
        with self._lock:
            settings = self._raw_settings()
            settings["inbound_token_hash"] = hashlib.sha256(
                token.encode()).hexdigest()
            self._save("settings", settings)
        return {"token": token,
                "note": ("Shown once. Your website form POSTs JSON "
                         "to /outreach/inbound with header "
                         "X-LocalBotz-Token: <token> while "
                         "LocalBotz is running and reachable.")}

    def add_inbound(self, data, token="") -> dict:
        settings = self._raw_settings()
        expected = settings.get("inbound_token_hash") or ""
        if expected:
            given = hashlib.sha256(
                str(token or "").encode()).hexdigest()
            if not hmac.compare_digest(expected, given):
                raise OutreachError("Bad inbound token.")
        data = data or {}
        lead = {
            "id": _new_id("lead"),
            "name": _clean(data.get("name"), 160),
            "email": _clean(data.get("email"), 200).lower(),
            "phone": _clean(data.get("phone"), 60),
            "company": _clean(data.get("company"), 160),
            "message": _clean(data.get("message")
                              or data.get("notes"), 2000),
            "source": _clean(data.get("source"), 80)
            or "website-form",
            "status": "new",
            "created_at": _iso(self._now()),
        }
        if not lead["name"] and not lead["email"]:
            raise OutreachError(
                "An inbound lead needs a name or an email.")
        with self._lock:
            rows = self._rows("inbound")
            rows.append(lead)
            self._save("inbound", rows)
        return copy.deepcopy(lead)

    def list_inbound(self) -> list:
        return sorted(copy.deepcopy(self._rows("inbound")),
                      key=lambda r: r.get("created_at") or "",
                      reverse=True)

    def update_inbound(self, lead_id, status) -> dict:
        if status not in ("new", "contacted", "qualified",
                          "won", "lost"):
            raise OutreachError("Unknown lead status.")
        with self._lock:
            rows = self._rows("inbound")
            lead = self._find(rows, lead_id, "Lead")
            lead["status"] = status
            self._save("inbound", rows)
            return copy.deepcopy(lead)

    def inbound_to_company(self, lead_id) -> dict:
        lead = self._find(self._rows("inbound"), lead_id, "Lead")
        result = self.add_companies([{
            "name": lead.get("company") or lead.get("name"),
            "website": domain_of(lead.get("email")),
            "email": lead.get("email"), "source": "inbound",
            "notes": lead.get("message")}], source="inbound")
        self.update_inbound(lead_id, "contacted")
        return result

    # -- today / calendar / numbers ------------------------------------------
    def today(self, now=None) -> dict:
        now = now or self._now()
        settings = self._raw_settings()
        messages = self.list_messages()
        replies = self.list_replies()
        return {
            "date": now.date().isoformat(),
            "paused": bool(settings.get("paused")),
            "autopilot": bool(settings.get("autopilot")),
            "sent_today": self.sent_today(now),
            "daily_limit": settings.get("daily_limit"),
            "in_office_hours": self._in_office_hours(settings, now),
            "drafts_waiting_approval": sum(
                1 for m in messages if m["status"] == "draft"),
            "approved_waiting": sum(
                1 for m in messages
                if m["status"] in ("approved", "scheduled")),
            "blocked": sum(1 for m in messages
                           if m["status"] == "blocked"),
            "replies_needing_action": sum(
                1 for r in replies
                if r["status"] in ("new", "draft_ready")
                and r["classification"] != "opt_out"),
            "interested_replies": sum(
                1 for r in replies
                if r["classification"] == "interested"),
            "new_inbound": sum(1 for lead in self._rows("inbound")
                               if lead.get("status") == "new"),
            "companies": len(self._rows("companies")),
            "people": len(self._rows("people")),
            "verified_people": sum(
                1 for p in self._rows("people")
                if p.get("email_status") == "verified"),
            "scheduled_today": [
                m for m in messages
                if m["status"] in ("approved", "scheduled")
                and (_parse_dt(m.get("scheduled_at")) or now
                     ).date() == now.date()],
            "meetings_today": [
                m for m in self._rows("meetings")
                if (_parse_dt(m.get("starts_at")) or now
                    ).date() == now.date()],
        }

    def calendar(self, days=30, now=None) -> list:
        now = now or self._now()
        horizon = now + timedelta(days=max(1, min(int(days), 180)))
        events = []
        for message in self.list_messages():
            when = _parse_dt(message.get("scheduled_at"))
            if message["status"] in ("draft", "approved",
                                     "scheduled") and when \
                    and now - timedelta(days=1) <= when <= horizon:
                events.append({
                    "kind": "send", "id": message["id"],
                    "title": (f"Send step {message.get('step')} to "
                              f"{message.get('person_name') or message.get('to')} "
                              f"({message.get('company_name')})"),
                    "starts_at": message["scheduled_at"],
                    "status": message["status"]})
        companies = {c["id"]: c for c in self._rows("companies")}
        for meeting in self._rows("meetings"):
            when = _parse_dt(meeting.get("starts_at"))
            if when and now - timedelta(days=1) <= when <= horizon:
                events.append({
                    "kind": "meeting", "id": meeting["id"],
                    "title": meeting.get("title"),
                    "company_name": (companies.get(
                        meeting.get("company_id")) or {}
                    ).get("name", ""),
                    "starts_at": meeting["starts_at"],
                    "status": "booked"})
        events.sort(key=lambda e: e["starts_at"])
        return events

    def numbers(self, days=30, now=None) -> dict:
        now = now or self._now()
        companies = self._rows("companies")
        people = self._rows("people")
        messages = self._rows("messages")
        replies = self._rows("replies")
        meetings = self._rows("meetings")
        sent = [m for m in messages if m.get("status") == "sent"]
        funnel = {
            "found": len(companies),
            "people": len(people),
            "verified": sum(1 for p in people
                            if p.get("email_status") == "verified"),
            "sent": len(sent),
            "replies": len(replies),
            "interested": sum(1 for r in replies
                              if r.get("classification")
                              == "interested"),
            "meetings": len(meetings),
            "opt_outs": sum(1 for r in replies
                            if r.get("classification") == "opt_out"),
            "inbound_leads": len(self._rows("inbound")),
        }

        def rate(a, b):
            return round(100.0 * a / b, 1) if b else 0.0

        funnel["rates"] = {
            "verified_of_people": rate(funnel["verified"],
                                       funnel["people"]),
            "reply_of_sent": rate(funnel["replies"], funnel["sent"]),
            "interested_of_replies": rate(funnel["interested"],
                                          funnel["replies"]),
            "meeting_of_interested": rate(funnel["meetings"],
                                          funnel["interested"]),
        }
        series = []
        for offset in range(max(1, min(int(days), 180)) - 1, -1, -1):
            day = (now - timedelta(days=offset)).date()
            series.append({
                "date": day.isoformat(),
                "found": sum(1 for c in companies
                             if (_parse_dt(c.get("created_at"))
                                 or now).date() == day),
                "sent": sum(1 for m in sent
                            if (_parse_dt(m.get("sent_at"))
                                or now).date() == day),
                "replies": sum(1 for r in replies
                               if (_parse_dt(r.get("received_at"))
                                   or _parse_dt(r.get("created_at"))
                                   or now).date() == day),
            })
        by_class = {name: sum(1 for r in replies
                              if r.get("classification") == name)
                    for name in REPLY_CLASSES}
        return {"funnel": funnel, "series": series,
                "replies_by_class": by_class}

    def export_csv(self, kind="companies") -> str:
        output = io.StringIO()
        writer = csv.writer(output)
        if kind == "people":
            writer.writerow(["name", "role", "email", "email_status",
                             "company", "source", "source_url"])
            for person in self.list_people():
                writer.writerow([
                    person.get("name"), person.get("role"),
                    person.get("email"), person.get("email_status"),
                    person.get("company_name"),
                    person.get("email_source"),
                    person.get("source_url")])
        elif kind == "inbound":
            writer.writerow(["name", "email", "phone", "company",
                             "message", "source", "status",
                             "created_at"])
            for lead in self.list_inbound():
                writer.writerow([lead.get(k) for k in (
                    "name", "email", "phone", "company", "message",
                    "source", "status", "created_at")])
        elif kind == "messages":
            writer.writerow(["to", "person", "company", "subject",
                             "status", "scheduled_at", "sent_at"])
            for message in self.list_messages():
                writer.writerow([
                    message.get("to"), message.get("person_name"),
                    message.get("company_name"),
                    message.get("subject"), message.get("status"),
                    message.get("scheduled_at"),
                    message.get("sent_at")])
        else:
            writer.writerow(["name", "category", "city", "website",
                             "phone", "status", "source",
                             "confirmed_signals"])
            for company in self.list_companies():
                writer.writerow([
                    company.get("name"), company.get("category"),
                    company.get("city"), company.get("website"),
                    company.get("phone"), company.get("status"),
                    company.get("source"),
                    "; ".join(s.get("label", "")
                              for s in company.get("signals") or []
                              if s.get("confirmed"))])
        return output.getvalue()

    @staticmethod
    def legal_guide() -> dict:
        return {
            "title": "Outreach that stays legal and deliverable",
            "sections": [
                {"heading": "Consent and lawful basis",
                 "body": "Email people with a real, relevant reason "
                         "to hear from you (legitimate interest for "
                         "B2B in many places; consent where the law "
                         "requires it). Keep a record of where each "
                         "contact came from — LocalBotz saves the "
                         "source for every company and person."},
                {"heading": "CAN-SPAM (US) basics",
                 "body": "Honest subject lines, identify yourself "
                         "and your company, include a physical "
                         "postal address, and honour opt-outs "
                         "promptly. LocalBotz appends your identity, "
                         "address and unsubscribe line to every "
                         "send and suppresses opt-outs immediately."},
                {"heading": "GDPR / PECR (EU & UK) basics",
                 "body": "Personal data needs a lawful basis and a "
                         "clear opt-out in every message. Named "
                         "work contacts with a relevant offer are "
                         "commonly contacted under legitimate "
                         "interest; sole traders and consumers "
                         "usually need consent. When in doubt, ask "
                         "first or take local legal advice."},
                {"heading": "Use a separate sending domain",
                 "body": "Send outreach from a look-alike domain "
                         "(e.g. getyourcompany.com), never your main "
                         "domain, so complaints cannot hurt your "
                         "everyday email. Set up SPF, DKIM and DMARC "
                         "on the sending domain before the first "
                         "send."},
                {"heading": "Warm up and stay small",
                 "body": "Start at 5–10 emails a day from a new "
                         "mailbox and grow slowly over 2–4 weeks. "
                         "Keep the daily limit low, send in office "
                         "hours, personalise every email, and stop "
                         "a sequence the moment someone replies or "
                         "opts out — LocalBotz does this for you."},
                {"heading": "Deliverability rules built in",
                 "body": "Only verified addresses can send. "
                         "Guessed pattern addresses, role inboxes "
                         "(info@, sales@) and disposable domains "
                         "are flagged. Shortened links, banned hype "
                         "phrases and over-long copy are blocked "
                         "before sending."},
            ],
            "note": ("General information, not legal advice. "
                     "Check the rules for your country and your "
                     "recipients' countries."),
        }
