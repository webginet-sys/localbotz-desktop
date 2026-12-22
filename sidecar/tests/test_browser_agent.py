"""Browser Agent core tests — permission policy, credential domain
match (mock vault), download routing/scan, task log (mock fetcher),
approval gates, pause/stop, upload validation, history, detection.

Run:  python -m pytest sidecar/tests/test_browser_agent.py -q
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from browser_agent import (  # noqa: E402
    DEFAULT_SETTINGS, PERMISSION_KEYS, BrowserAgent, BrowserAgentError,
    extract_text,
)
from permissions import PermissionStore  # noqa: E402

PAGE = """<html><head><title>Example Shop</title>
<script>var secret = 1;</script></head><body>
<h1>Widgets for sale</h1><p>Our best widget costs ten dollars.</p>
<a href="/about">About us</a>
<form><input type="password" name="pw"></form>
</body></html>"""


def fetcher_factory(pages=None):
    calls = []

    def fetcher(url):
        calls.append(url)
        if pages and url in pages:
            return pages[url]
        return {"status": 200, "html": PAGE,
                "content_type": "text/html", "final_url": url}

    fetcher.calls = calls
    return fetcher


@pytest.fixture()
def agent(tmp_path):
    return BrowserAgent(tmp_path, fetcher=fetcher_factory(),
                        cdp_probe=lambda port: None)


def allow_visits(agent):
    agent.update_settings({"visit": "allow"})
    return agent


# ------------------------------------------------------------- settings
def test_defaults_all_ask_and_persist(agent, tmp_path):
    settings = agent.get_settings()
    assert settings["permissions"] == DEFAULT_SETTINGS
    assert set(settings["permissions"]) == set(PERMISSION_KEYS)
    assert all(v == "ask" for v in settings["permissions"].values())
    agent.update_settings({"visit": "allow", "download": "deny"})
    again = BrowserAgent(tmp_path)
    assert again.get_settings()["permissions"]["visit"] == "allow"
    assert again.get_settings()["permissions"]["download"] == "deny"
    assert again.get_settings()["permissions"]["upload"] == "ask"


def test_settings_validation(agent):
    with pytest.raises(BrowserAgentError):
        agent.update_settings({"visit": "sometimes"})
    with pytest.raises(BrowserAgentError):
        agent.update_settings({"teleport": "allow"})
    # aliases + nested shape
    out = agent.update_settings({"permissions": {"sync": "deny"}})
    assert out["permissions"]["background_sync"] == "deny"


def test_permission_policy(agent):
    assert agent.check_permission("visit", "https://example.com")[
        "decision"] == "ask"
    agent.update_settings({"visit": "allow", "download": "deny",
                           "other_devices": "deny"})
    assert agent.check_permission("visit", "https://example.com")[
        "decision"] == "allow"
    assert agent.check_permission("download")["decision"] == "deny"
    assert agent.check_permission("other_devices")["decision"] == "deny"
    # High-risk actions always ask, even if related setting allows.
    agent.update_settings({"fill_credentials": "allow"})
    for action in ("sign_in", "submit", "payment"):
        result = agent.check_permission(action, "https://example.com")
        assert result["decision"] == "ask"
        assert result["source"] == "high_risk"
    with pytest.raises(BrowserAgentError):
        agent.check_permission("teleport")


def test_website_list_via_permissions_store(tmp_path):
    store = PermissionStore(tmp_path)
    store.set_item("websites", "https://Blocked.example.com/x", "deny")
    store.set_item("websites", "ok.example.com", "allow")

    class Sidecar:
        def permissions_store(self):
            return store

    agent = BrowserAgent(tmp_path, sidecar=Sidecar(),
                         fetcher=fetcher_factory())
    agent.update_settings({"visit": "allow"})
    listing = agent.list_websites()
    assert listing["available"] is True
    hosts = {w["host"]: w["decision"] for w in listing["websites"]}
    assert hosts == {"blocked.example.com": "deny",
                     "ok.example.com": "allow"}
    # Standing website deny beats visit=allow; global deny beats all.
    assert agent.check_permission(
        "visit", "https://blocked.example.com/")["decision"] == "deny"
    agent.update_settings({"visit": "deny"})
    assert agent.check_permission(
        "visit", "https://ok.example.com/")["decision"] == "deny"
    agent.set_website_permission("new.example.com", "ask")
    assert store.get_item("websites", "new.example.com")[
        "decision"] == "ask"


def test_website_list_unavailable_is_honest(agent):
    listing = agent.list_websites()
    assert listing == {"websites": [], "available": False,
                       "source": "unavailable",
                       "note": listing["note"]}
    with pytest.raises(BrowserAgentError):
        agent.set_website_permission("example.com", "allow")


# ------------------------------------------------------------- fetching
def test_fetch_gate_then_text_extraction(agent):
    gated = agent.fetch_page("https://example.com/shop?token=abc123")
    assert gated["status"] == "needs_approval"
    assert gated["needs_approval"] is True
    assert agent.fetcher.calls == []  # nothing fetched before approval
    page = agent.fetch_page("https://example.com/shop?token=abc123",
                            approved=True)
    assert page["ok"] and page["title"] == "Example Shop"
    assert "Widgets for sale" in page["text"]
    assert "secret" not in page["text"]  # script stripped
    assert page["has_password_field"] is True
    assert page["links"] == [{"href": "https://example.com/about",
                              "text": "About us"}]
    # Query/token never reaches history.
    history = agent.list_history()["history"]
    assert history[0]["url"] == "https://example.com/shop"
    assert "abc123" not in json.dumps(history)


def test_fetch_refuses_local_and_bad_schemes(agent):
    allow_visits(agent)
    for url in ("file:///etc/passwd", "https://localhost/admin",
                "http://127.0.0.1:8080/", "https://192.168.1.1/"):
        with pytest.raises(BrowserAgentError):
            agent.fetch_page(url, approved=True)


def test_history_clear(agent):
    allow_visits(agent)
    agent.fetch_page("https://example.com/a")
    agent.fetch_page("https://example.com/b")
    assert agent.list_history()["count"] == 2
    assert agent.clear_history() == {"cleared": True, "removed": 2}
    assert agent.list_history()["count"] == 0


def test_extract_text_plain():
    out = extract_text("just some text")
    assert out["text"] == "just some text" and out["links"] == []


# ------------------------------------------------------------- credentials
class MockVault:
    """agent_request only; agent_fill must never be called."""

    def __init__(self, domain="example.com", requires=True):
        self.domain = domain
        self.requires = requires
        self.requested = []
        self.fill_calls = 0

    def agent_request(self, domain):
        self.requested.append(domain)
        if domain == "unknown.example.org":
            raise ValueError("no credential is saved for this site")
        return {"handle_id": "handle-1", "site": "Example",
                "domain": self.domain,
                "username_masked": "d***id@e***.com",
                "requires_approval": self.requires,
                # A misbehaving vault must not smuggle secrets through.
                "password": "hunter2", "username": "david@example.com"}

    def agent_fill(self, handle_id, approved=False):
        self.fill_calls += 1
        return {"password": "hunter2"}


def vault_agent(tmp_path, vault):
    class Sidecar:
        def vault_store(self):
            return vault

    return BrowserAgent(tmp_path, sidecar=Sidecar(),
                        fetcher=fetcher_factory(),
                        cdp_probe=lambda port: None)


def test_credential_domain_match_and_handle_withheld(tmp_path):
    vault = MockVault()
    agent = vault_agent(tmp_path, vault)
    # Subdomain of the saved domain matches; approval outstanding ->
    # handle withheld, no password anywhere in the result.
    gated = agent.request_credential_fill("https://login.example.com/")
    assert gated["status"] == "needs_approval"
    assert "handle_id" not in gated
    assert "hunter2" not in json.dumps(gated)
    assert vault.requested == ["login.example.com"]
    ready = agent.request_credential_fill(
        "https://login.example.com/", approved=True)
    assert ready["ok"] and ready["handle_id"] == "handle-1"
    assert ready["username_masked"] == "d***id@e***.com"
    assert "hunter2" not in json.dumps(ready)
    assert "david@example.com" not in json.dumps(ready)
    assert vault.fill_calls == 0  # agent never pulls the password


def test_credential_domain_mismatch_and_denials(tmp_path):
    agent = vault_agent(tmp_path, MockVault(domain="other.com"))
    result = agent.request_credential_fill("https://example.com/",
                                           approved=True)
    assert result["status"] == "domain_mismatch"
    assert "handle_id" not in result
    # Lookalike suffix does not match.
    agent2 = vault_agent(tmp_path, MockVault(domain="example.com"))
    result = agent2.request_credential_fill(
        "https://example.com.evil.com/", approved=True)
    assert result["status"] == "domain_mismatch"
    # Unknown domain / deny setting / no vault.
    assert agent2.request_credential_fill(
        "https://unknown.example.org/", approved=True)[
        "status"] == "denied"
    agent2.update_settings({"fill_credentials": "deny"})
    assert agent2.request_credential_fill(
        "https://example.com/", approved=True)["status"] == "denied"
    bare = BrowserAgent(tmp_path / "bare")
    assert bare.request_credential_fill("https://example.com/")[
        "status"] == "vault_unavailable"


# ------------------------------------------------------------- downloads
def test_download_routing_by_extension_and_rename(agent, tmp_path):
    pdf = b"%PDF-1.4 fake"
    first = agent.route_download("Report.PDF", pdf,
                                 source_url="https://example.com/r.pdf")
    assert first["ok"] and first["kind"] == "document"
    assert Path(first["path"]).parent == \
        tmp_path / "library" / "documents"
    assert Path(first["path"]).read_bytes() == pdf
    second = agent.route_download("Report.PDF", pdf)
    assert second["renamed"] is True
    assert second["filename"] == "Report (2).pdf"
    png = agent.route_download("../../evil.png",
                               b"\x89PNG\r\n\x1a\nrest")
    assert png["kind"] == "image"
    assert Path(png["path"]).parent == \
        tmp_path / "library" / "media" / "images"
    assert png["filename"] == "evil.png"  # traversal stripped
    mp3 = agent.route_download("song.mp3", b"ID3....")
    assert Path(mp3["path"]).parent == \
        tmp_path / "library" / "media" / "audio"


def test_download_scan_rejects_dangerous_fake_and_oversize(agent):
    exe = agent.route_download("setup.exe", b"MZ....")
    assert not exe["ok"] and exe["status"] == "rejected"
    fake = agent.route_download("report.pdf", b"not a pdf at all")
    assert not fake["ok"]
    assert any("does not look" in i for i in fake["scan"]["issues"])
    scan = agent.scan_download("big.pdf", 26 * 1024 * 1024, b"%PDF-")
    assert not scan["ok"]
    unknown = agent.route_download("archive.zip", b"PK\x03\x04")
    assert not unknown["ok"]


def test_download_gate(agent, tmp_path):
    url = "https://example.com/files/report.pdf"
    agent.fetcher = fetcher_factory(
        {url: {"status": 200, "body": b"%PDF-1.4 x"}})
    gated = agent.download(url)
    assert gated["status"] == "needs_approval"
    assert agent.fetcher.calls == []
    done = agent.download(url, approved=True)
    assert done["ok"] and done["filename"] == "report.pdf"
    agent.update_settings({"download": "deny"})
    assert agent.download(url, approved=True)["status"] == "denied"


# ------------------------------------------------------------- uploads
def test_upload_only_user_selected(agent, tmp_path):
    chosen = tmp_path / "chosen.pdf"
    chosen.write_bytes(b"%PDF-1.4")
    refused = agent.validate_upload(str(chosen))
    assert refused["status"] == "needs_user_selection"
    assert refused["needs_approval"] is True
    ok = agent.validate_upload(str(chosen), user_selected=True)
    assert ok["ok"] and ok["status"] == "ready_for_upload"
    ok2 = agent.validate_upload(str(chosen),
                                selected_paths=[str(chosen)])
    assert ok2["ok"]
    other = tmp_path / "other.pdf"
    other.write_bytes(b"%PDF-1.4")
    assert not agent.validate_upload(
        str(other), selected_paths=[str(chosen)])["ok"]


def test_upload_rejects_sensitive_and_dangerous(agent, tmp_path):
    env = tmp_path / ".env"
    env.write_text("SECRET=1")
    assert not agent.validate_upload(str(env), user_selected=True)["ok"]
    script = tmp_path / "run.sh"
    script.write_text("echo hi")
    assert not agent.validate_upload(
        str(script), user_selected=True)["ok"]
    missing = agent.validate_upload(str(tmp_path / "nope.pdf"),
                                    user_selected=True)
    assert not missing["ok"]
    vault_file = tmp_path / "vault" / "credentials.json"
    vault_file.parent.mkdir(parents=True)
    vault_file.write_text("{}")
    assert not agent.validate_upload(
        str(vault_file), user_selected=True)["ok"]


# ------------------------------------------------------------- tasks
def test_task_log_mock_fetcher_and_approval_gate(agent):
    task = agent.run_task("Read https://example.com/shop and summarise")
    # visit defaults to ask: gated before any fetch, log shows it.
    assert task["status"] == "needs_approval"
    assert task["pending_approval"]["action"] == "visit"
    assert agent.fetcher.calls == []
    assert any("Approval needed" in entry["message"]
               for step in task["steps"] for entry in step["log"])
    done = agent.approve_task(task["id"])
    assert done["status"] == "completed"
    assert [s["status"] for s in done["steps"]] == ["done", "done"]
    assert done["result"]["pages"][0]["title"] == "Example Shop"
    assert "Widgets" in done["result"]["summary"]
    assert agent.fetcher.calls == ["https://example.com/shop"]
    # Persisted + reloadable.
    assert agent.get_task(task["id"])["status"] == "completed"
    assert agent.list_tasks()["count"] == 1


def test_task_sign_in_and_payment_gates(tmp_path):
    vault = MockVault()
    agent = vault_agent(tmp_path, vault)
    allow_visits(agent)
    task = agent.run_task(
        "Sign in at https://example.com/login and pay for the widget")
    assert task["status"] == "needs_approval"
    assert task["pending_approval"]["action"] == "sign_in"
    task = agent.approve_task(task["id"])
    # Sign-in step: handle ready but typing needs an engine; then the
    # payment step gates again (always-ask).
    assert task["status"] == "needs_approval"
    assert task["pending_approval"]["action"] == "payment"
    sign_in = next(s for s in task["steps"]
                   if s["action"] == "sign_in")
    assert sign_in["status"] == "needs_engine"
    assert "handle-1" not in json.dumps(task)  # never persisted
    assert "hunter2" not in json.dumps(task)
    done = agent.approve_task(task["id"])
    assert done["status"] == "completed"
    payment = next(s for s in done["steps"]
                   if s["action"] == "payment")
    assert payment["status"] == "needs_engine"
    assert vault.fill_calls == 0


def test_task_upload_needs_selection_then_gate(agent, tmp_path):
    allow_visits(agent)
    task = agent.run_task("Upload my file to https://example.com/up")
    assert task["status"] == "needs_approval"
    assert task["pending_approval"]["action"] == "upload"
    assert "Choose the file" in task["pending_approval"]["reason"]
    chosen = tmp_path / "chosen.pdf"
    chosen.write_bytes(b"%PDF-1.4")
    task = agent.run_task(task["id"], upload_path=str(chosen),
                          user_selected_upload=True)
    # File chosen, but upload permission still asks.
    assert task["status"] == "needs_approval"
    done = agent.approve_task(task["id"])
    assert done["status"] == "completed"
    upload = next(s for s in done["steps"] if s["action"] == "upload")
    assert upload["status"] == "needs_engine"
    assert upload["result"]["filename"] == "chosen.pdf"


def test_task_pause_and_stop(agent):
    allow_visits(agent)
    created = agent.create_task("Read https://example.com/a")
    paused = agent.pause_task(created["id"])
    assert paused["status"] == "paused"
    done = agent.resume_task(created["id"])
    assert done["status"] == "completed"
    created2 = agent.create_task("Read https://example.com/b")
    stopped = agent.stop_task(created2["id"])
    assert stopped["status"] == "stopped"
    assert agent.run_task(created2["id"])["status"] == "stopped"
    assert agent.fetcher.calls == ["https://example.com/a"]


def test_task_pause_requested_mid_run(agent):
    allow_visits(agent)
    holder = {}

    def pausing_fetcher(url):
        agent.pause_task(holder["id"])
        return {"status": 200, "html": PAGE, "final_url": url}

    agent.fetcher = pausing_fetcher
    created = agent.create_task(
        "Read https://example.com/a then https://example.com/b")
    holder["id"] = created["id"]
    task = agent.run_task(created["id"])
    assert task["status"] == "paused"
    assert task["steps"][0]["status"] == "done"
    agent.fetcher = fetcher_factory()
    done = agent.resume_task(created["id"])
    assert done["status"] == "completed"


def test_plan_via_chat_fn_and_heuristic_fallback(tmp_path):
    seen = []

    def chat_fn(messages):
        seen.append(messages)
        return json.dumps([
            {"action": "visit", "url": "https://example.com/x",
             "description": "Open it"},
            {"action": "teleport", "description": "bogus, dropped"},
            {"action": "summarize", "description": "Sum up"}])

    agent = BrowserAgent(tmp_path, fetcher=fetcher_factory(),
                         chat_fn=chat_fn, cdp_probe=lambda p: None)
    plan = agent.plan_task("do the thing password=hunter2")
    assert plan["source"] == "model"
    assert [s["action"] for s in plan["steps"]] == ["visit",
                                                    "summarize"]
    assert "hunter2" not in json.dumps(seen)  # redacted pre-model

    def broken_chat(messages):
        raise RuntimeError("model down")

    agent2 = BrowserAgent(tmp_path / "b", chat_fn=broken_chat)
    plan2 = agent2.plan_task("download the report from "
                             "https://example.com/r.pdf")
    assert plan2["source"] == "heuristic"
    assert [s["action"] for s in plan2["steps"]] == [
        "visit", "download", "summarize"]


def test_task_denied_visit_blocks(agent):
    agent.update_settings({"visit": "deny"})
    task = agent.run_task("Read https://example.com/shop")
    assert task["status"] == "blocked"
    assert agent.fetcher.calls == []


# ------------------------------------------------------------- detection
def test_detect_browsers_honest_cdp(agent, tmp_path):
    result = agent.detect_browsers()
    assert [b["name"] for b in result["browsers"]] == ["chrome",
                                                       "edge"]
    assert result["cdp_available"] is False
    assert result["controllable"] is False
    assert "remote-debugging-port" in result["note"]
    live = BrowserAgent(
        tmp_path / "live",
        cdp_probe=lambda port: {"Browser": "Chrome/130.0"})
    result = live.detect_browsers()
    assert result["cdp_available"] is True
    assert result["cdp_browser"] == "Chrome/130.0"
    status = agent.status()
    assert status["engine"]["click_type_submit"] is False
    assert status["settings"]["visit"] == "ask"
