"""Milestone 3 — REAL Ollama end-to-end check (not the mock).

Starts the real sidecar on 127.0.0.1:18723 with a throwaway data dir,
pointed at the real Ollama on 127.0.0.1:11434, then:
  * GET /ollama/status  (running, version, 1 model)
  * GET /ollama/hardware (RAM, no GPU on this box, suggestion)
  * POST /ollama/chat with model qwen2.5:0.5b — streams tokens, reply
    must be real model output (mentions the number 4)
  * GET /sessions — the session + messages persisted
  * GET /usage — tokens recorded per model per day
  * POST /sessions/<id>/continue — real model summary
Requires: real Ollama serving with qwen2.5:0.5b pulled.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

SIDECAR = "http://127.0.0.1:18723"
TOKEN = "test-m3-real-ollama"


def req(method, url, body=None):
    """One-shot request: returns (status, parsed JSON body). The body is
    read inside the context manager — returning the response object
    itself would close it before the caller can read it."""
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"},
    )
    with urllib.request.urlopen(r, timeout=120) as resp:
        return resp.status, json.loads(resp.read() or b"{}")


def req_stream(method, url, body=None):
    """Streaming request: returns the open response (caller iterates
    lines and closes it)."""
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"},
    )
    return urllib.request.urlopen(r, timeout=120)


def main():
    tmpdir = tempfile.mkdtemp(prefix="lb-m3-real-")
    env = dict(os.environ, LOCALBOTZ_SIDECAR_TOKEN=TOKEN)
    sidecar = subprocess.Popen(
        [sys.executable, "/home/hatch/workspace/localbotz-tauri/sidecar/localbotz_sidecar.py",
         "--port", "18723", "--host", "127.0.0.1", "--data-dir", tmpdir],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(SIDECAR + "/health", timeout=2)
                break
            except Exception:
                time.sleep(0.3)
        _, status = req("GET", SIDECAR + "/ollama/status")
        print("status:", json.dumps(status))
        assert status["running"] and status["models_count"] == 1, status
        assert status["models"][0]["name"] == "qwen2.5:0.5b"
        _, hw = req("GET", SIDECAR + "/ollama/hardware")
        print("hardware:", json.dumps(hw))
        assert hw["ram_total_gb"] > 0 and hw["suggested_model"], hw

        resp = req_stream("POST", SIDECAR + "/ollama/chat",
                          {"model": "qwen2.5:0.5b", "message": "What is 2+2? Answer with just the number."})
        chunks, done = [], None
        buf = ""
        for raw in resp:
            buf += raw.decode()
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                if line.strip():
                    chunks.append(json.loads(line))
        resp.close()
        done = chunks[-1]
        print("stream events:", len(chunks), "done:", json.dumps(done))
        reply = "".join(c.get("text", "") for c in chunks if c.get("type") == "token")
        print("REAL MODEL REPLY:", repr(reply))
        assert done["type"] == "done" and done["tokens"] > 0, done
        assert "4" in reply, "real model did not answer 4"
        sid = done["session_id"]

        _, session = req("GET", SIDECAR + f"/sessions/{sid}")
        print("session messages:", len(session["messages"]))
        assert len(session["messages"]) == 2
        assert session["messages"][1]["content"] == reply

        _, usage = req("GET", SIDECAR + "/usage")
        print("usage daily_by_model:", json.dumps(usage["daily_by_model"]))
        assert any(row["model"] == "qwen2.5:0.5b" and row["tokens"] > 0
                   for row in usage["daily_by_model"]), usage

        # A second, meatier turn so the summary has something to say.
        resp = req_stream("POST", SIDECAR + "/ollama/chat",
                          {"session_id": sid, "model": "qwen2.5:0.5b",
                           "message": "Explain in two sentences what addition is."})
        buf2 = ""
        for raw in resp:
            buf2 += raw.decode()
        resp.close()
        print("second turn done")

        _, cont = req("POST", SIDECAR + f"/sessions/{sid}/continue")
        print("continue summary:", cont["summary"][:200])
        assert cont["session"]["id"] != sid
        assert len(cont["summary"]) > 10
        print("REAL OLLAMA END-TO-END: ALL OK")
    finally:
        sidecar.terminate()


if __name__ == "__main__":
    main()
