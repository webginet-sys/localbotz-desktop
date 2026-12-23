"""Permissions core tests — decision matrix, overrides, revoke,
protocol blocking, approval audit log, high-risk rule, persistence.

Run:  python -m pytest sidecar/tests/test_permissions.py -q
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from permissions import (  # noqa: E402
    AUDIT_CAP, DEFAULT_PROTOCOLS, PROTOCOLS, PermissionStore,
)

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


@pytest.fixture()
def store(tmp_path):
    return PermissionStore(tmp_path, now_fn=lambda: NOW)


def decision(store, *args, **kwargs):
    return store.check(*args, **kwargs)["decision"]


# ---------------------------------------------------------------- defaults
def test_fresh_defaults_and_state_shape(store, tmp_path):
    state = store.state()
    assert state["action_default"] == "ask_some"
    assert state["web_default"] == "ask_some"
    assert set(state["items"]) == {
        "connectors", "websites", "spaces", "scheduled", "protocols"}
    assert state["items"]["protocols"] == DEFAULT_PROTOCOLS
    assert set(state["items"]["protocols"]) == set(PROTOCOLS)
    assert state["audit"] == []
    # nothing written until the first mutation
    assert not (tmp_path / "permissions.json").exists()
    store.set_defaults(web_default="always_ask")
    on_disk = json.loads((tmp_path / "permissions.json").read_text())
    assert on_disk["web_default"] == "always_ask"
    assert on_disk["action_default"] == "ask_some"


def test_set_defaults_validation(store):
    assert store.set_defaults(action_default="always-ask") == {
        "action_default": "always_ask", "web_default": "ask_some"}
    assert store.update_settings({"web_default": "always_ask"})[
        "web_default"] == "always_ask"
    with pytest.raises(ValueError):
        store.set_defaults(action_default="never_ask")
    # failed update leaves the previous value in place
    assert store.get_settings()["action_default"] == "always_ask"


# ------------------------------------------------------------------- matrix
@pytest.mark.parametrize("risk,familiar,expected", [
    ("low", True, "allow"),
    ("low", False, "ask"),
    ("share", True, "ask"),
    ("share", False, "ask"),
    ("important", True, "ask"),
    ("important", False, "ask"),
    ("high", True, "ask"),
    ("high", False, "ask"),
])
def test_ask_some_matrix(store, risk, familiar, expected):
    result = store.check("connectors", "gmail", risk=risk,
                         familiar=familiar)
    assert result["decision"] == expected
    assert result["reason"]
    assert result["category"] == "connectors"
    assert result["item"] == "gmail"


@pytest.mark.parametrize("risk", ["low", "share", "important", "high"])
@pytest.mark.parametrize("familiar", [True, False])
def test_always_ask_matrix(store, risk, familiar):
    store.set_defaults(action_default="always_ask")
    assert decision(store, "spaces", "team", risk=risk,
                    familiar=familiar) == "ask"


def test_web_default_is_separate_from_action_default(store):
    store.set_defaults(action_default="always_ask",
                       web_default="ask_some")
    assert decision(store, "websites", "example.com", risk="low",
                     familiar=True) == "allow"
    assert decision(store, "connectors", "gmail", risk="low",
                     familiar=True) == "ask"
    store.set_defaults(action_default="ask_some",
                       web_default="always_ask")
    assert decision(store, "websites", "example.com", risk="low",
                     familiar=True) == "ask"
    assert decision(store, "scheduled", "nightly", risk="low",
                     familiar=True) == "allow"


def test_check_is_pure_and_familiarity_is_derived(store):
    # unfamiliar until used; checking alone does not make it familiar
    assert decision(store, "connectors", "gmail") == "ask"
    assert decision(store, "connectors", "gmail") == "ask"
    assert store.get_item("connectors", "gmail") is None
    store.touch("connectors", "gmail")
    # familiar now derived from use_count, still no standing override
    assert decision(store, "connectors", "gmail") == "allow"
    assert store.get_item("connectors", "gmail")["decision"] is None
    # ...but share-risk still asks even when familiar
    assert decision(store, "connectors", "gmail", risk="share") == "ask"
    # explicit familiar=False overrides the derivation
    assert decision(store, "connectors", "gmail",
                     familiar=False) == "ask"


def test_check_touch_only_on_allow(store):
    store.check("connectors", "gmail", familiar=True, touch=True)
    record = store.get_item("connectors", "gmail")
    assert record["use_count"] == 1
    assert record["last_used"] == "2026-12-22T10:00:00Z"
    store.check("connectors", "slack", risk="share", familiar=True,
                touch=True)   # ask -> not a use
    assert store.get_item("connectors", "slack") is None


# ---------------------------------------------------------------- overrides
def test_item_override_beats_defaults(store):
    store.set_defaults(action_default="always_ask")
    store.set_item("connectors", "gmail", "allow")
    assert decision(store, "connectors", "gmail", risk="low",
                     familiar=False) == "allow"
    assert decision(store, "connectors", "gmail",
                     risk="important") == "allow"
    # other items still follow always_ask
    assert decision(store, "connectors", "slack", risk="low",
                     familiar=True) == "ask"

    store.set_defaults(action_default="ask_some")
    store.set_item("connectors", "gmail", "ask")
    assert decision(store, "connectors", "gmail", risk="low",
                     familiar=True) == "ask"
    store.set_item("connectors", "gmail", "deny")
    result = store.check("connectors", "gmail", risk="low",
                         familiar=True)
    assert result["decision"] == "deny"
    assert result["source"] == "item_override"


def test_high_risk_always_asks_but_deny_wins(store):
    store.set_item("connectors", "gmail", "allow")
    result = store.check("connectors", "gmail", risk="high",
                         familiar=True)
    assert result["decision"] == "ask"
    assert result["source"] == "high_risk"
    # standing deny beats even the high-risk prompt: no prompt at all
    store.set_item("connectors", "gmail", "deny")
    assert decision(store, "connectors", "gmail", risk="high",
                     familiar=True) == "deny"
    # allowed protocol + high risk still asks
    assert store.check_protocol("https", risk="high")["decision"] \
        == "ask"


def test_revoke_falls_back_to_default(store):
    store.set_item("websites", "example.com", "deny")
    assert decision(store, "websites", "example.com", risk="low",
                     familiar=True) == "deny"
    assert store.revoke("websites", "example.com") is True
    assert store.get_item("websites", "example.com") is None
    assert decision(store, "websites", "example.com", risk="low",
                     familiar=True) == "allow"
    assert store.revoke("websites", "example.com") is False


def test_set_item_preserves_counts_and_last_used(store):
    store.touch("spaces", "team")
    store.touch("spaces", "team")
    record = store.set_item("spaces", "team", "allow")
    assert record["decision"] == "allow"
    assert record["use_count"] == 2
    assert record["last_used"] == "2026-12-22T10:00:00Z"
    record = store.set_item("spaces", "team", "ask")
    assert record["use_count"] == 2


def test_website_items_normalise_to_hostname(store):
    record = store.set_item(
        "websites", "https://Example.COM:8443/path?q=token=abc", "allow")
    assert record["item"] == "example.com"
    assert decision(store, "websites", "example.com") == "allow"
    assert decision(store, "websites",
                     "http://example.com/other") == "allow"
    assert [r["item"] for r in store.list_items("websites")] == \
        ["example.com"]


def test_list_and_counts(store):
    store.set_item("connectors", "gmail", "allow")
    store.touch("connectors", "slack")
    store.set_item("websites", "example.com", "deny")
    store.set_item("protocols", "ssh", "deny")   # away from default
    counts = store.counts()
    assert counts["connectors"] == 2
    assert counts["websites"] == 1
    assert counts["spaces"] == 0 and counts["scheduled"] == 0
    assert counts["protocols"] == 1
    assert counts["total"] == 4
    assert counts["overrides"] == 3   # gmail + example.com + ssh
    assert counts["audit"] == 0

    flat = store.list()               # spec alias for list_items
    assert {r["category"] for r in flat} == {
        "connectors", "websites", "protocols"}
    assert len(store.list_items("protocols")) == len(PROTOCOLS)
    summary = store.summary()
    assert summary["protocols"]["ssh"] == "deny"
    assert summary["counts"] == counts
    assert summary["audit_recent"] == []


def test_validation_errors(store):
    with pytest.raises(ValueError):
        store.check("bogus", "x")
    with pytest.raises(ValueError):
        store.check("connectors", "gmail", risk="extreme")
    with pytest.raises(ValueError):
        store.set_item("connectors", "gmail", "maybe")
    with pytest.raises(ValueError):
        store.set_item("connectors", "  ", "allow")
    with pytest.raises(ValueError):
        store.record_decision("connectors", "gmail", "forever")


# ---------------------------------------------------------------- protocols
def test_protocol_defaults_and_blocking(store):
    assert store.check_protocol("https")["decision"] == "allow"
    assert store.check_protocol("dns")["decision"] == "allow"
    assert store.check_protocol("http")["decision"] == "ask"
    assert store.check_protocol("ssh")["decision"] == "ask"
    blocked = store.check_protocol("ftp")
    assert blocked["decision"] == "deny"
    assert blocked["source"] == "protocol"

    # block a normally-allowed protocol; unblock a denied one
    store.set_item("protocols", "https", "deny")
    assert store.check_protocol("https")["decision"] == "deny"
    assert decision(store, "protocols", "https") == "deny"
    store.set_item("protocols", "ftp", "allow")
    assert store.check_protocol("ftp")["decision"] == "allow"
    # scheme / alias spellings resolve to the same protocol
    assert store.check_protocol("wss")["item"] == "websocket"
    assert store.check_protocol("ssh://host")["item"] == "ssh"


def test_protocol_revoke_resets_to_builtin_default(store):
    store.set_item("protocols", "https", "deny")
    assert store.revoke("protocols", "https") is True
    assert store.check_protocol("https")["decision"] == "allow"
    assert store.revoke("protocols", "https") is False  # already default
    assert store.revoke("protocols", "gopher") is False


def test_unknown_protocol_fails_closed_but_cannot_be_configured(store):
    result = store.check_protocol("gopher")
    assert result["decision"] == "deny"
    assert "Unknown protocol" in result["reason"]
    with pytest.raises(ValueError):
        store.set_item("protocols", "gopher", "allow")
    with pytest.raises(ValueError):
        store.record_decision("protocols", "gopher", "always")


# ---------------------------------------------------------------- approvals
def test_record_decision_allow_once(store):
    entry = store.record_decision("connectors", "gmail", "allow_once",
                                  risk="share")
    assert entry["approval"] == "allow_once"
    assert entry["category"] == "connectors"
    assert entry["item"] == "gmail"
    assert entry["risk"] == "share"
    assert entry["ts"] == "2026-12-22T10:00:00Z"
    # counted as a use, but no standing override was granted
    record = store.get_item("connectors", "gmail")
    assert record["use_count"] == 1
    assert record["decision"] is None
    assert decision(store, "connectors", "gmail",
                     risk="share") == "ask"


def test_record_decision_always_sets_item_allow(store):
    store.set_defaults(action_default="always_ask")
    store.record_decision("connectors", "gmail", "always",
                          risk="important")
    record = store.get_item("connectors", "gmail")
    assert record["decision"] == "allow"
    assert record["use_count"] == 1
    assert decision(store, "connectors", "gmail",
                     risk="important", familiar=False) == "allow"
    # ...but high-risk still asks
    assert decision(store, "connectors", "gmail",
                     risk="high") == "ask"


def test_record_decision_deny_is_once_only(store):
    store.record_decision("connectors", "gmail", "deny", risk="share")
    # no standing deny, no use counted; next time it asks again
    assert store.get_item("connectors", "gmail") is None
    assert decision(store, "connectors", "gmail",
                     risk="share") == "ask"
    assert store.audit()[0]["approval"] == "deny"


def test_record_decision_protocol_always(store):
    store.record_decision("protocols", "ssh", "always", risk="important")
    assert store.check_protocol("ssh")["decision"] == "allow"
    assert store.audit()[0]["category"] == "protocols"


def test_audit_log_newest_first_capped_and_secret_free(store, tmp_path):
    store.record_decision("connectors", "gmail", "allow_once",
                          risk="low",
                          detail="sent mail token=supersecretvalue "
                                 "Authorization: Bearer abc.def")
    store.record_decision("websites",
                          "https://user:p4ss@example.com/x?api_key=zzz",
                          "always", risk="low")
    entries = store.audit()
    assert [e["item"] for e in entries] == ["example.com", "gmail"]
    assert store.audit(limit=1)[0]["item"] == "example.com"
    assert store.audit(limit=0) == []
    raw = (tmp_path / "permissions.json").read_text()
    for secret in ("supersecretvalue", "abc.def", "p4ss", "zzz"):
        assert secret not in raw
    assert "[redacted]" in entries[1]["detail"]

    for i in range(AUDIT_CAP + 5):
        store.record_decision("scheduled", f"job-{i}", "deny")
    assert len(store.audit(limit=None)) == AUDIT_CAP
    assert store.counts()["audit"] == AUDIT_CAP
    # oldest entries were trimmed, newest kept
    assert store.audit(limit=1)[0]["item"] == f"job-{AUDIT_CAP + 4}"
    assert store.clear_audit() == AUDIT_CAP
    assert store.audit() == []


# -------------------------------------------------------------- persistence
def test_persistence_round_trip(store, tmp_path):
    store.set_defaults(action_default="always_ask")
    store.set_item("connectors", "gmail", "allow")
    store.touch("connectors", "gmail")
    store.set_item("protocols", "ftp", "ask")
    store.record_decision("spaces", "team", "always", risk="share")

    reopened = PermissionStore(tmp_path)
    assert reopened.get_settings()["action_default"] == "always_ask"
    record = reopened.get_item("connectors", "gmail")
    assert record["decision"] == "allow" and record["use_count"] == 1
    assert reopened.check_protocol("ftp")["decision"] == "ask"
    assert reopened.get_item("spaces", "team")["decision"] == "allow"
    assert len(reopened.audit()) == 1


def test_corrupt_file_falls_back_to_defaults(tmp_path):
    (tmp_path / "permissions.json").write_text("{not json")
    store = PermissionStore(tmp_path)
    assert store.get_settings() == {"action_default": "ask_some",
                                    "web_default": "ask_some"}
    assert store.check_protocol("https")["decision"] == "allow"
    # and the store recovers on the next write
    store.set_item("connectors", "gmail", "deny")
    assert json.loads((tmp_path / "permissions.json")
                      .read_text())["items"]["connectors"]["gmail"][
                          "decision"] == "deny"
