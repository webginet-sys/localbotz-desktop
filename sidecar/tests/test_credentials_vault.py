"""Secure Credentials Store tests — encryption round-trip, masking,
permission gate, reveal re-auth, CSV import duplicates, audit secrecy,
and no plaintext on disk. Fake credentials only; no network.

Run:  python -m pytest sidecar/tests/test_credentials_vault.py -q
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from credentials_vault import (  # noqa: E402
    VaultAuthError, VaultError, VaultLockedError, VaultPermissionError,
    VaultStore, generate_password, mask_username, normalize_domain)
from multiagent import aes_gcm_decrypt, aes_gcm_encrypt  # noqa: E402

USERNAME = "wallet@gmail.com"
PASSWORD = "correct-horse-battery-staple-42!"
API_KEY = "sk-test-0123456789abcdefWXYZ"
NOTES = "recovery codes in the blue drawer"
PASSPHRASE = "a-long-vault-passphrase"


class FakeSidecar:
    """Sidecar secret-store seam: in-memory, reports file fallback."""

    def __init__(self, keychain="file"):
        self.secrets = {}
        self.keychain = keychain

    def store_secret(self, name, value):
        self.secrets[name] = value
        return {"stored": True, "keychain": self.keychain}

    def get_secret(self, name):
        return self.secrets.get(name)


@pytest.fixture()
def store(tmp_path):
    return VaultStore(tmp_path, sidecar=FakeSidecar())


def add_login(store, **overrides):
    fields = {"site": "Gmail", "domain": "https://www.gmail.com/login",
              "username": USERNAME, "password": PASSWORD,
              "notes": NOTES, "permission": "ask"}
    fields.update(overrides)
    return store.create(**fields)


# ------------------------------------------------------------ crypto base

def test_aes_gcm_nist_vector_via_reused_implementation():
    # NIST GCM spec, 256-bit zero key/IV, one zero plaintext block.
    ct, tag = aes_gcm_encrypt(bytes(32), bytes(12), bytes(16))
    assert ct.hex() == "cea7403d4d606b6e074ec5d3baf39d18"
    assert tag.hex() == "d0d1c8a799996bf0265b98b5d48ab919"
    assert aes_gcm_decrypt(bytes(32), bytes(12), ct, tag) == bytes(16)


def test_mask_username_example():
    assert mask_username("wallet@gmail.com") == "w***et@g***.com"
    assert mask_username("ab@x.io") == "a***@x***.io"
    assert mask_username("alice") == "a***ce"
    assert normalize_domain("https://www.Example.COM/a?b=1") \
        == "example.com"


def test_generate_password():
    password = generate_password(24)
    assert len(password) == 24
    assert any(c.islower() for c in password)
    assert any(c.isupper() for c in password)
    assert any(c.isdigit() for c in password)
    assert generate_password(16) != generate_password(16)
    with pytest.raises(VaultError):
        generate_password(4)


# ------------------------------------------------------------ CRUD + masking

def test_round_trip_and_masked_list(store):
    created = add_login(store)
    assert created["domain"] == "gmail.com"
    assert created["username_masked"] == "w***et@g***.com"
    assert "password" not in created and "username" not in created

    api = store.create(site="OpenAI", domain="api.openai.com",
                       username="david", password=API_KEY,
                       kind="api_key", provider="OpenAI",
                       permission="allow")
    assert api["api_key_last4"] == "••••WXYZ"
    assert api["last4"] == "WXYZ"
    # Provider-only API-key entries (no site/domain) also work.
    key_only = store.create(kind="api_key", provider="Anthropic",
                            username="david", password=API_KEY)
    assert key_only["domain"] == "anthropic"
    store.delete(key_only["id"])

    listed = store.list_entries()
    assert {e["site"] for e in listed} == {"Gmail", "OpenAI"}
    blob = json.dumps(listed)
    assert PASSWORD not in blob and API_KEY not in blob
    assert USERNAME not in blob and NOTES not in blob

    # Blank username/password on update keeps the saved values.
    kept = store.update(created["id"], username="", password="",
                        expires_at="2030-01-01")
    assert kept["expires_at"] == "2030-01-01"
    updated = store.update(created["id"], permission="allow",
                           password="new-password-99!")
    assert updated["permission"] == "allow"
    token = store.unlock()["reauth_token"]
    revealed = store.reveal(created["id"], reauth_token=token)
    assert revealed["username"] == USERNAME
    assert revealed["password"] == "new-password-99!"
    assert revealed["notes"] == NOTES
    assert store.get(created["id"])["last_used"] is not None

    assert store.delete(api["id"]) == {"deleted": True, "id": api["id"]}
    assert [e["site"] for e in store.list_entries()] == ["Gmail"]


def test_stored_entry_shape_and_no_plaintext_on_disk(store, tmp_path):
    add_login(store)
    store.create(site="OpenAI", domain="api.openai.com", username="david",
                 password=API_KEY, kind="api_key", provider="OpenAI")
    raw = (tmp_path / "vault" / "credentials.json").read_text()
    for secret in (USERNAME, PASSWORD, API_KEY, NOTES):
        assert secret not in raw
    data = json.loads(raw)
    assert set(data["entries"][0]) == {
        "id", "site", "domain", "username_enc", "password_enc",
        "notes_enc", "permission", "expiry", "kind", "provider",
        "created", "updated", "last_used"}
    for field in ("username_enc", "password_enc", "notes_enc"):
        assert data["entries"][0][field]["alg"] == "aes-256-gcm"
    audit_raw = (tmp_path / "vault" / "audit.jsonl").read_text()
    for secret in (USERNAME, PASSWORD, API_KEY, NOTES):
        assert secret not in audit_raw


def test_validation(store):
    with pytest.raises(VaultError):
        add_login(store, permission="sometimes")
    with pytest.raises(VaultError):
        add_login(store, kind="cookie")
    with pytest.raises(VaultError):
        add_login(store, domain="not a domain!!")
    with pytest.raises(VaultError):
        add_login(store, expiry="next Tuesday")


# ------------------------------------------------------------ reveal re-auth

def test_reveal_requires_reauth(store):
    entry = add_login(store)
    with pytest.raises(VaultAuthError):
        store.reveal(entry["id"])
    with pytest.raises(VaultAuthError):
        store.reveal(entry["id"], reauth_token="bogus-token")
    session = store.unlock(ttl_seconds=60)
    assert store.reveal(entry["id"],
                        reauth_token=session["reauth_token"]
                        )["password"] == PASSWORD
    # A live unlock session alone also authorises reveal (the UI
    # unlocks once, then reveals within the TTL).
    assert store.reveal(entry["id"])["password"] == PASSWORD
    # Expire the session: reveal must fail again, token or not.
    store._sessions = {h: 0 for h in store._sessions}
    with pytest.raises(VaultAuthError):
        store.reveal(entry["id"], reauth_token=session["reauth_token"])
    with pytest.raises(VaultAuthError):
        store.reveal(entry["id"])
    denied = [a for a in store.audit_log()
               if a["event"] == "reveal" and a["result"] == "denied"]
    assert len(denied) == 4


def test_admin_passphrase_reauth(store):
    entry = add_login(store)
    assert store.status()["configured"] is False
    # First unlock with a passphrase sets it as the admin passphrase.
    store.unlock(PASSPHRASE)
    assert store.status()["configured"] is True
    assert store.status()["count"] == 1
    store.lock()
    with pytest.raises(VaultAuthError):
        store.unlock()  # passphrase now required
    with pytest.raises(VaultAuthError):
        store.unlock("wrong-passphrase-here")
    with pytest.raises(VaultAuthError):
        store.reveal(entry["id"], passphrase="wrong-passphrase-here")
    assert store.reveal(entry["id"], passphrase=PASSPHRASE
                        )["password"] == PASSWORD
    token = store.unlock(PASSPHRASE)["reauth_token"]
    assert store.reveal(entry["id"], reauth_token=token
                        )["password"] == PASSWORD
    assert store.status()["reauth_method"] == "passphrase"


def test_passphrase_mode_locked_until_unlock(tmp_path):
    vault = VaultStore(tmp_path)  # no sidecar/provider -> passphrase
    assert vault.status()["master_key_mode"] == "passphrase"
    assert vault.status()["locked"] is True
    with pytest.raises(VaultLockedError):
        add_login(vault)
    with pytest.raises(VaultAuthError):
        vault.unlock("short")
    vault.unlock(PASSPHRASE)  # first unlock sets it
    entry = add_login(vault)
    vault.lock()
    with pytest.raises(VaultLockedError):
        vault.list_entries()
    with pytest.raises(VaultAuthError):
        vault.unlock("wrong-passphrase-here")
    # Reveal directly with the passphrase verifier.
    assert vault.reveal(entry["id"], passphrase=PASSPHRASE
                        )["password"] == PASSWORD
    # A fresh instance over the same dir needs the same passphrase,
    # and opening it in sidecar mode is refused.
    reopened = VaultStore(tmp_path)
    reopened.unlock(PASSPHRASE)
    assert reopened.list_entries()[0]["username_masked"] \
        == "w***et@g***.com"
    with pytest.raises(VaultError):
        VaultStore(tmp_path, sidecar=FakeSidecar()).list_entries()
    raw = (tmp_path / "vault" / "credentials.json").read_text()
    assert PASSWORD not in raw and PASSPHRASE not in raw


def test_passphrase_change_reencrypts(tmp_path):
    vault = VaultStore(tmp_path)
    vault.unlock(PASSPHRASE)
    entry = add_login(vault)
    vault.change_passphrase(PASSPHRASE, "an-even-longer-passphrase")
    vault.lock()
    with pytest.raises(VaultAuthError):
        vault.unlock(PASSPHRASE)
    vault.unlock("an-even-longer-passphrase")
    token = vault.unlock("an-even-longer-passphrase")["reauth_token"]
    assert vault.reveal(entry["id"], reauth_token=token
                        )["password"] == PASSWORD


def test_master_key_provider_and_status_honesty(tmp_path):
    key = bytes(range(32))
    vault = VaultStore(tmp_path / "a", master_key_provider=lambda: key)
    add_login(vault)
    assert vault.status()["master_key_mode"] == "provider"
    # Wrong key against the same vault is detected, not garbage out.
    wrong = VaultStore(tmp_path / "a",
                       master_key_provider=lambda: bytes(32))
    with pytest.raises(VaultError):
        wrong.list_entries()
    # Sidecar fallback is reported as a file, not as a keychain.
    sidecar_vault = VaultStore(tmp_path / "b", sidecar=FakeSidecar())
    add_login(sidecar_vault)
    source = sidecar_vault.status()["master_key_source"]
    assert "0600-file fallback" in source
    assert "not" in source and "DPAPI" in source
    # The generated master key went to the secret store, not the vault.
    raw = (tmp_path / "b" / "vault" / "credentials.json").read_text()
    assert list(sidecar_vault.sidecar.secrets.values())[0] not in raw


# ------------------------------------------------------------ agent gate

def test_agent_permission_gate(store):
    ask = add_login(store, permission="ask")
    allow = store.create(site="GitHub", domain="github.com",
                         username="david-dev", password="gh-password-1",
                         permission="allow")
    store.create(site="Bank", domain="bank.example.com",
                 username="david", password="bank-password-1",
                 permission="never")
    store.create(site="Old", domain="old.example.com", username="david",
                 password="old-password-1", permission="allow",
                 expiry="2020-01-01")

    handle = store.agent_request("mail.gmail.com")  # subdomain match
    assert handle["requires_approval"] is True
    assert handle["username_masked"] == "w***et@g***.com"
    assert PASSWORD not in json.dumps(handle)
    # 'ask' without approval: denied (and the handle is burned).
    with pytest.raises(VaultPermissionError):
        store.agent_fill(handle["handle_id"], approved=False)
    with pytest.raises(VaultPermissionError):
        store.agent_fill(handle["handle_id"], approved=True)
    handle = store.agent_request("gmail.com")
    filled = store.agent_fill(handle["handle_id"], approved=True)
    assert filled == {"site": "Gmail", "domain": "gmail.com",
                      "username": USERNAME, "password": PASSWORD,
                      "kind": "password"}
    # Single use.
    with pytest.raises(VaultPermissionError):
        store.agent_fill(handle["handle_id"], approved=True)

    handle = store.agent_request("github.com")
    assert handle["requires_approval"] is False
    assert store.agent_fill(handle["handle_id"]
                            )["password"] == "gh-password-1"
    assert store.get(allow["id"])["last_used"] is not None
    assert store.get(ask["id"])["last_used"] is not None

    with pytest.raises(VaultPermissionError):
        store.agent_request("bank.example.com")     # never
    with pytest.raises(VaultPermissionError):
        store.agent_request("old.example.com")      # expired
    with pytest.raises(VaultPermissionError):
        store.agent_request("unknown.example.com")  # not saved
    with pytest.raises(VaultPermissionError):
        store.agent_fill("no-such-handle", approved=True)


# ------------------------------------------------------------ CSV import

CHROME_CSV = """name,url,username,password,note
Gmail,https://mail.google.com/,wallet@gmail.com,chrome-pass-1,main
GitHub,https://github.com/login,david-dev,gh-pass-1,
Gmail again,https://mail.google.com/,wallet@gmail.com,other-pass,dup
Broken,,nobody,,
"""

BITWARDEN_CSV = """folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,login_password,login_totp
,,login,Example Bank,branch note,,0,https://bank.example.com/login,david,bank-pass-1,
,,card,My Card,,,,,,,
,,login,Gmail,, ,0,https://mail.google.com,wallet@gmail.com,chrome-pass-1,
"""


def test_csv_import_chrome_and_duplicates(store, tmp_path):
    report = store.import_csv(CHROME_CSV)
    assert report == {"source": "chrome", "imported": 2,
                      "duplicates": 1, "skipped": 1, "errors": []}
    listed = {e["domain"]: e for e in store.list_entries()}
    assert listed["mail.google.com"]["username_masked"] \
        == "w***et@g***.com"
    assert listed["mail.google.com"]["permission"] == "ask"
    # Re-importing the same file imports nothing new.
    again = store.import_csv(CHROME_CSV)
    assert again["imported"] == 0 and again["duplicates"] == 3
    raw = (tmp_path / "vault" / "credentials.json").read_text()
    assert "chrome-pass-1" not in raw and "gh-pass-1" not in raw


def test_csv_import_bitwarden(store):
    store.import_csv(CHROME_CSV)
    report = store.import_csv(BITWARDEN_CSV)
    assert report["source"] == "bitwarden"
    assert report["imported"] == 1      # the bank login
    assert report["duplicates"] == 1    # Gmail already imported
    assert report["skipped"] == 1       # the card row
    with pytest.raises(VaultError):
        store.import_csv("a,b,c\n1,2,3\n")


# ------------------------------------------------------------ backup

def test_encrypted_backup_round_trip(store, tmp_path):
    add_login(store)
    store.create(site="OpenAI", domain="api.openai.com", username="david",
                 password=API_KEY, kind="api_key", provider="OpenAI",
                 permission="allow")
    envelope = store.export_backup("backup-password-123")
    blob = json.dumps(envelope)
    assert PASSWORD not in blob and API_KEY not in blob
    assert envelope["entry_count"] == 2
    with pytest.raises(VaultError):
        store.export_backup("short")

    restored = VaultStore(tmp_path / "restored", sidecar=FakeSidecar())
    with pytest.raises(VaultAuthError):
        restored.import_backup(envelope, "wrong-backup-password")
    report = restored.import_backup(json.dumps(envelope),
                                    "backup-password-123")
    assert report == {"mode": "merge", "imported": 2,
                      "duplicates": 0, "skipped": 0}
    # Merge again: all duplicates. Replace: clean restore.
    assert restored.import_backup(envelope, "backup-password-123"
                                  )["duplicates"] == 2
    assert restored.import_backup(envelope, "backup-password-123",
                                  mode="replace")["imported"] == 2
    token = restored.unlock()["reauth_token"]
    gmail = [e for e in restored.list_entries()
             if e["domain"] == "gmail.com"][0]
    assert restored.reveal(gmail["id"], reauth_token=token
                           )["password"] == PASSWORD


# ------------------------------------------------------------ audit

def test_audit_log_has_events_but_no_secrets(store, tmp_path):
    entry = add_login(store)
    token = store.unlock()["reauth_token"]
    store.reveal(entry["id"], reauth_token=token)
    handle = store.agent_request("gmail.com")
    store.agent_fill(handle["handle_id"], approved=True)
    store.import_csv(CHROME_CSV)
    store.export_backup("backup-password-123")
    events = [a["event"] for a in store.audit_log()]
    for expected in ("create", "unlock", "reveal", "agent_request",
                     "agent_fill", "import_csv", "export_backup"):
        assert expected in events
    raw = (tmp_path / "vault" / "audit.jsonl").read_text()
    for secret in (USERNAME, PASSWORD, NOTES, token,
                   "chrome-pass-1", "backup-password-123"):
        assert secret not in raw
