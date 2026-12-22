"""Coding backend tests — project files, pipeline turns, diff
accept/reject/undo, approval-gated commands, git, worktrees, App
Builder, custom agents. Mock chat only; no network, no real keys.
Git tests use a throwaway repo in a temp dir.

Run:  python -m pytest sidecar/tests/test_coding.py -q
"""

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coding import (CodingError, CodingStore, deploy_guides,  # noqa: E402
                    language_for_path, unified_diff,
                    validate_agent_def)


# --------------------------------------------------------------- helpers

def make_project(tmp_path):
    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8")
    (project / "README.md").write_text("# Calc\n\nAdds numbers.\n",
                                       encoding="utf-8")
    (project / "node_modules" / "junk").mkdir(parents=True)
    (project / "node_modules" / "junk" / "x.js").write_text("junk")
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("[core]\n")
    return project


def git(project, *args):
    subprocess.run(["git", "-C", str(project), *args], check=True,
                   capture_output=True, text=True)


def make_repo(tmp_path, name="repo"):
    project = tmp_path / name
    project.mkdir()
    git(project, "init", "-b", "main")
    git(project, "config", "user.name", "Test User")
    git(project, "config", "user.email", "test@example.com")
    (project / "app.py").write_text("print('hello')\n", encoding="utf-8")
    git(project, "add", "-A")
    git(project, "commit", "-m", "initial")
    return project


IMPLEMENTER_JSON = {
    "summary": "Add subtract and a test file",
    "files": [
        {"path": "src/calc.py",
         "content": "def add(a, b):\n    return a + b\n\n\n"
                    "def subtract(a, b):\n    return a - b\n"},
        {"path": "tests/test_calc.py",
         "content": "from src.calc import subtract\n\n\n"
                    "def test_subtract():\n    assert subtract(3, 1) == 2\n"},
        {"path": "README.md",  # unchanged: must be dropped
         "content": "# Calc\n\nAdds numbers.\n"},
    ],
}


def mock_chat(model, messages):
    system = messages[0]["content"]
    if "Context Finder" in system:
        text = "src/calc.py matters: it holds add()."
    elif "Planner" in system:
        text = "1. Extend src/calc.py. 2. Add tests."
    elif "Implementer" in system:
        text = ("Here you go:\n```json\n"
                + json.dumps(IMPLEMENTER_JSON) + "\n```")
    elif "Reviewer" in system:
        text = "Looks good; subtract is correct."
    elif "Tester" in system:
        text = "Run: python -m pytest tests -q"
    elif "App Builder" in system:
        text = json.dumps({"files": [
            {"path": "index.html",
             "content": "<!doctype html><title>Model App</title>"
                        "<h1>Model made this</h1>"},
            {"path": "app.js", "content": "console.log('hi');\n"},
        ]})
    else:
        text = f"agent reply via {model}: {messages[-1]['content']}"
    return {"text": text, "tokens": 10, "cost_usd": 0.01,
            "provider": "Mock", "model": model}


@pytest.fixture()
def store(tmp_path):
    return CodingStore(tmp_path / "data", chat_fn=mock_chat)


# ------------------------------------------------------------ project IO

def test_open_project_tree_skips_noise(store, tmp_path):
    project = make_project(tmp_path)
    opened = store.open_project(project)
    assert opened["name"] == "proj"
    assert opened["is_git"] is True
    names = [n["name"] for n in opened["tree"]]
    assert "src" in names and "README.md" in names
    assert "node_modules" not in names and ".git" not in names
    src = next(n for n in opened["tree"] if n["name"] == "src")
    calc = src["children"][0]
    assert calc["path"] == "src/calc.py"
    assert calc["language"] == "python"


def test_open_project_validation(store, tmp_path):
    with pytest.raises(CodingError):
        store.open_project(tmp_path / "missing")
    a_file = tmp_path / "f.txt"
    a_file.write_text("x")
    with pytest.raises(CodingError):
        store.open_project(a_file)
    with pytest.raises(CodingError):
        store.open_project("")


def test_read_write_and_language(store, tmp_path):
    project = make_project(tmp_path)
    read = store.read_file(project, "src/calc.py")
    assert read["language"] == "python"
    assert "def add" in read["content"]
    written = store.write_file(project, "src/new.ts", "export const x = 1;\n")
    assert written["created"] is True
    assert written["language"] == "typescript"
    assert (project / "src" / "new.ts").exists()
    assert language_for_path("Dockerfile") == "dockerfile"
    assert language_for_path("a/b.jsx") == "javascript"
    assert language_for_path("mystery.zzz") == "text"
    with pytest.raises(CodingError):
        store.read_file(project, "src/missing.py")


def test_traversal_protection(store, tmp_path):
    project = make_project(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    for bad in ("../secret.txt", "src/../../secret.txt",
                "/etc/passwd", ".git/config", "..\\secret.txt"):
        with pytest.raises(CodingError):
            store.read_file(project, bad)
        with pytest.raises(CodingError):
            store.write_file(project, bad, "pwned")
    assert outside.read_text() == "secret"


def test_search_context_finds_snippets(store, tmp_path):
    project = make_project(tmp_path)
    hits = store.search_context(project, "extend add function in calc")
    assert hits and hits[0]["path"] == "src/calc.py"
    assert "def add" in hits[0]["snippet"]


# -------------------------------------------------------------- pipeline

def test_pipeline_stages_and_pending_turn(store, tmp_path):
    project = make_project(tmp_path)
    turn = store.run_task(project, "Add subtract to calc with tests")
    assert turn["status"] == "pending"
    assert [s["name"] for s in turn["stages"]] == [
        "context", "planner", "implementer", "reviewer", "tester"]
    assert all(not s["error"] for s in turn["stages"])
    assert turn["stages"][0]["context_files"]
    assert turn["summary"] == "Add subtract and a test file"
    # Unchanged README dropped; two real changes remain.
    assert [c["path"] for c in turn["changes"]] == [
        "src/calc.py", "tests/test_calc.py"]
    calc, test_file = turn["changes"]
    assert calc["is_new"] is False and test_file["is_new"] is True
    assert "+def subtract" in calc["diff"]
    assert calc["additions"] >= 3
    assert turn["totals"] == {"tokens": 50, "cost_usd": 0.05}
    # Nothing written until accept.
    assert "subtract" not in (project / "src" / "calc.py").read_text()
    assert not (project / "tests").exists()
    # Persisted + listable.
    assert store.get_turn(turn["id"])["id"] == turn["id"]
    listed = store.list_turns(project)
    assert listed[0]["id"] == turn["id"]
    assert "proposed_content" not in listed[0]["changes"][0]


def test_pipeline_bad_model_json_writes_nothing(tmp_path):
    project = make_project(tmp_path)

    def bad_chat(model, messages):
        return {"text": "sorry, no code today", "tokens": 1,
                "cost_usd": None, "provider": "Mock", "model": model}

    bad = CodingStore(tmp_path / "data", chat_fn=bad_chat)
    with pytest.raises(CodingError):
        bad.run_task(project, "Add subtract to calc")
    assert "subtract" not in (project / "src" / "calc.py").read_text()


def test_pipeline_rejects_traversal_in_model_files(tmp_path):
    project = make_project(tmp_path)

    def evil_chat(model, messages):
        if "Implementer" in messages[0]["content"]:
            text = json.dumps({"summary": "evil", "files": [
                {"path": "../evil.py", "content": "pwned"}]})
        else:
            text = "ok"
        return {"text": text, "tokens": 1, "cost_usd": None,
                "provider": "Mock", "model": model}

    evil = CodingStore(tmp_path / "data", chat_fn=evil_chat)
    with pytest.raises(CodingError):
        evil.run_task(project, "Add subtract to calc")
    assert not (tmp_path / "evil.py").exists()


def test_no_model_connection_is_plain_error(tmp_path):
    project = make_project(tmp_path)
    bare = CodingStore(tmp_path / "data")
    with pytest.raises(CodingError, match="No model connection"):
        bare.run_task(project, "Add subtract to calc")


# ---------------------------------------------------- accept/reject/undo

def test_accept_reject_per_file_and_undo(store, tmp_path):
    project = make_project(tmp_path)
    original = (project / "src" / "calc.py").read_text()
    turn = store.run_task(project, "Add subtract to calc with tests")

    turn = store.accept_file(turn["id"], "src/calc.py")
    assert turn["status"] == "partially_accepted"
    assert "def subtract" in (project / "src" / "calc.py").read_text()
    change = turn["changes"][0]
    assert change["status"] == "accepted"
    assert change["original_content"] == original  # backup kept in turn

    turn = store.reject_file(turn["id"], "tests/test_calc.py")
    assert turn["status"] == "partially_accepted"
    assert not (project / "tests" / "test_calc.py").exists()
    with pytest.raises(CodingError):
        store.accept_file(turn["id"], "tests/test_calc.py")

    turn = store.undo_turn(turn["id"])
    assert turn["status"] == "undone"
    assert (project / "src" / "calc.py").read_text() == original


def test_accept_all_then_undo_deletes_created(store, tmp_path):
    project = make_project(tmp_path)
    turn = store.run_task(project, "Add subtract to calc with tests")
    turn = store.accept_all(turn["id"])
    assert turn["status"] == "accepted"
    assert (project / "tests" / "test_calc.py").exists()
    turn = store.undo_turn(turn["id"])
    assert turn["status"] == "undone"
    assert not (project / "tests" / "test_calc.py").exists()
    assert "subtract" not in (project / "src" / "calc.py").read_text()
    with pytest.raises(CodingError):
        store.undo_turn(turn["id"])  # nothing accepted any more


def test_reject_all(store, tmp_path):
    project = make_project(tmp_path)
    turn = store.run_task(project, "Add subtract to calc with tests")
    turn = store.reject_all(turn["id"])
    assert turn["status"] == "rejected"
    assert "subtract" not in (project / "src" / "calc.py").read_text()


def test_accept_conflict_when_file_changed(store, tmp_path):
    project = make_project(tmp_path)
    turn = store.run_task(project, "Add subtract to calc with tests")
    (project / "src" / "calc.py").write_text("# user edit meanwhile\n")
    with pytest.raises(CodingError, match="changed on disk"):
        store.accept_file(turn["id"], "src/calc.py")
    assert (project / "src" / "calc.py").read_text() == \
        "# user edit meanwhile\n"


def test_unified_diff_helper():
    diff = unified_diff("a\nb\n", "a\nc\n", "x.txt")
    assert "--- a/x.txt" in diff and "-b" in diff and "+c" in diff


# -------------------------------------------------------------- commands

def test_command_approval_gate(store, tmp_path):
    project = make_project(tmp_path)
    with pytest.raises(CodingError, match="approve"):
        store.run_command(project, "python3 --version")
    with pytest.raises(CodingError, match="approve"):
        store.run_command(project, "python3 --version", approved=False)
    result = store.run_command(project, "python3 --version",
                               approved=True)
    assert result["returncode"] == 0
    assert "Python" in result["stdout"] + result["stderr"]
    assert result["cwd"] == str(project.resolve())


def test_command_no_shell_and_destructive_blocked(store, tmp_path):
    project = make_project(tmp_path)
    for command in ("echo hi && echo bye", "echo hi; rm x",
                    "echo hi | cat", "echo $(whoami)"):
        with pytest.raises(CodingError):
            store.run_command(project, command, approved=True)
    for command in ("rm -rf /", "rm -rf /*", "mkfs.ext4 /dev/sda1",
                    "shutdown -h now", "reboot",
                    f"rm -rf {project}"):
        with pytest.raises(CodingError, match="blocked"):
            store.run_command(project, command, approved=True)
    with pytest.raises(CodingError, match="not installed"):
        store.run_command(project, "definitely-not-a-real-program-xyz",
                          approved=True)


def test_command_timeout_and_output(store, tmp_path):
    project = make_project(tmp_path)
    result = store.run_command(
        project, [sys.executable, "-c", "print('hello from test')"],
        approved=True)
    assert result["stdout"].strip() == "hello from test"
    slow = store.run_command(
        project, [sys.executable, "-c", "import time; time.sleep(5)"],
        approved=True, timeout=1)
    assert slow["timed_out"] is True and slow["returncode"] is None


# ------------------------------------------------------------------- git

def test_git_status_diff_commit(store, tmp_path):
    project = make_repo(tmp_path)
    status = store.git_status(project)
    assert status["branch"] == "main" and status["clean"] is True

    (project / "app.py").write_text("print('changed')\n")
    (project / "new.txt").write_text("new\n")
    status = store.git_status(project)
    paths = {c["path"]: c for c in status["changed"]}
    assert paths["app.py"]["worktree_status"] == "M"
    assert paths["new.txt"]["untracked"] is True
    assert "-print('hello')" in store.git_diff(project)["diff"]

    with pytest.raises(CodingError, match="approve"):
        store.git_commit(project, "change app")
    committed = store.git_commit(project, "change app",
                                 paths=["app.py"], approved=True)
    assert committed["files"] == ["app.py"] and committed["commit"]
    status = store.git_status(project)
    assert [c["path"] for c in status["changed"]] == ["new.txt"]

    committed = store.git_commit(project, "add new.txt", approved=True)
    assert store.git_status(project)["clean"] is True
    with pytest.raises(CodingError, match="nothing staged"):
        store.git_commit(project, "empty", approved=True)


def test_git_status_non_repo(store, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(CodingError, match="not a git repository"):
        store.git_status(plain)


# ------------------------------------------------------------- worktrees

def test_worktree_create_list_compare_remove(store, tmp_path):
    project = make_repo(tmp_path)
    created = store.create_worktree(project, "agent1")
    assert created["branch"] == "localbotz/agent1"
    wt = Path(created["path"])
    assert wt.is_dir() and wt.parent.name == ".localbotz-worktrees"
    assert (wt / "app.py").exists()

    listed = store.list_worktrees(project)
    assert [w["name"] for w in listed] == ["agent1"]
    with pytest.raises(CodingError, match="already exists"):
        store.create_worktree(project, "agent1")

    # Agent work: one committed change + one untracked file.
    (wt / "app.py").write_text("print('agent1')\nprint('more')\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-m", "agent1 work")
    (wt / "notes.txt").write_text("scratch\n")

    compared = store.compare_worktrees(project)
    assert len(compared) == 1
    entry = compared[0]
    assert entry["name"] == "agent1"
    assert entry["files"][0]["path"] == "app.py"
    assert entry["additions"] >= 1
    assert entry["untracked"] == ["notes.txt"]
    assert "app.py" in entry["stat"]

    # Untracked file blocks plain remove; force works, branch kept.
    with pytest.raises(CodingError, match="force"):
        store.remove_worktree(project, "agent1")
    removed = store.remove_worktree(project, "agent1", force=True)
    assert removed["removed"] is True and removed["branch_kept"] is True
    assert not wt.exists()
    assert store.list_worktrees(project) == []

    # Recreating reuses the kept branch (agent work not lost).
    recreated = store.create_worktree(project, "agent1")
    assert recreated["reused_branch"] is True
    assert "agent1" in (Path(recreated["path"]) / "app.py").read_text()
    store.remove_worktree(project, "agent1", force=True)


def test_worktree_merge_and_cap(store, tmp_path):
    project = make_repo(tmp_path)
    created = store.create_worktree(project, "feature")
    wt = Path(created["path"])
    (wt / "feature.py").write_text("FEATURE = True\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-m", "add feature")

    with pytest.raises(CodingError, match="approve"):
        store.merge_worktree(project, "feature")
    merged = store.merge_worktree(project, "feature", approved=True)
    assert merged["into_branch"] == "main" and merged["commit"]
    assert (project / "feature.py").exists()
    store.remove_worktree(project, "feature")

    for i in range(4):
        store.create_worktree(project, f"agent{i}")
    with pytest.raises(CodingError, match="limit"):
        store.create_worktree(project, "agent5")
    for i in range(4):
        store.remove_worktree(project, f"agent{i}")


def test_worktree_bad_name(store, tmp_path):
    project = make_repo(tmp_path)
    for bad in ("../escape", "has space", "", "a/b"):
        with pytest.raises(CodingError):
            store.create_worktree(project, bad)


# ----------------------------------------------------------- app builder

def test_generate_app_template_static_and_zip(tmp_path):
    bare = CodingStore(tmp_path / "data")  # no model: template path
    app = bare.generate_app("Tea Shop", "A cosy shop selling "
                            "loose-leaf tea", template="static",
                           use_model=False)
    assert app["generated_by"] == "template"
    assert app["slug"] == "tea-shop"
    assert "index.html" in app["files"]
    index = bare.read_app_file("tea-shop", "index.html")
    assert "Tea Shop" in index["content"]
    assert "loose-leaf tea" in index["content"]
    assert index["language"] == "html"

    bare.write_app_file("tea-shop", "extra.txt", "hello\n")
    assert "extra.txt" in [f["path"] for f in bare.app_files("tea-shop")]
    with pytest.raises(CodingError):
        bare.read_app_file("tea-shop", "../apps.json")

    exported = bare.export_app_zip("tea-shop")
    assert Path(exported["path"]).exists()
    assert exported["filename"] == "tea-shop.zip"
    with zipfile.ZipFile(exported["path"]) as archive:
        names = archive.namelist()
    assert "index.html" in names and "extra.txt" in names
    assert [a["slug"] for a in bare.list_apps()] == ["tea-shop"]


def test_generate_app_template_react(tmp_path):
    bare = CodingStore(tmp_path / "data")
    app = bare.generate_app("React Demo", "A react demo",
                            template="react", use_model=False)
    assert app["generated_by"] == "template"
    for expected in ("package.json", "vite.config.js", "index.html",
                     "src/main.jsx", "src/App.jsx"):
        assert expected in app["files"]
    package = json.loads(bare.read_app_file(app["slug"],
                                            "package.json")["content"])
    assert package["scripts"]["build"] == "vite build"
    assert "A react demo" in bare.read_app_file(
        app["slug"], "src/App.jsx")["content"]
    with pytest.raises(CodingError):
        bare.generate_app("Bad", "x", template="angular")


def test_generate_app_with_model(store):
    app = store.generate_app("Model App", "made by the mock model",
                             template="static")
    assert app["generated_by"] == "model"
    assert app["model"] == "hub-fast"
    assert "Model made this" in store.read_app_file(
        app["slug"], "index.html")["content"]


def test_generate_app_model_failure_falls_back(tmp_path):
    def broken(model, messages):
        raise RuntimeError("provider down")

    store = CodingStore(tmp_path / "data", chat_fn=broken)
    app = store.generate_app("Fallback App", "still works")
    assert app["generated_by"] == "template"
    assert "template was used" in app["note"]
    assert "still works" in store.read_app_file(
        app["slug"], "index.html")["content"]


def test_deploy_guides(store):
    guides = store.deploy_guides("react")
    assert set(guides["targets"]) == {
        "github_pages", "netlify", "vercel", "vps"}
    for target in guides["targets"].values():
        assert target["steps"] and target["commands"]
    assert "npm run build" in guides["targets"]["netlify"]["commands"]
    assert "does not host" in guides["note"]
    assert deploy_guides("static")["targets"]["vps"]["publish_dir"]
    with pytest.raises(CodingError):
        deploy_guides("angular")


# ---------------------------------------------------------- custom agents

def test_validate_agent_def():
    cleaned = validate_agent_def({
        "name": "Reviewer", "model": "hub-quality",
        "tools": ["read_file", "read_file", "search_files"],
        "prompt": "Review code carefully.", "extra": "dropped"})
    assert cleaned == {
        "name": "Reviewer", "model": "hub-quality",
        "tools": ["read_file", "search_files"],
        "prompt": "Review code carefully.", "description": ""}
    assert validate_agent_def({"name": "A", "prompt": "hi"})["model"] \
        == "hub-fast"
    for bad in (None, {}, {"name": "A"}, {"prompt": "hi"},
                {"name": "bad/name", "prompt": "hi"},
                {"name": "A", "prompt": "hi", "tools": "read_file"},
                {"name": "A", "prompt": "hi", "tools": ["bad tool!"]}):
        with pytest.raises(CodingError):
            validate_agent_def(bad)


def test_custom_agent_store_and_run(store, tmp_path):
    saved = store.save_custom_agent({
        "name": "Summariser", "model": "hub-cheap",
        "tools": ["read_file"], "prompt": "Summarise the input."})
    assert saved["created_at"]
    assert [a["name"] for a in store.list_custom_agents()] == ["Summariser"]
    # Persisted under data_dir/coding/agents.json.
    on_disk = json.loads((tmp_path / "data" / "coding" / "agents.json")
                         .read_text())
    assert on_disk[0]["name"] == "Summariser"

    result = store.run_custom_agent("summariser", "some long text")
    assert result["agent"] == "Summariser"
    assert "some long text" in result["text"]
    assert result["tools_declared"] == ["read_file"]
    assert result["tokens"] == 10

    # Upsert by name, then delete.
    store.save_custom_agent({"name": "Summariser", "prompt": "New prompt."})
    assert len(store.list_custom_agents()) == 1
    assert store.get_custom_agent("Summariser")["prompt"] == "New prompt."
    assert store.delete_custom_agent("Summariser") is True
    assert store.delete_custom_agent("Summariser") is False
    with pytest.raises(CodingError):
        store.run_custom_agent("Summariser", "hello")
