"""Skills Manager tests — registry browse (local + GitHub fetch),
install/update/remove, checksum, frontmatter, traversal, enable,
MCP, script approval, team skill injection."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from multiagent import MultiAgentStore
from skills_manager import (SkillsError, SkillsManager,
                            parse_frontmatter, registry_raw_url,
                            validate_skill_md)

SKILL_MD = """---
name: demo-skill
description: A demo skill for tests.
version: 1.0.0
author: Webginet Team
---

# Demo Skill

Do the demo thing carefully.
"""

DESIGN_MD = """---
name: demo-design
description: A demo design tool.
version: 2.0.0
author: Webginet Team
---

# Demo Design

Use the grid.
"""


def make_registry(root: Path, version="1.0.0", checksum=True):
    skill_dir = root / "skills" / "demo-skill"
    (skill_dir / "scripts").mkdir(parents=True, exist_ok=True)
    md = SKILL_MD.replace("1.0.0", version)
    (skill_dir / "SKILL.md").write_text(md)
    (skill_dir / "scripts" / "hello.py").write_text(
        "print('hello from skill')\n")
    (skill_dir / "evil.exe").write_bytes(b"MZ")
    design_dir = root / "design" / "demo-design"
    design_dir.mkdir(parents=True, exist_ok=True)
    (design_dir / "DESIGN.md").write_text(DESIGN_MD)
    registry = {
        "name": "localbotz-skills", "version": "1.0.0",
        "skills": [
            {"name": "demo-skill", "description": "A demo skill for tests.",
             "version": version, "author": "Webginet Team",
             "path": "skills/demo-skill", "type": "skill",
             "tags": ["demo"],
             "checksum": ("sha256:" + hashlib.sha256(
                 md.encode()).hexdigest()) if checksum else "",
             "files": ["scripts/hello.py"]},
            {"name": "demo-design", "description": "A demo design tool.",
             "version": "2.0.0", "author": "Webginet Team",
             "path": "design/demo-design", "type": "design",
             "tags": [], "checksum": "sha256:" + hashlib.sha256(
                 DESIGN_MD.encode()).hexdigest()},
            {"name": "../evil", "description": "bad", "version": "1",
             "author": "x", "path": "../evil", "type": "skill"},
        ],
    }
    (root / "registry.json").write_text(json.dumps(registry))
    return root


@pytest.fixture()
def manager(tmp_path):
    registry = make_registry(tmp_path / "registry")
    return SkillsManager(tmp_path / "data"), str(registry)


def test_registry_url_rules():
    assert registry_raw_url(
        "https://github.com/webginet-sys/localbotz-skills") == (
        "https://raw.githubusercontent.com/webginet-sys/"
        "localbotz-skills/main/registry.json")
    with pytest.raises(SkillsError):
        registry_raw_url("https://evil.example.com/repo")
    with pytest.raises(SkillsError):
        registry_raw_url("http://github.com/a/b")


def test_frontmatter_validation():
    meta = validate_skill_md(SKILL_MD, expected_name="demo-skill")
    assert meta["author"] == "Webginet Team"
    assert parse_frontmatter("# no frontmatter") == {}
    with pytest.raises(SkillsError):
        validate_skill_md("# Just a heading\n")
    with pytest.raises(SkillsError):
        validate_skill_md(SKILL_MD, expected_name="other")


def test_browse_install_enable_remove(manager):
    sm, source = manager
    browsed = sm.browse_registry(source)
    names = [e["name"] for e in browsed["entries"]]
    assert names == ["demo-skill", "demo-design"]  # ../evil dropped
    result = sm.install("demo-skill", source)
    assert result["installed"] is True
    skill = result["skill"]
    assert skill["enabled"] is True
    assert "scripts/hello.py" in skill["files"]
    assert "evil.exe" not in skill["files"]  # extension allowlist
    assert (sm.installed_root / "demo-skill" / "SKILL.md").is_file()
    sm.install("demo-design", source)
    assert (sm.design_root / "demo-design" / "DESIGN.md").is_file()
    assert len(sm.list_installed()) == 2
    sm.set_enabled("demo-skill", False)
    assert sm.get_installed("demo-skill")["enabled"] is False
    assert sm.skills_prompt(["demo-skill"]) == ""  # disabled excluded
    sm.set_enabled("demo-skill", True)
    assert "Do the demo thing" in sm.skills_prompt(["demo-skill"])
    assert sm.remove("demo-skill")["removed"] is True
    assert not (sm.installed_root / "demo-skill").exists()
    with pytest.raises(SkillsError):
        sm.get_installed("demo-skill")
    with pytest.raises(SkillsError):
        sm.install("../evil", source)


def test_update_available(manager, tmp_path):
    sm, source = manager
    sm.install("demo-skill", source)
    make_registry(Path(source), version="1.1.0")
    entry = next(e for e in sm.browse_registry(source)["entries"]
                 if e["name"] == "demo-skill")
    assert entry["update_available"] is True
    sm.install("demo-skill", source)
    assert sm.get_installed("demo-skill")["version"] == "1.1.0"


def test_checksum_mismatch_refused(tmp_path):
    registry = make_registry(tmp_path / "registry")
    payload = json.loads((registry / "registry.json").read_text())
    payload["skills"][0]["checksum"] = "sha256:" + "0" * 64
    (registry / "registry.json").write_text(json.dumps(payload))
    sm = SkillsManager(tmp_path / "data")
    with pytest.raises(SkillsError, match="Checksum"):
        sm.install("demo-skill", str(registry))
    assert sm.list_installed() == []


def test_github_fetch_install(tmp_path):
    registry = make_registry(tmp_path / "registry")
    files = {
        "https://raw.githubusercontent.com/webginet-sys/"
        "localbotz-skills/main/registry.json":
            (registry / "registry.json").read_bytes(),
        "https://raw.githubusercontent.com/webginet-sys/"
        "localbotz-skills/main/skills/demo-skill/SKILL.md":
            SKILL_MD.encode(),
        "https://raw.githubusercontent.com/webginet-sys/"
        "localbotz-skills/main/skills/demo-skill/scripts/hello.py":
            b"print('hi')\n",
    }
    sm = SkillsManager(tmp_path / "data",
                       fetch_fn=lambda url: files[url])
    browsed = sm.browse_registry(
        "https://github.com/webginet-sys/localbotz-skills")
    assert browsed["origin"]["kind"] == "github"
    sm.install("demo-skill",
               "https://github.com/webginet-sys/localbotz-skills")
    assert sm.get_installed("demo-skill")["scripts"] == \
        ["scripts/hello.py"]


def test_script_approval_gate(manager):
    sm, source = manager
    sm.install("demo-skill", source)
    gated = sm.run_script("demo-skill", "scripts/hello.py")
    assert gated["needs_approval"] is True and gated["ran"] is False
    ran = sm.run_script("demo-skill", "scripts/hello.py", approved=True)
    assert ran["ran"] is True and ran["exit_code"] == 0
    assert "hello from skill" in ran["stdout"]
    with pytest.raises(SkillsError):
        sm.run_script("demo-skill", "../outside.py", approved=True)
    with pytest.raises(SkillsError):
        sm.run_script("demo-skill", "SKILL.md", approved=True)


def test_mcp_and_team_injection(manager, tmp_path):
    sm, source = manager
    sm.install("demo-skill", source)
    listed = sm.handle_mcp("skills_list", {})
    assert listed["skills"][0]["name"] == "demo-skill"
    got = sm.handle_mcp("skills_get", {"name": "demo-skill"})
    assert "Do the demo thing" in got["content"]
    with pytest.raises(SkillsError):
        sm.handle_mcp("skills_nope", {})

    seen = {}

    def chat(agent, messages):
        seen[agent["name"]] = messages[0]["content"]
        return {"text": "ok", "tokens": 1, "cost_usd": 0.0,
                "provider": "test", "model": agent["model"]}

    ma = MultiAgentStore(tmp_path / "data", chat_fn=chat,
                         skills_provider=lambda: sm)
    result = ma.run_team("parallel", "Do it", [
        {"name": "Aria", "role": "Writer", "model": "hub-fast",
         "skills": ["demo-skill"]},
        {"name": "Ben", "role": "Writer", "model": "hub-fast"},
    ])
    assert "Skill: demo-skill" in seen["Aria"]
    assert "demo-skill" not in seen["Ben"]
    assert result["transcript"]["messages"][0]["skills_used"] == \
        ["demo-skill"]


def test_real_local_registry(tmp_path):
    """The seeded localbotz-skills repo installs cleanly."""
    repo = Path(__file__).resolve().parents[3] / "localbotz-skills"
    if not (repo / "registry.json").is_file():
        pytest.skip("localbotz-skills repo not present")
    sm = SkillsManager(tmp_path / "data")
    browsed = sm.browse_registry(str(repo))
    assert len(browsed["entries"]) == 14
    for entry in browsed["entries"]:
        sm.install(entry["name"], str(repo))
    installed = sm.list_installed()
    assert len(installed) == 14
    assert sum(1 for s in installed if s["type"] == "design") == 5
