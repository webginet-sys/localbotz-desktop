"""Skills backend tests — marketplace packs, import, edit, delete.

Run:  /home/hatch/workspace/.scratch/lb-license-venv/bin/python -m pytest sidecar/tests/test_skills.py -q
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from localbotz_sidecar import Sidecar  # noqa: E402
from skills import (delete_skill, get_skill, import_skill, list_skills,  # noqa: E402
                    update_skill)


@pytest.fixture()
def sc(tmp_path):
    return Sidecar(tmp_path, "http://127.0.0.1:9", "test")


def _md(name="My Skill"):
    return f"# {name}\n\nDoes useful things.\n\n## Steps\n\n1. Do the thing.\n"


# -- marketplace -------------------------------------------------------
def test_marketplace_lists_three_shipped_packs(sc):
    out = list_skills(sc)
    assert [s["id"] for s in out["marketplace"]] == [
        "code-review", "data-analysis", "debugging"]
    for s in out["marketplace"]:
        assert s["scope"] == "marketplace"
        assert s["description"]
        assert s["path"].endswith("/SKILL.md")
    assert out["workspace"] == [] and out["global"] == []


def test_marketplace_get_returns_real_content(sc):
    skill = get_skill(sc, "code-review")
    assert skill is not None
    assert skill["name"] == "Code Review"
    assert "off-by-one" in skill["content"]
    assert get_skill(sc, "no-such-skill") is None


def test_marketplace_edit_and_delete_refused(sc):
    with pytest.raises(ValueError, match="cannot be edited"):
        update_skill(sc, "debugging", {"name": "Renamed"})
    with pytest.raises(ValueError, match="cannot be uninstalled"):
        delete_skill(sc, "debugging")
    assert get_skill(sc, "debugging") is not None


# -- import ------------------------------------------------------------
def test_import_text_writes_file_and_row(sc):
    rec = import_skill(sc, {"name": "My Skill", "scope": "workspace",
                            "source": "text", "content": _md()})
    assert rec["id"].startswith("skill_")
    assert rec["name"] == "My Skill" and rec["scope"] == "workspace"
    assert rec["description"] == "Does useful things."
    path = Path(sc.data_dir) / "skills" / rec["path"]
    assert path.is_file() and "# My Skill" in path.read_text()
    assert [s["id"] for s in list_skills(sc)["workspace"]] == [rec["id"]]
    assert get_skill(sc, rec["id"])["content"] == _md()


def test_import_file_source_uses_filename_as_name(sc):
    rec = import_skill(sc, {"name": "", "scope": "global", "source": "file",
                            "filename": "tender-check.md", "content": _md("Tender Check")})
    assert rec["name"] == "tender check"
    assert rec["scope"] == "global"


def test_import_validation(sc):
    with pytest.raises(ValueError, match="Give the skill a name"):
        import_skill(sc, {"name": " ", "scope": "workspace",
                          "source": "text", "content": _md()})
    with pytest.raises(ValueError, match="Workspace or Global"):
        import_skill(sc, {"name": "X", "scope": "marketplace",
                          "source": "text", "content": _md()})
    with pytest.raises(ValueError, match="needs some instructions"):
        import_skill(sc, {"name": "X", "scope": "workspace",
                          "source": "text", "content": "  "})
    with pytest.raises(ValueError, match="100 KB"):
        import_skill(sc, {"name": "X", "scope": "workspace",
                          "source": "text", "content": "x" * (100 * 1024 + 1)})


def test_import_duplicate_rejected(sc):
    import_skill(sc, {"name": "My Skill", "scope": "workspace",
                      "source": "text", "content": _md()})
    with pytest.raises(ValueError, match="already exists"):
        import_skill(sc, {"name": "my skill", "scope": "workspace",
                          "source": "text", "content": _md()})
    # Same name in the other scope is fine.
    rec = import_skill(sc, {"name": "My Skill", "scope": "global",
                            "source": "text", "content": _md()})
    assert rec["scope"] == "global"


# -- edit + delete -------------------------------------------------------
def test_workspace_edit_rename_and_content(sc):
    rec = import_skill(sc, {"name": "Old Name", "scope": "workspace",
                            "source": "text", "content": _md("Old Name")})
    updated = update_skill(sc, rec["id"], {"name": "New Name"})
    assert updated["name"] == "New Name"
    assert updated["id"] == rec["id"]
    assert get_skill(sc, rec["id"])["content"] == _md("Old Name")
    updated = update_skill(sc, rec["id"], {"content": _md("New Name")})
    assert updated["description"] == "Does useful things."
    assert get_skill(sc, rec["id"])["content"] == _md("New Name")
    assert update_skill(sc, "skill_nope", {"name": "X"}) is None


def test_workspace_delete_removes_row_and_file(sc):
    rec = import_skill(sc, {"name": "Gone Soon", "scope": "workspace",
                            "source": "text", "content": _md("Gone Soon")})
    folder = Path(sc.data_dir) / "skills" / "workspace" / "gone-soon"
    assert folder.is_dir()
    assert delete_skill(sc, rec["id"]) is True
    assert not folder.exists()
    assert get_skill(sc, rec["id"]) is None
    assert list_skills(sc)["workspace"] == []
    assert delete_skill(sc, rec["id"]) is False
