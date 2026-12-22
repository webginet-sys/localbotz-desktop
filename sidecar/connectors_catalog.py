#!/usr/bin/env python3
"""Connectors catalog — backend core (Webginet Team).

One browsable catalog of the services a LocalBotz agent can connect
to, with connect / test / disconnect, a per-connector permission
(ask / allow / deny) and the agent tools each connector exposes.

Honesty rule: ``adapter_status`` is ``"implemented"`` only where
``integrations.IntegrationStore`` really has an operation for the
provider today (its catalog + request builders are reused by import,
never copied).  Everything else is ``"setup_guide"``: the entry
carries official docs, the credential fields and setup steps, the
user may save credentials, but no connection is claimed, ``test``
reports the guide status instead of faking a pass, and its planned
tools are listed with ``available: False`` and refuse to run.

Connect state:
  * Implemented connectors delegate to ``IntegrationStore`` when one
    is available — passed in, reachable from the sidecar
    (``sidecar.integrations()`` / ``sidecar.integration_store``), or
    constructible because a sidecar / secret functions were given.
    Existing IntegrationStore connections for the provider are
    adopted (a ``_connector_id`` marker in config disambiguates).
  * Otherwise (and always for setup-guide entries) state lives in
    ``<data_dir>/connectors_catalog.json`` — non-secret config only.

Secrets go to the secret store only (``sidecar.store_secret`` or the
injected ``secret_setter``), under ``connector-catalog-<id>-<field>``
for catalog-owned entries and the IntegrationStore's own names for
implemented ones.  Secret values are never persisted in JSON, never
returned, and never echoed in errors; views expose ``has_secret``
flags + secret *names* only.  With no secret store available,
supplying a secret is refused rather than stored unsafely.

Permissions use ``permissions.PermissionStore`` (category
``"connectors"``) when available — passed in, reachable from the
sidecar, or constructed on the same data dir — else the catalog JSON
keeps them.  Tool-call gate: ``deny`` always blocks (even with
``approved=True``); a write needs approval unless the connector is
set to ``allow``; reads follow the same ask/allow/deny setting.
``approved=True`` is the user's one-time approval for an ``ask``.

Stdlib only.  Official APIs with the user's own credentials only —
no consumer-login pooling, no scraping.
"""

from __future__ import annotations

import copy
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

try:  # reuse the integrations catalog/adapters where they exist
    from integrations import CATALOG as _INTEGRATION_CATALOG
    from integrations import IntegrationError, IntegrationStore
except Exception:  # pragma: no cover - integrations.py ships alongside
    _INTEGRATION_CATALOG = ()
    IntegrationStore = None

    class IntegrationError(Exception):
        pass

try:
    from permissions import PermissionStore
except Exception:  # pragma: no cover
    PermissionStore = None

CATEGORIES = ("Productivity", "Communication", "Social",
              "CRM & Sales", "Files & Storage", "Developer",
              "E-commerce", "Finance")
AUTH_TYPES = ("oauth", "api_key", "token")
ADAPTER_STATUSES = ("implemented", "setup_guide")
PERMISSIONS = ("ask", "allow", "deny")

_INTEGRATIONS_BY_ID = {c["id"]: c for c in _INTEGRATION_CATALOG}
_SECRET_LIKE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|credential)",
    re.I)


class CatalogError(ValueError):
    """Plain, user-safe catalog failure (never carries secrets)."""


ConnectorsCatalogError = CatalogError


def _as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return None if value is None else bool(value)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _f(name, label, secret=False, required=False, placeholder=""):
    return {"name": name, "label": label, "secret": bool(secret),
            "required": bool(required), "placeholder": placeholder,
            "type": "password" if secret else "text"}


def _integration_fields(provider, drop=()):
    """Credential fields reused from integrations.py's catalog."""
    entry = _INTEGRATIONS_BY_ID.get(provider) or {}
    return [_f(f["name"], f["label"], f["secret"], f["required"],
               f.get("placeholder", ""))
            for f in entry.get("auth_fields", [])
            if f["name"] not in drop]


def _t(short, description, write, operation=None):
    """Agent tool spec. ``operation`` is the IntegrationStore method
    family it runs; ``None`` = planned only (setup guide)."""
    return {"short_name": short, "description": description,
            "write": bool(write), "operation": operation}


_CRM_TOOLS = [
    _t("search_contacts", "Search contacts by name or email.", False,
       "search_contacts"),
    _t("create_lead", "Create a lead/contact.", True, "create_lead"),
    _t("create_task", "Create a follow-up task.", True, "push_task"),
    _t("sync_contacts", "Pull contacts (office-shaped rows).", False,
       "sync_contacts"),
    _t("sync_deals", "Pull deals/opportunities.", False, "sync_deals"),
]
_SHOP_TOOLS = [
    _t("search_customers", "Search customers by name or email.", False,
       "search_contacts"),
    _t("create_customer", "Create a customer.", True, "create_lead"),
    _t("sync_orders", "Pull recent orders.", False, "sync_deals"),
]
_SEND_TOOL = [_t("send_message", "Send a message.", True, "push_task")]


def _e(cid, name, description, category, auth_type, scopes, docs_url,
       fields=None, provider=None, featured=False, hint="", tools=()):
    """One catalog entry. ``provider`` = integrations.py provider id;
    its presence (with a real adapter there) means implemented."""
    implemented = bool(provider) and provider in _INTEGRATIONS_BY_ID
    if fields is None:
        fields = _integration_fields(provider) if implemented else []
    steps = [
        f"Open the official {name} developer docs (docs_url) and "
        "create or open your own app / integration there.",
        hint or f"Create the {auth_type.replace('_', ' ')} credential "
                f"with only the scopes listed here.",
        "Paste the values into the fields below. Secrets go to the "
        "LocalBotz secret store and are never shown again.",
    ]
    if implemented:
        steps.append("Save, then run Test — LocalBotz pings the "
                     "official API and only then marks it connected.")
    else:
        steps.append("Save the setup. There is no live LocalBotz "
                     "adapter for this service yet, so it stays a "
                     "setup guide — nothing is claimed connected "
                     "until an adapter ships.")
    return {
        "id": cid, "name": name, "description": description,
        "category": category, "featured": bool(featured),
        "auth_type": auth_type, "scopes": list(scopes),
        "adapter_status": "implemented" if implemented
        else "setup_guide",
        "setup_steps": steps, "docs_url": docs_url,
        "fields": fields,
        "integration_provider": provider if implemented else None,
        "_tools": list(tools),
    }


# fmt: off
_CATALOG = (
    _e("gmail", "Gmail", "Search, read and send mail from your own "
       "Gmail account.", "Communication", "oauth",
       ["https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.send"],
       "https://developers.google.com/gmail/api",
       fields=[_f("email", "Email address"),
               _f("access_token", "OAuth access token", True, True)],
       featured=True,
       hint="Enable the Gmail API in Google Cloud and complete the "
            "OAuth consent for your own account.",
       tools=[_t("search_messages", "Search messages.", False),
              _t("send_message", "Send an email.", True)]),
    _e("google_calendar", "Google Calendar", "See your schedule and "
       "create events.", "Productivity", "oauth",
       ["https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/calendar.events"],
       "https://developers.google.com/calendar/api",
       fields=[_f("access_token", "OAuth access token", True, True),
               _f("calendar_id", "Calendar ID (optional)",
                  placeholder="primary")],
       featured=True,
       hint="Enable the Google Calendar API and grant calendar "
            "scopes for your own account.",
       tools=[_t("list_events", "List upcoming events.", False),
              _t("create_event", "Create an event.", True)]),
    _e("google_drive", "Google Drive", "Find and read files in your "
       "Drive.", "Files & Storage", "oauth",
       ["https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive.file"],
       "https://developers.google.com/drive/api",
       fields=_integration_fields("google_workspace",
                                  drop=("spreadsheet_id",)),
       provider="google_workspace", featured=True,
       hint="Create an OAuth access token with Drive scopes for "
            "your own account.",
       tools=[_t("list_files", "List/search Drive files.", False,
                 "search_contacts")]),
    _e("google_sheets", "Google Sheets", "Read and append rows in "
       "your spreadsheets.", "Productivity", "oauth",
       ["https://www.googleapis.com/auth/spreadsheets"],
       "https://developers.google.com/sheets/api",
       fields=[_f("access_token", "OAuth access token", True, True),
               _f("spreadsheet_id", "Spreadsheet ID (optional)")],
       hint="Enable the Sheets API; the Google Workspace adapter "
            "today only covers Drive, so Sheets is guide-only.",
       tools=[_t("read_range", "Read a sheet range.", False),
              _t("append_row", "Append a row.", True)]),
    _e("outlook", "Outlook", "Search and send mail from your "
       "Microsoft 365 / Outlook account.", "Communication", "oauth",
       ["Mail.Read", "Mail.Send", "Calendars.Read"],
       "https://learn.microsoft.com/en-us/graph/api/resources/mail-api-overview",
       fields=[_f("email", "Email address"),
               _f("access_token", "OAuth access token", True, True)],
       hint="Register an app in Microsoft Entra ID and grant the "
            "delegated Mail scopes for your own account.",
       tools=[_t("search_messages", "Search messages.", False),
              _t("send_message", "Send an email.", True)]),
    _e("instagram", "Instagram", "Publish and review media on your "
       "own Instagram professional account.", "Social", "oauth",
       ["instagram_basic", "instagram_content_publish"],
       "https://developers.facebook.com/docs/instagram-api",
       fields=[_f("ig_user_id", "Instagram user ID", False, True),
               _f("access_token", "Access token", True, True)],
       hint="Use a Meta app linked to your own Instagram "
            "professional account; consumer logins are not pooled.",
       tools=[_t("list_media", "List your media.", False),
              _t("publish_media", "Publish a post/reel.", True)]),
    _e("facebook_pages", "Facebook Pages", "Publish and review posts "
       "on Pages you manage.", "Social", "oauth",
       ["pages_show_list", "pages_manage_posts",
        "pages_read_engagement"],
       "https://developers.facebook.com/docs/pages-api",
       fields=[_f("page_id", "Page ID", False, True),
               _f("page_access_token", "Page access token", True,
                  True)],
       featured=True,
       hint="Create a Meta app and a Page access token for a Page "
            "you manage.",
       tools=[_t("list_posts", "List Page posts.", False),
              _t("publish_post", "Publish a Page post.", True)]),
    _e("youtube", "YouTube", "Search videos and manage uploads on "
       "your own channel.", "Social", "oauth",
       ["https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/youtube.upload"],
       "https://developers.google.com/youtube/v3",
       fields=[_f("channel_id", "Channel ID (optional)"),
               _f("access_token", "OAuth access token", True, True)],
       hint="Enable YouTube Data API v3 in Google Cloud for your "
            "own channel.",
       tools=[_t("search_videos", "Search videos.", False),
              _t("upload_video", "Upload a video.", True)]),
    _e("whatsapp_business", "WhatsApp Business",
       "Send template/text messages from your WhatsApp Business "
       "number.", "Communication", "token",
       ["whatsapp_business_messaging", "whatsapp_business_management"],
       "https://developers.facebook.com/docs/whatsapp/cloud-api",
       provider="whatsapp_business", featured=True,
       hint="In Meta WhatsApp Manager, note your phone number ID "
            "and create a system-user access token.",
       tools=list(_SEND_TOOL)),
    _e("telegram", "Telegram", "Send messages through your own "
       "Telegram bot.", "Communication", "token",
       ["bot:send_message"], "https://core.telegram.org/bots/api",
       provider="telegram",
       hint="Create a bot with @BotFather and note its token and "
            "the target chat ID.",
       tools=list(_SEND_TOOL)),
    _e("slack", "Slack", "Post messages to your Slack workspace.",
       "Communication", "token",
       ["chat:write", "channels:read"],
       "https://api.slack.com/messaging/webhooks",
       provider="slack", featured=True,
       hint="Add an incoming webhook or a bot token (xoxb-…) for "
            "your own workspace.",
       tools=list(_SEND_TOOL)),
    _e("discord", "Discord", "Post messages to your Discord channel "
       "via webhook.", "Communication", "token",
       ["webhook:execute"],
       "https://discord.com/developers/docs/resources/webhook",
       provider="discord",
       hint="In your channel settings create a webhook and copy "
            "its URL.",
       tools=list(_SEND_TOOL)),
    _e("notion", "Notion", "Search pages and create pages in your "
       "workspace.", "Productivity", "token",
       ["read_content", "insert_content", "update_content"],
       "https://developers.notion.com/reference/intro",
       fields=[_f("integration_token", "Integration token", True,
                  True),
               _f("database_id", "Database ID (optional)")],
       featured=True,
       hint="Create an internal integration and share the pages/"
            "databases it may access.",
       tools=[_t("search_pages", "Search pages/databases.", False),
              _t("create_page", "Create a page.", True)]),
    _e("github", "GitHub", "Create issues in your repositories.",
       "Developer", "token", ["repo", "read:user"],
       "https://docs.github.com/en/rest",
       provider="github", featured=True,
       hint="Create a personal access token scoped to the repos "
            "you want LocalBotz to touch.",
       tools=[_t("create_issue", "Create an issue in the default "
                  "repo.", True, "push_task"),
              _t("list_repos", "List repositories (planned).",
                 False)]),
    _e("hubspot", "HubSpot", "Contacts, deals and tasks in your "
       "HubSpot CRM.", "CRM & Sales", "token",
       ["crm.objects.contacts.read", "crm.objects.contacts.write",
        "crm.objects.deals.read"],
       "https://developers.hubspot.com/docs/api/crm/contacts",
       provider="hubspot", featured=True,
       hint="Create a HubSpot private app and copy its access "
            "token.",
       tools=list(_CRM_TOOLS)),
    _e("zoho", "Zoho", "Contacts, leads, deals and tasks in Zoho "
       "CRM.", "CRM & Sales", "oauth",
       ["ZohoCRM.modules.contacts.ALL", "ZohoCRM.modules.deals.ALL",
        "ZohoCRM.modules.tasks.ALL"],
       "https://www.zoho.com/crm/developer/docs/api/v6/",
       provider="zoho_crm",
       hint="Register a Zoho API client and generate an OAuth "
            "access token for your org.",
       tools=list(_CRM_TOOLS)),
    _e("odoo", "Odoo", "Contacts, leads and tasks in your Odoo "
       "database.", "CRM & Sales", "api_key",
       ["res.partner:read/write", "crm.lead:read/write"],
       "https://www.odoo.com/documentation/latest/developer/reference/external_api.html",
       provider="odoo",
       hint="In Odoo preferences create an API key for your user.",
       tools=list(_CRM_TOOLS)),
    _e("erpnext", "ERPNext", "Contacts, leads and to-dos in your "
       "ERPNext / Frappe site.", "CRM & Sales", "api_key",
       ["Contact:read/write", "Lead:read/write", "ToDo:write"],
       "https://frappeframework.com/docs/user/en/api/rest",
       provider="erpnext",
       hint="Generate API key + secret for your ERPNext user.",
       tools=list(_CRM_TOOLS)),
    _e("shopify", "Shopify", "Customers and orders from your "
       "Shopify store.", "E-commerce", "token",
       ["read_customers", "write_customers", "read_orders"],
       "https://shopify.dev/docs/api/admin-rest",
       provider="shopify", featured=True,
       hint="Create a custom app in your store admin and copy its "
            "Admin API access token.",
       tools=list(_SHOP_TOOLS)),
    _e("woocommerce", "WooCommerce", "Customers and orders from "
       "your WooCommerce store.", "E-commerce", "api_key",
       ["read", "write"],
       "https://woocommerce.github.io/woocommerce-rest-api-docs/",
       provider="wordpress_woocommerce",
       hint="In WooCommerce settings create REST API keys "
            "(read/write) for your store.",
       tools=list(_SHOP_TOOLS)),
    _e("stripe", "Stripe", "Read charges and customers from your "
       "Stripe account.", "Finance", "api_key",
       ["charges:read", "customers:read"],
       "https://docs.stripe.com/api",
       fields=[_f("secret_key", "Secret / restricted key", True,
                  True)],
       featured=True,
       hint="Create a restricted key with read-only scopes where "
            "possible.",
       tools=[_t("list_charges", "List charges.", False),
              _t("list_customers", "List customers.", False),
              _t("create_refund", "Refund a charge (planned).",
                 True)]),
    _e("paypal", "PayPal", "Transactions and payouts for your "
       "PayPal business account.", "Finance", "oauth",
       ["https://uri.paypal.com/services/reporting/search/read",
        "https://uri.paypal.com/services/payments/payouts"],
       "https://developer.paypal.com/api/rest/",
       fields=[_f("client_id", "Client ID", False, True),
               _f("client_secret", "Client secret", True, True),
               _f("mode", "Mode (live/sandbox)",
                  placeholder="live")],
       hint="Create a REST app in the PayPal developer dashboard.",
       tools=[_t("list_transactions", "List transactions.", False),
              _t("create_payout", "Create a payout.", True)]),
    _e("quickbooks", "QuickBooks", "Invoices and customers in "
       "QuickBooks Online.", "Finance", "oauth",
       ["com.intuit.quickbooks.accounting"],
       "https://developer.intuit.com/app/developer/qbo/docs/api/accounting/all-entities/invoice",
       fields=[_f("realm_id", "Company / realm ID", False, True),
               _f("access_token", "OAuth access token", True, True)],
       hint="Create an Intuit app and connect your own company.",
       tools=[_t("list_invoices", "List invoices.", False),
              _t("create_invoice", "Create an invoice.", True)]),
    _e("xero", "Xero", "Invoices and contacts in your Xero "
       "organisation.", "Finance", "oauth",
       ["accounting.transactions", "accounting.contacts"],
       "https://developer.xero.com/documentation/api/accounting/overview",
       fields=[_f("tenant_id", "Tenant / organisation ID", False,
                  True),
               _f("access_token", "OAuth access token", True, True)],
       hint="Create a Xero app and connect your organisation.",
       tools=[_t("list_invoices", "List invoices.", False),
              _t("create_invoice", "Create an invoice.", True)]),
    _e("zoom", "Zoom", "List and schedule Zoom meetings.",
       "Communication", "oauth", ["meeting:read", "meeting:write"],
       "https://developers.zoom.us/docs/api/",
       fields=[_f("account_id", "Account ID (optional)"),
               _f("access_token", "OAuth access token", True, True)],
       hint="Create a Zoom Marketplace app for your account.",
       tools=[_t("list_meetings", "List meetings.", False),
              _t("create_meeting", "Schedule a meeting.", True)]),
    _e("teams", "Microsoft Teams", "Read and post in your Teams "
       "channels.", "Communication", "oauth",
       ["ChannelMessage.Send", "ChannelMessage.Read.All"],
       "https://learn.microsoft.com/en-us/graph/api/resources/teams-api-overview",
       fields=[_f("team_id", "Team ID (optional)"),
               _f("channel_id", "Channel ID (optional)"),
               _f("access_token", "OAuth access token", True, True)],
       hint="Register a Microsoft Entra app with delegated Teams "
            "scopes for your tenant.",
       tools=[_t("list_messages", "List channel messages.", False),
              _t("send_message", "Post a channel message.", True)]),
    _e("dropbox", "Dropbox", "Find and upload files in your "
       "Dropbox.", "Files & Storage", "oauth",
       ["files.content.read", "files.content.write",
        "files.metadata.read"],
       "https://www.dropbox.com/developers/documentation/http/documentation",
       fields=[_f("access_token", "Access token", True, True)],
       hint="Create a Dropbox app and generate an access token "
            "for your account.",
       tools=[_t("list_files", "List/search files.", False),
              _t("upload_file", "Upload a file.", True)]),
    _e("onedrive", "OneDrive", "Find and upload files in your "
       "OneDrive.", "Files & Storage", "oauth",
       ["Files.ReadWrite", "offline_access"],
       "https://learn.microsoft.com/en-us/graph/api/resources/onedrive",
       fields=[_f("drive_id", "Drive ID (optional)"),
               _f("access_token", "OAuth access token", True, True)],
       hint="Register a Microsoft Entra app with Files scopes for "
            "your account.",
       tools=[_t("list_files", "List/search files.", False),
              _t("upload_file", "Upload a file.", True)]),
    _e("nextcloud", "Nextcloud", "Check your Nextcloud / WebDAV "
       "server connection.", "Files & Storage", "token",
       ["webdav:read", "webdav:write"],
       "https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/",
       provider="nextcloud",
       hint="Create an app password in your Nextcloud security "
            "settings.",
       tools=[_t("test_connection", "Ping the WebDAV endpoint.",
                 False, "ping"),
              _t("list_files", "List files (planned).", False)]),
    _e("wordpress", "WordPress", "Posts and pages on your "
       "WordPress site.", "Productivity", "token",
       ["posts:read", "posts:write"],
       "https://developer.wordpress.org/rest-api/",
       fields=[_f("base_url", "Site URL", False, True,
                  "https://example.com"),
               _f("username", "Username", False, True),
               _f("app_password", "Application password", True,
                  True)],
       hint="Create an application password in your WordPress "
            "profile. (WooCommerce stores use the WooCommerce "
            "connector, which has a live adapter.)",
       tools=[_t("list_posts", "List posts.", False),
              _t("create_post", "Create a post.", True)]),
)
# fmt: on

_BY_ID = {c["id"]: c for c in _CATALOG}
_ALIASES = {
    "zoho_crm": "zoho", "whatsapp": "whatsapp_business",
    "facebook": "facebook_pages", "fb_pages": "facebook_pages",
    "google": "google_drive", "drive": "google_drive",
    "calendar": "google_calendar", "sheets": "google_sheets",
    "microsoft_teams": "teams", "ms_teams": "teams",
    "woo": "woocommerce", "wordpress_woocommerce": "woocommerce",
    "erp_next": "erpnext", "quick_books": "quickbooks",
}


def catalog_entries():
    """Static catalog (no connection state), deep-copied."""
    return [_public_entry(c) for c in _CATALOG]


def _public_entry(entry):
    out = {k: copy.deepcopy(v) for k, v in entry.items()
           if not k.startswith("_")}
    out["tools"] = [_public_tool(entry, t) for t in entry["_tools"]]
    return out


def _public_tool(entry, tool):
    available = entry["adapter_status"] == "implemented" \
        and bool(tool["operation"])
    return {
        "name": f"{entry['id']}_{tool['short_name']}",
        "connector_id": entry["id"],
        "description": tool["description"],
        "write": tool["write"],
        "risk": "important" if tool["write"] else "low",
        "requires_approval": tool["write"],
        "available": available,
        "adapter_status": entry["adapter_status"]
        if available else "setup_guide",
        "operation": tool["operation"],
        "input_schema": {"type": "object", "properties": {
            "query": {"type": "string"},
            "title": {"type": "string"},
            "text": {"type": "string"},
            "name": {"type": "string"},
            "email": {"type": "string"},
            "phone": {"type": "string"},
            "company": {"type": "string"},
            "approved": {"type": "boolean"}}},
    }


class ConnectorsCatalogStore:
    """Catalog + connect state + permissions + tool gate.

    ``integration_store`` / ``permission_store``: pass the shared
    instances when the coordinator owns them.  ``permission_store=
    False`` forces catalog-JSON permissions; ``use_integration_store=
    False`` forces catalog-JSON connect state.  ``http`` is forwarded
    to a constructed IntegrationStore (tests inject a mock).
    """

    def __init__(self, data_dir, sidecar=None, integration_store=None,
                 permission_store=None, secret_getter=None,
                 secret_setter=None, secret_deleter=None,
                 secret_present=None, http=None,
                 use_integration_store=True):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._lock = threading.RLock()
        self._secret_getter = secret_getter or getattr(
            sidecar, "get_secret", None)
        self._secret_setter = secret_setter or getattr(
            sidecar, "store_secret", None)
        self._secret_deleter = secret_deleter or getattr(
            sidecar, "delete_secret", None)
        self._secret_present = secret_present or getattr(
            sidecar, "secret_present", None)
        self._path = self.data_dir / "connectors_catalog.json"
        self._state = self._load()

        self.integration_store = None
        if use_integration_store:
            self.integration_store = integration_store \
                or self._sidecar_store("integrations",
                                       "integration_store")
            if self.integration_store is None and IntegrationStore \
                    and (sidecar is not None or secret_setter
                         or secret_getter):
                self.integration_store = IntegrationStore(
                    self.data_dir, sidecar=sidecar, http=http,
                    secret_getter=secret_getter,
                    secret_setter=secret_setter)

        if permission_store is False:
            self.permission_store = None
        else:
            self.permission_store = permission_store \
                or self._sidecar_store("permissions",
                                       "permission_store")
            if self.permission_store is None and PermissionStore:
                self.permission_store = PermissionStore(self.data_dir)

    # ------------------------------------------------------------ setup
    def _sidecar_store(self, method, attr):
        if self.sidecar is None:
            return None
        candidate = getattr(self.sidecar, attr, None)
        if candidate is not None and not callable(candidate):
            return candidate
        fn = getattr(self.sidecar, method, None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                return None
        return None

    def _load(self):
        state = {"connections": {}, "permissions": {}}
        if self._path.exists():
            try:
                loaded = json.loads(self._path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    for key in state:
                        if isinstance(loaded.get(key), dict):
                            state[key] = loaded[key]
            except (ValueError, OSError):
                pass
        return state

    def _save(self):
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._state, indent=2,
                                  ensure_ascii=False), "utf-8")
        tmp.replace(self._path)

    # ------------------------------------------------------------- ids
    @staticmethod
    def _resolve(connector_id):
        cid = str(connector_id or "").strip().lower() \
            .replace("-", "_").replace(" ", "_")
        cid = _ALIASES.get(cid, cid)
        entry = _BY_ID.get(cid)
        if entry is None:
            raise CatalogError(
                f"Unknown connector: {connector_id!r}. Known: "
                + ", ".join(sorted(_BY_ID)))
        return entry

    # ---------------------------------------------------------- secrets
    @staticmethod
    def _secret_name(connector_id, field):
        return f"connector-catalog-{connector_id}-{field}"

    def _has_secret(self, name):
        if self._secret_present is not None:
            try:
                return bool(self._secret_present(name))
            except Exception:
                pass
        if self._secret_getter is not None:
            try:
                return bool(self._secret_getter(name))
            except Exception:
                return False
        return False

    def _set_secret(self, name, value):
        if self._secret_setter is None:
            raise CatalogError(
                "No secret store available; credentials cannot be "
                "saved safely, so they were not stored at all.")
        self._secret_setter(name, str(value))

    def _delete_secret(self, name):
        if self._secret_deleter is None:
            return False
        try:
            self._secret_deleter(name)
            return True
        except Exception:
            return False

    # ------------------------------------------------------- permissions
    def get_permission(self, connector_id):
        entry = self._resolve(connector_id)
        if self.permission_store is not None:
            record = self.permission_store.get_item(
                "connectors", entry["id"])
            decision = (record or {}).get("decision")
            return {"connector_id": entry["id"],
                    "permission": decision or "ask",
                    "source": "override" if decision else "default"}
        decision = self._state["permissions"].get(entry["id"])
        return {"connector_id": entry["id"],
                "permission": decision or "ask",
                "source": "override" if decision else "default"}

    def set_permission(self, connector_id, permission):
        entry = self._resolve(connector_id)
        decision = str(permission or "").strip().lower()
        if decision not in PERMISSIONS:
            raise CatalogError(
                f"permission must be one of {list(PERMISSIONS)}, "
                f"got {permission!r}")
        if self.permission_store is not None:
            self.permission_store.set_item(
                "connectors", entry["id"], decision)
        else:
            with self._lock:
                self._state["permissions"][entry["id"]] = decision
                self._save()
        return self.get_permission(entry["id"])

    def _gate(self, entry, tool):
        """allow | ask | deny for one tool call (before approval)."""
        risk = "important" if tool["write"] else "low"
        if self.permission_store is not None:
            # familiar=True: an unset connector reads freely but
            # still asks before writes; explicit ask/allow/deny
            # overrides always win (see permissions.py matrix).
            result = self.permission_store.check(
                "connectors", entry["id"], risk=risk, familiar=True)
            return result["decision"], result.get("reason", "")
        decision = self._state["permissions"].get(entry["id"])
        if decision == "deny":
            return "deny", f"{entry['name']} is blocked by a " \
                           "standing deny permission."
        if decision == "allow":
            return "allow", f"{entry['name']} has a standing " \
                            "allow permission."
        if decision == "ask":
            return "ask", f"{entry['name']} is set to always ask."
        if tool["write"]:
            return "ask", "Writes need approval unless the " \
                          "connector permission is allow."
        return "allow", "Read on a connector with no override."

    # ------------------------------------------------------------ views
    def _integration_connection(self, entry):
        """Existing IntegrationStore connection for this connector."""
        store = self.integration_store
        provider = entry["integration_provider"]
        if store is None or not provider:
            return None
        matches = [c for c in store.list_connections()
                   if c.get("provider") == provider]
        for conn in matches:
            if (conn.get("config") or {}).get("_connector_id") \
                    == entry["id"]:
                return conn
        for conn in matches:  # adopt a pre-existing connection
            if not (conn.get("config") or {}).get("_connector_id"):
                return conn
        return None

    def _view(self, entry):
        out = _public_entry(entry)
        perm = self.get_permission(entry["id"])
        out["permission"] = perm["permission"]
        out["permission_source"] = perm["source"]
        secret_fields = [f["name"] for f in entry["fields"]
                         if f["secret"]]
        conn = self._integration_connection(entry)
        own = self._state["connections"].get(entry["id"])
        if conn is not None:
            health = conn.get("health") or {}
            out.update(
                has_connection=True,
                connected=health.get("status") == "connected",
                status=health.get("status", "untested"),
                connection_id=conn["id"],
                config={k: v for k, v in
                        (conn.get("config") or {}).items()
                        if not k.startswith("_")},
                has_secret={f: bool((conn.get("has_secret")
                                     or {}).get(f))
                            for f in secret_fields},
                secret_names={f: (conn.get("secret_names") or {})
                              .get(f) for f in secret_fields},
                health=health,
                last_test_at=conn.get("last_test_at"),
                last_test_status=conn.get("last_test_status"),
                last_error=conn.get("last_error", ""))
        elif own is not None:
            names = {f: self._secret_name(entry["id"], f)
                     for f in secret_fields}
            status = own.get("status") or (
                "setup_saved" if entry["adapter_status"]
                == "setup_guide" else "untested")
            out.update(
                has_connection=True, connected=False, status=status,
                connection_id=None,
                config=dict(own.get("config") or {}),
                has_secret={f: self._has_secret(n)
                            for f, n in names.items()},
                secret_names=names, health=None,
                last_test_at=own.get("last_test_at"),
                last_test_status=own.get("last_test_status"),
                last_error=own.get("last_error", ""))
        else:
            out.update(
                has_connection=False, connected=False,
                status="not_connected", connection_id=None,
                config={},
                has_secret={f: False for f in secret_fields},
                secret_names={f: self._secret_name(entry["id"], f)
                              for f in secret_fields},
                health=None, last_test_at=None,
                last_test_status=None, last_error="")
        return out

    def list_catalog(self, query=None, category=None, featured=None,
                     adapter_status=None, connected=None,
                     status=None):
        """Catalog entries merged with connect state + permission.

        ``connected=True`` filters to entries with a saved
        connection (verified ones also carry ``connected`` /
        ``status="connected"`` in the view)."""
        if category is not None:
            match = [c for c in CATEGORIES
                     if c.lower() == str(category).strip().lower()]
            if not match:
                raise CatalogError(
                    f"category must be one of {list(CATEGORIES)}, "
                    f"got {category!r}")
            category = match[0]
        if adapter_status is not None and \
                adapter_status not in ADAPTER_STATUSES:
            raise CatalogError(
                f"adapter_status must be one of "
                f"{list(ADAPTER_STATUSES)}, got {adapter_status!r}")
        featured = _as_bool(featured)
        connected = _as_bool(connected)
        q = str(query or "").strip().lower()
        out = []
        for entry in _CATALOG:
            if category and entry["category"] != category:
                continue
            if featured is not None and \
                    entry["featured"] != bool(featured):
                continue
            if adapter_status and \
                    entry["adapter_status"] != adapter_status:
                continue
            if q:
                haystack = " ".join([
                    entry["id"], entry["name"], entry["description"],
                    entry["category"], entry["auth_type"],
                    " ".join(entry["scopes"]),
                    " ".join(t["short_name"]
                             for t in entry["_tools"])]).lower()
                if q not in haystack:
                    continue
            view = self._view(entry)
            if connected is not None and \
                    view["has_connection"] != bool(connected):
                continue
            if status is not None and view["status"] != status:
                continue
            out.append(view)
        return out

    # Friendly aliases for route wiring.
    list = list_catalog
    search = list_catalog

    def get(self, connector_id):
        return self._view(self._resolve(connector_id))

    get_connector = get

    def status(self):
        views = self.list_catalog()
        return {
            "catalog_count": len(views),
            "categories": list(CATEGORIES),
            "implemented_count": sum(
                1 for v in views
                if v["adapter_status"] == "implemented"),
            "setup_guide_count": sum(
                1 for v in views
                if v["adapter_status"] == "setup_guide"),
            "has_connection_count": sum(
                1 for v in views if v["has_connection"]),
            "connected_count": sum(1 for v in views if v["connected"]),
            "connectors": views,
        }

    # ---------------------------------------------------------- connect
    def _split_payload(self, entry, payload):
        payload = dict(payload or {})
        known = {f["name"]: f for f in entry["fields"]}
        config, credentials = {}, {}
        for source in ("config", "fields", "values"):
            if isinstance(payload.get(source), dict):
                for key, value in payload[source].items():
                    self._place(entry, known, key, value,
                                config, credentials)
        for source in ("credentials", "secrets"):
            if isinstance(payload.get(source), dict):
                for key, value in payload[source].items():
                    self._place(entry, known, key, value,
                                config, credentials, force_secret=True)
        for key, value in payload.items():
            if key in ("config", "fields", "values", "credentials",
                       "secrets", "name", "enabled", "connector_id",
                       "id", "permission"):
                continue
            self._place(entry, known, key, value, config, credentials)
        return config, credentials

    @staticmethod
    def _place(entry, known, key, value, config, credentials,
               force_secret=False):
        field = known.get(key)
        if field is None:
            if _SECRET_LIKE.search(str(key)):
                raise CatalogError(
                    f"Field {key!r} looks like a secret but "
                    f"{entry['name']} has no such field; it was not "
                    "stored.")
            raise CatalogError(
                f"{entry['name']} has no field {key!r}. Known: "
                + ", ".join(sorted(known)))
        if value in (None, ""):
            return
        if isinstance(value, (dict, list)):
            raise CatalogError(f"Field {key!r} must be a plain value.")
        text = str(value).strip()
        if not text:
            return
        limit = 4096 if field["secret"] else 1024
        if len(text) > limit:
            raise CatalogError(f"Field {key!r} is too long.")
        if field["secret"] or force_secret:
            if not field["secret"]:
                raise CatalogError(
                    f"Field {key!r} is not a secret field for "
                    f"{entry['name']}.")
            credentials[key] = text
        else:
            config[key] = text

    def _validate_required(self, entry, config, credentials,
                           existing_config, existing_has_secret):
        missing = []
        for field in entry["fields"]:
            if not field["required"]:
                continue
            if field["secret"]:
                if field["name"] not in credentials and \
                        not existing_has_secret.get(field["name"]):
                    missing.append(field["name"])
            elif field["name"] not in config and \
                    not existing_config.get(field["name"]):
                missing.append(field["name"])
        # Slack accepts either credential; require at least one.
        if entry["id"] == "slack" and not credentials and \
                not any(existing_has_secret.values()):
            missing.append("webhook_url or bot_token")
        if missing:
            raise CatalogError(
                f"{entry['name']} needs: " + ", ".join(missing))

    def connect(self, connector_id, payload=None):
        """Save a connection. Implemented connectors delegate to
        IntegrationStore; setup-guide entries save setup only and
        report ``status="setup_saved"``, never connected."""
        entry = self._resolve(connector_id)
        payload = dict(payload or {})
        config, credentials = self._split_payload(entry, payload)
        current = self._view(entry)
        self._validate_required(entry, config, credentials,
                                current["config"],
                                current["has_secret"])
        permission = payload.get("permission")
        if permission is not None and str(permission).strip().lower() \
                not in PERMISSIONS:
            raise CatalogError(
                f"permission must be one of {list(PERMISSIONS)}, "
                f"got {permission!r}")

        if entry["adapter_status"] == "implemented" and \
                self.integration_store is not None:
            store = self.integration_store
            merged_config = {**current["config"], **config,
                             "_connector_id": entry["id"]}
            try:
                if current["connection_id"]:
                    store.update_connection(
                        current["connection_id"],
                        {"config": merged_config,
                         "credentials": credentials})
                else:
                    store.create_connection({
                        "provider": entry["integration_provider"],
                        "name": str(payload.get("name")
                                    or entry["name"]),
                        "config": merged_config,
                        "credentials": credentials})
            except IntegrationError as exc:
                raise CatalogError(str(exc)) from None
        else:
            # Secrets first: if that fails nothing is persisted.
            for field, value in credentials.items():
                self._set_secret(
                    self._secret_name(entry["id"], field), value)
            with self._lock:
                own = self._state["connections"].get(entry["id"], {})
                own.update(
                    config={**own.get("config", {}), **config},
                    status="setup_saved" if entry["adapter_status"]
                    == "setup_guide" else "untested",
                    created_at=own.get("created_at") or _now(),
                    updated_at=_now(), last_error="")
                self._state["connections"][entry["id"]] = own
                self._save()
        if permission is not None:
            self.set_permission(entry["id"], permission)
        return self._view(entry)

    save = connect
    update = connect

    def test(self, connector_id):
        """Live-test an implemented connector via IntegrationStore.
        Setup-guide / JSON-only entries honestly report that no
        adapter check exists — never a faked pass."""
        entry = self._resolve(connector_id)
        view = self._view(entry)
        if not view["has_connection"]:
            raise CatalogError(
                f"{entry['name']} is not set up yet — save its "
                "settings first.")
        if entry["adapter_status"] != "implemented":
            return {"ok": False, "connector_id": entry["id"],
                    "status": "setup_guide",
                    "adapter_status": "setup_guide",
                    "tested_at": _now(),
                    "error": f"No live LocalBotz adapter for "
                             f"{entry['name']} yet — the setup is "
                             "saved but not verified, and LocalBotz "
                             "will not claim a connection it has "
                             "not checked.",
                    "connector": view}
        if self.integration_store is None \
                or not view["connection_id"]:
            return {"ok": False, "connector_id": entry["id"],
                    "status": "untested",
                    "adapter_status": "implemented",
                    "tested_at": _now(),
                    "error": "The adapter exists but no "
                             "IntegrationStore/sidecar is available "
                             "in this process, so no live check "
                             "was run.",
                    "connector": view}
        result = self.integration_store.test_connection(
            view["connection_id"])
        return {"ok": bool(result.get("ok")),
                "connector_id": entry["id"],
                "status": "connected" if result.get("ok")
                else "error",
                "adapter_status": "implemented",
                "tested_at": result.get("tested_at"),
                "status_code": result.get("status_code"),
                "error": result.get("error", ""),
                "health": result.get("health"),
                "connector": self._view(entry)}

    test_connector = test

    def disconnect(self, connector_id):
        entry = self._resolve(connector_id)
        view = self._view(entry)
        if not view["has_connection"]:
            return {"disconnected": False,
                    "connector_id": entry["id"],
                    "status": "not_connected",
                    "connector": view}
        secrets_deleted = True
        if view["connection_id"] and self.integration_store:
            names = [n for n in view["secret_names"].values() if n]
            try:
                result = self.integration_store.delete_connection(
                    view["connection_id"])
            except IntegrationError as exc:
                raise CatalogError(str(exc)) from None
            secrets_deleted = bool(result.get("secrets_deleted"))
            # Injected deleters (tests / non-sidecar wiring) are not
            # visible to IntegrationStore; clean up through ours too.
            for name in names:
                if self._delete_secret(name):
                    secrets_deleted = True
        with self._lock:
            own = self._state["connections"].pop(entry["id"], None)
            if own is not None:
                self._save()
                for field in entry["fields"]:
                    if field["secret"] and not self._delete_secret(
                            self._secret_name(entry["id"],
                                              field["name"])):
                        secrets_deleted = False
        return {"disconnected": True, "connector_id": entry["id"],
                "status": "not_connected",
                "secrets_deleted": secrets_deleted,
                "connector": self._view(entry)}

    delete = disconnect
    remove = disconnect

    # ------------------------------------------------------------ tools
    def agent_tools(self, connector_id=None, available_only=False):
        entries = [self._resolve(connector_id)] if connector_id \
            else list(_CATALOG)
        tools = []
        for entry in entries:
            for tool in entry["_tools"]:
                public = _public_tool(entry, tool)
                if available_only and not public["available"]:
                    continue
                tools.append(public)
        return tools

    def mcp_tools(self):
        """Available tools only, MCP-shaped (setup-guide tools are
        not offered to the agent as callable)."""
        return [{"name": t["name"], "description": t["description"],
                 "inputSchema": t["input_schema"],
                 "input_schema": t["input_schema"],
                 "connector_id": t["connector_id"],
                 "write": t["write"]}
                for t in self.agent_tools(available_only=True)]

    def _find_tool(self, entry, tool_name):
        wanted = str(tool_name or "").strip()
        for tool in entry["_tools"]:
            if wanted in (tool["short_name"],
                           f"{entry['id']}_{tool['short_name']}"):
                return tool
        raise CatalogError(
            f"{entry['name']} has no tool {tool_name!r}. Known: "
            + ", ".join(t["short_name"] for t in entry["_tools"]))

    def call_tool(self, connector_id, tool_name, args=None,
                  approved=False):
        """Gate + run one agent tool. Gate/setup outcomes return a
        dict (``status``: denied | needs_approval | setup_guide |
        not_connected | error | ok); the adapter is never called
        when approval is still needed."""
        entry = self._resolve(connector_id)
        tool = self._find_tool(entry, tool_name)
        args = dict(args or {})
        approved = bool(approved) or args.pop("approved", False) \
            is True
        args.pop("approved", None)
        base = {"connector_id": entry["id"],
                "tool": f"{entry['id']}_{tool['short_name']}",
                "write": tool["write"]}
        decision, reason = self._gate(entry, tool)
        if decision == "deny":
            return {**base, "ok": False, "status": "denied",
                    "decision": "deny", "reason": reason}
        public = _public_tool(entry, tool)
        if not public["available"]:
            return {**base, "ok": False, "status": "setup_guide",
                    "decision": decision,
                    "reason": f"{entry['name']} has no live "
                              "LocalBotz adapter for this tool yet "
                              "(setup guide only); nothing was run."}
        view = self._view(entry)
        if not view["has_connection"] \
                or self.integration_store is None \
                or not view["connection_id"]:
            return {**base, "ok": False, "status": "not_connected",
                    "decision": decision,
                    "reason": f"{entry['name']} has no live "
                              "connection available to run tools "
                              "(connect it first, with the sidecar "
                              "running)."}
        if decision == "ask" and not approved:
            return {**base, "ok": False,
                    "status": "needs_approval", "decision": "ask",
                    "reason": reason}
        store = self.integration_store
        conn_id = view["connection_id"]
        operation = tool["operation"]
        try:
            if operation == "ping":
                result = self.test(entry["id"])
                return {**base, "ok": result["ok"],
                        "status": result["status"],
                        "decision": decision, "result": result}
            if operation == "search_contacts":
                result = store.search_contacts(
                    conn_id, args.get("query") or "")
            elif operation == "create_lead":
                result = store.create_lead(conn_id, args)
            elif operation == "push_task":
                data = dict(args)
                data.setdefault("title", data.get("text")
                                or data.get("body") or "")
                result = store.push_task(conn_id, data)
            elif operation == "sync_contacts":
                result = store.sync_contacts(conn_id)
            elif operation == "sync_deals":
                result = store.sync_deals(conn_id)
            else:  # pragma: no cover - catalog data guard
                raise CatalogError(
                    f"Unsupported operation {operation!r}")
        except IntegrationError as exc:
            return {**base, "ok": False, "status": "error",
                    "decision": decision, "error": str(exc)}
        if self.permission_store is not None:
            try:
                self.permission_store.touch("connectors", entry["id"])
            except Exception:
                pass
        return {**base, "ok": True, "status": "ok",
                "decision": decision, "result": result}

    def call_agent_tool(self, name, args=None, approved=False):
        """Dispatch an MCP-style ``<connector>_<tool>`` name."""
        wanted = str(name or "")
        for entry in sorted(_CATALOG, key=lambda e: -len(e["id"])):
            prefix = entry["id"] + "_"
            if wanted.startswith(prefix):
                return self.call_tool(entry["id"],
                                      wanted[len(prefix):], args,
                                      approved=approved)
        raise CatalogError(f"Unknown connector tool: {name!r}")
