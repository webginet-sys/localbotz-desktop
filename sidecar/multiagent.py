"""LocalBotz multi-agent backend — Webginet Team original.

Team runs (parallel / review / relay / commander), broadcast, transcripts,
a notebook, a node canvas, encrypted backup export/import, and an
emergency-stop safety switch. The parent sidecar wires HTTP routes to
``MultiAgentStore``; this module owns no routes and no frontend.

Models come only from official provider APIs (through Creator Hub via
``hub_client.chat_once``) or local models (LocalBotz Engine, model names
starting ``engine:``). There is deliberately no consumer-login pooling,
no cookie/session reuse, no proxy pool, no quota scraping and no limit
bypass anywhere in this module.

Storage (all under ``<data_dir>/multiagent/``, atomic JSON writes):
transcripts.json (cap 200), notebook.json, workflows.json, safety.json.

Backup encryption is stdlib-only: scrypt KDF + a pure-Python AES-256-GCM
implementation below (the sidecar ships no ``cryptography`` library).
It is verified against the NIST GCM test vector in the tests.

@mention routing: if the prompt mentions agents by ``@Name``, only those
agents respond in parallel and broadcast mode (the routing is noted in
the transcript). Review / relay / commander always use the full team in
the order given — mentions do not restrict those modes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HIGH_RISK_TOOLS = {"run_shell", "write_file", "delete_file"}
SAFE_READ_TOOLS = {"read_file", "list_dir", "search_files"}
NODE_TYPES = {"prompt", "model", "tool", "video", "note", "output"}
TEAM_MODES = {"parallel", "review", "relay", "commander"}
MAX_TRANSCRIPTS = 200
MAX_NODES = 50
MAX_PROMPT_CHARS = 20000
_BACKUP_AAD_PREFIX = b"localbotz-backup-v1"
_SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|secret|password|passwd|cookie|credential|"
    r"private[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"^token$|_token$|authorization)", re.IGNORECASE)


class MultiAgentError(ValueError):
    """Plain-words multi-agent failure for the user."""


def tool_risk(tool: str) -> str:
    """'high' for tools that change the machine, else 'low'."""
    return "high" if str(tool or "").strip() in HIGH_RISK_TOOLS else "low"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scrub_secrets(value):
    """Recursively drop secret-looking keys (api_key/secret/token/...).

    ``max_tokens``-style settings survive: only a trailing ``_token``
    (or a bare ``token``) counts, not ``_tokens``.
    """
    if isinstance(value, dict):
        return {k: _scrub_secrets(v) for k, v in value.items()
                if not _SECRET_KEY_RE.search(str(k))}
    if isinstance(value, list):
        return [_scrub_secrets(v) for v in value]
    return value


# ------------------------------------------------------------ AES-256-GCM
# Pure-Python AES (encrypt direction only — GCM needs nothing else)
# with T-tables, plus GHASH. Correctness is pinned by the NIST vector
# test; do not "optimise" without re-running it.

def _gf_mul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _make_sbox() -> list[int]:
    def rotl(x, n):
        return ((x << n) | (x >> (8 - n))) & 0xFF

    sbox = []
    for a in range(256):
        inv = 0
        if a:
            inv = 1
            base, exp = a, 254
            while exp:
                if exp & 1:
                    inv = _gf_mul(inv, base)
                base = _gf_mul(base, base)
                exp >>= 1
        sbox.append(inv ^ rotl(inv, 1) ^ rotl(inv, 2) ^ rotl(inv, 3)
                    ^ rotl(inv, 4) ^ 0x63)
    return sbox


_SBOX = _make_sbox()


def _word(b0, b1, b2, b3):
    return (b0 << 24) | (b1 << 16) | (b2 << 8) | b3


def _make_t_tables():
    te = [[0] * 256 for _ in range(4)]
    for x in range(256):
        s = _SBOX[x]
        s2 = _gf_mul(s, 2)
        s3 = s2 ^ s
        te[0][x] = _word(s2, s, s, s3)
        te[1][x] = _word(s3, s2, s, s)
        te[2][x] = _word(s, s3, s2, s)
        te[3][x] = _word(s, s, s3, s2)
    return te


_TE = _make_t_tables()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40]


def _expand_key(key: bytes) -> list[int]:
    """AES-256 key schedule -> 60 words (15 round keys x 4)."""
    if len(key) != 32:
        raise MultiAgentError("Backup encryption needs a 256-bit key.")
    w = [int.from_bytes(key[i:i + 4], "big") for i in range(0, 32, 4)]
    for i in range(8, 60):
        temp = w[i - 1]
        if i % 8 == 0:
            temp = (_word(_SBOX[(temp >> 16) & 0xFF], _SBOX[(temp >> 8) & 0xFF],
                          _SBOX[temp & 0xFF], _SBOX[(temp >> 24) & 0xFF])
                    ^ (_RCON[i // 8 - 1] << 24))
        elif i % 8 == 4:
            temp = _word(_SBOX[(temp >> 24) & 0xFF], _SBOX[(temp >> 16) & 0xFF],
                         _SBOX[(temp >> 8) & 0xFF], _SBOX[temp & 0xFF])
        w.append(w[i - 8] ^ temp)
    return w


def _aes_encrypt_block(round_keys: list[int], block: bytes) -> bytes:
    w = [int.from_bytes(block[i:i + 4], "big") ^ round_keys[i // 4]
         for i in range(0, 16, 4)]
    te0, te1, te2, te3 = _TE
    for rnd in range(1, 14):
        rk = round_keys[rnd * 4:(rnd + 1) * 4]
        w = [te0[(w[c] >> 24) & 0xFF]
             ^ te1[(w[(c + 1) % 4] >> 16) & 0xFF]
             ^ te2[(w[(c + 2) % 4] >> 8) & 0xFF]
             ^ te3[w[(c + 3) % 4] & 0xFF] ^ rk[c] for c in range(4)]
    rk = round_keys[56:60]
    out = bytearray()
    for c in range(4):
        word = _word(_SBOX[(w[c] >> 24) & 0xFF],
                     _SBOX[(w[(c + 1) % 4] >> 16) & 0xFF],
                     _SBOX[(w[(c + 2) % 4] >> 8) & 0xFF],
                     _SBOX[w[(c + 3) % 4] & 0xFF]) ^ rk[c]
        out += word.to_bytes(4, "big")
    return bytes(out)


class _GHash:
    """GHASH with byte tables derived from the shift sequence of H."""

    def __init__(self, h: bytes):
        v = int.from_bytes(h, "big")
        seq = []
        for _ in range(128):
            seq.append(v)
            v = (v >> 1) ^ (0xE1000000000000000000000000000000 if v & 1 else 0)
        # table[pos][byte]: contribution of that byte (MSB-first bits).
        self._table = []
        for pos in range(16):
            row = [0] * 256
            for byte in range(1, 256):
                lsb = byte & (-byte)
                bit = lsb.bit_length() - 1          # 0 = least significant
                row[byte] = row[byte ^ lsb] ^ seq[pos * 8 + (7 - bit)]
            self._table.append(row)

    def mul(self, x: int) -> int:
        z = 0
        for pos in range(16):
            z ^= self._table[pos][(x >> (120 - 8 * pos)) & 0xFF]
        return z

    def hash(self, aad: bytes, ciphertext: bytes) -> bytes:
        y = 0
        for data in (aad, ciphertext):
            for i in range(0, len(data), 16):
                chunk = data[i:i + 16].ljust(16, b"\x00")
                y = self.mul(y ^ int.from_bytes(chunk, "big"))
        lengths = (len(aad) * 8).to_bytes(8, "big") \
            + (len(ciphertext) * 8).to_bytes(8, "big")
        y = self.mul(y ^ int.from_bytes(lengths, "big"))
        return y.to_bytes(16, "big")


def _gcm_crypt(round_keys, iv: bytes, data: bytes) -> bytes:
    """CTR-mode transform (same for encrypt and decrypt)."""
    if len(iv) != 12:
        raise MultiAgentError("Backup encryption needs a 12-byte IV.")
    out = bytearray()
    counter = 1
    for i in range(0, len(data), 16):
        counter = (counter + 1) & 0xFFFFFFFF if i else 2
        keystream = _aes_encrypt_block(
            round_keys, iv + counter.to_bytes(4, "big"))
        chunk = data[i:i + 16]
        out += bytes(a ^ b for a, b in zip(chunk, keystream))
    return bytes(out)


def aes_gcm_encrypt(key: bytes, iv: bytes, plaintext: bytes,
                    aad: bytes = b"") -> tuple[bytes, bytes]:
    """AES-256-GCM encrypt -> (ciphertext, 16-byte tag)."""
    rk = _expand_key(key)
    ciphertext = _gcm_crypt(rk, iv, plaintext)
    h = _aes_encrypt_block(rk, b"\x00" * 16)
    s = _GHash(h).hash(aad, ciphertext)
    tag_mask = _aes_encrypt_block(rk, iv + (1).to_bytes(4, "big"))
    tag = bytes(a ^ b for a, b in zip(s, tag_mask))
    return ciphertext, tag


def aes_gcm_decrypt(key: bytes, iv: bytes, ciphertext: bytes, tag: bytes,
                    aad: bytes = b"") -> bytes:
    """AES-256-GCM decrypt; raises MultiAgentError on tag mismatch."""
    rk = _expand_key(key)
    h = _aes_encrypt_block(rk, b"\x00" * 16)
    s = _GHash(h).hash(aad, ciphertext)
    tag_mask = _aes_encrypt_block(rk, iv + (1).to_bytes(4, "big"))
    expected = bytes(a ^ b for a, b in zip(s, tag_mask))
    if not hmac.compare_digest(expected, tag):
        raise MultiAgentError(
            "Wrong password, or this backup file is damaged or was changed.")
    return _gcm_crypt(rk, iv, ciphertext)


# --------------------------------------------------------------- markdown

def transcript_markdown(t: dict) -> str:
    """Render one transcript dict as shareable Markdown."""
    lines = [f"# LocalBotz team run — {t.get('mode', 'team')}",
             "",
             f"- When: {t.get('created_at', '')}",
             f"- Agents: {', '.join(a.get('name', '') for a in t.get('agents') or [])}",
             f"- Tokens: {(t.get('totals') or {}).get('tokens', 0)}",
             f"- Cost: ${(t.get('totals') or {}).get('cost_usd', 0):.4f} "
             "(known costs only; local models are free)",
             ""]
    if t.get("routing"):
        lines += [f"> {t['routing']}", ""]
    lines += ["## Prompt", "", str(t.get("prompt") or ""), ""]
    for m in t.get("messages") or []:
        head = f"## {m.get('agent', 'Agent')}"
        if m.get("kind"):
            head += f" ({m['kind']})"
        lines += [head, "",
                  f"_{m.get('role', '')} · {m.get('model', '')} · "
                  f"{m.get('provider') or ''} · {m.get('tokens', 0)} tokens"
                  + (f" · ${m['cost_usd']:.4f}" if m.get("cost_usd") is not None
                     else "") + "_", ""]
        if m.get("error"):
            lines += [f"**Error:** {m['error']}", ""]
        else:
            lines += [str(m.get("text") or ""), ""]
    return "\n".join(lines).rstrip() + "\n"


# ------------------------------------------------------------------ store

class MultiAgentStore:
    """Multi-agent features over one app data directory.

    ``chat_fn(agent, messages) -> {text, tokens, cost_usd, provider,
    model}`` and ``tool_fn(tool, args, input_text) -> str`` are injection
    points for tests and the parent; defaults use the sidecar (Engine for
    ``engine:`` models, Creator Hub otherwise; read-only tools only).
    ``config_provider()`` / ``config_applier(config)`` and
    ``vault_provider()`` hook backup export/import to app settings.
    """

    def __init__(self, data_dir: Path, sidecar=None, chat_fn=None,
                 tool_fn=None, config_provider=None, config_applier=None,
                 vault_provider=None, memory_provider=None,
                 skills_provider=None):
        # Tolerate MultiAgentStore(dir, chat_fn) positional use.
        if callable(sidecar) and chat_fn is None:
            chat_fn, sidecar = sidecar, None
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "multiagent"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self.tool_fn = tool_fn
        self.config_provider = config_provider
        self.config_applier = config_applier
        self.vault_provider = vault_provider
        # Agent Memory hook: callable returning a MemoryStore (or the
        # store itself). Recall + auto-capture + backup use it when
        # present; everything works without it.
        self.memory_provider = memory_provider
        self.skills_provider = skills_provider
        self._lock = threading.RLock()

    # -- storage helpers -------------------------------------------------
    def _read_json(self, name: str, default):
        path = self.root / name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write_json(self, name: str, value) -> None:
        self._atomic_write(self.root / name,
                           json.dumps(value, ensure_ascii=False, indent=1))

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    # -- safety ----------------------------------------------------------
    def safety_status(self) -> dict:
        data = self._read_json("safety.json", {})
        if not isinstance(data, dict):
            data = {}
        return {"stopped": bool(data.get("stopped")),
                "reason": str(data.get("reason") or ""),
                "ts": data.get("ts")}

    def emergency_stop(self, reason: str = "") -> dict:
        """Stop all team/broadcast/canvas runs until resumed."""
        status = {"stopped": True,
                  "reason": str(reason or "Emergency stop pressed.")[:300],
                  "ts": _now_iso()}
        with self._lock:
            self._write_json("safety.json", status)
        return status

    def resume_safety(self) -> dict:
        status = {"stopped": False, "reason": "", "ts": _now_iso()}
        with self._lock:
            self._write_json("safety.json", status)
        return status

    def _check_safety(self) -> None:
        status = self.safety_status()
        if status["stopped"]:
            raise MultiAgentError(
                "Emergency stop is on"
                + (f" ({status['reason']})" if status["reason"] else "")
                + ". Resume safety before running agents again.")

    # -- agents ----------------------------------------------------------
    def validate_agents(self, agents, min=2, max=6, **kw) -> list[dict]:
        """Normalise an agent list: unique names, role, model default."""
        min_count = int(kw.get("min_agents", min))
        max_count = int(kw.get("max_agents", max))
        if not isinstance(agents, list) or not agents:
            raise MultiAgentError("Add at least one agent to the team.")
        if len(agents) < min_count:
            raise MultiAgentError(
                f"This mode needs at least {min_count} agents.")
        if len(agents) > max_count:
            raise MultiAgentError(
                f"A team can have at most {max_count} agents.")
        seen: set[str] = set()
        cleaned = []
        for raw in agents:
            if not isinstance(raw, dict):
                raise MultiAgentError("Each agent needs a name, role and model.")
            name = str(raw.get("name") or "").strip()[:60]
            if not name:
                raise MultiAgentError("Every agent needs a name.")
            if name.lower() in seen:
                raise MultiAgentError(
                    f"Two agents share the name '{name}'. Names must be unique.")
            seen.add(name.lower())
            cleaned.append({
                "name": name,
                "role": str(raw.get("role") or "Assistant").strip()[:200]
                        or "Assistant",
                "model": str(raw.get("model") or "hub-fast").strip()[:200]
                         or "hub-fast",
                "use_memory": raw.get("use_memory") is not False,
                "skills": [str(x)[:64] for x in raw.get("skills") or []
                           if str(x).strip()][:8],
            })
        return cleaned

    @staticmethod
    def _mentioned(prompt: str, agents: list[dict]) -> list[dict]:
        low = prompt.lower()
        return [a for a in agents if ("@" + a["name"]).lower() in low]

    # -- chat plumbing ---------------------------------------------------
    def _default_chat(self, agent: dict, messages: list[dict]) -> dict:
        model = agent["model"]
        if model.startswith("engine:"):
            if self.sidecar is None:
                raise MultiAgentError(
                    "LocalBotz Engine is not connected in this run, so "
                    f"'{model}' cannot answer.")
            text, tokens = self.sidecar.engine().chat(messages)
            return {"text": text, "tokens": tokens, "cost_usd": 0.0,
                    "provider": "LocalBotz Engine", "model": model}
        if self.sidecar is None:
            raise MultiAgentError(
                "No model connection in this run. Open LocalBotz so "
                "Creator Hub or LocalBotz Engine can answer.")
        try:
            import hub_client
        except ImportError:  # package-style import fallback
            from . import hub_client  # type: ignore
        return hub_client.chat_once(self.sidecar, model, messages)

    def _memory(self):
        if self.memory_provider is None:
            return None
        try:
            return self.memory_provider() \
                if callable(self.memory_provider) \
                else self.memory_provider
        except Exception:
            return None

    def _chat(self, agent: dict, user_text: str, kind: str,
              system_extra: str = "") -> dict:
        """One agent turn; failures land in the entry, never crash a run."""
        system = (f"You are {agent['name']}, {agent['role']}, one member "
                  "of a LocalBotz agent team. Answer helpfully and "
                  "concisely." + (f" {system_extra}" if system_extra else ""))
        memories_used = []
        memory = self._memory()
        if memory is not None and agent.get("use_memory") is not False:
            try:
                recalled = memory.recall(
                    user_text,
                    scopes=["user", "team", f"agent:{agent['name']}"])
                if recalled.get("prompt_block"):
                    system += "\n\n" + recalled["prompt_block"]
                    memories_used = [{
                        "id": m["id"], "title": m["title"],
                        "kind": m["kind"], "scope": m["scope"],
                    } for m in recalled["memories"]]
            except Exception:
                memories_used = []  # recall must never break a run
        skills_used = []
        if self.skills_provider is not None and agent.get("skills"):
            try:
                manager = self.skills_provider() \
                    if callable(self.skills_provider) \
                    else self.skills_provider
                block = manager.skills_prompt(agent["skills"])
                if block:
                    system += "\n\n" + block
                    skills_used = list(agent["skills"])
            except Exception:
                skills_used = []  # skills must never break a run
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user_text}]
        entry = {"agent": agent["name"], "role": agent["role"],
                 "model": agent["model"], "kind": kind, "text": "",
                 "tokens": 0, "cost_usd": None, "provider": "",
                 "error": None, "ts": _now_iso(),
                 "memories_used": memories_used,
                 "skills_used": skills_used}
        try:
            fn = self.chat_fn or self._default_chat
            result = fn(agent, messages) or {}
            entry["text"] = str(result.get("text") or "")
            try:
                entry["tokens"] = int(result.get("tokens") or 0)
            except (TypeError, ValueError):
                entry["tokens"] = 0
            cost = result.get("cost_usd")
            try:
                entry["cost_usd"] = float(cost) if cost is not None else None
            except (TypeError, ValueError):
                entry["cost_usd"] = None
            entry["provider"] = str(result.get("provider") or "")
            if result.get("model"):
                entry["model"] = str(result["model"])
        except Exception as e:  # per-agent error, run continues
            entry["error"] = str(e) or e.__class__.__name__
        return entry

    def _run_concurrent(self, jobs: list) -> list[dict]:
        """jobs: list of callables returning entries; order preserved."""
        if len(jobs) == 1:
            return [jobs[0]()]
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            return list(pool.map(lambda fn: fn(), jobs))

    # -- team runs -------------------------------------------------------
    def run_team(self, mode: str, prompt: str, agents,
                 save: bool = True) -> dict:
        self._check_safety()
        mode = str(mode or "").strip().lower()
        if mode == "broadcast":
            return self.broadcast(prompt, agents, save=save)
        if mode not in TEAM_MODES:
            raise MultiAgentError(
                "Mode must be parallel, review, relay or commander.")
        prompt = str(prompt or "").strip()
        if not prompt:
            raise MultiAgentError("Write a prompt for the team first.")
        prompt = prompt[:MAX_PROMPT_CHARS]
        team = self.validate_agents(agents)
        routing = ""
        messages: list[dict] = []

        if mode == "parallel":
            mentioned = self._mentioned(prompt, team)
            participants = mentioned or team
            if mentioned:
                routing = ("@mention routing: only "
                           + ", ".join(a["name"] for a in participants)
                           + " responded.")
            messages = self._run_concurrent([
                (lambda a=a: self._chat(a, prompt, "answer"))
                for a in participants])

        elif mode == "review":
            lead, reviewers = team[0], team[1:]
            draft = self._chat(lead, prompt, "draft")
            messages.append(draft)
            if not draft["error"]:
                review_prompt = (
                    f"Original request:\n{prompt}\n\nDraft by {lead['name']}:\n"
                    f"{draft['text']}\n\nReview this draft from your role: "
                    "name what is wrong, missing or unclear, and suggest "
                    "concrete fixes. Do not rewrite the whole answer.")
                reviews = self._run_concurrent([
                    (lambda a=a: self._chat(a, review_prompt, "review"))
                    for a in reviewers])
                messages.extend(reviews)
                review_text = "\n\n".join(
                    f"{r['agent']} ({r['role']}):\n{r['text']}"
                    for r in reviews if not r["error"] and r["text"])
                final_prompt = (
                    f"Original request:\n{prompt}\n\nYour draft:\n"
                    f"{draft['text']}\n\nTeam reviews:\n"
                    f"{review_text or '(no reviews came back)'}\n\nWrite the "
                    "final answer, incorporating the valid review points.")
                messages.append(self._chat(lead, final_prompt, "final"))

        elif mode == "relay":
            prior: list[dict] = []
            for agent in team:
                if prior:
                    chain = "\n\n".join(
                        f"{p['agent']} ({p['role']}):\n{p['text']}"
                        for p in prior)
                    text = (f"Original request:\n{prompt}\n\nWork so far:\n"
                            f"{chain}\n\nContinue from your role: build on "
                            "the work above, fix gaps, and move it toward a "
                            "finished answer. Do not just repeat it.")
                else:
                    text = prompt
                entry = self._chat(agent, text, "relay")
                messages.append(entry)
                if not entry["error"] and entry["text"]:
                    prior.append(entry)

        elif mode == "commander":
            commander, workers = team[0], team[1:]
            plan = self._chat(
                commander,
                f"Request:\n{prompt}\n\nYou are the commander. Break this "
                f"into at most {len(workers) * 3} concrete subtasks for "
                "your team. Reply with ONLY a numbered list, one subtask "
                "per line, no introduction.",
                "plan")
            messages.append(plan)
            subtasks = self._parse_subtasks(plan["text"]) \
                if not plan["error"] else []
            if subtasks:
                jobs = []
                for i, subtask in enumerate(subtasks):
                    worker = workers[i % len(workers)]

                    def job(worker=worker, subtask=subtask):
                        entry = self._chat(
                            worker,
                            f"Overall request:\n{prompt}\n\nYour subtask:\n"
                            f"{subtask}\n\nComplete only your subtask.",
                            "subtask")
                        entry["subtask"] = subtask
                        return entry
                    jobs.append(job)
                done = self._run_concurrent(jobs)
                messages.extend(done)
                results = "\n\n".join(
                    f"Subtask: {d.get('subtask', '')}\n{d['agent']}: "
                    + (f"ERROR: {d['error']}" if d["error"] else d["text"])
                    for d in done)
                messages.append(self._chat(
                    commander,
                    f"Original request:\n{prompt}\n\nSubtask results:\n"
                    f"{results}\n\nMerge these into one final answer for "
                    "the user. Note anything that failed.",
                    "merge"))

        return self._finish_run(mode, prompt, team, messages, routing, save)

    @staticmethod
    def _parse_subtasks(text: str) -> list[str]:
        subtasks = []
        for line in str(text or "").splitlines():
            cleaned = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
            if len(cleaned) > 2:
                subtasks.append(cleaned[:500])
        return subtasks[:12]

    def broadcast(self, prompt: str, agents, save: bool = True) -> dict:
        """Same prompt to every agent at once; per-answer tokens/cost."""
        self._check_safety()
        prompt = str(prompt or "").strip()
        if not prompt:
            raise MultiAgentError("Write a prompt to broadcast first.")
        prompt = prompt[:MAX_PROMPT_CHARS]
        team = self.validate_agents(agents, min=1)
        mentioned = self._mentioned(prompt, team)
        participants = mentioned or team
        routing = ("@mention routing: only "
                   + ", ".join(a["name"] for a in participants)
                   + " responded.") if mentioned else ""
        messages = self._run_concurrent([
            (lambda a=a: self._chat(a, prompt, "broadcast"))
            for a in participants])
        return self._finish_run("broadcast", prompt, team, messages,
                                routing, save)

    def _finish_run(self, mode, prompt, team, messages, routing, save):
        totals = {
            "tokens": sum(m["tokens"] for m in messages),
            "cost_usd": round(sum(m["cost_usd"] for m in messages
                                  if m["cost_usd"] is not None), 6),
        }
        transcript = {
            "id": f"ma_{uuid.uuid4().hex[:12]}",
            "mode": mode, "prompt": prompt, "agents": team,
            "messages": messages, "totals": totals,
            "routing": routing, "created_at": _now_iso(),
        }
        if save:
            with self._lock:
                all_t = self._read_json("transcripts.json", [])
                if not isinstance(all_t, list):
                    all_t = []
                all_t.append(transcript)
                self._write_json("transcripts.json",
                                 all_t[-MAX_TRANSCRIPTS:])
            # Auto-capture (opt-in): candidates wait in the Memory
            # Review queue; nothing is saved without approval.
            memory = self._memory()
            if memory is not None:
                try:
                    text = transcript_markdown(transcript)
                    captured = memory.capture_transcript(
                        text, source="chat", scope="team")
                    if captured.get("queued"):
                        transcript["memory_candidates_queued"] = \
                            captured["queued"]
                except Exception:
                    pass  # capture must never break a finished run
        return {"transcript": transcript,
                "markdown": transcript_markdown(transcript)}

    # -- transcripts -----------------------------------------------------
    def _transcripts(self) -> list[dict]:
        data = self._read_json("transcripts.json", [])
        return data if isinstance(data, list) else []

    def list_transcripts(self) -> list[dict]:
        """Summaries, newest first (full text via get_transcript)."""
        return [{
            "id": t.get("id"), "mode": t.get("mode"),
            "prompt": str(t.get("prompt") or "")[:200],
            "agents": [a.get("name") for a in t.get("agents") or []],
            "totals": t.get("totals") or {},
            "message_count": len(t.get("messages") or []),
            "created_at": t.get("created_at"),
        } for t in reversed(self._transcripts())]

    def get_transcript(self, transcript_id: str) -> dict | None:
        for t in self._transcripts():
            if t.get("id") == transcript_id:
                return {"transcript": t,
                        "markdown": transcript_markdown(t)}
        return None

    def delete_transcript(self, transcript_id: str) -> bool:
        with self._lock:
            all_t = self._transcripts()
            kept = [t for t in all_t if t.get("id") != transcript_id]
            if len(kept) == len(all_t):
                return False
            self._write_json("transcripts.json", kept)
            return True

    def transcript_markdown(self, t: dict) -> str:
        return transcript_markdown(t)

    # -- notebook --------------------------------------------------------
    def _notes(self) -> list[dict]:
        data = self._read_json("notebook.json", [])
        return data if isinstance(data, list) else []

    def list_notes(self, query: str = "") -> list[dict]:
        q = str(query or "").strip().lower()
        notes = sorted(self._notes(),
                       key=lambda n: n.get("updated_at") or "",
                       reverse=True)
        if q:
            notes = [n for n in notes
                     if q in str(n.get("title") or "").lower()
                     or q in str(n.get("body") or "").lower()]
        return notes

    def add_note(self, title: str, body: str) -> dict:
        title = str(title or "").strip()[:200]
        body = str(body or "")[:50000]
        if not title and not body.strip():
            raise MultiAgentError("A note needs a title or some text.")
        now = _now_iso()
        note = {"id": f"note_{uuid.uuid4().hex[:12]}",
                "title": title or "Untitled note", "body": body,
                "created_at": now, "updated_at": now}
        with self._lock:
            notes = self._notes()
            notes.append(note)
            self._write_json("notebook.json", notes)
        return note

    def update_note(self, note_id: str, title: str, body: str) -> dict | None:
        with self._lock:
            notes = self._notes()
            for note in notes:
                if note.get("id") == note_id:
                    note["title"] = str(title or "").strip()[:200] \
                        or "Untitled note"
                    note["body"] = str(body or "")[:50000]
                    note["updated_at"] = _now_iso()
                    self._write_json("notebook.json", notes)
                    return note
        return None

    def delete_note(self, note_id: str) -> bool:
        with self._lock:
            notes = self._notes()
            kept = [n for n in notes if n.get("id") != note_id]
            if len(kept) == len(notes):
                return False
            self._write_json("notebook.json", kept)
            return True

    # -- canvas workflows ------------------------------------------------
    def _workflows(self) -> list[dict]:
        data = self._read_json("workflows.json", [])
        return data if isinstance(data, list) else []

    def list_workflows(self) -> list[dict]:
        return self._workflows()

    def get_workflow(self, workflow_id: str) -> dict | None:
        for wf in self._workflows():
            if wf.get("id") == workflow_id:
                return wf
        return None

    def _validate_workflow(self, workflow) -> dict:
        if not isinstance(workflow, dict):
            raise MultiAgentError("A workflow needs nodes and edges.")
        nodes_in = workflow.get("nodes")
        if not isinstance(nodes_in, list) or not nodes_in:
            raise MultiAgentError("Add at least one node to the canvas.")
        if len(nodes_in) > MAX_NODES:
            raise MultiAgentError(
                f"A canvas can have at most {MAX_NODES} nodes.")
        nodes, seen = [], set()
        for raw in nodes_in:
            if not isinstance(raw, dict):
                raise MultiAgentError("Each canvas node needs an id and type.")
            node_id = str(raw.get("id") or "").strip()
            node_type = str(raw.get("type") or "").strip().lower()
            if not node_id:
                raise MultiAgentError("Every canvas node needs an id.")
            if node_id in seen:
                raise MultiAgentError(
                    f"Two canvas nodes share the id '{node_id}'.")
            if node_type not in NODE_TYPES:
                raise MultiAgentError(
                    f"Unknown node type '{node_type}'. Use one of: "
                    + ", ".join(sorted(NODE_TYPES)) + ".")
            seen.add(node_id)
            node = {"id": node_id, "type": node_type,
                    "config": raw.get("config")
                    if isinstance(raw.get("config"), dict) else {}}
            for extra in ("x", "y", "label", "position"):
                if extra in raw:
                    node[extra] = raw[extra]
            nodes.append(node)
        edges = []
        for raw in workflow.get("edges") or []:
            if not isinstance(raw, dict):
                raise MultiAgentError("Each canvas edge needs from and to.")
            src = str(raw.get("from") or raw.get("source") or "").strip()
            dst = str(raw.get("to") or raw.get("target") or "").strip()
            if src not in seen or dst not in seen:
                raise MultiAgentError(
                    "A canvas edge points at a node that does not exist.")
            if src == dst:
                raise MultiAgentError("A canvas node cannot connect to itself.")
            edge = {"from": src, "to": dst}
            if raw.get("id"):
                edge["id"] = str(raw["id"])
            edges.append(edge)
        self._topo_order(nodes, edges)  # raises on cycles
        return {"name": str(workflow.get("name") or "Untitled workflow")
                .strip()[:120] or "Untitled workflow",
                "nodes": nodes, "edges": edges}

    @staticmethod
    def _topo_order(nodes: list[dict], edges: list[dict]) -> list[str]:
        indegree = {n["id"]: 0 for n in nodes}
        children = {n["id"]: [] for n in nodes}
        for e in edges:
            children[e["from"]].append(e["to"])
            indegree[e["to"]] += 1
        order, queue = [], [n["id"] for n in nodes if indegree[n["id"]] == 0]
        while queue:
            current = queue.pop(0)
            order.append(current)
            for child in children[current]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    queue.append(child)
        if len(order) != len(nodes):
            raise MultiAgentError(
                "This canvas has a loop (cycle). Remove one connection so "
                "the workflow flows in one direction.")
        return order

    def save_workflow(self, workflow: dict) -> dict:
        cleaned = self._validate_workflow(workflow)
        with self._lock:
            workflows = self._workflows()
            wf_id = str((workflow or {}).get("id") or "").strip()
            existing = next((w for w in workflows
                             if w.get("id") == wf_id), None) if wf_id else None
            now = _now_iso()
            saved = {"id": wf_id or f"wf_{uuid.uuid4().hex[:12]}",
                     **cleaned,
                     "created_at": (existing or {}).get("created_at") or now,
                     "updated_at": now}
            if existing:
                workflows[workflows.index(existing)] = saved
            else:
                workflows.append(saved)
            self._write_json("workflows.json", workflows)
            return saved

    def delete_workflow(self, workflow_id: str) -> bool:
        with self._lock:
            workflows = self._workflows()
            kept = [w for w in workflows if w.get("id") != workflow_id]
            if len(kept) == len(workflows):
                return False
            self._write_json("workflows.json", kept)
            return True

    def _default_tool(self, tool: str, args: dict, input_text: str) -> str:
        if self.sidecar is None:
            return (f"Tool '{tool}' cannot run: no LocalBotz sidecar is "
                    "connected in this run.")
        if tool not in SAFE_READ_TOOLS and tool not in HIGH_RISK_TOOLS \
                and tool != "create_artifact":
            return f"No tool named '{tool}' is available on the canvas."
        try:
            import tools as tools_mod
        except ImportError:
            from . import tools as tools_mod  # type: ignore
        result = tools_mod.execute_tool(
            self.sidecar, None, tool, args,
            session_id="canvas", run_id=f"canvas_{uuid.uuid4().hex[:8]}")
        return tools_mod.format_tool_result(tool, result)

    @staticmethod
    def _fill(template: str, upstream: str) -> str:
        template = str(template or "")
        if "{input}" in template:
            return template.replace("{input}", upstream)
        if template.strip() and upstream.strip():
            return f"{template}\n\n{upstream}"
        return template or upstream

    def run_workflow(self, workflow_or_id, input_text: str = "") -> dict:
        self._check_safety()
        if isinstance(workflow_or_id, str):
            workflow = self.get_workflow(workflow_or_id)
            if workflow is None:
                raise MultiAgentError("That workflow no longer exists.")
        else:
            workflow = workflow_or_id
        cleaned = self._validate_workflow(workflow)
        nodes = {n["id"]: n for n in cleaned["nodes"]}
        order = self._topo_order(cleaned["nodes"], cleaned["edges"])
        parents = {node_id: [] for node_id in nodes}
        for e in cleaned["edges"]:
            parents[e["to"]].append(e["from"])
        input_text = str(input_text or "")
        results: dict[str, dict] = {}

        for node_id in order:
            node = nodes[node_id]
            config = node["config"]
            upstream_parts = [results[p]["output"] for p in parents[node_id]
                              if results[p]["output"]]
            upstream = "\n\n".join(upstream_parts) or input_text
            result = {"output": "", "error": None, "tokens": 0,
                      "cost_usd": None, "type": node["type"]}
            try:
                kind = node["type"]
                if kind in ("prompt", "note"):
                    result["output"] = self._fill(
                        config.get("text") or "", upstream
                        if kind == "prompt" else "")
                elif kind == "output":
                    result["output"] = upstream
                elif kind == "model":
                    agent = {
                        "name": str(config.get("name") or node_id)[:60],
                        "role": str(config.get("role") or "Assistant")[:200],
                        "model": str(config.get("model") or "hub-fast")[:200],
                    }
                    text = self._fill(
                        config.get("prompt") or config.get("text") or "",
                        upstream)
                    if not text.strip():
                        raise MultiAgentError(
                            "This model node has no prompt and no input.")
                    entry = self._chat(agent, text, "canvas")
                    result.update(output=entry["text"],
                                  error=entry["error"],
                                  tokens=entry["tokens"],
                                  cost_usd=entry["cost_usd"])
                elif kind == "tool":
                    tool = str(config.get("tool") or "").strip()
                    if not tool:
                        raise MultiAgentError(
                            "This tool node does not say which tool to run.")
                    if tool_risk(tool) == "high" \
                            and config.get("approved") is not True:
                        raise MultiAgentError(
                            f"Tool '{tool}' can change your computer, so it "
                            "is blocked on the canvas until you approve it "
                            "in the node settings (approved: true).")
                    args = config.get("args") \
                        if isinstance(config.get("args"), dict) else {}
                    args = {k: (v.replace("{input}", upstream)
                                if isinstance(v, str) else v)
                            for k, v in args.items()}
                    fn = self.tool_fn or self._default_tool
                    result["output"] = str(fn(tool, args, upstream) or "")
                elif kind == "video":
                    title = str(config.get("title") or "Untitled video")[:200]
                    script = self._fill(config.get("script") or "", upstream)
                    if not script.strip():
                        raise MultiAgentError(
                            "This video node needs a script or input text.")
                    kit = None
                    if self.sidecar is not None \
                            and hasattr(self.sidecar, "videokit"):
                        kit = self.sidecar.videokit
                        if callable(kit):
                            kit = kit()
                    if kit is not None:
                        project = kit.create_project(title, script)
                        result["project_id"] = project.get("id")
                        result["output"] = (
                            f"Video Kit project created: {title} "
                            f"(id {project.get('id')}, status "
                            f"{project.get('status', 'created')}). Open "
                            "Video Kit to render it.")
                    else:
                        result["output"] = (
                            "Video queued as a description only — Video Kit "
                            "is not connected in this run, so nothing was "
                            f"created yet.\nTitle: {title}\nScript:\n{script}")
            except Exception as e:
                result["error"] = str(e) or e.__class__.__name__
            results[node_id] = result

        totals = {
            "tokens": sum(r["tokens"] for r in results.values()),
            "cost_usd": round(sum(r["cost_usd"] for r in results.values()
                                  if r["cost_usd"] is not None), 6),
        }
        return {"workflow_id": workflow.get("id") if isinstance(workflow, dict)
                else None,
                "name": cleaned["name"], "order": order,
                "results": results, "totals": totals}

    # -- backup ----------------------------------------------------------
    @staticmethod
    def _derive_key(password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt,
                              n=16384, r=8, p=1, dklen=32)

    def export_backup(self, password: str,
                      include_vault: bool = False) -> dict:
        """Encrypted backup file content (base64) for LAN/USB transfer.

        Secrets and provider keys are excluded by default (config is
        scrubbed recursively). The vault is only included when explicitly
        requested AND a vault_provider is wired, with a warning.
        """
        password = str(password or "")
        if len(password) < 8:
            raise MultiAgentError(
                "Choose a backup password of at least 8 characters.")
        warnings = []
        config = {}
        if self.config_provider is not None:
            try:
                config = self.config_provider() or {}
            except Exception as e:
                warnings.append(f"Settings could not be read ({e}); "
                                "backup continues without them.")
        profiles = None
        profiles_path = self.data_dir / "git-profiles.json"
        if profiles_path.exists():
            try:
                profiles = json.loads(
                    profiles_path.read_text(encoding="utf-8"))
            except Exception:
                warnings.append("Git profiles file could not be read; "
                                "it is not in this backup.")
        includes_vault = False
        vault = None
        if include_vault:
            if self.vault_provider is not None:
                vault = self.vault_provider()
                includes_vault = vault is not None
                if includes_vault:
                    warnings.append(
                        "This backup INCLUDES your secret vault. Anyone "
                        "with the file and password gets those keys — "
                        "store it like a password.")
                else:
                    warnings.append("The vault was empty, so nothing "
                                    "secret is included.")
            else:
                warnings.append(
                    "Vault was requested but is not available here, so "
                    "no secrets are included in this backup.")
        manifest = {
            "app": "LocalBotz", "kind": "localbotz-backup",
            "created_at": _now_iso(), "includes_vault": includes_vault,
            "counts": {"transcripts": len(self._transcripts()),
                       "notes": len(self._notes()),
                       "workflows": len(self._workflows()),
                       "memories": len(
                           (self._memory().backup_payload()
                            if self._memory() else {})
                           .get("memories") or [])},
            "lan_sync": ("Transfer this file over your LAN or USB. There "
                         "is no cloud relay. A QR code can only carry the "
                         "filename and checksum, never the backup data."),
        }
        payload = {
            "manifest": manifest,
            "config": _scrub_secrets(config),
            "profiles": _scrub_secrets(profiles),
            "transcripts": self._transcripts(),
            "notebook": self._notes(),
            "workflows": self._workflows(),
            # Agent Memory rides along (secrets are refused at save
            # time, so memories are safe to back up encrypted).
            "memories": (self._memory().backup_payload()
                         if self._memory() else None),
        }
        if includes_vault:
            payload["vault"] = vault
        plaintext = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        salt, iv = secrets.token_bytes(16), secrets.token_bytes(12)
        key = self._derive_key(password, salt)
        aad = _BACKUP_AAD_PREFIX + (b"|vault" if includes_vault else b"")
        ciphertext, tag = aes_gcm_encrypt(key, iv, plaintext, aad)
        envelope = {
            "format": "localbotz-backup", "version": 1, "kdf": "scrypt",
            "salt": base64.b64encode(salt).decode(),
            "iv": base64.b64encode(iv).decode(),
            "tag": base64.b64encode(tag).decode(),
            "data": base64.b64encode(ciphertext).decode(),
            "includes_vault": includes_vault,
            "created_at": manifest["created_at"],
        }
        content_b64 = base64.b64encode(
            json.dumps(envelope).encode("utf-8")).decode()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return {
            "filename": f"localbotz-backup-{stamp}.lbak",
            "content_b64": content_b64,
            "includes_vault": includes_vault,
            "warning": " ".join(warnings),
            "manifest": manifest,
            "checksum_sha256": hashlib.sha256(
                content_b64.encode("utf-8")).hexdigest(),
        }

    def import_backup(self, password: str, content_b64: str) -> dict:
        """Restore a backup. Imported items win on id collisions.

        The vault, if present, is NOT applied automatically — it is
        reported so the user/parent decides how to restore secrets.
        """
        raw = str(content_b64 or "").strip()
        try:
            envelope = json.loads(base64.b64decode(raw, validate=False))
        except Exception:
            try:
                envelope = json.loads(raw)
            except Exception:
                raise MultiAgentError(
                    "That does not look like a LocalBotz backup file.")
        if not isinstance(envelope, dict) \
                or envelope.get("format") != "localbotz-backup" \
                or envelope.get("version") != 1 \
                or envelope.get("kdf") != "scrypt":
            raise MultiAgentError(
                "That does not look like a LocalBotz backup file.")
        try:
            salt = base64.b64decode(envelope["salt"])
            iv = base64.b64decode(envelope["iv"])
            tag = base64.b64decode(envelope["tag"])
            ciphertext = base64.b64decode(envelope["data"])
        except Exception:
            raise MultiAgentError(
                "This backup file is damaged and cannot be read.")
        key = self._derive_key(str(password or ""), salt)
        aad = _BACKUP_AAD_PREFIX + (b"|vault" if envelope.get("includes_vault")
                                    else b"")
        plaintext = aes_gcm_decrypt(key, iv, ciphertext, tag, aad)
        try:
            payload = json.loads(plaintext.decode("utf-8"))
        except Exception:
            raise MultiAgentError(
                "This backup file is damaged and cannot be read.")

        imported: list[str] = []
        warnings: list[str] = []
        with self._lock:
            for key_name, file_name, label in (
                    ("transcripts", "transcripts.json", "transcripts"),
                    ("notebook", "notebook.json", "notebook"),
                    ("workflows", "workflows.json", "workflows")):
                incoming = payload.get(key_name)
                if not isinstance(incoming, list):
                    continue
                current = self._read_json(file_name, [])
                if not isinstance(current, list):
                    current = []
                by_id = {item.get("id"): item for item in current
                         if isinstance(item, dict) and item.get("id")}
                for item in incoming:
                    if isinstance(item, dict) and item.get("id"):
                        by_id[item["id"]] = item  # imported wins
                merged = list(by_id.values())
                if key_name == "transcripts":
                    merged = merged[-MAX_TRANSCRIPTS:]
                self._write_json(file_name, merged)
                imported.append(label)
            profiles = payload.get("profiles")
            if profiles is not None:
                self._atomic_write(
                    self.data_dir / "git-profiles.json",
                    json.dumps(_scrub_secrets(profiles),
                               ensure_ascii=False, indent=1))
                imported.append("git profiles")
        memories_payload = payload.get("memories")
        if memories_payload:
            memory = self._memory()
            if memory is not None:
                try:
                    restored = memory.restore_backup_payload(
                        memories_payload)
                    imported.append(
                        f"memories ({restored.get('imported', 0)} new)")
                except Exception as e:
                    warnings.append(f"Memories were not restored ({e}).")
            else:
                warnings.append(
                    "Memories were in the backup but Agent Memory is "
                    "not available here.")
        config = payload.get("config")
        if config:
            if self.config_applier is not None:
                self.config_applier(_scrub_secrets(config))
                imported.append("config")
            else:
                warnings.append("Settings were in the backup but were "
                                "not applied here.")
        vault_included = "vault" in payload and payload["vault"] is not None
        if vault_included:
            imported.append("vault (not applied — restore manually)")
            warnings.append(
                "This backup contains a secret vault. It was NOT "
                "applied automatically; restore it manually only if "
                "you trust this file.")
        return {"imported": imported,
                "includes_vault": vault_included,
                "vault_included": vault_included,
                "warning": " ".join(warnings)}
