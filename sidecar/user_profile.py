"""User profile for LocalBotz.

One local profile per install, stored under
``<data_dir>/profile/profile.json`` (avatar image beside it). It feeds
the Home greeting, quotation contact details, the Marketplace creator
profile, and personalisation (Home suggestions, Ideas, Feed topics,
suggested agents) through the interest chips.

Sign-in methods: a local app-lock password (scrypt hash only, never
stored or returned in plain text) and connected Google / GitHub /
Microsoft accounts. Connecting uses each provider's official OAuth
2.0 authorization-code flow with PKCE and a client id the user
supplies from their own OAuth app (or the LOCALBOTZ_<PROVIDER>_
CLIENT_ID environment variable). Only the verified identity
(name/email) is kept; access tokens are discarded after the identity
check, so a connected account here is a sign-in method, not a data
connector. At least one sign-in method must remain once one exists.

Original Webginet Team implementation.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------- interests

INTERESTS = [
    ("content-creation", "Content creation"),
    ("programming-development", "Programming & development"),
    ("design-creativity", "Design & creativity"),
    ("learning-research", "Learning & research"),
    ("business-strategy", "Business & strategy"),
    ("marketing-promotion", "Marketing & promotion"),
    ("product-management", "Product & management"),
    ("sales-customer-relations", "Sales & customer relations"),
    ("operations-admin", "Operations & admin"),
    ("people-hr", "People & HR"),
    ("finance-legal", "Finance & legal"),
    ("creator-economy", "Creator economy"),
    ("investing-finance", "Investing & finance"),
    ("family-parenting", "Family & parenting"),
    ("health-habits", "Health & habits"),
    ("hobbies-culture", "Hobbies & culture"),
    ("personal-life", "Personal life"),
    ("other-fields", "Other fields"),
]
INTEREST_IDS = {i for i, _ in INTERESTS}
INTEREST_LABELS = dict(INTERESTS)

# interest id -> (feed topics, ideas categories, suggested agent
# departments, one Home suggestion prompt)
_PERSONALISATION = {
    "content-creation": (["content creation", "video production"],
                         ["Content"], ["Creative"],
                         "Draft a week of content ideas for my channel"),
    "programming-development": (["software development", "open source"],
                                ["Productivity"], ["Engineering"],
                                "Review my current project and suggest the next fix"),
    "design-creativity": (["design", "branding"], ["Content"],
                          ["Creative"],
                          "Make a brand kit draft for my business"),
    "learning-research": (["research", "learning"], ["Learning"],
                          ["Research"],
                          "Research a topic and summarise it with sources"),
    "business-strategy": (["business strategy", "startups"],
                          ["Business"], ["Research", "Operations"],
                          "Summarise this week and plan next week's priorities"),
    "marketing-promotion": (["marketing", "advertising"],
                            ["Marketing"], ["Marketing"],
                            "Plan a small marketing campaign for my product"),
    "product-management": (["product management"], ["Business"],
                           ["Operations"],
                           "Turn these notes into a product roadmap"),
    "sales-customer-relations": (["sales", "customer success"],
                                 ["Sales"], ["Sales"],
                                 "Draft follow-ups for my open quotations"),
    "operations-admin": (["operations", "productivity"],
                         ["Productivity"], ["Operations"],
                         "Organise today's tasks, meetings and reminders"),
    "people-hr": (["hiring", "people management"], ["Business"],
                  ["Operations"],
                  "Draft a job description and interview questions"),
    "finance-legal": (["finance", "business law"], ["Finance"],
                      ["Operations"],
                      "Summarise my invoices, payments and overdue amounts"),
    "creator-economy": (["creator economy", "monetisation"],
                        ["Content", "Marketing"], ["Creative", "Marketing"],
                        "Plan monetisable video ideas for this month"),
    "investing-finance": (["investing", "markets"], ["Finance"],
                          ["Research"],
                          "Summarise today's market news that matters to me"),
    "family-parenting": (["family", "parenting"], ["Personal"],
                         ["Operations"],
                         "Plan the family's week: meals, school and events"),
    "health-habits": (["health", "habits"], ["Health"],
                      ["Operations"],
                      "Check my water, sleep and workout streaks"),
    "hobbies-culture": (["hobbies", "culture"], ["Personal"],
                        ["Creative"],
                        "Suggest a weekend project around my hobbies"),
    "personal-life": (["personal productivity"], ["Personal"],
                      ["Operations"],
                      "Plan my day around my goals and reminders"),
    "other-fields": ([], ["Business"], ["Research"],
                     "Ask me anything — start a task"),
}

AVATAR_COLORS = ["#65a30d", "#0f766e", "#0891b2", "#2563eb",
                 "#7c3aed", "#be185d", "#b45309", "#475569"]

RESERVED_USERNAMES = {
    "admin", "administrator", "root", "support", "help", "localbotz",
    "webginet", "system", "official", "moderator", "null", "undefined",
}

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,29}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

MAX_AVATAR_BYTES = 2 * 1024 * 1024
_AVATAR_MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (b"GIF87a", "gif", "image/gif"),
    (b"GIF89a", "gif", "image/gif"),
]


class ProfileError(Exception):
    """User-facing profile error (message is safe to show as-is)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean(value, limit=200) -> str:
    return str(value or "").strip()[:limit]


# ---------------------------------------------------------------- validation

def validate_username(username) -> list:
    """Return a list of problems; empty means the username is fine."""
    name = _clean(username, 64)
    problems = []
    if not name:
        return ["Enter a username."]
    if len(name) < 3:
        problems.append("Use at least 3 characters.")
    if len(name) > 30:
        problems.append("Use at most 30 characters.")
    if not re.match(r"^[A-Za-z]", name):
        problems.append("Start with a letter.")
    if not re.match(r"^[A-Za-z0-9_.-]+$", name):
        problems.append(
            "Use only letters, numbers, dots, dashes and underscores.")
    if ".." in name or name.endswith((".", "-", "_")):
        problems.append("Do not end with a dot, dash or underscore, "
                        "and avoid double dots.")
    if name.lower() in RESERVED_USERNAMES:
        problems.append("That username is reserved.")
    if not problems and not _USERNAME_RE.match(name):
        problems.append("That username is not valid.")
    return problems


def validate_email(email) -> list:
    value = _clean(email, 254)
    if not value:
        return ["Enter an email address."]
    if not _EMAIL_RE.match(value):
        return ["That email address does not look valid."]
    return []


def clean_interests(values) -> list:
    """Keep known interest ids, in catalog order, de-duplicated."""
    wanted = {str(v).strip() for v in (values or [])
              if isinstance(v, str)}
    unknown = wanted - INTEREST_IDS
    if unknown:
        raise ProfileError(
            "Unknown interest: " + ", ".join(sorted(unknown)))
    return [i for i, _ in INTERESTS if i in wanted]


# ---------------------------------------------------------------- password

_SCRYPT = {"n": 16384, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                            **_SCRYPT)
    return {"algo": "scrypt", **_SCRYPT,
            "salt": base64.b64encode(salt).decode(),
            "hash": base64.b64encode(digest).decode(),
            "updated_at": _now_iso()}


def verify_password(password: str, record) -> bool:
    if not isinstance(record, dict) or record.get("algo") != "scrypt":
        return False
    try:
        salt = base64.b64decode(record["salt"])
        expected = base64.b64decode(record["hash"])
        digest = hashlib.scrypt(
            str(password or "").encode("utf-8"), salt=salt,
            n=int(record.get("n", _SCRYPT["n"])),
            r=int(record.get("r", _SCRYPT["r"])),
            p=int(record.get("p", _SCRYPT["p"])),
            dklen=len(expected))
    except (KeyError, ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# ---------------------------------------------------------------- OAuth

OAUTH_PROVIDERS = {
    "google": {
        "label": "Google",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
        "setup": "Create an OAuth client (Web application) in Google "
                 "Cloud Console and add the redirect URI shown here.",
    },
    "github": {
        "label": "GitHub",
        "auth_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "userinfo_url": "https://api.github.com/user",
        "emails_url": "https://api.github.com/user/emails",
        "scope": "read:user user:email",
        "setup": "Create an OAuth App in GitHub Settings > Developer "
                 "settings and set its callback URL to the redirect "
                 "URI shown here.",
    },
    "microsoft": {
        "label": "Microsoft",
        "auth_url": "https://login.microsoftonline.com/common/"
                    "oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/common/"
                     "oauth2/v2.0/token",
        "userinfo_url": "https://graph.microsoft.com/v1.0/me",
        "scope": "openid email profile User.Read",
        "setup": "Register an app in Microsoft Entra ID (Azure "
                 "portal) and add the redirect URI shown here as a "
                 "Web platform.",
    },
}

DEFAULT_REDIRECT_URI = "http://127.0.0.1:18721/profile/oauth/callback"
_PENDING_TTL_SECONDS = 600


def _http_json(url, data=None, headers=None, opener=None):
    """POST form data (or GET) and parse a JSON reply."""
    body = None
    hdrs = {"Accept": "application/json",
            "User-Agent": "LocalBotz"}
    if headers:
        hdrs.update(headers)
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    request = urllib.request.Request(url, data=body, headers=hdrs)
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


# ---------------------------------------------------------------- store

class ProfileStore:
    def __init__(self, data_dir, opener=None):
        self.root = Path(data_dir) / "profile"
        self.root.mkdir(parents=True, exist_ok=True)
        self._opener = opener
        self._lock = threading.RLock()
        self._pending = {}  # state -> {provider, verifier, client_id,
        #                     redirect_uri, expires}

    # -- persistence ---------------------------------------------------
    def _state(self) -> dict:
        base = {"fullname": "", "username": "", "email": "",
                "interests": [], "avatar_color": AVATAR_COLORS[0],
                "avatar_file": "", "password": None,
                "connected": {}, "oauth_client_ids": {}}
        path = self.root / "profile.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    base.update({k: v for k, v in data.items()
                                 if k in base})
            except (ValueError, OSError):
                pass
        return base

    def _save(self, state) -> None:
        path = self.root / "profile.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    # -- views ----------------------------------------------------------
    def _avatar_data_uri(self, state) -> str:
        name = state.get("avatar_file") or ""
        if not name or Path(name).name != name:
            return ""
        path = self.root / name
        if not path.exists():
            return ""
        mime = {"png": "image/png", "jpg": "image/jpeg",
                "gif": "image/gif", "webp": "image/webp"}.get(
                    path.suffix.lstrip("."), "image/png")
        return (f"data:{mime};base64,"
                + base64.b64encode(path.read_bytes()).decode())

    def _initial(self, state) -> str:
        for value in (state.get("fullname"), state.get("username"),
                      state.get("email")):
            text = _clean(value)
            if text:
                return text[0].upper()
        return "L"

    def signin_methods(self, state=None) -> list:
        state = state if state is not None else self._state()
        methods = []
        if state.get("password"):
            methods.append("password")
        methods.extend(sorted((state.get("connected") or {}).keys()))
        return methods

    def public_profile(self) -> dict:
        state = self._state()
        connected = {}
        for provider, info in OAUTH_PROVIDERS.items():
            entry = (state.get("connected") or {}).get(provider)
            connected[provider] = {
                "label": info["label"],
                "connected": bool(entry),
                "email": (entry or {}).get("email", ""),
                "name": (entry or {}).get("name", ""),
                "connected_at": (entry or {}).get("connected_at", ""),
                "client_id_set": bool(self._client_id(state, provider)),
                "setup": info["setup"],
            }
        return {
            "fullname": state.get("fullname", ""),
            "username": state.get("username", ""),
            "email": state.get("email", ""),
            "interests": list(state.get("interests") or []),
            "interest_catalog": [
                {"id": i, "label": label} for i, label in INTERESTS],
            "avatar": {
                "initial": self._initial(state),
                "color": state.get("avatar_color") or AVATAR_COLORS[0],
                "colors": AVATAR_COLORS,
                "data_uri": self._avatar_data_uri(state),
            },
            "password_set": bool(state.get("password")),
            "password_updated_at": (state.get("password") or {}).get(
                "updated_at", ""),
            "connected": connected,
            "signin_methods": self.signin_methods(state),
            "redirect_uri": DEFAULT_REDIRECT_URI,
            "personalisation": self.personalisation(state),
        }

    # -- personalisation -------------------------------------------------
    def personalisation(self, state=None) -> dict:
        state = state if state is not None else self._state()
        topics, categories, departments, suggestions = [], [], [], []
        for interest in state.get("interests") or []:
            row = _PERSONALISATION.get(interest)
            if not row:
                continue
            for value, bucket in ((row[0], topics),
                                  (row[1], categories),
                                  (row[2], departments)):
                for item in value:
                    if item not in bucket:
                        bucket.append(item)
            if row[3] not in suggestions:
                suggestions.append(row[3])
        return {"feed_topics": topics,
                "ideas_categories": categories,
                "suggested_agent_departments": departments,
                "home_suggestions": suggestions[:6]}

    # -- updates ----------------------------------------------------------
    def update_profile(self, patch) -> dict:
        patch = patch or {}
        with self._lock:
            state = self._state()
            if "fullname" in patch:
                state["fullname"] = _clean(patch["fullname"], 120)
            if "username" in patch:
                username = _clean(patch["username"], 64)
                if username:
                    problems = validate_username(username)
                    if problems:
                        raise ProfileError(" ".join(problems))
                state["username"] = username
            if "email" in patch:
                email = _clean(patch["email"], 254)
                if email:
                    problems = validate_email(email)
                    if problems:
                        raise ProfileError(" ".join(problems))
                state["email"] = email
            if "interests" in patch:
                state["interests"] = clean_interests(patch["interests"])
            if "avatar_color" in patch:
                color = _clean(patch["avatar_color"], 16)
                if not _HEX_RE.match(color):
                    raise ProfileError("Pick a colour like #65a30d.")
                state["avatar_color"] = color.lower()
            self._save(state)
            return self.public_profile()

    def set_avatar(self, data_uri) -> dict:
        text = str(data_uri or "")
        match = re.match(r"^data:image/[\w.+-]+;base64,(.+)$",
                         text, re.DOTALL)
        if not match:
            raise ProfileError(
                "Upload a PNG, JPG, GIF or WebP image.")
        try:
            raw = base64.b64decode(match.group(1), validate=True)
        except ValueError:
            raise ProfileError("That image could not be read.")
        if len(raw) > MAX_AVATAR_BYTES:
            raise ProfileError("Avatar image must be under 2 MB.")
        ext = ""
        for magic, candidate, _mime in _AVATAR_MAGIC:
            if raw.startswith(magic):
                ext = candidate
                break
        if not ext and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext = "webp"
        if not ext:
            raise ProfileError(
                "Upload a PNG, JPG, GIF or WebP image.")
        with self._lock:
            state = self._state()
            old = state.get("avatar_file") or ""
            name = f"avatar.{ext}"
            (self.root / name).write_bytes(raw)
            if old and old != name and Path(old).name == old:
                (self.root / old).unlink(missing_ok=True)
            state["avatar_file"] = name
            self._save(state)
            return self.public_profile()

    def remove_avatar(self) -> dict:
        with self._lock:
            state = self._state()
            old = state.get("avatar_file") or ""
            if old and Path(old).name == old:
                (self.root / old).unlink(missing_ok=True)
            state["avatar_file"] = ""
            self._save(state)
            return self.public_profile()

    # -- password (local app lock) ---------------------------------------
    def set_password(self, new_password, current_password="") -> dict:
        new_password = str(new_password or "")
        if len(new_password) < 8:
            raise ProfileError(
                "Use a password of at least 8 characters.")
        with self._lock:
            state = self._state()
            if state.get("password") and not verify_password(
                    current_password, state["password"]):
                raise ProfileError(
                    "Enter your current password to change it.")
            state["password"] = hash_password(new_password)
            self._save(state)
            return self.public_profile()

    def remove_password(self, current_password="") -> dict:
        with self._lock:
            state = self._state()
            if not state.get("password"):
                return self.public_profile()
            if not verify_password(current_password, state["password"]):
                raise ProfileError(
                    "Enter your current password to remove it.")
            if not (state.get("connected") or {}):
                raise ProfileError(
                    "You must retain at least one sign-in method. "
                    "Connect Google, GitHub or Microsoft first, or "
                    "keep this password.")
            state["password"] = None
            self._save(state)
            return self.public_profile()

    def check_password(self, password) -> bool:
        return verify_password(password, self._state().get("password"))

    # -- connected accounts (official OAuth + PKCE) -----------------------
    def _client_id(self, state, provider) -> str:
        env = os.environ.get(
            f"LOCALBOTZ_{provider.upper()}_CLIENT_ID", "").strip()
        if env:
            return env
        return _clean((state.get("oauth_client_ids") or {}).get(
            provider), 300)

    def oauth_start(self, provider, client_id="",
                    redirect_uri="") -> dict:
        provider = _clean(provider, 32).lower()
        info = OAUTH_PROVIDERS.get(provider)
        if not info:
            raise ProfileError("Unknown account provider.")
        redirect = _clean(redirect_uri, 500) or DEFAULT_REDIRECT_URI
        if not redirect.startswith(("http://127.0.0.1",
                                    "http://localhost",
                                    "https://")):
            raise ProfileError(
                "The redirect URI must be a loopback or HTTPS URL.")
        with self._lock:
            state = self._state()
            supplied = _clean(client_id, 300)
            if supplied:
                state.setdefault("oauth_client_ids", {})[provider] = \
                    supplied
                self._save(state)
            client = self._client_id(state, provider)
            if not client:
                raise ProfileError(
                    f"{info['label']} sign-in needs your own OAuth "
                    f"client id first. {info['setup']} Redirect URI: "
                    f"{redirect}")
            verifier = secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(
                verifier.encode()).digest()).rstrip(b"=").decode()
            oauth_state = secrets.token_urlsafe(24)
            self._pending[oauth_state] = {
                "provider": provider, "verifier": verifier,
                "client_id": client, "redirect_uri": redirect,
                "expires": time.time() + _PENDING_TTL_SECONDS}
            params = {
                "client_id": client, "redirect_uri": redirect,
                "response_type": "code", "scope": info["scope"],
                "state": oauth_state,
                "code_challenge": challenge,
                "code_challenge_method": "S256"}
            if provider == "google":
                params["access_type"] = "online"
                params["prompt"] = "select_account"
            return {"provider": provider,
                    "auth_url": info["auth_url"] + "?"
                    + urllib.parse.urlencode(params),
                    "state": oauth_state, "redirect_uri": redirect,
                    "note": "Sign in in your browser, then paste the "
                            "code (or the full redirect URL) back "
                            "here to finish connecting."}

    def oauth_complete(self, provider, code, oauth_state="") -> dict:
        provider = _clean(provider, 32).lower()
        info = OAUTH_PROVIDERS.get(provider)
        if not info:
            raise ProfileError("Unknown account provider.")
        code = _clean(code, 2000)
        # Accept a pasted full redirect URL as well as a bare code.
        if "code=" in code:
            parsed = urllib.parse.parse_qs(
                urllib.parse.urlparse(code).query)
            oauth_state = oauth_state or (
                parsed.get("state") or [""])[0]
            code = (parsed.get("code") or [""])[0]
        if not code:
            raise ProfileError("Paste the code from the sign-in page.")
        with self._lock:
            pending = self._pending.pop(_clean(oauth_state, 200), None)
            if (not pending or pending["provider"] != provider
                    or pending["expires"] < time.time()):
                raise ProfileError(
                    "That sign-in attempt expired. Start connecting "
                    "again so a fresh code is issued.")
            try:
                token = _http_json(info["token_url"], data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": pending["redirect_uri"],
                    "client_id": pending["client_id"],
                    "code_verifier": pending["verifier"]},
                    opener=self._opener)
            except Exception as exc:
                raise ProfileError(
                    f"{info['label']} did not accept that code "
                    f"({exc}). Start again and paste a fresh code.")
            access = token.get("access_token") if isinstance(
                token, dict) else ""
            if not access:
                detail = ""
                if isinstance(token, dict):
                    detail = _clean(token.get("error_description")
                                    or token.get("error"), 200)
                raise ProfileError(
                    f"{info['label']} sign-in failed"
                    + (f": {detail}" if detail else "."))
            headers = {"Authorization": f"Bearer {access}"}
            try:
                identity = _http_json(info["userinfo_url"],
                                      headers=headers,
                                      opener=self._opener)
                email = _clean(identity.get("email")
                               or identity.get("mail")
                               or identity.get("userPrincipalName"),
                               254)
                name = _clean(identity.get("name")
                              or identity.get("displayName")
                              or identity.get("login"), 120)
                if not email and info.get("emails_url"):
                    emails = _http_json(info["emails_url"],
                                        headers=headers,
                                        opener=self._opener)
                    for row in emails if isinstance(emails, list) \
                            else []:
                        if row.get("primary") and row.get("verified"):
                            email = _clean(row.get("email"), 254)
                            break
            except Exception as exc:
                raise ProfileError(
                    f"Could not read your {info['label']} profile "
                    f"({exc}). Nothing was connected.")
            # The access token is deliberately discarded here: this
            # connection is a sign-in method, not a data connector.
            state = self._state()
            state.setdefault("connected", {})[provider] = {
                "email": email, "name": name,
                "connected_at": _now_iso()}
            if email and not state.get("email"):
                state["email"] = email
            if name and not state.get("fullname"):
                state["fullname"] = name
            self._save(state)
            return self.public_profile()

    def disconnect(self, provider) -> dict:
        provider = _clean(provider, 32).lower()
        if provider not in OAUTH_PROVIDERS:
            raise ProfileError("Unknown account provider.")
        with self._lock:
            state = self._state()
            connected = state.get("connected") or {}
            if provider not in connected:
                return self.public_profile()
            remaining = [p for p in connected if p != provider]
            if not remaining and not state.get("password"):
                raise ProfileError(
                    "You must retain at least one sign-in method. "
                    "Set a password or connect another account first.")
            del connected[provider]
            state["connected"] = connected
            self._save(state)
            return self.public_profile()


# ---------------------------------------------------------------- routes

def _sync_downstream(sidecar, profile) -> dict:
    """Push profile facts into the places that display them.

    Best-effort and honest: each sync reports whether it happened.
    Feed topics merge (user topics are kept), the Marketplace creator
    name/handle follow the profile, and the quotation company contact
    email follows the profile email when the company has none set by
    hand differently... it is overwritten only when empty or equal to
    a previous profile email is unknowable, so: fill when empty.
    """
    synced = {}
    if sidecar is None:
        return synced
    try:
        feed = sidecar.feed_ideas_store()
        prefs = feed.get_preferences()
        topics = list(prefs.get("topics_include") or [])
        for topic in profile["personalisation"]["feed_topics"]:
            if topic not in topics:
                topics.append(topic)
        feed.update_preferences({"topics_include": topics})
        synced["feed_topics"] = topics
    except Exception as exc:  # downstream sync must not fail profile
        synced["feed_topics_error"] = str(exc)
    try:
        patch = {}
        if profile.get("fullname"):
            patch["name"] = profile["fullname"]
        if profile.get("username"):
            patch["handle"] = profile["username"]
        if patch:
            sidecar.marketplace_store().update_creator_profile(patch)
            synced["marketplace_creator"] = patch
    except Exception as exc:
        synced["marketplace_creator_error"] = str(exc)
    try:
        billing = sidecar.billing_store()
        company = billing.get_company()["company"]
        if profile.get("email") and not company.get("email"):
            billing.update_company({"email": profile["email"]})
            synced["quotation_email"] = profile["email"]
    except Exception as exc:
        synced["quotation_email_error"] = str(exc)
    return synced


def profile_routes(store, method, path, query, body, sidecar=None):
    body = body or {}
    if path == "/profile" and method == "GET":
        return 200, {"profile": store.public_profile()}
    if path == "/profile" and method == "POST":
        profile = store.update_profile(body)
        return 200, {"profile": profile,
                     "synced": _sync_downstream(sidecar, profile)}
    if path == "/profile/avatar" and method == "POST":
        return 200, {"profile": store.set_avatar(
            body.get("data_uri") or body.get("image") or "")}
    if path == "/profile/avatar/remove" and method == "POST":
        return 200, {"profile": store.remove_avatar()}
    if path == "/profile/password" and method == "POST":
        if body.get("remove"):
            profile = store.remove_password(
                body.get("current_password") or "")
        else:
            new = str(body.get("new_password") or "")
            confirm = body.get("confirm_password")
            if confirm is not None and str(confirm) != new:
                raise ProfileError("The two passwords do not match.")
            profile = store.set_password(
                new, body.get("current_password") or "")
        return 200, {"profile": profile}
    if path == "/profile/password/check" and method == "POST":
        return 200, {"ok": store.check_password(
            body.get("password") or ""),
            "password_set": store.public_profile()["password_set"]}
    if path == "/profile/oauth/start" and method == "POST":
        return 200, store.oauth_start(
            body.get("provider") or "",
            client_id=body.get("client_id") or "",
            redirect_uri=body.get("redirect_uri") or "")
    if path == "/profile/oauth/complete" and method == "POST":
        profile = store.oauth_complete(
            body.get("provider") or "", body.get("code") or "",
            body.get("state") or "")
        return 200, {"profile": profile,
                     "synced": _sync_downstream(sidecar, profile)}
    if path == "/profile/oauth/disconnect" and method == "POST":
        return 200, {"profile": store.disconnect(
            body.get("provider") or "")}
    if path == "/profile/personalisation" and method == "GET":
        return 200, {"personalisation": store.personalisation(),
                     "profile": store.public_profile()}
    return None
