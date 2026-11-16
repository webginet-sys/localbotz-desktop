"""Messaging — Telegram, Discord and WhatsApp (Library tab, doc §8).

State per service, stored in the local ``messaging`` table; tokens
live in the OS keychain and are NEVER stored in the DB or returned:
  "disabled"        — not set up
  "connected"       — a real check passed (Telegram getMe, Discord
                      /users/@me); WhatsApp has no cheap check, so it
                      never reaches this state from a check
  "pending_restart" — a sign-in failed; paused until the user reconnects
  "saved"           — config saved, not checked

Auto-reply answers only the user's own chat and approved one-to-one
chats, never groups. Nobody is added to the approved list
automatically — the user adds each chat id by hand.

Messaging is a Pro/Team feature (doc §9): the UI gates it with
GET /library/plan. These functions do not enforce the plan — the
gate lives in the UI, like the old LockedNote.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

SERVICES = {
    "telegram": {
        "label": "Telegram",
        "needs": "A bot token from @BotFather.",
        "fields": [
            {"key": "bot_token", "label": "Bot token", "secret": True},
        ],
    },
    "discord": {
        "label": "Discord",
        "needs": "A bot token from the Discord developer portal.",
        "fields": [
            {"key": "bot_token", "label": "Bot token", "secret": True},
        ],
    },
    "whatsapp": {
        "label": "WhatsApp",
        "needs": "A WhatsApp Business account — a Business number and an access token.",
        "fields": [
            {"key": "business_number", "label": "Business number", "secret": False},
            {"key": "access_token", "label": "Access token", "secret": True},
        ],
    },
}

# A real check exists for Telegram and Discord only. WhatsApp has no
# cheap check — Connect saves it as "saved" and says so.
_CHECKABLE = ("telegram", "discord")

_STATE_LABELS = {
    "disabled": "Disabled",
    "connected": "Connected",
    "pending_restart": "Pending restart",
    "saved": "Saved, not checked",
}


def _secret_name(svc: str, key: str) -> str:
    return f"messaging:{svc}:{key}"


def _get_json(url: str, headers: dict) -> tuple[int, dict]:
    """GET url, returning (status, parsed JSON). HTTP errors come back
    as their status instead of raising. Status 0 means the network
    call failed outright."""
    req = urllib.request.Request(url, method="GET", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            try:
                return resp.status, json.loads(resp.read() or b"{}")
            except Exception:
                return resp.status, {}
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except Exception:
            detail = {}
        return e.code, detail if isinstance(detail, dict) else {}
    except Exception as e:
        return 0, {"error": str(e)}


def _safe_secret_name(svc: str, key: str) -> str:
    return "".join(c for c in _secret_name(svc, key)
                   if c.isalnum() or c in "-_")[:64]


class MessagingStore:
    """Messaging state on top of a Sidecar (duck-typed: only
    _connect, _db_lock, store_secret and delete_secret are used)."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self._ready = False

    def init(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messaging (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT ''
                )
                """)
        self._ready = True

    def _ensure_init(self) -> None:
        if not self._ready:
            self.init()

    def _get(self, key: str, default):
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute(
                "SELECT value FROM messaging WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default

    def _set(self, key: str, value) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "INSERT INTO messaging (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)))

    def _secret(self, svc: str, key: str) -> str | None:
        """A stored secret value, for live checks only — never
        returned to any caller. Mirrors store_secret's sanitising."""
        safe = _safe_secret_name(svc, key)
        kr = self.sidecar._keyring_backend() if hasattr(
            self.sidecar, "_keyring_backend") else None
        if kr is not None:
            try:
                value = kr.get_password("localbotz", f"secret:{safe}")
                if value:
                    return value
            except Exception:
                pass
        path = self.sidecar.keychain_dir / f"secret-{safe}"
        try:
            if path.exists():
                return path.read_text(encoding="utf-8")
        except Exception:
            return None
        return None

    def service(self, svc: str) -> dict:
        defn = SERVICES[svc]
        saved = self._get(f"service:{svc}", None) or {}
        state = saved.get("state", "disabled")
        return {
            "name": svc, "label": defn["label"], "needs": defn["needs"],
            "fields": defn["fields"], "state": state,
            "status": _STATE_LABELS.get(state, state),
            "has_config": bool(saved.get("config")),
            "config": saved.get("config") or {},
            "detail": saved.get("detail") or "",
        }


def _store(sidecar) -> MessagingStore:
    if getattr(sidecar, "_messaging", None) is None:
        sidecar._messaging = MessagingStore(sidecar)
    return sidecar._messaging


def get_messaging(sidecar) -> dict:
    store = _store(sidecar)
    store._ensure_init()
    settings = store._get("settings", {}) or {}
    return {
        "enabled": bool(settings.get("enabled", False)),
        "allow_unattended": bool(settings.get("allow_unattended", False)),
        "folder": str(settings.get("folder") or ""),
        "deliver_to_bot": str(settings.get("deliver_to_bot") or ""),
        "services": {svc: store.service(svc) for svc in SERVICES},
        "approved_chats": store._get("approved_chats", []) or [],
    }


def update_messaging(sidecar, body) -> dict:
    """Save the master switches, folder / deliver-to bot, and the
    approved-chat list. approved_add / approved_remove change one chat
    id; approved_chats replaces the whole list."""
    if not isinstance(body, dict):
        raise ValueError("Messaging settings must be an object.")
    store = _store(sidecar)
    store._ensure_init()
    settings = store._get("settings", {}) or {}
    for key in ("enabled", "allow_unattended"):
        if key in body:
            if not isinstance(body[key], bool):
                raise ValueError(f"'{key}' must be true or false.")
            settings[key] = body[key]
    for key in ("folder", "deliver_to_bot"):
        if key in body:
            value = str(body[key] or "").strip()
            if len(value) > 200:
                raise ValueError(f"The {key.replace('_', ' ')} is too long.")
            settings[key] = value
    store._set("settings", settings)
    chats = list(store._get("approved_chats", []) or [])
    if "approved_chats" in body:
        if not isinstance(body["approved_chats"], list):
            raise ValueError("'approved_chats' must be a list of chat ids.")
        chats = []
        for chat in body["approved_chats"]:
            chat = str(chat or "").strip()
            if not chat:
                raise ValueError("Chat ids must not be empty.")
            if len(chat) > 128:
                raise ValueError("A chat id is too long.")
            if chat not in chats:
                chats.append(chat)
    for key in ("approved_add", "approved_remove"):
        if key in body:
            chat = str(body[key] or "").strip()
            if not chat:
                raise ValueError("Give a chat id.")
            if len(chat) > 128:
                raise ValueError("A chat id is too long.")
            if key == "approved_add":
                if chat not in chats:
                    chats.append(chat)
            else:
                chats = [c for c in chats if c != chat]
    store._set("approved_chats", chats)
    return get_messaging(sidecar)


def _save_service_config(store, svc: str, config: dict) -> dict:
    """Validate + store one service's config (secrets to the
    keychain, the rest to the DB). Returns the public config."""
    defn = SERVICES[svc]
    if not isinstance(config, dict):
        raise ValueError(f"Give {defn['label']}'s settings.")
    known = {f["key"]: f for f in defn["fields"]}
    for key in config:
        if key not in known:
            raise ValueError(f"Unknown setting '{key}' for {defn['label']}.")
    public: dict[str, str] = {}
    for field in defn["fields"]:
        value = str(config.get(field["key"]) or "").strip()
        if not value:
            # A secret left blank keeps the stored one — secrets are
            # never returned to the UI, so the form cannot refill them.
            if field["secret"] and store.sidecar.secret_present(
                    _secret_name(svc, field["key"])):
                continue
            raise ValueError(f"Give the {field['label'].lower()}.")
        if len(value) > 512:
            raise ValueError(f"The {field['label'].lower()} is too long.")
        if field["secret"]:
            store.sidecar.store_secret(_secret_name(svc, field["key"]), value)
        else:
            public[field["key"]] = value
    return public


def _set_service_state(store, svc: str, state: str, config: dict,
                       detail: str = "") -> None:
    store._set(f"service:{svc}",
               {"state": state, "config": config, "detail": detail})


def connect_service(sidecar, svc, body) -> dict:
    """Save a service's credentials and verify them where a cheap
    real check exists. A failed check saves the config but leaves
    the service "pending_restart" (paused until reconnect) — never
    silently Connected. WhatsApp has no check: it saves as "saved"."""
    svc = str(svc or "").strip()
    if svc not in SERVICES:
        raise ValueError(f"Unknown messaging service '{svc}'.")
    if not isinstance(body, dict):
        raise ValueError("Give the service's settings.")
    store = _store(sidecar)
    store._ensure_init()
    public = _save_service_config(store, svc, body.get("config") or body)
    if svc not in _CHECKABLE:
        _set_service_state(
            store, svc, "saved", public,
            "Saved, not checked — WhatsApp needs a WhatsApp Business "
            "account, and no live check is available for it yet.")
        out = store.service(svc)
        return out
    if svc == "telegram":
        token = store._secret(svc, "bot_token")
        if not token:
            raise ValueError("The Telegram bot token is missing — save it again.")
        status, resp = _get_json(
            f"https://api.telegram.org/bot{token}/getMe", {})
        if status == 200 and resp.get("ok"):
            user = resp.get("result") or {}
            if user.get("username"):
                public["bot_username"] = str(user["username"])
            _set_service_state(store, svc, "connected", public)
            return store.service(svc)
        _set_service_state(
            store, svc, "pending_restart", public,
            "Telegram rejected the token — the service is paused until you reconnect.")
        out = store.service(svc)
        out["error"] = (
            "Telegram rejected the token (HTTP 401). Check the token from @BotFather and reconnect."
            if status == 401 else
            f"Telegram answered HTTP {status}." if status else
            "Could not reach Telegram — check your internet connection.")
        return out
    # discord
    token = store._secret(svc, "bot_token")
    if not token:
        raise ValueError("The Discord bot token is missing — save it again.")
    status, resp = _get_json(
        "https://discord.com/api/v10/users/@me",
        {"Authorization": f"Bot {token}"})
    if status == 200 and resp.get("id"):
        if resp.get("username"):
            public["bot_username"] = str(resp["username"])
        _set_service_state(store, svc, "connected", public)
        return store.service(svc)
    _set_service_state(
        store, svc, "pending_restart", public,
        "Discord rejected the token — the service is paused until you reconnect.")
    out = store.service(svc)
    out["error"] = (
        "Discord rejected the token (HTTP 401). Check the token and reconnect."
        if status == 401 else
        f"Discord answered HTTP {status}." if status else
        "Could not reach Discord — check your internet connection.")
    return out


def disconnect_service(sidecar, svc) -> dict:
    """Remove a service's credentials and set it back to Disabled."""
    svc = str(svc or "").strip()
    if svc not in SERVICES:
        raise ValueError(f"Unknown messaging service '{svc}'.")
    store = _store(sidecar)
    store._ensure_init()
    for field in SERVICES[svc]["fields"]:
        if field["secret"]:
            store.sidecar.delete_secret(_secret_name(svc, field["key"]))
    store._set(f"service:{svc}", {"state": "disabled", "config": {}, "detail": ""})
    return store.service(svc)


def test_service(sidecar, svc) -> dict:
    """Re-run a service's live check. A failed check moves it to
    "pending_restart". WhatsApp has no check and stays "saved"."""
    svc = str(svc or "").strip()
    if svc not in SERVICES:
        raise ValueError(f"Unknown messaging service '{svc}'.")
    store = _store(sidecar)
    store._ensure_init()
    saved = store._get(f"service:{svc}", None) or {}
    if not saved.get("config"):
        raise ValueError(f"{SERVICES[svc]['label']} is not connected yet.")
    if svc not in _CHECKABLE:
        out = store.service(svc)
        out["note"] = ("No live check is available for WhatsApp — the "
                       "settings are saved but not verified.")
        return out
    # Re-run the same check as connect, with the saved config. The
    # secret fields are required by connect, so they are read back
    # from the keychain here (in memory only — never returned) and
    # re-saved unchanged. Only real field keys are passed through —
    # derived display values like bot_username are not settings.
    field_keys = {f["key"] for f in SERVICES[svc]["fields"]}
    config: dict[str, str] = {
        k: v for k, v in (saved.get("config") or {}).items() if k in field_keys}
    for field in SERVICES[svc]["fields"]:
        if field["secret"]:
            token = store._secret(svc, field["key"])
            if token:
                config[field["key"]] = token
    return connect_service(sidecar, svc, {"config": config})
