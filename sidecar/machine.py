"""Your machine — hardware detection + local-model fit advisor.

Best-effort, honest detection: nvidia-smi when present, Windows WMI
via PowerShell, macOS system_profiler, Linux /proc + lspci. Anything
we cannot read is reported as unknown (null), never invented.
Integrated GPUs share system RAM, so their "VRAM" is not dedicated —
the fit advisor treats unknown/shared VRAM conservatively.

Model sizes are approximate Q4-quantized weights, labeled estimates
in the UI. Fit rules (documented, unit-tested):
  needed  = weights * 1.15 + 1.0 GB (context + overhead estimate)
  Runs well            needed <= 92% of dedicated VRAM
                       (or, with no GPU, <= 40% of RAM — CPU, slow)
  Runs (RAM offload)   needed <= VRAM + 60% of RAM, and disk fits
  Too big              otherwise
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.request

# name, params class, approx Q4 weights GB, ollama tag (approx), note
CATALOG = [
    {"id": "qwen3.5-4b", "name": "Qwen 3.5 4B", "weights_gb": 2.7,
     "ollama": "qwen3.5:4b", "note": "Fast everyday chat and coding help"},
    {"id": "gemma4-4b", "name": "Gemma 4 (4B class)", "weights_gb": 2.8,
     "ollama": "gemma4:e4b", "note": "Light, friendly general model"},
    {"id": "nemotron-bolt-e4b", "name": "Nemotron Bolt E4B", "weights_gb": 2.9,
     "ollama": "", "note": "Efficient small model (Magnitude catalog)"},
    {"id": "llama3.1-8b", "name": "Llama 3.1 8B", "weights_gb": 4.9,
     "ollama": "llama3.1:8b", "note": "Strong all-rounder"},
    {"id": "qwen3.5-9b", "name": "Qwen 3.5 9B", "weights_gb": 5.8,
     "ollama": "qwen3.5:9b", "note": "Better reasoning, still local-friendly"},
    {"id": "gemma4-12b", "name": "Gemma 4 12B", "weights_gb": 7.5,
     "ollama": "gemma4:12b", "note": "Quality step up; needs offload on 8 GB GPUs"},
    {"id": "qwen2.5-14b", "name": "Qwen 2.5 14B", "weights_gb": 9.0,
     "ollama": "qwen2.5:14b", "note": "Strong coding/office model with RAM offload"},
    {"id": "llama3.1-70b", "name": "Llama 3.1 70B", "weights_gb": 40.0,
     "ollama": "llama3.1:70b", "note": "Server-class; shown so the limit is clear"},
]

_cache: dict = {"at": 0.0, "data": None}


def _run(cmd: list[str], timeout: int = 6) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout).stdout.strip()
    except Exception:
        return ""


def _ram() -> tuple[float, float]:
    total = free = 0
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            mem = {}
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    mem[parts[0][:-1]] = int(parts[1]) * 1024
        total, free = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
    except Exception:
        pass
    if not total and platform.system() == "Windows":
        out = _run(["powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory"])
        total = int(re.sub(r"[^0-9]", "", out) or 0)
    if not total and platform.system() == "Darwin":
        total = int(_run(["sysctl", "-n", "hw.memsize"]) or 0)
    if not total:
        try:
            total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            free = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except Exception:
            pass
    gb = 1024 ** 3
    return round(total / gb, 1) if total else 0.0, round(free / gb, 1) if free else 0.0


def _gpu() -> dict | None:
    nvidia = shutil.which("nvidia-smi")
    if nvidia:
        out = _run([nvidia, "--query-gpu=name,memory.total,memory.used",
                    "--format=csv,noheader"])
        if out:
            parts = [p.strip() for p in out.splitlines()[0].split(",")]
            if len(parts) >= 2:
                vram_mib = int(re.sub(r"[^0-9]", "", parts[1]) or 0)
                used_mib = int(re.sub(r"[^0-9]", "", parts[2]) or 0) if len(parts) > 2 else 0
                return {"name": parts[0], "vram_gb": round(vram_mib / 1024, 1),
                        "vram_used_gb": round(used_mib / 1024, 1),
                        "shared": False, "source": "nvidia-smi"}
    system = platform.system()
    if system == "Windows":
        out = _run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_VideoController | "
                    "Select-Object -First 1 Name,AdapterRAM | ConvertTo-Json"])
        try:
            data = json.loads(out)
            ram = int(data.get("AdapterRAM") or 0)
            # AdapterRAM is a 32-bit field and caps ~4 GB on many
            # drivers; report name always, VRAM only when plausible.
            return {"name": data.get("Name") or "Unknown GPU",
                    "vram_gb": round(ram / 1024 ** 3, 1) if 0 < ram < 4 * 1024 ** 3 else None,
                    "vram_used_gb": None, "shared": ram == 0,
                    "source": "WMI (VRAM may be capped by driver)"}
        except Exception:
            pass
    if system == "Darwin":
        out = _run(["system_profiler", "SPDisplaysDataType", "-json"])
        try:
            items = json.loads(out)["SPDisplaysDataType"]
            first = items[0]
            return {"name": first.get("sppci_model") or "Apple GPU",
                    "vram_gb": None, "vram_used_gb": None, "shared": True,
                    "source": "system_profiler (unified memory)"}
        except Exception:
            pass
    if system == "Linux":
        out = _run(["lspci"])
        for line in out.splitlines():
            if "VGA" in line or "3D controller" in line:
                return {"name": line.split(": ", 1)[-1].strip(),
                        "vram_gb": None, "vram_used_gb": None, "shared": True,
                        "source": "lspci (VRAM unknown)"}
    return None


def _cpu() -> dict:
    name = platform.processor() or ""
    system = platform.system()
    if system == "Linux":
        try:
            for line in open("/proc/cpuinfo", encoding="utf-8").readlines():
                if line.startswith("model name"):
                    name = line.split(":", 1)[1].strip()
                    break
        except Exception:
            pass
    elif system == "Windows":
        name = _run(["powershell", "-NoProfile", "-Command",
                     "(Get-CimInstance Win32_Processor).Name"]) or name
    elif system == "Darwin":
        name = _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or name
    return {"name": name or "Unknown CPU", "cores": os.cpu_count() or 0}


def detect_machine(refresh: bool = False) -> dict:
    now = time.time()
    if not refresh and _cache["data"] and now - _cache["at"] < 60:
        return _cache["data"]
    ram_total, ram_free = _ram()
    try:
        disk = shutil.disk_usage(os.path.expanduser("~"))
        disk_free = round(disk.free / 1024 ** 3, 1)
        disk_total = round(disk.total / 1024 ** 3, 1)
    except Exception:
        disk_free = disk_total = 0.0
    data = {
        "machine_name": platform.node() or "This computer",
        "os": f"{platform.system()} {platform.release()}".strip(),
        "cpu": _cpu(),
        "ram_total_gb": ram_total,
        "ram_free_gb": ram_free,
        "gpu": _gpu(),
        "disk_free_gb": disk_free,
        "disk_total_gb": disk_total,
        "detected_at": int(now),
    }
    data["models"] = [fit_model(m, data) for m in CATALOG]
    _cache.update(at=now, data=data)
    return data


def fit_model(model: dict, machine: dict) -> dict:
    """Rate one catalog model for this machine. Pure + unit-tested."""
    weights = float(model["weights_gb"])
    needed = round(weights * 1.15 + 1.0, 1)  # context + overhead estimate
    gpu = machine.get("gpu") or {}
    vram = float(gpu.get("vram_gb") or 0)
    ram = float(machine.get("ram_total_gb") or 0)
    disk_free = float(machine.get("disk_free_gb") or 0)
    if disk_free and weights > disk_free:
        rating, speed = "too_big", "not enough free disk"
    elif vram and needed <= vram * 0.92:
        rating, speed = "runs_well", "fast (fully on GPU)"
    elif not vram and ram and needed <= ram * 0.4:
        rating, speed = "runs_well", "CPU speed (no dedicated GPU detected)"
    elif needed <= vram + ram * 0.6:
        rating, speed = "offload", "slower (partly in system RAM)"
    else:
        rating, speed = "too_big", "needs more VRAM/RAM"
    return {**model, "needed_gb": needed, "rating": rating, "speed": speed,
            "est_tok_per_sec": estimate_tok_per_sec(weights, rating, vram),
            "gpu_fit_fraction": round(min(1.0, vram / needed), 2) if vram and needed else 0,
            "fit_label": {"runs_well": "Fits in GPU" if vram else "Runs on CPU/RAM",
                          "offload": "Partly in RAM (offload)",
                          "too_big": "Doesn't fit"}[rating]}


def estimate_tok_per_sec(weights_gb: float, rating: str,
                         vram_gb: float = 0) -> float | None:
    """Rough generation-speed estimate (labeled estimate in UI;
    replaced by measured Usage speed once the model has run).
    Heuristic: smaller weights + full-GPU residency = faster;
    RAM offload is several times slower. Not a benchmark."""
    if rating == "too_big" or weights_gb <= 0:
        return None
    base = 55.0 / (weights_gb ** 0.55)  # ~27 tok/s @3GB, ~14 @9GB on GPU
    if rating == "offload":
        base *= 0.35
    elif not vram_gb:
        base *= 0.25  # CPU-only
    return max(1.0, round(base, 1))


def _get_json(url: str, timeout: int = 2) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except Exception:
        return None


def provider_status() -> dict:
    """Live local providers: reachable + models they report."""
    out = {}
    mag = _get_json("http://127.0.0.1:10100/inference/v1/models")
    out["magnitude"] = {
        "label": "Magnitude", "reachable": mag is not None,
        "url": "http://127.0.0.1:10100/inference/v1",
        "models": [m.get("id") for m in (mag or {}).get("data", []) if m.get("id")],
    }
    ollama = _get_json("http://127.0.0.1:11434/api/tags")
    loaded = _get_json("http://127.0.0.1:11434/api/ps")
    out["ollama"] = {
        "label": "Ollama", "reachable": ollama is not None,
        "url": "http://127.0.0.1:11434/v1",
        "models": [m.get("name") for m in (ollama or {}).get("models", []) if m.get("name")],
        "loaded": [{"name": m.get("name"),
                    "size_gb": round((m.get("size") or 0) / 1024 ** 3, 1),
                    "vram_gb": round((m.get("size_vram") or 0) / 1024 ** 3, 1)}
                   for m in (loaded or {}).get("models", [])],
    }
    lm = _get_json("http://127.0.0.1:1234/v1/models")
    out["lmstudio"] = {
        "label": "LM Studio", "reachable": lm is not None,
        "url": "http://127.0.0.1:1234/v1",
        "models": [m.get("id") for m in (lm or {}).get("data", []) if m.get("id")],
    }
    return out
