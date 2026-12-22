"""Coding guidelines tests — registry checksum, instructions
generator append/preserve/approval, diff warning logic, and
default-on injection into the Coding Agent pipeline."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from coding_guidelines import (
    GuidelinesError, apply_instructions, check_diff,
    detect_project, preview_instructions, public_preview,
)

SKILLS_REPO = Path(__file__).resolve().parents[3] / \
    "localbotz-skills"


class RegistryTest(unittest.TestCase):
    def test_registry_checksum_matches_skill_file(self):
        if not SKILLS_REPO.is_dir():
            self.skipTest("localbotz-skills repo not present")
        registry = json.loads(
            (SKILLS_REPO / "registry.json").read_text(
                encoding="utf-8"))
        entry = next(s for s in registry["skills"]
                     if s["name"] == "coding-guidelines")
        skill = SKILLS_REPO / entry["path"]
        digest = hashlib.sha256(skill.read_bytes()).hexdigest()
        self.assertEqual(entry["checksum"], f"sha256:{digest}")
        text = skill.read_text(encoding="utf-8")
        for principle in ("Think Before Coding",
                          "Simplicity First", "Surgical Changes",
                          "Goal-Driven Execution",
                          "Tradeoff"):
            self.assertIn(principle, text)
        self.assertIn("Karpathy", text)  # MIT source credited
        self.assertIn("MIT", text)


class GeneratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "package.json").write_text(json.dumps({
            "name": "demo",
            "scripts": {"test": "vitest", "build": "vite build"}}))
        (self.tmp / "src").mkdir()

    def test_detect_project(self):
        detected = detect_project(self.tmp)
        self.assertIn("JavaScript/TypeScript",
                      detected["languages"])
        self.assertEqual(detected["test_command"], "npm test")
        self.assertEqual(detected["build_command"],
                         "npm run build")

    def test_preview_create_and_apply_needs_approval(self):
        preview = public_preview(preview_instructions(self.tmp))
        paths = {f["path"]: f for f in preview["files"]}
        self.assertEqual(paths["AGENTS.md"]["action"], "create")
        self.assertIn(".cursor/rules/coding-guidelines.mdc",
                      paths)
        self.assertIn("Coding guidelines",
                      paths["AGENTS.md"]["diff"])
        self.assertIn("npm test", paths["AGENTS.md"]["diff"])
        with self.assertRaises(GuidelinesError):
            apply_instructions(self.tmp, approved=False)
        self.assertFalse((self.tmp / "AGENTS.md").exists())
        hashes = {f["path"]: f["current_hash"]
                  for f in preview["files"]}
        result = apply_instructions(self.tmp, approved=True,
                                    expected_hashes=hashes)
        self.assertEqual(len(result["written"]), 3)
        self.assertIn("Think before coding",
                      (self.tmp / "AGENTS.md").read_text())

    def test_append_preserves_existing_content(self):
        original = "# My rules\n\nAlways use tabs.\n"
        (self.tmp / "AGENTS.md").write_text(original)
        preview = public_preview(preview_instructions(
            self.tmp, ["agents"]))
        self.assertEqual(preview["files"][0]["action"], "append")
        apply_instructions(self.tmp, ["agents"], approved=True)
        merged = (self.tmp / "AGENTS.md").read_text()
        self.assertTrue(merged.startswith(original))
        self.assertIn("Coding guidelines", merged)
        # regenerating refreshes only the marked section
        preview2 = public_preview(preview_instructions(
            self.tmp, ["agents"]))
        self.assertEqual(preview2["files"][0]["action"],
                         "refresh-section")
        apply_instructions(self.tmp, ["agents"], approved=True)
        merged2 = (self.tmp / "AGENTS.md").read_text()
        self.assertEqual(merged2.count("localbotz:coding-"
                                       "guidelines:start"), 1)
        self.assertTrue(merged2.startswith(original))

    def test_hash_mismatch_blocks_overwrite(self):
        (self.tmp / "CLAUDE.md").write_text("version one\n")
        preview = public_preview(preview_instructions(
            self.tmp, ["claude"]))
        (self.tmp / "CLAUDE.md").write_text("changed meanwhile\n")
        with self.assertRaises(GuidelinesError):
            apply_instructions(
                self.tmp, ["claude"], approved=True,
                expected_hashes={
                    "CLAUDE.md":
                    preview["files"][0]["current_hash"]})
        self.assertEqual((self.tmp / "CLAUDE.md").read_text(),
                         "changed meanwhile\n")


class DiffCheckTest(unittest.TestCase):
    def test_unrelated_large_and_dead_code_warnings(self):
        changes = [{"path": "src/login.py", "additions": 5,
                    "deletions": 2},
                   {"path": "src/billing.py", "additions": 3,
                    "deletions": 1}]
        warnings = check_diff(
            changes, task="fix login bug",
            context_paths=["src/login.py"])
        kinds = [w["kind"] for w in warnings]
        self.assertIn("unrelated_file", kinds)

        big = [{"path": f"src/f{i}.py", "additions": 100,
                "deletions": 0} for i in range(10)]
        kinds = [w["kind"] for w in check_diff(big, task="x")]
        self.assertIn("large_diff", kinds)

        dead = [{"path": "src/old.py", "additions": 0,
                 "deletions": 120}]
        kinds = [w["kind"] for w in check_diff(
            dead, task="fix login bug")]
        self.assertIn("dead_code_removal", kinds)
        # requested cleanup: no dead-code warning
        kinds = [w["kind"] for w in check_diff(
            dead, task="remove dead code cleanup")]
        self.assertNotIn("dead_code_removal", kinds)
        # small focused diff: no warnings
        self.assertEqual(check_diff(
            [{"path": "src/login.py", "additions": 4,
              "deletions": 1}], task="fix login",
            context_paths=["src/login.py"]), [])


class InjectionTest(unittest.TestCase):
    def test_coding_agent_default_on_and_toggle(self):
        from coding import CodingStore
        project = Path(tempfile.mkdtemp())
        (project / "app.py").write_text("print('hi')\n")
        prompts = []

        def chat(model, messages):
            prompts.append(messages[0]["content"])
            if "Implementer" in messages[0]["content"]:
                return {"text": json.dumps({
                    "summary": "tweak",
                    "files": [{"path": "app.py",
                               "content": "print('hello')\n"}]}),
                    "tokens": 1, "cost_usd": None,
                    "provider": "mock", "model": model}
            return {"text": "ok", "tokens": 1, "cost_usd": None,
                    "provider": "mock", "model": model}

        store = CodingStore(tempfile.mkdtemp(), chat_fn=chat)
        self.assertTrue(store.guidelines_enabled())
        turn = store.run_task(str(project), "change greeting")
        self.assertTrue(turn["coding_guidelines"])
        self.assertTrue(any("Coding guidelines" in p
                            for p in prompts))
        self.assertIn("diff_warnings", turn)
        store.set_guidelines(False)
        prompts.clear()
        turn2 = store.run_task(str(project), "change greeting")
        self.assertFalse(turn2["coding_guidelines"])
        self.assertFalse(any("Coding guidelines" in p
                             for p in prompts))


if __name__ == "__main__":
    unittest.main()
