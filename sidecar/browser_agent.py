"""Browser Agent — backend core only (Webginet Team original).

The coordinator wires ``/browser/*`` routes on top of
:class:`BrowserAgent`; this module owns no HTTP and no frontend.

Honest engine model
-------------------
This core can *plan* a web task, *fetch* pages over HTTP(S) and
extract readable text, keep settings/history/step logs, gate risky
actions behind approvals, ask the credentials vault for a fill
handle, route downloads into the file library, and validate a
user-selected upload.  It does **not** drive a real browser: there
is no CDP/Playwright engine here, so it cannot click, type into
forms, submit, pay, or upload.  Steps that need that return
``needs_engine`` instead of pretending.  ``detect_browsers()``
reports installed Chrome/Edge paths and whether a Chrome DevTools
Protocol endpoint answers on 127.0.0.1:9222 — installed is not the
same as controllable; a browser only exposes CDP when launched with
``--remote-debugging-port`` and this module never launches one.

Safety model
------------
* Six permission settings (``other_devices``, ``visit``,
  ``fill_credentials``, ``download``, ``upload``,
  ``background_sync``), each ``ask|allow|deny``, all defaulting to
  ``ask``.  Per-website overrides come from the shared permissions
  store when the sidecar exposes one (``permissions_store()`` /
  ``permissions()`` / ``permission_store`` ...); without it the
  website list is honestly empty, never invented.
* Approval gates run *before* sign-in, submit, download, upload and
  payment.  Sign-in/submit/payment always ask (high-risk, like the
  permissions core), even when a related setting is ``allow``;
  download/upload follow their setting.  A gated task stops with
  status ``needs_approval`` and resumes via ``approve_task()``.
* Credentials: only ``vault.agent_request(host)`` is called, the
  returned domain must match the page host (exact or parent domain),
  and only the handle + masked username are kept.  ``agent_fill``
  is never called here, so no password ever enters this module, its
  logs, the task record, or the model prompt.  The handle is
  withheld until any required approval is given.
* Downloads are scanned before landing in the library: extension
  allowlist per kind (documents/media, mirroring ``file_library``),
  dangerous extensions refused, per-kind size caps, magic-byte
  sniff for common types, sanitised + de-duplicated filename.
* Uploads are validated only for a path the user explicitly
  selected (passed in as ``user_selected``); the agent cannot pick
  a file off disk itself, and sensitive files (``.env``, keys,
  vault/browser-agent data) are refused.  File contents are never
  read by the validator.
* Fetches are http/https only, private/localhost hosts are refused
  (SSRF guard), responses are size-capped, and URLs are stored with
  query/fragment/userinfo stripped so tokens never reach history
  or logs.  Free text is secret-redacted before logging or being
  sent to ``chat_fn``.

Storage (atomic JSON writes)::

    <data_dir>/browser_agent/settings.json   permission settings
    <data_dir>/browser_agent/history.json    visited pages (capped)
    <data_dir>/browser_agent/tasks.json      tasks + step logs

Injection points for tests/wiring: ``fetcher(url) -> str|bytes|dict|
(status, body)``, ``chat_fn(messages) -> str|{text}`` for planning,
``sidecar`` for the permissions store / vault / file library.
"""

from __future__ import annotations

import copy
import html as html_mod
import ipaddress
import json
import os
import re
import shutil
import threading
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

try:  # mirror the library's own allowlists when importable
    from file_library import (ALLOWED_EXTS, SIZE_LIMITS, kind_for_ext,
                              sanitize_filename)
except Exception:  # pragma: no cover - standalone fallback
    _MB = 1024 * 1024
    ALLOWED_EXTS = {
        "document": {"pdf", "md", "txt", "docx", "xlsx", "pptx",
                     "csv", "json", "html"},
        "image": {"png", "jpg", "jpeg", "gif", "webp", "svg"},
        "video": {"mp4", "mov", "webm", "mkv"},
        "podcast": {"mp3", "wav", "m4a", "ogg"},
    }
    SIZE_LIMITS = {"document": 25 * _MB, "image": 25 * _MB,
                   "podcast": 200 * _MB, "video": 2 * 1024 * _MB}

    def kind_for_ext(ext):
        ext = str(ext or "").strip().lower().lstrip(".")
        for kind, exts in ALLOWED_EXTS.items():
            if ext in exts:
                return kind
        return None

    def sanitize_filename(filename, fallback_stem="file"):
        name = str(filename or "").replace("\\", "/").split("/")[-1]
        name = "".join(c for c in name
                       if c.isprintable() and c not in '<>:"|?*')
        name = name.strip().strip(".").strip()
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        stem = re.sub(r"\s+", " ", stem).strip(" .") or fallback_stem
        ext = re.sub(r"[^A-Za-z0-9]", "", ext).lower()[:16]
        return f"{stem[:110]}.{ext}" if ext else stem[:110]


PERMISSION_KEYS = ("other_devices", "visit", "fill_credentials",
                   "download", "upload", "background_sync")
DECISIONS = ("ask", "allow", "deny")
DEFAULT_SETTINGS = {key: "ask" for key in PERMISSION_KEYS}
# Actions that always need a fresh approval, whatever the settings say.
ALWAYS_ASK_ACTIONS = ("sign_in", "submit", "payment")
GATED_ACTIONS = ALWAYS_ASK_ACTIONS + ("fill_credentials",
                                      "download", "upload")
STEP_ACTIONS = ("visit", "sign_in", "fill_credentials", "submit",
                "download", "upload", "payment", "summarize")
HISTORY_CAP = 500
TASK_CAP = 100
MAX_FETCH_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 20000
CDP_PORT = 9222

_DANGEROUS_EXTS = {
    "exe", "msi", "bat", "cmd", "sh", "ps1", "scr", "com", "dll",
    "jar", "apk", "dmg", "pkg", "deb", "rpm", "js", "vbs", "wsf",
    "hta", "reg", "lnk", "iso", "img",
}
_SENSITIVE_NAMES = {".env", "credentials.json", "id_rsa",
                    "id_ed25519", ".netrc", "vault.json"}
_MAGIC = {  # ext -> acceptable leading bytes (sniff, not proof)
    "pdf": (b"%PDF-",), "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",), "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
    "docx": (b"PK\x03\x04",), "xlsx": (b"PK\x03\x04",),
    "pptx": (b"PK\x03\x04",), "mp3": (b"ID3", b"\xff\xfb",
                                      b"\xff\xf3", b"\xff\xf2"),
    "wav": (b"RIFF",),
}
_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bbearer\s+\S+"), "Bearer [redacted]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|"
                r"password|passwd|authorization|cookie|session)"
                r"(\s*[:=]\s*)\S+"), r"\1\2[redacted]"),
    (re.compile(r"(://)[^/@\s]+@"), r"\1[redacted]@"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[redacted]"),
)
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_KEY_ALIASES = {
    "other-devices": "other_devices", "devices": "other_devices",
    "fill-credentials": "fill_credentials",
    "credentials": "fill_credentials", "sign_in": "fill_credentials",
    "sign-in": "fill_credentials", "login": "fill_credentials",
    "background-sync": "background_sync", "sync": "background_sync",
    "visits": "visit", "downloads": "download", "uploads": "upload",
}
_ACTION_ALIASES = {
    "fetch": "visit", "open": "visit", "read": "visit",
    "navigate": "visit", "goto": "visit", "login": "sign_in",
    "sign-in": "sign_in", "signin": "sign_in",
    "fill": "fill_credentials", "credentials": "fill_credentials",
    "pay": "payment", "checkout": "payment", "buy": "payment",
    "extract": "summarize", "summary": "summarize",
}


class BrowserAgentError(ValueError):
    """Plain-words browser-agent failure for the user."""

    code = "browser_agent_error"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _redact(text) -> str:
    out = str(text or "")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _host(url) -> str:
    text = str(url or "").strip()
    if "://" not in text:
        text = "//" + text
    return (urllib.parse.urlparse(text).hostname or "").lower()


def _safe_url(url) -> str:
    """URL safe to store/log: no userinfo, query or fragment."""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if not parsed.netloc:
        return _redact(url)[:300]
    host = parsed.hostname or ""
    netloc = host + (f":{parsed.port}" if parsed.port else "")
    return urllib.parse.urlunparse(
        (parsed.scheme or "https", netloc, parsed.path or "/", "",
         "", ""))[:500]


def _domain_matches(host: str, domain: str) -> bool:
    host, domain = _host(host), _host(domain)
    return bool(host and domain) and (
        host == domain or host.endswith("." + domain))


class _TextExtractor(HTMLParser):
    """Title, readable text, links and form hints from HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts, self.text_parts, self.links = [], [], []
        self.has_password_field = False
        self.has_form = False
        self._skip = 0
        self._in_title = False
        self._link = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "form":
            self.has_form = True
        elif tag == "input" and str(attrs.get("type", "")).lower() \
                == "password":
            self.has_password_field = True
            self.has_form = True
        elif tag == "a" and attrs.get("href"):
            self._link = [attrs["href"], ""]

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") \
                and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._link is not None:
            href, text = self._link
            if len(self.links) < 100:
                self.links.append({"href": href,
                                   "text": text.strip()[:120]})
            self._link = None

    def handle_data(self, data):
        if self._skip:
            return
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self.title_parts.append(text)
        else:
            self.text_parts.append(text)
        if self._link is not None:
            self._link[1] += " " + text


def extract_text(raw: str, base_url: str = "") -> dict:
    """Readable text/title/links from HTML (or plain text passthrough)."""
    raw = str(raw or "")
    if "<" not in raw or not re.search(r"<(html|body|div|p|a|title)\b",
                                       raw, re.I):
        return {"title": "", "text": raw.strip()[:MAX_TEXT_CHARS],
                "links": [], "has_form": False,
                "has_password_field": False}
    parser = _TextExtractor()
    try:
        parser.feed(raw)
    except Exception:
        text = re.sub(r"<[^>]+>", "\n", raw)
        lines = [html_mod.unescape(ln).strip()
                 for ln in text.splitlines()]
        return {"title": "", "links": [], "has_form": False,
                "has_password_field": False,
                "text": "\n".join(ln for ln in lines if len(ln) > 2)
                [:MAX_TEXT_CHARS]}
    links = []
    for link in parser.links:
        href = urllib.parse.urljoin(base_url, link["href"]) \
            if base_url else link["href"]
        if href.lower().startswith(("http://", "https://")):
            links.append({"href": _safe_url(href),
                          "text": link["text"]})
    return {
        "title": " ".join(parser.title_parts).strip()[:300],
        "text": "\n".join(parser.text_parts)[:MAX_TEXT_CHARS],
        "links": links, "has_form": parser.has_form,
        "has_password_field": parser.has_password_field,
    }


def _browser_candidates() -> list:
    """(name, [candidate paths]) for Chrome/Edge on this platform."""
    env = os.environ
    pf = env.get("ProgramFiles", r"C:\Program Files")
    pf86 = env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = env.get("LOCALAPPDATA", "")
    home = str(Path.home())
    chrome = [
        shutil.which("google-chrome"), shutil.which("chrome"),
        shutil.which("chromium"), shutil.which("chromium-browser"),
        rf"{pf}\Google\Chrome\Application\chrome.exe",
        rf"{pf86}\Google\Chrome\Application\chrome.exe",
        rf"{local}\Google\Chrome\Application\chrome.exe" if local
        else "",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome", "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        f"{home}/.local/bin/google-chrome",
    ]
    edge = [
        shutil.which("microsoft-edge"), shutil.which("msedge"),
        rf"{pf86}\Microsoft\Edge\Application\msedge.exe",
        rf"{pf}\Microsoft\Edge\Application\msedge.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/microsoft-edge", "/usr/bin/microsoft-edge-stable",
    ]
    return [("chrome", chrome), ("edge", edge)]


def _probe_cdp(port: int = CDP_PORT, timeout: float = 0.4):
    """CDP /json/version dict if a browser answers, else None."""
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(port)}/json/version")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(65536).decode("utf-8",
                                                      "replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


class BrowserAgent:
    """Settings, history, task runner and safety gates. See module
    docstring for the honest engine/safety model."""

    def __init__(self, data_dir, sidecar=None, fetcher=None,
                 chat_fn=None, cdp_probe=None, now_fn=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "browser_agent"
        self.sidecar = sidecar
        self.fetcher = fetcher
        self.chat_fn = chat_fn
        self._cdp_probe = cdp_probe or _probe_cdp
        self._now_fn = now_fn
        self._lock = threading.RLock()
        self._vault_cache = None
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------- plumbing
    def _now(self) -> str:
        if self._now_fn:
            now = self._now_fn()
            return now.isoformat().replace("+00:00", "Z") \
                if hasattr(now, "isoformat") else str(now)
        return _now_iso()

    def _read_json(self, name, fallback):
        try:
            data = json.loads((self.root / name).read_text(
                encoding="utf-8"))
            return data if isinstance(data, type(fallback)) else fallback
        except (OSError, ValueError):
            return copy.deepcopy(fallback)

    def _write_json(self, name, payload):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / name
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)

    def _sidecar_obj(self, *names):
        """First sidecar attribute/method result among ``names``."""
        if self.sidecar is None:
            return None
        for name in names:
            obj = getattr(self.sidecar, name, None)
            if obj is None:
                continue
            try:
                return obj() if callable(obj) else obj
            except Exception:
                continue
        return None

    def _permissions_store(self):
        return self._sidecar_obj("permissions_store", "permission_store",
                                 "permissions", "_permissions_store",
                                 "_permissions")

    def _vault(self):
        vault = self._sidecar_obj("vault_store", "credentials_vault",
                                  "vault", "_vault_store", "_vault")
        if vault is not None:
            return vault
        if self._vault_cache is not None:
            return self._vault_cache
        # Only open an existing vault file ourselves; never create a
        # second, empty vault behind the coordinator's back.
        if (self.data_dir / "vault" / "credentials.json").is_file():
            try:
                from credentials_vault import VaultStore
                self._vault_cache = VaultStore(self.data_dir,
                                               sidecar=self.sidecar)
                return self._vault_cache
            except Exception:
                return None
        return None

    def _library_dirs(self) -> dict:
        lib = self._sidecar_obj("file_library", "_file_library")
        docs = getattr(lib, "documents_dir", None)
        media = getattr(lib, "media_dirs", None) or {}
        root = self.data_dir / "library"
        return {
            "document": Path(docs) if docs else root / "documents",
            "image": Path(media.get("image") or root / "media"
                          / "images"),
            "video": Path(media.get("video") or root / "media"
                          / "videos"),
            "podcast": Path(media.get("podcast") or root / "media"
                            / "audio"),
        }

    # ---------------------------------------------------------- settings
    def get_settings(self) -> dict:
        stored = self._read_json("settings.json", {})
        settings = dict(DEFAULT_SETTINGS)
        for key in PERMISSION_KEYS:
            value = str(stored.get(key) or "").strip().lower()
            if value in DECISIONS:
                settings[key] = value
        return {"permissions": settings, **settings}

    settings = get_settings

    def update_settings(self, patch=None, **kwargs) -> dict:
        merged = {}
        if isinstance(patch, dict):
            merged.update(patch.get("permissions")
                          if isinstance(patch.get("permissions"), dict)
                          else patch)
        merged.update(kwargs)
        current = self.get_settings()["permissions"]
        for raw_key, raw_value in merged.items():
            key = _KEY_ALIASES.get(str(raw_key).strip().lower(),
                                   str(raw_key).strip().lower())
            if key not in PERMISSION_KEYS:
                raise BrowserAgentError(
                    f"Unknown browser permission {raw_key!r}; expected "
                    f"one of {list(PERMISSION_KEYS)}.")
            value = str(raw_value or "").strip().lower()
            if value not in DECISIONS:
                raise BrowserAgentError(
                    f"Permission '{key}' must be ask, allow or deny.")
            current[key] = value
        with self._lock:
            self._write_json("settings.json", current)
        return self.get_settings()

    set_settings = update_settings

    def check_permission(self, action, url=None) -> dict:
        """allow|ask|deny for an action, honouring website overrides
        (visit) and the always-ask high-risk actions."""
        action = _ACTION_ALIASES.get(str(action or "").strip().lower(),
                                     str(action or "").strip().lower())
        key = _KEY_ALIASES.get(action, action)
        settings = self.get_settings()["permissions"]
        host = _host(url) if url else ""
        if action in ALWAYS_ASK_ACTIONS:
            return {"decision": "ask", "action": action, "host": host,
                    "source": "high_risk",
                    "reason": f"{action.replace('_', ' ').capitalize()}"
                              " always needs your approval."}
        if key not in PERMISSION_KEYS:
            raise BrowserAgentError(
                f"Unknown browser action {action!r}.")
        if key == "visit" and settings[key] == "deny":
            return {"decision": "deny", "action": action, "host": host,
                    "source": "setting",
                    "reason": "'visit' is set to deny."}
        if key == "visit" and host:
            store = self._permissions_store()
            if store is not None and hasattr(store, "check"):
                try:
                    result = store.check("websites", host, risk="low")
                    decision = result.get("decision")
                    # A standing website override beats the setting;
                    # the store's ask_some default does not.
                    if result.get("source") == "item_override" \
                            and decision in DECISIONS:
                        return {"decision": decision, "action": action,
                                "host": host, "source": "website",
                                "reason": result.get("reason", "")}
                    if decision == "deny":
                        return {"decision": "deny", "action": action,
                                "host": host, "source": "website",
                                "reason": result.get("reason", "")}
                except Exception:
                    pass
        decision = settings[key]
        return {"decision": decision, "action": action, "host": host,
                "source": "setting",
                "reason": f"'{key}' is set to {decision}."}

    # ---------------------------------------------------------- websites
    def list_websites(self) -> dict:
        """Per-website permissions via the shared permissions store,
        when the sidecar exposes one; honestly empty otherwise."""
        store = self._permissions_store()
        if store is None or not hasattr(store, "list_items"):
            return {"websites": [], "available": False,
                    "source": "unavailable",
                    "note": "No permissions store is wired to the "
                            "browser agent yet."}
        try:
            items = store.list_items("websites")
        except Exception as exc:
            return {"websites": [], "available": False,
                    "source": "permissions_store", "note": str(exc)}
        websites = [{"host": i.get("item"), "domain": i.get("item"),
                     "decision": i.get("decision"),
                     "use_count": i.get("use_count", 0),
                     "last_used": i.get("last_used")}
                    for i in items if isinstance(i, dict)]
        return {"websites": websites, "available": True,
                "source": "permissions_store"}

    websites = list_websites

    def set_website_permission(self, host, decision) -> dict:
        store = self._permissions_store()
        if store is None or not hasattr(store, "set_item"):
            raise BrowserAgentError(
                "No permissions store is wired to the browser agent, "
                "so website permissions cannot be saved here.")
        value = str(decision or "").strip().lower()
        if value in ("revoke", "remove", "clear", ""):
            removed = store.revoke("websites", host) \
                if hasattr(store, "revoke") else False
            return {"host": _host(host), "decision": None,
                    "removed": bool(removed)}
        if value not in DECISIONS:
            raise BrowserAgentError(
                "Website permission must be ask, allow or deny.")
        record = store.set_item("websites", host, value)
        return {"host": record.get("item"), "decision": value,
                "record": record}

    # ---------------------------------------------------------- history
    def _history(self) -> list:
        data = self._read_json("history.json", [])
        return [e for e in data if isinstance(e, dict)]

    def _record_history(self, url, title="", task_id=None,
                        status="visited"):
        with self._lock:
            entries = self._history()
            entries.append({
                "id": "hist_" + uuid.uuid4().hex[:12],
                "url": _safe_url(url), "host": _host(url),
                "title": _redact(title)[:300], "status": status,
                "task_id": task_id, "ts": self._now()})
            self._write_json("history.json", entries[-HISTORY_CAP:])

    def list_history(self, limit=100) -> dict:
        entries = list(reversed(self._history()))
        if limit is not None:
            entries = entries[:max(0, int(limit))]
        return {"history": entries, "count": len(self._history())}

    history = list_history

    def clear_history(self) -> dict:
        with self._lock:
            removed = len(self._history())
            self._write_json("history.json", [])
        return {"cleared": True, "removed": removed}

    # ---------------------------------------------------------- browsers
    def detect_browsers(self, probe_cdp=True) -> dict:
        """Installed Chrome/Edge paths + honest CDP availability.

        ``cdp_available`` is only True when a DevTools endpoint
        actually answers; an installed browser is not controllable
        until launched with ``--remote-debugging-port`` (this module
        never launches one)."""
        browsers = []
        for name, candidates in _browser_candidates():
            path = next((c for c in candidates
                         if c and Path(c).is_file()), None)
            browsers.append({"name": name, "installed": bool(path),
                             "path": path})
        cdp = self._cdp_probe(CDP_PORT) if probe_cdp else None
        return {
            "browsers": browsers,
            "cdp_available": bool(cdp),
            "cdp_port": CDP_PORT,
            "cdp_browser": (cdp or {}).get("Browser"),
            "controllable": bool(cdp),
            "note": ("A browser is answering on the DevTools port."
                     if cdp else
                     "No browser is answering on the DevTools port "
                     f"({CDP_PORT}). Installed browsers are not "
                     "controllable until launched with "
                     "--remote-debugging-port; this core does not "
                     "launch browsers."),
        }

    browsers = detect_browsers

    def status(self) -> dict:
        tasks = self._tasks()
        return {
            "settings": self.get_settings()["permissions"],
            "browsers": self.detect_browsers(),
            "websites": self.list_websites(),
            "history_count": len(self._history()),
            "task_count": len(tasks),
            "active_tasks": [t["id"] for t in tasks
                             if t.get("status") in (
                                 "running", "needs_approval",
                                 "paused", "pending")],
            "vault_available": self._vault() is not None,
            "permissions_store_available":
                self._permissions_store() is not None,
            "engine": {
                "fetch": True, "text_extraction": True,
                "click_type_submit": False, "payment": False,
                "upload_transfer": False,
                "limits": [
                    "No CDP/Playwright engine: cannot click, type, "
                    "submit forms, pay or upload files.",
                    "Pages are fetched over HTTP(S); JavaScript-"
                    "rendered content and logged-in sessions are "
                    "not available to the fetcher.",
                    "Credential fill returns a vault handle only; "
                    "typing it needs a real browser engine.",
                    "other_devices/background_sync are permission "
                    "settings only; no device/sync engine exists.",
                ],
            },
        }

    # ---------------------------------------------------------- fetching
    def _validate_fetch_url(self, url) -> str:
        url = str(url or "").strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise BrowserAgentError(
                "Only http(s) pages can be visited.")
        host = parsed.hostname.lower()
        if host in ("localhost",) or host.endswith(".local"):
            raise BrowserAgentError(
                "That address is on this machine/local network, so "
                "the browser agent will not fetch it.")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (ip.is_private or ip.is_loopback
                               or ip.is_link_local or ip.is_reserved):
            raise BrowserAgentError(
                "That address is private/local, so the browser "
                "agent will not fetch it.")
        return url

    def _fetch_raw(self, url) -> dict:
        """{status, body: bytes, content_type, final_url} via the
        injected fetcher or urllib. Size-capped either way."""
        url = self._validate_fetch_url(url)
        if self.fetcher is not None:
            result = self.fetcher(url)
            status, body, content_type, final = 200, result, "", url
            if isinstance(result, tuple):
                status = int(result[0]) if result else 200
                body = result[1] if len(result) > 1 else b""
            elif isinstance(result, dict):
                status = int(result.get("status") or 200)
                body = result.get("body", result.get(
                    "content", result.get("html",
                                          result.get("text", ""))))
                content_type = str(result.get("content_type")
                                   or result.get("content-type") or "")
                final = str(result.get("final_url")
                            or result.get("url") or url)
            if isinstance(body, str):
                body = body.encode("utf-8", "replace")
            body = bytes(body or b"")[:MAX_FETCH_BYTES + 1]
            return {"status": status, "body": body,
                    "content_type": content_type, "final_url": final}
        req = urllib.request.Request(url, headers={
            "User-Agent": "LocalBotz-BrowserAgent",
            "Accept": "text/html,application/xhtml+xml,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return {"status": resp.status,
                        "body": resp.read(MAX_FETCH_BYTES + 1),
                        "content_type": resp.headers.get(
                            "Content-Type", ""),
                        "final_url": resp.geturl()}
        except BrowserAgentError:
            raise
        except Exception as exc:
            raise BrowserAgentError(
                f"Could not open {_safe_url(url)} ({exc}).")

    def fetch_page(self, url, approved=False, task_id=None) -> dict:
        """Fetch + extract one page, honouring the visit permission.
        Returns a ``needs_approval`` dict instead of fetching when
        the policy says ask and ``approved`` is not set."""
        url = self._validate_fetch_url(url)
        gate = self.check_permission("visit", url)
        if gate["decision"] == "deny":
            return {"ok": False, "status": "denied", "url": _safe_url(url),
                    "host": _host(url), "reason": gate["reason"]}
        if gate["decision"] == "ask" and not approved:
            return {"ok": False, "status": "needs_approval",
                    "needs_approval": True, "action": "visit",
                    "url": _safe_url(url), "host": _host(url),
                    "reason": gate["reason"]}
        raw = self._fetch_raw(url)
        if raw["status"] >= 400:
            self._record_history(raw["final_url"], task_id=task_id,
                                 status=f"http_{raw['status']}")
            return {"ok": False, "status": "http_error",
                    "http_status": raw["status"],
                    "url": _safe_url(raw["final_url"]),
                    "host": _host(raw["final_url"])}
        text = raw["body"][:MAX_FETCH_BYTES].decode("utf-8", "replace")
        page = extract_text(text, base_url=raw["final_url"])
        self._record_history(raw["final_url"], page["title"],
                             task_id=task_id)
        return {"ok": True, "status": "visited",
                "url": _safe_url(raw["final_url"]),
                "host": _host(raw["final_url"]),
                "http_status": raw["status"],
                "content_type": raw["content_type"],
                "truncated": len(raw["body"]) > MAX_FETCH_BYTES,
                **page}

    visit = fetch_page

    # ---------------------------------------------------------- credentials
    def request_credential_fill(self, url, approved=False) -> dict:
        """Vault fill *handle* for a page — never a password.

        Domain must match the vault entry; the handle is withheld
        while approval is outstanding, and ``agent_fill`` is left
        for a real browser engine to call at typing time."""
        host = _host(url)
        if not host:
            raise BrowserAgentError("A site URL/domain is required.")
        gate = self.check_permission("fill_credentials", url)
        if gate["decision"] == "deny":
            return {"ok": False, "status": "denied", "host": host,
                    "reason": "'fill_credentials' is set to deny."}
        vault = self._vault()
        if vault is None or not hasattr(vault, "agent_request"):
            return {"ok": False, "status": "vault_unavailable",
                    "host": host,
                    "reason": "No credentials vault is wired to the "
                              "browser agent."}
        try:
            handle = vault.agent_request(host)
        except Exception as exc:  # locked / never / unknown domain
            return {"ok": False, "status": "denied", "host": host,
                    "reason": _redact(str(exc))[:300]}
        if not isinstance(handle, dict):
            return {"ok": False, "status": "denied", "host": host,
                    "reason": "The vault returned no fill handle."}
        domain = str(handle.get("domain") or "")
        if not _domain_matches(host, domain):
            return {"ok": False, "status": "domain_mismatch",
                    "host": host, "domain": domain,
                    "reason": "The saved credential is for a "
                              "different domain, so it will not be "
                              "used on this page."}
        # Whitelist fields: even a misbehaving vault cannot smuggle
        # a password/username into logs, tasks or the model.
        safe = {"site": str(handle.get("site") or domain)[:200],
                "domain": domain, "host": host,
                "username_masked": str(
                    handle.get("username_masked") or "")[:100],
                "requires_approval": bool(
                    handle.get("requires_approval"))}
        needs = safe["requires_approval"] or gate["decision"] == "ask"
        if needs and not approved:
            return {"ok": False, "status": "needs_approval",
                    "needs_approval": True, "action": "fill_credentials",
                    **safe,
                    "reason": "Approve using the saved credential "
                              f"for {domain} (handle withheld until "
                              "then)."}
        return {"ok": True, "status": "ready_for_fill",
                "handle_id": handle.get("handle_id"), **safe,
                "note": "Handle only — a browser engine must call "
                        "vault.agent_fill(handle_id, approved=True) "
                        "at typing time; the password never passes "
                        "through the browser agent or the model."}

    credential_fill_request = request_credential_fill

    # ---------------------------------------------------------- downloads
    def scan_download(self, filename, size, head=b"") -> dict:
        """Extension/size/magic scan. Pure; no file is written."""
        name = sanitize_filename(filename, "download")
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        issues = []
        if ext in _DANGEROUS_EXTS:
            issues.append(f".{ext} files can run code and are refused.")
        kind = kind_for_ext(ext)
        if kind is None and ext not in _DANGEROUS_EXTS:
            issues.append(f".{ext or '?'} is not a library file type.")
        limit = SIZE_LIMITS.get(kind, 0) if kind else 0
        if kind and int(size or 0) > limit:
            issues.append(
                f"Too large for a {kind} "
                f"({int(size) // (1024 * 1024)} MB; limit "
                f"{limit // (1024 * 1024)} MB).")
        magic_ok = None
        if ext in _MAGIC and head:
            magic_ok = any(bytes(head).startswith(m)
                           for m in _MAGIC[ext])
            if not magic_ok:
                issues.append(
                    f"Content does not look like a real .{ext} file.")
        return {"ok": not issues, "filename": name, "ext": ext,
                "kind": kind, "size": int(size or 0),
                "size_limit": limit, "magic_ok": magic_ok,
                "issues": issues}

    def route_download(self, filename, data: bytes,
                       source_url="") -> dict:
        """Scan + write bytes into library documents/media by ext,
        renaming on collision. The library's owned-file scan picks
        the file up on its next list."""
        data = bytes(data or b"")
        scan = self.scan_download(filename, len(data), data[:16])
        if not scan["ok"]:
            return {"ok": False, "status": "rejected", "scan": scan,
                    "reason": " ".join(scan["issues"])}
        folder = self._library_dirs()[scan["kind"]]
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / scan["filename"]
        if dest.exists():
            stem, _, ext = scan["filename"].rpartition(".")
            for n in range(2, 10000):
                dest = folder / f"{stem} ({n}).{ext}"
                if not dest.exists():
                    break
            else:
                dest = folder / f"{stem}-{uuid.uuid4().hex[:8]}.{ext}"
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        return {"ok": True, "status": "downloaded", "kind": scan["kind"],
                "filename": dest.name, "path": str(dest),
                "size": len(data), "scan": scan,
                "source_url": _safe_url(source_url) if source_url
                else "",
                "renamed": dest.name != scan["filename"]}

    def download(self, url, filename=None, approved=False) -> dict:
        """Gated download: permission first, then fetch + route."""
        url = self._validate_fetch_url(url)
        gate = self.check_permission("download", url)
        if gate["decision"] == "deny":
            return {"ok": False, "status": "denied",
                    "url": _safe_url(url), "reason": gate["reason"]}
        if gate["decision"] == "ask" and not approved:
            return {"ok": False, "status": "needs_approval",
                    "needs_approval": True, "action": "download",
                    "url": _safe_url(url), "host": _host(url),
                    "reason": gate["reason"]}
        raw = self._fetch_raw(url)
        if raw["status"] >= 400:
            return {"ok": False, "status": "http_error",
                    "http_status": raw["status"],
                    "url": _safe_url(url)}
        name = filename or urllib.parse.unquote(
            urllib.parse.urlparse(raw["final_url"]).path
            .rstrip("/").split("/")[-1]) or "download"
        result = self.route_download(name, raw["body"], source_url=url)
        if result.get("ok"):
            self._record_history(url, result["filename"],
                                 status="downloaded")
        return result

    # ---------------------------------------------------------- uploads
    def validate_upload(self, path, user_selected=False,
                        selected_paths=None) -> dict:
        """Validate a user-selected upload candidate. Contents are
        never read; the agent may not choose files itself."""
        raw = str(path or "").strip()
        selected = bool(user_selected)
        if selected_paths:
            wanted = {os.path.normcase(os.path.abspath(str(p)))
                      for p in selected_paths}
            selected = selected or (
                os.path.normcase(os.path.abspath(raw)) in wanted)
        if not selected:
            return {"ok": False, "status": "needs_user_selection",
                    "needs_approval": True, "action": "upload",
                    "reason": "Only a file the user explicitly "
                              "selected can be uploaded."}
        candidate = Path(raw).expanduser()
        issues = []
        if not candidate.is_file() or candidate.is_symlink():
            issues.append("That file does not exist (or is a link).")
            return {"ok": False, "status": "rejected",
                    "filename": candidate.name, "issues": issues}
        resolved = candidate.resolve()
        name = sanitize_filename(candidate.name, "upload")
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        if candidate.name.lower() in _SENSITIVE_NAMES \
                or candidate.name.startswith(".env"):
            issues.append("That looks like a secrets file and will "
                          "not be uploaded.")
        for protected in (self.root, self.data_dir / "vault"):
            try:
                if resolved == protected.resolve() or \
                        protected.resolve() in resolved.parents:
                    issues.append("LocalBotz private data cannot be "
                                  "uploaded.")
            except OSError:
                pass
        if ext in _DANGEROUS_EXTS:
            issues.append(f".{ext} files can run code and are refused.")
        kind = kind_for_ext(ext)
        size = resolved.stat().st_size
        if kind and size > SIZE_LIMITS[kind]:
            issues.append(f"Too large for a {kind} upload.")
        if size == 0:
            issues.append("That file is empty.")
        return {"ok": not issues,
                "status": "ready_for_upload" if not issues
                else "rejected",
                "path": str(resolved), "filename": name, "ext": ext,
                "kind": kind, "size": size, "issues": issues,
                "note": "Validated only — sending it needs a real "
                        "browser engine." if not issues else ""}

    # ---------------------------------------------------------- planning
    def plan_task(self, text, urls=None) -> dict:
        """Step plan via chat_fn when available, else heuristics.
        Only the redacted task text reaches the model."""
        text = str(text or "").strip()
        if not text and not urls:
            raise BrowserAgentError("Describe the browser task first.")
        found = list(urls or []) + _URL_RE.findall(text)
        seen, clean_urls = set(), []
        for url in found:
            url = url.rstrip(".,;")
            if url not in seen:
                seen.add(url)
                clean_urls.append(url)
        if self.chat_fn is not None:
            steps = self._plan_with_model(text, clean_urls)
            if steps:
                return {"steps": steps, "source": "model"}
        return {"steps": self._plan_heuristic(text, clean_urls),
                "source": "heuristic"}

    def _plan_with_model(self, text, urls):
        prompt = (
            "Plan a web task as JSON only: a list of steps "
            '{"action": one of ' + ", ".join(STEP_ACTIONS) +
            ', "url": "https://...", "description": "..."}. '
            "At most 12 steps. Never include passwords or secrets. "
            f"Task: {_redact(text)[:2000]} URLs: {urls}")
        try:
            result = self.chat_fn([
                {"role": "system",
                 "content": "You plan browser tasks. Reply JSON only."},
                {"role": "user", "content": prompt}])
        except Exception:
            return None
        reply = result.get("text") if isinstance(result, dict) \
            else str(result or "")
        match = re.search(r"\[.*\]", reply, re.S)
        if not match:
            return None
        try:
            raw_steps = json.loads(match.group(0))
        except ValueError:
            return None
        steps = []
        for raw in raw_steps if isinstance(raw_steps, list) else []:
            if not isinstance(raw, dict):
                continue
            action = _ACTION_ALIASES.get(
                str(raw.get("action") or "").strip().lower(),
                str(raw.get("action") or "").strip().lower())
            if action not in STEP_ACTIONS:
                continue
            step = {"action": action,
                    "description": _redact(
                        raw.get("description") or action)[:300]}
            if raw.get("url"):
                step["url"] = str(raw["url"])[:500]
            elif urls:
                step["url"] = urls[0]
            steps.append(step)
            if len(steps) >= 12:
                break
        return steps or None

    def _plan_heuristic(self, text, urls) -> list:
        low = text.lower()
        steps = []
        for url in urls[:5]:
            steps.append({"action": "visit", "url": url,
                          "description": f"Open {_safe_url(url)}"})
        if not urls:
            query = urllib.parse.quote_plus(_redact(text)[:200])
            steps.append({
                "action": "visit",
                "url": f"https://html.duckduckgo.com/html/?q={query}",
                "description": "Search the web for the task"})
        first = steps[0]["url"]
        if re.search(r"\b(sign[ -]?in|log[ -]?in|login)\b", low):
            steps.append({"action": "sign_in", "url": first,
                          "description": "Sign in (approval + vault "
                                         "handle required)"})
        if "download" in low:
            steps.append({"action": "download", "url": first,
                          "description": "Download from the page "
                                         "(approval required)"})
        if "upload" in low:
            steps.append({"action": "upload", "url": first,
                          "description": "Upload a user-selected "
                                         "file (approval required)"})
        if re.search(r"\b(pay|payment|checkout|buy|purchase)\b", low):
            steps.append({"action": "payment", "url": first,
                          "description": "Payment (always needs "
                                         "approval; needs engine)"})
        elif re.search(r"\b(submit|send|post|book|order)\b", low):
            steps.append({"action": "submit", "url": first,
                          "description": "Submit (approval required; "
                                         "needs engine)"})
        steps.append({"action": "summarize", "url": first,
                      "description": "Summarise what was found"})
        return steps

    # ---------------------------------------------------------- tasks
    def _tasks(self) -> list:
        data = self._read_json("tasks.json", [])
        return [t for t in data if isinstance(t, dict) and t.get("id")]

    def _save_task(self, task, force_flags=False):
        with self._lock:
            existing = next((t for t in self._tasks()
                             if t["id"] == task["id"]), None)
            if existing is not None and not force_flags:
                # A pause/stop requested while a step was running
                # (another thread, or re-entrantly from a fetcher)
                # must not be clobbered by the runner's own saves.
                for flag in ("pause_requested", "stop_requested"):
                    task[flag] = bool(task.get(flag)
                                      or existing.get(flag))
            tasks = [t for t in self._tasks() if t["id"] != task["id"]]
            tasks.append(copy.deepcopy(task))
            self._write_json("tasks.json", tasks[-TASK_CAP:])

    def create_task(self, text, urls=None, upload_path=None,
                    user_selected_upload=False) -> dict:
        plan = self.plan_task(text, urls=urls)
        task = {
            "id": "btask_" + uuid.uuid4().hex[:12],
            "text": _redact(text)[:2000], "status": "pending",
            "plan_source": plan["source"],
            "steps": [{**step, "status": "pending", "log": []}
                      for step in plan["steps"]],
            "next_step": 0, "approved_actions": [],
            "pending_approval": None, "pages": [], "result": None,
            "upload_path": str(upload_path or "") or None,
            "user_selected_upload": bool(user_selected_upload),
            "pause_requested": False, "stop_requested": False,
            "created_at": self._now(), "updated_at": self._now(),
        }
        self._save_task(task)
        return copy.deepcopy(task)

    def get_task(self, task_id) -> dict:
        for task in self._tasks():
            if task["id"] == task_id:
                return copy.deepcopy(task)
        raise BrowserAgentError("No such browser task.")

    def list_tasks(self, limit=50) -> dict:
        tasks = list(reversed(self._tasks()))[:max(0, int(limit))]
        return {"tasks": tasks, "count": len(self._tasks())}

    def _mutate_task(self, task_id, **changes) -> dict:
        task = self.get_task(task_id)
        task.update(changes)
        task["updated_at"] = self._now()
        self._save_task(task, force_flags=bool(
            {"pause_requested", "stop_requested"} & set(changes)))
        return copy.deepcopy(task)

    def pause_task(self, task_id) -> dict:
        task = self.get_task(task_id)
        if task["status"] in ("completed", "stopped", "failed"):
            return task
        return self._mutate_task(task_id, pause_requested=True,
                                 status="paused")

    def stop_task(self, task_id) -> dict:
        task = self.get_task(task_id)
        if task["status"] in ("completed", "failed"):
            return task
        return self._mutate_task(task_id, stop_requested=True,
                                 status="stopped",
                                 pending_approval=None)

    def resume_task(self, task_id) -> dict:
        task = self._mutate_task(task_id, pause_requested=False,
                                 status="pending")
        return self._execute(task)

    def approve_task(self, task_id, action=None) -> dict:
        """Record approval for the pending gate and resume."""
        task = self.get_task(task_id)
        pending = task.get("pending_approval") or {}
        approved = list(task.get("approved_actions") or [])
        for value in (action, pending.get("action")):
            if value and value not in approved:
                approved.append(value)
        task = self._mutate_task(task_id, approved_actions=approved,
                                 pending_approval=None,
                                 pause_requested=False,
                                 status="pending")
        return self._execute(task)

    def run_task(self, task_or_text, urls=None, approved=False,
                 approvals=None, upload_path=None,
                 user_selected_upload=False) -> dict:
        """Create (from text) or load (by id) a task and run it until
        it completes, fails, or hits an approval gate / pause / stop."""
        if isinstance(task_or_text, str) and \
                task_or_text.startswith("btask_"):
            task = self.get_task(task_or_text)
            changes = {}
            if upload_path:
                changes["upload_path"] = str(upload_path)
            if user_selected_upload:
                changes["user_selected_upload"] = True
            if changes:
                task = self._mutate_task(task["id"], **changes)
        else:
            task = self.create_task(
                task_or_text, urls=urls, upload_path=upload_path,
                user_selected_upload=user_selected_upload)
        approved_actions = list(task.get("approved_actions") or [])
        if approved:
            approved_actions += [a for a in GATED_ACTIONS + ("visit",)
                                 if a not in approved_actions]
        for action in approvals or []:
            if action not in approved_actions:
                approved_actions.append(action)
        if approved_actions != task.get("approved_actions"):
            task = self._mutate_task(
                task["id"], approved_actions=approved_actions)
        return self._execute(task)

    # ---------------------------------------------------------- execution
    def _log_step(self, task, step, message, status=None):
        step["log"].append({"ts": self._now(),
                            "message": _redact(message)[:500]})
        if status:
            step["status"] = status
        task["updated_at"] = self._now()
        self._save_task(task)

    def _gate(self, task, step, index, action, url, reason):
        step["status"] = "needs_approval"
        task["status"] = "needs_approval"
        task["next_step"] = index
        task["pending_approval"] = {
            "action": action, "step_index": index,
            "url": _safe_url(url) if url else "",
            "host": _host(url) if url else "", "reason": reason}
        self._log_step(task, step,
                       f"Approval needed before {action}: {reason}")
        return copy.deepcopy(task)

    def _execute(self, task) -> dict:
        if task.get("stop_requested") or task["status"] == "stopped":
            return self._mutate_task(task["id"], status="stopped")
        task["status"] = "running"
        task["pending_approval"] = None
        self._save_task(task)
        approved = set(task.get("approved_actions") or [])
        index = int(task.get("next_step") or 0)
        while index < len(task["steps"]):
            # Pause/stop may be requested re-entrantly (fetcher /
            # chat_fn) or by another thread via the stored record.
            stored = self.get_task(task["id"])
            if stored.get("stop_requested"):
                return self._mutate_task(task["id"], status="stopped",
                                         next_step=index)
            if stored.get("pause_requested"):
                return self._mutate_task(task["id"], status="paused",
                                         next_step=index)
            step = task["steps"][index]
            action, url = step["action"], step.get("url") or ""
            step["status"] = "running"
            self._log_step(task, step, f"Step {index + 1}: {action} "
                                       f"{_safe_url(url)}".strip())
            outcome = self._run_step(task, step, index, approved)
            if outcome is not None:  # gated / denied task dict
                return outcome
            index += 1
            task["next_step"] = index
            self._save_task(task)
        task["status"] = "completed"
        task["result"] = {
            "pages": [{"url": p["url"], "title": p["title"],
                       "excerpt": p["text"][:1000]}
                      for p in task["pages"]],
            "summary": self._summarize(task),
            "engine_limits": self.status_engine_limits(),
        }
        task["updated_at"] = self._now()
        self._save_task(task)
        return copy.deepcopy(task)

    @staticmethod
    def status_engine_limits() -> list:
        return ["Steps marked needs_engine need a real browser "
                "engine (CDP) to click/type/submit/pay/upload; "
                "this core fetched and planned only."]

    def _summarize(self, task) -> str:
        pages = task.get("pages") or []
        if self.chat_fn is not None and pages:
            try:
                result = self.chat_fn([
                    {"role": "system",
                     "content": "Summarise the fetched pages for the "
                                "task in a few plain sentences."},
                    {"role": "user",
                     "content": _redact(task["text"])[:1000] + "\n\n"
                     + "\n\n".join(
                         f"{p['title']} ({p['url']})\n{p['text'][:3000]}"
                         for p in pages[:3])}])
                reply = result.get("text") if isinstance(result, dict) \
                    else str(result or "")
                if reply.strip():
                    return _redact(reply)[:4000]
            except Exception:
                pass
        if not pages:
            return "No pages were fetched."
        bits = [f"{p['title'] or p['host']}: {p['text'][:240]}"
                for p in pages[:3]]
        return _redact(" ".join(bits))[:4000]

    def _run_step(self, task, step, index, approved):
        """Run one step; return a task dict to stop, else None."""
        action, url = step["action"], step.get("url") or ""
        if action == "visit":
            gate = self.check_permission("visit", url)
            if gate["decision"] == "deny":
                self._log_step(task, step, gate["reason"], "denied")
                return self._finish_blocked(task, index, gate["reason"])
            if gate["decision"] == "ask" and "visit" not in approved:
                return self._gate(task, step, index, "visit", url,
                                  gate["reason"])
            try:
                page = self.fetch_page(url, approved=True,
                                       task_id=task["id"])
            except BrowserAgentError as exc:
                self._log_step(task, step, str(exc), "failed")
                return self._finish_blocked(task, index, str(exc))
            if not page.get("ok"):
                self._log_step(task, step,
                               page.get("reason") or page["status"],
                               "failed")
                return self._finish_blocked(
                    task, index, page.get("reason") or page["status"])
            task["pages"].append({
                "url": page["url"], "host": page["host"],
                "title": page["title"], "text": page["text"][:8000],
                "links": page["links"][:20],
                "has_password_field": page["has_password_field"]})
            step["result"] = {"url": page["url"],
                              "title": page["title"],
                              "chars": len(page["text"])}
            self._log_step(task, step,
                           f"Fetched {page['url']} "
                           f"({len(page['text'])} chars)", "done")
            return None
        if action in ("sign_in", "fill_credentials"):
            if action not in approved \
                    and "fill_credentials" not in approved:
                return self._gate(
                    task, step, index, action, url,
                    "Signing in / filling credentials always needs "
                    "your approval.")
            fill = self.request_credential_fill(url, approved=True)
            step["result"] = {k: v for k, v in fill.items()
                              if k != "handle_id"}
            if fill.get("ok"):
                # Handle stays out of the persisted task record too.
                self._log_step(
                    task, step,
                    f"Vault handle ready for {fill['domain']} "
                    f"({fill['username_masked']}); typing needs a "
                    "browser engine.", "needs_engine")
            else:
                self._log_step(task, step,
                               fill.get("reason") or fill["status"],
                               "blocked")
            return None
        if action in ("submit", "payment"):
            if action not in approved:
                return self._gate(
                    task, step, index, action, url,
                    f"{action.capitalize()} always needs your "
                    "approval.")
            self._log_step(task, step,
                           f"Approved, but {action} needs a real "
                           "browser engine; nothing was submitted/"
                           "paid.", "needs_engine")
            return None
        if action == "download":
            gate = self.check_permission("download", url)
            if gate["decision"] == "deny":
                self._log_step(task, step, gate["reason"], "denied")
                return None
            if gate["decision"] == "ask" \
                    and "download" not in approved:
                return self._gate(task, step, index, "download", url,
                                  gate["reason"])
            result = self.download(url, approved=True)
            step["result"] = result
            self._log_step(
                task, step,
                result.get("filename") or result.get("reason")
                or result["status"],
                "done" if result.get("ok") else "blocked")
            return None
        if action == "upload":
            if not task.get("upload_path") \
                    or not task.get("user_selected_upload"):
                return self._gate(
                    task, step, index, "upload", url,
                    "Choose the file to upload first; the agent "
                    "cannot pick files itself.")
            gate = self.check_permission("upload", url)
            if gate["decision"] == "deny":
                self._log_step(task, step, gate["reason"], "denied")
                return None
            if gate["decision"] == "ask" and "upload" not in approved:
                return self._gate(task, step, index, "upload", url,
                                  gate["reason"])
            result = self.validate_upload(task["upload_path"],
                                          user_selected=True)
            step["result"] = result
            self._log_step(
                task, step,
                result.get("filename") or result["status"],
                "needs_engine" if result.get("ok") else "blocked")
            return None
        if action == "summarize":
            step["result"] = {"summary": self._summarize(task)}
            self._log_step(task, step, "Summary ready.", "done")
            return None
        self._log_step(task, step, f"Unknown action {action}.",
                       "skipped")
        return None

    def _finish_blocked(self, task, index, reason):
        task["status"] = "blocked"
        task["next_step"] = index
        task["result"] = {"summary": _redact(reason)[:1000],
                          "pages": []}
        task["updated_at"] = self._now()
        self._save_task(task)
        return copy.deepcopy(task)
