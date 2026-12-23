"""LocalBotz Engine — our own local inference inside the app.

Customers should not need Magnitude/Ollama/LM Studio: LocalBotz
downloads open GGUF models (only when the user clicks Download),
loads them with llama.cpp, and serves them to Creator Hub as the
"localbotz-engine" provider at $0. External providers stay optional.

Backend honesty:
  * Real inference needs llama-cpp-python (importable) or a bundled
    llama-server binary (LOCALBOTZ_LLAMA_SERVER). Windows bundling
    steps are in MERGE_NOTES.md — not faked here.
  * LOCALBOTZ_ENGINE_MOCK=1 selects a clearly-labeled mock backend
    for tests/demo plumbing. Mock replies say they are mock.
  * With neither, load/chat fail with plain instructions.

Model attribution/license stays visible: these are open models by
their original creators, run by LocalBotz Engine. A fine-tuned
"LocalBotz Model" is roadmap only.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.request
from pathlib import Path

import machine as machine_mod

# Engine catalog: advisor fields come from machine.CATALOG; here we
# add GGUF download + license. download_url is None where the model
# is license-gated on Hugging Face (user accepts terms there, then
# imports the GGUF) — we never bypass a gate.
# supports_thinking: model has a reasoning/thinking mode we can ask
# for; others get the toggle disabled in the UI with a note.
_ENGINE_EXTRA = {
    "qwen3.5-4b": {"quant": "Q4_K_M", "license": "Apache-2.0 (Qwen)",
                   "download_url": None, "sha256": None,
                   "supports_thinking": True},
    "gemma4-4b": {"quant": "Q4_K_M", "license": "Gemma Terms (Google)",
                  "download_url": None, "sha256": None,
                  "supports_thinking": False},
    "nemotron-bolt-e4b": {"quant": "Q4_K_M", "license": "NVIDIA Open Model License",
                          "download_url": None, "sha256": None,
                          "supports_thinking": True},
    "llama3.1-8b": {"quant": "Q4_K_M", "license": "Llama 3.1 Community License (Meta)",
                    "download_url": "https://huggingface.co/bartowski/Meta-Llama-3.1-8B-Instruct-GGUF/resolve/main/Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
                    "sha256": None, "supports_thinking": False},
    "qwen3.5-9b": {"quant": "Q4_K_M", "license": "Apache-2.0 (Qwen)",
                   "download_url": None, "sha256": None,
                   "supports_thinking": True},
    "gemma4-12b": {"quant": "Q4_K_M", "license": "Gemma Terms (Google)",
                   "download_url": None, "sha256": None,
                   "supports_thinking": False},
    "qwen2.5-14b": {"quant": "Q4_K_M", "license": "Apache-2.0 (Qwen)",
                    "download_url": "https://huggingface.co/Qwen/Qwen2.5-14B-Instruct-GGUF/resolve/main/qwen2.5-14b-instruct-q4_k_m.gguf",
                    "sha256": None, "supports_thinking": False},
    "llama3.1-70b": {"quant": "Q4_K_M", "license": "Llama 3.1 Community License (Meta)",
                     "download_url": None, "sha256": None,
                     "supports_thinking": False},
}

DEFAULT_SYSTEM_PROMPT = ("You are a helpful assistant running inside "
                         "LocalBotz Engine on the user's hardware.")

# Recommended per-model settings ("standard settings"). Each model
# keeps its own saved copy; reset returns to these.
_RECOMMENDED = {
    "thinking": "off",
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "temperature": 0.7,
    "max_output_tokens": 4096,
    "top_p": 0.95,
    "context_length": 8192,
    "gpu_layers": None,  # None = auto from fit advisor
    "seed": None,        # None = random each reply
}
_RECOMMENDED_BY_MODEL = {
    "qwen3.5-4b": {"temperature": 0.6},
    "qwen3.5-9b": {"temperature": 0.6, "max_output_tokens": 8192,
                    "context_length": 16384},
    "gemma4-12b": {"max_output_tokens": 8192, "context_length": 16384},
    "qwen2.5-14b": {"temperature": 0.6, "max_output_tokens": 8192,
                    "context_length": 16384},
    "llama3.1-70b": {"max_output_tokens": 8192, "context_length": 16384},
}


def recommended_settings(model_id: str) -> dict:
    return {**_RECOMMENDED, **_RECOMMENDED_BY_MODEL.get(model_id, {})}

CATALOG = [{**m, **_ENGINE_EXTRA.get(m["id"], {})} for m in machine_mod.CATALOG]


class EngineError(Exception):
    """Plain-words engine failure."""


def validate_settings(entry: dict, raw: dict) -> dict:
    """Clean + range-check per-model settings; plain-words errors."""
    if not isinstance(raw, dict):
        raise EngineError("Model settings must be an object.")
    merged = {**recommended_settings(entry["id"]),
              **{k: v for k, v in raw.items() if k in _RECOMMENDED}}

    thinking = str(merged["thinking"]).lower()
    if thinking not in ("off", "high"):
        raise EngineError("Thinking must be 'off' or 'high'.")
    if thinking == "high" and not entry.get("supports_thinking"):
        raise EngineError(
            f"{entry['name']} does not support a thinking mode.")
    merged["thinking"] = thinking

    prompt = merged["system_prompt"]
    if not isinstance(prompt, str) or len(prompt) > 4000:
        raise EngineError("System prompt must be text up to 4000 characters.")
    merged["system_prompt"] = prompt

    def _num(key, lo, hi, integer=False):
        value = merged[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise EngineError(f"{key} must be a number.")
        if integer:
            if int(value) != value:
                raise EngineError(f"{key} must be a whole number.")
            value = int(value)
        if not lo <= value <= hi:
            raise EngineError(f"{key} must be between {lo} and {hi}.")
        merged[key] = value

    _num("temperature", 0, 2)
    _num("top_p", 0.01, 1)
    _num("context_length", 512, 131072, integer=True)
    _num("max_output_tokens", 1, 32768, integer=True)
    if merged["max_output_tokens"] > merged["context_length"]:
        raise EngineError(
            "Max output tokens cannot exceed the context length.")

    gpu = merged["gpu_layers"]
    if gpu is not None:
        if isinstance(gpu, bool) or not isinstance(gpu, (int, float)) \
                or int(gpu) != gpu or not -1 <= gpu <= 999:
            raise EngineError(
                "GPU layers must be auto, -1 (all), or 0–999.")
        merged["gpu_layers"] = int(gpu)

    seed = merged["seed"]
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, (int, float)) \
                or int(seed) != seed or not 0 <= seed <= 2147483647:
            raise EngineError("Seed must be empty or 0–2147483647.")
        merged["seed"] = int(seed)
    return merged


def backend_kind() -> str:
    if os.environ.get("LOCALBOTZ_ENGINE_MOCK") == "1":
        return "mock"
    try:
        import llama_cpp  # noqa: F401
        return "llama-cpp-python"
    except Exception:
        pass
    if os.environ.get("LOCALBOTZ_LLAMA_SERVER"):
        return "llama-server"
    return "unavailable"


class EngineManager:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir) / "engine" / "models"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.loaded: dict | None = None  # {id, name, since, gpu_layers, backend}
        self._llm = None
        self.downloads: dict[str, dict] = {}
        self.idle_unload_minutes = 30
        self.ram_cap_gb = 0
        self._last_used = 0.0
        self.settings_path = Path(data_dir) / "engine" / "model-settings.json"
        self._settings: dict[str, dict] = {}
        try:
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self._settings = saved
        except Exception:
            self._settings = {}
        self.last_effective_params: dict | None = None
        # Custom models (HF Explore / folder imports) + model folders,
        # persisted next to settings. Catalog entries stay built-in.
        self.custom_path = Path(data_dir) / "engine" / "custom-models.json"
        self._custom: list[dict] = []
        self._folders: list[str] = []
        try:
            saved = json.loads(self.custom_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self._custom = saved.get("models") or []
                self._folders = saved.get("folders") or []
        except Exception:
            pass
        threading.Thread(target=self._idle_loop, daemon=True).start()

    # -- per-model settings ----------------------------------------------
    def get_settings(self, model_id: str) -> dict:
        entry = self._entry(model_id)
        saved = self._settings.get(model_id)
        settings = validate_settings(entry, saved) if saved \
            else recommended_settings(model_id)
        return {"id": model_id, "settings": settings,
                "recommended": recommended_settings(model_id),
                "supports_thinking": bool(entry.get("supports_thinking")),
                "customized": bool(saved)}

    def save_settings(self, model_id: str, raw: dict) -> dict:
        entry = self._entry(model_id)
        settings = validate_settings(entry, raw or {})
        with self._lock:
            self._settings[model_id] = settings
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.settings_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._settings, indent=2),
                           encoding="utf-8")
            tmp.replace(self.settings_path)
        reload_required = bool(
            self.loaded and self.loaded["id"] == model_id and (
                self.loaded.get("context_length") != settings["context_length"]
                or self.loaded.get("gpu_layers_setting") != settings["gpu_layers"]))
        return {**self.get_settings(model_id),
                "reload_required": reload_required}

    def reset_settings(self, model_id: str) -> dict:
        self._entry(model_id)
        with self._lock:
            self._settings.pop(model_id, None)
            tmp = self.settings_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._settings, indent=2),
                           encoding="utf-8")
            tmp.replace(self.settings_path)
        return {**self.get_settings(model_id), "reload_required": bool(
            self.loaded and self.loaded["id"] == model_id)}

    def resolve_params(self, model_id: str,
                       params: dict | None = None) -> dict:
        """Saved settings as defaults; per-request params win."""
        settings = self.get_settings(model_id)["settings"]
        params = params or {}
        effective = {
            "temperature": settings["temperature"],
            "top_p": settings["top_p"],
            "max_tokens": settings["max_output_tokens"],
            "seed": settings["seed"],
            "thinking": settings["thinking"],
            "system_prompt": settings["system_prompt"],
        }
        for key in ("temperature", "top_p", "seed"):
            if params.get(key) is not None:
                effective[key] = params[key]
        for key in ("max_tokens", "max_completion_tokens",
                    "max_output_tokens"):
            if params.get(key) is not None:
                effective["max_tokens"] = params[key]
                break
        return effective

    # -- catalog / installed -------------------------------------------
    def _all_entries(self) -> list[dict]:
        return CATALOG + self._custom

    def catalog(self, machine: dict | None = None) -> list[dict]:
        machine = machine or machine_mod.detect_machine()
        out = []
        for entry in self._all_entries():
            fit = machine_mod.fit_model(entry, machine)
            path = self._model_path(entry["id"])
            out.append({**fit, "quant": entry.get("quant"),
                        "license": entry.get("license"),
                        "downloadable": bool(entry.get("download_url")),
                        "installed": path.exists(),
                        "installed_gb": round(path.stat().st_size / 1024 ** 3, 2)
                        if path.exists() else 0,
                        "download": self.downloads.get(entry["id"]),
                        "loaded": bool(self.loaded and self.loaded["id"] == entry["id"]),
                        "ram_cap_gb": self.ram_cap_gb,
                        "over_ram_cap": bool(
                            self.ram_cap_gb
                            and fit["needed_gb"] > self.ram_cap_gb),
                        "supports_thinking": bool(entry.get("supports_thinking")),
                        "settings": self.get_settings(entry["id"])["settings"],
                        "recommended": recommended_settings(entry["id"]),
                        "settings_customized": entry["id"] in self._settings,
                        "display_name": f"LocalBotz Engine · {entry['name']}"})
        return out

    def _model_path(self, model_id: str) -> Path:
        return self.dir / f"{model_id}.gguf"

    def _entry(self, model_id: str) -> dict:
        for e in self._all_entries():
            if e["id"] == model_id:
                return e
        raise EngineError(f"Unknown model '{model_id}'.")

    # -- download (user-clicked only, resumable) ------------------------
    def start_download(self, model_id: str) -> dict:
        entry = self._entry(model_id)
        if not entry.get("download_url"):
            raise EngineError(
                f"{entry['name']} is license-gated or has no direct GGUF "
                "link yet. Accept its license on Hugging Face, download "
                "the GGUF, and import it — LocalBotz never bypasses a "
                "model license gate.")
        with self._lock:
            current = self.downloads.get(model_id)
            if current and current["status"] == "downloading":
                return current
            state = {"id": model_id, "status": "downloading",
                     "downloaded_gb": 0, "total_gb": entry["weights_gb"],
                     "error": None}
            self.downloads[model_id] = state
        threading.Thread(target=self._download, args=(entry, state),
                         daemon=True).start()
        return state

    def _download(self, entry: dict, state: dict) -> None:
        path = self._model_path(entry["id"])
        part = path.with_suffix(".gguf.part")
        try:
            headers = {}
            done = part.stat().st_size if part.exists() else 0
            if done:
                headers["Range"] = f"bytes={done}-"
            req = urllib.request.Request(entry["download_url"], headers=headers)
            with urllib.request.urlopen(req, timeout=60) as resp:
                if done and resp.status != 206:  # server ignored Range
                    done = 0
                total = int(resp.headers.get("Content-Length") or 0) + done
                mode = "ab" if done else "wb"
                with open(part, mode) as f:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        state["downloaded_gb"] = round(done / 1024 ** 3, 2)
                        if total:
                            state["total_gb"] = round(total / 1024 ** 3, 2)
            if entry.get("sha256"):
                digest = hashlib.sha256(part.read_bytes()).hexdigest()
                if digest != entry["sha256"]:
                    part.unlink(missing_ok=True)
                    raise EngineError("Download checksum mismatch — file removed. Try again.")
            part.rename(path)
            state["status"] = "done"
        except Exception as e:
            state["status"] = "error"
            state["error"] = str(e)

    def import_model(self, model_id: str, source_path: str) -> dict:
        self._entry(model_id)
        src = Path(source_path).expanduser()
        if not src.exists() or src.suffix.lower() != ".gguf":
            raise EngineError("Pick an existing .gguf file to import.")
        dest = self._model_path(model_id)
        if src.resolve() != dest.resolve():
            dest.write_bytes(src.read_bytes())
        return {"id": model_id, "installed": True}

    # -- custom models / folders / delete ------------------------------
    def _save_custom(self) -> None:
        self.custom_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.custom_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(
            {"models": self._custom, "folders": self._folders}, indent=2),
            encoding="utf-8")
        tmp.replace(self.custom_path)

    def register_custom(self, entry: dict) -> dict:
        """Add an HF/folder model to Your models. Download still only
        happens when the user clicks Download (start_download)."""
        import re as _re
        name = str(entry.get("name") or "").strip()
        if not name:
            raise EngineError("Model needs a name.")
        model_id = _re.sub(r"[^a-z0-9]+", "-",
                           str(entry.get("id") or name).lower()).strip("-")[:80]
        if any(e["id"] == model_id for e in self._all_entries()):
            return {"id": model_id, "already": True}
        gated = bool(entry.get("gated"))
        custom = {
            "id": model_id, "name": name,
            "weights_gb": float(entry.get("weights_gb") or 0),
            "ollama": "", "note": str(entry.get("note") or "Added from Explore"),
            "quant": entry.get("quant") or "GGUF",
            "license": entry.get("license") or "See model page",
            "download_url": None if gated else entry.get("download_url"),
            "sha256": None, "supports_thinking": bool(entry.get("supports_thinking")),
            "custom": True, "gated": gated,
            "source_url": entry.get("source_url"),
            "context_length": entry.get("context_length"),
        }
        with self._lock:
            self._custom.append(custom)
            self._save_custom()
        return {"id": model_id, "already": False, "gated": gated}

    def delete_model(self, model_id: str) -> dict:
        entry = self._entry(model_id)
        if self.loaded and self.loaded["id"] == model_id:
            self.unload()
        path = self._model_path(model_id)
        removed = path.exists()
        path.unlink(missing_ok=True)
        path.with_suffix(".gguf.part").unlink(missing_ok=True)
        with self._lock:
            self._custom = [e for e in self._custom if e["id"] != model_id]
            self._save_custom()
        return {"id": model_id, "file_removed": removed,
                "name": entry["name"]}

    def list_folders(self) -> dict:
        return {"folders": self._folders, "models_dir": str(self.dir)}

    def add_folder(self, folder: str) -> dict:
        """Register a model folder and import any .gguf found in it
        (copied into the engine models dir; originals untouched)."""
        src_dir = Path(folder or "").expanduser()
        if not src_dir.is_dir():
            raise EngineError("Pick an existing folder.")
        imported = []
        for gguf in sorted(src_dir.glob("*.gguf")):
            model_id = self.register_custom({
                "name": gguf.stem,
                "weights_gb": round(gguf.stat().st_size / 1024 ** 3, 2),
                "note": f"Imported from {src_dir}",
            })["id"]
            dest = self._model_path(model_id)
            if not dest.exists():
                dest.write_bytes(gguf.read_bytes())
            imported.append(model_id)
        with self._lock:
            if str(src_dir) not in self._folders:
                self._folders.append(str(src_dir))
            self._save_custom()
        return {"folder": str(src_dir), "imported": imported}

    # -- memory / idle limits (applied live, no restart) -----------------
    def apply_limits(self, ram_cap_gb=None,
                     idle_unload_minutes=None) -> dict:
        """Update the RAM cap / idle-unload settings in place.

        The idle loop re-reads ``idle_unload_minutes`` every cycle and
        ``load`` re-reads ``ram_cap_gb``, so changes take effect
        without restarting the sidecar. A cap lowered below the
        already-loaded model's estimate does not kill a running
        model; it is surfaced as ``ram_cap_warning`` and enforced on
        the next load.
        """
        if ram_cap_gb is not None:
            try:
                cap = float(ram_cap_gb)
            except (TypeError, ValueError):
                cap = 0.0
            self.ram_cap_gb = min(max(cap, 0.0), 1024.0)
        if idle_unload_minutes is not None:
            try:
                mins = int(idle_unload_minutes)
            except (TypeError, ValueError):
                mins = 30
            self.idle_unload_minutes = min(max(mins, 0), 1440)
        return {"ram_cap_gb": self.ram_cap_gb,
                "idle_unload_minutes": self.idle_unload_minutes,
                "ram_cap_warning": self.ram_cap_warning()}

    def ram_cap_warning(self) -> str | None:
        """Plain-words warning when the loaded model exceeds the cap."""
        if not self.loaded or not self.ram_cap_gb:
            return None
        est = float(self.loaded.get("weights_gb_estimate") or 0) + \
            float(self.loaded.get("context_gb_estimate") or 0)
        if est > self.ram_cap_gb:
            return (f"{self.loaded['name']} needs ~{est:.1f} GB, over "
                    f"your {self.ram_cap_gb:g} GB RAM cap. It stays "
                    "loaded until you unload it; the cap is enforced "
                    "on the next model load.")
        return None

    # -- load / unload ---------------------------------------------------
    def load(self, model_id: str, machine: dict | None = None) -> dict:
        entry = self._entry(model_id)
        kind = backend_kind()
        if kind == "unavailable":
            raise EngineError(
                "LocalBotz Engine backend is not installed in this build "
                "yet (llama.cpp). See MERGE_NOTES.md for the Windows "
                "bundling steps, or use Magnitude/Ollama meanwhile.")
        if kind != "mock" and not self._model_path(model_id).exists():
            raise EngineError(f"{entry['name']} is not downloaded yet — click Download first.")
        machine = machine or machine_mod.detect_machine()
        fit = machine_mod.fit_model(entry, machine)
        if fit["rating"] == "too_big":
            raise EngineError(
                f"{entry['name']} is too big for this machine "
                f"(needs ~{fit['needed_gb']} GB). Pick a smaller model.")
        if self.ram_cap_gb and fit["needed_gb"] > self.ram_cap_gb:
            raise EngineError(
                f"{entry['name']} needs ~{fit['needed_gb']} GB "
                f"(weights + context estimate), over your "
                f"{self.ram_cap_gb:g} GB RAM cap for local models. "
                "Pick a smaller model, or raise the cap in "
                "Settings → General → Memory limits.")
        settings = self.get_settings(model_id)["settings"]
        gpu_layers = settings["gpu_layers"] if settings["gpu_layers"] is not None \
            else (-1 if fit["rating"] == "runs_well" else 20)
        with self._lock:
            self._unload_locked()
            if kind == "llama-cpp-python":
                from llama_cpp import Llama
                self._llm = Llama(
                    model_path=str(self._model_path(model_id)),
                    n_gpu_layers=gpu_layers,
                    n_ctx=settings["context_length"], verbose=False)
            self.loaded = {
                "id": model_id, "name": entry["name"],
                "display_name": f"LocalBotz Engine · {entry['name']}",
                "since": int(time.time()), "gpu_layers": gpu_layers,
                "gpu_layers_setting": settings["gpu_layers"],
                "context_length": settings["context_length"],
                "settings": settings,
                "backend": kind, "rating": fit["rating"],
                "weights_gb_estimate": entry["weights_gb"],
                "context_gb_estimate": round(fit["needed_gb"] - entry["weights_gb"], 1),
                "license": entry.get("license"),
            }
            self._last_used = time.time()
            return dict(self.loaded)

    def _unload_locked(self) -> None:
        self._llm = None
        self.loaded = None

    def unload(self) -> dict:
        with self._lock:
            was = self.loaded["id"] if self.loaded else None
            self._unload_locked()
        return {"unloaded": was}

    def _idle_loop(self) -> None:
        while True:
            time.sleep(30)
            if (self.loaded and self.idle_unload_minutes > 0
                    and time.time() - self._last_used > self.idle_unload_minutes * 60):
                self.unload()

    def status(self) -> dict:
        return {"backend": backend_kind(), "loaded": self.loaded,
                "idle_unload_minutes": self.idle_unload_minutes,
                "ram_cap_gb": self.ram_cap_gb,
                "ram_cap_warning": self.ram_cap_warning(),
                "downloads": list(self.downloads.values()),
                "models_dir": str(self.dir)}

    # -- inference ---------------------------------------------------------
    def chat(self, messages: list[dict], on_text=None,
             params: dict | None = None) -> tuple[str, int]:
        """Returns (text, tokens_estimate). Mock is labeled mock.

        Saved per-model settings are the defaults; OpenAI-compatible
        per-request params (temperature/top_p/max_tokens/seed) win —
        hub routing passes them through unchanged.
        """
        if not self.loaded:
            raise EngineError(
                "No model is loaded in LocalBotz Engine. Open Hub → "
                "Your machine and load one.")
        self._last_used = time.time()
        effective = self.resolve_params(self.loaded["id"], params)
        self.last_effective_params = effective
        messages = list(messages or [])
        if not any(m.get("role") == "system" for m in messages):
            prompt = effective["system_prompt"].strip()
            if effective["thinking"] == "high":
                prompt = (prompt + "\nThink step by step before "
                          "answering.").strip()
            if prompt:
                messages.insert(0, {"role": "system", "content": prompt})
        kind = self.loaded["backend"]
        if kind == "mock":
            text = (f"[LocalBotz Engine mock backend — not real inference] "
                    f"{self.loaded['name']} would answer here.")
            if on_text:
                on_text(text)
            return text, 16
        if kind == "llama-cpp-python" and self._llm is not None:
            parts = []
            kwargs = {"temperature": effective["temperature"],
                      "top_p": effective["top_p"],
                      "max_tokens": effective["max_tokens"]}
            if effective["seed"] is not None:
                kwargs["seed"] = effective["seed"]
            stream = self._llm.create_chat_completion(
                messages=messages, stream=True, **kwargs)
            for chunk in stream:
                piece = (chunk["choices"][0]["delta"] or {}).get("content") or ""
                if piece:
                    parts.append(piece)
                    if on_text:
                        on_text("".join(parts))
            text = "".join(parts)
            return text, max(1, len(text) // 4)
        raise EngineError(
            "llama-server backend is configured but not wired in this "
            "build yet — see MERGE_NOTES.md bundling steps.")
