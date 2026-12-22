"""Optional Lightpanda browser engine — external process only.

Lightpanda is AGPL-3.0. LocalBotz never bundles it and copies no
code: when the user installs the `lightpanda` binary themselves
(PATH or <data_dir>/engines/), this module runs it as a separate
process over its public CLI / CDP / MCP interfaces, with telemetry
disabled and robots.txt obeyed by default.

Engines for the Browser Agent:
  builtin   — LocalBotz fetch/extract (browser_agent.py)
  lightpanda— user-installed Lightpanda (serve CDP, fetch dump,
              MCP goto/tree/click/fill/extract, sessions)
  chrome    — user Chrome/Edge already running with
              --remote-debugging-port (CDP over 127.0.0.1)

Record/replay: agent sessions save their steps as a script;
replaying runs the same steps deterministically (no model).
Benchmark: measured locally when the binary exists, otherwise a
clearly labelled vendor claim — never presented as measured.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

RELEASES_URL = "https://github.com/lightpanda-io/browser/releases"
DOCS_URL = "https://lightpanda.io/docs"
DUMP_KINDS = ("html", "markdown", "structured_data", "png", "pdf")
# structured_data is served by Lightpanda's semantic tree dump.
_DUMP_FLAG = {"html": "html", "markdown": "markdown",
              "structured_data": "semantic_tree",
              "png": "png", "pdf": "pdf"}
ENGINES = ("builtin", "lightpanda", "chrome")
MCP_TOOLS = ("goto", "tree", "click", "fill", "extract")


class LightpandaError(ValueError):
    pass


def telemetry_env(base=None) -> dict:
    env = dict(base if base is not None else os.environ)
    env["LIGHTPANDA_DISABLE_TELEMETRY"] = "true"
    env["LIGHTPANDA_DISABLE_CORE_DUMP"] = "1"
    return env


def _clean_url(url) -> str:
    url = str(url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LightpandaError(
            "Give a full http(s) URL, e.g. https://example.com")
    return url


def build_fetch_command(binary, url, dump="markdown",
                        obey_robots=True) -> list:
    if dump not in DUMP_KINDS:
        raise LightpandaError(
            f"Dump must be one of: {', '.join(DUMP_KINDS)}")
    cmd = [str(binary), "fetch", "--dump", _DUMP_FLAG[dump],
           "--log-level", "error"]
    if obey_robots:
        cmd.append("--obey-robots")
    cmd.append(_clean_url(url))
    return cmd


def build_serve_command(binary, port=9222, obey_robots=True) -> list:
    cmd = [str(binary), "serve", "--host", "127.0.0.1",
           "--port", str(int(port)), "--log-level", "error"]
    if obey_robots:
        cmd.append("--obey-robots")
    return cmd


def build_mcp_command(binary, obey_robots=True) -> list:
    cmd = [str(binary), "mcp", "--log-level", "error"]
    if obey_robots:
        cmd.append("--obey-robots")
    return cmd


def parse_dump(dump, raw) -> dict:
    """Normalise `lightpanda fetch --dump …` stdout."""
    if dump not in DUMP_KINDS:
        raise LightpandaError(
            f"Dump must be one of: {', '.join(DUMP_KINDS)}")
    if isinstance(raw, str):
        raw = raw.encode()
    raw = raw or b""
    if dump in ("png", "pdf"):
        return {"kind": dump, "size": len(raw),
                "base64": base64.b64encode(raw).decode(),
                "text": ""}
    text = raw.decode("utf-8", "replace").strip()
    result = {"kind": dump, "size": len(raw), "text": text[:200_000]}
    if dump == "structured_data":
        try:
            result["data"] = json.loads(text)
            result["text"] = ""
        except ValueError:
            result["data"] = None
            result["note"] = ("Semantic tree returned as text "
                              "(not JSON) by this version.")
    return result


def find_binary(data_dir, which_fn=None) -> str | None:
    which = which_fn or shutil.which
    found = which("lightpanda")
    if found:
        return found
    engines = Path(data_dir) / "engines"
    for name in ("lightpanda", "lightpanda.exe"):
        candidate = engines / name
        if candidate.is_file():
            return str(candidate)
    return None


def install_guidance() -> dict:
    system = platform.system()
    windows = system == "Windows"
    return {
        "releases_url": RELEASES_URL,
        "docs_url": DOCS_URL,
        "license": "AGPL-3.0 (separate user-installed process; "
                   "LocalBotz does not bundle it)",
        "windows_note": (
            "Lightpanda does not ship a native Windows build. On "
            "Windows, run it inside WSL2 (Ubuntu) and keep the CDP "
            "port on 127.0.0.1, or use the Docker image "
            "lightpanda/browser with -p 127.0.0.1:9222:9222. "
            "The built-in fetch engine and Chrome/Edge CDP work "
            "natively on Windows."
            if windows else
            "On Windows there is no native build — WSL2 or Docker "
            "is the honest route; Linux/macOS use the release "
            "binary directly."),
        "steps": [
            "Open the official Lightpanda releases page (button "
            "below) and download the build for your system.",
            "Put the `lightpanda` binary on your PATH, or into "
            "LocalBotz's app-data `engines` folder.",
            "Come back here — LocalBotz detects it and shows the "
            "version. Telemetry is disabled on every run and "
            "robots.txt is obeyed by default.",
        ],
    }


class McpClient:
    """Minimal MCP stdio JSON-RPC client for `lightpanda mcp`.
    Transport injectable for tests: send(dict)->dict response."""

    def __init__(self, binary=None, obey_robots=True,
                 transport=None, popen_fn=None):
        self._transport = transport
        self._proc = None
        self._id = 0
        self._lock = threading.Lock()
        if transport is None:
            if not binary:
                raise LightpandaError(
                    "Lightpanda is not installed yet. See the "
                    "install guidance, then retry.")
            popen = popen_fn or subprocess.Popen
            self._proc = popen(
                build_mcp_command(binary, obey_robots),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=telemetry_env(),
                text=True, encoding="utf-8")

    def _request(self, method, params=None):
        with self._lock:
            self._id += 1
            request = {"jsonrpc": "2.0", "id": self._id,
                       "method": method, "params": params or {}}
            if self._transport is not None:
                response = self._transport(request)
            else:
                self._proc.stdin.write(json.dumps(request) + "\n")
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if not line:
                    raise LightpandaError(
                        "Lightpanda MCP process closed "
                        "unexpectedly.")
                response = json.loads(line)
        if isinstance(response, dict) and response.get("error"):
            raise LightpandaError(
                "Lightpanda MCP error: "
                + str(response["error"].get("message")
                      or response["error"])[:300])
        return (response or {}).get("result") or {}

    def initialize(self):
        result = self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "localbotz",
                           "version": "2.0.0"}})
        return result

    def call_tool(self, name, arguments=None):
        if name not in MCP_TOOLS + ("session_new", "session_list",
                                    "session_close"):
            raise LightpandaError(f"Unknown browser tool: {name}")
        result = self._request("tools/call", {
            "name": name, "arguments": arguments or {}})
        content = result.get("content") or []
        text = "\n".join(str(c.get("text") or "")
                         for c in content
                         if isinstance(c, dict)).strip()
        return {"tool": name, "text": text[:50_000],
                "is_error": bool(result.get("isError")),
                "structured": result.get("structuredContent")}

    def close(self):
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


class CdpClient:
    """Minimal Chrome DevTools Protocol client over a loopback
    WebSocket (no TLS — 127.0.0.1 only). Transport injectable:
    send(method, params)->result dict."""

    def __init__(self, ws_url=None, transport=None):
        self._transport = transport
        self._sock = None
        self._id = 0
        if transport is None:
            if not ws_url:
                raise LightpandaError(
                    "No CDP endpoint. Start Chrome/Edge with "
                    "--remote-debugging-port=9222 first.")
            self._connect(ws_url)

    def _connect(self, ws_url):
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.hostname not in ("127.0.0.1", "localhost"):
            raise LightpandaError(
                "CDP is loopback-only in LocalBotz "
                "(127.0.0.1).")
        port = parsed.port or 9222
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        sock = socket.create_connection(("127.0.0.1", port),
                                        timeout=10)
        sock.sendall((
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                raise LightpandaError("CDP handshake failed.")
            response += chunk
        if b" 101" not in response.split(b"\r\n", 1)[0]:
            raise LightpandaError(
                "CDP handshake refused: "
                + response.split(b"\r\n", 1)[0].decode(
                    "utf-8", "replace"))
        self._sock = sock
        self._buffer = response.split(b"\r\n\r\n", 1)[1]

    def _send_frame(self, payload: bytes):
        mask = secrets.token_bytes(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        header += mask
        masked = bytes(b ^ mask[i % 4]
                       for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _recv_exact(self, count):
        while len(self._buffer) < count:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise LightpandaError("CDP connection closed.")
            self._buffer += chunk
        out, self._buffer = self._buffer[:count], \
            self._buffer[count:]
        return out

    def _recv_message(self) -> str:
        parts = []
        while True:
            first, second = self._recv_exact(2)
            fin, opcode = first & 0x80, first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(
                    ">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(
                    ">Q", self._recv_exact(8))[0]
            payload = self._recv_exact(length) if length else b""
            if opcode == 9:  # ping -> pong
                continue
            parts.append(payload)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def call(self, method, params=None):
        if self._transport is not None:
            return self._transport(method, params or {})
        self._id += 1
        request_id = self._id
        self._send_frame(json.dumps({
            "id": request_id, "method": method,
            "params": params or {}}).encode())
        while True:
            message = json.loads(self._recv_message())
            if message.get("id") == request_id:
                if message.get("error"):
                    raise LightpandaError(
                        "CDP error: " + str(
                            message["error"].get("message")
                            or message["error"])[:300])
                return message.get("result") or {}

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True})
        value = (result.get("result") or {}).get("value")
        return value

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


class BrowserEngines:
    """Engine picker state + Lightpanda/Chrome execution."""

    def __init__(self, data_dir, which_fn=None, runner=None,
                 popen_fn=None, mcp_factory=None,
                 cdp_transport=None, probe_fn=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "browser_agent"
        self.root.mkdir(parents=True, exist_ok=True)
        self._which = which_fn
        self._runner = runner
        self._popen = popen_fn
        self._mcp_factory = mcp_factory
        self._cdp_transport = cdp_transport
        self._probe = probe_fn
        self._serve_proc = None
        self._sessions = {}

    # -- settings -----------------------------------------------------
    def settings(self) -> dict:
        path = self.root / "engines.json"
        stored = {}
        if path.is_file():
            try:
                stored = json.loads(path.read_text(
                    encoding="utf-8"))
            except (OSError, ValueError):
                stored = {}
        return {
            "engine": stored.get("engine")
            if stored.get("engine") in ENGINES else "builtin",
            "obey_robots": stored.get("obey_robots", True)
            is not False,
            "lightpanda_port": int(
                stored.get("lightpanda_port") or 9222),
            "chrome_port": int(stored.get("chrome_port") or 9222),
        }

    def update_settings(self, patch) -> dict:
        current = self.settings()
        patch = patch or {}
        if "engine" in patch:
            if patch["engine"] not in ENGINES:
                raise LightpandaError(
                    "Engine must be builtin, lightpanda or chrome.")
            current["engine"] = patch["engine"]
        if "obey_robots" in patch:
            current["obey_robots"] = bool(patch["obey_robots"])
        for key in ("lightpanda_port", "chrome_port"):
            if key in patch:
                port = int(patch[key])
                if not 1024 <= port <= 65535:
                    raise LightpandaError(
                        "Port must be between 1024 and 65535.")
                current[key] = port
        (self.root / "engines.json").write_text(
            json.dumps(current, indent=1), encoding="utf-8")
        return current

    # -- detection ------------------------------------------------------
    def _run(self, cmd, timeout=60):
        if self._runner is not None:
            return self._runner(cmd, timeout)
        return subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            env=telemetry_env())

    def detect(self) -> dict:
        binary = find_binary(self.data_dir, self._which)
        version = ""
        if binary:
            for args in (["--version"], ["version"]):
                try:
                    result = self._run([binary] + args, timeout=10)
                    out = (getattr(result, "stdout", b"") or b"")
                    if isinstance(out, bytes):
                        out = out.decode("utf-8", "replace")
                    match = re.search(r"\d+\.\d+(?:\.\d+)?",
                                      str(out))
                    if match:
                        version = match.group(0)
                        break
                except Exception:
                    continue
        chrome = self._probe_cdp(self.settings()["chrome_port"])
        return {
            "settings": self.settings(),
            "lightpanda": {
                "installed": bool(binary), "path": binary or "",
                "version": version,
                "serving": self._serve_proc is not None
                and self._serve_proc.poll() is None,
                "guidance": install_guidance(),
            },
            "chrome": {
                "cdp_answering": bool(chrome),
                "browser": (chrome or {}).get("Browser", ""),
                "note": ("Chrome/Edge must already be running "
                         "with --remote-debugging-port=9222; "
                         "LocalBotz never launches your browser "
                         "or reads its profile."),
            },
            "builtin": {"installed": True,
                        "note": "Fetch + extract, no JavaScript."},
        }

    def _probe_cdp(self, port):
        if self._probe is not None:
            return self._probe(port)
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{int(port)}/json/version")
            with urllib.request.urlopen(req, timeout=0.5) as resp:
                data = json.loads(resp.read(65536).decode(
                    "utf-8", "replace"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _binary_or_raise(self):
        binary = find_binary(self.data_dir, self._which)
        if not binary:
            raise LightpandaError(
                "Lightpanda is not installed. Download it from "
                "the official releases page (install guidance "
                "in Browser Agent → Engine), put it on PATH or "
                "in the app-data engines folder, then retry. "
                "On Windows use WSL2 or Docker.")
        return binary

    # -- serve (CDP) ------------------------------------------------------
    def start_serve(self) -> dict:
        binary = self._binary_or_raise()
        settings = self.settings()
        if self._serve_proc is not None \
                and self._serve_proc.poll() is None:
            return {"serving": True,
                    "port": settings["lightpanda_port"],
                    "note": "Already running."}
        cmd = build_serve_command(
            binary, settings["lightpanda_port"],
            settings["obey_robots"])
        popen = self._popen or subprocess.Popen
        self._serve_proc = popen(
            cmd, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=telemetry_env())
        return {"serving": True,
                "port": settings["lightpanda_port"],
                "cdp_url": "http://127.0.0.1:"
                           f"{settings['lightpanda_port']}",
                "command": " ".join(cmd),
                "note": "CDP on 127.0.0.1 only (no auth on the "
                        "endpoint — never expose the port)."}

    def stop_serve(self) -> dict:
        if self._serve_proc is not None:
            try:
                self._serve_proc.terminate()
                self._serve_proc.wait(timeout=3)
            except Exception:
                try:
                    self._serve_proc.kill()
                except Exception:
                    pass
            self._serve_proc = None
        return {"serving": False}

    # -- fetch dump ---------------------------------------------------------
    def fetch_dump(self, url, dump="markdown") -> dict:
        binary = self._binary_or_raise()
        settings = self.settings()
        cmd = build_fetch_command(binary, url, dump,
                                  settings["obey_robots"])
        started = time.monotonic()
        result = self._run(cmd, timeout=120)
        elapsed = time.monotonic() - started
        returncode = getattr(result, "returncode", 0)
        if returncode:
            err = getattr(result, "stderr", b"") or b""
            if isinstance(err, bytes):
                err = err.decode("utf-8", "replace")
            raise LightpandaError(
                "Lightpanda fetch failed: "
                + (str(err).strip()[:300]
                   or f"exit code {returncode}"))
        parsed = parse_dump(dump, getattr(result, "stdout", b""))
        parsed.update({"url": _clean_url(url),
                       "obey_robots": settings["obey_robots"],
                       "seconds": round(elapsed, 3),
                       "command": " ".join(cmd)})
        return parsed

    # -- agent task via MCP / CDP --------------------------------------------
    def _mcp_client(self):
        if self._mcp_factory is not None:
            return self._mcp_factory()
        client = McpClient(self._binary_or_raise(),
                           self.settings()["obey_robots"],
                           popen_fn=self._popen)
        client.initialize()
        return client

    def agent_task(self, steps, engine=None, record_name="") -> dict:
        """Run steps [{tool, url|selector|value|text}] in an
        isolated session. Tools: goto/tree/click/fill/extract."""
        engine = engine or self.settings()["engine"]
        steps = [s for s in (steps or []) if isinstance(s, dict)]
        if not steps:
            raise LightpandaError(
                "Give at least one step, e.g. goto a URL then "
                "extract.")
        for step in steps:
            if step.get("tool") not in MCP_TOOLS:
                raise LightpandaError(
                    "Step tool must be goto, tree, click, fill "
                    "or extract.")
        session_id = "sess_" + uuid.uuid4().hex[:10]
        results = []
        if engine == "lightpanda":
            client = self._mcp_client()
            try:
                for step in steps:
                    args = {k: v for k, v in step.items()
                            if k != "tool"}
                    if step["tool"] == "goto":
                        args["url"] = _clean_url(args.get("url"))
                    results.append(client.call_tool(
                        step["tool"], args))
            finally:
                client.close()
        elif engine == "chrome":
            results = self._chrome_steps(steps)
        else:
            raise LightpandaError(
                "The built-in fetch engine cannot click/fill. "
                "Pick Lightpanda or Chrome/Edge CDP for agent "
                "tasks, or use a fetch task.")
        record = {
            "session_id": session_id, "engine": engine,
            "steps": steps, "results": results,
            "obey_robots": self.settings()["obey_robots"],
            "at": datetime.now(timezone.utc).isoformat(
                timespec="seconds")}
        self._sessions[session_id] = record
        if record_name:
            record["script"] = self.save_script(
                record_name, steps, engine)
        return record

    def _chrome_steps(self, steps) -> list:
        port = self.settings()["chrome_port"]
        if self._cdp_transport is not None:
            client = CdpClient(transport=self._cdp_transport)
        else:
            info = self._probe_cdp(port)
            ws_url = (info or {}).get("webSocketDebuggerUrl")
            if not ws_url:
                raise LightpandaError(
                    "Chrome/Edge CDP is not answering on "
                    f"127.0.0.1:{port}. Start the browser with "
                    f"--remote-debugging-port={port} first.")
            client = CdpClient(ws_url)
        results = []
        try:
            client.call("Page.enable")
            for step in steps:
                tool = step["tool"]
                if tool == "goto":
                    client.call("Page.navigate",
                                {"url": _clean_url(
                                    step.get("url"))})
                    time.sleep(0.5)
                    text = client.evaluate(
                        "document.title") or ""
                elif tool == "tree":
                    text = client.evaluate(
                        "document.body ? document.body.innerText"
                        ".slice(0,20000) : ''") or ""
                elif tool == "click":
                    selector = json.dumps(step.get("selector")
                                          or "")
                    text = client.evaluate(
                        f"(()=>{{const el=document.querySelector"
                        f"({selector}); if(!el) return 'not "
                        f"found'; el.click(); return 'clicked';}}"
                        f")()") or ""
                elif tool == "fill":
                    selector = json.dumps(step.get("selector")
                                          or "")
                    value = json.dumps(step.get("value") or "")
                    text = client.evaluate(
                        f"(()=>{{const el=document.querySelector"
                        f"({selector}); if(!el) return 'not "
                        f"found'; el.focus(); el.value={value}; "
                        f"el.dispatchEvent(new Event('input',"
                        f"{{bubbles:true}})); return 'filled';}}"
                        f")()") or ""
                else:  # extract
                    selector = step.get("selector")
                    if selector:
                        text = client.evaluate(
                            "(()=>{const el=document."
                            "querySelector("
                            + json.dumps(selector)
                            + "); return el ? el.innerText : "
                              "'not found';})()") or ""
                    else:
                        text = client.evaluate(
                            "document.body ? document.body."
                            "innerText.slice(0,50000) : ''") or ""
                results.append({"tool": tool,
                                "text": str(text)[:50_000],
                                "is_error": text == "not found"})
        finally:
            client.close()
        return results

    # -- record / replay -------------------------------------------------------
    def _scripts_dir(self) -> Path:
        folder = self.root / "scripts"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def save_script(self, name, steps, engine="lightpanda") -> dict:
        slug = re.sub(r"[^a-z0-9_-]+", "-",
                      str(name or "").lower()).strip("-")[:60]
        if not slug:
            raise LightpandaError("Name the script.")
        payload = {"name": slug, "engine": engine, "steps": steps,
                   "saved_at": datetime.now(
                       timezone.utc).isoformat(timespec="seconds")}
        (self._scripts_dir() / f"{slug}.json").write_text(
            json.dumps(payload, indent=1), encoding="utf-8")
        return {"name": slug, "steps": len(steps)}

    def list_scripts(self) -> list:
        out = []
        for path in sorted(self._scripts_dir().glob("*.json")):
            try:
                data = json.loads(path.read_text(
                    encoding="utf-8"))
                out.append({"name": data.get("name"),
                            "engine": data.get("engine"),
                            "steps": len(data.get("steps") or []),
                            "saved_at": data.get("saved_at")})
            except (OSError, ValueError):
                continue
        return out

    def replay_script(self, name) -> dict:
        slug = re.sub(r"[^a-z0-9_-]+", "-",
                      str(name or "").lower()).strip("-")
        path = self._scripts_dir() / f"{slug}.json"
        if not path.is_file():
            raise LightpandaError(f"Script not found: {name}")
        data = json.loads(path.read_text(encoding="utf-8"))
        result = self.agent_task(data.get("steps") or [],
                                 engine=data.get("engine"))
        result["replayed"] = slug
        result["deterministic"] = True
        return result

    # -- benchmark ----------------------------------------------------------------
    def benchmark(self, urls=None) -> dict:
        binary = find_binary(self.data_dir, self._which)
        if not binary:
            return {
                "measured": False,
                "label": "Vendor claim — not measured on this "
                         "machine (Lightpanda is not installed).",
                "claim": "Lightpanda reports substantially "
                         "faster page loads and much lower memory "
                         "use than headless Chrome for agent/"
                         "scraping workloads. Install it and run "
                         "this benchmark to measure your machine.",
                "guidance": install_guidance()}
        urls = [u for u in (urls or ["https://example.com"])
                if str(u).strip()][:5]
        started = time.monotonic()
        sizes = []
        for url in urls:
            result = self.fetch_dump(url, "markdown")
            sizes.append(result["size"])
        elapsed = max(time.monotonic() - started, 0.001)
        memory_mb = None
        try:
            import resource
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            memory_mb = round(usage.ru_maxrss / 1024, 1)
        except Exception:
            memory_mb = None
        return {
            "measured": True,
            "label": "Measured locally just now (Lightpanda "
                     "fetch, markdown dump).",
            "pages": len(urls), "seconds": round(elapsed, 3),
            "pages_per_second": round(len(urls) / elapsed, 2),
            "child_peak_memory_mb": memory_mb,
            "memory_note": "Peak RSS of child processes so far "
                           "this session (approximate). Chrome "
                           "comparison needs a CDP Chrome run — "
                           "not measured here.",
            "output_bytes": sizes}
