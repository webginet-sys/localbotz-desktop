"""Batch C bug fixes: service-model task activity/routing, engine
RAM cap + live limits, marketplace sample-rating separation, and
tool-group build statuses."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LOCALBOTZ_ENGINE_MOCK", "1")

import engine as engine_mod  # noqa: E402
import marketplace as marketplace_mod  # noqa: E402
import service_models as sm  # noqa: E402
import tools as tools_mod  # noqa: E402

OMEN = {"gpu": {"name": "GTX 1070 Max-Q", "vram_gb": 7.9},
        "ram_total_gb": 32.0, "disk_free_gb": 166.0}


class FakeSidecar:
    def __init__(self):
        self.settings = {}

    def get_settings(self):
        return dict(self.settings)

    def put_settings(self, patch):
        self.settings.update(patch)
        return dict(self.settings)


# -- service models ---------------------------------------------------

def test_task_activity_is_honest():
    by_id = {t["id"]: t for t in sm.TASKS}
    for active in ("writing", "planning", "memory_extraction",
                   "summarization", "classification"):
        assert by_id[active]["active"] is True, active
    for inactive in ("reasoning", "coding", "research", "naming",
                     "translation", "compression"):
        assert by_id[inactive]["active"] is False, inactive
        assert "Not yet active" in by_id[inactive]["used_by"]
    resolved = sm.resolve_task(sm.default_config(), "translation")
    assert resolved["active"] is False
    assert sm.resolve_task(sm.default_config(), "writing")["active"]


def test_browser_planning_routes_to_planning_task():
    planning = [{"role": "system",
                 "content": "You plan browser tasks. Reply JSON only."},
                {"role": "user", "content": "Plan a web task as JSON only: ..."}]
    summary = [{"role": "system",
                "content": "Summarise the fetched pages for the task."}]
    assert sm.browser_task_for_messages(planning) == "planning"
    assert sm.browser_task_for_messages(summary) == "summarization"
    assert sm.browser_task_for_messages([]) == "summarization"


def test_writing_and_planning_use_main_override():
    sidecar = FakeSidecar()
    sm.save_config(sidecar, {
        "main": "prov:big", "flash": "prov:small",
        "overrides": {"planning": {"mode": "specific",
                                   "model": "prov:planner"}}})
    seen = {}
    sm.chat_for_task(sidecar, "writing", [],
                     chat_fn=lambda m, msgs: seen.update(w=m) or {})
    sm.chat_for_task(sidecar, "planning", [],
                     chat_fn=lambda m, msgs: seen.update(p=m) or {})
    assert seen == {"w": "prov:big", "p": "prov:planner"}


# -- engine RAM cap / live limits --------------------------------------

def test_ram_cap_refuses_oversized_load():
    eng = engine_mod.EngineManager(Path(tempfile.mkdtemp()))
    eng.apply_limits(ram_cap_gb=6)
    # llama3.1-8b needs ~6.6 GB estimated -> over a 6 GB cap.
    try:
        eng.load("llama3.1-8b", machine=OMEN)
        raise AssertionError("load should have been refused")
    except engine_mod.EngineError as exc:
        assert "RAM cap" in str(exc)
    # Raising the cap live (no restart) lets the same load through.
    eng.apply_limits(ram_cap_gb=16)
    assert eng.load("llama3.1-8b", machine=OMEN)["id"] == "llama3.1-8b"
    # Lowering it below the loaded model warns, does not kill it.
    result = eng.apply_limits(ram_cap_gb=5)
    assert result["ram_cap_warning"]
    assert eng.loaded is not None
    assert eng.status()["ram_cap_warning"] == result["ram_cap_warning"]
    catalog = {m["id"]: m for m in eng.catalog(machine=OMEN)}
    assert catalog["llama3.1-8b"]["over_ram_cap"] is True
    assert catalog["qwen3.5-4b"]["over_ram_cap"] is False


def test_apply_limits_zero_means_off_not_default():
    eng = engine_mod.EngineManager(Path(tempfile.mkdtemp()))
    eng.apply_limits(ram_cap_gb=0, idle_unload_minutes=0)
    assert eng.ram_cap_gb == 0
    assert eng.idle_unload_minutes == 0  # never unload
    eng.apply_limits(idle_unload_minutes=99999)
    assert eng.idle_unload_minutes == 1440


# -- marketplace ratings ------------------------------------------------

def test_user_rating_never_blends_into_sample():
    store = marketplace_mod.MarketplaceStore(Path(tempfile.mkdtemp()))
    before = {e["id"]: e for e in store.catalog()["entries"]}
    sample = before["sample:agent:research-scout"]
    assert sample["rating"] == 4.8 and sample["rating_count"] == 132
    assert sample["your_rating"] is None

    result = store.rate("sample:agent:research-scout", 1)
    assert result["your_rating"] == 1 and result["local_only"] is True

    after = {e["id"]: e for e in store.catalog()["entries"]}
    entry = after["sample:agent:research-scout"]
    # Sample numbers untouched; user rating separate.
    assert entry["rating"] == 4.8 and entry["rating_count"] == 132
    assert entry["sample_rating"] == 4.8
    assert entry["sample_rating_count"] == 132
    assert entry["rating_is_sample"] is True
    assert entry["your_rating"] == 1
    assert entry["your_rating_count"] == 1


# -- tool groups ---------------------------------------------------------

def test_tool_group_statuses_reflect_built_pages():
    sidecar = FakeSidecar()
    groups = {g["name"]: g for g in tools_mod.list_tool_groups(sidecar)}
    for name, page in (("Browser automation", "browseragent"),
                       ("Web search and scraping", "builtintools"),
                       ("Messaging", "library"),
                       ("Cron jobs", "routines"),
                       ("Skills", "skills")):
        assert groups[name]["status"] == "built", name
        assert groups[name]["page"] == page, name
        # Built-elsewhere is not a fake agent tool.
        assert groups[name]["available"] is False
        assert groups[name]["enabled"] is False
        assert "Not built yet" not in groups[name]["note"]
    assert groups["Devices"]["status"] == "planned"
    assert groups["File operations"]["status"] == "agent"
    # Enabled agent tools are still only the real TOOL_DEFS.
    assert tools_mod.enabled_tool_names(sidecar) == \
        set(tools_mod.TOOL_BY_NAME)
    for group in groups.values():
        for desc in group["descriptions"].values():
            if group["status"] == "built":
                assert not desc.startswith("Planned:"), desc
