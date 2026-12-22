"""Service model routing: roles, advanced overrides, vision-only
acceptance filter, recommendation, acceptance verification."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import service_models as sm  # noqa: E402


class FakeSidecar:
    def __init__(self):
        self.settings = {}

    def get_settings(self):
        return dict(self.settings)

    def put_settings(self, patch):
        self.settings.update(patch)
        return dict(self.settings)


CATALOG = [
    {"value": "prov_a:deepseek-v4-flash", "label": "deepseek-v4-flash"},
    {"value": "prov_a:gpt-5.6-luna", "label": "gpt-5.6-luna"},
    {"value": "prov_b:gemini-3.8-flash", "label": "gemini-3.8-flash"},
    {"value": "prov_b:text-embedding-3-small",
     "label": "text-embedding-3-small"},
    {"value": "prov_c:llama3.1:8b", "label": "llama3.1:8b"},
    {"value": "prov_c:llava:7b", "label": "llava:7b"},
    {"value": "hub-quality", "label": "hub-quality"},
]


def test_defaults_route_main_and_flash():
    config = sm.default_config()
    assert sm.resolve_task(config, "writing")["model"] == "hub-quality"
    assert sm.resolve_task(config, "reasoning")["role"] == "main"
    assert sm.resolve_task(config, "naming")["model"] == "hub-fast"
    assert sm.resolve_task(config, "memory_extraction")["role"] == "flash"
    assert sm.resolve_task(config, "classification")["enabled"]


def test_advanced_overrides():
    config = sm.clean_config({
        "main": "prov_a:gpt-5.6-luna",
        "flash": "prov_a:deepseek-v4-flash",
        "overrides": {
            "writing": {"mode": "follow-flash"},
            "translation": {"mode": "off"},
            "coding": {"mode": "specific",
                       "model": "prov_c:llama3.1:8b"},
            "bogus_task": {"mode": "off"},
            "naming": {"mode": "nonsense"},
        },
    })
    assert sm.resolve_task(config, "writing")["model"] == \
        "prov_a:deepseek-v4-flash"
    off = sm.resolve_task(config, "translation")
    assert off["enabled"] is False and off["model"] == ""
    specific = sm.resolve_task(config, "coding")
    assert specific["model"] == "prov_c:llama3.1:8b"
    assert specific["source"] == "override:specific"
    assert "bogus_task" not in config["overrides"]
    assert "naming" not in config["overrides"]
    # Untouched tasks still follow their role.
    assert sm.resolve_task(config, "summarization")["model"] == \
        "prov_a:deepseek-v4-flash"


def test_vision_only_acceptance_filter():
    values = [e["value"] for e in sm.filter_for_role(CATALOG, "acceptance")]
    assert "prov_b:gemini-3.8-flash" in values
    assert "prov_c:llava:7b" in values
    assert "prov_a:gpt-5.6-luna" in values  # gpt-5 family is vision
    assert "prov_a:deepseek-v4-flash" not in values
    assert "prov_c:llama3.1:8b" not in values
    assert "prov_b:text-embedding-3-small" not in values
    assert sm.is_vision_model("prov_x:whisper-large") is False
    assert sm.is_vision_model("") is False


def test_embedding_filter_and_main_excludes_embeddings():
    emb = [e["value"] for e in sm.filter_for_role(CATALOG, "embedding")]
    assert emb == ["prov_b:text-embedding-3-small"]
    main = [e["value"] for e in sm.filter_for_role(CATALOG, "main")]
    assert "prov_b:text-embedding-3-small" not in main
    assert "hub-quality" in main


def test_recommendations():
    assert sm.recommend(CATALOG, "embedding") == \
        "prov_b:text-embedding-3-small"
    assert sm.recommend(CATALOG, "acceptance") == \
        "prov_b:gemini-3.8-flash"
    assert sm.recommend([], "main") == ""


def test_save_and_chat_for_task():
    sidecar = FakeSidecar()
    sm.save_config(sidecar, {
        "flash": "prov_a:deepseek-v4-flash",
        "overrides": {"classification": {"mode": "off"}},
    })
    seen = {}

    def fake_chat(model, messages):
        seen["model"] = model
        return {"text": "ok"}

    result = sm.chat_for_task(sidecar, "naming", [], chat_fn=fake_chat)
    assert result == {"text": "ok"}
    assert seen["model"] == "prov_a:deepseek-v4-flash"
    # Off task -> None, caller uses its offline fallback.
    assert sm.chat_for_task(sidecar, "classification", [],
                            chat_fn=fake_chat) is None


def test_verify_acceptance_with_screenshot():
    sidecar = FakeSidecar()
    sm.save_config(sidecar, {"acceptance": "prov_b:gemini-3.8-flash"})
    captured = {}

    def fake_chat(model, messages):
        captured["model"] = model
        captured["content"] = messages[0]["content"]
        return {"text": '{"verdict": "pass", "reasons": ["screen ok"]}'}

    verdict = sm.verify_acceptance(
        sidecar, "Ship it", evidence="tests green",
        screenshot_data_url="data:image/png;base64,AAAA",
        chat_fn=fake_chat)
    assert verdict["verdict"] == "pass"
    assert verdict["screenshot_checked"] is True
    assert captured["model"] == "prov_b:gemini-3.8-flash"
    assert any(part.get("type") == "image_url"
               for part in captured["content"])


def test_verify_acceptance_off_and_unreadable():
    sidecar = FakeSidecar()
    sm.save_config(sidecar, {"acceptance": ""})
    assert sm.verify_acceptance(sidecar, "x")["verdict"] == "skipped"
    sm.save_config(sidecar, {"acceptance": "hub-quality"})
    verdict = sm.verify_acceptance(
        sidecar, "x", chat_fn=lambda m, msgs: {"text": "maybe?"})
    assert verdict["verdict"] == "uncertain"


def test_advanced_summary_and_cost_note():
    config = sm.clean_config({"overrides": {
        "writing": {"mode": "off"},
        "coding": {"mode": "specific", "model": "prov_c:llava:7b"},
    }})
    summary = sm.advanced_summary(config, "main")
    assert "5 tasks" in summary and "1 off" in summary
    assert "local" in sm.cost_note("prov_c:llava:7b", "ollama").lower()
    assert "estimate" in sm.cost_note("prov_a:gpt-5.6-luna").lower()
