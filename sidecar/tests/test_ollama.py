"""Ollama + sessions tests — run the sidecar against a mock Ollama
server (stdlib only) on a temp data dir, plus the real "not running"
case (Ollama pointed at a dead port).

Run:  python3 -m pytest sidecar/tests/test_ollama.py -v
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TOKEN = "test-ollama-token"
BASE = None  # sidecar under test
MOCK_PORT = None

# Mutable mock state, reset per test.
MOCK = {
    "models": [
        {"name": "qwen2.5:0.5b", "size": 397_000_000,
         "modified_at": "2026-11-15T00:00:00Z", "details": {"parameter_size": "0.5B"}},
        {"name": "qwen2.5:7b", "size": 4_700_000_000,
         "modified_at": "2026-11-15T00:00:00Z", "details": {"parameter_size": "7B"}},
    ],
    "chat_reply": "Hello from the mock model. This is a streamed reply.",
    "chat_delay": 0.0,   # seconds between tokens; >0 for the abort test
    "deleted": [],
    "pull_events": [
        {"status": "pulling manifest"},
        {"status": "downloading", "digest": "sha256:abc", "total": 100, "completed": 40},
        {"status": "downloading", "digest": "sha256:abc", "total": 100, "completed": 100},
        {"status": "success"},
    ],
    "chat_calls": [],
}


class MockOllamaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _chunk(self, data: bytes):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path == "/api/tags":
            return self._json({"models": MOCK["models"]})
        if self.path == "/api/version":
            return self._json({"version": "0.40.16-mock"})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/chat":
            MOCK["chat_calls"].append(body)
            if not body.get("stream", True):
                # Real Ollama answers a non-streaming chat with a single
                # JSON object, not NDJSON.
                return self._json({
                    "model": body.get("model", ""),
                    "message": {"role": "assistant", "content": MOCK["chat_reply"]},
                    "done": True, "prompt_eval_count": 5, "eval_count": 8})
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                words = MOCK["chat_reply"].split(" ")
                for i, word in enumerate(words):
                    piece = word + (" " if i < len(words) - 1 else "")
                    self._chunk(json.dumps(
                        {"model": body.get("model", ""),
                         "message": {"role": "assistant", "content": piece},
                         "done": False}).encode() + b"\n")
                    if MOCK["chat_delay"]:
                        time.sleep(MOCK["chat_delay"])
                self._chunk(json.dumps(
                    {"model": body.get("model", ""), "done": True,
                     "prompt_eval_count": 12, "eval_count": 9}).encode() + b"\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if self.path == "/api/pull":
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for event in MOCK["pull_events"]:
                    self._chunk(json.dumps(event).encode() + b"\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        return self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/delete":
            MOCK["deleted"].append(body.get("name"))
            return self._json({})
        return self._json({"error": "not found"}, 404)


def call(method, path, body=None, token=TOKEN):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def read_chunks(path, method="POST", body=None, max_chunks=None):
    """Raw-socket chunked reader: yields each NDJSON payload as bytes."""
    host, port = BASE.replace("http://", "").split(":")
    sock = socket.create_connection((host, int(port)), timeout=15)
    payload = json.dumps(body or {}).encode()
    sock.sendall(
        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n"
        f"Content-Type: application/json\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
        + payload)
    buf = b""
    # Read headers.
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    head, buf = buf.split(b"\r\n\r\n", 1)
    status = int(head.split(b" ", 2)[1])
    chunks = []
    try:
        while True:
            while b"\r\n" not in buf:
                more = sock.recv(4096)
                if not more:
                    return status, chunks
                buf += more
            size_line, buf = buf.split(b"\r\n", 1)
            size = int(size_line.strip(), 16)
            if size == 0:
                return status, chunks
            while len(buf) < size + 2:
                more = sock.recv(4096)
                if not more:
                    return status, chunks
                buf += more
            chunks.append(buf[:size])
            buf = buf[size + 2:]
            if max_chunks is not None and len(chunks) >= max_chunks:
                return status, chunks
    finally:
        sock.close()


def setup_module():
    global BASE, MOCK_PORT
    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockOllamaHandler)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    MOCK_PORT = mock.server_address[1]
    tmp = tempfile.mkdtemp(prefix="lb-ollama-test-")
    sc = Sidecar(Path(tmp), "http://127.0.0.1:1", TOKEN)
    server = QuietServer(("127.0.0.1", 0), make_handler(sc))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{server.server_address[1]}"
    status, _ = call("PUT", "/settings", {"ollamaUrl": f"http://127.0.0.1:{MOCK_PORT}"})
    assert status == 200


def reset_mock():
    MOCK["models"] = [
        {"name": "qwen2.5:0.5b", "size": 397_000_000,
         "modified_at": "2026-11-15T00:00:00Z", "details": {"parameter_size": "0.5B"}},
        {"name": "qwen2.5:7b", "size": 4_700_000_000,
         "modified_at": "2026-11-15T00:00:00Z", "details": {"parameter_size": "7B"}},
    ]
    MOCK["chat_reply"] = "Hello from the mock model. This is a streamed reply."
    MOCK["chat_delay"] = 0.0
    MOCK["deleted"] = []
    MOCK["chat_calls"] = []


def test_status_not_running():
    call("PUT", "/settings", {"ollamaUrl": "http://127.0.0.1:1"})
    status, body = call("GET", "/ollama/status")
    assert status == 200
    assert body["running"] is False
    assert body["models"] == [] and body["resolved_default"] is None
    call("PUT", "/settings", {"ollamaUrl": f"http://127.0.0.1:{MOCK_PORT}"})


def test_status_running_lists_models_and_resolves_default():
    reset_mock()
    status, body = call("GET", "/ollama/status")
    assert status == 200 and body["running"] is True
    assert body["version"] == "0.40.16-mock"
    assert body["models_count"] == 2
    assert body["models"][0]["name"] == "qwen2.5:0.5b"
    # Smallest installed model is the default.
    assert body["resolved_default"] == "qwen2.5:0.5b"


def test_models_endpoint():
    reset_mock()
    status, body = call("GET", "/ollama/models")
    assert status == 200 and body["running"] is True
    assert [m["name"] for m in body["models"]] == ["qwen2.5:0.5b", "qwen2.5:7b"]


def test_app_default_prefers_router_fast_model():
    reset_mock()
    call("PUT", "/settings", {"routerFastModel": "qwen2.5:7b"})
    _, body = call("GET", "/ollama/status")
    assert body["resolved_default"] == "qwen2.5:7b"
    call("PUT", "/settings", {"routerFastModel": ""})


def test_hardware_info_shape_and_suggestion():
    status, body = call("GET", "/ollama/hardware")
    assert status == 200
    assert body["ram_total_gb"] > 0 and body["cpu_count"] > 0
    assert body["suggested_model"] in (
        "qwen2.5:0.5b", "qwen2.5:3b", "qwen2.5:7b", "qwen2.5:14b")
    assert body["suggested_reason"]
    assert "gpu" in body  # None on a box without a GPU — honest, not invented


def test_sessions_crud():
    status, s = call("POST", "/sessions", {"title": "Test chat", "folder": "Work"})
    assert status == 200 and s["title"] == "Test chat" and s["message_count"] == 0
    sid = s["id"]
    status, body = call("GET", "/sessions")
    assert any(x["id"] == sid for x in body["sessions"])
    status, body = call("GET", f"/sessions/{sid}")
    assert status == 200 and body["messages"] == []
    status, body = call("PATCH", f"/sessions/{sid}",
                        {"title": "Renamed", "permission_mode": "full"})
    assert status == 200 and body["title"] == "Renamed"
    assert body["permission_mode"] == "full"
    status, body = call("GET", "/sessions/nope")
    assert status == 404
    status, body = call("DELETE", f"/sessions/{sid}")
    assert status == 200
    status, body = call("GET", f"/sessions/{sid}")
    assert status == 404


def test_chat_streams_and_persists():
    reset_mock()
    status, chunks = read_chunks("/ollama/chat", body={
        "model": "app-default", "message": "Say hello"})
    assert status == 200
    events = [json.loads(c) for c in chunks]
    tokens = [e for e in events if e.get("type") == "token"]
    done = [e for e in events if e.get("type") == "done"]
    assert len(tokens) >= 3, f"expected streamed tokens, got {events}"
    assert "".join(t["text"] for t in tokens) == MOCK["chat_reply"]
    assert len(done) == 1 and done[0]["tokens"] == 21
    assert done[0]["model"] == "qwen2.5:0.5b"  # app default = smallest
    sid = done[0]["session_id"]
    _, session = call("GET", f"/sessions/{sid}")
    assert len(session["messages"]) == 2
    assert session["messages"][0]["role"] == "user"
    assert session["messages"][1]["role"] == "assistant"
    assert session["messages"][1]["content"] == MOCK["chat_reply"]
    assert session["messages"][1]["tokens"] == 21
    _, usage = call("GET", "/usage")
    assert usage["tokens_this_month"] >= 21
    assert any(m["model"] == "qwen2.5:0.5b" for m in usage["by_model"])


def test_chat_stop_persists_partial_as_stopped():
    reset_mock()
    MOCK["chat_delay"] = 0.4  # slow stream so the test can abort mid-way
    status, chunks = read_chunks("/ollama/chat", body={
        "model": "ollama:qwen2.5:0.5b", "message": "Talk for a while"},
        max_chunks=2)
    assert status == 200 and len(chunks) == 2  # connection closed early
    # The sidecar notices the disconnect, stops the upstream stream and
    # persists the partial reply marked stopped.
    time.sleep(1.5)
    _, body = call("GET", "/sessions")
    sid = body["sessions"][0]["id"]
    _, session = call("GET", f"/sessions/{sid}")
    assistant = [m for m in session["messages"] if m["role"] == "assistant"][0]
    assert assistant["stopped"] == 1
    assert assistant["content"] and len(assistant["content"]) < len(MOCK["chat_reply"])
    MOCK["chat_delay"] = 0.0


def test_chat_no_model_installed():
    reset_mock()
    MOCK["models"] = []
    status, body = call("POST", "/ollama/chat", {"model": "app-default",
                                                 "message": "hi"})
    assert status == 400 and "No local model" in body.get("error", "")
    reset_mock()


def test_chat_cloud_model_redirected_to_hub_runs():
    status, body = call("POST", "/ollama/chat", {"model": "cloud:openai",
                                                 "message": "hi"})
    assert status == 400 and "Creator Hub" in body.get("error", "")


def test_pull_streams_progress_and_delete():
    reset_mock()
    status, chunks = read_chunks("/ollama/pull", body={"name": "qwen2.5:1b"})
    assert status == 200
    events = [json.loads(c) for c in chunks]
    assert events[-1]["status"] == "success"
    assert any(e.get("completed") == 100 for e in events)
    status, body = call("DELETE", "/ollama/models/qwen2.5:1b")
    assert status == 200 and body["deleted"] == "qwen2.5:1b"
    assert MOCK["deleted"] == ["qwen2.5:1b"]


def test_pull_invalid_name_rejected():
    status, body = call("POST", "/ollama/pull", {"name": "bad name!"})
    assert status == 400


def test_continue_from_summary_without_model():
    reset_mock()
    MOCK["models"] = []
    _, s = call("POST", "/sessions", {"title": "Old chat"})
    call("POST", f"/sessions/{s['id']}/messages",
         {"role": "user", "content": "What is 2+2?"})
    call("POST", f"/sessions/{s['id']}/messages",
         {"role": "assistant", "content": "4."})
    status, body = call("POST", f"/sessions/{s['id']}/continue")
    assert status == 200
    assert "had 2 message(s)" in body["summary"]
    assert "No local model was available" in body["summary"]
    assert body["session"]["id"] != s["id"]
    assert body["session"]["messages"][0]["role"] == "system"
    reset_mock()


def test_continue_from_summary_with_model():
    reset_mock()
    MOCK["chat_reply"] = "The user asked about arithmetic and got the answer 4."
    _, s = call("POST", "/sessions", {"title": "Maths"})
    call("POST", f"/sessions/{s['id']}/messages",
         {"role": "user", "content": "What is 2+2?"})
    call("POST", f"/sessions/{s['id']}/messages",
         {"role": "assistant", "content": "4."})
    status, body = call("POST", f"/sessions/{s['id']}/continue")
    assert status == 200
    assert "arithmetic" in body["summary"]
    assert MOCK["chat_calls"], "the summary should come from the local model"
    MOCK["chat_reply"] = "Hello from the mock model. This is a streamed reply."


def test_fs_dirs_lists_subdirectories():
    import tempfile as tf
    with tf.TemporaryDirectory() as d:
        Path(d, "alpha").mkdir()
        Path(d, "beta").mkdir()
        Path(d, "file.txt").write_text("x")
        status, body = call("GET", f"/fs/dirs?path={d}")
        assert status == 200
        assert body["dirs"] == ["alpha", "beta"]  # files are not listed
        assert body["parent"] and body["home"]
    status, body = call("GET", "/fs/dirs?path=/definitely/not/a/real/path")
    assert status == 400


def test_usage_daily_by_model_from_messages():
    # /usage daily_by_model is built from the messages table.
    _, s = call("POST", "/sessions", {"title": "Usage check"})
    status, _ = call("POST", f"/sessions/{s['id']}/messages",
                     {"role": "assistant", "content": "answer",
                      "model": "qwen2.5:0.5b", "tokens": 42})
    assert status == 200
    status, body = call("GET", "/usage")
    assert status == 200
    rows = [r for r in body["daily_by_model"] if r["model"] == "qwen2.5:0.5b"]
    assert rows, body
    assert rows[0]["runs"] >= 1
    assert rows[0]["tokens"] >= 42
