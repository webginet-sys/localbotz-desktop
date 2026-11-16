"""Real-Ollama agent smoke test — one run against the real Ollama on
127.0.0.1:11434 (qwen2.5:0.5b) with a workspace file to read.

A 0.5B model is weak at tool calling, so this is a smoke test, not a
pass/fail gate: it reports honestly what the small model did (plain
answer, a tool call, or a garbled call) and whether the loop handled
it without crashing.

Run:  ~/workspace/.scratch/lb-license-venv/bin/python tests/test_real_tools_smoke.py
"""

import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: F401
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sidecar"))

from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TOKEN = "test-real-tools-token"


def main():
    tmp = tempfile.mkdtemp(prefix="lb-real-tools-")
    workspace = Path(tmp) / "ws"
    workspace.mkdir()
    (workspace / "notes.txt").write_text(
        "The launch date is 2026-12-01. The budget is 5000 QAR.\n")
    sc = Sidecar(Path(tmp), "http://127.0.0.1:1", TOKEN)
    server = QuietServer(("127.0.0.1", 0), make_handler(sc))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        req = urllib.request.Request(
            base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {TOKEN}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    status, st = call("GET", "/ollama/status")
    print("ollama:", st.get("running"), st.get("models"))
    if not st.get("running"):
        print("REAL OLLAMA SMOKE: Ollama is not running — nothing to test.")
        return
    call("PUT", "/settings", {"lastUsedFolder": str(workspace)})
    status, sess = call("POST", "/sessions", {
        "title": "real tools smoke", "folder": str(workspace),
        "model": "app-default", "permission_mode": "full"})
    print("session:", sess["id"])
    t0 = time.time()
    status, run = call("POST", "/runs", {
        "session_id": sess["id"],
        "message": "Read notes.txt and tell me the launch date and the budget."})
    print("run started:", run["run_id"], run["status"])
    final = None
    deadline = time.time() + 180
    while time.time() < deadline:
        status, final = call("GET", f"/runs/{run['run_id']}")
        if final["status"] in ("done", "stopped", "capped", "error"):
            break
        time.sleep(1)
    print(f"run finished in {time.time() - t0:.0f}s, status: {final['status']}")
    print("steps:")
    for s in final["steps"]:
        print(f"  - {s['tool']}: {s['outcome']} — {s['summary']}")
        print(f"    result: {s['result'][:300]}")
    print("final reply:", repr(final["final_reply"][:500]))
    print("tokens:", final["tokens"], "error:", final["error"])
    status, session = call("GET", f"/sessions/{sess['id']}")
    print("messages persisted:", len(session["messages"]))
    print("REAL OLLAMA SMOKE: done (see above for what the model actually did)")


if __name__ == "__main__":
    main()
