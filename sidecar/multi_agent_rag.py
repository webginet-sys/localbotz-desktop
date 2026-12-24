"""Multi-Agent RAG / Research for LocalBotz (Webginet Team).

One question, many specialists -- with a cost gate. Simple,
single-source questions stay on a cheap single-retriever + reranker
path; complex multi-source questions are planned by an aggregator,
split across parallel specialist agents (memory, local files,
planner, design memory, web pages the user supplies, configured
cloud connectors), then merged, checked and answered only from the
gathered evidence with citations.

Honesty rules: no web-search provider exists in LocalBotz today, so
the web source reads user-supplied URLs through the Browser Agent's
permission and SSRF gates and says so. Cloud sources only run
through genuinely connected, implemented connectors; everything
else is labelled unavailable / setup-needed. No evidence means no
answer is invented, and sources are never fabricated.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path


class MultiAgentRagError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _clean(value, cap=4000) -> str:
    return str(value or "").strip()[:cap]


def _tokens(text) -> set:
    return {t for t in re.findall(r"[a-z0-9][a-z0-9\-]{2,}",
                                  str(text or "").lower())
            if t not in _STOP}


_STOP = {
    "the", "and", "for", "with", "what", "how", "why", "when",
    "where", "which", "who", "are", "is", "was", "were", "does",
    "did", "can", "could", "should", "would", "about", "from",
    "into", "that", "this", "there", "their", "them", "then",
    "than", "our", "your", "you", "please", "tell", "give",
    "show", "find", "list", "all", "any", "per", "via",
}


def detect_secret(text):
    try:
        from agent_memory import detect_secret as _detect
    except Exception:
        try:
            from .agent_memory import detect_secret as _detect
        except Exception:
            return None
    return _detect(str(text or ""))


# source id -> (display name, specialist agent, MCP tool name)
SOURCES = {
    "memory": ("Agent Memory", "Memory Specialist",
               "builtin_multi_agent_rag_search"),
    "files": ("Local files & documents", "Files Specialist",
              "builtin_multi_agent_rag_search"),
    "planner": ("Planner pages & databases", "Planner Specialist",
                "builtin_multi_agent_rag_search"),
    "design": ("Design memory", "Design Specialist",
               "builtin_multi_agent_rag_search"),
    "web": ("Web pages (URLs you supply)", "Web Specialist",
            "builtin_multi_agent_rag_search"),
    "cloud": ("Cloud connectors", "Cloud Specialist",
              "builtin_multi_agent_rag_search"),
}
LOCAL_SOURCES = ["memory", "files", "planner", "design"]
_SOURCE_TRUST = {"memory": 0.9, "files": 0.95, "planner": 0.9,
                 "design": 0.85, "web": 0.7, "cloud": 0.8}

_COMPLEX_MARKERS = (
    "compare", "comparison", "versus", " vs ", "difference",
    "trade-off", "tradeoff", "pros and cons", "why", "how does",
    "how do", "explain", "analyse", "analyze", "research",
    "across", "multiple", "all sources", "everything",
    "strategy", "recommend", "best way", "should we",
    "advantages", "disadvantages", "impact", "history",
)


def _excerpt(text, query, cap=700) -> str:
    text = re.sub(r"\s+", " ", _clean(text, 20000)).strip()
    if len(text) <= cap:
        return text
    toks = _tokens(query)
    lower = text.lower()
    best, best_hits = 0, -1
    for start in range(0, len(text) - cap, 200):
        window = lower[start:start + cap]
        hits = sum(1 for t in toks if t in window)
        if hits > best_hits:
            best, best_hits = start, hits
    return text[best:best + cap].strip()


class MultiAgentRagStore:
    """Aggregator + specialists + evidence store (SQLite runs)."""

    def __init__(self, data_dir, sidecar=None, source_fns=None,
                 chat_fn=None, fetcher=None):
        self.sidecar = sidecar
        self.source_fns = dict(source_fns or {})
        self.chat_fn = chat_fn
        self.fetcher = fetcher
        self.dir = Path(data_dir) / "multi-agent-rag"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.dir / "rag.db"),
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
              id TEXT PRIMARY KEY, session_id TEXT, query TEXT,
              mode_requested TEXT, mode_effective TEXT, status TEXT,
              data TEXT, created TEXT);
        """)
        self.db.commit()

    # ------------------------------------------------------ sources
    def _sidecar_store(self, accessor):
        if self.sidecar is None:
            return None
        fn = getattr(self.sidecar, accessor, None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception:
            return None

    def _cloud_connectors(self):
        catalog = self._sidecar_store("connectors_catalog_store")
        if catalog is None:
            return []
        try:
            views = catalog.list_catalog()
        except Exception:
            return []
        return [v for v in views
                if v.get("connected")
                and v.get("adapter_status") == "implemented"]

    def sources_status(self, urls=None) -> list:
        urls = [u for u in (urls or []) if _clean(u)]
        out = []
        accessors = {"memory": "agent_memory",
                      "files": "file_library",
                      "planner": "planner_store",
                      "design": "design_intelligence_store"}
        for source, (name, specialist, mcp_tool) in SOURCES.items():
            if source in self.source_fns:
                available, status, detail = True, "ready", \
                    "Source connected."
            elif source in accessors:
                available = self.sidecar is not None
                status = "ready" if available else "unavailable"
                detail = ("Local source, searched on this device."
                          if available else
                          "Local source is not attached.")
            elif source == "web":
                if urls:
                    available, status = True, "url-sources"
                    detail = (f"{len(urls)} URL(s) supplied; pages "
                              "are fetched through Browser Agent "
                              "permissions. LocalBotz has no "
                              "web-search provider yet.")
                else:
                    available, status = False, "unavailable"
                    detail = ("No web-search provider is "
                              "configured. Add page URLs to use "
                              "the Web Specialist.")
            else:  # cloud
                connected = self._cloud_connectors()
                if connected:
                    available, status = True, "ready"
                    detail = ("Connected: " + ", ".join(
                        str(c.get("name") or c.get("id"))
                        for c in connected[:5]))
                else:
                    available, status = False, "setup-needed"
                    detail = ("No implemented cloud connector is "
                              "connected (AWS/Azure and similar "
                              "are not configured). Connect one "
                              "in Connectors first; results are "
                              "never faked.")
            out.append({"id": source, "name": name,
                        "specialist": specialist,
                        "mcp_tool": mcp_tool,
                        "available": available, "status": status,
                        "detail": detail})
        return out

    def mcp_tools(self) -> list:
        return [
            {"name": "builtin_multi_agent_rag_overview",
             "description": "Multi-Agent RAG: sources and status"},
            {"name": "builtin_multi_agent_rag_plan",
             "description": "Multi-Agent RAG: cost gate + plan"},
            {"name": "builtin_multi_agent_rag_search",
             "description": "Multi-Agent RAG: evidence search "
                            "across memory/files/planner/design/"
                            "web/cloud sources"},
            {"name": "builtin_multi_agent_rag_ask",
             "description": "Multi-Agent RAG: grounded answer "
                            "with citations"},
            {"name": "builtin_multi_agent_rag_history",
             "description": "Multi-Agent RAG: past runs"},
        ]

    def overview(self) -> dict:
        with self._lock:
            runs = self.db.execute(
                "SELECT COUNT(*) c FROM runs").fetchone()["c"]
        return {
            "sources": self.sources_status(),
            "runs": runs,
            "mcp_tools": self.mcp_tools(),
            "gate": ("Simple single-source questions use one "
                     "retriever + reranker. Multi-agent runs only "
                     "when the question is complex or spans "
                     "sources, because specialists cost many "
                     "times more tokens."),
            "steps": ["Query", "Aggregator (memory + planning)",
                      "Specialist agents", "MCP sources",
                      "Merge & check", "Answer + sources"],
        }

    # ------------------------------------------------------ planning
    def classify(self, query, sources=None, urls=None) -> dict:
        q = _clean(query, 2000)
        lower = f" {q.lower()} "
        selected = [s for s in (sources or LOCAL_SOURCES)
                    if s in SOURCES]
        reasons, score = [], 0
        if len(q) > 160:
            score += 2
            reasons.append("long, detailed question")
        elif len(q) > 80:
            score += 1
            reasons.append("detailed question")
        markers = [m.strip() for m in _COMPLEX_MARKERS
                   if m in lower]
        if markers:
            score += min(3, len(markers))
            reasons.append("complexity markers: "
                           + ", ".join(markers[:4]))
        if q.count("?") > 1 or " and " in lower and len(q) > 90:
            score += 1
            reasons.append("more than one thing asked")
        external = [s for s in selected
                    if s in ("web", "cloud")]
        if urls:
            score += 2
            reasons.append(f"{len(urls)} web source(s) supplied")
        if external and len(selected) > 1:
            score += 1
            reasons.append("spans local and external sources")
        if len(selected) >= 4 and score >= 2:
            score += 1
            reasons.append("many sources selected")
        complex_q = score >= 3
        return {"score": score, "complex": complex_q,
                "reasons": reasons or ["short, single-topic "
                                        "question"],
                "selected_sources": selected}

    def plan(self, query, mode="auto", sources=None, urls=None,
             session_context="", session_id="") -> dict:
        q = _clean(query, 2000)
        if not q:
            raise MultiAgentRagError("Ask a question first.")
        secret = detect_secret(q) or detect_secret(session_context)
        if secret:
            raise MultiAgentRagError(
                f"That looks like it contains {secret}. "
                "Multi-Agent RAG never stores secrets.")
        mode = _clean(mode, 20).lower() or "auto"
        if mode not in ("auto", "single", "multi"):
            raise MultiAgentRagError(
                "Mode must be auto, single or multi.")
        urls = [_clean(u, 500) for u in (urls or []) if _clean(u)]
        urls += re.findall(r"https?://[^\s)>\]]+", q)
        urls = list(dict.fromkeys(urls))[:8]
        selected = [s for s in (sources or LOCAL_SOURCES)
                    if s in SOURCES]
        if urls and "web" not in selected:
            selected.append("web")
        status = {s["id"]: s
                  for s in self.sources_status(urls)}
        usable = [s for s in selected if status[s]["available"]]
        gate = self.classify(q, selected, urls)
        if mode == "single":
            effective, why = "single", "You chose single-retriever."
        elif mode == "multi":
            effective, why = "multi", "You chose multi-agent."
        elif gate["complex"] and len(usable) > 1:
            effective = "multi"
            why = ("Complex / multi-source question ("
                   + "; ".join(gate["reasons"]) + ").")
        else:
            effective = "single"
            why = ("Simple question (" + "; ".join(gate["reasons"])
                   + "); one retriever + reranker is cheaper and "
                     "answers most such queries.")
        subtasks = []
        if effective == "single":
            subtasks.append({
                "id": "sub_1", "source": "combined",
                "sources": [s for s in usable
                            if s in LOCAL_SOURCES] or usable,
                "specialist": "Single Retriever",
                "title": "Retrieve from local sources, then rerank",
                "query": q, "status": "pending", "attempts": 0})
        else:
            for i, source in enumerate(usable, 1):
                name, specialist, _ = SOURCES[source]
                sub_q = q
                if source == "design":
                    sub_q = q + " design pattern layout component"
                subtasks.append({
                    "id": f"sub_{i}", "source": source,
                    "sources": [source], "specialist": specialist,
                    "title": f"Search {name}",
                    "query": sub_q, "status": "pending",
                    "attempts": 0})
            if not subtasks:
                subtasks.append({
                    "id": "sub_1", "source": "combined",
                    "sources": [], "specialist": "Single Retriever",
                    "title": "No source is available",
                    "query": q, "status": "pending", "attempts": 0})
        specialists = max(1, len(subtasks))
        est_tokens = 900 + len(q) * 2
        multiplier = 1.0 if effective == "single" else round(
            2.5 + specialists * 1.8, 1)
        return {
            "query": q, "mode_requested": mode,
            "mode_effective": effective,
            "gate": {**gate, "decision": effective, "reason": why},
            "sources": [status[s] for s in selected],
            "usable_sources": usable, "urls": urls,
            "subtasks": subtasks,
            "context": {
                "session": _clean(session_context, 1000),
                "recent_runs": self._recent_context(session_id),
                "long_term": "Agent Memory is searched by the "
                             "Memory Specialist / retriever."},
            "estimates": {
                "estimated_tokens": int(est_tokens * multiplier),
                "token_multiplier_vs_single": multiplier,
                "estimated_latency_ms": 1500 if effective
                == "single" else 2500 + specialists * 1200,
                "basis": "estimate only; multi-agent research "
                         "typically costs many times more tokens "
                         "than a single retriever"},
        }

    def _recent_context(self, session_id):
        if not session_id:
            return []
        with self._lock:
            rows = self.db.execute(
                "SELECT query FROM runs WHERE session_id=? "
                "ORDER BY created DESC LIMIT 3",
                (_clean(session_id, 80),)).fetchall()
        return [r["query"] for r in rows]

    # -------------------------------------------------- source adapters
    def _evidence(self, source, specialist, title, snippet,
                  ref="", score=0.5):
        return {"source": source, "specialist": specialist,
                "title": _clean(title, 300) or SOURCES[source][0],
                "snippet": _excerpt(snippet, "", 900),
                "ref": _clean(ref, 500),
                "score": max(0.0, min(1.0, float(score or 0))),
                "retrieved_at": _now()}

    def _search_memory(self, query, ctx):
        store = self._sidecar_store("agent_memory")
        if store is None:
            raise MultiAgentRagError("Agent Memory is not attached.")
        out = store.search(query, limit=8)
        return [self._evidence(
            "memory", "Memory Specialist", r.get("title"),
            r.get("content"), f"memory:{r.get('id', '')}",
            r.get("score") or 0.5)
            for r in out.get("results", [])]

    def _search_files(self, query, ctx):
        library = self._sidecar_store("file_library")
        if library is None:
            raise MultiAgentRagError("File Library is not attached.")
        toks = _tokens(query)
        items = library.list_items(kind="document").get("items", [])
        scored = []
        for item in items[:80]:
            meta = " ".join(str(item.get(k) or "") for k in
                            ("title", "description", "filename",
                             "source"))
            hits = sum(1 for t in toks if t in meta.lower())
            content = ""
            if item.get("previewable"):
                try:
                    content = library.preview_item(
                        item["id"]).get("content") or ""
                except Exception:
                    content = ""
            body_hits = sum(1 for t in toks
                            if t in content.lower())
            if hits or body_hits:
                scored.append((hits * 2 + body_hits, item, content))
        scored.sort(key=lambda x: -x[0])
        return [self._evidence(
            "files", "Files Specialist", item.get("title"),
            _excerpt(content or item.get("description") or meta,
                     query),
            item.get("path") or f"file:{item.get('id', '')}",
            min(1.0, 0.35 + score / 12.0))
            for score, item, content in scored[:8]
            for meta in [" ".join(str(item.get(k) or "") for k in
                                  ("title", "description",
                                   "filename"))]]

    def _planner_text(self, node, out, depth=0):
        if depth > 6 or len(out) > 60:
            return
        if isinstance(node, dict):
            for key in ("text", "title", "content"):
                if isinstance(node.get(key), str) and node[key]:
                    out.append(node[key])
            for value in node.values():
                self._planner_text(value, out, depth + 1)
        elif isinstance(node, list):
            for value in node:
                self._planner_text(value, out, depth + 1)

    def _search_planner(self, query, ctx):
        planner = self._sidecar_store("planner_store")
        if planner is None:
            raise MultiAgentRagError("Planner is not attached.")
        pages, seen = [], set()
        for term in [query] + sorted(_tokens(query))[:5]:
            try:
                for page in planner.search(term) or []:
                    if page.get("id") not in seen:
                        seen.add(page.get("id"))
                        pages.append(page)
            except Exception:
                continue
        out = []
        for page in pages[:8]:
            text = []
            try:
                full = planner.get(page["id"])
                self._planner_text(full.get("data") or full, text)
            except Exception:
                pass
            out.append(self._evidence(
                "planner", "Planner Specialist", page.get("title"),
                _excerpt(" ".join(text) or page.get("title"),
                         query),
                f"planner:{page.get('id', '')}", 0.65))
        return out

    def _search_design(self, query, ctx):
        design = self._sidecar_store("design_intelligence_store")
        if design is None:
            raise MultiAgentRagError(
                "Design memory is not attached.")
        out = design.search(query, limit=8)
        return [self._evidence(
            "design", "Design Specialist", r.get("title"),
            " ".join(str(r.get(k) or "") for k in
                     ("guidance", "do", "dont")),
            f"design:{r.get('id', '')}",
            min(1.0, (r.get("quality") or 0.6) * 0.8
                + (r.get("confidence") or 0.5) * 0.2))
            for r in out.get("results", [])]

    def _search_web(self, query, ctx):
        urls = ctx.get("urls") or []
        if not urls:
            raise MultiAgentRagError(
                "No web-search provider is configured; supply "
                "page URLs for the Web Specialist.")
        out, errors = [], []
        for url in urls[:5]:
            try:
                if self.fetcher is not None:
                    page = self.fetcher(url)
                    if isinstance(page, str):
                        page = {"ok": True, "title": url,
                                "text": page, "url": url}
                else:
                    browser = self._sidecar_store(
                        "browser_agent_store")
                    if browser is None:
                        raise MultiAgentRagError(
                            "Browser Agent is not attached.")
                    page = browser.fetch_page(
                        url, approved=bool(ctx.get("approved")))
                if not page.get("ok", True):
                    errors.append(
                        f"{url}: {page.get('status', 'blocked')}"
                        + (f" ({page.get('reason')})"
                           if page.get("reason") else ""))
                    continue
                out.append(self._evidence(
                    "web", "Web Specialist",
                    page.get("title") or url,
                    _excerpt(page.get("text") or "", query),
                    page.get("url") or url, 0.7))
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        if not out and errors:
            raise MultiAgentRagError("; ".join(errors)[:600])
        return out

    def _search_cloud(self, query, ctx):
        catalog = self._sidecar_store("connectors_catalog_store")
        connected = self._cloud_connectors()
        if catalog is None or not connected:
            raise MultiAgentRagError(
                "No implemented cloud connector is connected; "
                "cloud results are unavailable, not faked.")
        out = []
        for conn in connected[:3]:
            cid = conn.get("id")
            try:
                tools = catalog.agent_tools(
                    connector_id=cid, available_only=True)
            except Exception:
                tools = []
            search_tools = [t for t in tools
                            if any(k in str(t.get("name", ""))
                                   .lower()
                                   for k in ("search", "list"))]
            for tool in search_tools[:1]:
                result = catalog.call_tool(
                    cid, tool.get("tool") or tool.get("name"),
                    {"query": query},
                    approved=bool(ctx.get("approved")))
                rows = []
                if isinstance(result, dict):
                    for value in result.values():
                        if isinstance(value, list):
                            rows = value
                            break
                for row in rows[:5]:
                    text = json.dumps(row, default=str)[:900] \
                        if not isinstance(row, str) else row
                    out.append(self._evidence(
                        "cloud", "Cloud Specialist",
                        f"{conn.get('name') or cid} result",
                        text, f"connector:{cid}", 0.65))
        return out

    def _run_source(self, source, query, ctx):
        if source in self.source_fns:
            raw = self.source_fns[source](query, ctx) or []
            specialist = SOURCES[source][1]
            return [self._evidence(
                source, specialist, r.get("title"),
                r.get("snippet") or r.get("content") or "",
                r.get("ref") or r.get("url") or r.get("path")
                or "", r.get("score") or 0.5) for r in raw]
        fn = {"memory": self._search_memory,
              "files": self._search_files,
              "planner": self._search_planner,
              "design": self._search_design,
              "web": self._search_web,
              "cloud": self._search_cloud}[source]
        return fn(query, ctx)

    def _run_subtask(self, subtask, ctx):
        started = time.monotonic()
        subtask["attempts"] += 1
        evidence, errors = [], []
        for source in subtask["sources"]:
            try:
                evidence.extend(
                    self._run_source(source, subtask["query"], ctx))
            except Exception as exc:
                errors.append(f"{source}: {exc}")
        subtask["duration_ms"] = int(
            (time.monotonic() - started) * 1000)
        subtask["evidence_count"] = len(evidence)
        if evidence:
            subtask["status"] = "done"
        elif errors and len(errors) == len(subtask["sources"]):
            subtask["status"] = "error"
            subtask["error"] = "; ".join(errors)[:600]
        else:
            subtask["status"] = "empty"
            if errors:
                subtask["error"] = "; ".join(errors)[:600]
        return evidence

    # -------------------------------------------------- aggregation
    def _aggregate(self, query, evidence, subtasks):
        toks = _tokens(query)
        seen, deduped = {}, []
        for item in evidence:
            basis = re.sub(r"[^a-z0-9]+", " ",
                           (item["title"] + " "
                            + item["snippet"]).lower()).strip()
            fingerprint = hashlib.sha256(
                basis[:500].encode()).hexdigest()
            if fingerprint in seen:
                seen[fingerprint]["duplicates"] = \
                    seen[fingerprint].get("duplicates", 0) + 1
                continue
            overlap = (sum(1 for t in toks
                           if t in (item["title"] + " "
                                    + item["snippet"]).lower())
                       / max(1, len(toks)))
            item = {**item, "fingerprint": fingerprint,
                    "rank_score": round(
                        item["score"] * 0.62 + overlap * 0.28
                        + _SOURCE_TRUST.get(item["source"], 0.7)
                        * 0.10, 4)}
            seen[fingerprint] = item
            deduped.append(item)
        deduped.sort(key=lambda e: -e["rank_score"])
        top = deduped[:12]
        for i, item in enumerate(top, 1):
            item["citation"] = i
        covered = sum(1 for s in subtasks
                      if s.get("evidence_count"))
        conflicts = []
        for i, a in enumerate(top):
            for b in top[i + 1:]:
                shared = _tokens(a["title"]) & _tokens(b["title"])
                nums_a = set(re.findall(r"\d+(?:\.\d+)?",
                                        a["snippet"]))
                nums_b = set(re.findall(r"\d+(?:\.\d+)?",
                                        b["snippet"]))
                neg = ("not " in a["snippet"].lower()) != \
                    ("not " in b["snippet"].lower())
                if len(shared) >= 2 and nums_a and nums_b \
                        and nums_a.isdisjoint(nums_b):
                    conflicts.append({
                        "citations": [a["citation"],
                                      b["citation"]],
                        "note": "Same topic, different numbers "
                                "in the evidence (heuristic "
                                "check; verify before relying)."})
                elif len(shared) >= 3 and neg:
                    conflicts.append({
                        "citations": [a["citation"],
                                      b["citation"]],
                        "note": "Same topic, one source negates "
                                "what the other states "
                                "(heuristic check)."})
        quality = round(
            sum(e["rank_score"] for e in top) / len(top), 3) \
            if top else 0.0
        return top, {
            "evidence_found": len(evidence),
            "after_dedupe": len(deduped),
            "cited": len(top),
            "coverage": (f"{covered}/{len(subtasks)} "
                         "sub-task(s) returned evidence"),
            "coverage_ratio": round(
                covered / max(1, len(subtasks)), 3),
            "conflicts": conflicts[:5],
            "quality_score": quality,
            "quality_note": ("Mean rerank score of cited "
                             "evidence; a retrieval signal, "
                             "not a truth guarantee."),
        }

    # -------------------------------------------------- answering
    def _model_answer(self, query, evidence):
        lines = [f"[{e['citation']}] ({e['source']}) "
                 f"{e['title']}: {e['snippet']}"
                 for e in evidence]
        messages = [
            {"role": "system", "content":
             "Answer ONLY from the numbered evidence. Cite every "
             "claim with [n] using only the numbers given. If the "
             "evidence does not answer part of the question, say "
             "so plainly. Never invent sources, numbers or "
             "citations."},
            {"role": "user", "content":
             f"Question: {query}\n\nEvidence:\n"
             + "\n".join(lines)}]
        result = None
        try:
            if self.chat_fn is not None:
                result = self.chat_fn(messages)
            elif self.sidecar is not None:
                from service_models import chat_for_task
                result = chat_for_task(
                    self.sidecar, "research", messages)
        except Exception:
            result = None
        if isinstance(result, dict):
            text = _clean(result.get("text"), 8000)
            meta = {"model": result.get("model"),
                    "provider": result.get("provider"),
                    "tokens": result.get("tokens"),
                    "cost_usd": result.get("cost_usd")}
        elif isinstance(result, str):
            text, meta = _clean(result, 8000), {}
        else:
            text, meta = "", {}
        if not text:
            return "", meta
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", text)}
        valid = {e["citation"] for e in evidence}
        if not cited or not cited.issubset(valid):
            return "", meta
        return text, meta

    def _extractive_answer(self, query, evidence):
        bullets = [f"- {e['snippet'][:420]} [{e['citation']}]"
                   for e in evidence[:6]]
        return ("Extractive summary (no model answer was used; "
                "these are the strongest evidence snippets):\n"
                + "\n".join(bullets))

    # -------------------------------------------------- public API
    def search(self, query, sources=None, urls=None,
               approved=False) -> dict:
        plan = self.plan(query, mode="multi", sources=sources,
                         urls=urls)
        ctx = {"urls": plan["urls"], "approved": approved}
        evidence = []
        with ThreadPoolExecutor(
                max_workers=max(1, len(plan["subtasks"]))) as pool:
            for found in pool.map(
                    lambda s: self._run_subtask(s, ctx),
                    plan["subtasks"]):
                evidence.extend(found)
        top, check = self._aggregate(plan["query"], evidence,
                                     plan["subtasks"])
        return {"query": plan["query"], "evidence": top,
                "subtasks": plan["subtasks"], "check": check,
                "sources": plan["sources"]}

    def ask(self, query, mode="auto", sources=None, urls=None,
            approved=False, session_context="",
            session_id="") -> dict:
        started = time.monotonic()
        plan = self.plan(query, mode=mode, sources=sources,
                         urls=urls,
                         session_context=session_context,
                         session_id=session_id)
        ctx = {"urls": plan["urls"], "approved": approved,
               "session_context": session_context}
        evidence = []
        if plan["mode_effective"] == "multi" \
                and len(plan["subtasks"]) > 1:
            with ThreadPoolExecutor(
                    max_workers=len(plan["subtasks"])) as pool:
                for found in pool.map(
                        lambda s: self._run_subtask(s, ctx),
                        plan["subtasks"]):
                    evidence.extend(found)
            # One re-dispatch for a failed/empty sub-task.
            missing = [s for s in plan["subtasks"]
                       if s["status"] in ("error", "empty")]
            for subtask in missing[:2]:
                evidence.extend(self._run_subtask(subtask, ctx))
        else:
            for subtask in plan["subtasks"]:
                evidence.extend(self._run_subtask(subtask, ctx))
        top, check = self._aggregate(plan["query"], evidence,
                                     plan["subtasks"])
        if not top:
            answer = ("No evidence was found in the selected "
                      "sources, so there is no grounded answer "
                      "to give. Try adding sources or page URLs, "
                      "or check the source badges for what is "
                      "unavailable.")
            answer_type, model_meta = "none", {}
        else:
            answer, model_meta = self._model_answer(
                plan["query"], top)
            if answer:
                answer_type = "model-grounded"
            else:
                answer = self._extractive_answer(
                    plan["query"], top)
                answer_type = "extractive"
        run = {
            "id": _id("rag"), "session_id": _clean(session_id, 80),
            "query": plan["query"],
            "mode_requested": plan["mode_requested"],
            "mode_effective": plan["mode_effective"],
            "status": "done", "gate": plan["gate"],
            "sources": plan["sources"], "urls": plan["urls"],
            "subtasks": plan["subtasks"], "evidence": top,
            "check": check, "answer": answer,
            "answer_type": answer_type, "model": model_meta,
            "estimates": plan["estimates"],
            "duration_ms": int(
                (time.monotonic() - started) * 1000),
            "created": _now(),
            "steps": [
                {"id": "query", "label": "Query",
                 "status": "done"},
                {"id": "aggregator",
                 "label": "Aggregator (memory + planning)",
                 "status": "done",
                 "detail": plan["gate"]["reason"]},
                {"id": "specialists",
                 "label": "Specialist agents",
                 "status": "done" if top else "empty"},
                {"id": "mcp", "label": "MCP sources",
                 "status": "done"},
                {"id": "merge", "label": "Merge & check",
                 "status": "done", "detail": check["coverage"]},
                {"id": "answer", "label": "Answer + sources",
                 "status": "done" if top else "empty"},
            ],
        }
        with self._lock:
            self.db.execute(
                "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                (run["id"], run["session_id"], run["query"],
                 run["mode_requested"], run["mode_effective"],
                 run["status"], json.dumps(run), run["created"]))
            self.db.commit()
        return run

    def history(self, limit=30) -> list:
        limit = max(1, min(100, int(limit or 30)))
        with self._lock:
            rows = self.db.execute(
                "SELECT data FROM runs ORDER BY created DESC "
                "LIMIT ?", (limit,)).fetchall()
        return [json.loads(r["data"]) for r in rows]

    def get_run(self, run_id) -> dict:
        with self._lock:
            row = self.db.execute(
                "SELECT data FROM runs WHERE id=?",
                (_clean(run_id, 80),)).fetchone()
        if not row:
            raise MultiAgentRagError("Research run not found.")
        return json.loads(row["data"])

    def delete_run(self, run_id) -> dict:
        run = self.get_run(run_id)
        with self._lock:
            self.db.execute("DELETE FROM runs WHERE id=?",
                            (run["id"],))
            self.db.commit()
        return {"deleted": run["id"]}


def multi_agent_rag_routes(store, method, path, query, body):
    body = body or {}
    q = {k: v[0] if isinstance(v, list) else v
         for k, v in (query or {}).items()}
    if path == "/multi-agent-rag/overview" and method == "GET":
        return 200, store.overview()
    if path == "/multi-agent-rag/plan" and method == "POST":
        return 200, {"plan": store.plan(
            body.get("query", ""), mode=body.get("mode", "auto"),
            sources=body.get("sources"), urls=body.get("urls"),
            session_context=body.get("session_context", ""),
            session_id=body.get("session_id", ""))}
    if path == "/multi-agent-rag/search" and method == "POST":
        return 200, store.search(
            body.get("query", ""), sources=body.get("sources"),
            urls=body.get("urls"),
            approved=bool(body.get("approved")))
    if path == "/multi-agent-rag/ask" and method == "POST":
        return 200, {"run": store.ask(
            body.get("query", ""), mode=body.get("mode", "auto"),
            sources=body.get("sources"), urls=body.get("urls"),
            approved=bool(body.get("approved")),
            session_context=body.get("session_context", ""),
            session_id=body.get("session_id", ""))}
    if path == "/multi-agent-rag/history" and method == "GET":
        return 200, {"runs": store.history(
            int(q.get("limit") or 30))}
    if path == "/multi-agent-rag/run" and method == "GET":
        return 200, {"run": store.get_run(q.get("id", ""))}
    if path == "/multi-agent-rag/run/delete" \
            and method == "POST":
        return 200, store.delete_run(body.get("id", ""))
    return 404, {"error":
                 f"Unknown multi-agent-rag route: {path}"}
