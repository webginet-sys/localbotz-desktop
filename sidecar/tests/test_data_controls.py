"""Data Controls tests — settings/telemetry honesty, storage
accounting, secret-free export (plain + encrypted), memory import
into the review queue, retention, and scoped resets with the
type-to-confirm gate (license/vault kept or deleted per scope)."""

import base64
import io
import json
import sqlite3
import sys
import threading
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_memory import MemoryStore
from data_controls import (DataControls, DataControlsError,
                           decrypt_export, scrub_secrets)

API_SECRET = "sk-" + "A" * 24
GH_SECRET = "ghp_" + "B" * 24
LICENSE_VALUE = "license-token-value-123"
VAULT_VALUE = "vault-entry-value-456"
SETTINGS_SECRET = "settings-secret-value-789"


class FakeSidecar:
    """Minimal sidecar surface DataControls hooks into."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / "localbotz.db"
        self._db_lock = threading.Lock()
        self._agent_memory = None
        self.cleared_token = False
        self.deleted_secrets = []

    def agent_memory(self):
        if self._agent_memory is None:
            self._agent_memory = MemoryStore(self.data_dir)
        return self._agent_memory

    def list_sessions(self):
        return [{"id": "ses_1", "title": "Hello"}]

    def get_session(self, sid):
        return {"id": sid, "title": "Hello", "messages": [
            {"id": 1, "role": "user", "content": "hi there"},
            {"id": 2, "role": "assistant",
             "content": f"your key {API_SECRET} is noted"}]}

    def get_settings(self):
        return {"theme": "dark", "api_key": SETTINGS_SECRET,
                "max_tokens": 4096,
                "nested": {"refresh_token": GH_SECRET}}

    def clear_token(self):
        self.cleared_token = True
        path = self.data_dir / "keychain" / "license_token"
        if path.exists():
            path.unlink()

    def delete_secret(self, name):
        self.deleted_secrets.append(name)


def seed(data_dir: Path) -> FakeSidecar:
    """A realistic data dir with secrets in every place they hide."""
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(data_dir / "localbotz.db")
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT,
            folder TEXT, model TEXT, permission_mode TEXT,
            created_at INTEGER, updated_at INTEGER);
        CREATE TABLE messages (id INTEGER PRIMARY KEY,
            session_id TEXT, role TEXT, content TEXT, model TEXT,
            tokens INTEGER, stopped INTEGER, created_at INTEGER);
        CREATE TABLE artifacts (id TEXT PRIMARY KEY,
            session_id TEXT, title TEXT, kind TEXT, filename TEXT,
            path TEXT, created_at INTEGER, updated_at INTEGER);
        CREATE TABLE tool_log (id INTEGER PRIMARY KEY, ts INTEGER,
            session_id TEXT, run_id TEXT, tool TEXT, target TEXT,
            allowed INTEGER, reason TEXT, duration_ms INTEGER);
        CREATE TABLE session_approvals (session_id TEXT,
            tool TEXT, scope TEXT, created_at INTEGER);
        CREATE TABLE usage_events (id INTEGER PRIMARY KEY,
            ts INTEGER, model TEXT, tokens INTEGER, kind TEXT);
        INSERT INTO meta VALUES ('install_id', 'install-abc');
        INSERT INTO settings VALUES ('theme', '"dark"');
        INSERT INTO sessions VALUES ('ses_1', 'Hello', '', 'm',
            'ask', 100, 200);
        INSERT INTO messages VALUES (1, 'ses_1', 'user', 'hi',
            '', 0, 0, 100);
        INSERT INTO tool_log VALUES (1, 100, 'ses_1', '', 'read',
            'x', 1, '', 5);
        """)
    conn.commit()
    conn.close()

    (data_dir / "keychain").mkdir()
    (data_dir / "keychain" / "license_token").write_text(LICENSE_VALUE)
    (data_dir / "keychain" / "secret-openai").write_text(API_SECRET)
    (data_dir / "vault").mkdir()
    (data_dir / "vault" / "credentials.json").write_text(json.dumps({
        "format": "localbotz-vault", "version": 1,
        "entries": [{"id": "e1", "site": "example.com",
                     "password": VAULT_VALUE},
                    {"id": "e2", "site": "other.example"}]}))
    (data_dir / "office").mkdir()
    (data_dir / "office" / "goals.json").write_text(json.dumps(
        [{"id": "g1", "title": "Ship LocalBotz"}]))
    (data_dir / "office" / "settings.json").write_text(json.dumps(
        {"smtp_host": "mail.example",
         "smtp_password": SETTINGS_SECRET}))
    (data_dir / "library").mkdir()
    (data_dir / "library" / "index.json").write_text(json.dumps(
        {"items": [{"id": "i1", "title": "Doc"}], "suppressed": []}))
    (data_dir / "library" / "spaces.json").write_text(json.dumps(
        {"spaces": [{"id": "s1", "name": "Work"}]}))
    (data_dir / "multiagent").mkdir()
    (data_dir / "multiagent" / "transcripts.json").write_text("[]")
    (data_dir / "logs").mkdir()
    (data_dir / "logs" / "app.log").write_text("started\n")

    sidecar = FakeSidecar(data_dir)
    store = sidecar.agent_memory()
    store.add({"title": "Prefers short answers",
               "content": "David prefers short, warm replies.",
               "kind": "preference"})
    return sidecar


@pytest.fixture()
def env(tmp_path):
    sidecar = seed(tmp_path)
    return tmp_path, sidecar, DataControls(tmp_path, sidecar=sidecar)


def unzip(result) -> dict:
    raw = base64.b64decode(result["content_b64"])
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return {name: zf.read(name).decode("utf-8")
                for name in zf.namelist()}


# -- settings / telemetry ------------------------------------------------

def test_defaults_are_private_and_honest(env):
    _, _, dc = env
    settings = dc.get_settings()
    assert settings["share_anonymous_usage"] is False
    assert settings["telemetry_endpoint"] == ""
    assert settings["retention"] == {"chat_days": 0, "logs_days": 0,
                                     "auto_delete": False}
    status = dc.status()
    assert status["telemetry"]["sending"] is False
    assert "Nothing is sent" in status["telemetry"]["message"]
    assert status["confirm_text"] == "RESET"


def test_update_settings_persists_and_validates(env):
    tmp_path, _, dc = env
    updated = dc.update_settings({
        "share_anonymous_usage": True,
        "telemetry_endpoint": "https://example.com/telemetry",
        "retention": {"chat_days": 90, "auto_delete": True}})
    assert updated["retention"]["chat_days"] == 90
    assert updated["retention"]["logs_days"] == 0
    # Still honest: no sender in this build.
    telemetry = dc.telemetry_status()
    assert telemetry["sending"] is False
    assert "no telemetry sender" in telemetry["message"]
    # Persisted across instances.
    assert DataControls(tmp_path).get_settings() == updated
    with pytest.raises(DataControlsError):
        dc.update_settings(
            {"telemetry_endpoint": "http://evil.example/x"})
    with pytest.raises(DataControlsError):
        dc.update_settings({"retention": {"chat_days": -1}})


# -- storage ---------------------------------------------------------------

def test_storage_summary_categories_and_vault_count_only(env):
    _, _, dc = env
    dc.update_settings({})  # creates data-controls/settings.json
    summary = dc.storage_summary()
    cats = summary["categories"]
    for name in ("chats", "memory", "office", "library", "logs",
                 "settings"):
        assert cats[name]["bytes"] > 0, name
        assert cats[name]["files"] >= 1, name
    assert cats["vault"]["count"] == 2
    assert cats["vault"]["bytes"] is None
    assert summary["total_bytes"] == sum(
        c["bytes"] for c in cats.values() if c["bytes"] is not None)


# -- export ------------------------------------------------------------------

def test_export_is_secret_free(env):
    _, _, dc = env
    result = dc.export_information()
    assert result["filename"].endswith(".zip")
    assert result["encrypted"] is False
    files = unzip(result)
    assert {"manifest.json", "chats.json", "memory.json",
            "settings.json", "office/goals.json",
            "library/index.json", "library/spaces.json",
            "README.txt"} <= set(files)
    blob = "\n".join(files.values())
    for secret in (API_SECRET, GH_SECRET, LICENSE_VALUE,
                   VAULT_VALUE, SETTINGS_SECRET):
        assert secret not in blob
    assert "vault" not in " ".join(files) or \
        "credentials" not in " ".join(files)
    assert not any("keychain" in name or "license" in name
                   for name in files)
    manifest = json.loads(files["manifest.json"])
    assert manifest["counts"]["sessions"] == 1
    assert manifest["counts"]["messages"] == 2
    assert manifest["counts"]["memories"] == 1
    assert manifest["counts"]["goals"] == 1
    assert manifest["counts"]["library_items"] == 1
    assert manifest["redactions"] >= 3
    settings = json.loads(files["settings.json"])
    assert settings["app"]["theme"] == "dark"
    assert settings["app"]["max_tokens"] == 4096  # not a secret key
    assert "api_key" not in settings["app"]
    memory = json.loads(files["memory.json"])
    assert memory["memories"][0]["title"] == "Prefers short answers"


def test_export_without_sidecar_reads_disk(tmp_path):
    seed(tmp_path)
    dc = DataControls(tmp_path)  # no sidecar hooks
    files = unzip(dc.export_information())
    chats = json.loads(files["chats.json"])
    assert chats["sessions"][0]["messages"][0]["content"] == "hi"
    assert LICENSE_VALUE not in "\n".join(files.values())


def test_export_encrypted_round_trip(env):
    _, _, dc = env
    with pytest.raises(DataControlsError):
        dc.export_information(encrypted=True, password="short")
    result = dc.export_information(encrypted=True,
                                   password="correct horse battery")
    assert result["filename"].endswith(".lbexport")
    envelope = json.loads(base64.b64decode(result["content_b64"]))
    assert envelope["format"] == "localbotz-data-export"
    assert API_SECRET not in json.dumps(envelope)
    zip_bytes = decrypt_export(envelope, "correct horse battery")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        assert "manifest.json" in zf.namelist()
    with pytest.raises(DataControlsError):
        decrypt_export(envelope, "wrong password here")


def test_scrub_secrets_keeps_benign_keys():
    cleaned = scrub_secrets(
        {"max_tokens": 10, "token": "x", "note": f"key {API_SECRET}"})
    assert cleaned == {"max_tokens": 10, "note": "key [redacted]"}


# -- import ------------------------------------------------------------------

def test_import_json_queues_for_review(env):
    _, sidecar, dc = env
    payload = {"format": "localbotz-agent-memory", "version": 1,
               "memories": [
                   {"title": "Office in Doha",
                    "content": "The office is in Doha.",
                    "kind": "fact"},
                   {"title": "Bad", "content": f"key {API_SECRET}"},
                   {"title": "Office in Doha",
                    "content": "The office is in Doha."}]}
    result = dc.import_memory("memories.json", json.dumps(payload))
    assert result["format"] == "json"
    assert result["review_queue"] is True
    assert result["queued"] == 1
    assert result["skipped_secrets"] == 1
    assert result["duplicates"] == 1
    review = sidecar.agent_memory().list_review()
    assert [r["title"] for r in review] == ["Office in Doha"]
    # Queued only — not saved as a memory.
    assert sidecar.agent_memory().stats()["total"] == 1


def test_import_markdown_and_text_without_sidecar(tmp_path):
    dc = DataControls(tmp_path)
    md = ("# Coffee\nPrefers tea in the morning.\n\n"
          "## Projects\nLocalBotz ships on Windows first.\n")
    result = dc.import_memory("notes.md", md)
    assert result["format"] == "markdown"
    assert result["review_queue"] is False
    assert result["queued"] == 0
    assert [c["title"] for c in result["candidates"]] == \
        ["Coffee", "Projects"]
    bullets = dc.import_memory(
        "list.txt", "- First fact here\n- Second fact here\n")
    assert len(bullets["candidates"]) == 2
    with pytest.raises(DataControlsError):
        dc.import_memory("empty.txt", "   ")
    with pytest.raises(DataControlsError):
        dc.import_memory("bad.json", "{not json")


# -- retention -----------------------------------------------------------------

def test_retention_noop_until_auto_delete(env):
    _, _, dc = env
    assert dc.apply_retention()["applied"] is False
    dc.update_settings({"retention": {"chat_days": 1,
                                      "logs_days": 1,
                                      "auto_delete": True}})
    result = dc.apply_retention()
    assert result["applied"] is True
    # Seeded session/tool_log timestamps are ancient (epoch 100/200).
    assert result["deleted"]["sessions"] == 1
    assert result["deleted"]["tool_log"] == 1


# -- reset -----------------------------------------------------------------------

def test_reset_confirm_gate(env):
    tmp_path, _, dc = env
    for bad in ("", "reset", "RESET!", None):
        with pytest.raises(DataControlsError):
            dc.reset("chats", bad)
    # Nothing deleted, denial audited.
    assert (tmp_path / "multiagent" / "transcripts.json").exists()
    assert any(a["event"] == "reset" and a["result"] == "denied"
               for a in dc.audit_log())
    with pytest.raises(DataControlsError):
        dc.reset("everything", "RESET")


def test_reset_chats_keeps_everything_else(env):
    tmp_path, sidecar, dc = env
    result = dc.reset("chats", "RESET")
    assert result["tables_cleared"]["sessions"] == 1
    assert not (tmp_path / "multiagent" / "transcripts.json").exists()
    assert (tmp_path / "keychain" / "license_token").exists()
    assert (tmp_path / "vault" / "credentials.json").exists()
    assert (tmp_path / "office" / "goals.json").exists()
    assert sidecar.agent_memory().stats()["total"] == 1
    assert any(a["event"] == "reset" and a["ok"]
               for a in dc.audit_log())


def test_reset_memory_keeps_chats_and_license(env):
    tmp_path, sidecar, dc = env
    dc.reset("memory", "RESET")
    assert sidecar.agent_memory().stats()["total"] == 0
    assert sidecar.agent_memory().list_review() == []
    conn = sqlite3.connect(tmp_path / "localbotz.db")
    assert conn.execute(
        "SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    conn.close()
    assert (tmp_path / "keychain" / "license_token").exists()
    assert (tmp_path / "vault" / "credentials.json").exists()


def test_reset_everything_except_license_credentials(env):
    tmp_path, sidecar, dc = env
    result = dc.reset("everything_except_license_credentials",
                      "RESET", backup_first=True)
    # Backup taken before deletion still holds the chats.
    backup_files = unzip(result["backup"])
    assert json.loads(backup_files["chats.json"])["sessions"]
    # License + credentials kept, install id kept.
    assert (tmp_path / "keychain" / "license_token").read_text() \
        == LICENSE_VALUE
    assert (tmp_path / "keychain" / "secret-openai").exists()
    assert (tmp_path / "vault" / "credentials.json").exists()
    conn = sqlite3.connect(tmp_path / "localbotz.db")
    assert conn.execute(
        "SELECT value FROM meta WHERE key='install_id'"
    ).fetchone()[0] == "install-abc"
    assert conn.execute(
        "SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM settings").fetchone()[0] == 0
    conn.close()
    # Everything else gone / emptied.
    assert not (tmp_path / "office").exists()
    assert not (tmp_path / "library").exists()
    assert not (tmp_path / "logs").exists()
    assert sidecar.agent_memory().stats()["total"] == 0
    assert dc.get_settings()["share_anonymous_usage"] is False
    assert any(a["event"] == "reset" for a in dc.audit_log())


def test_reset_factory_deletes_license_and_vault(env):
    tmp_path, sidecar, dc = env
    with pytest.raises(DataControlsError):
        dc.reset("factory", "yes")
    assert (tmp_path / "vault" / "credentials.json").exists()
    result = dc.reset("factory", "RESET")
    assert sidecar.cleared_token is True
    assert "elevenlabs-api-key" in sidecar.deleted_secrets
    assert not (tmp_path / "vault").exists()
    assert not (tmp_path / "keychain").exists()
    assert not (tmp_path / "office").exists()
    assert not (tmp_path / "data-controls").exists()
    # Empty-schema DB remains while the sidecar is running, and the
    # result is honest about it; meta/install id is cleared.
    assert any("empty schema" in k for k in result["kept"])
    conn = sqlite3.connect(tmp_path / "localbotz.db")
    assert conn.execute(
        "SELECT COUNT(*) FROM meta").fetchone()[0] == 0
    conn.close()
    assert result["audit"]["event"] == "reset"


def test_reset_factory_without_sidecar_removes_db(tmp_path):
    seed(tmp_path)
    dc = DataControls(tmp_path)
    result = dc.reset("factory", "RESET")
    assert result["kept"] == []
    assert list(tmp_path.iterdir()) == []
