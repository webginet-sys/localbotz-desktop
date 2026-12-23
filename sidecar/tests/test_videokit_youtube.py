"""Video Kit + YouTube research tests — mocks only, no network.

Run:  python3 -m pytest sidecar/tests/test_videokit_youtube.py -v
  or: python3 -m unittest sidecar.tests.test_videokit_youtube
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import videokit  # noqa: E402
import youtube_research as yt  # noqa: E402


# ------------------------------------------------------------------ scenes
class SceneSplitTests(unittest.TestCase):
    def test_paragraphs_round_robin_media(self):
        scenes = videokit.split_scenes(
            "First beat here.\n\nSecond beat follows.\n\nThird beat ends.",
            media=["/a.jpg", "/b.mp4"])
        self.assertEqual([s["text"] for s in scenes],
                         ["First beat here.", "Second beat follows.",
                          "Third beat ends."])
        self.assertEqual([s["media"] for s in scenes],
                         ["/a.jpg", "/b.mp4", "/a.jpg"])
        self.assertTrue(all(s["estimated_seconds"] >= 2 for s in scenes))

    def test_single_paragraph_lines_and_no_media(self):
        scenes = videokit.split_scenes("Line one\nLine two\nLine three")
        self.assertEqual(len(scenes), 3)
        self.assertTrue(all(s["media"] is None for s in scenes))

    def test_empty_script(self):
        self.assertEqual(videokit.split_scenes("  \n\n "), [])


# ----------------------------------------------------------------- scoring
class ScoringTests(unittest.TestCase):
    def test_missing_file_scores_zero(self):
        result = videokit.score_media("/no/such/file.mp4")
        self.assertEqual(result["score"], 0)
        self.assertFalse(result["exists"])
        self.assertIn("heuristic placeholder", result["label"])

    def test_video_with_probe_scores_high(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"\0" * (2 * 1024 * 1024))
            result = videokit.score_media(
                str(clip),
                probe_fn=lambda p: {"duration_seconds": 30.0,
                                    "width": 2560, "height": 1440})
            self.assertEqual(result["type"], "video")
            self.assertGreaterEqual(result["score"], 90)
            self.assertEqual(result["width"], 2560)


# ------------------------------------------------------------- ffmpeg cmds
class FfmpegCommandTests(unittest.TestCase):
    def test_loudnorm_command(self):
        cmd = videokit.build_loudnorm_command(
            "ffmpeg", "voice.mp3", "mastered.wav")
        self.assertIn("loudnorm=I=-14:TP=-1.5:LRA=11", cmd)
        self.assertEqual(cmd[:3], ["ffmpeg", "-y", "-i"])

    def test_encoder_choice(self):
        self.assertEqual(
            videokit.choose_encoder(" V..... libx264  ...\n"
                                    " V..... h264_nvenc ..."),
            "h264_nvenc")
        self.assertEqual(videokit.choose_encoder("libx264 only"), "libx264")
        self.assertEqual(videokit.choose_encoder(""), "libx264")

    def test_render_command_scales_pads_and_muxes(self):
        cmd = videokit.build_render_command(
            "ffmpeg",
            [{"path": "a.jpg", "type": "image", "duration": 4},
             {"path": "b.mp4", "type": "video", "duration": 6}],
            2560, 1440, "h264_nvenc", "voice.wav", "out.mp4")
        joined = " ".join(cmd)
        self.assertIn("-loop 1", joined)
        self.assertIn("scale=2560:1440:force_original_aspect_ratio=decrease",
                      joined)
        self.assertIn("pad=2560:1440:(ow-iw)/2:(oh-ih)/2", joined)
        self.assertIn("concat=n=2:v=1:a=0", joined)
        self.assertIn("h264_nvenc", joined)
        self.assertIn("voice.wav", cmd)
        self.assertEqual(cmd[-1], "out.mp4")

    def test_render_command_silent_libx264(self):
        cmd = videokit.build_render_command(
            "ffmpeg", [{"path": "a.png", "type": "image", "duration": 3}],
            2560, 1440, "libx264", None, "out.mp4")
        joined = " ".join(cmd)
        self.assertIn("anullsrc", joined)
        self.assertIn("libx264", joined)
        self.assertNotIn("h264_nvenc", joined)

    def test_render_command_no_media_background(self):
        cmd = videokit.build_render_command(
            "ffmpeg", [], 2560, 1440, "libx264", None, "out.mp4")
        self.assertIn("color=c=0x101418:s=2560x1440:r=30", " ".join(cmd))


# --------------------------------------------------------------------- tts
class TtsTests(unittest.TestCase):
    def test_elevenlabs_request_shape(self):
        captured = {}

        def fake_http(method, url, headers, body):
            captured.update(method=method, url=url, headers=headers,
                            body=json.loads(body))
            return 200, {"Content-Type": "audio/mpeg"}, b"FAKE-MP3"

        audio = videokit.elevenlabs_tts(
            "Hello world.", "voice123", "sk-test", http=fake_http)
        self.assertEqual(audio, b"FAKE-MP3")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(
            captured["url"],
            "https://api.elevenlabs.io/v1/text-to-speech/voice123")
        self.assertEqual(captured["headers"]["xi-api-key"], "sk-test")
        self.assertEqual(captured["body"]["text"], "Hello world.")
        self.assertIn("model_id", captured["body"])

    def test_elevenlabs_error_is_clear(self):
        def fake_http(method, url, headers, body):
            return 401, {}, json.dumps(
                {"detail": {"message": "Invalid API key"}}).encode()

        with self.assertRaises(videokit.VideoKitError) as ctx:
            videokit.elevenlabs_tts("Hi.", "v1", "bad", http=fake_http)
        self.assertIn("ElevenLabs", str(ctx.exception))
        self.assertIn("Invalid API key", str(ctx.exception))

    def test_ai33_multipart_create_poll_download(self):
        calls = []

        def fake_http(method, url, headers, body):
            calls.append((method, url, headers, body))
            if url.endswith("/v3/text-to-speech"):
                return 200, {"Content-Type": "application/json"}, \
                    json.dumps({"task_id": "task-9"}).encode()
            if "/v1/task/task-9" in url:
                if len([c for c in calls if "/v1/task/" in c[1]]) < 2:
                    return 200, {}, json.dumps(
                        {"status": "processing"}).encode()
                return 200, {}, json.dumps({
                    "status": "done",
                    "audio_url": "https://cdn.example/voice.mp3"}).encode()
            if url == "https://cdn.example/voice.mp3":
                return 200, {"Content-Type": "audio/mpeg"}, b"AI33-AUDIO"
            raise AssertionError(f"unexpected url {url}")

        audio = videokit.ai33_tts(
            "Narration text.", "elevenlabs_abc", "ai33-key",
            http=fake_http, base_url="https://api.ai33.pro",
            sleep=lambda s: None)
        self.assertEqual(audio, b"AI33-AUDIO")
        method, url, headers, body = calls[0]
        self.assertEqual((method, url),
                         ("POST", "https://api.ai33.pro/v3/text-to-speech"))
        self.assertEqual(headers["xi-api-key"], "ai33-key")
        self.assertIn("multipart/form-data", headers["Content-Type"])
        self.assertIn(b'name="text"', body)
        self.assertIn(b"Narration text.", body)
        self.assertIn(b'name="voice_id"', body)
        self.assertIn(b"elevenlabs_abc", body)

    def test_chunk_text(self):
        chunks = videokit.chunk_text("One. " * 2000, limit=100)
        self.assertTrue(all(len(c) <= 100 for c in chunks))
        self.assertGreater(len(chunks), 1)


# ---------------------------------------------------------------- projects
class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lb-videokit-test-")
        self.kit = videokit.VideoKit(Path(self.tmp),
                                     secret_getter=lambda name: None)

    def test_create_list_get_persisted(self):
        project = self.kit.create_project(
            "My Video", "Scene one.\n\nScene two.",
            voice_provider="elevenlabs", voice_id="v1",
            media=["/x.jpg"])
        self.assertEqual(project["width"], 2560)
        self.assertEqual(project["height"], 1440)
        self.assertEqual(len(project["scenes"]), 2)
        self.assertTrue(Path(project["folder"]).is_dir())
        # No key yet: project still created, warning is explicit.
        self.assertTrue(any("elevenlabs-api-key" in w
                            for w in project["warnings"]))
        fresh = videokit.VideoKit(Path(self.tmp))
        self.assertEqual([p["id"] for p in fresh.list_projects()],
                         [project["id"]])
        self.assertEqual(fresh.get_project(project["id"])["title"],
                         "My Video")
        self.assertIsNone(fresh.get_project("vk_nope"))

    def test_run_without_key_fails_clearly_project_kept(self):
        project = self.kit.create_project(
            "No Key", "Hello.", voice_provider="ai33", voice_id="edge_x")
        result = self.kit.run_project(project["id"], wait=True)
        self.assertEqual(result["status"], "failed")
        self.assertIn("ai33-api-key", result["error"])
        self.assertIsNotNone(self.kit.get_project(project["id"]))

    def test_bad_provider_and_empty_script_rejected(self):
        with self.assertRaises(videokit.VideoKitError):
            self.kit.create_project("T", "Script.", voice_provider="pool")
        with self.assertRaises(videokit.VideoKitError):
            self.kit.create_project("T", "   ")

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_render_end_to_end_silent(self):
        image = Path(self.tmp) / "frame.png"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i",
             "color=c=0x224466:s=640x360", "-frames:v", "1", str(image)],
            capture_output=True, check=True, timeout=60)
        project = self.kit.create_project(
            "Render Test", "A short scene.", voice_provider="none",
            media=[str(image)], width=640, height=360)
        result = self.kit.run_project(project["id"], wait=True)
        self.assertEqual(result["status"], "done", result["error"])
        self.assertIn(result["encoder"], ("h264_nvenc", "libx264"))
        output = Path(result["output"])
        self.assertTrue(output.is_file() and output.stat().st_size > 0)
        probe = videokit.ffprobe_media(str(output))
        self.assertEqual((probe.get("width"), probe.get("height")),
                         (640, 360))


# ----------------------------------------------------------------- youtube
def _video(title, views, vid="v"):
    return {"id": vid, "title": title, "views": views,
            "url": f"https://www.youtube.com/watch?v={vid}"}


class YouTubePureTests(unittest.TestCase):
    def test_outlier_math(self):
        videos = [_video("a", 100), _video("b", 200), _video("c", 300),
                  _video("d", 400), _video("viral", 5000)]
        stats = yt.outlier_stats(videos)
        self.assertEqual(stats["median_views"], 300)
        self.assertEqual(stats["outlier_count"], 1)
        self.assertEqual(stats["videos"][0]["title"], "viral")
        self.assertAlmostEqual(stats["videos"][0]["outlier_ratio"], 16.67)
        self.assertTrue(stats["videos"][0]["is_outlier"])
        self.assertFalse(stats["videos"][-1]["is_outlier"])

    def test_outlier_zero_median(self):
        stats = yt.outlier_stats([_video("a", 0), _video("b", 10)])
        self.assertEqual(stats["median_views"], 5)
        empty = yt.outlier_stats([])
        self.assertEqual(empty["outlier_count"], 0)

    def test_title_patterns(self):
        videos = [
            _video("I Built a Robot in 24 Hours", 10000),
            _video("I Built a House in 24 Hours", 20000),
            _video("Cooking Pasta at Home", 1000),
            _video("Cooking Rice at Home", 3000),
        ]
        result = yt.title_patterns(videos)
        patterns = {p["pattern"]: p for p in result["patterns"]}
        self.assertIn("built", patterns)
        self.assertEqual(patterns["built"]["count"], 2)
        self.assertEqual(patterns["built"]["avg_views"], 15000)
        self.assertIn("24 hours", patterns)  # bigram
        self.assertEqual(patterns["24 hours"]["type"], "bigram")
        # Highest avg views first; stopwords excluded.
        self.assertNotIn("the", patterns)
        self.assertGreaterEqual(result["patterns"][0]["avg_views"], 15000)

    def test_transcript_xml_parse(self):
        xml = ('<?xml version="1.0" encoding="utf-8"?>'
               '<transcript>'
               '<text start="0.0" dur="2.5">Hello &amp; welcome</text>'
               '<text start="2.5" dur="3.0">to the   show</text>'
               '<text start="5.5" dur="1.0"> </text>'
               '</transcript>')
        segments = yt.parse_transcript_xml(xml)
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0], {"start": 0.0, "duration": 2.5,
                                       "text": "Hello & welcome"})
        self.assertEqual(segments[1]["text"], "to the show")

    def test_extract_video_id(self):
        self.assertEqual(yt.extract_video_id(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=4s"),
            "dQw4w9WgXcQ")
        self.assertEqual(yt.extract_video_id("https://youtu.be/dQw4w9WgXcQ"),
                         "dQw4w9WgXcQ")
        self.assertEqual(yt.extract_video_id(
            "https://www.youtube.com/shorts/dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertEqual(yt.extract_video_id("dQw4w9WgXcQ"), "dQw4w9WgXcQ")
        self.assertIsNone(yt.extract_video_id("not a video"))

    def test_caption_tracks_extract_and_pick(self):
        tracks = [
            {"baseUrl": "https://www.youtube.com/api/timedtext?lang=es",
             "languageCode": "es", "kind": "asr"},
            {"baseUrl": "https://www.youtube.com/api/timedtext?lang=en",
             "languageCode": "en"},
        ]
        page = ('<script>var x={"captions":{"playerCaptionsTracklist'
                'Renderer":{"captionTracks":' + json.dumps(tracks) +
                ',"audioTracks":[]}}};</script>')
        found = yt.extract_caption_tracks(page)
        self.assertEqual(len(found), 2)
        picked = yt.pick_caption_track(found, "en")
        self.assertEqual(picked["languageCode"], "en")  # manual beats asr
        self.assertEqual(yt.extract_caption_tracks("<html>none</html>"), [])


class YouTubeClientTests(unittest.TestCase):
    """Mock Data API: routing by path, asserting key + params."""

    def setUp(self):
        self.requests = []

        def fake_get(url, headers=None):
            self.requests.append(url)
            parsed = urllib.parse.urlparse(url)
            params = urllib.parse.parse_qs(parsed.query)
            self.assertEqual(params.get("key"), ["yt-test-key"])
            if parsed.path.endswith("/channels"):
                return 200, json.dumps({"items": [{
                    "id": "UC" + "x" * 22,
                    "snippet": {"title": "Mock Channel",
                                "customUrl": "@mock"},
                    "statistics": {"subscriberCount": "123000",
                                   "viewCount": "9000000",
                                   "videoCount": "321"},
                    "contentDetails": {"relatedPlaylists":
                                       {"uploads": "UUuploads"}},
                }]}).encode()
            if parsed.path.endswith("/playlistItems"):
                return 200, json.dumps({"items": [
                    {"contentDetails": {"videoId": f"vid{i:08d}"}}
                    for i in range(4)]}).encode()
            if parsed.path.endswith("/videos") and \
                    params.get("chart") == ["mostPopular"]:
                return 200, json.dumps({"items": [{
                    "id": "trendvid001",
                    "snippet": {"title": "Trending Now",
                                "channelTitle": "Someone",
                                "publishedAt": "2026-12-22T00:00:00Z"},
                    "statistics": {"viewCount": "777000"},
                    "contentDetails": {"duration": "PT5M"},
                }]}).encode()
            if parsed.path.endswith("/videos"):
                views = [100, 200, 300, 6000]
                return 200, json.dumps({"items": [{
                    "id": f"vid{i:08d}",
                    "snippet": {"title": f"Video {i}",
                                "channelTitle": "Mock Channel",
                                "publishedAt": "2026-12-01T00:00:00Z"},
                    "statistics": {"viewCount": str(views[i]),
                                   "likeCount": "10"},
                    "contentDetails": {"duration": "PT10M"},
                } for i in range(4)]}).encode()
            raise AssertionError(f"unexpected url {url}")

        self.research = yt.YouTubeResearch(
            secret_getter=lambda name: "yt-test-key"
            if name == "youtube-api-key" else None,
            http_get=fake_get)

    def test_outliers_via_mock_api(self):
        result = self.research.outliers("@mock")
        self.assertEqual(result["channel"]["title"], "Mock Channel")
        self.assertEqual(result["channel"]["subscribers"], 123000)
        self.assertEqual(result["median_views"], 250)
        self.assertEqual(result["outlier_count"], 1)
        self.assertEqual(result["videos"][0]["views"], 6000)
        # handle resolution used forHandle
        self.assertIn("forHandle=%40mock", self.requests[0])

    def test_titles_and_competitors_and_trends(self):
        titles = self.research.titles("@mock")
        self.assertEqual(titles["video_count"], 4)
        competitors = self.research.competitors(["@mock", "@mock"])
        self.assertEqual(len(competitors["competitors"]), 2)
        self.assertEqual(competitors["competitors"][0]["outlier_count"], 1)
        trends = self.research.trends(region="pk", category_id="27")
        self.assertEqual(trends["region"], "PK")
        self.assertEqual(trends["videos"][0]["title"], "Trending Now")
        self.assertIn("regionCode=PK", self.requests[-1])
        self.assertIn("videoCategoryId=27", self.requests[-1])

    def test_competitors_count_validation(self):
        with self.assertRaises(yt.YouTubeError):
            self.research.competitors(["@only"])
        with self.assertRaises(yt.YouTubeError):
            self.research.competitors(["@a"] * 6)

    def test_missing_key_clear_error(self):
        research = yt.YouTubeResearch(secret_getter=lambda name: None,
                                      http_get=lambda u, h=None: (200, b"{}"))
        with self.assertRaises(yt.YouTubeError) as ctx:
            research.outliers("@mock")
        self.assertIn("youtube-api-key", str(ctx.exception))
        self.assertEqual(ctx.exception.status, 400)

    def test_transcript_no_key_needed_and_no_captions(self):
        def fake_get(url, headers=None):
            if "watch?v=" in url:
                return 200, b"<html>no captions here</html>"
            raise AssertionError(url)

        research = yt.YouTubeResearch(secret_getter=lambda name: None,
                                      http_get=fake_get)
        with self.assertRaises(yt.YouTubeError) as ctx:
            research.transcript("https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn("captions", str(ctx.exception).lower())

    def test_transcript_happy_path(self):
        track_url = "https://www.youtube.com/api/timedtext?v=x&lang=en"
        page = ('{"captionTracks":' + json.dumps(
            [{"baseUrl": track_url, "languageCode": "en"}]) + '}')

        def fake_get(url, headers=None):
            if "watch?v=" in url:
                return 200, page.encode()
            if url == track_url:
                return 200, (b'<transcript><text start="0" dur="2">'
                             b'First line</text>'
                             b'<text start="2" dur="2">Second line</text>'
                             b'</transcript>')
            raise AssertionError(url)

        research = yt.YouTubeResearch(secret_getter=lambda name: None,
                                      http_get=fake_get)
        result = research.transcript("dQw4w9WgXcQ")
        self.assertEqual(result["text"], "First line Second line")
        self.assertEqual(result["segment_count"], 2)
        self.assertEqual(result["kind"], "manual")


# ------------------------------------------------------------------- routes
class RouteTests(unittest.TestCase):
    """Sidecar HTTP routes for /videokit/* and /youtube/*."""

    @classmethod
    def setUpClass(cls):
        from localbotz_sidecar import QuietServer, Sidecar, make_handler
        cls.tmp = tempfile.mkdtemp(prefix="lb-vk-yt-routes-")
        cls.sc = Sidecar(Path(cls.tmp), "http://127.0.0.1:1", "route-token")
        # No provider/YouTube keys in this test, whatever the host
        # keychain holds.
        cls.sc.get_secret = lambda name: None
        cls.server = QuietServer(("127.0.0.1", 0), make_handler(cls.sc))
        threading.Thread(target=cls.server.serve_forever,
                         daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def call(self, method, path, body=None, token="route-token"):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"}
                        if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_videokit_project_routes(self):
        status, body = self.call("POST", "/videokit/projects", {
            "title": "Route Video", "script": "One.\n\nTwo.",
            "voice_provider": "none", "media": []})
        self.assertEqual(status, 201)
        project_id = body["project"]["id"]
        self.assertEqual(body["project"]["width"], 2560)

        status, body = self.call("GET", "/videokit/projects")
        self.assertEqual(status, 200)
        self.assertTrue(any(p["id"] == project_id
                            for p in body["projects"]))

        status, body = self.call("GET", f"/videokit/projects/{project_id}")
        self.assertEqual(status, 200)
        self.assertEqual(body["project"]["title"], "Route Video")

        status, _ = self.call("GET", "/videokit/projects/vk_missing")
        self.assertEqual(status, 404)
        status, _ = self.call("POST", "/videokit/projects/vk_missing/run", {})
        self.assertEqual(status, 404)

    def test_videokit_run_route_starts_job(self):
        status, body = self.call("POST", "/videokit/projects", {
            "title": "Run Me", "script": "Hello.",
            "voice_provider": "elevenlabs", "voice_id": "v1"})
        project_id = body["project"]["id"]
        # No ElevenLabs key: run starts (202), then fails clearly.
        status, body = self.call(
            "POST", f"/videokit/projects/{project_id}/run", {})
        self.assertEqual(status, 202)
        for _ in range(100):
            _s, body = self.call("GET", f"/videokit/projects/{project_id}")
            if body["project"]["status"] in ("done", "failed"):
                break
            threading.Event().wait(0.05)
        self.assertEqual(body["project"]["status"], "failed")
        self.assertIn("elevenlabs-api-key", body["project"]["error"])

    def test_youtube_routes_missing_key_and_validation(self):
        status, body = self.call("POST", "/youtube/outliers",
                                 {"channel": "@mock"})
        self.assertEqual(status, 400)
        self.assertIn("youtube-api-key", body["error"])

        status, body = self.call("POST", "/youtube/competitors",
                                 {"channels": ["@only"]})
        self.assertEqual(status, 400)
        self.assertIn("2 to 5", body["error"])

        status, body = self.call("POST", "/youtube/transcript",
                                 {"video": "nope"})
        self.assertEqual(status, 400)

        status, _ = self.call("POST", "/youtube/trends", {},
                              token="wrong-token")
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()
