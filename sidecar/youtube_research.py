#!/usr/bin/env python3
"""LocalBotz YouTube research — official YouTube Data API v3 only
(Webginet Team, original implementation).

The user's own API key is entered in the app and read server-side
from the secret store (``youtube-api-key``); it is never returned by
any endpoint. No login pooling, no proxies, no scraping of private
data: channel/video statistics come from the Data API, and
transcripts come from the video's public caption track (the same
``captionTracks`` the watch page publishes), which needs no key.

HTTP is injectable (``http_get(url, headers) -> (status, bytes)``)
and the statistics/pattern/transcript parsing are pure functions,
so everything is unit-testable offline with mocks.
"""

from __future__ import annotations

import html
import json
import re
import statistics
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

API_BASE = "https://www.googleapis.com/youtube/v3"
SECRET_NAME = "youtube-api-key"
OUTLIER_RATIO = 3.0  # >= 3x the channel's median views = outlier
USER_AGENT = "LocalBotz/2.0 (Webginet Team)"

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for",
    "with", "is", "are", "was", "were", "be", "been", "it", "its",
    "this", "that", "you", "your", "i", "we", "my", "me", "at",
    "by", "from", "as", "how", "what", "why", "when", "who",
}


class YouTubeError(Exception):
    """User-facing research error with an HTTP status for the route."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def default_http_get(url: str, headers: dict | None = None):
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        raise YouTubeError(f"Could not reach YouTube: {e}", status=502)


# ---------------------------------------------------------- pure helpers
def extract_video_id(value: str) -> str | None:
    """Video id from a watch/shorts/youtu.be/embed/live URL or bare id."""
    text = str(value or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
        return text
    patterns = [
        r"[?&]v=([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return None


def median_views(videos: list) -> float:
    views = [float(v.get("views") or 0) for v in videos]
    return float(statistics.median(views)) if views else 0.0


def outlier_stats(videos: list, ratio_threshold: float = OUTLIER_RATIO) -> dict:
    """Median-view outlier analysis over normalised video dicts."""
    median = median_views(videos)
    ranked = []
    for video in videos:
        views = float(video.get("views") or 0)
        ratio = round(views / median, 2) if median > 0 else None
        ranked.append({**video, "outlier_ratio": ratio,
                       "is_outlier": bool(ratio is not None
                                          and ratio >= ratio_threshold)})
    ranked.sort(key=lambda v: (v["outlier_ratio"] is not None,
                               v["outlier_ratio"] or 0,
                               v.get("views") or 0), reverse=True)
    views = [float(v.get("views") or 0) for v in videos]
    return {
        "video_count": len(videos),
        "median_views": median,
        "mean_views": round(sum(views) / len(views), 1) if views else 0,
        "outlier_threshold_ratio": ratio_threshold,
        "outlier_count": sum(1 for v in ranked if v["is_outlier"]),
        "videos": ranked,
    }


def _title_tokens(title: str) -> list:
    return [t for t in re.findall(r"[a-z0-9']+", str(title or "").lower())
            if t not in _STOPWORDS and len(t) > 1]


def title_patterns(videos: list, top: int = 20) -> dict:
    """Word/bigram frequency in titles + average views per pattern."""
    stats: dict = {}

    def add(pattern: str, kind: str, video: dict):
        entry = stats.setdefault(pattern, {
            "pattern": pattern, "type": kind, "count": 0,
            "total_views": 0, "titles": []})
        entry["count"] += 1
        entry["total_views"] += int(video.get("views") or 0)
        if len(entry["titles"]) < 3:
            entry["titles"].append(video.get("title") or "")

    for video in videos:
        tokens = _title_tokens(video.get("title") or "")
        for token in set(tokens):
            add(token, "word", video)
        bigrams = {" ".join(pair) for pair in zip(tokens, tokens[1:])}
        for bigram in bigrams:
            add(bigram, "bigram", video)

    patterns = []
    for entry in stats.values():
        entry = dict(entry)
        entry["avg_views"] = round(entry["total_views"] / entry["count"], 1)
        patterns.append(entry)
    repeated = [p for p in patterns if p["count"] >= 2]
    chosen = repeated or patterns
    chosen.sort(key=lambda p: (p["avg_views"], p["count"]), reverse=True)
    return {"video_count": len(videos), "patterns": chosen[:top]}


def parse_transcript_xml(xml_text: str) -> list:
    """timedtext XML -> [{start, duration, text}] segments."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise YouTubeError(f"Caption track was not readable XML: {e}",
                           status=502)
    segments = []
    for node in root.iter("text"):
        text = html.unescape("".join(node.itertext())).strip()
        text = " ".join(text.split())
        if not text:
            continue
        try:
            start = float(node.get("start") or 0)
        except ValueError:
            start = 0.0
        try:
            duration = float(node.get("dur") or 0)
        except ValueError:
            duration = 0.0
        segments.append({"start": round(start, 2),
                         "duration": round(duration, 2), "text": text})
    return segments


def parse_transcript_json3(payload: dict) -> list:
    """fmt=json3 caption payload -> segments (defensive fallback)."""
    segments = []
    for event in payload.get("events") or []:
        text = "".join(seg.get("utf8") or ""
                       for seg in event.get("segs") or []).strip()
        text = " ".join(text.split())
        if not text:
            continue
        segments.append({
            "start": round((event.get("tStartMs") or 0) / 1000, 2),
            "duration": round((event.get("dDurationMs") or 0) / 1000, 2),
            "text": text})
    return segments


def extract_caption_tracks(watch_html: str) -> list:
    """Public captionTracks array from a watch page's player response."""
    marker = '"captionTracks":'
    index = (watch_html or "").find(marker)
    if index < 0:
        return []
    start = watch_html.find("[", index + len(marker))
    if start < 0:
        return []
    try:
        tracks, _end = json.JSONDecoder().raw_decode(watch_html[start:])
    except (json.JSONDecodeError, ValueError):
        return []
    return tracks if isinstance(tracks, list) else []


def pick_caption_track(tracks: list, language: str = "en") -> dict | None:
    """Prefer manual captions in the language, then any manual track,
    then auto-generated (kind=asr) in the language, then anything."""
    usable = [t for t in tracks if isinstance(t, dict) and t.get("baseUrl")]
    if not usable:
        return None

    def rank(track):
        manual = track.get("kind") != "asr"
        lang = str(track.get("languageCode") or "")
        return (manual and lang.startswith(language),
                manual,
                lang.startswith(language))

    return max(usable, key=rank)


# ---------------------------------------------------------------- client
class YouTubeResearch:
    def __init__(self, secret_getter=None, http_get=None,
                 api_base: str = API_BASE):
        self.secret_getter = secret_getter or (lambda name: None)
        self.http_get = http_get or default_http_get
        self.api_base = api_base.rstrip("/")

    # -- plumbing -------------------------------------------------------
    def _key(self) -> str:
        key = self.secret_getter(SECRET_NAME)
        if not key:
            raise YouTubeError(
                "No YouTube API key saved. Add your own YouTube Data "
                "API v3 key in Settings (secret 'youtube-api-key') — "
                "create one free in Google Cloud Console, enable "
                "'YouTube Data API v3', and paste it into LocalBotz. "
                "Transcripts work without a key.", status=400)
        return key

    def _api(self, path: str, params: dict) -> dict:
        query = urllib.parse.urlencode({**params, "key": self._key()})
        status, body = self.http_get(f"{self.api_base}/{path}?{query}", {})
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            raise YouTubeError(
                f"YouTube API returned unreadable data (HTTP {status}).",
                status=502)
        if status != 200 or "error" in data:
            error = data.get("error") or {}
            message = error.get("message") or f"HTTP {status}"
            reasons = [e.get("reason") for e in error.get("errors") or []]
            if "quotaExceeded" in reasons or "dailyLimitExceeded" in reasons:
                message = ("YouTube API quota exceeded for your key "
                           "today. It resets at midnight Pacific; "
                           "research calls are cheap (a few units each).")
            elif status in (400, 403) and "key" in message.lower():
                message = (f"YouTube rejected the API key: {message} "
                           "Check the key in Settings and that 'YouTube "
                           "Data API v3' is enabled for its project.")
            raise YouTubeError(message, status=502)
        return data

    # -- normalisers ------------------------------------------------------
    @staticmethod
    def _channel(item: dict) -> dict:
        snippet = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        uploads = ((item.get("contentDetails") or {})
                   .get("relatedPlaylists") or {}).get("uploads")
        thumbs = snippet.get("thumbnails") or {}
        return {
            "id": item.get("id"),
            "title": snippet.get("title"),
            "handle": snippet.get("customUrl"),
            "description": snippet.get("description"),
            "subscribers": int(stats.get("subscriberCount") or 0)
                           if not stats.get("hiddenSubscriberCount") else None,
            "views": int(stats.get("viewCount") or 0),
            "uploads": int(stats.get("videoCount") or 0),
            "uploads_playlist_id": uploads,
            "thumbnail": (thumbs.get("default") or {}).get("url"),
            "url": f"https://www.youtube.com/channel/{item.get('id')}",
        }

    @staticmethod
    def _video(item: dict) -> dict:
        snippet = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        thumbs = snippet.get("thumbnails") or {}
        thumb = (thumbs.get("medium") or thumbs.get("default") or {})
        return {
            "id": item.get("id"),
            "title": snippet.get("title"),
            "channel_id": snippet.get("channelId"),
            "channel_title": snippet.get("channelTitle"),
            "published_at": snippet.get("publishedAt"),
            "views": int(stats.get("viewCount") or 0),
            "likes": int(stats.get("likeCount") or 0),
            "comments": int(stats.get("commentCount") or 0),
            "duration": (item.get("contentDetails") or {}).get("duration"),
            "thumbnail": thumb.get("url"),
            "url": f"https://www.youtube.com/watch?v={item.get('id')}",
        }

    # -- channel resolution -------------------------------------------------
    def resolve_channel(self, channel: str) -> dict:
        text = str(channel or "").strip()
        if not text:
            raise YouTubeError("Give a channel @handle, channel id, "
                               "URL or name to research.")
        params = {"part": "snippet,statistics,contentDetails"}
        url_match = re.search(r"youtube\.com/(?:channel/)?(@[\w.\-]+|UC[\w\-]{22})",
                              text)
        if url_match:
            text = url_match.group(1)
        else:
            legacy = re.search(r"youtube\.com/(?:c|user)/([\w.\-]+)", text)
            if legacy:  # legacy custom URL: search by that name
                text = legacy.group(1)
        if re.fullmatch(r"UC[\w\-]{22}", text):
            data = self._api("channels", {**params, "id": text})
        elif text.startswith("@") or re.fullmatch(r"[\w.\-]{3,30}", text) \
                and " " not in text:
            handle = text if text.startswith("@") else f"@{text}"
            data = self._api("channels", {**params, "forHandle": handle})
            if not data.get("items"):
                # Not a handle after all: fall through to search.
                data = self._search_channel(text)
        else:
            data = self._search_channel(text)
        items = data.get("items") or []
        if not items:
            raise YouTubeError(f"No YouTube channel found for '{channel}'.",
                               status=404)
        return self._channel(items[0])

    def _search_channel(self, query: str) -> dict:
        search = self._api("search", {"part": "snippet", "type": "channel",
                                      "q": query, "maxResults": 1})
        items = search.get("items") or []
        if not items:
            return {"items": []}
        channel_id = (items[0].get("id") or {}).get("channelId")
        if not channel_id:
            return {"items": []}
        return self._api("channels", {
            "part": "snippet,statistics,contentDetails", "id": channel_id})

    def recent_uploads(self, channel: dict, limit: int = 50) -> list:
        playlist = channel.get("uploads_playlist_id")
        if not playlist:
            raise YouTubeError(
                f"Channel '{channel.get('title')}' has no public "
                "uploads playlist.", status=404)
        limit = max(1, min(50, int(limit or 50)))
        data = self._api("playlistItems", {
            "part": "contentDetails", "playlistId": playlist,
            "maxResults": limit})
        ids = [((item.get("contentDetails") or {}).get("videoId"))
               for item in data.get("items") or []]
        ids = [i for i in ids if i]
        if not ids:
            return []
        videos = self._api("videos", {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(ids)})
        by_id = {item.get("id"): self._video(item)
                 for item in videos.get("items") or []}
        return [by_id[i] for i in ids if i in by_id]

    # -- research operations ------------------------------------------------
    def outliers(self, channel: str, limit: int = 50) -> dict:
        resolved = self.resolve_channel(channel)
        videos = self.recent_uploads(resolved, limit)
        return {"channel": resolved, **outlier_stats(videos)}

    def titles(self, channel: str, limit: int = 50) -> dict:
        resolved = self.resolve_channel(channel)
        videos = self.recent_uploads(resolved, limit)
        return {"channel": resolved,
                "median_views": median_views(videos),
                **title_patterns(videos)}

    def competitors(self, channels: list, limit: int = 30) -> dict:
        names = [str(c).strip() for c in (channels or []) if str(c).strip()]
        if not 2 <= len(names) <= 5:
            raise YouTubeError(
                "Compare 2 to 5 channels (give a list of @handles, "
                "ids or names).")
        rows = []
        for name in names:
            resolved = self.resolve_channel(name)
            videos = self.recent_uploads(resolved, limit)
            stats = outlier_stats(videos)
            rows.append({
                "channel": resolved,
                "subscribers": resolved.get("subscribers"),
                "total_views": resolved.get("views"),
                "uploads": resolved.get("uploads"),
                "recent_video_count": stats["video_count"],
                "median_views": stats["median_views"],
                "mean_views": stats["mean_views"],
                "outlier_count": stats["outlier_count"],
                "top_video": stats["videos"][0] if stats["videos"] else None,
            })
        rows.sort(key=lambda r: (r["subscribers"] or 0), reverse=True)
        return {"competitors": rows}

    def trends(self, region: str = "US", category_id=None,
               limit: int = 25) -> dict:
        region = str(region or "US").strip().upper()[:2] or "US"
        params = {"part": "snippet,statistics,contentDetails",
                  "chart": "mostPopular", "regionCode": region,
                  "maxResults": max(1, min(50, int(limit or 25)))}
        if category_id not in (None, "", 0, "0"):
            params["videoCategoryId"] = str(category_id)
        data = self._api("videos", params)
        videos = [self._video(item) for item in data.get("items") or []]
        return {"region": region,
                "category_id": params.get("videoCategoryId"),
                "videos": videos}

    def transcript(self, video: str, language: str = "en") -> dict:
        """Public caption track transcript (no API key needed)."""
        video_id = extract_video_id(video)
        if not video_id:
            raise YouTubeError(
                "Give a YouTube video URL or 11-character video id.")
        status, body = self.http_get(
            f"https://www.youtube.com/watch?v={video_id}",
            {"Accept-Language": "en-US,en;q=0.9"})
        if status != 200:
            raise YouTubeError(
                f"Could not load the watch page (HTTP {status}).",
                status=502)
        tracks = extract_caption_tracks(body.decode("utf-8", "replace"))
        track = pick_caption_track(tracks, language)
        if track is None:
            raise YouTubeError(
                "No public captions for this video — captions are "
                "disabled or none were uploaded/auto-generated, so "
                "there is no transcript to fetch.", status=404)
        base_url = html.unescape(str(track["baseUrl"]))
        t_status, t_body = self.http_get(base_url, {})
        if t_status != 200 or not t_body:
            raise YouTubeError(
                f"Caption track download failed (HTTP {t_status}).",
                status=502)
        text = t_body.decode("utf-8", "replace")
        if text.lstrip().startswith("{"):
            try:
                segments = parse_transcript_json3(json.loads(text))
            except json.JSONDecodeError:
                segments = []
        else:
            segments = parse_transcript_xml(text)
        if not segments:
            raise YouTubeError("The caption track was empty.", status=404)
        return {
            "video_id": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "language": track.get("languageCode"),
            "kind": track.get("kind") or "manual",
            "segment_count": len(segments),
            "segments": segments,
            "text": " ".join(s["text"] for s in segments),
        }
