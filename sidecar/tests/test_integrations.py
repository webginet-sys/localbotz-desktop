"""Integrations/Webhooks tests — mocked http, injected secrets/sleep."""

import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integrations import (CATALOG, IntegrationError, IntegrationStore,
                          sign_payload, validate_custom_rest_config,
                          verify_signature)

SECRET = "super-secret-value-123"


class FakeHttp:
    """Records calls; handler(method,url,headers,json,params)->resp."""

    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler or (lambda *a, **k: {"status_code": 200,
                                                    "json": {}})

    def __call__(self, method, url, headers=None, json=None,
                 params=None, timeout=None):
        self.calls.append({"method": method, "url": url,
                           "headers": headers or {}, "json": json,
                           "params": params})
        return self.handler(method, url, headers or {}, json, params)

    @property
    def last(self):
        return self.calls[-1]


@pytest.fixture()
def env(tmp_path):
    secrets, sleeps = {}, []
    http = FakeHttp()
    store = IntegrationStore(
        tmp_path, http=http,
        secret_getter=secrets.get,
        secret_setter=lambda n, v: secrets.__setitem__(n, v),
        sleep=sleeps.append)
    return store, http, secrets, sleeps, tmp_path


def connect(store, provider, config=None, credentials=None, **kw):
    return store.create_connection({
        "provider": provider, "config": config or {},
        "credentials": credentials or {}, **kw})


# ---------------------------------------------------------------- catalog

def test_catalog_complete(env):
    store, *_ = env
    catalog = store.catalog()
    ids = {c["id"] for c in catalog}
    assert ids == {
        "hubspot", "zoho_crm", "odoo", "erpnext", "salesforce",
        "pipedrive", "freshsales", "suitecrm", "espocrm", "nextcloud",
        "wordpress_woocommerce", "shopify", "slack", "discord",
        "telegram", "whatsapp_business", "google_workspace", "github",
        "automation_webhooks", "custom_rest"}
    for entry in catalog:
        assert entry["name"] and entry["category"]
        assert entry["capabilities"] and entry["auth_fields"]
        assert "docs_url" in entry
        for field in entry["auth_fields"]:
            assert {"name", "label", "secret", "required"} <= set(field)
    assert len(CATALOG) == 20
    with pytest.raises(IntegrationError):
        connect(store, "not_a_provider")


# ---------------------------------------------------------------- secrets

def test_secret_never_stored_or_returned(env):
    store, http, secrets, _, tmp_path = env
    conn = connect(store, "hubspot",
                   credentials={"access_token": SECRET})
    assert conn["has_secret"] == {"access_token": True}
    assert conn["secret_names"]["access_token"] == \
        f"integration-{conn['id']}-access_token"
    assert secrets[conn["secret_names"]["access_token"]] == SECRET
    assert SECRET not in json.dumps(conn)
    assert SECRET not in json.dumps(store.list_connections())
    assert SECRET not in json.dumps(store.status())
    assert SECRET not in json.dumps(
        store.call_tool("integrations_list"))
    for path in (tmp_path / "integrations").glob("*.json"):
        assert SECRET not in path.read_text()
    preview = store.build_request(conn["id"], "ping")
    assert preview["headers"]["Authorization"] == "***"
    assert SECRET not in json.dumps(preview)


def test_secret_in_config_is_moved_and_unknown_rejected(env):
    store, _, secrets, _, tmp_path = env
    conn = store.create_connection({
        "provider": "pipedrive",
        "config": {"company_domain": "acme", "api_token": SECRET}})
    assert "api_token" not in conn["config"]
    assert conn["has_secret"]["api_token"] is True
    assert SECRET not in (tmp_path / "integrations"
                          / "connections.json").read_text()
    with pytest.raises(IntegrationError):
        store.create_connection({
            "provider": "hubspot",
            "config": {"backup_password": SECRET}})
    with pytest.raises(IntegrationError):
        connect(store, "hubspot", credentials={"nope": SECRET})


def test_connection_crud_and_health(env):
    store, http, *_ = env
    conn = connect(store, "hubspot", name="Main CRM")
    assert conn["health"]["status"] == "needs_credentials"
    assert conn["health"]["missing_secrets"] == ["access_token"]
    updated = store.update_connection(conn["id"], {
        "name": "Renamed", "credentials": {"access_token": SECRET}})
    assert updated["name"] == "Renamed"
    assert updated["health"]["status"] == "untested"

    http.handler = lambda *a, **k: {"status_code": 200, "json": {}}
    result = store.test_connection(conn["id"])
    assert result["ok"] and result["health"]["status"] == "connected"
    assert http.last["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert store.list_sync_log()[0]["kind"] == "test"

    http.handler = lambda *a, **k: {"status_code": 401,
                                    "json": {"message": "bad token"}}
    result = store.test_connection(conn["id"])
    assert not result["ok"] and "401" in result["error"]
    assert result["health"]["status"] == "error"

    assert store.delete_connection(conn["id"])["deleted"]
    assert store.list_connections() == []
    with pytest.raises(IntegrationError):
        store.get_connection(conn["id"])


# ------------------------------------------------------------- CRM adapters

def test_hubspot_adapter(env):
    store, http, *_ = env
    conn = connect(store, "hubspot",
                   credentials={"access_token": SECRET})

    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "results": [{"id": "9", "properties": {
            "firstname": "Amina", "lastname": "Khan",
            "email": "amina@acme.example", "phone": "+974111",
            "company": "Acme"}}]}}
    found = store.search_contacts(conn["id"], "amina@acme.example")
    assert found["contacts"] == [{
        "name": "Amina Khan", "company": "Acme",
        "email": "amina@acme.example", "phone": "+974111",
        "external_id": "9"}]
    assert http.last["url"].endswith("/crm/v3/objects/contacts/search")
    assert http.last["json"]["filterGroups"][0]["filters"][0][
        "value"] == "amina@acme.example"

    http.handler = lambda *a, **k: {"status_code": 201,
                                    "json": {"id": "10"}}
    lead = store.create_lead(conn["id"], {
        "name": "Omar Ali", "company": "Beta",
        "email": "omar@beta.example", "phone": "+974222"})
    assert lead["created"] and lead["external_id"] == "10"
    assert http.last["json"]["properties"]["firstname"] == "Omar"
    assert http.last["json"]["properties"]["company"] == "Beta"

    task = store.push_task(conn["id"], {"title": "Call Omar",
                                        "due_date": "2026-12-25"})
    assert task["pushed"]
    assert http.last["url"].endswith("/crm/v3/objects/tasks")
    assert http.last["json"]["properties"]["hs_task_subject"] == \
        "Call Omar"

    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "results": [{"id": "d1", "properties": {
            "dealname": "CCTV rollout", "amount": "15000",
            "dealstage": "contractsent"}}]}}
    deals = store.sync_deals(conn["id"])
    assert deals["deals"][0]["client"] == "CCTV rollout"
    assert deals["deals"][0]["amount"] == 15000.0
    assert deals["deals"][0]["status"] == "contractsent"
    assert store.list_sync_log()[0]["kind"] == "sync_deals"


def test_zoho_erpnext_pipedrive_salesforce(env):
    store, http, *_ = env

    zoho = connect(store, "zoho_crm",
                   credentials={"access_token": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "data": [{"id": "z1", "First_Name": "Sara",
                  "Last_Name": "Noor", "Account_Name": "Gamma",
                  "Email": "sara@gamma.example", "Phone": "123"}]}}
    found = store.search_contacts(zoho["id"], "sara")
    assert found["contacts"][0]["name"] == "Sara Noor"
    assert found["contacts"][0]["company"] == "Gamma"
    assert http.last["headers"]["Authorization"] == \
        f"Zoho-oauthtoken {SECRET}"
    http.handler = lambda *a, **k: {"status_code": 201, "json": {
        "data": [{"details": {"id": "z9"}}]}}
    lead = store.create_lead(zoho["id"], {"name": "Sara Noor",
                                          "company": "Gamma"})
    assert lead["external_id"] == "z9"
    assert http.last["url"].endswith("/crm/v6/Leads")

    erp = connect(store, "erpnext",
                  config={"base_url": "https://erp.example.com"},
                  credentials={"api_key": "key1",
                               "api_secret": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "data": [{"name": "CON-1", "first_name": "Liam",
                  "last_name": "Rey", "email_id": "liam@x.example",
                  "mobile_no": "555", "company_name": "Delta"}]}}
    found = store.search_contacts(erp["id"], "liam")
    assert found["contacts"][0] == {
        "name": "Liam Rey", "company": "Delta",
        "email": "liam@x.example", "phone": "555",
        "external_id": "CON-1"}
    assert http.last["headers"]["Authorization"] == f"token key1:{SECRET}"
    assert "/api/resource/Contact" in http.last["url"]

    pipe = connect(store, "pipedrive",
                   config={"company_domain": "acme"},
                   credentials={"api_token": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "data": [{"id": 7, "title": "Big deal", "value": 4200,
                  "status": "open", "org_name": "Acme"}]}}
    deals = store.sync_deals(pipe["id"])
    assert deals["deals"][0]["client"] == "Acme"
    assert deals["deals"][0]["amount"] == 4200.0
    assert http.last["url"].startswith("https://acme.pipedrive.com")
    assert http.last["headers"]["x-api-token"] == SECRET

    sf = connect(store, "salesforce",
                 config={"instance_url": "https://org.example.com"},
                 credentials={"access_token": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "records": [{"Id": "003", "Name": "Nora Fields",
                     "Account": {"Name": "Epsilon"},
                     "Email": "nora@eps.example", "Phone": "999"}]}}
    found = store.search_contacts(sf["id"], "o'brien")
    assert found["contacts"][0]["company"] == "Epsilon"
    assert "o\\'brien" in http.last["params"]["q"]  # SOQL-escaped
    http.handler = lambda *a, **k: {"status_code": 201,
                                    "json": {"id": "00Q"}}
    lead = store.create_lead(sf["id"], {"name": "Nora Fields",
                                        "company": "Epsilon"})
    assert lead["external_id"] == "00Q"
    assert http.last["url"].endswith("/sobjects/Lead")


def test_odoo_jsonrpc(env):
    store, http, *_ = env
    conn = connect(store, "odoo",
                   config={"base_url": "https://odoo.example.com",
                           "db": "prod", "username": "admin@x.example"},
                   credentials={"api_key": SECRET})
    seen = []

    def handler(method, url, headers, body, params):
        seen.append(body)
        service = body["params"]["service"]
        if service == "common":
            return {"status_code": 200,
                    "json": {"result": 42}}
        return {"status_code": 200, "json": {"result": [
            {"id": 5, "name": "Partner One",
             "email": "one@x.example", "phone": "111",
             "parent_name": "Zeta"}]}}

    http.handler = handler
    found = store.search_contacts(conn["id"], "Partner")
    assert found["contacts"][0]["company"] == "Zeta"
    assert seen[0]["params"]["method"] == "authenticate"
    execute = seen[1]["params"]
    assert execute["method"] == "execute_kw"
    assert execute["args"][3:5] == ["res.partner", "search_read"]
    assert SECRET not in json.dumps(store.list_sync_log())

    http.handler = lambda m, u, h, b, p: {
        "status_code": 200,
        "json": {"result": 42 if b["params"]["service"] == "common"
                 else 77}}
    lead = store.create_lead(conn["id"], {"name": "New Lead",
                                          "company": "Eta"})
    assert lead["external_id"] == "77"


def test_generic_and_messaging_adapters(env):
    store, http, *_ = env
    espo = connect(store, "espocrm",
                   config={"base_url": "https://crm.example.com"},
                   credentials={"api_key": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "list": [{"id": "e1", "name": "Pat Doe",
                  "emailAddress": "pat@x.example",
                  "phoneNumber": "321"}]}}
    found = store.search_contacts(espo["id"], "pat")
    assert found["contacts"][0]["email"] == "pat@x.example"
    assert http.last["headers"]["X-Api-Key"] == SECRET

    slack = connect(store, "slack",
                    credentials={"webhook_url":
                                 "https://hooks.slack.example/abc"})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {}}
    pushed = store.push_task(slack["id"], {"title": "Ship it"})
    assert pushed["pushed"] and http.last["json"]["text"] == "Ship it"

    with pytest.raises(IntegrationError):  # no fake success
        store.search_contacts(slack["id"], "anyone")


# ---------------------------------------------------------- outbound hooks

def test_webhook_sign_and_verify(env):
    store, http, secrets, _, tmp_path = env
    hook = store.create_webhook_out({
        "name": "n8n", "url": "https://n8n.example/hook",
        "events": ["task"], "secret": SECRET})
    assert hook["has_secret"] is True
    assert SECRET not in json.dumps(hook)
    assert SECRET not in (tmp_path / "integrations"
                          / "webhooks_out.json").read_text()

    http.handler = lambda *a, **k: {"status_code": 200, "json": {}}
    deliveries = store.emit("task.created", {"title": "Hello",
                                             "api_key": SECRET})
    assert len(deliveries) == 1
    assert deliveries[0]["status"] == "delivered"
    assert deliveries[0]["signed"] is True
    body = json.dumps(http.last["json"], ensure_ascii=False,
                      sort_keys=True).encode()
    signature = http.last["headers"]["X-LocalBotz-Signature"]
    expected = "sha256=" + hmac.new(
        SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert signature == expected
    assert verify_signature(SECRET, body, signature)
    assert not verify_signature("wrong", body, signature)
    assert sign_payload(SECRET, body) == expected[7:]
    # delivery log redacts secret-looking payload fields
    logged = store.list_deliveries()[0]
    assert logged["payload"]["api_key"] == "***"
    assert SECRET not in json.dumps(logged)

    # non-matching event + disabled hook do not deliver
    assert store.emit("invoice.paid", {}) == []
    store.update_webhook_out(hook["id"], {"enabled": False})
    assert store.emit("task.created", {}) == []
    # test ping still works explicitly
    ping = store.test_ping(hook["id"])
    assert ping["event"] == "ping" and ping["status"] == "delivered"
    with pytest.raises(IntegrationError):
        store.create_webhook_out({"url": "ftp://x.example",
                                  "events": ["task"]})
    with pytest.raises(IntegrationError):
        store.emit("bogus.event", {})


def test_webhook_retry_backoff_and_log(env):
    store, http, _, sleeps, _ = env
    hook = store.create_webhook_out({
        "url": "https://hooks.example/x", "events": ["invoice"],
        "max_retries": 2})
    attempts = {"n": 0}

    def flaky(*a, **k):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return {"status_code": 503, "json": {}}
        return {"status_code": 200, "json": {}}

    http.handler = flaky
    delivery = store.emit("invoice.created", {"total": 10})[0]
    assert delivery["status"] == "delivered"
    assert delivery["attempts"] == 3
    assert sleeps == [0.5, 1.0]

    http.handler = lambda *a, **k: {"status_code": 400, "json": {}}
    delivery = store.emit("invoice.created", {})[0]
    assert delivery["status"] == "failed" and delivery["attempts"] == 1
    assert store.status()["delivery_counts"]["failed"] == 1
    assert store.status()["warnings"]  # unsigned warning present


# ----------------------------------------------------------- inbound hooks

def test_inbound_mapping_and_bad_token(env):
    store, _, _, _, tmp_path = env
    hook = store.create_webhook_in({
        "name": "Website form", "action": "create_lead",
        "mapping": {"name": "data.full_name",
                    "company": "data.company",
                    "email": "data.email",
                    "phone": "data.phone"}})
    token = hook["token"]
    assert hook["url_path"] == f"/webhooks/in/{hook['id']}"
    assert "LAN" in hook["warning"]
    listed = store.list_webhooks_in()[0]
    assert "token" not in listed and "token_hash" not in listed
    assert token not in (tmp_path / "integrations"
                         / "webhooks_in.json").read_text()

    result = store.handle_inbound(hook["id"], token, {"data": {
        "full_name": "Maya Chen", "company": "Theta",
        "email": "maya@theta.example", "phone": "777"}})
    assert result["action"] == "create_lead"
    assert result["data"] == {"name": "Maya Chen", "company": "Theta",
                              "email": "maya@theta.example",
                              "phone": "777"}

    with pytest.raises(IntegrationError, match="invalid token"):
        store.handle_inbound(hook["id"], "wrong-token", {"data": {}})
    rejected = [d for d in store.list_deliveries(direction="in")
                if d["status"] == "rejected"]
    assert rejected and rejected[0]["error"] == "invalid token"
    assert "LAN" in store.status()["lan_warning"]

    rotated = store.rotate_webhook_in_token(hook["id"])
    with pytest.raises(IntegrationError):
        store.handle_inbound(hook["id"], token, {"data": {
            "full_name": "X"}})
    ok = store.handle_inbound(hook["id"], rotated["token"],
                              {"data": {"full_name": "X Y"}})
    assert ok["data"]["name"] == "X Y"


def test_inbound_template_and_default_mapping(env):
    store, *_ = env
    hook = store.create_webhook_in({
        "name": "Alerts", "action": "create_task",
        "mapping": {"title": "Alert: {{alert.name}}",
                    "notes": "alert.detail"}})
    result = store.handle_inbound(hook["id"], hook["token"], {
        "alert": {"name": "Disk full", "detail": "90%"}})
    assert result["data"] == {"title": "Alert: Disk full",
                              "notes": "90%"}

    plain = store.create_webhook_in({"name": "Plain",
                                     "action": "create_reminder"})
    result = store.handle_inbound(plain["id"], plain["token"], {
        "title": "Call client", "remind_at": "2026-12-24T09:00:00"})
    assert result["data"]["title"] == "Call client"
    with pytest.raises(IntegrationError):
        store.create_webhook_in({"action": "delete_everything"})


# -------------------------------------------------------------- custom REST

def test_custom_rest_validation_and_execute(env):
    store, http, *_ = env
    with pytest.raises(IntegrationError):
        validate_custom_rest_config({"base_url": "not-a-url",
                                     "endpoints": {}})
    with pytest.raises(IntegrationError):
        validate_custom_rest_config({
            "base_url": "https://api.example.com",
            "endpoints": {"x": {"method": "GET",
                                "path": "https://evil.example/"}}})
    with pytest.raises(IntegrationError):
        validate_custom_rest_config({
            "base_url": "https://user:pass@api.example.com",
            "endpoints": {"x": {"method": "GET", "path": "/x"}}})

    conn = connect(store, "custom_rest", config={
        "base_url": "https://api.example.com/v1",
        "auth_type": "api_key", "auth_header": "X-Key",
        "endpoints": {
            "search_contacts": {"method": "GET", "path": "/people",
                                "query_mapping": {"search": "q"}},
            "get_person": {"method": "GET", "path": "/people/{id}"},
            "create_lead": {"method": "POST", "path": "/leads",
                            "body_mapping": {"full_name": "name",
                                             "mail": "email"}}}},
        credentials={"api_key": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200, "json": {
        "items": [{"id": 3, "name": "Rin Sato",
                   "email": "rin@x.example"}]}}
    found = store.search_contacts(conn["id"], "rin")
    assert found["contacts"][0]["name"] == "Rin Sato"
    assert http.last["url"] == "https://api.example.com/v1/people"
    assert http.last["params"] == {"search": "rin"}
    assert http.last["headers"]["X-Key"] == SECRET

    http.handler = lambda *a, **k: {"status_code": 200,
                                    "json": {"id": 3}}
    result = store.execute_custom(conn["id"], "get_person",
                                  data={"id": "a/b"})
    assert result["ok"]
    assert http.last["url"].endswith("/people/a%2Fb")

    lead = store.create_lead(conn["id"], {"name": "Rin Sato",
                                          "email": "rin@x.example"})
    assert lead["created"]
    assert http.last["json"] == {"full_name": "Rin Sato",
                                 "mail": "rin@x.example"}
    with pytest.raises(IntegrationError):
        store.execute_custom(conn["id"], "unmapped_endpoint")


# --------------------------------------------------------------------- MCP

def test_mcp_tools_and_approval_gate(env):
    store, http, *_ = env
    names = [t["name"] for t in store.mcp_tools()]
    assert names == ["integrations_list", "crm_search_contacts",
                     "crm_create_lead", "webhook_send"]
    for tool in store.mcp_tools():
        assert tool["inputSchema"]["type"] == "object"

    conn = connect(store, "hubspot",
                   credentials={"access_token": SECRET})
    http.handler = lambda *a, **k: {"status_code": 200,
                                    "json": {"results": []}}
    result = store.call_tool("crm_search_contacts",
                             {"connection_id": conn["id"],
                              "query": "x"})
    assert result["count"] == 0

    store.create_webhook_out({"url": "https://hooks.example/x",
                              "events": ["sales"]})
    with pytest.raises(IntegrationError, match="approved"):
        store.call_tool("webhook_send", {"event": "sales",
                                         "payload": {}})
    sent = store.call_tool("webhook_send", {
        "event": "sales", "payload": {"amount": 5}, "approved": True})
    assert sent["deliveries"][0]["status"] == "delivered"
    with pytest.raises(IntegrationError):
        store.call_tool("nope", {})


# -------------------------------------------------------------- persistence

def test_persistence_reload(env):
    store, http, secrets, sleeps, tmp_path = env
    conn = connect(store, "hubspot",
                   credentials={"access_token": SECRET})
    hook_in = store.create_webhook_in({"name": "In",
                                       "action": "create_note"})
    store.create_webhook_out({"url": "https://hooks.example/x",
                              "events": ["memory"]})
    reloaded = IntegrationStore(
        tmp_path, http=http, secret_getter=secrets.get,
        secret_setter=lambda n, v: secrets.__setitem__(n, v),
        sleep=sleeps.append)
    assert reloaded.get_connection(conn["id"])["has_secret"][
        "access_token"] is True
    result = reloaded.handle_inbound(hook_in["id"], hook_in["token"],
                                     {"title": "Note", "body": "Hi"})
    assert result["action"] == "create_note"
    assert len(reloaded.list_webhooks_out()) == 1
    for name in ("connections", "webhooks_out", "webhooks_in",
                 "deliveries", "sync_log"):
        assert (tmp_path / "integrations" / f"{name}.json").exists()
