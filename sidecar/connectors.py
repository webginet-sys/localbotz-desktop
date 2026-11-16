"""Connectors — third-party services a bot can use (Library tab).

Config (non-secret fields) lives in the local ``connectors`` table;
secret fields live in the OS keychain via ``Sidecar.store_secret``
and are NEVER stored in the DB or returned by any function here.

Status uses the user's exact words:
  "Not connected"     — nothing saved for this connector
  "Saved, not checked" — config saved, no live check run (or none exists)
  "Connected"         — a real check passed

A real check exists only where a simple token endpoint proves it:
GitHub GET /user and Slack auth.test. Every other connector honestly
reports "Saved, not checked" with why — a connection is never faked.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

CONNECTOR_DEFS = [
    {
        "name": "gmail",
        "label": "Gmail",
        "category": "Featured",
        "note": "Read and send mail with a Google app password.",
        "fields": [
            {"key": "email", "label": "Email address", "secret": False},
            {"key": "app_password", "label": "App password", "secret": True},
        ],
    },
    {
        "name": "google-drive",
        "label": "Google Drive",
        "category": "Featured",
        "note": "Read and write files in Drive with an API key.",
        "fields": [
            {"key": "account", "label": "Google account", "secret": False},
            {"key": "api_key", "label": "API key", "secret": True},
        ],
    },
    {
        "name": "slack",
        "label": "Slack",
        "category": "Messaging",
        "note": "Post and read messages with a bot token.",
        "fields": [
            {"key": "bot_token", "label": "Bot token (xoxb-…)", "secret": True},
        ],
    },
    {
        "name": "github",
        "label": "GitHub",
        "category": "Development",
        "note": "Read repos and pull requests with a personal access token.",
        "fields": [
            {"key": "token", "label": "Personal access token", "secret": True},
        ],
    },
    {
        "name": "gitlab",
        "label": "GitLab",
        "category": "Development",
        "note": "Read projects and merge requests with a personal access token.",
        "fields": [
            {"key": "token", "label": "Personal access token", "secret": True},
            {"key": "host", "label": "GitLab host (leave blank for gitlab.com)",
             "secret": False, "optional": True},
        ],
    },
    {
        "name": "notion",
        "label": "Notion",
        "category": "Web",
        "note": "Read and write pages with an integration token.",
        "fields": [
            {"key": "api_key", "label": "Integration token", "secret": True},
        ],
    },
    {
        "name": "stripe",
        "label": "Stripe",
        "category": "Payments",
        "note": "Read customers and payments with a secret key.",
        "fields": [
            {"key": "secret_key", "label": "Secret key (sk_…)", "secret": True},
        ],
    },
    {
        "name": "airtable",
        "label": "Airtable",
        "category": "Web",
        "note": "Read and write bases with a personal access token.",
        "fields": [
            {"key": "api_key", "label": "Personal access token", "secret": True},
            {"key": "base_id", "label": "Base ID", "secret": False},
        ],
    },
    {
        "name": "trello",
        "label": "Trello",
        "category": "Web",
        "note": "Read boards and cards with an API key and token.",
        "fields": [
            {"key": "api_key", "label": "API key", "secret": True},
            {"key": "token", "label": "Token", "secret": True},
        ],
    },
    {
        "name": "dropbox",
        "label": "Dropbox",
        "category": "Infrastructure",
        "note": "Read and write files with an access token.",
        "fields": [
            {"key": "access_token", "label": "Access token", "secret": True},
        ],
    },
]

_DEFS = {d["name"]: d for d in CONNECTOR_DEFS}
CATEGORIES = ["Featured", "Messaging", "Development", "Infrastructure",
              "Payments", "Web"]

# Connectors with a real live check (a token endpoint that proves the
# credentials work). Everything else has no check — see test_connector.
_CHECKABLE = ("github", "slack")


def _secret_name(connector: str, key: str) -> str:
    return f"connector:{connector}:{key}"


def _get_json(url: str, headers: dict) -> tuple[int, dict]:
    """GET url, returning (status, parsed JSON). HTTP errors come back
    as their status instead of raising, so a 401 is a failed check,
    not a crash. Status 0 means the network call failed outright."""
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


class ConnectorsStore:
    """Connector configs on top of a Sidecar (duck-typed: only
    _connect, _db_lock, store_secret, secret_present and
    delete_secret are used)."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self._ready = False

    def init(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS connectors (
                    name TEXT PRIMARY KEY,
                    config TEXT NOT NULL DEFAULT '{}',
                    checked INTEGER NOT NULL DEFAULT 0,
                    checked_at INTEGER NOT NULL DEFAULT 0
                )
                """)
        self._ready = True

    def _ensure_init(self) -> None:
        if not self._ready:
            self.init()

    def _row(self, name: str):
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            return conn.execute(
                "SELECT * FROM connectors WHERE name = ?", (name,)).fetchone()

    @staticmethod
    def _public(defn: dict, row) -> dict:
        """One connector for the UI: definition + saved non-secret
        config + status. Secret values are never included."""
        config = json.loads(row["config"]) if row else {}
        checked = bool(row["checked"]) if row else False
        if not row:
            status = "Not connected"
        elif checked:
            status = "Connected"
        else:
            status = "Saved, not checked"
        return {
            "name": defn["name"], "label": defn["label"],
            "category": defn["category"], "note": defn["note"],
            "fields": defn["fields"], "status": status,
            "checked": checked, "has_config": row is not None,
            "config": config,
            "checked_at": int(row["checked_at"]) if row else 0,
        }

    def _secret(self, name: str, key: str) -> str | None:
        """A stored secret value, for live checks only. The value is
        used here and never returned to any caller."""
        # store_secret sanitises the name (alnum + -_ only), so the
        # lookup must use the same sanitised name, for both the
        # keyring entry and the fallback file.
        safe = "".join(c for c in _secret_name(name, key)
                       if c.isalnum() or c in "-_")[:64]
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


def _store(sidecar) -> ConnectorsStore:
    if getattr(sidecar, "_connectors", None) is None:
        sidecar._connectors = ConnectorsStore(sidecar)
    return sidecar._connectors


def list_connectors(sidecar) -> list:
    """Every known connector, with its status — saved ones first
    within each definition order."""
    store = _store(sidecar)
    store._ensure_init()
    return [store._public(d, store._row(d["name"])) for d in CONNECTOR_DEFS]


def save_connector(sidecar, body) -> dict:
    """Save a connector's config. Secret fields go to the keychain,
    the rest to the DB. Saving resets a previous live check — the new
    credentials have not been checked yet."""
    if not isinstance(body, dict):
        raise ValueError("Connector config must be an object.")
    name = str(body.get("name") or "").strip()
    defn = _DEFS.get(name)
    if not defn:
        raise ValueError(f"Unknown connector '{name}'.")
    config = body.get("config")
    if not isinstance(config, dict):
        raise ValueError("Give the connector's settings.")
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
            if field["secret"] and sidecar.secret_present(
                    _secret_name(name, field["key"])):
                continue
            if field.get("optional"):
                continue
            raise ValueError(f"Give the {field['label'].lower()}.")
        if len(value) > 512:
            raise ValueError(f"The {field['label'].lower()} is too long.")
        if field["secret"]:
            sidecar.store_secret(_secret_name(name, field["key"]), value)
        else:
            public[field["key"]] = value
    store = _store(sidecar)
    store._ensure_init()
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            "INSERT INTO connectors (name, config, checked, checked_at) "
            "VALUES (?, ?, 0, 0) "
            "ON CONFLICT(name) DO UPDATE SET config = excluded.config, "
            "checked = 0, checked_at = 0",
            (name, json.dumps(public)))
    return store._public(defn, store._row(name))


def delete_connector(sidecar, name) -> bool:
    """Remove a connector's config and its keychain secrets."""
    name = str(name or "").strip()
    defn = _DEFS.get(name)
    if not defn:
        return False
    store = _store(sidecar)
    store._ensure_init()
    for field in defn["fields"]:
        if field["secret"]:
            sidecar.delete_secret(_secret_name(name, field["key"]))
    with sidecar._db_lock, sidecar._connect() as conn:
        cur = conn.execute("DELETE FROM connectors WHERE name = ?", (name,))
        return cur.rowcount > 0


def _mark_checked(store, name: str, checked: bool) -> None:
    import time

    with store.sidecar._db_lock, store.sidecar._connect() as conn:
        conn.execute(
            "UPDATE connectors SET checked = ?, checked_at = ? WHERE name = ?",
            (1 if checked else 0, int(time.time()) if checked else 0, name))


def test_connector(sidecar, name) -> dict:
    """Run the live check for a connector. Returns the connector
    (with status) plus, on failure, an "error" explaining why. A
    failed check leaves the connector "Saved, not checked" — it is
    never marked Connected without a passing check."""
    name = str(name or "").strip()
    defn = _DEFS.get(name)
    if not defn:
        raise ValueError(f"Unknown connector '{name}'.")
    store = _store(sidecar)
    store._ensure_init()
    row = store._row(name)
    if not row:
        raise ValueError(f"{defn['label']} is not set up yet — save its settings first.")
    public = store._public(defn, row)
    if name not in _CHECKABLE:
        public["note"] = (
            f"No live check is available for {defn['label']} yet — the "
            "settings are saved but not verified. LocalBotz will not "
            "claim a connection it has not checked.")
        return public
    if name == "github":
        token = store._secret(name, "token")
        if not token:
            raise ValueError("The GitHub token is missing — save it again.")
        status, _body = _get_json(
            "https://api.github.com/user",
            {"Authorization": f"Bearer {token}",
             "Accept": "application/vnd.github+json",
             "User-Agent": "LocalBotz"})
        if status == 200:
            _mark_checked(store, name, True)
            return store._public(defn, store._row(name))
        # A failed check clears any earlier pass — the stored
        # credentials have not been proven this time.
        _mark_checked(store, name, False)
        public = store._public(defn, store._row(name))
        public["error"] = (
            "GitHub rejected the token (HTTP 401). Check the token and try again."
            if status == 401 else
            f"GitHub answered HTTP {status}." if status else
            "Could not reach GitHub — check your internet connection.")
        return public
    # slack
    token = store._secret(name, "bot_token")
    if not token:
        raise ValueError("The Slack bot token is missing — save it again.")
    status, body = _get_json(
        "https://slack.com/api/auth.test",
        {"Authorization": f"Bearer {token}"})
    if status == 200 and body.get("ok"):
        _mark_checked(store, name, True)
        return store._public(defn, store._row(name))
    _mark_checked(store, name, False)
    public = store._public(defn, store._row(name))
    err = (body.get("error") if isinstance(body, dict) else None) or ""
    public["error"] = (
        f"Slack rejected the token ({err}). Check the token and try again."
        if err else
        f"Slack answered HTTP {status}." if status else
        "Could not reach Slack — check your internet connection.")
    return public
