"""LocalBotz Plugins — Webginet Team original.

A plugin is a folder with ``plugin.json``::

    {"name": "my-plugin", "version": "1.0.0", "description": "...",
     "author": "Name",
     "tools": [{"name": "hello", "description": "...",
                "script": "tools/hello.py"}        # or "command": ["..."]
               ],
     "pages": [{"id": "main", "title": "My Plugin",
                "entry": "pages/main.html"}],
     "permissions": ["network"]}

Install from a local folder the user picks, or from a GitHub repo URL
(``https://github.com/owner/repo[/tree/branch/path]``, fetched as a
codeload zip). Every install is safety-scanned first: ``block``
findings always refuse, ``warn`` findings need ``approved=True``.

Security model:
- Plugins install disabled; tools never auto-run. Running one needs
  the plugin enabled *and* ``approved=True`` per call, executes argv
  only (no shell), in the plugin folder, with a timeout and with
  secret-looking environment variables stripped.
- No credential access: plugins asking for credentials, or code that
  harvests keys/tokens/cookies, is blocked at scan time. Official API
  keys stay in the Hub; plugins never see them.
- Zip extraction and folder copies are traversal-safe and size-capped;
  symlinks are refused.
- Plugin pages are returned as an HTML string + descriptor for the UI
  to render in a sandboxed iframe (srcDoc); rendering is the UI's call.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

MAX_FILES = 500
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_ZIP_BYTES = 20 * 1024 * 1024
MAX_PAGE_BYTES = 512 * 1024
MAX_SCAN_FILE_BYTES = 1024 * 1024
MAX_OUTPUT_CHARS = 64 * 1024
DEFAULT_TOOL_TIMEOUT = 30
MAX_TOOL_TIMEOUT = 120

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,31}$")
_KNOWN_PERMISSIONS = {
    "network", "filesystem:read", "filesystem:write", "shell",
    "clipboard", "notifications", "browser", "microphone", "camera",
}
_DANGEROUS_PERMISSIONS = {"shell", "filesystem:write", "browser"}
_TEXT_EXTS = {
    ".py", ".js", ".mjs", ".ts", ".sh", ".bash", ".ps1", ".bat", ".cmd",
    ".json", ".html", ".htm", ".txt", ".md", ".yaml", ".yml", ".toml",
    ".css", ".rb", ".php", ".pl", ".lua",
}
_SHELL_PROGRAMS = {"sh", "bash", "zsh", "fish", "cmd", "cmd.exe",
                   "powershell", "powershell.exe", "pwsh", "pwsh.exe"}
_SECRET_ENV_RE = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|PRIVATE)",
    re.IGNORECASE)


class PluginsError(ValueError):
    """Plain-words plugins failure for the user."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower())
    return slug.strip("-")[:64]


# ---------------------------------------------------------------------------
# Manifest validation
# ---------------------------------------------------------------------------

def _relative_path(value, what: str) -> str:
    path = str(value or "").strip().replace("\\", "/")
    if not path or path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise PluginsError(f"Plugin {what} must be a relative path "
                           "inside the plugin folder.")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise PluginsError(f"Plugin {what} must stay inside the "
                           "plugin folder (no '..').")
    return "/".join(parts)


def validate_manifest(manifest) -> dict:
    """Validate + normalize a plugin.json dict. Raises PluginsError."""
    if not isinstance(manifest, dict):
        raise PluginsError("plugin.json must contain a JSON object.")
    name = str(manifest.get("name") or "").strip()
    slug = slugify(name)
    if not name or not _SLUG_RE.match(slug):
        raise PluginsError(
            "plugin.json needs a 'name' (letters, numbers, dashes).")
    version = str(manifest.get("version") or "").strip()
    if not _VERSION_RE.match(version):
        raise PluginsError("plugin.json needs a 'version' like 1.0.0.")
    description = str(manifest.get("description") or "").strip()
    if not description:
        raise PluginsError("plugin.json needs a short 'description'.")
    author = manifest.get("author")
    if isinstance(author, dict):
        author = str(author.get("name") or "").strip()
    author = str(author or "").strip()
    if not author:
        raise PluginsError("plugin.json needs an 'author'.")

    raw_tools = manifest.get("tools") or []
    if not isinstance(raw_tools, list) or len(raw_tools) > 50:
        raise PluginsError("plugin.json 'tools' must be a list (max 50).")
    tools, seen = [], set()
    for entry in raw_tools:
        if not isinstance(entry, dict):
            raise PluginsError("Each plugin tool must be an object.")
        tool_name = slugify(entry.get("name") or "")
        if not _SLUG_RE.match(tool_name) or tool_name in seen:
            raise PluginsError(
                f"Plugin tool names must be unique slugs; "
                f"'{entry.get('name')}' is not usable.")
        seen.add(tool_name)
        tool = {"name": tool_name,
                "description": str(entry.get("description") or "").strip()}
        if entry.get("script"):
            script = _relative_path(entry["script"],
                                    f"tool '{tool_name}' script")
            if Path(script).suffix.lower() not in (".py", ".js", ".mjs"):
                raise PluginsError(
                    f"Tool '{tool_name}': script must be .py or .js "
                    "(shell scripts are not run).")
            tool["script"] = script
        elif entry.get("command"):
            command = entry["command"]
            if isinstance(command, str) or not isinstance(command, list) \
                    or not command or len(command) > 20 \
                    or not all(isinstance(c, str) and c for c in command):
                raise PluginsError(
                    f"Tool '{tool_name}': 'command' must be a list of "
                    "strings, e.g. [\"python\", \"tool.py\"].")
            if Path(command[0]).name.lower() in _SHELL_PROGRAMS:
                raise PluginsError(
                    f"Tool '{tool_name}': shell commands are not run; "
                    "use a .py/.js script instead.")
            tool["command"] = list(command)
        else:
            raise PluginsError(
                f"Tool '{tool_name}' needs a 'script' (.py/.js) or a "
                "'command' list.")
        tools.append(tool)

    raw_pages = manifest.get("pages") or []
    if not isinstance(raw_pages, list) or len(raw_pages) > 20:
        raise PluginsError("plugin.json 'pages' must be a list (max 20).")
    pages, seen = [], set()
    for entry in raw_pages:
        if not isinstance(entry, dict):
            raise PluginsError("Each plugin page must be an object.")
        page_id = slugify(entry.get("id") or "")
        if not _SLUG_RE.match(page_id) or page_id in seen:
            raise PluginsError(
                f"Plugin page ids must be unique slugs; "
                f"'{entry.get('id')}' is not usable.")
        seen.add(page_id)
        page = {"id": page_id,
                "title": str(entry.get("title") or page_id).strip()}
        if entry.get("entry"):
            entry_path = _relative_path(entry["entry"],
                                        f"page '{page_id}' entry")
            if Path(entry_path).suffix.lower() not in (".html", ".htm"):
                raise PluginsError(
                    f"Page '{page_id}': entry must be an .html file.")
            page["entry"] = entry_path
        pages.append(page)

    permissions = manifest.get("permissions") or []
    if not isinstance(permissions, list) \
            or not all(isinstance(p, str) for p in permissions):
        raise PluginsError("plugin.json 'permissions' must be a list "
                           "of strings.")
    permissions = [p.strip().lower() for p in permissions if p.strip()]

    return {"name": name, "slug": slug, "version": version,
            "description": description, "author": author,
            "tools": tools, "pages": pages, "permissions": permissions}


def load_manifest(plugin_dir: Path) -> dict:
    path = Path(plugin_dir) / "plugin.json"
    if not path.is_file():
        raise PluginsError(
            "No plugin.json found — a plugin folder needs one at its "
            "top level.")
    if path.stat().st_size > 256 * 1024:
        raise PluginsError("plugin.json is larger than 256 KB.")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raise PluginsError("plugin.json is not valid JSON.")
    return validate_manifest(raw)


# ---------------------------------------------------------------------------
# Safety scan
# ---------------------------------------------------------------------------

# (level, label, regex) — matched per line of text files.
_SCAN_PATTERNS = [
    ("block", "download-and-run (pipe to shell)",
     re.compile(r"\b(curl|wget)\b[^|\n]*\|\s*(sudo\s+)?(sh|bash|zsh)\b")),
    ("block", "download-and-run (PowerShell)",
     re.compile(r"(?i)(iex|invoke-expression)\b[^\n]*"
                r"(downloadstring|invoke-webrequest|iwr\b|net\.webclient)")),
    ("block", "encoded PowerShell command",
     re.compile(r"(?i)powershell(\.exe)?\b[^\n]*\s-(e|enc|encodedcommand)\b")),
    ("block", "recursive force delete of system/home paths",
     re.compile(r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\s+"
                r"(/|~|\$HOME|\*|\.\s|/etc|/usr|/var)")),
    ("block", "credential / private-key access",
     re.compile(r"(?i)(id_rsa|id_ed25519|id_ecdsa|\.aws[/\\]credentials|"
                r"\.ssh[/\\]|login data|cookies\.sqlite|"
                r"security\s+find-(generic|internet)-password|"
                r"begin\s+(rsa\s+|ec\s+|openssh\s+)?private key)")),
    ("block", "eval/exec of remote code",
     re.compile(r"\b(eval|exec)\s*\(\s*[^\n)]*"
                r"(requests\.|urllib|urlopen|fetch\s*\(|http)")),
    ("warn", "recursive force delete",
     re.compile(r"\brm\s+(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)\b")),
    ("warn", "shell execution",
     re.compile(r"(shell\s*=\s*True|os\.system\s*\(|os\.popen\s*\(|"
                r"child_process|execSync\s*\(|spawnSync\s*\()")),
    ("warn", "dynamic code evaluation",
     re.compile(r"\b(eval|exec)\s*\(")),
    ("warn", "base64 decode (possible obfuscation)",
     re.compile(r"(?i)(base64\.b64decode|atob\s*\(|frombase64string)")),
    ("warn", "privilege / permission change",
     re.compile(r"\b(sudo\s|chmod\s+(\+x|777|a\+x))")),
    ("warn", "network request",
     re.compile(r"(requests\.(get|post|put|request)\s*\(|urllib\.request|"
                r"urlopen\s*\(|\bfetch\s*\(\s*['\"]https?://|"
                r"\b(curl|wget)\s+https?://)")),
    ("warn", "environment variable access",
     re.compile(r"(os\.environ|os\.getenv|process\.env)")),
]


def scan_plugin_dir(plugin_dir: Path, manifest: dict | None = None) -> dict:
    """Scan text files for dangerous patterns.

    Returns {"level": "ok"|"warn"|"block", "findings": [{level, file,
    line, pattern, message}]}. Manifest permissions are scanned too:
    asking for credentials blocks; shell/full-write warns.
    """
    plugin_dir = Path(plugin_dir)
    findings = []

    def add(level, file, line, pattern, message):
        findings.append({"level": level, "file": file, "line": line,
                         "pattern": pattern, "message": message})

    if manifest is None:
        try:
            manifest = load_manifest(plugin_dir)
        except PluginsError:
            manifest = {}
    for perm in manifest.get("permissions") or []:
        if "credential" in perm or "password" in perm or "token" in perm:
            add("block", "plugin.json", None, "permission",
                f"Plugin asks for '{perm}' permission — plugins never "
                "get credentials.")
        elif perm in _DANGEROUS_PERMISSIONS:
            add("warn", "plugin.json", None, "permission",
                f"Plugin asks for '{perm}' permission.")
        elif perm not in _KNOWN_PERMISSIONS:
            add("warn", "plugin.json", None, "permission",
                f"Unknown permission '{perm}'.")

    files = [p for p in sorted(plugin_dir.rglob("*")) if p.is_file()]
    for path in files[:MAX_FILES]:
        rel = str(path.relative_to(plugin_dir))
        if path.is_symlink():
            add("block", rel, None, "symlink",
                "Symlinks are not allowed in plugins.")
            continue
        if path.suffix.lower() not in _TEXT_EXTS:
            continue
        if path.stat().st_size > MAX_SCAN_FILE_BYTES:
            add("warn", rel, None, "large-file",
                "Text file over 1 MB was not fully scanned.")
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for level, label, pattern in _SCAN_PATTERNS:
                if pattern.search(line):
                    add(level, rel, lineno, label,
                        f"{label}: {line.strip()[:160]}")
                    break  # one finding per line, worst pattern first
    level = ("block" if any(f["level"] == "block" for f in findings)
             else "warn" if findings else "ok")
    return {"level": level, "findings": findings}


# ---------------------------------------------------------------------------
# GitHub source parsing / fetching
# ---------------------------------------------------------------------------

def parse_github_url(url: str) -> dict:
    """https://github.com/owner/repo[.git][/tree/branch[/sub/path]].

    Branch is the first segment after /tree/ (branch names containing
    '/' need the subpath form to be unambiguous — first segment wins).
    """
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        raise PluginsError(
            "Plugin source must be a local folder or an "
            "https://github.com/owner/repo link.")
    parts = [unquote(p) for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise PluginsError(
            "GitHub plugin link needs owner and repo: "
            "https://github.com/owner/repo")
    owner, repo = parts[0], parts[1].removesuffix(".git")
    if not re.match(r"^[A-Za-z0-9_.-]+$", owner) \
            or not re.match(r"^[A-Za-z0-9_.-]+$", repo) \
            or owner in (".", "..") or repo in (".", ".."):
        raise PluginsError("That GitHub owner/repo name is not valid.")
    branch, subpath = None, ""
    if len(parts) > 2:
        if parts[2] != "tree" or len(parts) < 4:
            raise PluginsError(
                "Use https://github.com/owner/repo or "
                ".../tree/<branch>[/<folder>] for a plugin.")
        branch = parts[3]
        subpath = "/".join(parts[4:])
        if ".." in subpath.split("/"):
            raise PluginsError("Plugin folder path must not contain '..'.")
    return {"owner": owner, "repo": repo, "branch": branch,
            "subpath": subpath}


def _default_fetcher(url: str) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": "LocalBotz-Plugins/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(MAX_ZIP_BYTES + 1)
    if len(data) > MAX_ZIP_BYTES:
        raise PluginsError("Plugin download is larger than 20 MB.")
    return data


def _extract_zip_safely(data: bytes, dest: Path) -> Path:
    """Extract a GitHub codeload zip under dest; return the repo root
    (single top folder stripped). Traversal/symlinks/caps enforced."""
    if len(data) > MAX_ZIP_BYTES:
        raise PluginsError("Plugin download is larger than 20 MB.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PluginsError("Plugin download was not a valid zip file.")
    infos = [i for i in archive.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES:
        raise PluginsError(f"Plugin has more than {MAX_FILES} files.")
    if sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
        raise PluginsError("Plugin is larger than 20 MB unpacked.")
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    for info in infos:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name) \
                or ".." in name.split("/"):
            raise PluginsError(
                f"Plugin zip contains an unsafe path: {info.filename}")
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise PluginsError(
                f"Plugin zip contains a symlink: {info.filename}")
        if info.file_size > MAX_FILE_BYTES:
            raise PluginsError(
                f"Plugin file {info.filename} is larger than 10 MB.")
        target = (dest / name).resolve()
        if dest_resolved not in target.parents:
            raise PluginsError(
                f"Plugin zip contains an unsafe path: {info.filename}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(info))
    children = [p for p in dest.iterdir()]
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    return dest


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class PluginsStore:
    """Installed plugins under ``<data_dir>/plugins/<slug>/`` with
    enable/scan state in ``<data_dir>/plugins/state.json``.

    ``fetcher(url) -> bytes`` is injectable for tests; ``sidecar`` is
    kept for the parent's wiring and never called by the store.
    """

    def __init__(self, data_dir, sidecar=None, fetcher=None):
        self.data_dir = Path(data_dir)
        self.sidecar = sidecar
        self.fetcher = fetcher or _default_fetcher
        self.plugins_dir = self.data_dir / "plugins"
        self.state_path = self.plugins_dir / "state.json"

    # -- state ---------------------------------------------------------
    def _load_state(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except Exception:
            return {}

    def _save_state(self, state: dict) -> None:
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _plugin_path(self, slug: str) -> Path:
        slug = slugify(slug)
        if not _SLUG_RE.match(slug):
            raise PluginsError(f"Unknown plugin '{slug}'.")
        return self.plugins_dir / slug

    def _require(self, slug: str):
        path = self._plugin_path(slug)
        if not (path / "plugin.json").is_file():
            raise PluginsError(f"Plugin '{slugify(slug)}' is not installed.")
        return path, load_manifest(path)

    # -- inspect -------------------------------------------------------
    def list_plugins(self) -> list[dict]:
        state = self._load_state()
        out = []
        if self.plugins_dir.is_dir():
            for path in sorted(self.plugins_dir.iterdir()):
                if not path.is_dir() \
                        or not (path / "plugin.json").is_file():
                    continue
                try:
                    manifest = load_manifest(path)
                except PluginsError as exc:
                    out.append({"slug": path.name, "enabled": False,
                                "error": str(exc), "manifest": None,
                                "scan": {"level": "block",
                                         "findings": []},
                                "path": str(path)})
                    continue
                entry = state.get(path.name) or {}
                scan = entry.get("scan") or scan_plugin_dir(path, manifest)
                out.append({
                    "slug": path.name, "manifest": manifest,
                    "enabled": bool(entry.get("enabled")),
                    "scan": {"level": scan.get("level", "ok"),
                             "findings": scan.get("findings", [])},
                    "source": entry.get("source"),
                    "installed_at": entry.get("installed_at"),
                    "path": str(path),
                })
        return out

    def get_plugin(self, slug: str) -> dict:
        for row in self.list_plugins():
            if row["slug"] == slugify(slug):
                return row
        raise PluginsError(f"Plugin '{slugify(slug)}' is not installed.")

    # -- install -------------------------------------------------------
    def _check_source_tree(self, source: Path) -> None:
        files = []
        for path in source.rglob("*"):
            if ".git" in path.parts or "__pycache__" in path.parts:
                continue
            if path.is_symlink():
                raise PluginsError(
                    "Plugin contains a symlink; symlinks are not "
                    "installed.")
            if path.is_file():
                files.append(path)
        if len(files) > MAX_FILES:
            raise PluginsError(f"Plugin has more than {MAX_FILES} files.")
        total = 0
        for path in files:
            size = path.stat().st_size
            if size > MAX_FILE_BYTES:
                raise PluginsError(
                    f"Plugin file {path.name} is larger than 10 MB.")
            total += size
        if total > MAX_TOTAL_BYTES:
            raise PluginsError("Plugin is larger than 20 MB.")

    def _stage_and_install(self, source: Path, source_label: str,
                           approved: bool, overwrite: bool) -> dict:
        manifest = load_manifest(source)
        # Referenced scripts/pages must exist inside the plugin.
        for tool in manifest["tools"]:
            if tool.get("script") \
                    and not (source / tool["script"]).is_file():
                raise PluginsError(
                    f"Tool '{tool['name']}' script {tool['script']} "
                    "is missing from the plugin.")
        for page in manifest["pages"]:
            if page.get("entry") \
                    and not (source / page["entry"]).is_file():
                raise PluginsError(
                    f"Page '{page['id']}' entry {page['entry']} is "
                    "missing from the plugin.")
        self._check_source_tree(source)
        scan = scan_plugin_dir(source, manifest)
        if scan["level"] == "block":
            first = scan["findings"][0]["message"] if scan["findings"] \
                else "blocked by safety scan"
            raise PluginsError(
                f"Plugin blocked by safety scan: {first}")
        if scan["level"] == "warn" and not approved:
            raise PluginsError(
                "Plugin safety scan has warnings — review them and "
                "install again with approval to continue. "
                f"({len(scan['findings'])} finding(s), first: "
                f"{scan['findings'][0]['message']})")

        slug = manifest["slug"]
        dest = self.plugins_dir / slug
        if dest.exists() and not overwrite:
            raise PluginsError(
                f"Plugin '{slug}' is already installed. Remove it "
                "first, or install with overwrite to replace it.")
        self.plugins_dir.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".staging-{slug}-",
                                        dir=str(self.plugins_dir)))
        try:
            shutil.copytree(
                source, staging, dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(".git", "__pycache__",
                                              "node_modules"))
            trash = None
            if dest.exists():
                trash = Path(tempfile.mkdtemp(
                    prefix=f".old-{slug}-", dir=str(self.plugins_dir)))
                trash.rmdir()
                os.replace(dest, trash)
            try:
                os.replace(staging, dest)
            except BaseException:
                if trash is not None and trash.exists() \
                        and not dest.exists():
                    os.replace(trash, dest)
                raise
            if trash is not None:
                shutil.rmtree(trash, ignore_errors=True)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

        state = self._load_state()
        previous = state.get(slug) or {}
        state[slug] = {
            "enabled": bool(previous.get("enabled")) and overwrite,
            "source": source_label, "installed_at": _now_iso(),
            "scan": scan,
        }
        self._save_state(state)
        return {"ok": True, "slug": slug, "manifest": manifest,
                "enabled": state[slug]["enabled"], "scan": scan,
                "source": source_label, "path": str(dest)}

    def install_from_local(self, folder, approved: bool = False,
                           overwrite: bool = False) -> dict:
        source = Path(folder).expanduser()
        if not source.is_dir():
            raise PluginsError(
                f"Plugin folder not found: {folder}")
        return self._stage_and_install(
            source.resolve(), f"local:{source}", approved, overwrite)

    def _download_github(self, parsed: dict) -> tuple[bytes, str]:
        branches = [parsed["branch"]] if parsed["branch"] \
            else ["main", "master"]
        last_error = None
        for branch in branches:
            url = (f"https://codeload.github.com/{parsed['owner']}/"
                   f"{parsed['repo']}/zip/refs/heads/{branch}")
            try:
                return self.fetcher(url), branch
            except PluginsError:
                raise
            except Exception as exc:  # try master when main is absent
                last_error = exc
        raise PluginsError(
            f"Could not download {parsed['owner']}/{parsed['repo']} "
            f"from GitHub ({last_error}). Check the link and branch.")

    def install_from_github(self, url: str, approved: bool = False,
                            overwrite: bool = False) -> dict:
        parsed = parse_github_url(url)
        data, branch = self._download_github(parsed)
        with tempfile.TemporaryDirectory(
                prefix="localbotz-plugin-") as tmp:
            root = _extract_zip_safely(data, Path(tmp) / "extract")
            source = root / parsed["subpath"] if parsed["subpath"] \
                else root
            if not source.is_dir():
                raise PluginsError(
                    f"Folder '{parsed['subpath']}' not found in "
                    f"{parsed['owner']}/{parsed['repo']}@{branch}.")
            return self._stage_and_install(
                source, f"github:{parsed['owner']}/{parsed['repo']}"
                        f"@{branch}"
                        + (f"/{parsed['subpath']}"
                           if parsed["subpath"] else ""),
                approved, overwrite)

    def install(self, source: str, approved: bool = False,
                overwrite: bool = False) -> dict:
        """Install from a local folder path or a GitHub URL."""
        if str(source).strip().lower().startswith("https://github.com/"):
            return self.install_from_github(source, approved, overwrite)
        return self.install_from_local(source, approved, overwrite)

    def preview_install(self, source: str) -> dict:
        """Manifest + safety scan without installing (for the UI to
        show warnings before the user approves)."""
        if str(source).strip().lower().startswith("https://github.com/"):
            parsed = parse_github_url(source)
            data, branch = self._download_github(parsed)
            with tempfile.TemporaryDirectory(
                    prefix="localbotz-plugin-") as tmp:
                root = _extract_zip_safely(data, Path(tmp) / "extract")
                folder = root / parsed["subpath"] \
                    if parsed["subpath"] else root
                if not folder.is_dir():
                    raise PluginsError(
                        f"Folder '{parsed['subpath']}' not found in "
                        "that repo.")
                manifest = load_manifest(folder)
                return {"manifest": manifest,
                        "scan": scan_plugin_dir(folder, manifest),
                        "source": f"github:{parsed['owner']}/"
                                  f"{parsed['repo']}@{branch}"}
        folder = Path(source).expanduser()
        if not folder.is_dir():
            raise PluginsError(f"Plugin folder not found: {source}")
        manifest = load_manifest(folder)
        return {"manifest": manifest,
                "scan": scan_plugin_dir(folder, manifest),
                "source": f"local:{folder}"}

    # -- enable / disable / remove --------------------------------------
    def set_enabled(self, slug: str, enabled: bool) -> dict:
        path, manifest = self._require(slug)
        state = self._load_state()
        entry = state.setdefault(path.name, {})
        entry["enabled"] = bool(enabled)
        self._save_state(state)
        return {"ok": True, "slug": path.name,
                "enabled": bool(enabled), "manifest": manifest}

    def enable(self, slug: str) -> dict:
        return self.set_enabled(slug, True)

    def disable(self, slug: str) -> dict:
        return self.set_enabled(slug, False)

    def remove(self, slug: str, confirm: bool = False) -> dict:
        path, _ = self._require(slug)
        if not confirm:
            raise PluginsError(
                f"Removing plugin '{path.name}' deletes its folder — "
                "confirm to continue.")
        shutil.rmtree(path)
        state = self._load_state()
        state.pop(path.name, None)
        self._save_state(state)
        return {"ok": True, "slug": path.name, "removed": True}

    # -- tools -----------------------------------------------------------
    def run_plugin_tool(self, slug: str, tool_name: str, args=None,
                        approved: bool = False,
                        timeout: int = DEFAULT_TOOL_TIMEOUT) -> dict:
        """Run one plugin tool. Never auto-runs: plugin must be
        enabled and this call approved. argv only, no shell."""
        path, manifest = self._require(slug)
        state = self._load_state().get(path.name) or {}
        if not state.get("enabled"):
            raise PluginsError(
                f"Plugin '{path.name}' is disabled — enable it first.")
        if not approved:
            raise PluginsError(
                f"Running plugin tool '{tool_name}' needs your "
                "approval for this run.")
        tool = next((t for t in manifest["tools"]
                     if t["name"] == slugify(tool_name)), None)
        if tool is None:
            raise PluginsError(
                f"Plugin '{path.name}' has no tool '{tool_name}'.")
        args = list(args or [])
        if len(args) > 50 or not all(
                isinstance(a, str) and "\x00" not in a for a in args):
            raise PluginsError("Tool arguments must be short strings.")
        if tool.get("script"):
            script = (path / tool["script"]).resolve()
            if path.resolve() not in script.parents \
                    or not script.is_file():
                raise PluginsError(
                    f"Tool '{tool['name']}' script is missing.")
            if script.suffix.lower() == ".py":
                argv = [sys.executable, str(script), *args]
            else:
                node = shutil.which("node")
                if not node:
                    raise PluginsError(
                        "Node.js is not installed, so this plugin's "
                        "JavaScript tool cannot run.")
                argv = [node, str(script), *args]
        else:
            argv = [*tool["command"], *args]
            if Path(argv[0]).name.lower() in _SHELL_PROGRAMS:
                raise PluginsError("Shell commands are not run.")
        timeout = max(1, min(int(timeout or DEFAULT_TOOL_TIMEOUT),
                             MAX_TOOL_TIMEOUT))
        env = {k: v for k, v in os.environ.items()
               if not _SECRET_ENV_RE.search(k)}
        started = time.time()
        try:
            proc = subprocess.run(
                argv, cwd=str(path), env=env, shell=False,
                capture_output=True, text=True, timeout=timeout)
            return {"ok": proc.returncode == 0, "slug": path.name,
                    "tool": tool["name"], "exit_code": proc.returncode,
                    "stdout": (proc.stdout or "")[:MAX_OUTPUT_CHARS],
                    "stderr": (proc.stderr or "")[:MAX_OUTPUT_CHARS],
                    "timed_out": False,
                    "duration_ms": int((time.time() - started) * 1000)}
        except subprocess.TimeoutExpired as exc:
            return {"ok": False, "slug": path.name,
                    "tool": tool["name"], "exit_code": None,
                    "stdout": (exc.stdout or "")[:MAX_OUTPUT_CHARS]
                    if isinstance(exc.stdout, str) else "",
                    "stderr": (exc.stderr or "")[:MAX_OUTPUT_CHARS]
                    if isinstance(exc.stderr, str) else "",
                    "timed_out": True,
                    "duration_ms": int((time.time() - started) * 1000)}
        except OSError as exc:
            raise PluginsError(
                f"Could not run plugin tool '{tool['name']}': {exc}")

    # -- pages -----------------------------------------------------------
    def get_plugin_page(self, slug: str, page_id: str) -> dict:
        """Page descriptor + HTML for a sandboxed iframe srcDoc.
        Enabled plugins only; HTML entry only; size-capped."""
        path, manifest = self._require(slug)
        state = self._load_state().get(path.name) or {}
        if not state.get("enabled"):
            raise PluginsError(
                f"Plugin '{path.name}' is disabled — enable it first.")
        page = next((p for p in manifest["pages"]
                     if p["id"] == slugify(page_id)), None)
        if page is None:
            raise PluginsError(
                f"Plugin '{path.name}' has no page '{page_id}'.")
        if not page.get("entry"):
            return {"slug": path.name, "page": page,
                    "entry_path": None, "html": None, "size_bytes": 0,
                    "sandbox": "allow-scripts"}
        entry = (path / page["entry"]).resolve()
        if path.resolve() not in entry.parents or not entry.is_file():
            raise PluginsError(
                f"Page '{page['id']}' entry file is missing.")
        if entry.suffix.lower() not in (".html", ".htm"):
            raise PluginsError("Plugin page entry must be HTML.")
        size = entry.stat().st_size
        if size > MAX_PAGE_BYTES:
            raise PluginsError("Plugin page is larger than 512 KB.")
        return {"slug": path.name, "page": page,
                "entry_path": str(entry),
                "html": entry.read_text(encoding="utf-8",
                                        errors="ignore"),
                "size_bytes": size, "sandbox": "allow-scripts"}
