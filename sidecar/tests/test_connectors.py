"""Connectors backend tests — save/list/delete, keychain secrets,
and the real live checks (network mocked — no real HTTP).

Run:  /home/hatch/workspace/.scratch/lb-license-venv/bin/python -m pytest sidecar/tests/test_connectors.py -q
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connectors  # noqa: E402
from connectors import (CONNECTOR_DEFS, delete_connector, list_connectors,  # noqa: E402
                        save_connector)
from localbotz_sidecar import Sidecar  # noqa: E402

check_connector = connectors.test_connector

TOKEN = "ghp_testtoken123"


@pytest.fixture()
def sc(tmp_path):
    return Sidecar(tmp_path, "http://127.0.0.1:9", "test")


def _by_name(items, name):
    return next(c for c in items if c["name"] == name)


def _assert_no_secret(obj, secret=TOKEN):
    assert secret not in json.dumps(obj), "a secret leaked into a response"


# -- list / save / delete ------------------------------------------------
def test_list_all_defs_unconnected(sc):
    items = list_connectors(sc)
    assert [c["name"] for c in items] == [d["name"] for d in CONNECTOR_DEFS]
    assert len(items) >= 7
    assert all(c["status"] == "Not connected" for c in items)
    assert all(not c["has_config"] for c in items)


def test_save_github_secret_never_returned(sc):
    saved = save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    assert saved["status"] == "Saved, not checked"
    assert saved["checked"] is False
    _assert_no_secret(saved)
    _assert_no_secret(list_connectors(sc))
    # The token is in the keychain, not the DB.
    with sc._db_lock, sc._connect() as conn:
        row = conn.execute(
            "SELECT config FROM connectors WHERE name = 'github'").fetchone()
    assert TOKEN not in row["config"]
    assert sc.secret_present("connector:github:token")


def test_save_public_fields_kept_secret_fields_not(sc):
    saved = save_connector(sc, {"name": "airtable", "config": {
        "api_key": "key_test123", "base_id": "appABC"}})
    assert saved["config"] == {"base_id": "appABC"}
    assert saved["status"] == "Saved, not checked"
    _assert_no_secret(saved, "key_test123")


def test_save_validation(sc):
    with pytest.raises(ValueError):
        save_connector(sc, {"name": "nope", "config": {}})
    with pytest.raises(ValueError):
        save_connector(sc, {"name": "github", "config": {}})
    with pytest.raises(ValueError):
        save_connector(sc, {"name": "github", "config": {"token": TOKEN,
                                                         "surprise": "x"}})
    with pytest.raises(ValueError):
        save_connector(sc, {"name": "github", "config": {"token": "  "}})


def test_save_blank_secret_keeps_stored_one(sc):
    save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    # Re-saving with the secret field blank (the UI never gets the
    # secret back) keeps the stored token instead of erroring.
    saved = save_connector(sc, {"name": "github", "config": {"token": ""}})
    assert saved["status"] == "Saved, not checked"
    assert sc.secret_present("connector:github:token")


def test_save_resets_checked(sc, monkeypatch):
    save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    monkeypatch.setattr(connectors, "_get_json", lambda u, h: (200, {}))
    assert check_connector(sc, "github")["status"] == "Connected"
    # Saving again (e.g. a new token) resets the check.
    saved = save_connector(sc, {"name": "github", "config": {"token": "ghp_new"}})
    assert saved["status"] == "Saved, not checked"
    assert saved["checked"] is False


def test_delete_removes_config_and_secret(sc):
    save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    assert delete_connector(sc, "github") is True
    assert delete_connector(sc, "github") is False
    assert delete_connector(sc, "nope") is False
    assert _by_name(list_connectors(sc), "github")["status"] == "Not connected"
    assert not sc.secret_present("connector:github:token")


# -- live checks (mocked network) ---------------------------------------
def test_github_check_200_connected(sc, monkeypatch):
    save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    seen = {}

    def fake_get(url, headers):
        seen["url"] = url
        seen["auth"] = headers.get("Authorization")
        return 200, {"login": "octocat"}

    monkeypatch.setattr(connectors, "_get_json", fake_get)
    out = check_connector(sc, "github")
    assert out["status"] == "Connected"
    assert seen["url"] == "https://api.github.com/user"
    assert seen["auth"] == f"Bearer {TOKEN}"
    _assert_no_secret(out)


def test_github_check_401_stays_saved_with_error(sc, monkeypatch):
    save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    monkeypatch.setattr(connectors, "_get_json", lambda u, h: (401, {}))
    out = check_connector(sc, "github")
    assert out["status"] == "Saved, not checked"
    assert out["checked"] is False
    assert "401" in out["error"]
    assert _by_name(list_connectors(sc), "github")["status"] == "Saved, not checked"


def test_github_check_unreachable_stays_saved(sc, monkeypatch):
    save_connector(sc, {"name": "github", "config": {"token": TOKEN}})
    monkeypatch.setattr(connectors, "_get_json",
                        lambda u, h: (0, {"error": "boom"}))
    out = check_connector(sc, "github")
    assert out["status"] == "Saved, not checked"
    assert "Could not reach GitHub" in out["error"]


def test_slack_check_ok_and_bad(sc, monkeypatch):
    save_connector(sc, {"name": "slack", "config": {"bot_token": "xoxb-test"}})
    monkeypatch.setattr(connectors, "_get_json",
                        lambda u, h: (200, {"ok": True, "user": "bot"}))
    assert check_connector(sc, "slack")["status"] == "Connected"
    monkeypatch.setattr(connectors, "_get_json",
                        lambda u, h: (200, {"ok": False, "error": "invalid_auth"}))
    out = check_connector(sc, "slack")
    # A failed re-check clears the earlier pass.
    assert out["status"] == "Saved, not checked"
    assert "invalid_auth" in out["error"]


def test_no_check_connector_honest(sc):
    save_connector(sc, {"name": "notion", "config": {"api_key": "secret_notion"}})
    out = check_connector(sc, "notion")
    assert out["status"] == "Saved, not checked"
    assert "No live check" in out["note"]
    _assert_no_secret(out, "secret_notion")


def test_test_unknown_and_unconfigured(sc):
    with pytest.raises(ValueError):
        check_connector(sc, "nope")
    with pytest.raises(ValueError):
        check_connector(sc, "github")
