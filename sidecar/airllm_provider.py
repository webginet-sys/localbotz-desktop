"""AirLLM local provider — run big models on a weak PC.

AirLLM (https://github.com/lyogavin/airllm, Apache 2.0) is a *pip
dependency*, never our code: this module only wraps ``airllm.AutoModel``.
It streams a model's layers from disk one at a time, so a 70B model can
run on a single 4GB GPU and a 671B model on ~12GB — no quantization.
The price is speed: on a weak PC, seconds per token is normal.

Everything here runs on the PC (localhost only, nothing to the VPS)
and the import is lazy — the sidecar starts fine when airllm/torch
are not installed at all.

How it fits together
--------------------
* One model is loaded at a time (``load_model`` unloads the previous
  one). Loading a different model while a chat is running is refused.
* ``download_model`` fetches a Hugging Face repo and lets AirLLM split
  it into layer shards (``delete_original=True`` so the original
  download is removed after the split — a weak PC rarely has disk to
  spare for both). Before any byte is downloaded, the disk is checked:
  the download + split needs about 2x the model size free at peak.
* ``chat`` is atomic: AirLLM's ``generate`` does not stream tokens, so
  the reply is generated in full and then handed back; the sidecar
  streams it to the frontend in word chunks so the reply still renders
  progressively. Stop therefore takes effect *after* the current
  generation finishes — the reply is kept and marked stopped.
* A second chat while one is running gets an honest "busy" error, not
  a silent queue.

Models live in the Hugging Face cache (``$HF_HOME/hub``,
``$HUGGINGFACE_HUB_CACHE``, or ``~/.cache/huggingface/hub``), under
``models--<org>--<name>/``.
A model counts as "on disk" when its snapshot folder holds weights
(``*.safetensors`` / ``pytorch_model*.bin``) or AirLLM layer shards.
"""

from __future__ import annotations

import gc
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# Hugging Face repo id: org/name, letters/digits plus . _ -
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

# --- Curated suggestions -------------------------------------------------
# The point of AirLLM in LocalBotz is weak PCs running big models, so
# this list is ordered biggest-first and every entry carries the disk
# it needs and the speed to expect. Sizes are approximate (fp16
# weights, rounded); the download step re-checks the real size from
# the Hugging Face API when it can reach it. The VRAM figures are
# AirLLM's own README claims (70B on a 4GB GPU, DeepSeek-V3 671B on
# ~12GB), not measured here.
#
# disk_needed = 2x the model size: the original download plus the
# layer-shard split exist side by side at peak. delete_original=True
# removes the original afterwards, so the model finally occupies ~1x.
SUGGESTED_MODELS = [
    {"repo_id": "deepseek-ai/DeepSeek-V3", "label": "DeepSeek-V3", "params_b": 671,
     "size_gb": 1340, "note": "671B MoE — the largest open model AirLLM supports"},
    {"repo_id": "Qwen/Qwen3-235B-A22B", "label": "Qwen3-235B", "params_b": 235,
     "size_gb": 470, "note": "235B MoE, 22B active — AirLLM README: runs in ~3GB VRAM"},
    {"repo_id": "Qwen/Qwen3-32B", "label": "Qwen3-32B", "params_b": 32,
     "size_gb": 65, "note": "32B dense — a strong model on a 4GB GPU"},
    {"repo_id": "Qwen/Qwen3-8B", "label": "Qwen3-8B", "params_b": 8,
     "size_gb": 16, "note": "8B dense — a good balance for a modest GPU"},
    {"repo_id": "Qwen/Qwen2.5-7B-Instruct", "label": "Qwen2.5-7B-Instruct", "params_b": 7,
     "size_gb": 15, "note": "7B instruct — the classic small-GPU size"},
    {"repo_id": "Qwen/Qwen2.5-3B-Instruct", "label": "Qwen2.5-3B-Instruct", "params_b": 3,
     "size_gb": 6, "note": "3B instruct — fits a weak PC comfortably"},
    {"repo_id": "Qwen/Qwen2.5-1.5B-Instruct", "label": "Qwen2.5-1.5B-Instruct", "params_b": 1.5,
     "size_gb": 3, "note": "1.5B instruct — light and quick"},
    {"repo_id": "Qwen/Qwen2.5-0.5B-Instruct", "label": "Qwen2.5-0.5B-Instruct", "params_b": 0.5,
     "size_gb": 1, "note": "0.5B instruct — the smallest; try AirLLM with this first"},
]

# Speed classes — plain words, no invented token/s numbers. AirLLM
# streams layers from disk, so speed is disk- and hardware-bound.
# Measured on a CPU-only test machine (4 cores, 7.7 GB RAM): the 0.5B
# model took ~18s for a 2-token reply on its first chat after load —
# most of it is streaming layers from disk for each forward pass. So
# even "usable" means seconds per reply on a weak PC, and the classes
# below are relative, not measured token rates.
SPEED_CLASSES = {
    "usable": "Usable — the fastest class on this PC; short replies come back in seconds.",
    "slow": "Slow — seconds per token. Fine for short replies; long answers take a while.",
    "very_slow": "Very slow — tens of seconds per token. Only for short replies, and only if you are patient.",
}


def speed_class(params_b: float, has_cuda: bool, ram_gb: float) -> str:
    """Expected speed of a model this size on this hardware."""
    if ram_gb and ram_gb < 4 and params_b > 0.5:
        return "very_slow"
    if has_cuda:
        if params_b <= 8:
            return "usable"
        if params_b <= 70:
            return "slow"
        return "very_slow"
    # CPU only: no GPU to hold a layer, everything streams from disk.
    if params_b <= 0.5:
        return "usable"
    if params_b <= 3:
        return "slow"
    return "very_slow"


class AirLLMError(Exception):
    """An honest, user-facing AirLLM failure."""


class AirLLMBusy(AirLLMError):
    """A load, download or chat is already running."""


class AirLLMNotInstalled(AirLLMError):
    """airllm and/or torch are not importable in this Python."""


def _import_airllm():
    """Import airllm + torch lazily. Raises AirLLMNotInstalled."""
    try:
        import airllm  # type: ignore
        import torch  # type: ignore
    except Exception as e:
        raise AirLLMNotInstalled(
            "AirLLM is not installed in this Python yet. "
            "Install it from Settings → Models → AirLLM."
        ) from e
    return airllm, torch


def _hf_hub_dir() -> Path:
    """Where Hugging Face models live on disk.

    ``HUGGINGFACE_HUB_CACHE`` is the cache dir itself;
    ``HF_HOME`` is the *home* and the cache is ``$HF_HOME/hub``
    (huggingface_hub appends ``hub`` — scanning ``$HF_HOME`` directly
    finds nothing, which once made a finished download invisible).
    """
    cache = os.environ.get("HUGGINGFACE_HUB_CACHE")
    if cache:
        return Path(cache)
    home = os.environ.get("HF_HOME")
    if home:
        return Path(home) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _repo_dir_name(repo_id: str) -> str:
    return "models--" + repo_id.replace("/", "--")


def _disk_free_bytes(path: Path) -> int:
    """Free bytes on the filesystem holding ``path``. The models dir
    may not exist yet (nothing downloaded) — measure its nearest
    existing parent, not $HOME, or a small tmpfs would be reported
    as the big home disk."""
    target = Path(path)
    while not target.exists():
        parent = target.parent
        if parent == target:
            break
        target = parent
    try:
        return shutil.disk_usage(target).free
    except Exception:
        return shutil.disk_usage(Path.home()).free


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += (Path(root) / f).stat().st_size
                except Exception:
                    continue
    except Exception:
        pass
    return total


def _snapshot_dirs(repo_dir: Path) -> list[Path]:
    snaps = repo_dir / "snapshots"
    if not snaps.is_dir():
        return []
    return [p for p in snaps.iterdir() if p.is_dir()]


def _snapshot_has_weights(snap: Path) -> bool:
    try:
        for p in snap.iterdir():
            if p.suffix == ".safetensors":
                return True
            if p.name.startswith("pytorch_model") and p.suffix in (".bin", ".safetensors"):
                return True
            # AirLLM layer shards live in <snapshot>/splitted_model/
            # (or splitted_model.<compression>); a snapshot holding
            # only shards still counts as a usable downloaded model.
            if p.is_dir() and p.name.startswith("splitted_model"):
                return True
    except Exception:
        return False
    return False


def _device_for_this_pc() -> str:
    """AirLLM defaults to cuda:0, which fails on a CPU-only PC — pass
    the real device explicitly. Weak PCs are the whole point here."""
    try:
        import torch  # type: ignore
        return "cuda:0" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


class AirLLMProvider:
    """One loaded AirLLM model at a time, plus the on-disk catalogue."""

    def __init__(self, data_dir: Path | None = None):
        self.data_dir = Path(data_dir) if data_dir else Path.home()
        self._lock = threading.Lock()
        self._model = None
        self._loaded_name: str | None = None
        self._busy = False
        self._busy_what: str | None = None
        self._stop_requested = False

    # -- installation / status ----------------------------------------
    def is_installed(self) -> dict:
        try:
            airllm, torch = _import_airllm()
        except AirLLMNotInstalled:
            return {"installed": False, "airllm_version": None,
                    "torch_version": None, "cuda": False}
        version = getattr(airllm, "__version__", None)
        if not version:
            # AirLLM ships no __version__; ask the package metadata.
            try:
                from importlib.metadata import version as pkg_version
                version = pkg_version("airllm")
            except Exception:
                version = None
        return {"installed": True,
                "airllm_version": version,
                "torch_version": getattr(torch, "__version__", None),
                "cuda": bool(torch.cuda.is_available())}

    def status(self) -> dict:
        info = self.is_installed()
        hub = _hf_hub_dir()
        free = _disk_free_bytes(hub)
        with self._lock:
            loaded, busy, busy_what = self._loaded_name, self._busy, self._busy_what
        out = {**info,
               "models_dir": str(hub),
               "disk_free_bytes": int(free),
               "disk_free_gb": round(free / (1024 ** 3), 1),
               "loaded": loaded,
               "busy": busy,
               "busy_what": busy_what}
        return out

    def recommendations(self, ram_gb: float, gpu_vram_gb: float) -> dict:
        """Biggest-first suggestions for this hardware.

        ``ram_gb`` / ``gpu_vram_gb`` come from the sidecar's hardware
        detection. Every candidate shows the disk it needs (2x model
        size at peak) and its speed class; ones that do not fit the
        free disk are marked, not hidden. The one-click recommendation
        is the biggest model that fits the disk and is at worst "slow"
        — a "very slow" model is only recommended when nothing faster
        fits, and then the warning says so.
        """
        hub = _hf_hub_dir()
        free = _disk_free_bytes(hub)
        has_cuda = gpu_vram_gb > 0
        on_disk = {m["repo_id"] for m in self.list_models()}
        candidates = []
        for entry in SUGGESTED_MODELS:  # already biggest-first
            size_bytes = int(entry["size_gb"] * (1024 ** 3))
            needed = size_bytes * 2  # download + layer split at peak
            cls = speed_class(entry["params_b"], has_cuda, ram_gb)
            candidates.append({
                "repo_id": entry["repo_id"],
                "label": entry["label"],
                "params_b": entry["params_b"],
                "note": entry["note"],
                "size_gb": entry["size_gb"],
                "disk_needed_gb": round(needed / (1024 ** 3), 1),
                "disk_free_gb": round(free / (1024 ** 3), 1),
                "fits_disk": free >= needed,
                "speed_class": cls,
                "speed_note": SPEED_CLASSES[cls],
                "on_disk": entry["repo_id"] in on_disk,
            })
        recommended = None
        for c in candidates:
            if c["fits_disk"] and c["speed_class"] in ("usable", "slow"):
                recommended = c
                break
        if recommended is None:
            for c in candidates:
                if c["fits_disk"]:
                    recommended = c
                    break
        return {
            "ram_gb": ram_gb,
            "gpu_vram_gb": gpu_vram_gb,
            "has_cuda": has_cuda,
            "disk_free_gb": round(free / (1024 ** 3), 1),
            "candidates": candidates,
            "recommended": recommended,
            "recommendation_note": (
                "No model fits the free disk space — free up disk first."
                if recommended is None else
                f"Biggest model this PC can run: {recommended['label']} "
                f"({recommended['speed_class'].replace('_', ' ')} — "
                f"{recommended['speed_note']})"
                if recommended["speed_class"] == "very_slow" else
                f"Biggest model this PC can run: {recommended['label']}."
            ),
        }

    # -- on-disk catalogue ---------------------------------------------
    def list_models(self) -> list[dict]:
        hub = _hf_hub_dir()
        found = []
        if not hub.is_dir():
            return found
        for repo_dir in sorted(hub.glob("models--*")):
            if not repo_dir.is_dir():
                continue
            repo_id = repo_dir.name[len("models--"):].replace("--", "/", 1)
            snaps = _snapshot_dirs(repo_dir)
            weights = [s for s in snaps if _snapshot_has_weights(s)]
            if not weights:
                continue
            size = sum(_dir_size(s) for s in snaps)
            # A model is "split" when AirLLM's splitted_model dir exists
            # under any snapshot of the repo.
            split = False
            for snap in snaps:
                if (snap / "splitted_model").is_dir() or any(
                        p.is_dir() and p.name.startswith("splitted_model")
                        for p in snap.iterdir()):
                    split = True
                    break
            found.append({
                "repo_id": repo_id,
                "name": repo_id,
                "size": int(size),
                "split": split,
                "path": str(weights[0]),
            })
        return found

    def repo_size_from_hf(self, repo_id: str, timeout: float = 15.0) -> int | None:
        """Real download size in bytes from the Hugging Face API, or
        None when it cannot be reached (the table estimate is used
        then, and the caller says so)."""
        url = f"https://huggingface.co/api/models/{repo_id}?blobs=true"
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read() or b"{}")
        except Exception:
            return None
        total = 0
        for sib in data.get("siblings") or []:
            if isinstance(sib.get("size"), int):
                total += sib["size"]
        return total or None

    def disk_check(self, repo_id: str) -> dict:
        """Refuse honestly when the disk is too small: the download +
        split needs ~2x the model size free at peak."""
        hub = _hf_hub_dir()
        free = _disk_free_bytes(hub)
        real = self.repo_size_from_hf(repo_id)
        table = next((e for e in SUGGESTED_MODELS if e["repo_id"] == repo_id), None)
        estimated = real is None
        size = real if real is not None else (
            int(table["size_gb"] * (1024 ** 3)) if table else None)
        if size is None:
            # Unknown repo: we cannot know its size up front. Allow the
            # attempt, but say the check could not be made.
            return {"ok": True, "size_bytes": None, "needed_bytes": None,
                    "free_bytes": int(free), "estimated": True,
                    "warning": "Could not check this model's size first — the download starts blind. Make sure you have plenty of free disk."}
        needed = size * 2
        return {"ok": free >= needed, "size_bytes": int(size),
                "needed_bytes": int(needed), "free_bytes": int(free),
                "estimated": estimated,
                "error": (f"Not enough free disk: this model needs about "
                          f"{needed / (1024 ** 3):.1f} GB free (download + layer split), "
                          f"and this PC has {free / (1024 ** 3):.1f} GB free.")
                if free < needed else None}

    # -- download / load / unload / delete ------------------------------
    def _set_busy(self, what: str | None) -> None:
        with self._lock:
            self._busy = what is not None
            self._busy_what = what

    def _check_busy(self) -> None:
        with self._lock:
            if self._busy:
                raise AirLLMBusy(
                    f"AirLLM is busy ({self._busy_what}). Wait for it to finish, then try again.")

    def download_model(self, repo_id: str, on_event=None) -> dict:
        """Download + AirLLM layer split. ``on_event`` gets progress
        dicts (downloading / splitting / done). Runs in the calling
        thread; the sidecar runs it in a worker thread so the HTTP
        handler can stream the events."""
        if not REPO_RE.match(repo_id or ""):
            raise AirLLMError("Not a Hugging Face repo id — use org/name, e.g. Qwen/Qwen2.5-0.5B-Instruct.")
        self._check_busy()
        check = self.disk_check(repo_id)
        if not check["ok"]:
            raise AirLLMError(check["error"])
        _import_airllm()  # raises AirLLMNotInstalled with install help
        self._set_busy("download")
        try:
            if on_event:
                on_event({"type": "progress", "stage": "checking disk",
                          "detail": check.get("warning") or "Disk space OK."})
            from airllm import AutoModel  # type: ignore

            repo_dir = _hf_hub_dir() / _repo_dir_name(repo_id)
            total = check["size_bytes"]
            done_flag = threading.Event()
            result: dict = {}

            def _run():
                try:
                    # The split reuses the downloaded weights; the
                    # original is deleted afterwards to save disk.
                    # device= must be explicit: AirLLM defaults to
                    # cuda:0, which fails on a CPU-only PC.
                    AutoModel.from_pretrained(
                        repo_id, delete_original=True,
                        device=_device_for_this_pc())
                    result["ok"] = True
                except Exception as e:  # noqa: BLE001 — surfaced to the user
                    result["error"] = str(e)[:500]
                finally:
                    done_flag.set()

            thread = threading.Thread(target=_run, daemon=True)
            thread.start()
            # Poll the repo dir size while the download runs. The split
            # phase has a real signal: AirLLM writes shards into a
            # `splitted_model` dir, so once that appears the download
            # is done and the split has started (AirLLM gives no
            # progress callback, so the stage text says what is known).
            last_size = -1
            still = 0
            while not done_flag.wait(timeout=2):
                size = _dir_size(repo_dir)
                splitting = False
                try:
                    splitting = any(
                        p.is_dir() and p.name.startswith("splitted_model")
                        for snap in _snapshot_dirs(repo_dir)
                        for p in snap.iterdir())
                except Exception:
                    splitting = False
                if total and size >= total * 0.98 and size == last_size:
                    still += 1
                else:
                    still = 0
                last_size = size
                if on_event:
                    if splitting or still >= 2:
                        on_event({"type": "progress", "stage": "splitting",
                                  "downloaded": size, "total": total,
                                  "detail": "Downloaded — now splitting the model into layers (this takes a while)…"})
                    else:
                        on_event({"type": "progress", "stage": "downloading",
                                  "downloaded": size, "total": total or size,
                                  "detail": "Downloading the model from Hugging Face…"})
            thread.join()
            if result.get("error"):
                raise AirLLMError(f"AirLLM could not download {repo_id}: {result['error']}")
            if on_event:
                on_event({"type": "progress", "stage": "done",
                          "detail": f"{repo_id} is ready — load it to chat."})
            models = [m for m in self.list_models() if m["repo_id"] == repo_id]
            return {"ok": True, "repo_id": repo_id,
                    "model": models[0] if models else None}
        finally:
            self._set_busy(None)

    def load_model(self, name: str, on_event=None) -> dict:
        """Load one model (unloads the previous one). ``name`` is a
        repo id already on disk, or a local path to a snapshot."""
        self._check_busy()
        _import_airllm()
        target = (name or "").strip()
        if not target:
            raise AirLLMError("No model name.")
        # Resolve a repo id to its on-disk snapshot path when present —
        # loading from the path skips any re-download.
        if REPO_RE.match(target):
            on_disk = [m for m in self.list_models() if m["repo_id"] == target]
            if not on_disk:
                raise AirLLMError(
                    f"{target} is not downloaded yet — download it first in Settings → Models.")
            target = on_disk[0]["path"]
        elif not Path(target).exists():
            raise AirLLMError(f"No model at {target}.")
        with self._lock:
            if self._loaded_name == name or self._loaded_name == target:
                return {"ok": True, "loaded": self._loaded_name, "already": True}
        self._set_busy("load")
        try:
            if on_event:
                on_event({"type": "progress", "stage": "loading",
                          "detail": f"Loading {name}…"})
            from airllm import AutoModel  # type: ignore

            result: dict = {}

            def _run():
                try:
                    result["model"] = AutoModel.from_pretrained(
                        target, device=_device_for_this_pc())
                except Exception as e:  # noqa: BLE001
                    result["error"] = str(e)[:500]

            thread = threading.Thread(target=_run, daemon=True)
            thread.start()
            while thread.is_alive():
                thread.join(timeout=2)
                if on_event:
                    on_event({"type": "progress", "stage": "loading",
                              "detail": f"Loading {name}… (layers stream from disk; the first load takes a while)"})
            if result.get("error"):
                raise AirLLMError(f"AirLLM could not load {name}: {result['error']}")
            self.unload()
            self._model = result["model"]
            with self._lock:
                self._loaded_name = name
            if on_event:
                on_event({"type": "progress", "stage": "done",
                          "detail": f"{name} is loaded."})
            return {"ok": True, "loaded": name}
        finally:
            self._set_busy(None)

    def unload(self) -> dict:
        with self._lock:
            model, self._model = self._model, None
            self._loaded_name = None
        if model is not None:
            try:
                del model
            except Exception:
                pass
            gc.collect()
            try:
                import torch  # type: ignore
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
        return {"ok": True, "loaded": None}

    def delete_model(self, repo_id: str) -> dict:
        if not REPO_RE.match(repo_id or ""):
            raise AirLLMError("Not a Hugging Face repo id.")
        self._check_busy()
        with self._lock:
            if self._loaded_name == repo_id:
                self._model = None
                self._loaded_name = None
                gc.collect()
        repo_dir = _hf_hub_dir() / _repo_dir_name(repo_id)
        freed = _dir_size(repo_dir)
        if repo_dir.exists():
            shutil.rmtree(repo_dir, ignore_errors=True)
        return {"ok": True, "deleted": repo_id, "freed_bytes": int(freed)}

    # -- chat ------------------------------------------------------------
    def request_stop(self) -> None:
        """Stop takes effect after the current generation finishes —
        AirLLM's generate is one blocking call and cannot be
        interrupted mid-token. The reply is kept and marked stopped."""
        self._stop_requested = True

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    def chat(self, messages: list[dict], max_new_tokens: int = 256) -> tuple[str, int]:
        """Generate one reply with the loaded model.

        Returns (reply_text, new_tokens). Raises AirLLMError when no
        model is loaded, AirLLMBusy when another run is in flight.
        The generation is atomic — no token streaming inside AirLLM —
        so the caller word-chunks the reply for progressive display.
        """
        if not self._model:
            raise AirLLMError(
                "No AirLLM model is loaded yet — load one in Settings → Models first.")
        self._check_busy()
        self._stop_requested = False
        self._set_busy("chat")
        try:
            model = self._model
            tokenizer = model.tokenizer
            # Instruct models get the chat template; anything else gets
            # plain text, so a base model still answers.
            prompt = None
            try:
                if hasattr(tokenizer, "apply_chat_template"):
                    prompt = tokenizer.apply_chat_template(
                        [{"role": m.get("role", "user"), "content": m.get("content", "")}
                         for m in messages],
                        tokenize=False, add_generation_prompt=True)
            except Exception:
                prompt = None
            if not prompt:
                parts = []
                for m in messages:
                    role = m.get("role", "user")
                    if role == "system":
                        parts.append(m.get("content", ""))
                    elif role == "assistant":
                        parts.append(f"Assistant: {m.get('content', '')}")
                    else:
                        parts.append(f"User: {m.get('content', '')}")
                prompt = "\n".join(parts) + "\nAssistant:"
            inputs = tokenizer(prompt, return_tensors="pt", return_attention_mask=False,
                               truncation=True, max_length=4096, padding=False)
            input_ids = inputs["input_ids"]
            try:
                input_ids = input_ids.to(model.device)
            except Exception:
                pass
            result: dict = {}

            def _run():
                try:
                    out = model.generate(
                        input_ids, max_new_tokens=int(max_new_tokens),
                        use_cache=True, return_dict_in_generate=True)
                    result["out"] = out
                except Exception as e:  # noqa: BLE001
                    result["error"] = str(e)[:500]

            thread = threading.Thread(target=_run, daemon=True)
            thread.start()
            thread.join()
            if result.get("error"):
                raise AirLLMError(f"AirLLM generation failed: {result['error']}")
            out = result["out"]
            sequences = out.sequences[0]
            try:
                new_tokens = max(0, len(sequences) - int(input_ids.shape[1]))
                reply_ids = sequences[int(input_ids.shape[1]):]
            except Exception:
                new_tokens = 0
                reply_ids = sequences
            reply = tokenizer.decode(reply_ids, skip_special_tokens=True).strip()
            return reply, int(new_tokens)
        finally:
            self._set_busy(None)
