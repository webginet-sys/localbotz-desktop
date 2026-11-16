"""REAL AirLLM end-to-end check on CPU (not the stub).

Starts the real sidecar (airllm venv python) on 127.0.0.1:18724 with
a throwaway data dir and a throwaway HF_HOME, then:
  * GET /airllm/status  (installed, torch CPU, no CUDA)
  * GET /airllm/recommendations  (biggest-first, one-click pick)
  * POST /airllm/chat with no model loaded  (honest 400)
  * POST /airllm/download Qwen/Qwen2.5-0.5B-Instruct  (real HF
    download + AirLLM layer split, progress events)
  * GET /airllm/models  (the model listed, split=True)
  * POST /airllm/load  (real load from the split shards)
  * POST /airllm/chat "What is 2+2?"  (real CPU generation — timed;
    reply must mention 4)
  * GET /sessions + /usage  (persisted, tokens recorded)
Requires: airllm + CPU torch installed (see README), internet for the
Hugging Face download (~1 GB). Slow on this box by design — AirLLM
on CPU streams layers from disk; the test prints how long the reply
took so the speed claim stays honest.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SIDECAR = "http://127.0.0.1:18724"
TOKEN = "test-real-airllm"
REPO = "Qwen/Qwen2.5-0.5B-Instruct"


def req(method, url, body=None, timeout=120):
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"},
    )
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def req_stream(method, url, body=None, timeout=1800):
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"},
    )
    return urllib.request.urlopen(r, timeout=timeout)


def read_events(resp):
    chunks, buf = [], ""
    for raw in resp:
        buf += raw.decode()
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            if line.strip():
                chunks.append(json.loads(line))
    resp.close()
    return chunks


def main():
    # /tmp here is a 512 MB tmpfs — far too small for a model download.
    # Keep the HF cache and the sidecar data on the real disk.
    scratch = Path("/home/hatch/workspace/.scratch/lb-real-airllm")
    scratch.mkdir(parents=True, exist_ok=True)
    tmpdir = str(scratch / "data")
    hf_home = str(scratch / "hf")
    env = dict(os.environ, LOCALBOTZ_SIDECAR_TOKEN=TOKEN, HF_HOME=hf_home)
    sidecar = subprocess.Popen(
        [sys.executable, "/home/hatch/workspace/localbotz-tauri/sidecar/localbotz_sidecar.py",
         "--port", "18724", "--host", "127.0.0.1", "--data-dir", tmpdir],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(SIDECAR + "/health", timeout=2)
                break
            except Exception:
                time.sleep(0.3)
        _, status = req("GET", SIDECAR + "/airllm/status")
        print("status:", json.dumps(status))
        assert status["installed"] is True, status
        assert status["cuda"] is False, status
        assert status["torch_version"] and "cpu" in status["torch_version"], status

        _, recs = req("GET", SIDECAR + "/airllm/recommendations")
        params = [c["params_b"] for c in recs["candidates"]]
        assert params == sorted(params, reverse=True), "biggest first"
        print("recommended:", json.dumps(recs["recommended"]))
        assert recs["recommended"] is not None
        assert all("disk_needed_gb" in c and "speed_note" in c for c in recs["candidates"])

        status, body = req("POST", SIDECAR + "/airllm/chat",
                           {"model": f"airllm:{REPO}", "message": "hi"})
        print("chat with no model loaded:", status, body.get("error"))
        assert status == 400 and "not loaded" in body.get("error", "")

        t0 = time.time()
        resp = req_stream("POST", SIDECAR + "/airllm/download", {"repo_id": REPO})
        events = read_events(resp)
        print(f"download took {time.time() - t0:.0f}s, events:",
              [(e.get("stage"), e.get("detail", "")[:60]) for e in events if e.get("type") == "progress"][-4:])
        assert events[-1]["type"] == "done", events[-1]
        _, models = req("GET", SIDECAR + "/airllm/models")
        print("models:", json.dumps(models))
        assert [m["repo_id"] for m in models["models"]] == [REPO]
        assert models["models"][0]["split"] is True

        t0 = time.time()
        resp = req_stream("POST", SIDECAR + "/airllm/load", {"name": REPO})
        events = read_events(resp)
        print(f"load took {time.time() - t0:.0f}s, last event:", events[-1])
        assert events[-1]["type"] == "done", events[-1]

        t0 = time.time()
        resp = req_stream("POST", SIDECAR + "/airllm/chat",
                          {"model": f"airllm:{REPO}",
                           "message": "What is 2+2? Answer with just the number."})
        chunks = read_events(resp)
        took = time.time() - t0
        done = chunks[-1]
        reply = "".join(c.get("text", "") for c in chunks if c.get("type") == "token")
        print(f"chat took {took:.0f}s, stream events: {len(chunks)}, done:", json.dumps(done))
        print("REAL AIRLLM REPLY:", repr(reply))
        assert done["type"] == "done" and done["tokens"] > 0, done
        assert "4" in reply, "real model did not answer 4"
        sid = done["session_id"]

        _, session = req("GET", SIDECAR + f"/sessions/{sid}")
        print("session messages:", len(session["messages"]))
        assert len(session["messages"]) == 2
        assert session["messages"][1]["content"] == reply
        assert session["messages"][1]["model"] == f"airllm:{REPO}"

        _, usage = req("GET", SIDECAR + "/usage")
        print("usage daily_by_model:", json.dumps(usage["daily_by_model"]))
        assert any(row["model"] == f"airllm:{REPO}" and row["tokens"] > 0
                   for row in usage["daily_by_model"]), usage
        print("REAL AIRLLM END-TO-END: ALL OK")
    finally:
        sidecar.terminate()


if __name__ == "__main__":
    main()
