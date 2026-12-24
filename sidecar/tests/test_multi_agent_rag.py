"""Multi-Agent RAG: cost gate, specialists, aggregation, grounded
answers, persistence, routes, tool + catalog wiring."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from multi_agent_rag import (  # noqa: E402
    MultiAgentRagError, MultiAgentRagStore, multi_agent_rag_routes)


def fake_sources():
    return {
        "memory": lambda q, ctx: [{
            "title": "CCTV storage note",
            "snippet": "The CCTV quotation needs 30 days of "
                       "recording storage for 373 cameras.",
            "ref": "memory:1", "score": 0.9}],
        "files": lambda q, ctx: [{
            "title": "CCTV quotation",
            "snippet": "Option A gives 30 days recording; "
                       "Option B gives 120 days recording.",
            "ref": "files/cctv.xlsx", "score": 0.95},
            {  # exact duplicate of memory item -> deduped
            "title": "CCTV storage note",
            "snippet": "The CCTV quotation needs 30 days of "
                       "recording storage for 373 cameras.",
            "ref": "files/dup.txt", "score": 0.8}],
        "planner": lambda q, ctx: [{
            "title": "Clients",
            "snippet": "Follow up the CCTV client this week.",
            "ref": "planner:1", "score": 0.6}],
        "design": lambda q, ctx: [{
            "title": "Dashboard widget pattern",
            "snippet": "Show storage days beside the price.",
            "ref": "design:1", "score": 0.7}],
    }


class RagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MultiAgentRagStore(
            Path(self.tmp.name), source_fns=fake_sources())

    def tearDown(self):
        self.tmp.cleanup()

    def test_gate_single_for_simple_multi_for_complex(self):
        simple = self.store.plan("What is the CCTV storage?")
        self.assertEqual(simple["mode_effective"], "single")
        self.assertEqual(len(simple["subtasks"]), 1)
        self.assertEqual(
            simple["estimates"]["token_multiplier_vs_single"], 1.0)
        complex_plan = self.store.plan(
            "Compare the CCTV storage options across our files, "
            "memory and Planner, explain the trade-off and "
            "recommend the best way forward for the client?")
        self.assertEqual(complex_plan["mode_effective"], "multi")
        self.assertGreaterEqual(len(complex_plan["subtasks"]), 3)
        self.assertGreater(
            complex_plan["estimates"]
            ["token_multiplier_vs_single"], 1.0)
        forced = self.store.plan("What is the CCTV storage?",
                                 mode="multi")
        self.assertEqual(forced["mode_effective"], "multi")
        with self.assertRaises(MultiAgentRagError):
            self.store.plan("hi", mode="turbo")

    def test_parallel_specialists_dedupe_rerank_coverage(self):
        run = self.store.ask(
            "Compare CCTV storage across files and memory and "
            "explain the trade-off in detail for the client?",
            mode="multi")
        self.assertEqual(run["mode_effective"], "multi")
        self.assertTrue(all(
            s["status"] in ("done", "empty", "error")
            for s in run["subtasks"]))
        self.assertGreater(run["check"]["evidence_found"],
                           run["check"]["after_dedupe"])
        citations = [e["citation"] for e in run["evidence"]]
        self.assertEqual(citations,
                         list(range(1, len(citations) + 1)))
        self.assertIn("sub-task", run["check"]["coverage"])
        # No model configured -> labelled extractive summary.
        self.assertEqual(run["answer_type"], "extractive")
        self.assertIn("[1]", run["answer"])

    def test_grounded_model_answer_and_bad_citation_fallback(self):
        good = MultiAgentRagStore(
            Path(self.tmp.name) / "good",
            source_fns=fake_sources(),
            chat_fn=lambda messages: {
                "text": "Option A records 30 days [1].",
                "model": "hub-fast", "tokens": 42})
        run = good.ask("CCTV storage days?", mode="single")
        self.assertEqual(run["answer_type"], "model-grounded")
        self.assertIn("[1]", run["answer"])
        bad = MultiAgentRagStore(
            Path(self.tmp.name) / "bad",
            source_fns=fake_sources(),
            chat_fn=lambda messages: {
                "text": "Invented fact [99]."})
        run2 = bad.ask("CCTV storage days?", mode="single")
        self.assertEqual(run2["answer_type"], "extractive")
        self.assertNotIn("[99]", run2["answer"])

    def test_no_evidence_is_honest(self):
        empty = MultiAgentRagStore(
            Path(self.tmp.name) / "empty",
            source_fns={"memory": lambda q, ctx: []})
        run = empty.ask("Anything about zebras?", mode="single",
                        sources=["memory"])
        self.assertEqual(run["answer_type"], "none")
        self.assertEqual(run["evidence"], [])
        self.assertIn("No evidence", run["answer"])

    def test_conflict_flagged(self):
        store = MultiAgentRagStore(
            Path(self.tmp.name) / "conflict",
            source_fns={
                "memory": lambda q, ctx: [{
                    "title": "Storage days policy",
                    "snippet": "Storage days policy is 30 days.",
                    "score": 0.9}],
                "files": lambda q, ctx: [{
                    "title": "Storage days policy",
                    "snippet": "Storage days policy is 120 days.",
                    "score": 0.9}]})
        run = store.ask("Compare storage days policy in detail "
                        "and explain?", mode="multi",
                        sources=["memory", "files"])
        self.assertTrue(run["check"]["conflicts"])

    def test_persistence_history_delete_and_secret_refusal(self):
        run = self.store.ask("CCTV storage?", mode="single",
                             session_id="s1")
        history = self.store.history()
        self.assertEqual(history[0]["id"], run["id"])
        self.assertEqual(self.store.get_run(run["id"])["query"],
                         "CCTV storage?")
        plan = self.store.plan("Follow-up question?",
                               session_id="s1")
        self.assertIn("CCTV storage?",
                      plan["context"]["recent_runs"])
        self.store.delete_run(run["id"])
        self.assertEqual(self.store.history(), [])
        with self.assertRaises(MultiAgentRagError):
            self.store.ask("use api_key = <redacted>")

    def test_web_unavailable_and_url_fetch_via_injected_fetcher(self):
        status = {s["id"]: s
                  for s in self.store.sources_status()}
        self.assertFalse(status["web"]["available"])
        self.assertIn("No web-search provider",
                      status["web"]["detail"])
        self.assertFalse(status["cloud"]["available"])
        store = MultiAgentRagStore(
            Path(self.tmp.name) / "web",
            source_fns={"memory": lambda q, ctx: []},
            fetcher=lambda url: {
                "ok": True, "title": "Example",
                "text": "CCTV storage guidance for 30 days.",
                "url": url})
        run = store.ask(
            "Compare CCTV storage guidance in detail and "
            "explain the trade-off?",
            mode="multi", sources=["memory", "web"],
            urls=["https://example.com/cctv"], approved=True)
        web_evidence = [e for e in run["evidence"]
                        if e["source"] == "web"]
        self.assertTrue(web_evidence)
        self.assertEqual(web_evidence[0]["ref"],
                         "https://example.com/cctv")

    def test_routes(self):
        code, payload = multi_agent_rag_routes(
            self.store, "GET", "/multi-agent-rag/overview", {}, {})
        self.assertEqual(code, 200)
        self.assertTrue(payload["mcp_tools"])
        code, payload = multi_agent_rag_routes(
            self.store, "POST", "/multi-agent-rag/ask", {},
            {"query": "CCTV storage?", "mode": "single"})
        self.assertEqual(code, 200)
        self.assertTrue(payload["run"]["evidence"])
        code, _ = multi_agent_rag_routes(
            self.store, "GET", "/multi-agent-rag/nope", {}, {})
        self.assertEqual(code, 404)

    def test_tool_registration_approval_and_catalog(self):
        from builtin_tools import TOOLS, TOOL_BY_ID, \
            BuiltinToolsStore
        self.assertEqual(len(TOOLS), 19)
        self.assertIn("multi-agent-rag", TOOL_BY_ID)

        class FakeSidecar:
            def __init__(self, rag):
                self._rag = rag

            def multi_agent_rag_store(self):
                return self._rag

        tools = BuiltinToolsStore(
            Path(self.tmp.name) / "tools",
            sidecar=FakeSidecar(self.store))
        overview = tools.call("agent1", "multi-agent-rag",
                              "overview", {})
        self.assertIn("sources", overview["result"])
        pending = tools.call("agent1", "multi-agent-rag", "ask",
                             {"query": "CCTV storage?"})
        self.assertEqual(pending["status"], "needs_approval")
        decided = tools.decide_approval(
            pending["approval_id"], "approve")
        self.assertIn("run", decided["call"]["result"])
        mcp_names = {t["name"] for t in tools.mcp_tools("agent1")}
        self.assertIn("builtin_multi_agent_rag_ask", mcp_names)

        from agents_catalog import RAG_AGENT_NAMES, \
            verified_agents
        agents = verified_agents()
        self.assertEqual(len(agents), 117)
        rag_agents = [a for a in agents if a["multi_agent_rag"]]
        self.assertEqual(len(rag_agents), len(RAG_AGENT_NAMES))
        self.assertGreaterEqual(len(rag_agents), 30)
        for agent in agents:
            for tool_id in agent["tools"]:
                self.assertIn(tool_id, TOOL_BY_ID)
        for agent in rag_agents:
            self.assertIn("multi-agent-rag", agent["tools"])
            self.assertIn("multi-agent-rag", agent["skills"])


if __name__ == "__main__":
    unittest.main()
