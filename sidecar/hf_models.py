"""Hugging Face GGUF discovery for the Models -> Explore tab.

Search/resolve only — downloading happens in engine.py and only on
an explicit user click. Gated models are flagged, never bypassed:
the UI shows the license/import path instead of a download button.

Fit assessment reuses machine.fit_model so Explore verdicts match
the Your-machine advisor exactly. Est. tok/s is a labeled estimate.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request

import machine as machine_mod

HF_API = os.environ.get("LOCALBOTZ_HF_API", "https://huggingface.co/api")

# Families llama.cpp (the LocalBotz Engine backend) can load GGUFs
# for. Honest scope: exact support depends on the bundled llama.cpp
# build; anything else is shown as "may not load".
SUPPORTED_FAMILIES = [
    "Llama", "Qwen", "Gemma", "Mistral / Mixtral", "Phi",
    "DeepSeek (distills)", "Nemotron", "Command R", "Granite",
    "SmolLM", "StarCoder",
]

_QUANT_RE = re.compile(
    r"(IQ\d[\w-]*|Q\d(?:_K(?:_[SML])?|_\d)?|BF16|F16|F32)", re.IGNORECASE)
_UNCENSORED_RE = re.compile(
    r"uncensor|abliterat|unrestricted|nsfw", re.IGNORECASE)
_FINETUNE_RE = re.compile(
    r"finetune|fine-tune|lora|dpo|sft|instruct.*tune", re.IGNORECASE)


def parse_hf_link(text: str) -> dict | None:
    """'https://huggingface.co/owner/repo[/resolve/main/file.gguf]'
    or bare 'owner/repo' -> {repo, file} or None."""
    text = (text or "").strip()
    if not text:
        return None
    if "huggingface.co/" in text:
        text = text.split("huggingface.co/", 1)[1]
    text = text.split("?")[0].strip("/")
    parts = [p for p in text.split("/") if p]
    if len(parts) < 2:
        return None
    repo = f"{parts[0]}/{parts[1]}"
    file = None
    if len(parts) >= 5 and parts[2] in ("resolve", "blob"):
        file = "/".join(parts[4:])
    elif len(parts) >= 3 and parts[-1].lower().endswith(".gguf"):
        file = parts[-1]
    return {"repo": repo, "file": file}


def _quants_of(model: dict, machine: dict) -> list[dict]:
    quants = []
    for sib in model.get("siblings") or []:
        name = sib.get("rfilename") or ""
        if not name.lower().endswith(".gguf"):
            continue
        if "mmproj" in name.lower():
            continue  # vision projector, not a chat model
        size_gb = round((sib.get("size") or 0) / 1024 ** 3, 2)
        match = _QUANT_RE.search(name)
        quant = match.group(1).upper() if match else "GGUF"
        fit = machine_mod.fit_model(
            {"id": name, "name": name, "weights_gb": size_gb or 0.1}, machine)
        quants.append({
            "file": name, "quant": quant, "size_gb": size_gb,
            "rating": fit["rating"], "fit_label": fit["fit_label"],
            "est_tok_per_sec": fit["est_tok_per_sec"],
            "gpu_fit_fraction": fit["gpu_fit_fraction"],
            "needed_gb": fit["needed_gb"],
        })
    # Best quant: largest that runs well (best quality fully on GPU);
    # if none fits GPU, smallest offload (fastest); else smallest.
    def rank(q):
        order = {"runs_well": 2, "offload": 1, "too_big": 0}[q["rating"]]
        return (order, q["size_gb"] if order == 2 else -q["size_gb"])
    quants.sort(key=rank, reverse=True)
    for i, q in enumerate(quants):
        q["best"] = i == 0 and q["rating"] != "too_big"
    return quants


def parse_hf_models(payload, machine: dict,
                    filter_tab: str = "popular") -> list[dict]:
    """HF API list payload -> Explore rows with fit verdicts."""
    rows = []
    for model in payload or []:
        if not isinstance(model, dict):
            continue
        repo = model.get("id") or model.get("modelId") or ""
        if not repo:
            continue
        tags = model.get("tags") or []
        haystack = f"{repo} {' '.join(tags)}"
        if filter_tab == "uncensored" and not _UNCENSORED_RE.search(haystack):
            continue
        if filter_tab == "finetunes" and not (
                _FINETUNE_RE.search(haystack)
                or "finetune" in [str(t).lower() for t in tags]):
            continue
        quants = _quants_of(model, machine)
        best = quants[0] if quants else None
        rows.append({
            "repo": repo,
            "author": model.get("author") or repo.split("/")[0],
            "downloads": int(model.get("downloads") or 0),
            "likes": int(model.get("likes") or 0),
            "gated": bool(model.get("gated")),
            "license": next((t.split(":", 1)[1] for t in tags
                             if str(t).startswith("license:")), None),
            "quant_count": len(quants),
            "quants": quants,
            "best_quant": best,
            "rating": best["rating"] if best else "unknown",
            "fit_label": best["fit_label"] if best else "Size unknown",
            "est_tok_per_sec": best["est_tok_per_sec"] if best else None,
            "url": f"https://huggingface.co/{repo}",
        })
    return rows


def _get_json(url: str, timeout: int = 15):
    req = urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": "LocalBotz-Desktop"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read() or b"[]")


def search_hf(query: str, machine: dict, filter_tab: str = "popular",
              fetcher=None, limit: int = 20) -> dict:
    """Search HF for GGUF models. fetcher(url)->payload for tests."""
    params = urllib.parse.urlencode({
        "search": query or "", "filter": "gguf", "sort": "downloads",
        "direction": "-1", "limit": str(limit), "full": "true",
        "blobs": "true",
    })
    url = f"{HF_API}/models?{params}"
    try:
        payload = fetcher(url) if fetcher else _get_json(url)
    except Exception as e:
        return {"ok": False, "results": [],
                "error": f"Could not reach Hugging Face: {e}"}
    return {"ok": True, "filter": filter_tab,
            "results": parse_hf_models(payload, machine, filter_tab)}


def resolve_hf_link(link: str, machine: dict, fetcher=None) -> dict:
    """Paste-a-link: resolve repo (+ optional file) to quant rows."""
    parsed = parse_hf_link(link)
    if not parsed:
        return {"ok": False,
                "error": "Paste a Hugging Face model link or owner/repo."}
    url = f"{HF_API}/models/{parsed['repo']}?blobs=true"
    try:
        payload = fetcher(url) if fetcher else _get_json(url)
    except Exception as e:
        return {"ok": False,
                "error": f"Could not resolve {parsed['repo']}: {e}"}
    rows = parse_hf_models([payload], machine)
    if not rows:
        return {"ok": False, "error": f"No GGUF files found in {parsed['repo']}."}
    row = rows[0]
    if parsed["file"]:
        row["quants"] = [q for q in row["quants"]
                         if q["file"] == parsed["file"]] or row["quants"]
        row["best_quant"] = row["quants"][0]
    return {"ok": True, "result": row}
