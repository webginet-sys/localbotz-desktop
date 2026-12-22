"""Secure Credentials Store for LocalBotz — Webginet Team original.

Backend core only: the parent sidecar wires HTTP routes (``/vault/*``)
to :class:`VaultStore`; this module owns no routes and no frontend.

What it stores
--------------
``<data_dir>/vault/credentials.json`` — entries whose username,
password / API key and notes are AES-256-GCM ciphertext only::

    {id, site, domain, username_enc, password_enc, notes_enc,
     permission: allow|ask|never, expiry, kind: password|api_key,
     provider, created, updated, last_used}

plus a small ``master`` metadata block (mode, scrypt salt, an encrypted
verifier constant, optional admin-passphrase verifier hash — never a
key or passphrase). The audit log is ``<data_dir>/vault/audit.jsonl``:
events, entry ids, sites/domains and outcomes only — never usernames,
passwords, notes, tokens or passphrases.

Encryption
----------
AES-256-GCM via the pure-Python implementation already in
``multiagent.py`` (the sidecar ships no ``cryptography`` library; that
implementation is pinned by NIST GCM test vectors in
``tests/test_multiagent.py`` and re-checked in this module's tests).
Each field gets a fresh 12-byte IV and AAD binding it to
``localbotz-vault-v1:<entry-id>:<field>``, so ciphertext cannot be
swapped between entries or fields without failing authentication.
Pure-Python AES is not constant-time; that is an accepted, documented
limitation of the stdlib-only sidecar (same as multi-agent backups).

Master key — honest model
-------------------------
Exactly one of three modes, chosen at construction and recorded in the
file; opening a vault with a different mode is an error:

1. ``master_key_provider`` callable — returns 32 key bytes (or a
   hex/base64 string, or ``{"key": ..., "mode": "..."}``). The caller
   owns where the key lives.
2. ``sidecar`` secret store — a random 32-byte master key is generated
   once and kept via ``sidecar.store_secret`` / ``get_secret`` (name
   ``vault-master-key-v1``). That store uses the OS keychain through
   the optional ``keyring`` package when a backend is available
   (Windows Credential Manager — DPAPI-backed — macOS Keychain, or a
   Linux secret service) and otherwise falls back to a 0600 file in
   ``<data_dir>/keychain/``. The fallback is *not* DPAPI/keychain
   protection: anyone who can read that file as the OS user can
   decrypt the vault. ``status()`` reports which one is actually in
   use; it never claims keychain protection it does not have.
3. Passphrase — no sidecar/provider: the master key is derived from a
   user passphrase with scrypt (n=16384, r=8, p=1, 32-byte key, random
   16-byte salt). Nothing usable is stored; the vault is locked until
   ``unlock(passphrase)`` and the key lives in memory only. Lose the
   passphrase, lose the vault (export an encrypted backup).

Reveal / re-auth
----------------
``list``/``get`` only ever return a masked username
(``w***et@g***.com``) and, for API keys, the last 4 characters.
``reveal()`` returns plaintext and requires an admin re-auth session:
``unlock(passphrase=None, ttl_seconds=300)`` verifies the passphrase
(passphrase mode, or the admin passphrase set with
``set_admin_passphrase`` in keychain/provider mode) and returns a
single ``reauth_token`` valid for the TTL; ``reveal(id,
reauth_token=...)`` or ``reveal(id, passphrase=...)`` checks it.
In keychain/provider mode with *no* admin passphrase set, ``unlock()``
issues a session on the caller's say-so — so the wiring must only call
it from an authenticated admin UI action, and setting an admin
passphrase is strongly recommended. ``status()`` says which applies.

Agent access — honest model
---------------------------
``agent_request(domain)`` applies the per-entry permission gate and
returns only a handle ``{handle_id, site, domain, username_masked,
requires_approval}`` — never a password. ``agent_fill(handle_id,
approved)`` is single-use, expires in 5 minutes, refuses ``ask``
entries without ``approved=True``, audits the fill, and returns the
username/password *to the sidecar caller only*. That caller is
expected to type the values straight into a browser form / provider
header. If wiring instead returns them as an LLM tool result, the
password enters the model context and this module cannot prevent that
— do not wire it that way.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import string
import threading
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

# Reuse the NIST-vector-verified pure-Python AES-256-GCM from the
# multi-agent backup code instead of duplicating it.
from multiagent import MultiAgentError, aes_gcm_decrypt, aes_gcm_encrypt

PERMISSIONS = {"allow", "ask", "never"}
KINDS = {"password", "api_key"}
MASTER_SECRET_NAME = "vault-master-key-v1"
_AAD_PREFIX = b"localbotz-vault-v1"
_VERIFIER_PLAINTEXT = b"localbotz-vault-verifier-v1"
_SCRYPT = {"n": 16384, "r": 8, "p": 1}
_HANDLE_TTL_SECONDS = 300
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")


class VaultError(ValueError):
    """Plain-words vault failure for the user."""

    code = "vault_error"


class VaultLockedError(VaultError):
    code = "vault_locked"


class VaultAuthError(VaultError):
    code = "vault_auth_failed"


class VaultPermissionError(VaultError):
    code = "vault_permission_denied"


class VaultNotFoundError(VaultError):
    code = "vault_not_found"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text) -> bytes:
    return base64.b64decode(str(text or ""), validate=True)


def normalize_domain(value) -> str:
    """'https://www.Example.com/login?x=1' -> 'example.com'."""
    text = str(value or "").strip().lower()
    if not text:
        raise VaultError("A domain (or site URL) is required.")
    host = urlparse(text if "://" in text else f"//{text}").hostname or ""
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or not _DOMAIN_RE.match(host):
        raise VaultError(f"That does not look like a domain: {value!r}")
    return host


def mask_username(username: str) -> str:
    """'wallet@gmail.com' -> 'w***et@g***.com'; never the full value."""
    text = str(username or "")
    if not text:
        return ""
    if "@" in text:
        local, _, domain = text.partition("@")
        host, dot, tld = domain.rpartition(".")
        masked_host = (host[:1] + "***") if host else "***"
        return (f"{_mask_local(local)}@{masked_host}"
                f"{dot}{tld}" if dot else f"{_mask_local(local)}@***")
    return _mask_local(text)


def _mask_local(local: str) -> str:
    if len(local) <= 1:
        return "***"
    if len(local) <= 3:
        return local[:1] + "***"
    return local[:1] + "***" + local[-2:]


def mask_secret_last4(secret: str) -> str:
    """API keys are shown as last-4 only, e.g. '••••c3d4'."""
    text = str(secret or "")
    return "••••" + text[-4:] if len(text) >= 4 else "••••"


def generate_password(length: int = 20, symbols: bool = True,
                      exclude_ambiguous: bool = False) -> str:
    """Strong random password (secrets module, every class present)."""
    if not 8 <= int(length) <= 128:
        raise VaultError("Password length must be between 8 and 128.")
    classes = [string.ascii_lowercase, string.ascii_uppercase,
               string.digits]
    if symbols:
        classes.append("!@#$%^&*()-_=+[]{}<>?")
    if exclude_ambiguous:
        classes = [c.translate({ord(ch): None for ch in "Il1O0o"})
                   for c in classes]
    alphabet = "".join(classes)
    chars = [secrets.choice(c) for c in classes]
    chars += [secrets.choice(alphabet)
              for _ in range(int(length) - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _scrypt(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt,
                          dklen=32, **_SCRYPT)


def _parse_expiry(value):
    """Validate/normalise an expiry date or datetime; None stays None."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise VaultError(
            "Expiry must be a date like 2027-01-31 (or a full ISO "
            "datetime), or empty for no expiry.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_expired(expiry) -> bool:
    if not expiry:
        return False
    today = datetime.now(timezone.utc).date().isoformat()
    return str(expiry)[:10] < today


class VaultStore:
    """Encrypted credentials vault. See module docstring for the model."""

    def __init__(self, data_dir, sidecar=None, master_key_provider=None):
        self.data_dir = Path(data_dir)
        self.vault_dir = self.data_dir / "vault"
        self.store_path = self.vault_dir / "credentials.json"
        self.audit_path = self.vault_dir / "audit.jsonl"
        self.sidecar = sidecar
        self.master_key_provider = master_key_provider
        if master_key_provider is not None:
            self._mode = "provider"
        elif sidecar is not None:
            self._mode = "sidecar-secret-store"
        else:
            self._mode = "passphrase"
        self._lock = threading.RLock()
        self._master_key: bytes | None = None
        self._master_source: str | None = None  # honest detail for status
        self._sessions: dict[str, float] = {}   # sha256(token) -> expiry
        self._handles: dict[str, dict] = {}
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.vault_dir, 0o700)
        except OSError:
            pass

    # ------------------------------------------------------------ storage
    def _load(self) -> dict:
        if not self.store_path.exists():
            return {"format": "localbotz-vault", "version": 1,
                    "master": {"mode": self._mode}, "entries": []}
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise VaultError(
                "The vault file is damaged or unreadable; restore it "
                "from an encrypted backup.")
        if not isinstance(data, dict) \
                or data.get("format") != "localbotz-vault" \
                or not isinstance(data.get("entries"), list):
            raise VaultError("That file is not a LocalBotz vault.")
        stored_mode = (data.get("master") or {}).get("mode")
        # provider and sidecar are both "external key" modes and may be
        # swapped by wiring; passphrase must match exactly.
        if stored_mode and (stored_mode == "passphrase") \
                != (self._mode == "passphrase"):
            raise VaultError(
                f"This vault was created in '{stored_mode}' master-key "
                f"mode but was opened in '{self._mode}' mode. Open it "
                "the same way it was created.")
        return data

    def _save(self, data: dict) -> None:
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.store_path)

    def _audit(self, event: str, entry: dict | None = None,
               result: str = "ok", detail: str = "") -> None:
        """Audit events only — never usernames/secrets/tokens."""
        record = {"id": uuid.uuid4().hex, "ts": _now_iso(),
                  "event": event, "result": result,
                  "ok": result == "ok"}
        if entry:
            record.update({"entry_id": entry.get("id"),
                           "site": entry.get("site"),
                           "domain": entry.get("domain"),
                           "kind": entry.get("kind")})
        if detail:
            record["detail"] = detail
        try:
            with open(self.audit_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
            os.chmod(self.audit_path, 0o600)
        except OSError:
            pass  # auditing must never break the operation itself

    def audit_log(self, limit: int = 100) -> list[dict]:
        if not self.audit_path.exists():
            return []
        lines = self.audit_path.read_text(
            encoding="utf-8", errors="replace").splitlines()
        out = []
        for line in lines[-max(1, int(limit)):]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    # ---------------------------------------------------------- master key
    def _coerce_key(self, raw, source: str) -> bytes:
        if isinstance(raw, dict):
            source = str(raw.get("mode") or raw.get("source") or source)
            raw = raw.get("key")
        if isinstance(raw, str):
            text = raw.strip()
            try:
                raw = bytes.fromhex(text) if re.fullmatch(
                    r"[0-9a-fA-F]{64}", text) else _unb64(text)
            except ValueError:
                raw = b""
        if not isinstance(raw, (bytes, bytearray)) or len(raw) != 32:
            raise VaultError(
                "The master key provider did not return a 32-byte key.")
        self._master_source = source
        return bytes(raw)

    def _external_key(self, data: dict) -> bytes:
        """Master key from provider callable or sidecar secret store."""
        if self._master_key is not None:
            return self._master_key
        if self.master_key_provider is not None:
            try:
                raw = self.master_key_provider()
            except Exception as exc:
                raise VaultError(
                    f"The master key provider failed: {exc}")
            if raw is None:
                raise VaultLockedError(
                    "The master key provider returned no key; the "
                    "vault stays locked.")
            key = self._coerce_key(raw, "custom master_key_provider")
        else:
            existing = None
            try:
                existing = self.sidecar.get_secret(MASTER_SECRET_NAME)
            except Exception:
                existing = None
            if existing:
                key = self._coerce_key(existing, "sidecar secret store")
                # Report honestly whether that store is the OS
                # keychain or its 0600-file fallback.
                backend = None
                probe = getattr(self.sidecar, "_keyring_backend", None)
                if callable(probe):
                    try:
                        backend = probe()
                    except Exception:
                        backend = None
                self._master_source = (
                    "OS keychain via sidecar secret store (keyring)"
                    if backend is not None else
                    "sidecar secret store 0600-file fallback "
                    "(no OS keychain backend available — not "
                    "DPAPI/keychain protected)")
            else:
                key = secrets.token_bytes(32)
                try:
                    stored = self.sidecar.store_secret(
                        MASTER_SECRET_NAME, _b64(key))
                except Exception as exc:
                    raise VaultError(
                        f"Could not store the new vault master key: {exc}")
                where = (stored or {}).get("keychain")
                self._master_source = (
                    "OS keychain via sidecar secret store (keyring)"
                    if where == "os" else
                    "sidecar secret store 0600-file fallback "
                    "(no OS keychain backend available — not "
                    "DPAPI/keychain protected)")
        self._master_key = key
        self._check_verifier(data, key)
        return key

    def _check_verifier(self, data: dict, key: bytes) -> None:
        verifier = (data.get("master") or {}).get("verifier_enc")
        if verifier:
            try:
                plain = self._decrypt(key, verifier, b"verifier")
            except VaultError:
                raise VaultError(
                    "The master key does not match this vault (wrong "
                    "key, or the vault file was changed).")
            if plain != _VERIFIER_PLAINTEXT.decode():
                raise VaultError("The master key does not match this vault.")

    def _key(self, data: dict) -> bytes:
        if self._mode == "passphrase":
            if self._master_key is None:
                raise VaultLockedError(
                    "The vault is locked. Unlock it with its "
                    "passphrase first (first unlock sets it).")
            return self._master_key
        return self._external_key(data)

    def _ensure_verifier(self, data: dict, key: bytes) -> None:
        master = data.setdefault("master", {"mode": self._mode})
        master["mode"] = self._mode
        if not master.get("verifier_enc"):
            master["verifier_enc"] = self._encrypt(
                key, _VERIFIER_PLAINTEXT.decode(), b"verifier")

    # ------------------------------------------------------------ field crypto
    @staticmethod
    def _aad(entry_id: str, field: str) -> bytes:
        return _AAD_PREFIX + b":" + entry_id.encode() + b":" \
            + field.encode()

    def _encrypt(self, key: bytes, plaintext: str, aad: bytes) -> dict:
        iv = secrets.token_bytes(12)
        ciphertext, tag = aes_gcm_encrypt(
            key, iv, str(plaintext).encode("utf-8"), aad)
        return {"alg": "aes-256-gcm", "iv": _b64(iv), "tag": _b64(tag),
                "data": _b64(ciphertext)}

    def _decrypt(self, key: bytes, enc: dict, aad: bytes) -> str:
        try:
            plain = aes_gcm_decrypt(key, _unb64(enc["iv"]),
                                    _unb64(enc["data"]),
                                    _unb64(enc["tag"]), aad)
        except (MultiAgentError, KeyError, TypeError, ValueError):
            raise VaultError(
                "A vault entry could not be decrypted (wrong key, or "
                "the vault file was changed).")
        return plain.decode("utf-8")

    def _encrypt_entry_fields(self, key, entry_id, username, password,
                              notes) -> dict:
        return {
            "username_enc": self._encrypt(
                key, username, self._aad(entry_id, "username")),
            "password_enc": self._encrypt(
                key, password, self._aad(entry_id, "password")),
            "notes_enc": self._encrypt(
                key, notes, self._aad(entry_id, "notes")),
        }

    def _decrypt_entry(self, key, entry) -> dict:
        return {
            "username": self._decrypt(
                key, entry["username_enc"],
                self._aad(entry["id"], "username")),
            "password": self._decrypt(
                key, entry["password_enc"],
                self._aad(entry["id"], "password")),
            "notes": self._decrypt(
                key, entry["notes_enc"],
                self._aad(entry["id"], "notes")),
        }

    # ------------------------------------------------------------ status
    def status(self) -> dict:
        with self._lock:
            data = self._load()
            master = data.get("master") or {}
            if self._mode == "passphrase":
                source = ("passphrase-derived (scrypt); key held in "
                          "memory only after unlock")
                locked = self._master_key is None
            else:
                source = self._master_source or (
                    "custom master_key_provider"
                    if self._mode == "provider" else
                    "sidecar secret store (OS keychain via keyring if "
                    "a backend is available, else 0600-file fallback)")
                locked = False
            reauth = self._reauth_active()
            return {
                "exists": self.store_path.exists(),
                "configured": bool(
                    master.get("salt") or master.get("admin_verifier")),
                "count": len(data["entries"]),
                "entry_count": len(data["entries"]),
                "master_key_mode": self._mode,
                "master_key_source": source,
                # "locked" is the reveal lock (no live re-auth
                # session, or passphrase master key not loaded);
                # "master_locked" is the encryption-key state alone.
                "locked": locked or not reauth,
                "unlocked": not locked and reauth,
                "master_locked": locked,
                "passphrase_set": bool(
                    master.get("salt") or master.get("admin_verifier")),
                "reauth_active": reauth,
                "reauth_method": (
                    "passphrase" if self._mode == "passphrase"
                    or master.get("admin_verifier") else
                    "admin session only (no admin passphrase set — "
                    "set one with set_admin_passphrase)"),
                "encryption": "AES-256-GCM (pure-Python, NIST-vector "
                              "verified; not constant-time)",
                "store_path": str(self.store_path),
            }

    # ------------------------------------------------------------ unlock / re-auth
    def _reauth_active(self) -> bool:
        now = time.monotonic()
        self._sessions = {h: exp for h, exp in self._sessions.items()
                          if exp > now}
        return bool(self._sessions)

    def _verify_passphrase(self, data: dict, passphrase: str) -> bytes:
        """Verify a passphrase; return the master key (passphrase mode)
        or the external key. Raises VaultAuthError on mismatch."""
        master = data.get("master") or {}
        if self._mode == "passphrase":
            if not master.get("salt"):
                raise VaultAuthError(
                    "No vault passphrase is set yet; unlock() with a "
                    "new passphrase sets it.")
            key = _scrypt(passphrase, _unb64(master["salt"]))
            try:
                self._check_verifier(data, key)
            except VaultError:
                raise VaultAuthError("Wrong vault passphrase.")
            return key
        verifier = master.get("admin_verifier")
        if not verifier:
            raise VaultAuthError(
                "No admin passphrase is set for this vault; set one "
                "with set_admin_passphrase, or unlock() from the "
                "admin UI without a passphrase.")
        candidate = _scrypt(passphrase, _unb64(verifier["salt"]))
        if not hmac.compare_digest(candidate, _unb64(verifier["hash"])):
            raise VaultAuthError("Wrong admin passphrase.")
        return self._external_key(data)

    def unlock(self, passphrase: str | None = None,
               ttl_seconds: int = 300) -> dict:
        """Start an admin re-auth session; returns its reauth_token.

        Passphrase mode: first unlock (with a passphrase of 10+
        characters) creates the vault key; later unlocks must match.
        Keychain/provider mode: passphrase is checked against the
        admin verifier if one is set, otherwise the session is issued
        on the (trusted, admin-only) caller's say-so.
        """
        if not 10 <= int(ttl_seconds) <= 3600:
            raise VaultError("Unlock TTL must be 10–3600 seconds.")
        with self._lock:
            data = self._load()
            master = data.setdefault("master", {"mode": self._mode})
            try:
                if self._mode == "passphrase":
                    if not passphrase:
                        raise VaultAuthError(
                            "This vault needs its passphrase to unlock.")
                    if not master.get("salt"):
                        if len(passphrase) < 10:
                            raise VaultAuthError(
                                "Choose a vault passphrase of at least "
                                "10 characters.")
                        master["salt"] = _b64(secrets.token_bytes(16))
                        master["kdf"] = {"name": "scrypt", **_SCRYPT}
                        key = _scrypt(passphrase, _unb64(master["salt"]))
                        self._master_key = key
                        self._ensure_verifier(data, key)
                        self._save(data)
                    else:
                        self._master_key = self._verify_passphrase(
                            data, passphrase)
                elif passphrase is not None or master.get("admin_verifier"):
                    if not passphrase:
                        raise VaultAuthError(
                            "Enter the admin passphrase to unlock.")
                    if not master.get("admin_verifier"):
                        # First use: this passphrase becomes the admin
                        # passphrase (master key stays in the secret
                        # store). Admin-UI-only call, like first
                        # unlock in passphrase mode.
                        self.set_admin_passphrase(passphrase)
                    else:
                        self._verify_passphrase(data, passphrase)
                else:
                    self._external_key(data)  # surface key problems now
            except VaultError:
                self._audit("unlock", result="denied")
                raise
            token = secrets.token_urlsafe(32)
            digest = hashlib.sha256(token.encode()).hexdigest()
            self._sessions[digest] = time.monotonic() + int(ttl_seconds)
            self._audit("unlock")
            return {"unlocked": True, "reauth_token": token,
                    "ttl_seconds": int(ttl_seconds),
                    "master_key_mode": self._mode}

    def lock(self) -> dict:
        with self._lock:
            self._sessions.clear()
            self._handles.clear()
            if self._mode == "passphrase":
                self._master_key = None
            self._audit("lock")
            return {"locked": True}

    def set_admin_passphrase(self, passphrase: str,
                             current: str | None = None) -> dict:
        """Set/change the admin passphrase (external-key modes), or
        initialise/change the vault passphrase (passphrase mode)."""
        if len(str(passphrase or "")) < 10:
            raise VaultError(
                "Choose a passphrase of at least 10 characters.")
        with self._lock:
            if self._mode == "passphrase":
                data = self._load()
                if not (data.get("master") or {}).get("salt"):
                    self.unlock(passphrase)
                    return {"passphrase_set": True,
                            "master_key_mode": self._mode}
                return self.change_passphrase(current or "", passphrase)
            data = self._load()
            master = data.setdefault("master", {"mode": self._mode})
            if master.get("admin_verifier"):
                self._verify_passphrase(data, current or "")
            salt = secrets.token_bytes(16)
            master["admin_verifier"] = {
                "kdf": {"name": "scrypt", **_SCRYPT},
                "salt": _b64(salt), "hash": _b64(_scrypt(passphrase, salt))}
            self._ensure_verifier(data, self._external_key(data))
            self._save(data)
            self._audit("set_admin_passphrase")
            return {"passphrase_set": True, "master_key_mode": self._mode}

    def change_passphrase(self, old: str, new: str) -> dict:
        if len(str(new or "")) < 10:
            raise VaultError(
                "Choose a passphrase of at least 10 characters.")
        with self._lock:
            if self._mode != "passphrase":
                return self.set_admin_passphrase(new, current=old)
            data = self._load()
            old_key = self._verify_passphrase(data, old)
            plain = [(e, self._decrypt_entry(old_key, e))
                     for e in data["entries"]]
            salt = secrets.token_bytes(16)
            new_key = _scrypt(new, salt)
            for entry, fields in plain:
                entry.update(self._encrypt_entry_fields(
                    new_key, entry["id"], fields["username"],
                    fields["password"], fields["notes"]))
            master = data["master"]
            master["salt"] = _b64(salt)
            master["verifier_enc"] = self._encrypt(
                new_key, _VERIFIER_PLAINTEXT.decode(), b"verifier")
            self._master_key = new_key
            self._sessions.clear()
            self._save(data)
            self._audit("change_passphrase")
            return {"passphrase_changed": True,
                    "entries_reencrypted": len(plain)}

    # ------------------------------------------------------------ CRUD
    @staticmethod
    def _validate(permission, kind):
        if permission not in PERMISSIONS:
            raise VaultError(
                "Permission must be 'allow', 'ask' or 'never'.")
        if kind not in KINDS:
            raise VaultError("Kind must be 'password' or 'api_key'.")

    def _masked(self, key, entry) -> dict:
        fields = self._decrypt_entry(key, entry)
        out = {
            "id": entry["id"], "site": entry["site"],
            "domain": entry["domain"],
            "username_masked": mask_username(fields["username"]),
            "permission": entry["permission"], "expiry": entry["expiry"],
            "expired": _is_expired(entry["expiry"]),
            "kind": entry["kind"], "provider": entry["provider"],
            "created": entry["created"], "updated": entry["updated"],
            "created_at": entry["created"],
            "updated_at": entry["updated"],
            "expires_at": entry["expiry"],
            "last_used": entry["last_used"],
        }
        if entry["kind"] == "api_key":
            out["api_key_last4"] = mask_secret_last4(fields["password"])
            out["last4"] = fields["password"][-4:]
        return out

    def _find(self, data, entry_id) -> dict:
        for entry in data["entries"]:
            if entry["id"] == entry_id:
                return entry
        raise VaultNotFoundError("No vault entry with that id.")

    def create(self, site=None, domain=None, username="", password="",
               notes="", permission="ask", expiry=None, kind="password",
               provider="", expires_at=None) -> dict:
        """Add an entry; returns the masked view (never the secret)."""
        self._validate(permission, kind)
        if expiry is None:
            expiry = expires_at
        if not domain and not site and provider:
            # API-key entries may name only a provider; derive a
            # stable pseudo-domain so agent_request can match it.
            domain = re.sub(r"[^a-z0-9]+", "-",
                            str(provider).strip().lower()).strip("-")
            site = str(provider)
        domain = normalize_domain(domain or site)
        site = str(site or domain).strip()[:200] or domain
        username, password = str(username or ""), str(password or "")
        if not username.strip():
            raise VaultError("A username is required.")
        if not password:
            raise VaultError(
                "A password / API key is required (or generate one).")
        with self._lock:
            data = self._load()
            key = self._key(data)
            self._ensure_verifier(data, key)
            now = _now_iso()
            entry_id = uuid.uuid4().hex
            entry = {
                "id": entry_id, "site": site, "domain": domain,
                **self._encrypt_entry_fields(
                    key, entry_id, username, password, str(notes or "")),
                "permission": permission, "expiry": _parse_expiry(expiry),
                "kind": kind, "provider": str(provider or "")[:100],
                "created": now, "updated": now, "last_used": None,
            }
            data["entries"].append(entry)
            self._save(data)
            self._audit("create", entry)
            return self._masked(key, entry)

    add = create

    def list_entries(self, query=None, kind=None) -> list[dict]:
        """Masked entries only: masked username, API-key last4."""
        with self._lock:
            data = self._load()
            key = self._key(data)
            out = [self._masked(key, e) for e in data["entries"]
                   if kind is None or e["kind"] == kind]
            if query:
                needle = str(query).lower()
                out = [e for e in out if needle in e["site"].lower()
                       or needle in e["domain"]
                       or needle in e["provider"].lower()]
            return sorted(out, key=lambda e: (e["site"].lower(),
                                              e["domain"]))

    list = list_entries

    def get(self, entry_id) -> dict:
        with self._lock:
            data = self._load()
            return self._masked(self._key(data),
                                self._find(data, entry_id))

    def update(self, entry_id, **changes) -> dict:
        allowed = {"site", "domain", "username", "password", "notes",
                   "permission", "expiry", "expires_at", "kind",
                   "provider"}
        unknown = set(changes) - allowed
        if unknown:
            raise VaultError(
                f"Unknown vault fields: {', '.join(sorted(unknown))}")
        with self._lock:
            data = self._load()
            key = self._key(data)
            entry = self._find(data, entry_id)
            fields = self._decrypt_entry(key, entry)
            for name in ("username", "password"):
                # Blank means "keep the saved one" (edit-form rule).
                if changes.get(name):
                    fields[name] = str(changes[name])
            if "notes" in changes:
                fields["notes"] = str(changes["notes"] or "")
            if not fields["username"].strip() or not fields["password"]:
                raise VaultError("Username and password cannot be empty.")
            if "domain" in changes:
                entry["domain"] = normalize_domain(changes["domain"])
            if "site" in changes:
                entry["site"] = str(changes["site"] or "").strip()[:200] \
                    or entry["domain"]
            if "permission" in changes:
                entry["permission"] = changes["permission"]
            if "kind" in changes:
                entry["kind"] = changes["kind"]
            self._validate(entry["permission"], entry["kind"])
            if "expiry" in changes or "expires_at" in changes:
                entry["expiry"] = _parse_expiry(
                    changes.get("expiry", changes.get("expires_at")))
            if "provider" in changes:
                entry["provider"] = str(changes["provider"] or "")[:100]
            entry.update(self._encrypt_entry_fields(
                key, entry["id"], fields["username"], fields["password"],
                fields["notes"]))
            entry["updated"] = _now_iso()
            self._save(data)
            self._audit("update", entry)
            return self._masked(key, entry)

    def delete(self, entry_id) -> dict:
        with self._lock:
            data = self._load()
            self._key(data)  # locked vault: no mutation either
            entry = self._find(data, entry_id)
            data["entries"] = [e for e in data["entries"]
                               if e["id"] != entry_id]
            self._save(data)
            self._audit("delete", entry)
            return {"deleted": True, "id": entry_id}

    remove = delete

    def generate_password(self, length: int = 20, symbols: bool = True,
                          exclude_ambiguous: bool = False) -> str:
        return generate_password(length, symbols, exclude_ambiguous)

    # ------------------------------------------------------------ reveal
    def reveal(self, entry_id, reauth_token=None, passphrase=None) -> dict:
        """Plaintext for the admin UI. Requires an unexpired unlock()
        session token, or the correct passphrase directly."""
        with self._lock:
            data = self._load()
            entry = self._find(data, entry_id)
            try:
                if passphrase is not None:
                    key = self._verify_passphrase(data, passphrase)
                    if self._mode == "passphrase":
                        self._master_key = key
                elif reauth_token:
                    digest = hashlib.sha256(
                        str(reauth_token).encode()).hexdigest()
                    expiry = self._sessions.get(digest)
                    if not expiry or expiry <= time.monotonic():
                        self._sessions.pop(digest, None)
                        raise VaultAuthError(
                            "Re-authentication expired. Unlock again "
                            "to reveal credentials.")
                    key = self._key(data)
                elif self._reauth_active():
                    key = self._key(data)
                else:
                    raise VaultAuthError(
                        "Reveal needs admin re-authentication: call "
                        "unlock() first (then reveal within its TTL, "
                        "with or without the reauth_token), or pass "
                        "the passphrase.")
            except VaultError:
                self._audit("reveal", entry, result="denied")
                raise
            fields = self._decrypt_entry(key, entry)
            entry["last_used"] = _now_iso()
            self._save(data)
            self._audit("reveal", entry)
            out = {"id": entry["id"], "site": entry["site"],
                   "domain": entry["domain"],
                   "username": fields["username"],
                   "password": fields["password"],
                   "notes": fields["notes"],
                   "permission": entry["permission"],
                   "expiry": entry["expiry"],
                   "expired": _is_expired(entry["expiry"]),
                   "kind": entry["kind"], "provider": entry["provider"]}
            if entry["kind"] == "api_key":
                out["api_key"] = fields["password"]
            return out

    # ------------------------------------------------------------ agent gate
    def agent_request(self, domain, kind=None) -> dict:
        """Permission gate for agents. Returns a handle only — never a
        password. 'never' / expired / unknown domains are denied."""
        host = normalize_domain(domain)
        with self._lock:
            data = self._load()
            key = self._key(data)
            matches = []
            for entry in data["entries"]:
                if kind is not None and entry["kind"] != kind:
                    continue
                stored = entry["domain"]
                if host == stored:
                    specificity = 2
                elif host.endswith("." + stored):
                    specificity = 1
                else:
                    continue
                matches.append((specificity, entry))
            usable = [(s, e) for s, e in matches
                      if not _is_expired(e["expiry"])
                      and e["permission"] != "never"]
            if not usable:
                if matches and all(_is_expired(e["expiry"])
                                   for _, e in matches):
                    reason = "the saved credential for this site expired"
                elif matches:
                    reason = ("the user set this credential to 'never' "
                              "for agents")
                else:
                    reason = "no credential is saved for this site"
                self._audit("agent_request", result="denied",
                            detail=f"{host}: {reason}")
                raise VaultPermissionError(
                    f"Agent access denied for {host}: {reason}.")
            rank = {"allow": 0, "ask": 1}
            usable.sort(key=lambda item: (-item[0],
                                          rank[item[1]["permission"]]))
            entry = usable[0][1]
            fields = self._decrypt_entry(key, entry)
            handle_id = secrets.token_urlsafe(24)
            self._handles[handle_id] = {
                "entry_id": entry["id"],
                "requires_approval": entry["permission"] == "ask",
                "expires": time.monotonic() + _HANDLE_TTL_SECONDS,
            }
            self._audit("agent_request", entry)
            return {"handle_id": handle_id, "site": entry["site"],
                    "domain": entry["domain"],
                    "username_masked": mask_username(fields["username"]),
                    "requires_approval": entry["permission"] == "ask"}

    def agent_fill(self, handle_id, approved: bool = False) -> dict:
        """Single-use fill for the sidecar caller ONLY (type it into
        the form; never return it to the model — see module docstring)."""
        with self._lock:
            handle = self._handles.pop(str(handle_id or ""), None)
            if not handle or handle["expires"] <= time.monotonic():
                self._audit("agent_fill", result="denied",
                            detail="unknown or expired handle")
                raise VaultPermissionError(
                    "That credential handle is unknown or expired; "
                    "request access again.")
            data = self._load()
            entry = self._find(data, handle["entry_id"])
            if handle["requires_approval"] and not approved:
                self._audit("agent_fill", entry, result="denied",
                            detail="approval required")
                raise VaultPermissionError(
                    "This credential is set to 'ask': the user must "
                    "approve before an agent can use it.")
            if entry["permission"] == "never" \
                    or _is_expired(entry["expiry"]):
                self._audit("agent_fill", entry, result="denied",
                            detail="permission changed or expired")
                raise VaultPermissionError(
                    "Agent access to this credential is no longer "
                    "allowed.")
            fields = self._decrypt_entry(self._key(data), entry)
            entry["last_used"] = _now_iso()
            self._save(data)
            self._audit("agent_fill", entry)
            out = {"site": entry["site"], "domain": entry["domain"],
                   "username": fields["username"],
                   "password": fields["password"], "kind": entry["kind"]}
            if entry["kind"] == "api_key":
                out["api_key"] = fields["password"]
            return out

    # ------------------------------------------------------------ CSV import
    def import_csv(self, csv_text: str, permission: str = "ask") -> dict:
        """Import a Chrome or Bitwarden password CSV export.

        Duplicates (same domain + username, in the vault or earlier in
        the file) are skipped, never overwritten. The report and audit
        contain counts/sites only — no usernames or passwords.
        """
        self._validate(permission, "password")
        if isinstance(csv_text, (bytes, bytearray)):
            csv_text = bytes(csv_text).decode("utf-8-sig", "replace")
        reader = csv.DictReader(io.StringIO(str(csv_text or "")))
        if not reader.fieldnames:
            raise VaultError("That CSV file is empty.")
        headers = {str(h or "").strip().lower().lstrip("\ufeff"): h
                   for h in reader.fieldnames}

        def pick(row, *names):
            for name in names:
                if name in headers:
                    value = row.get(headers[name])
                    if value not in (None, ""):
                        return str(value).strip()
            return ""

        if "login_password" in headers or "login_uri" in headers:
            source = "bitwarden"
        elif "url" in headers and "password" in headers:
            source = "chrome"
        elif "password" in headers:
            source = "generic"
        else:
            raise VaultError(
                "Unrecognised CSV: expected a Chrome export "
                "(name,url,username,password) or a Bitwarden export "
                "(login_uri,login_username,login_password).")
        with self._lock:
            data = self._load()
            key = self._key(data)
            self._ensure_verifier(data, key)
            seen = set()
            for entry in data["entries"]:
                username = self._decrypt_entry(key, entry)["username"]
                seen.add((entry["domain"], username.strip().lower()))
            imported = duplicates = skipped = 0
            errors = []
            for line, row in enumerate(reader, start=2):
                if source == "bitwarden":
                    row_type = pick(row, "type").lower()
                    if row_type and row_type != "login":
                        skipped += 1
                        continue
                    site = pick(row, "name")
                    url = pick(row, "login_uri", "uri", "url")
                    username = pick(row, "login_username", "username")
                    password = pick(row, "login_password", "password")
                    notes = pick(row, "notes", "note")
                else:
                    site = pick(row, "name", "site", "title")
                    url = pick(row, "url", "domain", "website", "uri")
                    username = pick(row, "username", "login", "email")
                    password = pick(row, "password")
                    notes = pick(row, "note", "notes")
                if not url or not username or not password:
                    skipped += 1
                    continue
                try:
                    domain = normalize_domain(url)
                except VaultError:
                    skipped += 1
                    errors.append({
                        "row": line, "reason": "unrecognised site URL",
                        "message": f"Row {line}: unrecognised site URL"})
                    continue
                marker = (domain, username.strip().lower())
                if marker in seen:
                    duplicates += 1
                    continue
                seen.add(marker)
                now = _now_iso()
                entry = {
                    "id": uuid.uuid4().hex, "site": site or domain,
                    "domain": domain,
                    "permission": permission, "expiry": None,
                    "kind": "password", "provider": "",
                    "created": now, "updated": now, "last_used": None,
                }
                entry.update(self._encrypt_entry_fields(
                    key, entry["id"], username, password, notes))
                # Keep stored field order identical to create().
                data["entries"].append({
                    k: entry[k] for k in (
                        "id", "site", "domain", "username_enc",
                        "password_enc", "notes_enc", "permission",
                        "expiry", "kind", "provider", "created",
                        "updated", "last_used")})
                imported += 1
            self._save(data)
            self._audit("import_csv",
                        detail=f"{source}: imported={imported} "
                               f"duplicates={duplicates} "
                               f"skipped={skipped}")
            return {"source": source, "imported": imported,
                    "duplicates": duplicates, "skipped": skipped,
                    "errors": errors}

    def import_csv_file(self, path, permission: str = "ask") -> dict:
        return self.import_csv(
            Path(path).read_text(encoding="utf-8-sig", errors="replace"),
            permission=permission)

    # ------------------------------------------------------------ backup
    def export_backup(self, password: str) -> dict:
        """Password-encrypted backup envelope (scrypt + AES-256-GCM).

        The plaintext inside contains the decrypted credentials, so
        the backup password is the only protection — choose a strong
        one and store the file somewhere safe.
        """
        if len(str(password or "")) < 10:
            raise VaultError(
                "Choose a backup password of at least 10 characters.")
        with self._lock:
            data = self._load()
            key = self._key(data)
            entries = []
            for entry in data["entries"]:
                fields = self._decrypt_entry(key, entry)
                entries.append({
                    "id": entry["id"], "site": entry["site"],
                    "domain": entry["domain"],
                    "username": fields["username"],
                    "password": fields["password"],
                    "notes": fields["notes"],
                    "permission": entry["permission"],
                    "expiry": entry["expiry"], "kind": entry["kind"],
                    "provider": entry["provider"],
                    "created": entry["created"],
                    "updated": entry["updated"],
                    "last_used": entry["last_used"]})
            plaintext = json.dumps(
                {"format": "localbotz-vault-backup", "version": 1,
                 "exported": _now_iso(), "entries": entries}).encode()
            salt, iv = secrets.token_bytes(16), secrets.token_bytes(12)
            ciphertext, tag = aes_gcm_encrypt(
                _scrypt(password, salt), iv, plaintext,
                b"localbotz-vault-backup-v1")
            self._audit("export_backup",
                        detail=f"entries={len(entries)}")
            return {"format": "localbotz-vault-backup", "version": 1,
                    "kdf": {"name": "scrypt", **_SCRYPT},
                    "salt": _b64(salt), "iv": _b64(iv), "tag": _b64(tag),
                    "data": _b64(ciphertext),
                    "entry_count": len(entries),
                    "exported": _now_iso()}

    def import_backup(self, envelope, password: str,
                      mode: str = "merge") -> dict:
        """Restore an export_backup envelope. 'merge' skips duplicates
        (same domain + username); 'replace' clears the vault first."""
        if mode not in ("merge", "replace"):
            raise VaultError("Import mode must be 'merge' or 'replace'.")
        if isinstance(envelope, (str, bytes, bytearray)):
            try:
                envelope = json.loads(envelope)
            except ValueError:
                raise VaultError("That backup file is not valid JSON.")
        if not isinstance(envelope, dict) \
                or envelope.get("format") != "localbotz-vault-backup":
            raise VaultError("That file is not a LocalBotz vault backup.")
        try:
            plaintext = aes_gcm_decrypt(
                _scrypt(str(password or ""), _unb64(envelope["salt"])),
                _unb64(envelope["iv"]), _unb64(envelope["data"]),
                _unb64(envelope["tag"]), b"localbotz-vault-backup-v1")
            payload = json.loads(plaintext.decode("utf-8"))
            incoming = payload["entries"]
        except (MultiAgentError, KeyError, TypeError, ValueError):
            self._audit("import_backup", result="denied",
                        detail="wrong password or damaged backup")
            raise VaultAuthError(
                "Wrong backup password, or this backup file is "
                "damaged or was changed.")
        with self._lock:
            data = self._load()
            key = self._key(data)
            self._ensure_verifier(data, key)
            if mode == "replace":
                data["entries"] = []
            seen = {(e["domain"],
                     self._decrypt_entry(key, e)["username"]
                     .strip().lower()) for e in data["entries"]}
            existing_ids = {e["id"] for e in data["entries"]}
            imported = duplicates = skipped = 0
            for item in incoming:
                try:
                    domain = normalize_domain(
                        item.get("domain") or item.get("site"))
                    username = str(item["username"])
                    password_value = str(item["password"])
                    permission = item.get("permission", "ask")
                    kind = item.get("kind", "password")
                    self._validate(permission, kind)
                    if not username.strip() or not password_value:
                        raise VaultError("empty credential")
                except (VaultError, KeyError, TypeError):
                    skipped += 1
                    continue
                marker = (domain, username.strip().lower())
                if marker in seen:
                    duplicates += 1
                    continue
                seen.add(marker)
                entry_id = str(item.get("id") or uuid.uuid4().hex)
                if entry_id in existing_ids:
                    entry_id = uuid.uuid4().hex
                existing_ids.add(entry_id)
                now = _now_iso()
                entry = {
                    "id": entry_id,
                    "site": str(item.get("site") or domain)[:200],
                    "domain": domain, "permission": permission,
                    "expiry": _parse_expiry(item.get("expiry")),
                    "kind": kind,
                    "provider": str(item.get("provider") or "")[:100],
                    "created": item.get("created") or now,
                    "updated": item.get("updated") or now,
                    "last_used": item.get("last_used"),
                }
                entry.update(self._encrypt_entry_fields(
                    key, entry_id, username, password_value,
                    str(item.get("notes") or "")))
                data["entries"].append({
                    k: entry[k] for k in (
                        "id", "site", "domain", "username_enc",
                        "password_enc", "notes_enc", "permission",
                        "expiry", "kind", "provider", "created",
                        "updated", "last_used")})
                imported += 1
            self._save(data)
            self._audit("import_backup",
                        detail=f"mode={mode} imported={imported} "
                               f"duplicates={duplicates} "
                               f"skipped={skipped}")
            return {"mode": mode, "imported": imported,
                    "duplicates": duplicates, "skipped": skipped}
