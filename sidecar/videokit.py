#!/usr/bin/env python3
"""LocalBotz Video Kit — script-to-video pipeline core (Webginet Team).

Original implementation. Official APIs only, with the user's own keys
entered in the app and read server-side from the LocalBotz secret
store (never returned by any endpoint, never pooled/shared):

  * ElevenLabs — official API:
    ``POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}``
    with the ``xi-api-key`` header; the response body is the audio.
  * ai33 (ai33.pro) — the provider's documented v3 API (checked
    2026-12): ``POST {AI33_BASE_URL}/v3/text-to-speech`` as multipart
    form data (``text``, ``voice_id``; voice ids carry a provider
    prefix such as ``elevenlabs_…``) with the ``xi-api-key`` header.
    Generation is asynchronous: the create call returns a task id,
    ``GET {base}/v1/task/{task_id}`` is polled until an audio URL
    appears, and the audio is downloaded. The response handling is
    defensive — a direct audio body or a JSON audio URL in the create
    response is also accepted — and the base URL is configurable via
    the ``AI33_BASE_URL`` environment variable (default
    ``https://api.ai33.pro``).

Pipeline: project (script + media) -> scene split -> voiceover ->
ffmpeg loudnorm mastering (I=-14:TP=-1.5:LRA=11) -> ffmpeg render
(slideshow/clips scaled+padded to the project size, default
2560x1440 / 1440p, voiceover muxed or silent, ``h264_nvenc`` when
ffmpeg lists it and it actually works, else ``libx264``).

Stdlib only. HTTP and subprocess are injectable so the whole core is
unit-testable offline with mocks.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

VOICE_PROVIDERS = ("elevenlabs", "ai33", "none")
SECRET_NAMES = {"elevenlabs": "elevenlabs-api-key", "ai33": "ai33-api-key"}
ELEVENLABS_BASE_URL = "https://api.elevenlabs.io"
DEFAULT_AI33_BASE_URL = "https://api.ai33.pro"
LOUDNORM_FILTER = "loudnorm=I=-14:TP=-1.5:LRA=11"
DEFAULT_WIDTH = 2560
DEFAULT_HEIGHT = 1440
STALL_AFTER_SECONDS = 10 * 60

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


class VideoKitError(Exception):
    """User-facing pipeline error (message is safe to show as-is)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def media_type(path: str) -> str:
    ext = Path(str(path)).suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in AUDIO_EXTS:
        return "audio"
    return "other"


# ---------------------------------------------------------------- scenes
def split_scenes(script: str, media: list | None = None) -> list:
    """Split a script into scenes: paragraphs first, lines when the
    script is a single paragraph. Media is assigned round-robin."""
    text = str(script or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(paragraphs) == 1:
        lines = [ln.strip() for ln in paragraphs[0].split("\n") if ln.strip()]
        parts = lines if len(lines) > 1 else paragraphs
    else:
        # A paragraph may still hold several lines; keep it as one
        # scene (one narration beat) with whitespace normalised.
        parts = [" ".join(p.split()) for p in paragraphs]
    media = [str(m) for m in (media or []) if str(m).strip()]
    scenes = []
    for i, part in enumerate(parts):
        words = len(part.split())
        scenes.append({
            "index": i,
            "text": part,
            "media": media[i % len(media)] if media else None,
            # ~150 wpm narration pace; a planning estimate only.
            "estimated_seconds": round(max(2.0, words / 2.5), 1),
        })
    return scenes


# ------------------------------------------------------- footage scoring
def ffprobe_media(path: str, ffprobe: str | None = None, runner=None) -> dict:
    """Duration/resolution via ffprobe; {} when unavailable."""
    exe = ffprobe or shutil.which("ffprobe")
    if not exe or not Path(path).exists():
        return {}
    runner = runner or subprocess.run
    try:
        proc = runner(
            [exe, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=15)
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return {}
    out = {}
    try:
        out["duration_seconds"] = round(float(data["format"]["duration"]), 2)
    except Exception:
        pass
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video" and stream.get("width"):
            out["width"] = int(stream["width"])
            out["height"] = int(stream.get("height") or 0)
            break
    return out


def score_media(path: str, probe_fn=None) -> dict:
    """Heuristic footage score (0-100).

    PLACEHOLDER: this is a simple file/probe heuristic (exists, type,
    size, duration, resolution), not a content judgement. A later
    version scores frames with a local model; the shape stays the
    same so the UI does not change.
    """
    p = Path(str(path))
    kind = media_type(str(path))
    exists = p.is_file()
    size = p.stat().st_size if exists else 0
    probe = {}
    if exists and kind in ("video", "image", "audio"):
        try:
            probe = (probe_fn or ffprobe_media)(str(path)) or {}
        except Exception:
            probe = {}
    reasons = []
    score = 0
    if not exists:
        reasons.append("file not found")
    else:
        base = {"video": 40, "image": 30, "audio": 10}.get(kind, 5)
        score += base
        reasons.append(f"{kind} file")
        if size >= 10 * 1024 * 1024:
            score += 20; reasons.append("large file (>=10 MB)")
        elif size >= 1024 * 1024:
            score += 15; reasons.append(">=1 MB")
        elif size >= 100 * 1024:
            score += 10; reasons.append(">=100 KB")
        elif size > 0:
            score += 5; reasons.append("small file")
        duration = probe.get("duration_seconds")
        if duration:
            if duration >= 10:
                score += 15; reasons.append(f"{duration}s long")
            elif duration >= 3:
                score += 10; reasons.append(f"{duration}s long")
            else:
                score += 5; reasons.append(f"very short ({duration}s)")
        width = probe.get("width")
        if width:
            if width >= 2560:
                score += 25; reasons.append(f"{width}px wide (1440p+)")
            elif width >= 1920:
                score += 20; reasons.append(f"{width}px wide (1080p)")
            elif width >= 1280:
                score += 12; reasons.append(f"{width}px wide (720p)")
            elif width >= 640:
                score += 5; reasons.append(f"{width}px wide")
            else:
                reasons.append(f"low resolution ({width}px wide)")
    return {
        "path": str(path),
        "exists": exists,
        "type": kind,
        "size_bytes": size,
        "duration_seconds": probe.get("duration_seconds"),
        "width": probe.get("width"),
        "height": probe.get("height"),
        "score": max(0, min(100, score)),
        "label": "heuristic placeholder (file/probe only; local-model "
                 "content scoring comes later)",
        "reasons": reasons,
    }


# ------------------------------------------------------------- http layer
def default_http(method: str, url: str, headers: dict, body: bytes | None):
    """Injectable HTTP: returns (status, headers-dict, body-bytes)."""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()) if e.headers else {}, e.read()


def _error_detail(status: int, body: bytes, provider: str) -> str:
    detail = ""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
        err = data.get("detail") or data.get("error") or data.get("message")
        if isinstance(err, dict):
            detail = str(err.get("message") or err)
        elif err:
            detail = str(err)
    except Exception:
        detail = body.decode("utf-8", "replace")[:200].strip()
    return (f"{provider} request failed (HTTP {status})"
            + (f": {detail}" if detail else ""))


def chunk_text(text: str, limit: int = 4500) -> list:
    """Split long narration on sentence boundaries for TTS limits."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return [text] if text else []
    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks, current = [], ""
    for sentence in sentences:
        while len(sentence) > limit:  # one huge sentence: hard split
            if current:
                chunks.append(current); current = ""
            chunks.append(sentence[:limit]); sentence = sentence[limit:]
        if current and len(current) + 1 + len(sentence) > limit:
            chunks.append(current); current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


# -------------------------------------------------------------- ElevenLabs
def build_elevenlabs_request(voice_id: str, text: str, api_key: str):
    """(url, headers, json-body) for the official ElevenLabs TTS API."""
    url = (f"{ELEVENLABS_BASE_URL}/v1/text-to-speech/"
           f"{urllib.parse.quote(str(voice_id), safe='')}")
    headers = {"xi-api-key": api_key, "Content-Type": "application/json",
               "Accept": "audio/mpeg"}
    body = {
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
    }
    return url, headers, body


def elevenlabs_tts(text: str, voice_id: str, api_key: str, http=None) -> bytes:
    if not voice_id:
        raise VideoKitError(
            "ElevenLabs voiceover needs a voice_id (pick a voice in "
            "Video Kit settings).")
    http = http or default_http
    parts = []
    for chunk in chunk_text(text):
        url, headers, body = build_elevenlabs_request(voice_id, chunk, api_key)
        status, _h, data = http("POST", url, headers,
                                json.dumps(body).encode())
        if status != 200 or not data:
            raise VideoKitError(_error_detail(status, data, "ElevenLabs"))
        parts.append(data)
    if not parts:
        raise VideoKitError("Nothing to narrate: the script is empty.")
    # MP3 frames concatenate cleanly enough for a voiceover track;
    # ffmpeg mastering/rendering re-encodes the audio anyway.
    return b"".join(parts)


# -------------------------------------------------------------------- ai33
def build_multipart(fields: dict, boundary: str | None = None):
    boundary = boundary or f"----localbotz{uuid.uuid4().hex}"
    chunks = []
    for name, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n{value}\r\n'.encode())
    chunks.append(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


def build_ai33_request(text: str, voice_id: str, api_key: str,
                       base_url: str | None = None):
    """(url, headers, multipart-body) for ai33 v3 text-to-speech."""
    base = (base_url or os.environ.get("AI33_BASE_URL")
            or DEFAULT_AI33_BASE_URL).rstrip("/")
    content_type, body = build_multipart(
        {"text": text, "voice_id": str(voice_id)})
    headers = {"xi-api-key": api_key,
               "Authorization": f"Bearer {api_key}",
               "Content-Type": content_type}
    return f"{base}/v3/text-to-speech", headers, body


_AUDIO_URL_KEYS = ("audio_url", "download_url", "file_url", "output_url",
                   "result_url", "url")


def _find_audio_url(data) -> str | None:
    if isinstance(data, dict):
        for key in _AUDIO_URL_KEYS:
            value = data.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
        for value in data.values():
            found = _find_audio_url(value)
            if found:
                return found
    elif isinstance(data, list):
        for value in data:
            found = _find_audio_url(value)
            if found:
                return found
    return None


def _find_task_id(data) -> str | None:
    if isinstance(data, dict):
        for key in ("task_id", "taskId", "id"):
            value = data.get(key)
            if value not in (None, ""):
                return str(value)
        for value in data.values():
            found = _find_task_id(value)
            if found:
                return found
    return None


def ai33_tts(text: str, voice_id: str, api_key: str, http=None,
             base_url: str | None = None, sleep=None,
             max_polls: int = 120, poll_seconds: float = 5.0) -> bytes:
    if not voice_id:
        raise VideoKitError(
            "ai33 voiceover needs a voice_id (a prefixed id from the "
            "ai33 voice library, e.g. elevenlabs_…).")
    http = http or default_http
    sleep = sleep or time.sleep
    base = (base_url or os.environ.get("AI33_BASE_URL")
            or DEFAULT_AI33_BASE_URL).rstrip("/")
    url, headers, body = build_ai33_request(text, voice_id, api_key, base)
    status, resp_headers, data = http("POST", url, headers, body)
    if status not in (200, 201, 202):
        raise VideoKitError(_error_detail(status, data, "ai33"))
    content_type = str((resp_headers or {}).get("Content-Type", ""))
    if data and "audio" in content_type:
        return data
    try:
        payload = json.loads(data.decode("utf-8", "replace"))
    except Exception:
        if data:  # not JSON and not empty: treat as audio bytes
            return data
        raise VideoKitError("ai33 returned an empty response.")
    audio_url = _find_audio_url(payload)
    task_id = _find_task_id(payload)
    polls = 0
    while not audio_url and task_id and polls < max_polls:
        sleep(poll_seconds)
        polls += 1
        t_status, _h, t_data = http(
            "GET", f"{base}/v1/task/{urllib.parse.quote(task_id, safe='')}",
            {"xi-api-key": api_key,
             "Authorization": f"Bearer {api_key}"}, None)
        if t_status != 200:
            raise VideoKitError(_error_detail(t_status, t_data, "ai33 task"))
        try:
            task = json.loads(t_data.decode("utf-8", "replace"))
        except Exception:
            raise VideoKitError("ai33 task status was not readable JSON.")
        state = str(task.get("status") or task.get("state") or "").lower()
        if state in ("failed", "error", "cancelled", "canceled"):
            raise VideoKitError(
                f"ai33 voiceover task failed: "
                f"{task.get('error') or task.get('message') or state}")
        audio_url = _find_audio_url(task)
    if not audio_url:
        raise VideoKitError(
            "ai33 voiceover did not finish in time (no audio URL "
            "returned). Try again, or check the task in your ai33 "
            "account.")
    d_status, _h, audio = http("GET", audio_url, {}, None)
    if d_status != 200 or not audio:
        raise VideoKitError(
            f"Downloading the ai33 voiceover failed (HTTP {d_status}).")
    return audio


# ------------------------------------------------------------ ffmpeg bits
def build_loudnorm_command(ffmpeg: str, input_path: str, output_path: str):
    return [ffmpeg, "-y", "-i", str(input_path),
            "-af", LOUDNORM_FILTER, "-ar", "48000", str(output_path)]


def choose_encoder(encoders_text: str) -> str:
    """GPU encoder when ffmpeg lists it, else software x264."""
    return "h264_nvenc" if "h264_nvenc" in (encoders_text or "") else "libx264"


def build_render_command(ffmpeg: str, items: list, width: int, height: int,
                         encoder: str, audio_path: str | None,
                         output_path: str):
    """ffmpeg argv: slideshow/clips scaled+padded to width x height,
    concatenated, voiceover (or silence) muxed.

    ``items``: [{path, type ('image'|'video'), duration}] in scene
    order. An empty list renders a plain colour background.
    """
    cmd = [ffmpeg, "-y"]
    durations = []
    if items:
        for item in items:
            duration = max(0.5, float(item.get("duration") or 3.0))
            durations.append(duration)
            if item.get("type") == "image":
                cmd += ["-loop", "1", "-t", f"{duration:.3f}",
                        "-i", str(item["path"])]
            else:
                cmd += ["-t", f"{duration:.3f}", "-i", str(item["path"])]
    else:
        durations = [5.0]
        cmd += ["-f", "lavfi", "-t", "5",
                "-i", f"color=c=0x101418:s={width}x{height}:r=30"]
    audio_index = len(durations)
    if audio_path:
        cmd += ["-i", str(audio_path)]
    else:
        cmd += ["-f", "lavfi", "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000"]

    filters = []
    for i in range(len(durations)):
        filters.append(
            f"[{i}:v]scale={width}:{height}:"
            "force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
            f"setsar=1,fps=30,format=yuv420p[v{i}]")
    labels = "".join(f"[v{i}]" for i in range(len(durations)))
    filters.append(f"{labels}concat=n={len(durations)}:v=1:a=0[vout]")
    filters.append(f"[{audio_index}:a]aresample=48000[aout]")

    cmd += ["-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", "[aout]"]
    if encoder == "h264_nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "23",
                "-b:v", "0"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20"]
    cmd += ["-c:a", "aac", "-b:a", "192k",
            "-t", f"{sum(durations):.3f}",
            "-movflags", "+faststart", str(output_path)]
    return cmd


# ------------------------------------------------------------------ store
class VideoKit:
    """Project store + pipeline runner.

    ``secret_getter(name) -> str | None`` reads the app secret store
    server-side (names: ``elevenlabs-api-key``, ``ai33-api-key``).
    ``http`` / ``runner`` / ``ffmpeg`` / ``probe_fn`` are injectable
    for tests; ``ffmpeg=False`` forces the no-ffmpeg path.
    """

    def __init__(self, data_dir, secret_getter=None, http=None,
                 runner=None, ffmpeg=None, probe_fn=None, sleep=None):
        self.root = Path(data_dir) / "videokit"
        self.root.mkdir(parents=True, exist_ok=True)
        self.projects_file = self.root / "projects.json"
        self.secret_getter = secret_getter or (lambda name: None)
        self.http = http or default_http
        self.runner = runner or subprocess.run
        self._ffmpeg_arg = ffmpeg
        self.probe_fn = probe_fn
        self.sleep = sleep
        self._lock = threading.RLock()
        self._threads: dict = {}

    # -- plumbing -------------------------------------------------------
    @property
    def ffmpeg(self) -> str | None:
        if self._ffmpeg_arg is False:
            return None
        if isinstance(self._ffmpeg_arg, str):
            return self._ffmpeg_arg
        return shutil.which("ffmpeg")

    def _load(self) -> list:
        try:
            data = json.loads(self.projects_file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, projects: list) -> None:
        tmp = self.projects_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(projects, indent=2), encoding="utf-8")
        tmp.replace(self.projects_file)

    def _update(self, project_id: str, **patch) -> dict | None:
        with self._lock:
            projects = self._load()
            for project in projects:
                if project["id"] == project_id:
                    project.update(patch)
                    project["updated_at"] = _now_iso()
                    project["last_progress_at"] = project["updated_at"]
                    self._save(projects)
                    return copy.deepcopy(project)
        return None

    @staticmethod
    def _public(project: dict) -> dict:
        out = copy.deepcopy(project)
        stalled = False
        if out.get("status") in ("queued", "voiceover", "mastering",
                                 "rendering"):
            stamp = out.get("last_progress_at") or out.get("started_at")
            if stamp:
                try:
                    then = datetime.fromisoformat(
                        stamp.replace("Z", "+00:00"))
                    age = (datetime.now(timezone.utc) - then).total_seconds()
                    stalled = age > STALL_AFTER_SECONDS
                except Exception:
                    stalled = False
        out["stalled"] = stalled
        out["stall_after_seconds"] = STALL_AFTER_SECONDS
        return out

    # -- projects ---------------------------------------------------------
    def create_project(self, title: str, script: str,
                       voice_provider: str = "none", voice_id: str = "",
                       media: list | None = None,
                       width: int = DEFAULT_WIDTH,
                       height: int = DEFAULT_HEIGHT) -> dict:
        provider = str(voice_provider or "none").lower()
        if provider not in VOICE_PROVIDERS:
            raise VideoKitError(
                f"voice_provider must be one of {', '.join(VOICE_PROVIDERS)}.")
        if not str(script or "").strip():
            raise VideoKitError("A Video Kit project needs a script.")
        width = max(320, min(7680, int(width or DEFAULT_WIDTH)))
        height = max(240, min(4320, int(height or DEFAULT_HEIGHT)))
        width -= width % 2
        height -= height % 2
        media = [str(m) for m in (media or []) if str(m).strip()]
        project_id = f"vk_{uuid.uuid4().hex[:12]}"
        folder = self.root / project_id
        folder.mkdir(parents=True, exist_ok=True)
        warnings = []
        if provider != "none" and not self.secret_getter(SECRET_NAMES[provider]):
            warnings.append(
                f"No {provider} API key saved yet (secret "
                f"'{SECRET_NAMES[provider]}'). The project is created, "
                "but the voiceover step will fail until you add your "
                "own key in Settings.")
        if provider != "none" and not str(voice_id or "").strip():
            warnings.append(f"No {provider} voice_id set yet.")
        now = _now_iso()
        project = {
            "id": project_id,
            "title": str(title or "Untitled video").strip()[:200]
                     or "Untitled video",
            "script": str(script),
            "voice_provider": provider,
            "voice_id": str(voice_id or ""),
            "media": media,
            "width": width,
            "height": height,
            "folder": str(folder),
            "scenes": split_scenes(script, media),
            "media_scores": [score_media(m, self.probe_fn) for m in media],
            "status": "created",
            "step": "created",
            "progress_percent": 0,
            "notes": [],
            "warnings": warnings,
            "error": None,
            "output": None,
            "encoder": None,
            "voiceover": None,
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "finished_at": None,
            "last_progress_at": now,
        }
        with self._lock:
            projects = self._load()
            projects.append(project)
            self._save(projects)
        return self._public(project)

    def list_projects(self) -> list:
        return [self._public(p) for p in self._load()]

    def get_project(self, project_id: str) -> dict | None:
        for project in self._load():
            if project["id"] == project_id:
                return self._public(project)
        return None

    # -- pipeline ---------------------------------------------------------
    def run_project(self, project_id: str, wait: bool = False) -> dict:
        project = self.get_project(project_id)
        if project is None:
            raise KeyError(project_id)
        thread = self._threads.get(project_id)
        if thread is not None and thread.is_alive():
            raise VideoKitError("This project is already running.")
        self._update(project_id, status="queued", step="queued",
                     progress_percent=0, error=None, output=None,
                     encoder=None, started_at=_now_iso(),
                     finished_at=None)
        if wait:
            self._run(project_id)
        else:
            thread = threading.Thread(target=self._run, args=(project_id,),
                                      daemon=True,
                                      name=f"videokit-{project_id}")
            self._threads[project_id] = thread
            thread.start()
        return self.get_project(project_id)

    def _note(self, project_id: str, note: str) -> None:
        with self._lock:
            projects = self._load()
            for project in projects:
                if project["id"] == project_id:
                    project.setdefault("notes", []).append(note)
                    project["updated_at"] = _now_iso()
                    project["last_progress_at"] = project["updated_at"]
                    self._save(projects)
                    return

    def _run(self, project_id: str) -> None:
        try:
            project = self.get_project(project_id)
            folder = Path(project["folder"])
            folder.mkdir(parents=True, exist_ok=True)
            ffmpeg = self.ffmpeg

            # 1. voiceover -------------------------------------------
            self._update(project_id, status="voiceover", step="voiceover",
                         progress_percent=10)
            voiceover_path = None
            provider = project["voice_provider"]
            if provider == "none":
                self._note(project_id,
                           "No voiceover provider chosen; rendering "
                           "with a silent audio track.")
            else:
                api_key = self.secret_getter(SECRET_NAMES[provider])
                if not api_key:
                    raise VideoKitError(
                        f"No {provider} API key saved. Add your own "
                        f"key in Settings (secret "
                        f"'{SECRET_NAMES[provider]}') and run again — "
                        "the project and script are kept.")
                if provider == "elevenlabs":
                    audio = elevenlabs_tts(project["script"],
                                           project["voice_id"], api_key,
                                           http=self.http)
                else:
                    audio = ai33_tts(project["script"],
                                     project["voice_id"], api_key,
                                     http=self.http, sleep=self.sleep)
                voiceover_path = folder / "voiceover.mp3"
                voiceover_path.write_bytes(audio)
                self._update(project_id, voiceover=str(voiceover_path),
                             progress_percent=40)

            # 2. mastering -------------------------------------------
            self._update(project_id, status="mastering", step="mastering",
                         progress_percent=50)
            audio_path = voiceover_path
            if voiceover_path is not None:
                if ffmpeg:
                    mastered = folder / "voiceover_mastered.wav"
                    proc = self.runner(
                        build_loudnorm_command(ffmpeg, str(voiceover_path),
                                               str(mastered)),
                        capture_output=True, text=True, timeout=600)
                    if proc.returncode == 0 and mastered.exists() \
                            and mastered.stat().st_size > 0:
                        audio_path = mastered
                        self._note(project_id,
                                   f"Voiceover mastered with ffmpeg "
                                   f"{LOUDNORM_FILTER}.")
                    else:
                        self._note(project_id,
                                   "Loudnorm mastering failed; using "
                                   "the raw voiceover instead.")
                else:
                    self._note(project_id,
                               "ffmpeg not found; loudnorm mastering "
                               "skipped, raw voiceover will be used.")
            self._update(project_id, progress_percent=60)

            # 3. render ----------------------------------------------
            self._update(project_id, status="rendering", step="rendering",
                         progress_percent=70)
            if not ffmpeg:
                raise VideoKitError(
                    "ffmpeg is required to render the video and was "
                    "not found on this machine. Install ffmpeg (or "
                    "use the bundled build) and run again.")
            scenes = project["scenes"] or split_scenes(
                project["script"], project["media"])
            durations = [s["estimated_seconds"] for s in scenes] or [5.0]
            if audio_path is not None:
                probe = (self.probe_fn or ffprobe_media)(str(audio_path))
                audio_seconds = probe.get("duration_seconds")
                if audio_seconds and sum(durations) > 0:
                    scale = float(audio_seconds) / sum(durations)
                    durations = [max(0.5, d * scale) for d in durations]
            items = []
            for scene, duration in zip(scenes, durations):
                media = scene.get("media")
                if media and Path(media).is_file() \
                        and media_type(media) in ("image", "video"):
                    items.append({"path": media,
                                  "type": media_type(media),
                                  "duration": duration})
            if project["media"] and not items:
                self._note(project_id,
                           "None of the chosen media files exist (or "
                           "are images/videos); rendering on a plain "
                           "background.")
            elif len(items) < len(scenes):
                self._note(project_id,
                           f"{len(scenes) - len(items)} scene(s) had "
                           "no usable media and were folded into the "
                           "available clips.")
                if items:  # keep total duration == narration length
                    total = sum(durations)
                    each = total / len(items)
                    for item in items:
                        item["duration"] = each

            encoders = ""
            try:
                proc = self.runner([ffmpeg, "-hide_banner", "-encoders"],
                                   capture_output=True, text=True,
                                   timeout=30)
                encoders = (proc.stdout or "") + (proc.stderr or "")
            except Exception:
                encoders = ""
            encoder = choose_encoder(encoders)
            output = folder / "output.mp4"
            proc = self.runner(
                build_render_command(ffmpeg, items, project["width"],
                                     project["height"], encoder,
                                     str(audio_path) if audio_path else None,
                                     str(output)),
                capture_output=True, text=True, timeout=3600)
            if (proc.returncode != 0 or not output.exists()
                    or output.stat().st_size == 0) \
                    and encoder == "h264_nvenc":
                # Listed but unusable (no NVIDIA GPU/driver): retry CPU.
                self._note(project_id,
                           "h264_nvenc is listed by ffmpeg but failed; "
                           "retrying with libx264 (CPU).")
                encoder = "libx264"
                proc = self.runner(
                    build_render_command(
                        ffmpeg, items, project["width"], project["height"],
                        encoder,
                        str(audio_path) if audio_path else None,
                        str(output)),
                    capture_output=True, text=True, timeout=3600)
            if proc.returncode != 0 or not output.exists() \
                    or output.stat().st_size == 0:
                tail = (proc.stderr or "").strip()[-500:]
                raise VideoKitError(
                    "ffmpeg render failed."
                    + (f" Last output: {tail}" if tail else ""))
            self._update(project_id, status="done", step="done",
                         progress_percent=100, output=str(output),
                         encoder=encoder, finished_at=_now_iso(),
                         error=None)
        except Exception as e:  # VideoKitError or unexpected
            self._update(project_id, status="failed", step="failed",
                         error=str(e) or e.__class__.__name__,
                         finished_at=_now_iso())
