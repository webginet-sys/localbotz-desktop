"""Messaging backend tests — settings, approved chats, connect /
disconnect / test per service, and the Free-plan gate.

Network is mocked — no real HTTP to Telegram/Discord. The gate test
uses library_limits with minted tokens, like test_bots.py.

Run:  python3 -m pip install -r requirements-dev.txt && \
        python3 -m pytest sidecar/tests/test_messaging.py -q
"""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import jwt  # noqa: E402

import messaging  # noqa: E402
from library_limits import library_limits  # noqa: E402
from localbotz_sidecar import Sidecar  # noqa: E402
from messaging import (connect_service, disconnect_service, get_messaging,  # noqa: E402
                       update_messaging)

check_service = messaging.test_service

from signing_key_fixture import private_key_pem  # noqa: E402

_TEST_KEY = private_key_pem()  # ephemeral TEST-ONLY keypair, see fixture
TOKEN = "123456:ABC-test-token"


@pytest.fixture()
def sc(tmp_path):
    return Sidecar(tmp_path, "http://127.0.0.1:9", "test")


def _mint(plan):
    now = int(time.time())
    claims = {
        "sub": "user_test", "license_id": "lic_test", "plan": plan,
        "features": ["messaging"] if plan in ("pro", "team") else [],
        "limits": {"bots": None, "routines": None, "devices": 2},
        "iat": now - 60, "exp": now + 30 * 86400,
        "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, _TEST_KEY, algorithm="EdDSA",
                      headers={"kid": "test-1"})


def _assert_no_secret(obj, secret=TOKEN):
    assert secret not in json.dumps(obj), "a secret leaked into a response"


# -- defaults + settings ---------------------------------------------------
def test_defaults_disabled(sc):
    out = get_messaging(sc)
    assert out["enabled"] is False
    assert out["allow_unattended"] is False
    assert out["folder"] == "" and out["deliver_to_bot"] == ""
    assert out["approved_chats"] == []
    assert all(s["state"] == "disabled" for s in out["services"].values())
    assert all(s["status"] == "Disabled" for s in out["services"].values())


def test_update_settings(sc):
    out = update_messaging(sc, {"enabled": True, "allow_unattended": False,
                                "folder": "Work", "deliver_to_bot": "bot_1"})
    assert out["enabled"] is True
    assert out["allow_unattended"] is False
    assert out["folder"] == "Work" and out["deliver_to_bot"] == "bot_1"
    # Unattended stays off unless explicitly turned on.
    assert get_messaging(sc)["allow_unattended"] is False


def test_update_validation(sc):
    with pytest.raises(ValueError):
        update_messaging(sc, {"enabled": "yes"})
    with pytest.raises(ValueError):
        update_messaging(sc, {"approved_chats": "not-a-list"})
    with pytest.raises(ValueError):
        update_messaging(sc, {"approved_add": ""})


# -- approved chats: one-to-one only, nobody added automatically ---------
def test_approved_chats_add_remove_dedupe(sc):
    out = update_messaging(sc, {"approved_add": "chat_1"})
    assert out["approved_chats"] == ["chat_1"]
    out = update_messaging(sc, {"approved_add": "chat_1"})
    assert out["approved_chats"] == ["chat_1"], "adding twice must not duplicate"
    out = update_messaging(sc, {"approved_add": "chat_2"})
    assert out["approved_chats"] == ["chat_1", "chat_2"]
    out = update_messaging(sc, {"approved_remove": "chat_1"})
    assert out["approved_chats"] == ["chat_2"]
    out = update_messaging(sc, {"approved_chats": ["a", "b", "a"]})
    assert out["approved_chats"] == ["a", "b"]
    # Connecting a service adds nobody.
    out = update_messaging(sc, {"approved_chats": []})
    assert out["approved_chats"] == []


# -- Telegram: real check --------------------------------------------------
def test_telegram_connect_200_connected(sc, monkeypatch):
    seen = {}

    def fake_get(url, headers):
        seen["url"] = url
        return 200, {"ok": True, "result": {"id": 1, "username": "lb_bot"}}

    monkeypatch.setattr(messaging, "_get_json", fake_get)
    out = connect_service(sc, "telegram", {"config": {"bot_token": TOKEN}})
    assert out["state"] == "connected"
    assert out["status"] == "Connected"
    assert seen["url"] == f"https://api.telegram.org/bot{TOKEN}/getMe"
    assert out["config"].get("bot_username") == "lb_bot"
    _assert_no_secret(out)
    _assert_no_secret(get_messaging(sc))


def test_telegram_connect_401_pending_restart(sc, monkeypatch):
    monkeypatch.setattr(messaging, "_get_json",
                        lambda u, h: (401, {"ok": False}))
    out = connect_service(sc, "telegram", {"config": {"bot_token": TOKEN}})
    assert out["state"] == "pending_restart"
    assert out["status"] == "Pending restart"
    assert "401" in out["error"]
    assert get_messaging(sc)["services"]["telegram"]["state"] == "pending_restart"
    assert sc.secret_present("messaging:telegram:bot_token")


def test_discord_connect_and_test(sc, monkeypatch):
    monkeypatch.setattr(messaging, "_get_json",
                        lambda u, h: (200, {"id": "9", "username": "lb"}))
    out = connect_service(sc, "discord", {"config": {"bot_token": "disc-token"}})
    assert out["state"] == "connected"
    # A later failed test moves it back to pending_restart.
    monkeypatch.setattr(messaging, "_get_json",
                        lambda u, h: (401, {"message": "401: Unauthorized"}))
    out = check_service(sc, "discord")
    assert out["state"] == "pending_restart"
    assert "401" in out["error"]


# -- WhatsApp: no cheap check ----------------------------------------------
def test_whatsapp_saved_not_checked(sc):
    out = connect_service(sc, "whatsapp", {"config": {
        "business_number": "+974 5000 0000", "access_token": "EAATest"}})
    assert out["state"] == "saved"
    assert out["status"] == "Saved, not checked"
    assert "WhatsApp Business" in out["detail"]
    assert out["config"]["business_number"] == "+974 5000 0000"
    _assert_no_secret(out, "EAATest")
    out = check_service(sc, "whatsapp")
    assert out["state"] == "saved"
    assert "No live check" in out["note"]


# -- disconnect + validation ------------------------------------------------
def test_disconnect_clears_secret_and_state(sc, monkeypatch):
    monkeypatch.setattr(messaging, "_get_json",
                        lambda u, h: (200, {"ok": True, "result": {}}))
    connect_service(sc, "telegram", {"config": {"bot_token": TOKEN}})
    out = disconnect_service(sc, "telegram")
    assert out["state"] == "disabled"
    assert out["config"] == {}
    assert not sc.secret_present("messaging:telegram:bot_token")


def test_unknown_service_and_missing_fields(sc):
    with pytest.raises(ValueError):
        connect_service(sc, "signal", {"config": {}})
    with pytest.raises(ValueError):
        disconnect_service(sc, "signal")
    with pytest.raises(ValueError):
        check_service(sc, "signal")
    with pytest.raises(ValueError):
        connect_service(sc, "telegram", {"config": {}})
    with pytest.raises(ValueError):
        check_service(sc, "telegram")


# -- Free-plan gate (library_limits) -----------------------------------------
def test_free_plan_has_no_messaging(sc):
    assert library_limits(sc)["messaging"] is False
    assert library_limits(sc)["plan"] == "free"


def test_pro_plan_has_messaging(sc):
    sc.store_token(_mint("pro"))
    assert library_limits(sc)["plan"] == "pro"
    assert library_limits(sc)["messaging"] is True


def test_team_plan_has_messaging(sc):
    sc.store_token(_mint("team"))
    assert library_limits(sc)["messaging"] is True
