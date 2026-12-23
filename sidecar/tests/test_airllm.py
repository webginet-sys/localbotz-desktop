"""AirLLM provider tests — the sidecar against a stubbed ``airllm``
module (no torch, no downloads), plus the real "not installed" case.

The stub pretends to be AirLLM 4.0: AutoModel.from_pretrained creates
a ``splitted_model`` dir under the fake HF cache and returns a model
whose generate() answers a fixed sentence. The real-CPU end-to-end
test lives in tests/test_real_airllm.py.

Run:  python3 -m pytest sidecar/tests/test_airllm.py -v
"""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler  # noqa: F401  (parity)
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import airllm_provider  # noqa: E402
from airllm_provider import AirLLMProvider, speed_class  # noqa: E402
from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TOKEN = "test-airllm-token"
BASE = None
TMP = None
HF_HOME = None

REPO = "Qwen/Qwen2.5-0.5B-Instruct"
STUB_REPLY = "Hello from the stub model."
STUB_GENERATE_DELAY = 0.0


# --- stub airllm + torch ----------------------------------------------
class _FakeIds:
    def __init__(self, length=3):
        self.shape = (1, length)

    def to(self, _device):
        return self


class _FakeSequences(list):
    pass


class _FakeGenerateOutput:
    def __init__(self, sequences):
        self.sequences = sequences


class _FakeTokenizer:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True):
        return "\n".join(f"{m['role']}: {m['content']}" for m in messages) + "\nassistant:"

    def __call__(self, text, return_tensors="pt", return_attention_mask=False,
                 truncation=True, max_length=4096, padding=False):
        return {"input_ids": _FakeIds(3)}

    def decode(self, ids, skip_special_tokens=True):
        return STUB_REPLY


class _FakeModel:
    def __init__(self, name):
        self.tokenizer = _FakeTokenizer()
        self.device = "cpu"
        self.name = name

    def generate(self, input_ids, max_new_tokens=256, use_cache=True,
                 return_dict_in_generate=True):
        if STUB_GENERATE_DELAY:
            time.sleep(STUB_GENERATE_DELAY)
        # 3 input ids + 2 new ones: sequences is a batch of one sequence.
        return _FakeGenerateOutput(_FakeSequences([[101, 102, 103, 201, 202]]))


def _stub_from_pretrained(target, device="cpu", delete_original=False, **_kw):
    """Mimic AirLLM: a repo id downloads + splits into the HF cache;
    a local path loads the split model from it."""
    if isinstance(target, str) and "/" in target and not os.path.exists(target):
        # huggingface_hub puts the cache under $HF_HOME/hub.
        repo_dir = Path(HF_HOME) / "hub" / ("models--" + target.replace("/", "--"))
        snap = repo_dir / "snapshots" / "deadbeef"
        (snap / "splitted_model").mkdir(parents=True, exist_ok=True)
        (snap / "model.safetensors").write_bytes(b"x" * 1024)
        (snap / "splitted_model" / "layer_0.safetensors").write_bytes(b"y" * 512)
    return _FakeModel(target)


def install_stub():
    airllm = types.ModuleType("airllm")
    airllm.__version__ = "4.0.0-stub"
    airllm.AutoModel = types.SimpleNamespace(from_pretrained=_stub_from_pretrained)
    torch = types.ModuleType("torch")
    torch.__version__ = "2.15.0+cpu-stub"
    torch.cuda = types.SimpleNamespace(
        is_available=lambda: False, empty_cache=lambda: None)
    torch.device = lambda name: name
    sys.modules["airllm"] = airllm
    sys.modules["torch"] = torch


def remove_stub():
    sys.modules.pop("airllm", None)
    sys.modules.pop("torch", None)


def call(method, path, body=None, token=TOKEN):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def read_chunks(path, method="POST", body=None, max_chunks=None, close_after_headers=False):
    """Raw-socket chunked reader: yields each NDJSON payload as bytes."""
    host, port = BASE.replace("http://", "").split(":")
    sock = socket.create_connection((host, int(port)), timeout=30)
    payload = json.dumps(body or {}).encode()
    sock.sendall(
        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n"
        f"Content-Type: application/json\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
        + payload)
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    head, buf = buf.split(b"\r\n\r\n", 1)
    status = int(head.split(b" ", 2)[1])
    if close_after_headers:
        sock.close()
        return status, []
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
    global BASE, TMP, HF_HOME
    TMP = tempfile.mkdtemp(prefix="lb-airllm-test-")
    # The HF cache must live on the real disk, not /tmp: this box's
    # /tmp is a 512 MB tmpfs and a model download would (correctly)
    # be refused by the disk check.
    scratch = Path.home() / "workspace" / ".scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    HF_HOME = tempfile.mkdtemp(prefix="lb-airllm-test-hf-", dir=str(scratch))
    os.environ["HF_HOME"] = HF_HOME
    sc = Sidecar(Path(TMP) / "data", "http://127.0.0.1:1", TOKEN)
    server = QuietServer(("127.0.0.1", 0), make_handler(sc))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{server.server_address[1]}"


def test_status_not_installed():
    remove_stub()
    status, body = call("GET", "/airllm/status")
    assert status == 200
    assert body["installed"] is False
    assert body["loaded"] is None
    assert body["cuda"] is False
    assert body["models_dir"]


def test_status_installed_with_stub():
    install_stub()
    status, body = call("GET", "/airllm/status")
    assert status == 200
    assert body["installed"] is True
    assert body["airllm_version"] == "4.0.0-stub"
    assert body["torch_version"].startswith("2.15.0")
    assert body["cuda"] is False


def test_disk_free_uses_nearest_existing_parent():
    # Regression: the models dir may not exist yet. Measuring $HOME
    # instead would report the big home disk when the cache really
    # sits on a small tmpfs (512 MB /tmp on the test runner).
    import airllm_provider as ap

    free_tmp = ap._disk_free_bytes(Path("/tmp/does-not-exist-xyz/hf"))
    free_home = ap._disk_free_bytes(Path.home())
    assert free_tmp < 2 * 1024 ** 3, f"/tmp tmpfs should be small, got {free_tmp}"
    assert free_home > 10 * 1024 ** 3, f"home disk should be big, got {free_home}"


def test_speed_class_cpu_vs_cuda():
    # CPU only: tiny usable, small slow, bigger very slow.
    assert speed_class(0.5, False, 8) == "usable"
    assert speed_class(3, False, 8) == "slow"
    assert speed_class(7, False, 8) == "very_slow"
    assert speed_class(32, False, 16) == "very_slow"
    # A 4GB GPU makes the AirLLM headline cases workable.
    assert speed_class(7, True, 8) == "usable"
    assert speed_class(32, True, 8) == "slow"
    assert speed_class(70, True, 8) == "slow"
    assert speed_class(235, True, 8) == "very_slow"
    # Under 4 GB of RAM only the smallest model is sane.
    assert speed_class(3, False, 2) == "very_slow"


def test_recommendations_biggest_first():
    install_stub()
    # Patch the free disk: 200 GB free.
    orig_disk = shutil.disk_usage
    airllm_provider.shutil.disk_usage = lambda _p: types.SimpleNamespace(
        total=250 * 1024 ** 3, used=50 * 1024 ** 3, free=200 * 1024 ** 3)
    try:
        status, body = call("GET", "/airllm/recommendations")
    finally:
        airllm_provider.shutil.disk_usage = orig_disk
    assert status == 200
    params = [c["params_b"] for c in body["candidates"]]
    assert params == sorted(params, reverse=True), "biggest first"
    # 200 GB free on this CPU-only box: 235B needs 940 GB, 32B needs
    # 130 GB but is "very slow" on CPU, so the one-click pick is the
    # biggest model that is at worst "slow" — the 3B.
    assert body["recommended"]["repo_id"] == "Qwen/Qwen2.5-3B-Instruct"
    assert body["recommended"]["speed_class"] == "slow"
    assert body["recommended"]["disk_needed_gb"] == 12.0
    assert all("disk_needed_gb" in c and "speed_note" in c for c in body["candidates"])
    assert body["candidates"][0]["repo_id"] == "deepseek-ai/DeepSeek-V3"
    assert body["candidates"][0]["fits_disk"] is False


def test_recommendations_with_gpu_picks_bigger_model():
    # Same 200 GB free, but a 4 GB GPU: 32B is "slow" there, so it is
    # the recommendation (235B still does not fit the disk).
    install_stub()
    provider = AirLLMProvider(Path(TMP) / "data")
    orig_disk = shutil.disk_usage
    airllm_provider.shutil.disk_usage = lambda _p: types.SimpleNamespace(
        total=250 * 1024 ** 3, used=50 * 1024 ** 3, free=200 * 1024 ** 3)
    try:
        recs = provider.recommendations(ram_gb=8, gpu_vram_gb=4)
    finally:
        airllm_provider.shutil.disk_usage = orig_disk
    assert recs["recommended"]["repo_id"] == "Qwen/Qwen3-32B"
    assert recs["recommended"]["speed_class"] == "slow"


def test_recommendations_small_disk_picks_small_model():
    install_stub()
    orig_disk = shutil.disk_usage
    airllm_provider.shutil.disk_usage = lambda _p: types.SimpleNamespace(
        total=30 * 1024 ** 3, used=10 * 1024 ** 3, free=20 * 1024 ** 3)
    try:
        _, body = call("GET", "/airllm/recommendations")
    finally:
        airllm_provider.shutil.disk_usage = orig_disk
    # 20 GB free: 7B needs 30 GB, 3B needs 12 GB.
    assert body["recommended"]["repo_id"] == "Qwen/Qwen2.5-3B-Instruct"


def test_recommendations_no_disk_fits_nothing():
    install_stub()
    orig_disk = shutil.disk_usage
    airllm_provider.shutil.disk_usage = lambda _p: types.SimpleNamespace(
        total=10 * 1024 ** 3, used=9 * 1024 ** 3, free=1 * 1024 ** 3)
    try:
        _, body = call("GET", "/airllm/recommendations")
    finally:
        airllm_provider.shutil.disk_usage = orig_disk
    assert body["recommended"] is None
    assert "free up disk" in body["recommendation_note"]


def test_disk_check_refuses_when_too_small():
    install_stub()
    provider = AirLLMProvider(Path(TMP) / "data")
    provider.repo_size_from_hf = lambda _repo: 65 * 1024 ** 3  # Qwen3-32B
    orig_disk = shutil.disk_usage
    airllm_provider.shutil.disk_usage = lambda _p: types.SimpleNamespace(
        total=50 * 1024 ** 3, used=45 * 1024 ** 3, free=5 * 1024 ** 3)
    try:
        check = provider.disk_check("Qwen/Qwen3-32B")
    finally:
        airllm_provider.shutil.disk_usage = orig_disk
    assert check["ok"] is False
    assert "130.0 GB" in check["error"] and "5.0 GB" in check["error"]


def test_download_lists_model_as_split():
    install_stub()
    provider = AirLLMProvider(Path(TMP) / "data")
    provider.repo_size_from_hf = lambda _repo: 1 * 1024 ** 3
    events = []
    out = provider.download_model(REPO, on_event=events.append)
    assert out["ok"] is True
    assert any(e.get("stage") == "done" for e in events)
    models = provider.list_models()
    assert [m["repo_id"] for m in models] == [REPO]
    assert models[0]["split"] is True
    assert models[0]["size"] > 0


def test_chat_no_model_loaded_errors_honestly():
    install_stub()
    status, body = call("POST", "/airllm/chat",
                        {"model": f"airllm:{REPO}", "message": "hi"})
    assert status == 400
    assert "not loaded" in body.get("error", "")


def test_load_and_chat_streams_and_persists():
    install_stub()
    status, chunks = read_chunks("/airllm/load", body={"name": REPO})
    assert status == 200
    events = [json.loads(c) for c in chunks]
    assert events[-1]["type"] == "done" and events[-1]["loaded"] == REPO

    status, chunks = read_chunks("/airllm/chat", body={
        "model": f"airllm:{REPO}", "message": "Say hello"})
    assert status == 200
    events = [json.loads(c) for c in chunks]
    tokens = [e for e in events if e.get("type") == "token"]
    done = [e for e in events if e.get("type") == "done"]
    assert tokens, f"expected word chunks, got {events}"
    assert "".join(t["text"] for t in tokens) == STUB_REPLY
    assert len(done) == 1 and done[0]["tokens"] == 2
    assert done[0]["model"] == f"airllm:{REPO}"
    sid = done[0]["session_id"]
    _, session = call("GET", f"/sessions/{sid}")
    assert len(session["messages"]) == 2
    assert session["messages"][1]["role"] == "assistant"
    assert session["messages"][1]["content"] == STUB_REPLY
    assert session["messages"][1]["model"] == f"airllm:{REPO}"
    _, usage = call("GET", "/usage")
    assert any(m["model"] == f"airllm:{REPO}" for m in usage["by_model"])
    rows = [r for r in usage["daily_by_model"] if r["model"] == f"airllm:{REPO}"]
    assert rows and rows[0]["tokens"] >= 2


def test_chat_busy_second_chat_gets_409():
    install_stub()
    global STUB_GENERATE_DELAY
    STUB_GENERATE_DELAY = 3.0
    results = {}

    def _first():
        results["first"] = read_chunks("/airllm/chat", body={
            "model": f"airllm:{REPO}", "message": "Talk slowly"})

    thread = threading.Thread(target=_first, daemon=True)
    thread.start()
    time.sleep(1.0)  # the first chat is mid-generation
    try:
        status, body = call("POST", "/airllm/chat",
                            {"model": f"airllm:{REPO}", "message": "me too"})
        assert status == 409, body
        assert "already running" in body.get("error", "")
    finally:
        thread.join(timeout=10)
        STUB_GENERATE_DELAY = 0.0
    assert results["first"][0] == 200


def test_chat_stop_marks_reply_stopped():
    install_stub()
    global STUB_GENERATE_DELAY
    STUB_GENERATE_DELAY = 2.0
    try:
        # Close the socket right after the headers: the generation is
        # atomic, so the sidecar only notices on its first chunk write
        # and then persists the (complete) reply marked stopped.
        status, _ = read_chunks("/airllm/chat", body={
            "model": f"airllm:{REPO}", "message": "Talk slowly"},
            close_after_headers=True)
        assert status == 200
        time.sleep(3.5)
        _, body = call("GET", "/sessions")
        sid = body["sessions"][0]["id"]
        _, session = call("GET", f"/sessions/{sid}")
        assistant = [m for m in session["messages"] if m["role"] == "assistant"]
        assert assistant and assistant[-1]["stopped"] == 1
        assert assistant[-1]["content"] == STUB_REPLY
    finally:
        STUB_GENERATE_DELAY = 0.0


def test_unload_and_delete_model():
    install_stub()
    status, body = call("POST", "/airllm/unload")
    assert status == 200 and body["loaded"] is None
    _, body = call("GET", "/airllm/status")
    assert body["loaded"] is None
    status, body = call("DELETE", f"/airllm/models/{REPO}")
    assert status == 200 and body["deleted"] == REPO
    assert body["freed_bytes"] > 0
    _, body = call("GET", "/airllm/models")
    assert body["models"] == []
    # Deleting again is a no-op success (nothing left on disk).
    status, body = call("DELETE", f"/airllm/models/{REPO}")
    assert status == 200
