"""Connectors catalog tests — mocked http, injected secret store."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connectors_catalog import (CATEGORIES, CatalogError,
                                ConnectorsCatalogStore, catalog_entries)
from integrations import IntegrationStore
from permissions import PermissionStore

SECRET = "sk-test-SECRET-value-1234567890"

EXPECTED_IDS = {
    "gmail", "google_calendar", "google_drive", "google_sheets",
    "outlook", "instagram", "facebook_pages", "youtube",
    "whatsapp_business", "telegram", "slack", "discord", "notion",
    "github", "hubspot", "zoho", "odoo", "erpnext", "shopify",
    "woocommerce", "stripe", "paypal", "quickbooks", "xero", "zoom",
    "teams", "dropbox", "onedrive", "nextcloud", "wordpress",
}
IMPLEMENTED = {
    "google_drive", "whatsapp_business", "telegram", "slack",
    "discord", "github", "hubspot", "zoho", "odoo", "erpnext",
    "shopify", "woocommerce", "nextcloud",
}


class FakeHttp:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler or (
            lambda *a, **k: {"status_code": 200,
                             "json": {"results": []}})

    def __call__(self, method, url, headers=None, json=None,
                 params=None, timeout=None):
        self.calls.append({"method": method, "url": url,
                           "headers": headers or {}, "json": json,
                           "params": params})
        return self.handler(method, url, headers or {}, json, params)


@pytest.fixture()
def env(tmp_path):
    secrets = {}
    http = FakeHttp()
    store = ConnectorsCatalogStore(
        tmp_path, http=http,
        secret_getter=secrets.get,
        secret_setter=lambda n, v: secrets.__setitem__(n, v),
        secret_deleter=lambda n: secrets.pop(n, None))
    return store, http, secrets, tmp_path


def connect_hubspot(store):
    return store.connect(
        "hubspot", {"credentials": {"access_token": SECRET}})


# -------------------------------------------------------------- catalog

def test_catalog_complete_and_well_formed():
    entries = catalog_entries()
    assert {e["id"] for e in entries} == EXPECTED_IDS
    assert len(entries) == 30
    for entry in entries:
        assert entry["name"] and entry["description"]
        assert entry["category"] in CATEGORIES
        assert isinstance(entry["featured"], bool)
        assert entry["auth_type"] in ("oauth", "api_key", "token")
        assert entry["scopes"] and entry["setup_steps"]
        assert entry["docs_url"].startswith("https://")
        assert entry["fields"] and entry["tools"]
        for field in entry["fields"]:
            assert {"name", "label", "secret", "required"} <= set(field)
        for tool in entry["tools"]:
            assert tool["name"].startswith(entry["id"] + "_")
            assert tool["available"] == (
                entry["adapter_status"] == "implemented"
                and bool(tool["operation"]))


def test_adapter_status_is_honest():
    by_id = {e["id"]: e for e in catalog_entries()}
    implemented = {i for i, e in by_id.items()
                   if e["adapter_status"] == "implemented"}
    assert implemented == IMPLEMENTED
    # Implemented == a real integrations.py provider is reused.
    for cid in IMPLEMENTED:
        assert by_id[cid]["integration_provider"]
    for cid in EXPECTED_IDS - IMPLEMENTED:
        assert by_id[cid]["adapter_status"] == "setup_guide"
        assert by_id[cid]["integration_provider"] is None
        assert any("setup guide" in step
                   for step in by_id[cid]["setup_steps"])
        assert all(not t["available"] for t in by_id[cid]["tools"])


def test_search_and_filters(env):
    store, *_ = env
    assert {c["id"] for c in store.list_catalog(query="crm")} >= {
        "hubspot", "zoho"}
    assert [c["id"] for c in store.list_catalog(query="whatsapp")] == \
        ["whatsapp_business"]
    finance = store.list_catalog(category="finance")
    assert {c["id"] for c in finance} == {
        "stripe", "paypal", "quickbooks", "xero"}
    featured = store.list_catalog(featured=True)
    assert featured and all(c["featured"] for c in featured)
    guides = store.list_catalog(adapter_status="setup_guide")
    assert guides and all(c["adapter_status"] == "setup_guide"
                          for c in guides)
    assert store.list_catalog(connected=True) == []
    connect_hubspot(store)
    assert [c["id"] for c in store.list_catalog(connected=True)] == \
        ["hubspot"]
    with pytest.raises(CatalogError):
        store.list_catalog(category="Nope")
    with pytest.raises(CatalogError):
        store.get("not_a_connector")
    # Aliases resolve.
    assert store.get("zoho_crm")["id"] == "zoho"
    assert store.get("facebook")["id"] == "facebook_pages"


# ------------------------------------------------- connect / test / off

def test_connect_mock_test_and_disconnect(env):
    store, http, secrets, _ = env
    view = connect_hubspot(store)
    assert view["has_connection"] and not view["connected"]
    assert view["status"] == "untested"
    assert view["has_secret"] == {"access_token": True}
    assert view["connection_id"]
    # Delegated to IntegrationStore, secret under its name.
    name = view["secret_names"]["access_token"]
    assert name == f"integration-{view['connection_id']}-access_token"
    assert secrets[name] == SECRET

    result = store.test("hubspot")
    assert result["ok"] and result["status"] == "connected"
    assert http.calls[-1]["method"] == "GET"
    assert "api.hubapi.com" in http.calls[-1]["url"]
    assert store.get("hubspot")["connected"] is True

    # Reconnect updates in place instead of duplicating.
    again = store.connect("hubspot", {"credentials": {
        "access_token": SECRET + "-rotated"}})
    assert again["connection_id"] == view["connection_id"]
    assert secrets[name] == SECRET + "-rotated"

    out = store.disconnect("hubspot")
    assert out["disconnected"] and out["secrets_deleted"]
    assert name not in secrets
    assert store.get("hubspot")["status"] == "not_connected"
    assert store.disconnect("hubspot")["disconnected"] is False
    with pytest.raises(CatalogError):
        store.test("hubspot")


def test_failed_test_is_not_connected(env):
    store, http, _, _ = env
    http.handler = lambda *a, **k: {
        "status_code": 401, "json": {"message": "bad token"}}
    connect_hubspot(store)
    result = store.test("hubspot")
    assert result["ok"] is False and result["status"] == "error"
    assert SECRET not in json.dumps(result)
    assert store.get("hubspot")["connected"] is False


def test_setup_guide_connect_never_claims_connected(env):
    store, http, secrets, tmp_path = env
    view = store.connect("gmail", {
        "config": {"email": "me@example.com"},
        "credentials": {"access_token": SECRET}})
    assert view["status"] == "setup_saved"
    assert view["has_connection"] and view["connected"] is False
    assert view["config"] == {"email": "me@example.com"}
    assert view["has_secret"] == {"access_token": True}
    assert secrets["connector-catalog-gmail-access_token"] == SECRET

    result = store.test("gmail")
    assert result["ok"] is False
    assert result["status"] == "setup_guide"
    assert http.calls == []  # no fake ping
    assert store.get("gmail")["connected"] is False

    out = store.disconnect("gmail")
    assert out["disconnected"] and out["secrets_deleted"]
    assert "connector-catalog-gmail-access_token" not in secrets


def test_connect_validation(env):
    store, *_ = env
    with pytest.raises(CatalogError):  # required secret missing
        store.connect("hubspot", {})
    with pytest.raises(CatalogError):  # required config missing
        store.connect("shopify", {"credentials": {
            "access_token": SECRET}})
    with pytest.raises(CatalogError):  # unknown field
        store.connect("hubspot", {"config": {"bogus": "x"},
                                  "credentials": {
                                      "access_token": SECRET}})
    with pytest.raises(CatalogError):  # secret-looking unknown field
        store.connect("gmail", {"config": {"refresh_token": SECRET}})
    with pytest.raises(CatalogError):  # slack needs a credential
        store.connect("slack", {"config": {"channel": "C1"}})
    slack = store.connect("slack", {"credentials": {
        "webhook_url": "https://hooks.slack.com/services/x"}})
    assert slack["has_secret"]["webhook_url"] is True


# --------------------------------------------------------------- secrets

def test_secret_never_echoed_or_persisted(env):
    store, http, secrets, tmp_path = env
    view = connect_hubspot(store)
    guide = store.connect("stripe", {"credentials": {
        "secret_key": SECRET}})
    for payload in (view, guide, store.list_catalog(),
                    store.status(), store.test("hubspot"),
                    store.agent_tools()):
        assert SECRET not in json.dumps(payload)
    for path in tmp_path.rglob("*.json"):
        assert SECRET not in path.read_text("utf-8"), path


def test_no_secret_store_refuses_secrets(tmp_path):
    store = ConnectorsCatalogStore(
        tmp_path, use_integration_store=False, permission_store=False)
    with pytest.raises(CatalogError):
        store.connect("gmail", {"credentials": {
            "access_token": SECRET}})
    assert store.get("gmail")["has_connection"] is False
    state_file = tmp_path / "connectors_catalog.json"
    if state_file.exists():
        assert SECRET not in state_file.read_text("utf-8")


def test_own_json_state_without_sidecar(tmp_path):
    secrets = {}
    store = ConnectorsCatalogStore(
        tmp_path, use_integration_store=False, permission_store=False,
        secret_getter=secrets.get,
        secret_setter=lambda n, v: secrets.__setitem__(n, v),
        secret_deleter=lambda n: secrets.pop(n, None))
    assert store.integration_store is None
    view = connect_hubspot(store)
    assert view["has_connection"] and view["status"] == "untested"
    # Adapter exists but cannot be live-tested without the sidecar.
    result = store.test("hubspot")
    assert result["ok"] is False and result["status"] == "untested"
    # State survives a fresh store on the same dir; secret not in JSON.
    reopened = ConnectorsCatalogStore(
        tmp_path, use_integration_store=False, permission_store=False,
        secret_getter=secrets.get)
    assert reopened.get("hubspot")["has_secret"] == {
        "access_token": True}
    assert SECRET not in (
        tmp_path / "connectors_catalog.json").read_text("utf-8")


def test_adopts_existing_integration_connection(tmp_path):
    secrets = {}
    integrations = IntegrationStore(
        tmp_path, http=FakeHttp(), secret_getter=secrets.get,
        secret_setter=lambda n, v: secrets.__setitem__(n, v))
    conn = integrations.create_connection({
        "provider": "hubspot",
        "credentials": {"access_token": SECRET}})
    store = ConnectorsCatalogStore(
        tmp_path, integration_store=integrations,
        secret_getter=secrets.get,
        secret_setter=lambda n, v: secrets.__setitem__(n, v),
        secret_deleter=lambda n: secrets.pop(n, None))
    view = store.get("hubspot")
    assert view["has_connection"]
    assert view["connection_id"] == conn["id"]
    assert SECRET not in json.dumps(view)


# ----------------------------------------------------------- permissions

def test_permission_gate_for_writes(env):
    store, http, _, _ = env
    connect_hubspot(store)
    assert store.get_permission("hubspot")["permission"] == "ask"

    # Read runs; write is gated and the adapter is NOT called.
    read = store.call_tool("hubspot", "search_contacts",
                           {"query": "ada"})
    assert read["ok"] and read["status"] == "ok"
    calls = len(http.calls)
    gated = store.call_tool("hubspot", "create_lead",
                            {"name": "Ada", "email": "ada@x.io"})
    assert gated["ok"] is False
    assert gated["status"] == "needs_approval"
    assert len(http.calls) == calls

    # One-time approval runs it.
    approved = store.call_tool(
        "hubspot", "create_lead",
        {"name": "Ada", "email": "ada@x.io"}, approved=True)
    assert approved["ok"] and http.calls[-1]["method"] == "POST"

    # Standing allow runs writes without approval.
    store.set_permission("hubspot", "allow")
    assert store.get("hubspot")["permission"] == "allow"
    assert store.call_tool("hubspot", "create_task",
                           {"title": "Call Ada"})["ok"]

    # Standing ask gates reads too; approval overrides once.
    store.set_permission("hubspot", "ask")
    assert store.call_tool("hubspot", "search_contacts")[
        "status"] == "needs_approval"
    assert store.call_tool("hubspot", "search_contacts",
                           approved=True)["ok"]

    # Deny blocks everything, even approved.
    store.set_permission("hubspot", "deny")
    calls = len(http.calls)
    denied = store.call_tool("hubspot", "create_lead",
                             {"name": "Ada"}, approved=True)
    assert denied["status"] == "denied"
    assert len(http.calls) == calls

    with pytest.raises(CatalogError):
        store.set_permission("hubspot", "sometimes")


def test_permissions_use_permission_store(env, tmp_path):
    store, *_ = env
    assert isinstance(store.permission_store, PermissionStore)
    store.set_permission("slack", "deny")
    record = store.permission_store.get_item("connectors", "slack")
    assert record["decision"] == "deny"
    # A second store on the same data dir sees the same decision.
    other = ConnectorsCatalogStore(tmp_path)
    assert other.get_permission("slack")["permission"] == "deny"


def test_permissions_fallback_json(tmp_path):
    secrets = {}
    kwargs = dict(use_integration_store=False, permission_store=False,
                  secret_getter=secrets.get,
                  secret_setter=lambda n, v: secrets.__setitem__(n, v))
    store = ConnectorsCatalogStore(tmp_path, **kwargs)
    store.set_permission("gmail", "allow")
    assert ConnectorsCatalogStore(tmp_path, **kwargs) \
        .get_permission("gmail")["permission"] == "allow"


# ----------------------------------------------------------------- tools

def test_agent_tools_and_setup_guide_refusal(env):
    store, http, _, _ = env
    tools = store.agent_tools("hubspot")
    assert {t["name"] for t in tools} == {
        "hubspot_search_contacts", "hubspot_create_lead",
        "hubspot_create_task", "hubspot_sync_contacts",
        "hubspot_sync_deals"}
    assert all(t["available"] for t in tools)
    assert {t["name"] for t in tools if t["write"]} == {
        "hubspot_create_lead", "hubspot_create_task"}

    # MCP list offers only available tools.
    mcp_names = {t["name"] for t in store.mcp_tools()}
    assert "hubspot_create_lead" in mcp_names
    assert "gmail_send_message" not in mcp_names
    assert "github_list_repos" not in mcp_names  # planned only

    # Setup-guide tool refuses honestly, even approved + allowed.
    store.connect("gmail", {"credentials": {"access_token": SECRET}})
    store.set_permission("gmail", "allow")
    result = store.call_tool("gmail", "send_message",
                             {"text": "hi"}, approved=True)
    assert result["ok"] is False and result["status"] == "setup_guide"
    assert http.calls == []

    # Not-connected implemented connector.
    result = store.call_tool("shopify", "search_customers",
                             approved=True)
    assert result["status"] == "not_connected"

    with pytest.raises(CatalogError):
        store.call_tool("hubspot", "nope")
    with pytest.raises(CatalogError):
        store.call_agent_tool("nope_tool")


def test_call_agent_tool_dispatch(env):
    store, http, _, _ = env
    store.connect("telegram", {
        "config": {"chat_id": "42"},
        "credentials": {"bot_token": "123456:ABC-SECRET"}})
    gated = store.call_agent_tool("telegram_send_message",
                                  {"text": "hello"})
    assert gated["status"] == "needs_approval"
    assert http.calls == []
    sent = store.call_agent_tool(
        "telegram_send_message",
        {"text": "hello", "approved": True})
    assert sent["ok"]
    assert http.calls[-1]["url"].endswith("/sendMessage")
    assert "ABC-SECRET" not in json.dumps(sent)
