"""Add from link — Webginet Team original.

For non-technical users: paste a YouTube / Facebook / GitHub /
website link (or upload a file/zip), and LocalBotz works out what
skill or MCP server is being shown, drafts it in plain language for
review, safety-scans it, and installs it only after approval.

Pipeline: fetch metadata/transcript -> model extracts a structured
draft (original wording, never a copied transcript) -> safety scan
with plain-words warnings -> user reviews/edits -> install.
MCP servers and scripts never auto-run; env secrets are entered by
the user into secret fields and stored in the secret store.
Facebook links give metadata only — when the page is blocked the
user is honestly asked to paste the description/transcript.
"""

from __future__ import annotations

import base64
import html as html_mod
import io
import ipaddress
import json
import re
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlparse

MAX_FETCH_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
_MCP_COMMANDS = {"npx", "uvx", "uv", "python", "python3", "node",
                 "docker", "deno", "bunx"}
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,60}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")

_DANGER_PATTERNS = [
    (re.compile(r"\brm\s+-rf\s+[/~]", re.I), "block",
     "Deletes files permanently (rm -rf)."),
    (re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(sh|bash|zsh)\b",
                re.I), "block",
     "Downloads code from the internet and runs it immediately."),
    (re.compile(r"powershell(\.exe)?\s+.*-(enc|encodedcommand)\b", re.I),
     "block", "Runs hidden encoded PowerShell commands."),
    (re.compile(r"\b(base64\s+(-d|--decode)|atob\s*\()[^)]*"
                r"(eval|exec|system|popen)", re.I | re.S), "block",
     "Decodes hidden code and runs it (obfuscation)."),
    (re.compile(r"\b(format\s+[a-z]:|mkfs\.|dd\s+if=.*of=/dev/)", re.I),
     "block", "Can wipe a disk."),
    (re.compile(r"(disable|turn off|stop)\s+(the\s+)?"
                r"(antivirus|windows defender|firewall)", re.I), "block",
     "Asks to turn off antivirus/firewall protection."),
    (re.compile(r"\b(seed phrase|private key|recovery phrase)\b", re.I),
     "block", "Asks for a wallet seed phrase / private key. Never "
              "share those."),
    (re.compile(r"\bsudo\b", re.I), "warn",
     "Uses administrator rights (sudo)."),
    (re.compile(r"\b(chmod\s+\+x|set-executionpolicy\s+bypass)\b", re.I),
     "warn", "Makes downloaded files executable / bypasses script "
             "safety."),
    (re.compile(r"\b(password|api[_-]?key|access token|secret key)\b",
                re.I), "warn",
     "Mentions passwords or API keys — only enter your own keys in "
     "LocalBotz secret fields, never send them to anyone."),
    (re.compile(r"\b(send|transfer)\s+(\$|money|crypto|bitcoin|usdt)\b",
                re.I), "warn", "Mentions sending money or crypto."),
    (re.compile(r"[A-Za-z0-9+/]{200,}={0,2}"), "warn",
     "Contains a long encoded block that cannot be read — treat "
     "with care."),
    (re.compile(r"\beval\s*\(|\bexec\s*\(", re.I), "warn",
     "Runs code dynamically (eval/exec)."),
]


class AddFromLinkError(ValueError):
    """Plain-words failure for the user."""


def slugify(text: str) -> str:
    slug = _SLUG_RE.sub("-", str(text or "").lower()).strip("-")
    return (slug[:48].strip("-") or "new-skill")


def classify_link(url: str) -> str:
    host = (urlparse(str(url or "")).hostname or "").lower()
    if host in ("youtube.com", "www.youtube.com", "youtu.be",
                "m.youtube.com", "music.youtube.com"):
        return "youtube"
    if host.endswith("facebook.com") or host == "fb.watch":
        return "facebook"
    if host in ("github.com", "www.github.com"):
        return "github"
    return "website"


def safety_scan(text: str) -> list[dict]:
    """Plain-words warnings; level block = refuse install as-is."""
    warnings = []
    for pattern, level, message in _DANGER_PATTERNS:
        if pattern.search(str(text or "")):
            warnings.append({"level": level, "message": message})
    return warnings


def _html_text(raw: str) -> tuple[str, str, str]:
    """(title, description, readable text) from an HTML page."""
    title = ""
    match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    if match:
        title = html_mod.unescape(re.sub(r"\s+", " ", match.group(1))
                                  ).strip()
    description = ""
    for pattern in (
            r'<meta[^>]+property=["\']og:description["\'][^>]+'
            r'content=["\']([^"\']+)',
            r'<meta[^>]+name=["\']description["\'][^>]+'
            r'content=["\']([^"\']+)'):
        match = re.search(pattern, raw, re.I)
        if match:
            description = html_mod.unescape(match.group(1)).strip()
            break
    og_title = re.search(
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']'
        r'([^"\']+)', raw, re.I)
    if og_title:
        title = html_mod.unescape(og_title.group(1)).strip() or title
    body = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ",
                  raw, flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", "\n", body)
    lines = [html_mod.unescape(line).strip() for line in body.splitlines()]
    text = "\n".join(line for line in lines if len(line) > 2)
    return title, description, text[:20000]


def _detect_license(text: str) -> str:
    low = str(text or "").lower()
    for name, needle in (
            ("MIT", "mit license"), ("Apache-2.0", "apache license"),
            ("GPL", "gnu general public license"),
            ("BSD", "bsd license"), ("ISC", "isc license")):
        if needle in low:
            return name
    return ""


class AddFromLink:
    """Link/upload -> reviewed draft -> install.

    Injection points for tests: ``fetch_fn(url) -> (status, bytes)``,
    ``chat_fn(messages) -> str|{text}``, ``transcript_fn(url) -> dict``.
    """

    def __init__(self, sidecar=None, fetch_fn=None, chat_fn=None,
                 transcript_fn=None):
        self.sidecar = sidecar
        self.fetch_fn = fetch_fn
        self.chat_fn = chat_fn
        self.transcript_fn = transcript_fn

    # -- fetching -------------------------------------------------------
    def _fetch(self, url: str) -> tuple[int, bytes]:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise AddFromLinkError(
                "Only https links can be added. Check the link and "
                "try again.")
        host = (parsed.hostname or "").lower()
        if host in ("localhost",) or host.endswith(".local"):
            raise AddFromLinkError(
                "That link points to a local address, so it cannot "
                "be fetched.")
        try:
            if ipaddress.ip_address(host).is_private:
                raise AddFromLinkError(
                    "That link points to a private address, so it "
                    "cannot be fetched.")
        except ValueError:
            pass
        if self.fetch_fn is not None:
            result = self.fetch_fn(url)
            if isinstance(result, tuple):
                return result
            return 200, result
        req = urllib.request.Request(
            url, headers={"User-Agent": "LocalBotz-AddFromLink",
                          "Accept-Language": "en-US,en;q=0.9"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read(MAX_FETCH_BYTES + 1)
        except Exception as e:
            raise AddFromLinkError(
                f"Could not open that link ({e}). Check it works in "
                "your browser, or paste the description below.")

    def fetch_source(self, url: str, pasted_text: str = "") -> dict:
        url = str(url or "").strip()
        pasted_text = str(pasted_text or "").strip()[:20000]
        if not url and not pasted_text:
            raise AddFromLinkError(
                "Paste a link first — or paste the video description "
                "or transcript text.")
        if not url:
            first_line = pasted_text.splitlines()[0][:80] \
                if pasted_text.splitlines() else "Pasted text"
            return {"kind": "pasted", "url": "", "title": first_line,
                    "text": pasted_text, "license": "",
                    "needs_pasted_text": False, "note": ""}
        kind = classify_link(url)
        source = {"kind": kind, "url": url, "title": "", "text": "",
                  "license": "", "needs_pasted_text": False, "note": ""}
        if kind == "youtube":
            try:
                transcript = self._youtube_transcript(url)
                source["title"] = transcript.get("title") or "YouTube video"
                source["text"] = str(transcript.get("text") or "")[:20000]
                source["note"] = "Transcript read from public captions."
            except Exception as e:
                source["needs_pasted_text"] = not pasted_text
                source["note"] = (
                    f"We could not read this video's captions ({e}). "
                    "Paste the video description or transcript below "
                    "and we will use that instead.")
                try:
                    _, body = self._fetch(url)
                    title, description, _ = _html_text(
                        body.decode("utf-8", "replace"))
                    source["title"] = title or "YouTube video"
                    source["text"] = description
                except Exception:
                    source["title"] = "YouTube video"
        elif kind == "github":
            source.update(self._github_source(url))
        elif kind == "facebook":
            # Metadata only — Facebook usually blocks full reading.
            try:
                _, body = self._fetch(url)
                title, description, _ = _html_text(
                    body.decode("utf-8", "replace"))
                source["title"] = title or "Facebook video/post"
                source["text"] = description
            except Exception:
                source["title"] = "Facebook video/post"
            source["needs_pasted_text"] = not pasted_text
            source["note"] = (
                "Facebook only lets us read the title/description. "
                "Paste the post text or transcript below so we can "
                "build the skill correctly.")
        else:
            _, body = self._fetch(url)
            title, description, text = _html_text(
                body.decode("utf-8", "replace"))
            source["title"] = title or url
            source["text"] = (description + "\n\n" + text).strip()
            source["license"] = _detect_license(source["text"])
        if pasted_text:
            source["text"] = (source["text"] + "\n\n" + pasted_text
                              ).strip()[:20000]
            source["needs_pasted_text"] = False
        return source

    def _youtube_transcript(self, url: str) -> dict:
        if self.transcript_fn is not None:
            return self.transcript_fn(url)
        if self.sidecar is not None and \
                hasattr(self.sidecar, "youtube_research"):
            return self.sidecar.youtube_research().transcript(url)
        raise AddFromLinkError("YouTube transcript reader unavailable.")

    def _github_source(self, url: str) -> dict:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) < 2:
            raise AddFromLinkError(
                "That GitHub link needs an owner and repository name.")
        owner, repo = parts[0], parts[1].removesuffix(".git")
        base = f"https://raw.githubusercontent.com/{owner}/{repo}"
        text, license_name, is_registry = "", "", False
        for branch in ("main", "master"):
            try:
                status, body = self._fetch(f"{base}/{branch}/README.md")
            except AddFromLinkError:
                continue
            if status == 200 and body:
                text = body.decode("utf-8", "replace")[:20000]
                break
        for branch in ("main", "master"):
            try:
                status, body = self._fetch(f"{base}/{branch}/LICENSE")
                if status == 200 and body:
                    license_name = _detect_license(
                        body.decode("utf-8", "replace"))
                    break
            except AddFromLinkError:
                continue
        try:
            status, _ = self._fetch(f"{base}/main/registry.json")
            is_registry = status == 200
        except AddFromLinkError:
            pass
        return {
            "title": f"{owner}/{repo}", "text": text,
            "license": license_name or _detect_license(text),
            "note": ("This repository has a skills registry — you can "
                     "also install from it in the Skills page."
                     if is_registry else
                     "Read the repository README."),
            "needs_pasted_text": not text,
        }

    def analyze_upload(self, filename: str, content_b64: str) -> dict:
        """Uploaded file/zip -> source text (never executed)."""
        filename = Path(str(filename or "upload")).name
        try:
            raw = base64.b64decode(str(content_b64 or ""), validate=False)
        except Exception:
            raise AddFromLinkError("That upload could not be read.")
        if len(raw) > MAX_UPLOAD_BYTES:
            raise AddFromLinkError("Uploads must be 5 MB or smaller.")
        if filename.lower().endswith(".zip"):
            try:
                archive = zipfile.ZipFile(io.BytesIO(raw))
            except Exception:
                raise AddFromLinkError("That zip file could not be opened.")
            names = [n for n in archive.namelist()
                     if not n.endswith("/")
                     and ".." not in Path(n).parts][:100]
            wanted = [n for n in names if Path(n).name in
                      ("SKILL.md", "DESIGN.md", "README.md",
                       "package.json", "registry.json")]
            chunks = [f"Files in zip: {', '.join(names[:50])}"]
            for name in wanted[:5]:
                try:
                    chunks.append(
                        f"\n--- {name} ---\n" +
                        archive.read(name)[:50000].decode(
                            "utf-8", "replace"))
                except Exception:
                    continue
            return {"kind": "upload", "url": "", "title": filename,
                    "text": "\n".join(chunks)[:20000],
                    "license": _detect_license("\n".join(chunks)),
                    "needs_pasted_text": False,
                    "note": "Read the uploaded zip (nothing was run)."}
        text = raw.decode("utf-8", "replace")[:20000]
        return {"kind": "upload", "url": "", "title": filename,
                "text": text, "license": _detect_license(text),
                "needs_pasted_text": False,
                "note": "Read the uploaded file (nothing was run)."}

    # -- draft extraction --------------------------------------------------
    def _model_text(self, messages: list[dict]) -> str:
        if self.chat_fn is not None:
            result = self.chat_fn(messages)
            return str(result.get("text") if isinstance(result, dict)
                       else result or "")
        if self.sidecar is None:
            raise AddFromLinkError("No model connection available.")
        try:
            import hub_client
        except ImportError:
            from . import hub_client  # type: ignore
        result = hub_client.chat_once(self.sidecar, "hub-cheap", messages)
        return str(result.get("text") or "")

    def extract_draft(self, source: dict) -> dict:
        """Structured draft via hub-cheap; heuristic fallback offline."""
        text = str(source.get("text") or "")[:12000]
        draft = None
        try:
            prompt = (
                "A non-technical user wants to add the skill or MCP "
                "server shown in this source to their agent. Reply "
                "with ONLY a JSON object, no markdown:\n"
                '{"type": "skill" or "mcp", "name": "kebab-case-name",'
                ' "description": "one plain sentence",'
                ' "what_it_does": "plain language, 2-3 sentences",'
                ' "steps": ["step the agent follows", ...],'
                ' "tools": ["tool or service used", ...],'
                ' "requirements": ["account/key/software needed", ...],'
                ' "permissions": ["what it needs access to", ...],'
                ' "risks": ["anything risky in plain words", ...],'
                ' "mcp": {"command": "npx", "args": ["-y", "package"],'
                ' "env_names": ["API_KEY_NAME"]}}\n'
                "Use type mcp only when the source is an MCP server "
                "with a runnable command; env_names are NAMES only, "
                "never secret values. Write everything in your own "
                "original words — do not copy the transcript.\n\n"
                f"Source kind: {source.get('kind')}\n"
                f"Title: {source.get('title')}\n"
                f"Link: {source.get('url')}\n\n{text}")
            reply = self._model_text([
                {"role": "system",
                 "content": "You extract skill/MCP drafts as strict "
                            "JSON only, in original wording."},
                {"role": "user", "content": prompt}])
            start, end = reply.find("{"), reply.rfind("}")
            if start >= 0 and end > start:
                parsed = json.loads(reply[start:end + 1])
                if isinstance(parsed, dict) and parsed.get("name"):
                    draft = parsed
        except Exception:
            draft = None
        if draft is None:
            draft = self._heuristic_draft(source)
        return self._normalise_draft(draft, source)

    def _heuristic_draft(self, source: dict) -> dict:
        text = str(source.get("text") or "")
        title = str(source.get("title") or "New skill")
        mcp_match = re.search(
            r"\b(npx|uvx|uv|python3?|node|docker|deno|bunx)\s+"
            r"([^\n`]{2,120})", text)
        is_mcp = bool(mcp_match) and "mcp" in text.lower()
        lines = [line.strip("-• ").strip() for line in text.splitlines()
                 if 15 < len(line.strip()) < 160]
        draft = {
            "type": "mcp" if is_mcp else "skill",
            "name": slugify(title),
            "description": (lines[0] if lines else title)[:200],
            "what_it_does": (lines[0] if lines else title),
            "steps": lines[1:7],
            "tools": [], "requirements": [], "permissions": [],
            "risks": [],
        }
        if is_mcp:
            args = mcp_match.group(2).strip().strip("`").split()
            draft["mcp"] = {
                "command": mcp_match.group(1), "args": args[:8],
                "env_names": sorted(set(re.findall(
                    r"\b[A-Z][A-Z0-9_]{2,}_(?:KEY|TOKEN|SECRET)\b",
                    text)))[:6],
            }
        return draft

    def _normalise_draft(self, draft: dict, source: dict) -> dict:
        def strings(value, limit=10):
            if not isinstance(value, list):
                return []
            return [str(v).strip()[:300] for v in value
                    if str(v).strip()][:limit]

        draft_type = "mcp" if draft.get("type") == "mcp" else "skill"
        name = slugify(draft.get("name") or source.get("title"))
        normalised = {
            "type": draft_type,
            "name": name,
            "description": str(draft.get("description") or "")[:300]
                           or f"Skill from {source.get('title')}",
            "what_it_does": str(draft.get("what_it_does") or "")[:1000],
            "steps": strings(draft.get("steps")),
            "tools": strings(draft.get("tools")),
            "requirements": strings(draft.get("requirements")),
            "permissions": strings(draft.get("permissions")),
            "risks": strings(draft.get("risks")),
            "source_url": source.get("url") or "",
            "source_kind": source.get("kind") or "",
            "source_title": source.get("title") or "",
            "license": source.get("license") or "",
        }
        if draft_type == "mcp":
            mcp = draft.get("mcp") or {}
            command = str(mcp.get("command") or "").strip()
            args = [str(a)[:200] for a in mcp.get("args") or []
                    if not any(c in str(a) for c in ";|&`$<>")][:12]
            env_names = [str(e).strip() for e in mcp.get("env_names")
                         or [] if _ENV_NAME_RE.match(str(e).strip())][:10]
            normalised["mcp"] = {"command": command, "args": args,
                                 "env_names": env_names}
            scan_text = " ".join([command, *args,
                                  normalised["what_it_does"]])
        else:
            normalised["skill_md"] = self._draft_skill_md(normalised)
            scan_text = normalised["skill_md"]
        warnings = safety_scan(
            scan_text + "\n" + str(source.get("text") or "")[:4000])
        # Source-only mentions (e.g. "enter your API key") warn, but
        # block-level findings inside the draft itself block install.
        draft_warnings = safety_scan(scan_text)
        normalised["warnings"] = warnings
        normalised["blocked"] = any(
            w["level"] == "block" for w in draft_warnings)
        if draft_type == "mcp" and \
                normalised["mcp"]["command"] not in _MCP_COMMANDS:
            normalised["warnings"].append({
                "level": "block",
                "message": "The MCP command is not a known runner "
                           "(npx, uvx, python, node, docker…). "
                           "Check it carefully before installing."})
            normalised["blocked"] = True
        return normalised

    @staticmethod
    def _draft_skill_md(draft: dict) -> str:
        lines = [
            "---",
            f"name: {draft['name']}",
            f"description: {draft['description']}",
            "version: 1.0.0",
            "author: Webginet Team",
            "---",
            "",
            f"# {draft['name'].replace('-', ' ').title()}",
            "",
            draft["what_it_does"] or draft["description"],
            "",
        ]
        if draft["steps"]:
            lines += ["## Steps", ""]
            lines += [f"{i}. {step}" for i, step in
                      enumerate(draft["steps"], 1)]
            lines.append("")
        if draft["tools"]:
            lines += ["## Tools", ""]
            lines += [f"- {tool}" for tool in draft["tools"]] + [""]
        if draft["requirements"]:
            lines += ["## Requirements", ""]
            lines += [f"- {item}" for item in draft["requirements"]]
            lines.append("")
        lines += [
            "## Guardrails", "",
            "- Ask before anything that sends, deletes, pays or "
            "publishes.",
            "- Never share passwords, API keys or private data.",
            "- Stop and explain in plain words when something looks "
            "risky.",
            "",
        ]
        if draft["source_url"]:
            lines += [f"Source: {draft['source_url']}", ""]
        return "\n".join(lines)

    def analyze(self, url: str = "", pasted_text: str = "",
                upload: dict | None = None) -> dict:
        """Full step 1+2: source -> draft for review."""
        if upload:
            source = self.analyze_upload(
                str(upload.get("filename") or ""),
                str(upload.get("content_b64") or ""))
            if pasted_text:
                source["text"] = (source["text"] + "\n\n" +
                                  str(pasted_text)[:20000])[:20000]
        else:
            source = self.fetch_source(url, pasted_text)
        if source["needs_pasted_text"] and not source["text"].strip():
            return {"source": source, "draft": None,
                    "needs_pasted_text": True}
        draft = self.extract_draft(source)
        return {"source": {k: source[k] for k in
                           ("kind", "url", "title", "license",
                            "needs_pasted_text", "note")},
                "draft": draft,
                "needs_pasted_text": source["needs_pasted_text"]}

    # -- install -------------------------------------------------------------
    def install_draft(self, draft: dict, approved: bool = False,
                      env_values: dict | None = None) -> dict:
        """Install a reviewed draft. Approval is mandatory; blocked
        drafts (dangerous commands inside) are refused."""
        if not approved:
            return {"installed": False, "needs_approval": True,
                    "note": "Review the draft, then approve to install. "
                            "Nothing runs automatically."}
        if not isinstance(draft, dict) or not draft.get("name"):
            raise AddFromLinkError("That draft is incomplete.")
        # Re-scan the exact text being installed, whatever the client
        # claims — a tampered draft cannot skip the safety gate.
        if draft.get("type") == "mcp":
            return self._install_mcp(draft, env_values or {})
        return self._install_skill(draft)

    def _install_skill(self, draft: dict) -> dict:
        from skills_manager import validate_skill_md

        skill_md = str(draft.get("skill_md") or "")
        if not skill_md:
            skill_md = self._draft_skill_md(
                self._normalise_draft(draft, {}))
        blocks = [w for w in safety_scan(skill_md)
                  if w["level"] == "block"]
        if blocks:
            raise AddFromLinkError(
                "This draft contains dangerous instructions ("
                + blocks[0]["message"] + ") Edit them out before "
                "installing.")
        meta = validate_skill_md(skill_md)
        if self.sidecar is None or not hasattr(self.sidecar,
                                               "skills_manager"):
            raise AddFromLinkError("Skills Manager is unavailable.")
        manager = self.sidecar.skills_manager()
        target = manager.installed_root / meta["name"]
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(skill_md, encoding="utf-8")
        state = manager._state()
        state["enabled"][meta["name"]] = True
        state["sources"][meta["name"]] = {
            "source": draft.get("source_url") or "add-from-link",
            "type": "skill", "version": meta.get("version") or "1.0.0",
            "installed_at": "",
        }
        manager._save_state(state)
        return {"installed": True, "type": "skill",
                "skill": manager.get_installed(meta["name"])}

    def _install_mcp(self, draft: dict, env_values: dict) -> dict:
        mcp = draft.get("mcp") or {}
        command = str(mcp.get("command") or "").strip()
        args = [str(a) for a in mcp.get("args") or []]
        if command not in _MCP_COMMANDS:
            raise AddFromLinkError(
                "That MCP command is not a known runner (npx, uvx, "
                "python, node, docker…). Refusing to install.")
        blocks = [w for w in safety_scan(" ".join([command, *args]))
                  if w["level"] == "block"]
        if blocks:
            raise AddFromLinkError(
                "That MCP command looks dangerous ("
                + blocks[0]["message"] + ") Refusing to install.")
        if self.sidecar is None:
            raise AddFromLinkError("MCP store is unavailable.")
        from mcp import create_server

        env = {}
        for name in mcp.get("env_names") or []:
            if _ENV_NAME_RE.match(str(name)) and \
                    str(env_values.get(name) or "").strip():
                env[str(name)] = str(env_values[name])
        server = create_server(self.sidecar, {
            "name": str(draft.get("name") or "mcp-server"),
            "command": command, "args": args, "env": env,
        })
        # Installed stopped/disabled — the user tests + enables it.
        return {"installed": True, "type": "mcp", "server": server,
                "note": "Installed but not running. Use Test "
                        "connection to list its tools, then enable."}
