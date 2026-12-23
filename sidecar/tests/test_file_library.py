"""Files & Media Library tests — spaces, documents, media, indexing
of Video Kit exports / artifacts / Notebook notes, podcast
generation with mocked TTS, and the HTTP routes. Offline only.

Run:  python3 -m pytest sidecar/tests/test_file_library.py -v
"""

import base64
import json
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import file_library  # noqa: E402
from file_library import FileLibrary, LibraryError  # noqa: E402


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


@pytest.fixture()
def lib(tmp_path):
    return FileLibrary(tmp_path, probe_fn=False)


def add_doc(lib, title="Notes", text="# Hello\n", **kw):
    return lib.add_item({
        "kind": "document", "title": title,
        "filename": kw.pop("filename", "notes.md"),
        "content_base64": b64(text.encode()), **kw})["item"]


# -- empty state + spaces -------------------------------------------------

def test_empty_state_no_seeded_content(lib, tmp_path):
    assert lib.list_spaces() == {"spaces": []}
    assert lib.list_items() == {"items": [], "spaces": []}
    assert (tmp_path / "library" / "documents").is_dir()
    assert (tmp_path / "library" / "media" / "audio").is_dir()


def test_spaces_crud_counts_and_delete_unassigns(tmp_path):
    scopes = []
    lib = FileLibrary(
        tmp_path, probe_fn=False,
        memory_counter=lambda scope: scopes.append(scope) or 3)
    space = lib.create_space({
        "name": "CCTV Project", "description": "Quotes",
        "folder": "CCTV", "skill_ids": ["quotes", "quotes"],
        "agent_names": ["Aria"]})["space"]
    assert space["memory_scope"] is None
    assert space["skill_ids"] == ["quotes"]
    assert space["created_at"] and space["updated_at"]
    doc = add_doc(lib, space_id=space["id"])
    lib.add_item({"kind": "image", "filename": "site.png",
                  "content_base64": b64(b"\x89PNG"),
                  "space_id": space["id"]})
    listed = lib.list_spaces()["spaces"][0]
    assert listed["counts"] == {
        "documents": 1, "images": 1, "videos": 0, "podcasts": 0,
        "memories": 3, "skills": 1, "agents": 1}
    assert scopes[-1] == "project:CCTV Project"

    updated = lib.update_space({
        "id": space["id"], "name": "CCTV 2026",
        "memory_scope": "project:cctv"})["space"]
    assert updated["name"] == "CCTV 2026"
    assert updated["description"] == "Quotes"  # partial update
    lib.list_spaces()
    assert scopes[-1] == "project:cctv"

    result = lib.delete_space({"id": space["id"]})
    assert result == {"deleted": True, "id": space["id"],
                      "unassigned": 2}
    assert lib.list_spaces()["spaces"] == []
    items = lib.list_items(space="unassigned")["items"]
    assert {i["id"] for i in items} >= {doc["id"]}
    assert all(i["space_id"] is None for i in items)
    assert Path(doc["path"]).is_file()  # files kept
    with pytest.raises(LibraryError):
        lib.delete_space({"id": space["id"]})
    with pytest.raises(LibraryError):
        lib.create_space({"name": "  "})


# -- documents --------------------------------------------------------------

def test_document_add_search_filter_preview_rename_delete(lib, tmp_path):
    space = lib.create_space({"name": "Work"})["space"]
    doc = add_doc(lib, title="Margin Rules",
                  text="CCTV margin is fifteen percent.\n",
                  description="Quotation rules", space_id=space["id"])
    assert doc["ext"] == "md" and doc["owned"] is True
    assert doc["source"] == "upload" and doc["previewable"] is True
    assert doc["duration_sec"] is None and doc["size"] > 0
    assert Path(doc["path"]).parent == \
        (tmp_path / "library" / "documents").resolve()

    outside = tmp_path / "elsewhere.txt"
    outside.write_text("copied in", encoding="utf-8")
    copied = lib.add_item({
        "kind": "document", "source_path": str(outside)})["item"]
    assert copied["title"] == "elsewhere"
    assert copied["source"] == "import"
    assert Path(copied["path"]).read_text() == "copied in"
    assert outside.is_file()  # source untouched

    assert [i["id"] for i in lib.list_items(
        kind="document", q="margin")["items"]] == [doc["id"]]
    assert [i["id"] for i in lib.list_items(
        kind="document", space=space["id"])["items"]] == [doc["id"]]
    assert lib.list_items(kind="image")["items"] == []

    preview = lib.preview_item(doc["id"])
    assert preview["content"].startswith("CCTV margin")
    assert preview["truncated"] is False
    assert preview["item"]["id"] == doc["id"]

    moved = lib.update_item({"id": doc["id"], "space_id": None,
                             "description": "Updated"})["item"]
    assert moved["space_id"] is None
    assert moved["description"] == "Updated"

    renamed = lib.rename_item(
        {"id": doc["id"], "title": "Pricing Rules"})["item"]
    assert renamed["title"] == "Pricing Rules"
    assert renamed["filename"] == "Pricing Rules.md"
    assert Path(renamed["path"]).is_file()
    assert not Path(doc["path"]).exists()

    deleted = lib.delete_item({"id": doc["id"]})
    assert deleted == {"deleted": True, "id": doc["id"],
                       "source_kept": False}
    assert not Path(renamed["path"]).exists()
    assert lib.list_items(kind="document", q="Pricing")["items"] == []


def test_preview_truncates_and_rejects_binary(lib, monkeypatch):
    doc = add_doc(lib, text="x" * 500)
    monkeypatch.setattr(file_library, "PREVIEW_MAX_CHARS", 50)
    preview = lib.preview_item(doc["id"])
    assert len(preview["content"]) == 50
    assert preview["truncated"] is True
    pdf = lib.add_item({"kind": "document", "filename": "a.pdf",
                        "content_base64": b64(b"%PDF-1.4")})["item"]
    assert pdf["previewable"] is True  # served as a file, not text
    with pytest.raises(LibraryError):
        lib.preview_item(pdf["id"])


def test_owned_scan_autoindexes_and_prunes(lib, tmp_path):
    dropped = tmp_path / "library" / "media" / "images" / "logo.png"
    dropped.write_bytes(b"\x89PNG")
    ignored = tmp_path / "library" / "documents" / "run.exe"
    ignored.write_bytes(b"MZ")
    items = lib.list_items()["items"]
    assert [i["title"] for i in items] == ["logo"]
    assert items[0]["source"] == "library" and items[0]["owned"]
    again = lib.list_items()["items"]
    assert again[0]["id"] == items[0]["id"]  # stable, deduped
    dropped.unlink()
    assert lib.list_items()["items"] == []  # pruned


# -- media ------------------------------------------------------------------

def test_media_add_filter_by_kind_and_space_with_duration(tmp_path):
    lib = FileLibrary(tmp_path, probe_fn=lambda path: 12.5)
    space = lib.create_space({"name": "Media"})["space"]
    image = lib.add_item({"kind": "image", "filename": "cover.jpg",
                          "content_base64": b64(b"\xff\xd8"),
                          "space_id": space["id"]})["item"]
    video_src = tmp_path / "clip.mp4"
    video_src.write_bytes(b"\0" * 64)
    video = lib.add_item({"kind": "video",
                          "source_path": str(video_src),
                          "space_id": space["id"]})["item"]
    podcast = lib.add_item({"kind": "podcast", "filename": "ep1.mp3",
                            "content_base64": b64(b"ID3")})["item"]
    assert image["duration_sec"] is None
    assert video["duration_sec"] == 12.5
    assert podcast["duration_sec"] == 12.5
    assert Path(video["path"]).parent.name == "videos"
    assert Path(podcast["path"]).parent.name == "audio"
    assert [i["id"] for i in lib.list_items(
        kind="video", space=space["id"])["items"]] == [video["id"]]
    assert [i["id"] for i in lib.list_items(
        kind="podcast", space="unassigned")["items"]] == [podcast["id"]]
    counts = lib.list_spaces()["spaces"][0]["counts"]
    assert counts["images"] == counts["videos"] == 1
    assert counts["podcasts"] == 0


def test_file_content_types_and_svg_safety(lib):
    cases = [
        ("document", "a.pdf", "application/pdf"),
        ("image", "a.png", "image/png"),
        ("video", "a.mp4", "video/mp4"),
        ("podcast", "a.mp3", "audio/mpeg"),
        ("document", "a.txt", "text/plain; charset=utf-8"),
    ]
    for kind, filename, expected in cases:
        item = lib.add_item({"kind": kind, "filename": filename,
                             "content_base64": b64(b"data")})["item"]
        target = lib.read_file(item["id"])
        assert target["content_type"] == expected
        assert target["data"] == b"data"
        assert target["headers"]["X-Content-Type-Options"] == "nosniff"
    svg = lib.add_item({
        "kind": "image", "filename": "logo.svg",
        "content_base64": b64(b"<svg onload='x()'/>")})["item"]
    target = lib.read_file(svg["id"])
    assert target["content_type"] == "image/svg+xml"
    assert "sandbox" in target["headers"]["Content-Security-Policy"]


# -- security -----------------------------------------------------------------

def test_traversal_bad_ext_and_oversize_rejected(lib, tmp_path,
                                                 monkeypatch):
    for bad_id in ("../../etc/passwd", "..\\secret", "/etc/passwd", ""):
        with pytest.raises(LibraryError):
            lib.preview_item(bad_id)
        with pytest.raises(LibraryError):
            lib.read_file(bad_id)
        with pytest.raises(LibraryError):
            lib.delete_item({"id": bad_id})
    # A traversal filename is sanitised into the library, never out.
    item = lib.add_item({"kind": "document",
                         "filename": "../../evil.txt",
                         "content_base64": b64(b"hi")})["item"]
    assert item["filename"] == "evil.txt"
    assert (tmp_path / "library" / "documents").resolve() in \
        Path(item["path"]).parents
    assert not (tmp_path / "evil.txt").exists()

    with pytest.raises(LibraryError):
        lib.add_item({"kind": "document", "filename": "run.exe",
                      "content_base64": b64(b"MZ")})
    with pytest.raises(LibraryError):
        lib.add_item({"kind": "image", "filename": "photo.mp4",
                      "content_base64": b64(b"x")})
    with pytest.raises(LibraryError):
        lib.add_item({"kind": "document",
                      "source_path": str(tmp_path / "missing.txt")})
    with pytest.raises(LibraryError):
        lib.add_item({"kind": "document",
                      "source_path": str(tmp_path)})
    with pytest.raises(LibraryError):
        lib.add_item({"kind": "document", "filename": "a.txt",
                      "content_base64": "not!base64!"})
    with pytest.raises(LibraryError):
        lib.add_item({"kind": "document", "filename": "a.txt",
                      "content_base64": b64(b"x"),
                      "space_id": "sp_missing"})

    big = tmp_path / "big.pdf"
    with big.open("wb") as handle:
        handle.truncate(file_library.SIZE_LIMITS["document"] + 1)
    with pytest.raises(LibraryError, match="too large"):
        lib.add_item({"kind": "document", "source_path": str(big)})
    monkeypatch.setattr(file_library, "BASE64_MAX_BYTES", 8)
    with pytest.raises(LibraryError, match="too large"):
        lib.add_item({"kind": "video", "filename": "a.mp4",
                      "content_base64": b64(b"x" * 64)})


# -- generated / external indexing -------------------------------------------

def test_videokit_indexing_and_external_delete_keeps_source(lib, tmp_path):
    export_dir = tmp_path / "videokit" / "vk_1"
    export_dir.mkdir(parents=True)
    output = export_dir / "output.mp4"
    output.write_bytes(b"\0" * 32)
    voiceover = export_dir / "voiceover.mp3"
    voiceover.write_bytes(b"ID3")
    (tmp_path / "videokit" / "projects.json").write_text(json.dumps([{
        "id": "vk_1", "title": "Dinosaur Film",
        "output": str(output), "voiceover": str(voiceover),
        "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-02T00:00:00Z"}]), encoding="utf-8")

    videos = lib.list_items(kind="video")["items"]
    podcasts = lib.list_items(kind="podcast")["items"]
    assert len(videos) == len(podcasts) == 1
    assert videos[0]["title"] == "Dinosaur Film"
    assert podcasts[0]["title"] == "Dinosaur Film voiceover"
    assert videos[0]["source"] == "videokit"
    assert videos[0]["owned"] is False
    # Re-listing dedupes by source id — same item, no copies.
    assert lib.list_items(kind="video")["items"][0]["id"] == \
        videos[0]["id"]
    # Library-side edits survive re-indexing.
    space = lib.create_space({"name": "Films"})["space"]
    lib.update_item({"id": videos[0]["id"], "space_id": space["id"],
                     "title": "Final Cut"})
    refreshed = lib.list_items(kind="video")["items"][0]
    assert refreshed["title"] == "Final Cut"
    assert refreshed["space_id"] == space["id"]

    deleted = lib.delete_item({"id": videos[0]["id"]})
    assert deleted["source_kept"] is True
    assert output.is_file()  # source kept
    assert lib.list_items(kind="video")["items"] == []  # tombstoned

    voiceover.unlink()  # missing generated file is pruned
    assert lib.list_items(kind="podcast")["items"] == []


class FakeSidecar:
    def __init__(self, db_path, secrets=None):
        import threading as _threading
        self._db_lock = _threading.Lock()
        self.db_path = db_path
        self.secrets = secrets or {}

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def get_secret(self, name):
        return self.secrets.get(name)


def test_artifact_and_notebook_indexing(tmp_path):
    artifact_file = tmp_path / "workspace" / "report.md"
    artifact_file.parent.mkdir(parents=True)
    artifact_file.write_text("# Report\n", encoding="utf-8")
    db_path = tmp_path / "localbotz.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE artifacts (id TEXT PRIMARY KEY, session_id TEXT,"
        " title TEXT, kind TEXT, filename TEXT, path TEXT,"
        " created_at INTEGER, updated_at INTEGER)")
    conn.execute(
        "INSERT INTO artifacts VALUES (?,?,?,?,?,?,?,?)",
        ("art_1", "s1", "Quarterly Report", "document", "report.md",
         str(artifact_file), 1764547200, 1764547200))
    conn.execute(
        "INSERT INTO artifacts VALUES (?,?,?,?,?,?,?,?)",
        ("art_gone", "s1", "Gone", "document", "gone.md",
         str(tmp_path / "nope.md"), 1764547200, 1764547200))
    conn.commit()
    conn.close()

    notes_dir = tmp_path / "multiagent"
    notes_dir.mkdir(parents=True)
    (notes_dir / "notebook.json").write_text(json.dumps([{
        "id": "note_1", "title": "Ideas", "body": "Build a library.",
        "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-01T00:00:00Z"}]), encoding="utf-8")

    lib = FileLibrary(tmp_path, sidecar=FakeSidecar(db_path),
                      probe_fn=False)
    docs = {i["title"]: i
            for i in lib.list_items(kind="document")["items"]}
    assert set(docs) == {"Quarterly Report", "Ideas"}
    assert docs["Quarterly Report"]["source"] == "artifact"
    assert docs["Quarterly Report"]["owned"] is False
    note = docs["Ideas"]
    assert note["source"] == "notebook" and note["path"] == ""
    assert lib.preview_item(note["id"])["content"] == \
        "Build a library."
    served = lib.read_file(note["id"])
    assert served["data"] == b"Build a library."
    assert served["content_type"].startswith("text/markdown")

    deleted = lib.delete_item({"id": note["id"]})
    assert deleted["source_kept"] is True
    titles = [i["title"] for i in lib.list_items()["items"]]
    assert titles == ["Quarterly Report"]  # note not re-indexed
    assert (notes_dir / "notebook.json").is_file()


# -- podcasts -----------------------------------------------------------------

def test_podcast_generate_with_mocked_tts_and_secret(tmp_path):
    calls = []

    def fake_tts(text, voice_id, api_key):
        calls.append((text, voice_id, api_key))
        return b"ID3-fake-audio"

    lib = FileLibrary(
        tmp_path, probe_fn=lambda path: 42.0,
        secret_getter=lambda name: "key-123"
        if name == "elevenlabs-api-key" else None,
        tts_fns={"elevenlabs": fake_tts})
    space = lib.create_space({"name": "Shows"})["space"]
    item = lib.generate_podcast({
        "title": "Episode One", "description": "Pilot",
        "script": "Welcome to the show.",
        "voice_provider": "elevenlabs", "voice_id": "voice-9",
        "space_id": space["id"]})["item"]
    assert calls == [("Welcome to the show.", "voice-9", "key-123")]
    assert item["kind"] == "podcast" and item["owned"] is True
    assert item["source"] == "generated"
    assert item["duration_sec"] == 42.0
    assert item["space_id"] == space["id"]
    assert Path(item["path"]).read_bytes() == b"ID3-fake-audio"
    assert Path(item["path"]).parent.name == "audio"


def test_podcast_generate_plain_errors_without_key(tmp_path):
    lib = FileLibrary(tmp_path, probe_fn=False,
                      secret_getter=lambda name: None)
    with pytest.raises(LibraryError, match="ai33 API key"):
        lib.generate_podcast({
            "title": "Ep", "script": "Hello",
            "voice_provider": "ai33", "voice_id": "elevenlabs_x"})
    with pytest.raises(LibraryError, match="voice_provider"):
        lib.generate_podcast({
            "title": "Ep", "script": "Hello",
            "voice_provider": "other", "voice_id": "x"})
    with pytest.raises(LibraryError, match="script"):
        lib.generate_podcast({
            "title": "Ep", "script": " ",
            "voice_provider": "ai33", "voice_id": "x"})


# -- HTTP routes ----------------------------------------------------------------

def test_http_routes(tmp_path):
    from localbotz_sidecar import QuietServer, Sidecar, make_handler

    sidecar = Sidecar(tmp_path, "http://127.0.0.1:1", "test-token")
    server = QuietServer(("127.0.0.1", 0), make_handler(sidecar))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        def call(method, path, body=None, token="test-token",
                 headers=None):
            req = urllib.request.Request(
                base + path, method=method,
                data=json.dumps(body).encode()
                if body is not None else None,
                headers={"Content-Type": "application/json",
                         **({"Authorization": f"Bearer {token}"}
                            if token else {}),
                         **(headers or {})})
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, resp.headers, resp.read()
            except urllib.error.HTTPError as e:
                return e.code, e.headers, e.read()

        status, _h, raw = call("GET", "/library/spaces", token=None)
        assert status == 401
        status, _h, raw = call("POST", "/library/spaces",
                               {"name": "HTTP Space"})
        assert status == 200
        space = json.loads(raw)["space"]
        status, _h, raw = call("POST", "/library/items/add", {
            "kind": "document", "filename": "hello.txt",
            "content_base64": b64(b"hello library"),
            "space_id": space["id"]})
        assert status == 200, raw
        item = json.loads(raw)["item"]
        status, _h, raw = call(
            "GET", "/library/items?kind=document&q=hello")
        assert [i["id"] for i in json.loads(raw)["items"]] == [item["id"]]
        status, _h, raw = call(
            "GET", f"/library/items/preview?id={item['id']}")
        assert json.loads(raw)["content"] == "hello library"
        status, headers, raw = call("GET", f"/library/file?id={item['id']}")
        assert status == 200 and raw == b"hello library"
        assert headers["Content-Type"].startswith("text/plain")
        assert headers["X-Content-Type-Options"] == "nosniff"

        # Ranged media serving for audio/video seek.
        status, _h, raw = call("POST", "/library/items/add", {
            "kind": "video", "filename": "clip.mp4",
            "content_base64": b64(b"0123456789")})
        video = json.loads(raw)["item"]
        status, headers, raw = call(
            "GET", f"/library/file?id={video['id']}",
            headers={"Range": "bytes=2-5"})
        assert status == 206 and raw == b"2345"
        assert headers["Content-Range"] == "bytes 2-5/10"
        assert headers["Content-Type"] == "video/mp4"

        status, _h, raw = call("GET", "/library/file?id=../../etc/passwd")
        assert status == 400
        status, _h, raw = call("POST", "/library/podcasts/generate", {
            "title": "Ep", "script": "Hi",
            "voice_provider": "elevenlabs", "voice_id": "v1"})
        assert status == 400
        assert "ElevenLabs API key" in json.loads(raw)["error"]
        # Older /library/* routes still fall through untouched.
        status, _h, raw = call("GET", "/library/plan")
        assert status == 200, raw
    finally:
        server.shutdown()
