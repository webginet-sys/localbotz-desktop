#!/usr/bin/env python3
"""LocalBotz Integrations + Webhooks — backend core (Webginet Team).

Connects the user's OWN accounts on official APIs only (CRM / ERP /
commerce / messaging / files / automation) plus generic Custom REST,
outbound signed webhooks and inbound token webhooks.

Storage (plain JSON, atomic writes)::

    <data_dir>/integrations/connections.json
    <data_dir>/integrations/webhooks_out.json
    <data_dir>/integrations/webhooks_in.json
    <data_dir>/integrations/deliveries.json
    <data_dir>/integrations/sync_log.json

Secrets are NEVER stored in those files and never returned. Credential
values supplied on create/update are handed to ``secret_setter`` (or
``sidecar.store_secret``) under the name
``integration-<connection_id>-<field>`` and read back server-side only,
at request time, through ``secret_getter`` (or ``sidecar.get_secret``).
Connection dicts expose only ``has_secret`` flags + secret *names*.
Outbound-webhook signing secrets follow the same rule
(``webhook-out-<id>-secret`` unless the caller names an existing
secret). Inbound-webhook tokens are generated here, returned ONCE on
create/rotate, and stored only as a SHA-256 hash.

``http`` is injectable for tests: a callable
``http(method, url, headers=..., json=..., params=..., timeout=...)``
returning either ``{"status_code": int, "json": ..., "text": str}``,
a raw payload dict (treated as HTTP 200), or a response-like object
with ``status_code``/``status`` and ``json()``/``text``. The default
implementation is stdlib urllib. ``sleep`` is injectable so webhook
retry backoff is testable without waiting.

Sync methods return office-shaped rows and do NOT persist them —
the coordinator decides what to save::

    contacts: {"name", "company", "email", "phone", "external_id"}
    deals:    {"client", "amount", "status", "external_id", "title"}

Stdlib only. No consumer-login pooling, no scraping: every adapter
talks to the provider's official API with the user's own credentials.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import re
import secrets as _secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- errors


class IntegrationError(Exception):
    """Plain, user-safe integration failure (never carries secrets)."""


# ---------------------------------------------------------------- catalog

EVENTS = (
    "goal", "task", "meeting", "quotation", "invoice", "sales",
    "reminder", "memory", "skill",
)
INBOUND_ACTIONS = ("create_task", "create_lead", "create_reminder",
                   "create_note")

LAN_WARNING = (
    "Inbound webhooks are only reachable while LocalBotz is running. "
    "On a LAN anyone who can reach this machine can call the endpoint, "
    "so keep the token secret; do not port-forward it to the internet "
    "without TLS (use a reverse proxy / tunnel you control)."
)


def _f(name, label, secret=False, required=False, placeholder=""):
    return {"name": name, "label": label, "secret": bool(secret),
            "required": bool(required), "placeholder": placeholder}


def _p(pid, name, category, docs, caps, fields, base_url="",
       auth_style="bearer"):
    return {"id": pid, "name": name, "category": category,
            "auth_fields": fields, "docs_url": docs,
            "capabilities": caps, "default_base_url": base_url,
            "auth_style": auth_style}


CATALOG = (
    _p("hubspot", "HubSpot", "crm",
       "https://developers.hubspot.com/docs/api/crm/contacts",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("access_token", "Private app access token", True, True)],
       "https://api.hubapi.com"),
    _p("zoho_crm", "Zoho CRM", "crm",
       "https://www.zoho.com/crm/developer/docs/api/v6/",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("access_token", "OAuth access token", True, True),
        _f("api_domain", "API domain", False, False,
           "https://www.zohoapis.com")],
       "https://www.zohoapis.com", "zoho"),
    _p("odoo", "Odoo", "erp",
       "https://www.odoo.com/documentation/latest/developer/reference/external_api.html",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("base_url", "Odoo URL", False, True, "https://my.odoo.com"),
        _f("db", "Database name", False, True),
        _f("username", "Username / email", False, True),
        _f("api_key", "API key (or password)", True, True)],
       "", "odoo_jsonrpc"),
    _p("erpnext", "ERPNext / Frappe", "erp",
       "https://frappeframework.com/docs/user/en/api/rest",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("base_url", "Site URL", False, True,
           "https://erp.example.com"),
        _f("api_key", "API key", True, True),
        _f("api_secret", "API secret", True, True)],
       "", "erpnext_token"),
    _p("salesforce", "Salesforce", "crm",
       "https://developer.salesforce.com/docs/apis",
       ["contacts", "deals", "tasks", "leads", "sync", "soql"],
       [_f("instance_url", "Instance URL", False, True,
           "https://myorg.my.salesforce.com"),
        _f("access_token", "OAuth access token", True, True)],
       "", "bearer"),
    _p("pipedrive", "Pipedrive", "crm",
       "https://developers.pipedrive.com/docs/api/v1",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("api_token", "API token", True, True),
        _f("company_domain", "Company domain", False, False,
           "mycompany")],
       "https://api.pipedrive.com", "x_api_token"),
    _p("freshsales", "Freshsales", "crm",
       "https://developers.freshworks.com/crm/api/",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("domain", "Freshworks domain", False, True, "mycompany"),
        _f("api_key", "API key", True, True)],
       "", "freshsales_token"),
    _p("suitecrm", "SuiteCRM", "crm",
       "https://docs.suitecrm.com/developer/api/",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("base_url", "SuiteCRM URL", False, True,
           "https://crm.example.com"),
        _f("access_token", "OAuth access token", True, True)],
       "", "bearer"),
    _p("espocrm", "EspoCRM", "crm",
       "https://docs.espocrm.com/development/api/",
       ["contacts", "deals", "tasks", "leads", "sync"],
       [_f("base_url", "EspoCRM URL", False, True,
           "https://crm.example.com"),
        _f("api_key", "API key", True, True)],
       "", "x_api_key"),
    _p("nextcloud", "Nextcloud / WebDAV", "files",
       "https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/",
       ["files", "webdav"],
       [_f("base_url", "Nextcloud URL", False, True,
           "https://cloud.example.com"),
        _f("username", "Username", False, True),
        _f("app_password", "App password", True, True)],
       "", "basic"),
    _p("wordpress_woocommerce", "WordPress / WooCommerce", "commerce",
       "https://woocommerce.github.io/woocommerce-rest-api-docs/",
       ["contacts", "orders", "sync"],
       [_f("base_url", "Site URL", False, True, "https://shop.example.com"),
        _f("consumer_key", "Consumer key", True, True),
        _f("consumer_secret", "Consumer secret", True, True)],
       "", "basic_pair"),
    _p("shopify", "Shopify", "commerce",
       "https://shopify.dev/docs/api/admin-rest",
       ["contacts", "orders", "sync"],
       [_f("store_domain", "Store domain", False, True,
           "my-store.myshopify.com"),
        _f("access_token", "Admin API access token", True, True)],
       "", "shopify_token"),
    _p("slack", "Slack", "messaging",
       "https://api.slack.com/messaging/webhooks",
       ["messages", "notifications"],
       [_f("webhook_url", "Incoming webhook URL", True, False),
        _f("bot_token", "Bot token (xoxb-…)", True, False),
        _f("channel", "Channel ID (bot token mode)", False, False)],
       "https://slack.com/api", "bearer"),
    _p("discord", "Discord", "messaging",
       "https://discord.com/developers/docs/resources/webhook",
       ["messages", "notifications"],
       [_f("webhook_url", "Channel webhook URL", True, True)],
       "", "webhook_url"),
    _p("telegram", "Telegram Bot", "messaging",
       "https://core.telegram.org/bots/api",
       ["messages", "notifications"],
       [_f("bot_token", "Bot token", True, True),
        _f("chat_id", "Chat ID", False, True)],
       "https://api.telegram.org", "telegram"),
    _p("whatsapp_business", "WhatsApp Business Cloud", "messaging",
       "https://developers.facebook.com/docs/whatsapp/cloud-api",
       ["messages", "notifications"],
       [_f("phone_number_id", "Phone number ID", False, True),
        _f("access_token", "Access token", True, True),
        _f("recipient", "Default recipient (E.164)", False, False)],
       "https://graph.facebook.com/v21.0", "bearer"),
    _p("google_workspace", "Google Sheets / Drive", "productivity",
       "https://developers.google.com/workspace",
       ["files", "sheets", "drive"],
       [_f("access_token", "OAuth access token", True, True),
        _f("spreadsheet_id", "Spreadsheet ID (optional)", False, False)],
       "https://www.googleapis.com", "bearer"),
    _p("github", "GitHub", "developer",
       "https://docs.github.com/en/rest",
       ["issues", "tasks", "repos"],
       [_f("access_token", "Personal access token", True, True),
        _f("repo", "Default repo (owner/name)", False, False)],
       "https://api.github.com", "bearer"),
    _p("automation_webhooks", "n8n / Make / Zapier webhooks", "automation",
       "https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/",
       ["webhooks", "automation", "messages"],
       [_f("webhook_url", "Webhook URL", True, True)],
       "", "webhook_url"),
    _p("custom_rest", "Custom REST", "custom",
       "",
       ["custom", "contacts", "deals", "tasks", "leads", "sync"],
       [_f("base_url", "Base URL", False, True, "https://api.example.com"),
        _f("api_key", "API key / token", True, False),
        _f("password", "Password (basic auth)", True, False)],
       "", "custom"),
)
_CATALOG_BY_ID = {c["id"]: c for c in CATALOG}

_STORES = ("connections", "webhooks_out", "webhooks_in", "deliveries",
           "sync_log")
_SECRET_LIKE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|credential)",
    re.I)
_MAX_LOG = 500


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _redact(text, secret_values=()):
    out = str(text or "")
    for value in secret_values:
        if value and len(str(value)) >= 4:
            out = out.replace(str(value), "***")
    out = re.sub(r"(?i)(token|secret|password|api[_-]?key|authorization)"
                 r"([\"'=:\s]+)[^\s\"',}]+", r"\1\2***", out)
    out = re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot***", out)  # telegram
    return out[:500]


def _redact_obj(obj):
    if isinstance(obj, dict):
        return {k: ("***" if _SECRET_LIKE.search(str(k))
                    else _redact_obj(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_obj(v) for v in obj[:50]]
    return obj


def sign_payload(secret, body_bytes):
    """HMAC-SHA256 hex signature for an outbound webhook body."""
    if isinstance(body_bytes, str):
        body_bytes = body_bytes.encode("utf-8")
    return hmac.new(str(secret).encode("utf-8"), body_bytes,
                    hashlib.sha256).hexdigest()


def verify_signature(secret, body_bytes, signature):
    """Constant-time check of ``sha256=<hex>`` (prefix optional)."""
    given = str(signature or "").strip()
    if given.lower().startswith("sha256="):
        given = given[7:]
    return bool(given) and hmac.compare_digest(
        sign_payload(secret, body_bytes), given)


def _default_http(method, url, headers=None, json=None, params=None,
                  timeout=30):
    if params:
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(params, doseq=True)
    data = None
    hdrs = dict(headers or {})
    if json is not None:
        data = globals()["json"].dumps(json).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs,
                                 method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            return {"status_code": resp.status, "text": text,
                    "json": _try_json(text)}
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return {"status_code": exc.code, "text": text,
                "json": _try_json(text)}


def _try_json(text):
    try:
        return json.loads(text) if text else None
    except (ValueError, TypeError):
        return None


def _normalise_response(resp):
    """-> (status_code:int, payload, text:str) for any http shape."""
    if isinstance(resp, dict):
        if "status_code" in resp or isinstance(resp.get("status"), int):
            payload = resp.get("json")
            if payload is None and resp.get("text"):
                payload = _try_json(resp["text"])
            return (int(resp.get("status_code", resp.get("status", 200))),
                    payload, str(resp.get("text") or ""))
        return 200, resp, ""
    if isinstance(resp, (list, str)) or resp is None:
        return 200, resp, resp if isinstance(resp, str) else ""
    status = getattr(resp, "status_code", None)
    if status is None:
        status = getattr(resp, "status", 200)
    payload = None
    getter = getattr(resp, "json", None)
    try:
        payload = getter() if callable(getter) else getter
    except Exception:
        payload = None
    text = getattr(resp, "text", "") or ""
    if payload is None and text:
        payload = _try_json(text)
    return int(status or 200), payload, str(text)


def _dig(obj, path):
    """Dotted-path lookup: 'data.customer.email', list indexes ok."""
    cur = obj
    for part in str(path or "").split("."):
        if not part:
            continue
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return None
        if cur is None:
            return None
    return cur


def _apply_mapping(mapping, payload):
    """{target: 'dotted.path' | 'literal {{path}} template'} -> dict."""
    out = {}
    for target, source in (mapping or {}).items():
        if not isinstance(source, str):
            out[target] = source
            continue
        if "{{" in source:
            out[target] = re.sub(
                r"\{\{\s*([\w.\-]+)\s*\}\}",
                lambda m: "" if _dig(payload, m.group(1)) is None
                else str(_dig(payload, m.group(1))), source).strip()
        else:
            value = _dig(payload, source)
            if value is not None:
                out[target] = value
    return out


def _first(row, keys):
    for key in keys:
        value = row.get(key) if isinstance(row, dict) else None
        if value not in (None, "", [], {}):
            return value
    return None


def _as_text(value):
    if isinstance(value, dict):
        return str(_first(value, ("name", "title", "label", "value"))
                   or "")
    if isinstance(value, list):
        return ", ".join(_as_text(v) for v in value if _as_text(v))
    return "" if value is None else str(value)


def _amount(value):
    try:
        return float(str(value).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return 0.0


def _extract_rows(payload):
    """Find the record list in assorted provider envelopes."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("data", "results", "items", "records", "contacts",
                "customers", "persons", "deals", "opportunities",
                "orders", "message", "values"):
        value = payload.get(key)
        if isinstance(value, list) and value and \
                all(isinstance(v, dict) for v in value):
            return value
        if isinstance(value, dict):  # e.g. EspoCRM {"list": [...]}
            rows = _extract_rows(value)
            if rows:
                return rows
    for value in payload.values():
        if isinstance(value, list) and value and \
                all(isinstance(v, dict) for v in value):
            return value
    return []


def _stage_text(value):
    if isinstance(value, list):  # Odoo many2one: [id, "Stage name"]
        return str(value[1]) if len(value) > 1 else ""
    return _as_text(value)


def map_contact(row):
    """Any provider contact-ish row -> office contact shape."""
    if not isinstance(row, dict):
        return {"name": "", "company": "", "email": "", "phone": "",
                "external_id": ""}
    props = row.get("properties") if isinstance(
        row.get("properties"), dict) else row
    first = _as_text(_first(props, ("firstname", "first_name",
                                    "First_Name", "firstName")))
    last = _as_text(_first(props, ("lastname", "last_name",
                                   "Last_Name", "lastName")))
    # Prefer composed name: Frappe rows carry the docname in "name"
    # (e.g. CON-1) alongside first/last name.
    name = f"{first} {last}".strip() or _as_text(_first(
        props, ("name", "full_name", "fullName", "display_name",
                "Name", "contact_name")))
    email = _first(props, ("email", "Email", "email_address", "email_id",
                           "email_from", "primary_email", "emails",
                           "emailAddress"))
    if isinstance(email, list) and email:
        email = _first(email[0], ("value", "email")) \
            if isinstance(email[0], dict) else email[0]
    phone = _first(props, ("phone", "Phone", "phone_number", "mobile",
                           "mobile_no", "Mobile", "phones",
                           "phoneNumber"))
    if isinstance(phone, list) and phone:
        phone = _first(phone[0], ("value", "phone")) \
            if isinstance(phone[0], dict) else phone[0]
    company = _first(props, ("company", "Company", "company_name",
                             "organization", "organisation",
                             "account_name", "Account_Name", "org_name",
                             "org_id", "partner_name", "accountId",
                             "parent_name", "default_address"))
    if isinstance(company, dict) and "company" in company:
        company = company.get("company")
    return {"name": name, "company": _as_text(company),
            "email": _as_text(email), "phone": _as_text(phone),
            "external_id": _as_text(_first(
                row, ("id", "Id", "ID", "hs_object_id")) or _first(
                props, ("id", "Id")) or (
                props.get("name") if first else ""))}


def map_deal(row):
    """Any provider deal/opportunity/order row -> office sales shape."""
    if not isinstance(row, dict):
        return {"client": "", "amount": 0.0, "status": "",
                "external_id": "", "title": ""}
    props = row.get("properties") if isinstance(
        row.get("properties"), dict) else row
    title = _as_text(_first(props, ("dealname", "title", "name",
                                    "Deal_Name", "Name", "subject",
                                    "opportunity_name")))
    client = _as_text(_first(props, ("company", "client", "customer",
                                     "account_name", "Account_Name",
                                     "AccountId", "org_name", "org_id",
                                     "partner_id", "partner_name",
                                     "customer_name", "billing",
                                     "account")))
    if isinstance(_first(props, ("billing",)), dict):
        client = _as_text(props["billing"].get("company")) or client
    return {"client": client or title,
            "amount": _amount(_first(props, (
                "amount", "Amount", "value", "expected_revenue",
                "opportunity_amount", "total_price", "total",
                "revenue"))),
            "status": _stage_text(_first(props, (
                "dealstage", "stage", "Stage", "StageName", "status",
                "stage_id", "pipeline_stage", "financial_status"))),
            "external_id": _as_text(_first(row, ("id", "Id", "ID"))),
            "title": title}


# ------------------------------------------------------- custom REST rules

def validate_custom_rest_config(config):
    """Validate/normalise a Custom REST connection config.

    ``{base_url, auth_type: none|bearer|api_key|basic, auth_header,
    username, endpoints: {name: {method, path, query_mapping?,
    body_mapping?}}}`` — paths are relative, may contain ``{param}``
    placeholders. Raises IntegrationError on anything unsafe/unclear.
    """
    cfg = dict(config or {})
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise IntegrationError(
            "Custom REST needs a base_url like https://api.example.com")
    if parsed.username or parsed.password:
        raise IntegrationError(
            "Put credentials in the credential fields, not in base_url")
    auth_type = str(cfg.get("auth_type") or "bearer").lower()
    if auth_type not in ("none", "bearer", "api_key", "basic"):
        raise IntegrationError(
            "auth_type must be none, bearer, api_key or basic")
    endpoints = cfg.get("endpoints") or {}
    if not isinstance(endpoints, dict) or not endpoints:
        raise IntegrationError(
            "Custom REST needs at least one mapped endpoint, e.g. "
            '{"search_contacts": {"method": "GET", "path": "/contacts"}}')
    clean = {}
    for name, spec in endpoints.items():
        if not re.fullmatch(r"[A-Za-z][\w\-]*", str(name)):
            raise IntegrationError(f"Bad endpoint name: {name!r}")
        if not isinstance(spec, dict):
            raise IntegrationError(f"Endpoint {name} must be an object")
        method = str(spec.get("method") or "GET").upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise IntegrationError(f"Endpoint {name}: bad method {method}")
        path = str(spec.get("path") or "").strip()
        if not path.startswith("/") or "://" in path or ".." in path:
            raise IntegrationError(
                f"Endpoint {name}: path must be relative, starting /")
        headers = spec.get("headers") or {}
        if any(_SECRET_LIKE.search(str(k)) for k in headers):
            raise IntegrationError(
                f"Endpoint {name}: auth headers come from credentials, "
                "not endpoint config")
        entry = {"method": method, "path": path}
        for key in ("query_mapping", "body_mapping", "headers"):
            if isinstance(spec.get(key), dict) and spec[key]:
                entry[key] = copy.deepcopy(spec[key])
        clean[str(name)] = entry
    cfg.update({"base_url": base, "auth_type": auth_type,
                "auth_header": str(cfg.get("auth_header")
                                   or "X-API-Key"),
                "endpoints": clean})
    return cfg


# ------------------------------------------------------------------ store


class IntegrationStore:
    def __init__(self, data_dir, sidecar=None, http=None,
                 secret_getter=None, secret_setter=None, sleep=None):
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "integrations"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._http = http or _default_http
        self._secret_getter = secret_getter
        self._secret_setter = secret_setter
        self._sleep = sleep or time.sleep
        self._lock = threading.RLock()
        self._data = {}
        for name in _STORES:
            path = self.dir / f"{name}.json"
            rows = []
            if path.exists():
                try:
                    loaded = json.loads(path.read_text("utf-8"))
                    rows = loaded if isinstance(loaded, list) else \
                        loaded.get("items", [])
                except (ValueError, OSError):
                    rows = []
            self._data[name] = rows if isinstance(rows, list) else []
            if not path.exists():
                self._save(name)

    # -- persistence ---------------------------------------------------
    def _save(self, name):
        path = self.dir / f"{name}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data[name], indent=2,
                                  ensure_ascii=False), "utf-8")
        tmp.replace(path)

    def _append_log(self, store, entry):
        with self._lock:
            self._data[store].append(entry)
            self._data[store] = self._data[store][-_MAX_LOG:]
            self._save(store)
        return entry

    def _sync_log(self, kind, connection_id, provider, ok, detail,
                  count=None):
        return self._append_log("sync_log", {
            "id": _id("sync"), "at": _now(), "kind": kind,
            "connection_id": connection_id or "", "provider": provider,
            "ok": bool(ok), "detail": _redact(detail),
            "count": count})

    # -- secrets ---------------------------------------------------------
    def _get_secret(self, name):
        getter = self._secret_getter or getattr(
            self.sidecar, "get_secret", None)
        if getter is None or not name:
            return None
        try:
            value = getter(name)
        except Exception:
            return None
        return str(value) if value else None

    def _set_secret(self, name, value):
        setter = self._secret_setter or getattr(
            self.sidecar, "store_secret", None)
        if setter is None:
            raise IntegrationError(
                "No secret store available; credentials cannot be saved "
                "safely, so they were not stored at all.")
        setter(name, str(value))

    def _delete_secret(self, name):
        deleter = getattr(self.sidecar, "delete_secret", None)
        if deleter is None:
            return False
        try:
            deleter(name)
            return True
        except Exception:
            return False

    def _has_secret(self, name):
        present = getattr(self.sidecar, "secret_present", None)
        if self._secret_getter is None and callable(present):
            try:
                return bool(present(name))
            except Exception:
                pass
        return self._get_secret(name) is not None

    # -- catalog ---------------------------------------------------------
    def catalog(self):
        return copy.deepcopy(list(CATALOG))

    def get_catalog_entry(self, provider_id):
        entry = _CATALOG_BY_ID.get(str(provider_id or ""))
        if entry is None:
            raise IntegrationError(
                f"Unknown integration: {provider_id!r}. Known: "
                + ", ".join(sorted(_CATALOG_BY_ID)))
        return copy.deepcopy(entry)

    # ------------------------------------------------------- connections
    def _public_connection(self, conn):
        entry = _CATALOG_BY_ID.get(conn["provider"], {})
        secret_fields = [f["name"] for f in entry.get("auth_fields", [])
                         if f["secret"]]
        out = {k: copy.deepcopy(v) for k, v in conn.items()
               if k not in ("credentials", "secrets")}
        out["provider_name"] = entry.get("name", conn["provider"])
        out["category"] = entry.get("category", "")
        out["capabilities"] = list(entry.get("capabilities", []))
        out["secret_names"] = {
            f: f"integration-{conn['id']}-{f}" for f in secret_fields}
        out["has_secret"] = {
            f: self._has_secret(out["secret_names"][f])
            for f in secret_fields}
        out["health"] = self._health(conn, out["has_secret"], entry)
        return out

    @staticmethod
    def _health(conn, has_secret, entry):
        required = [f["name"] for f in entry.get("auth_fields", [])
                    if f["secret"] and f["required"]]
        # Slack accepts either credential; don't mark it broken.
        if conn["provider"] == "slack":
            required = [] if any(has_secret.values()) else ["webhook_url"]
        missing = [f for f in required if not has_secret.get(f)]
        if not conn.get("enabled", True):
            status = "disabled"
        elif missing:
            status = "needs_credentials"
        elif conn.get("last_test_status") == "ok":
            status = "connected"
        elif conn.get("last_test_status") == "error":
            status = "error"
        else:
            status = "untested"
        return {"status": status, "missing_secrets": missing,
                "last_test_at": conn.get("last_test_at"),
                "last_test_status": conn.get("last_test_status"),
                "last_sync_at": conn.get("last_sync_at"),
                "last_error": conn.get("last_error", "")}

    def _split_config_credentials(self, provider, payload):
        """Separate non-secret config from credential values.

        Known secret fields found in config/top-level are treated as
        credentials (moved to the secret store); unknown secret-looking
        config keys are rejected rather than persisted.
        """
        entry = self.get_catalog_entry(provider)
        secret_fields = {f["name"] for f in entry["auth_fields"]
                         if f["secret"]}
        config = dict(payload.get("config") or {})
        credentials = dict(payload.get("credentials")
                           or payload.get("secrets") or {})
        for key, value in payload.items():
            if key in ("config", "credentials", "secrets", "provider",
                        "provider_id", "integration_id", "name", "id",
                        "enabled"):
                continue
            if key in secret_fields:
                credentials.setdefault(key, value)
            elif key not in config:
                config[key] = value
        for key in list(config):
            if key in secret_fields:
                credentials.setdefault(key, config.pop(key))
            elif _SECRET_LIKE.search(str(key)):
                raise IntegrationError(
                    f"Config field {key!r} looks like a secret; pass it "
                    "under credentials so it goes to the secret store.")
        unknown = [k for k in credentials if k not in secret_fields]
        if unknown:
            raise IntegrationError(
                f"{entry['name']} has no credential field(s): "
                + ", ".join(sorted(unknown)))
        credentials = {k: v for k, v in credentials.items()
                       if v not in (None, "")}
        if provider == "custom_rest":
            config = validate_custom_rest_config(config)
        return config, credentials

    def create_connection(self, payload):
        payload = dict(payload or {})
        provider = str(payload.get("provider")
                       or payload.get("provider_id")
                       or payload.get("integration_id") or "")
        entry = self.get_catalog_entry(provider)
        config, credentials = self._split_config_credentials(
            provider, payload)
        conn = {"id": _id("conn"), "provider": provider,
                "name": str(payload.get("name") or entry["name"]),
                "config": config,
                "enabled": bool(payload.get("enabled", True)),
                "created_at": _now(), "updated_at": _now(),
                "last_test_at": None, "last_test_status": None,
                "last_sync_at": None, "last_error": ""}
        # Store secrets first: if that fails nothing is persisted.
        for field, value in credentials.items():
            self._set_secret(f"integration-{conn['id']}-{field}", value)
        with self._lock:
            self._data["connections"].append(conn)
            self._save("connections")
        return self._public_connection(conn)

    def list_connections(self):
        return [self._public_connection(c)
                for c in self._data["connections"]]

    def _find_connection(self, conn):
        cid = conn.get("id") if isinstance(conn, dict) else conn
        for row in self._data["connections"]:
            if row["id"] == cid:
                return row
        raise IntegrationError(f"Connection not found: {cid!r}")

    def get_connection(self, connection_id):
        return self._public_connection(self._find_connection(connection_id))

    def update_connection(self, connection_id, payload):
        payload = dict(payload or {})
        conn = self._find_connection(connection_id)
        if payload.get("provider") and \
                payload["provider"] != conn["provider"]:
            raise IntegrationError(
                "Provider cannot be changed; create a new connection.")
        merged = {"config": {**conn.get("config", {}),
                             **(payload.get("config") or {})},
                  "credentials": payload.get("credentials")
                  or payload.get("secrets") or {}}
        for key, value in payload.items():
            if key not in merged and key not in ("name", "enabled",
                                                 "provider"):
                merged[key] = value
        config, credentials = self._split_config_credentials(
            conn["provider"], merged)
        for field, value in credentials.items():
            self._set_secret(f"integration-{conn['id']}-{field}", value)
        with self._lock:
            conn["config"] = config
            if payload.get("name"):
                conn["name"] = str(payload["name"])
            if "enabled" in payload:
                conn["enabled"] = bool(payload["enabled"])
            conn["updated_at"] = _now()
            self._save("connections")
        return self._public_connection(conn)

    def delete_connection(self, connection_id):
        conn = self._find_connection(connection_id)
        entry = _CATALOG_BY_ID.get(conn["provider"], {})
        deleted = [self._delete_secret(
            f"integration-{conn['id']}-{f['name']}")
            for f in entry.get("auth_fields", []) if f["secret"]]
        with self._lock:
            self._data["connections"] = [
                c for c in self._data["connections"]
                if c["id"] != conn["id"]]
            self._save("connections")
        return {"deleted": True, "id": conn["id"],
                "secrets_deleted": bool(deleted and all(deleted))}

    # ------------------------------------------------------------ http
    def _credentials_for(self, conn):
        entry = _CATALOG_BY_ID.get(conn["provider"], {})
        return {f["name"]: self._get_secret(
            f"integration-{conn['id']}-{f['name']}")
            for f in entry.get("auth_fields", []) if f["secret"]}

    def _request(self, method, url, headers=None, json_body=None,
                 params=None, secret_values=()):
        try:
            resp = self._http(method, url, headers=headers or {},
                              json=json_body, params=params, timeout=30)
        except IntegrationError:
            raise
        except Exception as exc:
            raise IntegrationError(
                "Request failed: "
                + _redact(exc, secret_values)) from None
        status, payload, text = _normalise_response(resp)
        if status >= 400:
            detail = ""
            if isinstance(payload, dict):
                detail = _as_text(_first(payload, (
                    "message", "error", "detail", "description")))
                if isinstance(payload.get("error"), dict):
                    detail = _as_text(payload["error"].get("message"))
            raise IntegrationError(_redact(
                f"Provider returned HTTP {status}"
                + (f": {detail}" if detail else
                   (f": {text[:200]}" if text else "")),
                secret_values))
        return status, payload

    # -------------------------------------------------------- adapters
    def _base_url(self, conn, creds):
        cfg = conn.get("config", {})
        provider = conn["provider"]
        entry = _CATALOG_BY_ID[provider]
        base = str(cfg.get("base_url") or cfg.get("instance_url")
                   or cfg.get("api_domain") or "").rstrip("/")
        if provider == "pipedrive" and cfg.get("company_domain"):
            domain = str(cfg["company_domain"]).strip()
            base = domain if "://" in domain else \
                f"https://{domain}.pipedrive.com"
        if provider == "freshsales" and cfg.get("domain"):
            domain = str(cfg["domain"]).strip()
            base = domain if "://" in domain else \
                f"https://{domain}.myfreshworks.com/crm/sales/api"
        if provider == "shopify" and cfg.get("store_domain"):
            domain = str(cfg["store_domain"]).strip().rstrip("/")
            base = domain if "://" in domain else f"https://{domain}"
        return base or entry.get("default_base_url", "")

    def _auth_headers(self, conn, creds):
        provider, style = conn["provider"], \
            _CATALOG_BY_ID[conn["provider"]]["auth_style"]
        cfg = conn.get("config", {})
        headers = {"Accept": "application/json"}
        token = creds.get("access_token") or creds.get("bot_token") \
            or creds.get("api_token")
        if provider == "custom_rest":
            auth_type = cfg.get("auth_type", "bearer")
            key = creds.get("api_key")
            if auth_type == "bearer" and key:
                headers["Authorization"] = f"Bearer {key}"
            elif auth_type == "api_key" and key:
                headers[cfg.get("auth_header", "X-API-Key")] = key
            elif auth_type == "basic":
                import base64
                raw = f"{cfg.get('username', '')}:" \
                      f"{creds.get('password') or key or ''}"
                headers["Authorization"] = "Basic " + \
                    base64.b64encode(raw.encode()).decode()
        elif style == "bearer" and token:
            headers["Authorization"] = f"Bearer {token}"
        elif style == "zoho" and token:
            headers["Authorization"] = f"Zoho-oauthtoken {token}"
        elif style == "x_api_token" and creds.get("api_token"):
            headers["x-api-token"] = creds["api_token"]
        elif style == "x_api_key" and creds.get("api_key"):
            headers["X-Api-Key"] = creds["api_key"]
        elif style == "freshsales_token" and creds.get("api_key"):
            headers["Authorization"] = f"Token token={creds['api_key']}"
        elif style == "shopify_token" and token:
            headers["X-Shopify-Access-Token"] = token
        elif style == "erpnext_token" and creds.get("api_key"):
            headers["Authorization"] = \
                f"token {creds['api_key']}:{creds.get('api_secret', '')}"
        elif style in ("basic", "basic_pair"):
            import base64
            user = cfg.get("username") or creds.get("consumer_key") or ""
            password = creds.get("app_password") \
                or creds.get("consumer_secret") or ""
            if user or password:
                headers["Authorization"] = "Basic " + base64.b64encode(
                    f"{user}:{password}".encode()).decode()
        return headers

    def _build(self, conn, operation, query="", data=None):
        """Concrete request spec {method,url,headers,json,params}.

        Internal: headers may carry credentials. The public
        ``build_request`` returns a redacted copy.
        """
        data = dict(data or {})
        creds = self._credentials_for(conn)
        cfg = conn.get("config", {})
        provider = conn["provider"]
        base = self._base_url(conn, creds)
        headers = self._auth_headers(conn, creds)
        spec = {"method": "GET", "url": base, "headers": headers,
                "json": None, "params": None,
                "_secrets": [v for v in creds.values() if v]}
        q = str(query or "").strip()

        def set_(method, url, body=None, params=None):
            spec.update(method=method, url=url, json=body, params=params)
            return spec

        # --- webhook-style / messaging providers (push_task = notify)
        if provider in ("slack", "discord", "automation_webhooks") \
                and operation in ("ping", "push_task"):
            text = _task_text(data)
            if provider == "slack" and creds.get("bot_token") \
                    and not creds.get("webhook_url"):
                if operation == "ping":
                    return set_("GET", f"{base}/auth.test")
                return set_("POST", f"{base}/chat.postMessage",
                            {"channel": cfg.get("channel", ""),
                             "text": text})
            url = creds.get("webhook_url")
            if not url:
                raise IntegrationError(
                    f"{provider} needs a webhook_url credential")
            body = {"text": text} if provider == "slack" else \
                {"content": text} if provider == "discord" else \
                {"event": "task", "data": data}
            if operation == "ping":
                body = {"text": "LocalBotz connection test"} \
                    if provider == "slack" else \
                    {"content": "LocalBotz connection test"} \
                    if provider == "discord" else \
                    {"event": "ping", "data": {}}
            return set_("POST", url, body)
        if provider == "telegram" and operation in ("ping", "push_task"):
            token = creds.get("bot_token") or ""
            if operation == "ping":
                return set_("GET", f"{base}/bot{token}/getMe")
            return set_("POST", f"{base}/bot{token}/sendMessage",
                        {"chat_id": cfg.get("chat_id"),
                         "text": _task_text(data)})
        if provider == "whatsapp_business" \
                and operation in ("ping", "push_task"):
            if operation == "ping":
                return set_("GET",
                            f"{base}/{cfg.get('phone_number_id', '')}")
            recipient = data.get("phone") or cfg.get("recipient")
            if not recipient:
                raise IntegrationError(
                    "WhatsApp needs a recipient (config.recipient or "
                    "task phone)")
            return set_("POST",
                        f"{base}/{cfg.get('phone_number_id', '')}/messages",
                        {"messaging_product": "whatsapp",
                         "to": str(recipient), "type": "text",
                         "text": {"body": _task_text(data)}})
        if provider == "github" and operation in ("ping", "push_task"):
            if operation == "ping":
                return set_("GET", f"{base}/user")
            repo = data.get("repo") or cfg.get("repo")
            if not repo or "/" not in str(repo):
                raise IntegrationError(
                    "GitHub push_task needs config.repo as owner/name")
            return set_("POST", f"{base}/repos/{repo}/issues",
                        {"title": data.get("title") or "Task",
                         "body": data.get("notes") or data.get("body")
                         or ""})
        if provider == "google_workspace" and operation == "ping":
            return set_("GET", f"{base}/drive/v3/about",
                        params={"fields": "user"})
        if provider == "nextcloud" and operation == "ping":
            user = urllib.parse.quote(str(cfg.get("username", "")))
            return set_("PROPFIND",
                        f"{base}/remote.php/dav/files/{user}/")
        if provider == "custom_rest":
            return self._build_custom(conn, operation, query, data,
                                      creds, headers)

        # --- CRM / ERP / commerce concrete builders
        if provider == "hubspot":
            root = f"{base}/crm/v3/objects"
            if operation == "ping":
                return set_("GET", f"{root}/contacts",
                            params={"limit": 1})
            if operation == "search_contacts":
                if not q:
                    return set_("GET", f"{root}/contacts", params={
                        "limit": 100, "properties":
                        "firstname,lastname,email,phone,company"})
                return set_("POST", f"{root}/contacts/search", {
                    "filterGroups": [{"filters": [
                        {"propertyName": "email", "operator": "CONTAINS_TOKEN",
                         "value": q}]}],
                    "properties": ["firstname", "lastname", "email",
                                   "phone", "company"], "limit": 100})
            if operation == "create_lead":
                return set_("POST", f"{root}/contacts",
                            {"properties": _hubspot_contact(data)})
            if operation == "push_task":
                return set_("POST", f"{root}/tasks", {"properties": {
                    "hs_task_subject": data.get("title") or "Task",
                    "hs_task_body": data.get("notes") or "",
                    "hs_task_status": "NOT_STARTED",
                    "hs_task_type": "TODO",
                    **({"hs_timestamp": data["due_date"]}
                       if data.get("due_date") else {})}})
            if operation == "sync_contacts":
                return set_("GET", f"{root}/contacts", params={
                    "limit": 100, "properties":
                    "firstname,lastname,email,phone,company"})
            if operation == "sync_deals":
                return set_("GET", f"{root}/deals", params={
                    "limit": 100,
                    "properties": "dealname,amount,dealstage"})
        if provider == "zoho_crm":
            root = f"{base}/crm/v6"
            if operation == "ping":
                return set_("GET", f"{root}/Contacts",
                            params={"per_page": 1})
            if operation == "search_contacts":
                return set_("GET", f"{root}/Contacts/search",
                            params={"word": q} if q else {"per_page": 100})
            if operation == "create_lead":
                return set_("POST", f"{root}/Leads", {"data": [{
                    "Last_Name": _last_name(data), "First_Name":
                    _first_name(data), "Company": data.get("company", ""),
                    "Email": data.get("email", ""),
                    "Phone": data.get("phone", "")}]})
            if operation == "push_task":
                return set_("POST", f"{root}/Tasks", {"data": [{
                    "Subject": data.get("title") or "Task",
                    "Due_Date": data.get("due_date") or None,
                    "Status": "Not Started",
                    "Description": data.get("notes") or ""}]})
            if operation == "sync_contacts":
                return set_("GET", f"{root}/Contacts",
                            params={"per_page": 100})
            if operation == "sync_deals":
                return set_("GET", f"{root}/Deals",
                            params={"per_page": 100})
        if provider == "erpnext":
            root = f"{base}/api/resource"
            if operation == "ping":
                return set_("GET", f"{base}/api/method/frappe.auth."
                                   "get_logged_user")
            if operation == "search_contacts":
                params = {"limit_page_length": 100, "fields":
                          '["name","first_name","last_name","email_id",'
                          '"mobile_no","company_name"]'}
                if q:
                    params["filters"] = json.dumps(
                        [["Contact", "email_id", "like", f"%{q}%"]])
                return set_("GET", f"{root}/Contact", params=params)
            if operation == "create_lead":
                return set_("POST", f"{root}/Lead", {
                    "lead_name": data.get("name") or _last_name(data),
                    "company_name": data.get("company", ""),
                    "email_id": data.get("email", ""),
                    "mobile_no": data.get("phone", "")})
            if operation == "push_task":
                return set_("POST", f"{root}/ToDo", {
                    "description": data.get("title") or "Task",
                    "date": data.get("due_date") or None,
                    "status": "Open"})
            if operation == "sync_contacts":
                return set_("GET", f"{root}/Contact",
                            params={"limit_page_length": 100})
            if operation == "sync_deals":
                return set_("GET", f"{root}/Opportunity",
                            params={"limit_page_length": 100})
        if provider == "pipedrive":
            if operation == "ping":
                return set_("GET", f"{base}/v1/users/me")
            if operation == "search_contacts":
                if q:
                    return set_("GET", f"{base}/v1/persons/search",
                                params={"term": q, "limit": 100})
                return set_("GET", f"{base}/v1/persons",
                            params={"limit": 100})
            if operation == "create_lead":
                body = {"name": data.get("name") or "Lead"}
                if data.get("email"):
                    body["email"] = [{"value": data["email"],
                                      "primary": True}]
                if data.get("phone"):
                    body["phone"] = [{"value": data["phone"],
                                      "primary": True}]
                if data.get("company"):
                    body["org_name"] = data["company"]
                return set_("POST", f"{base}/v1/persons", body)
            if operation == "push_task":
                return set_("POST", f"{base}/v1/activities", {
                    "subject": data.get("title") or "Task",
                    "type": "task", "due_date": data.get("due_date"),
                    "note": data.get("notes") or ""})
            if operation == "sync_contacts":
                return set_("GET", f"{base}/v1/persons",
                            params={"limit": 100})
            if operation == "sync_deals":
                return set_("GET", f"{base}/v1/deals",
                            params={"limit": 100})
        if provider == "salesforce":
            root = f"{base}/services/data/v60.0"
            contact_fields = "Id,Name,Account.Name,Email,Phone"
            if operation == "ping":
                return set_("GET", f"{root}/query",
                            params={"q": "SELECT Id FROM Contact LIMIT 1"})
            if operation in ("search_contacts", "sync_contacts"):
                soql = f"SELECT {contact_fields} FROM Contact"
                if operation == "search_contacts" and q:
                    safe = q.replace("\\", "\\\\").replace("'", "\\'")
                    soql += (f" WHERE Name LIKE '%{safe}%' "
                             f"OR Email LIKE '%{safe}%'")
                return set_("GET", f"{root}/query",
                            params={"q": soql + " LIMIT 100"})
            if operation == "create_lead":
                return set_("POST", f"{root}/sobjects/Lead", {
                    "FirstName": _first_name(data),
                    "LastName": _last_name(data),
                    "Company": data.get("company") or "Unknown",
                    "Email": data.get("email", ""),
                    "Phone": data.get("phone", "")})
            if operation == "push_task":
                return set_("POST", f"{root}/sobjects/Task", {
                    "Subject": data.get("title") or "Task",
                    "ActivityDate": data.get("due_date"),
                    "Status": "Not Started",
                    "Description": data.get("notes") or ""})
            if operation == "sync_deals":
                return set_("GET", f"{root}/query", params={"q":
                    "SELECT Id,Name,Account.Name,Amount,StageName "
                    "FROM Opportunity LIMIT 100"})
        if provider == "shopify":
            root = f"{base}/admin/api/2024-10"
            if operation == "ping":
                return set_("GET", f"{root}/shop.json")
            if operation in ("search_contacts", "sync_contacts"):
                params = {"limit": 100}
                if q:
                    params["query"] = q
                return set_("GET", f"{root}/customers/search.json"
                            if q else f"{root}/customers.json",
                            params=params)
            if operation == "create_lead":
                return set_("POST", f"{root}/customers.json",
                            {"customer": {
                                "first_name": _first_name(data),
                                "last_name": _last_name(data),
                                "email": data.get("email", ""),
                                "phone": data.get("phone", "")}})
            if operation == "sync_deals":
                return set_("GET", f"{root}/orders.json",
                            params={"limit": 100, "status": "any"})
        if provider == "wordpress_woocommerce":
            root = f"{base}/wp-json/wc/v3"
            if operation == "ping":
                return set_("GET", f"{root}/customers",
                            params={"per_page": 1})
            if operation in ("search_contacts", "sync_contacts"):
                params = {"per_page": 100}
                if q:
                    params["search"] = q
                return set_("GET", f"{root}/customers", params=params)
            if operation == "create_lead":
                return set_("POST", f"{root}/customers", {
                    "email": data.get("email", ""),
                    "first_name": _first_name(data),
                    "last_name": _last_name(data),
                    "billing": {"company": data.get("company", ""),
                                "phone": data.get("phone", "")}})
            if operation == "sync_deals":
                return set_("GET", f"{root}/orders",
                            params={"per_page": 100})

        # --- generic REST fallbacks (Freshsales/SuiteCRM/EspoCRM/…)
        generic = {
            "freshsales": ("/contacts", "/leads", "/tasks", "/deals"),
            "suitecrm": ("/Api/V8/module/Contacts",
                         "/Api/V8/module/Leads",
                         "/Api/V8/module/Tasks",
                         "/Api/V8/module/Opportunities"),
            "espocrm": ("/api/v1/Contact", "/api/v1/Lead",
                        "/api/v1/Task", "/api/v1/Opportunity"),
            "google_workspace": ("/drive/v3/files", None, None, None),
            "nextcloud": (None, None, None, None),
        }
        if provider in generic:
            contacts_p, leads_p, tasks_p, deals_p = generic[provider]
            if operation == "ping":
                path = contacts_p or "/"
                return set_("GET", f"{base}{path}",
                            params={"per_page": 1})
            if operation in ("search_contacts", "sync_contacts") \
                    and contacts_p:
                params = {"per_page": 100}
                if q:
                    params["search"] = q
                return set_("GET", f"{base}{contacts_p}", params=params)
            if operation == "create_lead" and leads_p:
                return set_("POST", f"{base}{leads_p}", {
                    "name": data.get("name", ""),
                    "company": data.get("company", ""),
                    "email": data.get("email", ""),
                    "phone": data.get("phone", "")})
            if operation == "push_task" and tasks_p:
                return set_("POST", f"{base}{tasks_p}", {
                    "title": data.get("title") or "Task",
                    "name": data.get("title") or "Task",
                    "due_date": data.get("due_date"),
                    "description": data.get("notes") or ""})
            if operation == "sync_deals" and deals_p:
                return set_("GET", f"{base}{deals_p}",
                            params={"per_page": 100})
        raise IntegrationError(
            f"{_CATALOG_BY_ID[provider]['name']} does not support "
            f"{operation} via this adapter")

    def _build_custom(self, conn, operation, query, data, creds, headers):
        cfg = validate_custom_rest_config(conn.get("config", {}))
        endpoint_name = data.pop("_endpoint", None) or operation
        spec_cfg = cfg["endpoints"].get(endpoint_name)
        if spec_cfg is None:
            raise IntegrationError(
                f"Custom REST endpoint not mapped: {endpoint_name!r} "
                f"(mapped: {', '.join(sorted(cfg['endpoints']))})")
        values = {**data, "query": query, "q": query}
        path = re.sub(r"\{([\w\-]+)\}",
                      lambda m: urllib.parse.quote(
                          str(values.get(m.group(1), "")), safe=""),
                      spec_cfg["path"])
        params = _apply_mapping(spec_cfg.get("query_mapping"), values) \
            or None
        if operation == "search_contacts" and query and not params:
            params = {"q": query}
        body = None
        if spec_cfg["method"] not in ("GET", "DELETE"):
            body = _apply_mapping(spec_cfg.get("body_mapping"), values) \
                if spec_cfg.get("body_mapping") else dict(data)
        hdrs = {**headers, **(spec_cfg.get("headers") or {})}
        return {"method": spec_cfg["method"],
                "url": cfg["base_url"] + path, "headers": hdrs,
                "json": body, "params": params,
                "_secrets": [v for v in creds.values() if v]}

    def build_request(self, conn, operation, query="", data=None):
        """Redacted request preview (auth values replaced with ***)."""
        row = self._find_connection(conn)
        if row["provider"] == "odoo":
            spec = self._odoo_spec(row, operation, query, data or {})
        else:
            spec = self._build(row, operation, query, data)
        secrets_ = spec.pop("_secrets", [])
        out = copy.deepcopy(spec)
        out["url"] = _redact(out["url"], secrets_)
        out["headers"] = {
            k: ("***" if _SECRET_LIKE.search(k) else v)
            for k, v in out["headers"].items()}
        return out

    def _execute(self, conn, operation, query="", data=None):
        if not conn.get("enabled", True):
            raise IntegrationError("Connection is disabled")
        if conn["provider"] == "odoo":
            return self._odoo_execute(conn, operation, query, data or {})
        spec = self._build(conn, operation, query, data)
        secrets_ = spec.pop("_secrets", [])
        return self._request(spec["method"], spec["url"],
                             headers=spec["headers"],
                             json_body=spec["json"],
                             params=spec["params"],
                             secret_values=secrets_)

    # -- Odoo JSON-RPC (authenticate, then execute_kw) -------------------
    def _odoo_spec(self, conn, operation, query, data):
        cfg, creds = conn.get("config", {}), self._credentials_for(conn)
        base = str(cfg.get("base_url") or "").rstrip("/")
        model, method, args, kwargs = _odoo_call_args(
            operation, query, data)
        return {"method": "POST", "url": f"{base}/jsonrpc",
                "headers": {"Content-Type": "application/json"},
                "json": {"jsonrpc": "2.0", "method": "call", "id": 1,
                         "params": {"service": "object",
                                    "method": "execute_kw",
                                    "args": [cfg.get("db"), "<uid>",
                                             "***", model, method,
                                             args, kwargs]}},
                "params": None,
                "_secrets": [v for v in creds.values() if v]}

    def _odoo_execute(self, conn, operation, query, data):
        cfg, creds = conn.get("config", {}), self._credentials_for(conn)
        base = str(cfg.get("base_url") or "").rstrip("/")
        if not base or not cfg.get("db") or not cfg.get("username"):
            raise IntegrationError(
                "Odoo needs base_url, db and username in config")
        secret_values = [v for v in creds.values() if v]
        api_key = creds.get("api_key") or ""

        def rpc(service, method, args):
            _, payload = self._request(
                "POST", f"{base}/jsonrpc",
                headers={"Content-Type": "application/json"},
                json_body={"jsonrpc": "2.0", "method": "call", "id": 1,
                           "params": {"service": service,
                                      "method": method, "args": args}},
                secret_values=secret_values)
            if isinstance(payload, dict) and payload.get("error"):
                message = _dig(payload, "error.data.message") \
                    or _dig(payload, "error.message") or "Odoo error"
                raise IntegrationError(_redact(message, secret_values))
            return payload.get("result") if isinstance(payload, dict) \
                else payload

        uid = rpc("common", "authenticate",
                  [cfg["db"], cfg["username"], api_key, {}])
        if not uid:
            raise IntegrationError(
                "Odoo authentication failed (check db, username, "
                "API key)")
        if operation == "ping":
            return 200, {"uid": uid}
        model, method, args, kwargs = _odoo_call_args(
            operation, query, data)
        result = rpc("object", "execute_kw",
                     [cfg["db"], uid, api_key, model, method, args,
                      kwargs])
        return 200, result

    # ---------------------------------------------------- adapter methods
    def test_connection(self, connection_id):
        conn = self._find_connection(connection_id)
        try:
            status, _ = self._execute(conn, "ping")
            result = {"ok": True, "connection_id": conn["id"],
                      "provider": conn["provider"],
                      "status_code": status, "tested_at": _now()}
            conn.update(last_test_at=result["tested_at"],
                        last_test_status="ok", last_error="")
        except IntegrationError as exc:
            result = {"ok": False, "connection_id": conn["id"],
                      "provider": conn["provider"], "error": str(exc),
                      "tested_at": _now()}
            conn.update(last_test_at=result["tested_at"],
                        last_test_status="error", last_error=str(exc))
        with self._lock:
            self._save("connections")
        self._sync_log("test", conn["id"], conn["provider"],
                       result["ok"],
                       result.get("error", "ping ok"))
        result["health"] = self.get_connection(conn["id"])["health"]
        return result

    def search_contacts(self, conn, query=""):
        row = self._find_connection(conn)
        _, payload = self._execute(row, "search_contacts",
                                   query=query or "")
        contacts = [map_contact(r) for r in _extract_rows(payload)]
        if row["provider"] == "salesforce":
            contacts = [_salesforce_contact(r)
                        for r in _extract_rows(payload)]
        return {"connection_id": row["id"], "provider": row["provider"],
                "contacts": contacts, "count": len(contacts)}

    def create_lead(self, conn, data):
        row = self._find_connection(conn)
        data = dict(data or {})
        if not (data.get("name") or data.get("email")):
            raise IntegrationError("A lead needs at least a name or email")
        status, payload = self._execute(row, "create_lead", data=data)
        external_id = _external_id(payload)
        self._sync_log("create_lead", row["id"], row["provider"], True,
                       f"lead created ({external_id or 'no id'})")
        return {"created": True, "connection_id": row["id"],
                "provider": row["provider"], "status_code": status,
                "external_id": external_id,
                "contact": {k: data.get(k, "") for k in
                            ("name", "company", "email", "phone")}}

    def push_task(self, conn, data):
        row = self._find_connection(conn)
        data = dict(data or {})
        if not data.get("title"):
            raise IntegrationError("A task needs a title")
        status, payload = self._execute(row, "push_task", data=data)
        external_id = _external_id(payload)
        self._sync_log("push_task", row["id"], row["provider"], True,
                       f"task pushed ({external_id or 'no id'})")
        return {"pushed": True, "connection_id": row["id"],
                "provider": row["provider"], "status_code": status,
                "external_id": external_id, "title": data["title"]}

    def sync_contacts(self, conn):
        row = self._find_connection(conn)
        try:
            _, payload = self._execute(row, "sync_contacts")
        except IntegrationError as exc:
            self._sync_log("sync_contacts", row["id"], row["provider"],
                           False, str(exc))
            raise
        rows = _extract_rows(payload)
        contacts = [_salesforce_contact(r) if row["provider"]
                    == "salesforce" else map_contact(r) for r in rows]
        return self._finish_sync(row, "sync_contacts",
                                 {"contacts": contacts})

    def sync_deals(self, conn):
        row = self._find_connection(conn)
        try:
            _, payload = self._execute(row, "sync_deals")
        except IntegrationError as exc:
            self._sync_log("sync_deals", row["id"], row["provider"],
                           False, str(exc))
            raise
        rows = _extract_rows(payload)
        deals = [_salesforce_deal(r) if row["provider"] == "salesforce"
                 else map_deal(r) for r in rows]
        return self._finish_sync(row, "sync_deals", {"deals": deals})

    def _finish_sync(self, row, kind, payload):
        items = next(iter(payload.values()))
        with self._lock:
            row["last_sync_at"] = _now()
            self._save("connections")
        self._sync_log(kind, row["id"], row["provider"], True,
                       f"{len(items)} row(s) mapped; coordinator "
                       "persists", count=len(items))
        return {"connection_id": row["id"], "provider": row["provider"],
                "count": len(items), "synced_at": row["last_sync_at"],
                **payload}

    def execute_custom(self, conn, endpoint_name, data=None, params=None):
        """Run a mapped Custom REST endpoint by name."""
        row = self._find_connection(conn)
        if row["provider"] != "custom_rest":
            raise IntegrationError(
                "execute_custom needs a Custom REST connection")
        merged = {**(params or {}), **(data or {}),
                  "_endpoint": endpoint_name}
        status, payload = self._execute(row, endpoint_name, data=merged)
        return {"ok": True, "endpoint": endpoint_name,
                "status_code": status, "data": payload}

    # ------------------------------------------------- outbound webhooks
    @staticmethod
    def _validate_events(events):
        if events is None:
            return ["*"]
        if isinstance(events, str):
            events = [events]
        clean = []
        for event in events or []:
            event = str(event).strip().lower()
            base = event.split(".")[0].rstrip("*")
            if event != "*" and base not in EVENTS:
                raise IntegrationError(
                    f"Unknown event {event!r}; use one of "
                    + ", ".join(EVENTS) + " (optionally .action) or *")
            if not re.fullmatch(r"(\*|[a-z]+(\.[a-z0-9_\-]+)?|\*)",
                                event):
                raise IntegrationError(f"Bad event name: {event!r}")
            clean.append(event)
        return clean or ["*"]

    @staticmethod
    def _validate_url(url, what="Webhook URL"):
        url = str(url or "").strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise IntegrationError(f"{what} must be an http(s) URL")
        if parsed.username or parsed.password:
            raise IntegrationError(
                f"{what} must not embed credentials; use the secret")
        return url

    def _public_webhook_out(self, hook):
        out = {k: copy.deepcopy(v) for k, v in hook.items()
               if k != "secret"}
        out["has_secret"] = bool(hook.get("secret_name")) and \
            self._has_secret(hook["secret_name"])
        return out

    def create_webhook_out(self, payload):
        payload = dict(payload or {})
        hook = {"id": _id("who"),
                "name": str(payload.get("name") or "Webhook"),
                "url": self._validate_url(payload.get("url")),
                "events": self._validate_events(payload.get("events")),
                "enabled": bool(payload.get("enabled", True)),
                "max_retries": _clamp_retries(payload.get("max_retries")),
                "secret_name": str(payload.get("secret_name") or ""),
                "created_at": _now(), "updated_at": _now()}
        secret_value = payload.get("secret")
        if secret_value:
            hook["secret_name"] = hook["secret_name"] or \
                f"webhook-out-{hook['id']}-secret"
            self._set_secret(hook["secret_name"], secret_value)
        with self._lock:
            self._data["webhooks_out"].append(hook)
            self._save("webhooks_out")
        return self._public_webhook_out(hook)

    def list_webhooks_out(self):
        return [self._public_webhook_out(h)
                for h in self._data["webhooks_out"]]

    def _find_webhook_out(self, hook_id):
        for row in self._data["webhooks_out"]:
            if row["id"] == hook_id:
                return row
        raise IntegrationError(f"Outbound webhook not found: {hook_id!r}")

    def get_webhook_out(self, hook_id):
        return self._public_webhook_out(self._find_webhook_out(hook_id))

    def update_webhook_out(self, hook_id, payload):
        payload = dict(payload or {})
        hook = self._find_webhook_out(hook_id)
        if "url" in payload:
            hook["url"] = self._validate_url(payload["url"])
        if "events" in payload:
            hook["events"] = self._validate_events(payload["events"])
        if "name" in payload:
            hook["name"] = str(payload["name"])
        if "enabled" in payload:
            hook["enabled"] = bool(payload["enabled"])
        if "max_retries" in payload:
            hook["max_retries"] = _clamp_retries(payload["max_retries"])
        if payload.get("secret_name"):
            hook["secret_name"] = str(payload["secret_name"])
        if payload.get("secret"):
            hook["secret_name"] = hook["secret_name"] or \
                f"webhook-out-{hook['id']}-secret"
            self._set_secret(hook["secret_name"], payload["secret"])
        hook["updated_at"] = _now()
        with self._lock:
            self._save("webhooks_out")
        return self._public_webhook_out(hook)

    def delete_webhook_out(self, hook_id):
        hook = self._find_webhook_out(hook_id)
        deleted = self._delete_secret(hook["secret_name"]) \
            if hook.get("secret_name", "").startswith("webhook-out-") \
            else False
        with self._lock:
            self._data["webhooks_out"] = [
                h for h in self._data["webhooks_out"]
                if h["id"] != hook["id"]]
            self._save("webhooks_out")
        return {"deleted": True, "id": hook["id"],
                "secret_deleted": deleted}

    @staticmethod
    def _event_matches(events, event):
        for pattern in events or []:
            if pattern == "*" or pattern == event:
                return True
            if "." not in pattern and event.startswith(pattern + "."):
                return True
        return False

    def emit(self, event, payload=None):
        """Deliver ``event`` to every enabled matching webhook."""
        event = str(event or "").strip().lower()
        self._validate_events([event])
        deliveries = []
        for hook in list(self._data["webhooks_out"]):
            if hook.get("enabled", True) and \
                    self._event_matches(hook.get("events"), event):
                deliveries.append(self._deliver(hook, event, payload))
        return deliveries

    def test_ping(self, hook_id):
        hook = self._find_webhook_out(hook_id)
        return self._deliver(hook, "ping",
                             {"message": "LocalBotz test ping"})

    def _deliver(self, hook, event, payload):
        delivery_id = _id("dlv")
        envelope = {"id": delivery_id, "event": event, "at": _now(),
                    "data": payload or {}}
        body = json.dumps(envelope, ensure_ascii=False,
                          sort_keys=True).encode("utf-8")
        secret = self._get_secret(hook.get("secret_name")) \
            if hook.get("secret_name") else None
        headers = {"Content-Type": "application/json",
                   "X-LocalBotz-Event": event,
                   "X-LocalBotz-Delivery": delivery_id}
        if secret:
            headers["X-LocalBotz-Signature"] = \
                "sha256=" + sign_payload(secret, body)
        max_attempts = 1 + _clamp_retries(hook.get("max_retries", 2))
        attempts, status_code, error = 0, None, ""
        while attempts < max_attempts:
            attempts += 1
            try:
                resp = self._http("POST", hook["url"], headers=headers,
                                  json=envelope, params=None, timeout=15)
                status_code, _, _ = _normalise_response(resp)
                error = "" if status_code < 400 else \
                    f"HTTP {status_code}"
            except Exception as exc:  # network error -> retryable
                status_code, error = None, _redact(exc, [secret])
            if not error:
                break
            retryable = status_code is None or status_code >= 500 \
                or status_code == 429
            if not retryable or attempts >= max_attempts:
                break
            self._sleep(min(0.5 * (2 ** (attempts - 1)), 8.0))
        entry = {"id": delivery_id, "direction": "out",
                 "webhook_id": hook["id"], "event": event,
                 "url": hook["url"],
                 "status": "delivered" if not error else "failed",
                 "attempts": attempts, "status_code": status_code,
                 "signed": bool(secret), "error": error,
                 "payload": _redact_obj(payload or {}), "at": _now()}
        self._append_log("deliveries", entry)
        return copy.deepcopy(entry)

    def list_deliveries(self, limit=100, direction=None):
        rows = self._data["deliveries"]
        if direction:
            rows = [r for r in rows if r.get("direction") == direction]
        return copy.deepcopy(rows[-max(1, int(limit)):][::-1])

    def list_sync_log(self, limit=100):
        rows = self._data["sync_log"]
        return copy.deepcopy(rows[-max(1, int(limit)):][::-1])

    # -------------------------------------------------- inbound webhooks
    def _public_webhook_in(self, hook):
        out = {k: copy.deepcopy(v) for k, v in hook.items()
               if k not in ("token_hash", "token", "secret")}
        out["has_token"] = bool(hook.get("token_hash"))
        out["url_path"] = f"/webhooks/in/{hook['id']}"
        out["warning"] = LAN_WARNING
        return out

    def create_webhook_in(self, payload):
        payload = dict(payload or {})
        action = str(payload.get("action") or "create_task")
        if action not in INBOUND_ACTIONS:
            raise IntegrationError(
                "action must be one of " + ", ".join(INBOUND_ACTIONS))
        mapping = payload.get("mapping") or {}
        if not isinstance(mapping, dict):
            raise IntegrationError("mapping must be an object of "
                                   "{target_field: source.path}")
        token = _secrets.token_urlsafe(32)
        hook = {"id": _id("whi"),
                "name": str(payload.get("name") or "Inbound webhook"),
                "action": action, "mapping": copy.deepcopy(mapping),
                "enabled": bool(payload.get("enabled", True)),
                "token_hash": hashlib.sha256(
                    token.encode()).hexdigest(),
                "created_at": _now(), "updated_at": _now(),
                "last_received_at": None, "receive_count": 0}
        with self._lock:
            self._data["webhooks_in"].append(hook)
            self._save("webhooks_in")
        out = self._public_webhook_in(hook)
        out["token"] = token  # shown once; only the hash is stored
        return out

    def list_webhooks_in(self):
        return [self._public_webhook_in(h)
                for h in self._data["webhooks_in"]]

    def _find_webhook_in(self, hook_id):
        for row in self._data["webhooks_in"]:
            if row["id"] == hook_id:
                return row
        raise IntegrationError(f"Inbound webhook not found: {hook_id!r}")

    def get_webhook_in(self, hook_id):
        return self._public_webhook_in(self._find_webhook_in(hook_id))

    def update_webhook_in(self, hook_id, payload):
        payload = dict(payload or {})
        hook = self._find_webhook_in(hook_id)
        if "action" in payload:
            if payload["action"] not in INBOUND_ACTIONS:
                raise IntegrationError(
                    "action must be one of " + ", ".join(INBOUND_ACTIONS))
            hook["action"] = payload["action"]
        if "mapping" in payload:
            if not isinstance(payload["mapping"], dict):
                raise IntegrationError("mapping must be an object")
            hook["mapping"] = copy.deepcopy(payload["mapping"])
        if "name" in payload:
            hook["name"] = str(payload["name"])
        if "enabled" in payload:
            hook["enabled"] = bool(payload["enabled"])
        hook["updated_at"] = _now()
        with self._lock:
            self._save("webhooks_in")
        return self._public_webhook_in(hook)

    def rotate_webhook_in_token(self, hook_id):
        hook = self._find_webhook_in(hook_id)
        token = _secrets.token_urlsafe(32)
        hook["token_hash"] = hashlib.sha256(token.encode()).hexdigest()
        hook["updated_at"] = _now()
        with self._lock:
            self._save("webhooks_in")
        out = self._public_webhook_in(hook)
        out["token"] = token
        return out

    def delete_webhook_in(self, hook_id):
        hook = self._find_webhook_in(hook_id)
        with self._lock:
            self._data["webhooks_in"] = [
                h for h in self._data["webhooks_in"]
                if h["id"] != hook["id"]]
            self._save("webhooks_in")
        return {"deleted": True, "id": hook["id"]}

    def handle_inbound(self, hook_id, token, payload):
        """Verify + map an inbound call -> {"action", "data"}.

        The coordinator performs the action (create task/lead/...).
        Raises IntegrationError on unknown/disabled hook or bad token.
        """
        hook = self._find_webhook_in(hook_id)
        payload = payload if isinstance(payload, dict) else \
            {"value": payload}
        given = hashlib.sha256(str(token or "").encode()).hexdigest()
        ok = bool(token) and hmac.compare_digest(
            given, hook.get("token_hash", ""))
        if not hook.get("enabled", True) or not ok:
            reason = "webhook disabled" if not hook.get("enabled", True) \
                else "invalid token"
            self._append_log("deliveries", {
                "id": _id("dlv"), "direction": "in",
                "webhook_id": hook["id"], "event": hook["action"],
                "status": "rejected", "error": reason, "at": _now(),
                "payload": _redact_obj(payload)})
            self._sync_log("webhook_in", "", "webhook_in", False,
                           f"{hook['name']}: {reason}")
            raise IntegrationError(f"Inbound webhook rejected: {reason}")
        data = _apply_mapping(hook.get("mapping"), payload)
        if not data:
            data = _default_inbound_data(hook["action"], payload)
        _validate_inbound_data(hook["action"], data)
        with self._lock:
            hook["last_received_at"] = _now()
            hook["receive_count"] = int(hook.get("receive_count", 0)) + 1
            self._save("webhooks_in")
        self._append_log("deliveries", {
            "id": _id("dlv"), "direction": "in",
            "webhook_id": hook["id"], "event": hook["action"],
            "status": "accepted", "error": "", "at": _now(),
            "payload": _redact_obj(payload)})
        self._sync_log("webhook_in", "", "webhook_in", True,
                       f"{hook['name']}: {hook['action']}")
        return {"action": hook["action"], "data": data,
                "webhook_id": hook["id"], "webhook_name": hook["name"]}

    # ------------------------------------------------------------ status
    def status(self):
        connections = self.list_connections()
        hooks_out = self.list_webhooks_out()
        hooks_in = self.list_webhooks_in()
        warnings = []
        if any(h.get("enabled", True) for h in hooks_in):
            warnings.append(LAN_WARNING)
        for hook in hooks_out:
            if hook.get("enabled", True) and not hook["has_secret"]:
                warnings.append(
                    f"Outbound webhook '{hook['name']}' is unsigned "
                    "(no signing secret set).")
            if hook.get("url", "").startswith("http://") and \
                    "localhost" not in hook["url"] and \
                    "127.0.0.1" not in hook["url"]:
                warnings.append(
                    f"Outbound webhook '{hook['name']}' uses plain "
                    "http; payloads are not encrypted in transit.")
        deliveries = self._data["deliveries"]
        return {
            "catalog_count": len(CATALOG),
            "connections": connections,
            "connection_count": len(connections),
            "connected_count": sum(
                1 for c in connections
                if c["health"]["status"] == "connected"),
            "webhooks_out": hooks_out,
            "webhooks_in": hooks_in,
            "events": list(EVENTS),
            "inbound_actions": list(INBOUND_ACTIONS),
            "deliveries": self.list_deliveries(limit=20),
            "delivery_counts": {
                s: sum(1 for d in deliveries if d.get("status") == s)
                for s in ("delivered", "failed", "accepted",
                          "rejected")},
            "sync_log": self.list_sync_log(limit=20),
            "warnings": warnings,
            "lan_warning": LAN_WARNING,
        }

    # --------------------------------------------------------------- MCP
    def mcp_tools(self):
        tools = [
            ("integrations_list",
             "List the integration catalog, connections (with health; "
             "secrets are never shown) and webhooks.",
             {"type": "object", "properties": {}}),
            ("crm_search_contacts",
             "Search contacts on a connected CRM by name/email.",
             {"type": "object", "properties": {
                 "connection_id": {"type": "string"},
                 "query": {"type": "string"}},
              "required": ["connection_id"]}),
            ("crm_create_lead",
             "Create a lead/contact on a connected CRM.",
             {"type": "object", "properties": {
                 "connection_id": {"type": "string"},
                 "name": {"type": "string"},
                 "company": {"type": "string"},
                 "email": {"type": "string"},
                 "phone": {"type": "string"}},
              "required": ["connection_id"]}),
            ("webhook_send",
             "Send an outbound webhook event. Requires approved=true "
             "(the user must approve sending data out).",
             {"type": "object", "properties": {
                 "event": {"type": "string", "enum": list(EVENTS)},
                 "payload": {"type": "object"},
                 "webhook_id": {"type": "string"},
                 "approved": {"type": "boolean"}},
              "required": ["event", "approved"]}),
        ]
        return [{"name": name, "description": desc,
                 "inputSchema": schema, "input_schema": schema}
                for name, desc, schema in tools]

    def call_tool(self, name, args=None):
        args = dict(args or {})
        if name == "integrations_list":
            status = self.status()
            return {"catalog": self.catalog(),
                    "connections": status["connections"],
                    "webhooks_out": status["webhooks_out"],
                    "webhooks_in": status["webhooks_in"],
                    "warnings": status["warnings"]}
        if name == "crm_search_contacts":
            return self.search_contacts(
                args.get("connection_id"), args.get("query") or "")
        if name == "crm_create_lead":
            return self.create_lead(args.get("connection_id"), {
                k: args.get(k, "") for k in
                ("name", "company", "email", "phone")})
        if name == "webhook_send":
            if args.get("approved") is not True:
                raise IntegrationError(
                    "webhook_send requires approved=true from the user "
                    "before data leaves this machine")
            event = str(args.get("event") or "")
            payload = args.get("payload") or {}
            if args.get("webhook_id"):
                hook = self._find_webhook_out(args["webhook_id"])
                self._validate_events([event])
                return {"deliveries": [self._deliver(hook, event,
                                                     payload)]}
            return {"deliveries": self.emit(event, payload)}
        raise IntegrationError(f"Unknown integrations tool: {name}")


# ---------------------------------------------------------------- helpers


def _clamp_retries(value):
    try:
        return max(0, min(5, int(value)))
    except (TypeError, ValueError):
        return 2


def _task_text(data):
    title = data.get("title") or "Task"
    bits = [str(title)]
    if data.get("due_date"):
        bits.append(f"due {data['due_date']}")
    if data.get("notes"):
        bits.append(str(data["notes"]))
    return " — ".join(bits)


def _first_name(data):
    parts = str(data.get("name") or "").split()
    return parts[0] if parts else ""


def _last_name(data):
    parts = str(data.get("name") or "").split()
    return " ".join(parts[1:]) if len(parts) > 1 else \
        (parts[0] if parts else "Lead")


def _hubspot_contact(data):
    return {"firstname": _first_name(data),
            "lastname": _last_name(data),
            "email": data.get("email", ""),
            "phone": data.get("phone", ""),
            "company": data.get("company", "")}


def _external_id(payload):
    if isinstance(payload, (int, str)) and str(payload):
        return str(payload)
    if isinstance(payload, dict):
        direct = _first(payload, ("id", "Id", "ID"))
        if direct not in (None, ""):
            return str(direct)
        for key in ("data", "customer", "person", "result", "details"):
            nested = payload.get(key)
            if isinstance(nested, dict):
                found = _external_id(nested)
                if found:
                    return found
            if isinstance(nested, list) and nested:
                found = _external_id(nested[0])
                if found:
                    return found
        details = _dig(payload, "data.details.id")
        if details:
            return str(details)
    return ""


def _salesforce_contact(row):
    account = row.get("Account") if isinstance(row, dict) else None
    return {"name": _as_text(row.get("Name")),
            "company": _as_text(account.get("Name"))
            if isinstance(account, dict) else "",
            "email": _as_text(row.get("Email")),
            "phone": _as_text(row.get("Phone")),
            "external_id": _as_text(row.get("Id"))}


def _salesforce_deal(row):
    account = row.get("Account") if isinstance(row, dict) else None
    title = _as_text(row.get("Name"))
    company = _as_text(account.get("Name")) \
        if isinstance(account, dict) else ""
    return {"client": company or title,
            "amount": _amount(row.get("Amount")),
            "status": _as_text(row.get("StageName")),
            "external_id": _as_text(row.get("Id")), "title": title}


def _odoo_call_args(operation, query, data):
    """(model, method, args, kwargs) for Odoo execute_kw."""
    fields_partner = ["name", "email", "phone", "parent_name",
                      "company_name"]
    if operation in ("search_contacts", "sync_contacts"):
        domain = []
        if operation == "search_contacts" and query:
            domain = ["|", ["name", "ilike", query],
                      ["email", "ilike", query]]
        return ("res.partner", "search_read", [domain],
                {"fields": fields_partner, "limit": 100})
    if operation == "create_lead":
        return ("crm.lead", "create", [{
            "name": data.get("name") or "Lead",
            "contact_name": data.get("name", ""),
            "partner_name": data.get("company", ""),
            "email_from": data.get("email", ""),
            "phone": data.get("phone", "")}], {})
    if operation == "push_task":
        return ("project.task", "create", [{
            "name": data.get("title") or "Task",
            "description": data.get("notes") or "",
            "date_deadline": data.get("due_date") or False}], {})
    if operation == "sync_deals":
        return ("crm.lead", "search_read", [[]],
                {"fields": ["name", "partner_name", "expected_revenue",
                            "stage_id"], "limit": 100})
    raise IntegrationError(f"Odoo does not support {operation}")


def _default_inbound_data(action, payload):
    if action == "create_lead":
        return {k: _as_text(_first(payload, (k, k.capitalize())))
                for k in ("name", "company", "email", "phone")
                if _first(payload, (k, k.capitalize()))}
    if action == "create_reminder":
        return {"title": _as_text(_first(
                    payload, ("title", "text", "name"))),
                "remind_at": _as_text(_first(
                    payload, ("remind_at", "due_date", "date"))),
                "client": _as_text(payload.get("client"))}
    if action == "create_note":
        return {"title": _as_text(_first(payload, ("title", "name"))),
                "body": _as_text(_first(
                    payload, ("body", "text", "notes", "content")))}
    return {"title": _as_text(_first(payload, ("title", "name",
                                                "subject"))),
            "notes": _as_text(_first(payload, ("notes", "body",
                                                "description"))),
            "due_date": _as_text(_first(payload, ("due_date", "date"))),
            "client": _as_text(payload.get("client"))}


def _validate_inbound_data(action, data):
    required = {"create_task": "title", "create_lead": "name",
                "create_reminder": "title", "create_note": "title"}
    field = required.get(action, "title")
    # A lead may be identified by email alone.
    if action == "create_lead" and data.get("email"):
        return
    if not str(data.get(field) or "").strip():
        raise IntegrationError(
            f"Inbound payload did not map to a {field} for {action}; "
            "check the webhook mapping")
