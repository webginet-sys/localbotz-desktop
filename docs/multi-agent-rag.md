# Multi-Agent RAG / Research

Original Webginet Team implementation inside LocalBotz. One
question, many specialists — with a cost gate, because planning
first beats one retriever for everything, but multi-agent research
costs many times more tokens and is overkill for simple
single-source questions.

## Workflow

```
Query
  -> Aggregator (short-term session context + long-term Agent
     Memory, planning: decompose into sub-tasks, cost gate)
  -> Specialist agents in parallel
       Memory / Files / Planner / Design / Web / Cloud
  -> MCP sources (one standard tool interface:
     builtin_multi_agent_rag_overview / _plan / _search / _ask /
     _history, auto-listed for agents and over MCP)
  -> Merge & check (fingerprint dedupe, rerank/fuse, coverage
     against the plan, conflict flags, one re-dispatch for a
     failed or empty sub-task)
  -> Generative model (official provider API or local model via
     the existing service-model routing) answers only from the
     evidence, with [n] citations
  -> Answer + sources (always listed; no evidence, no answer)
```

## The cost gate

- **Auto (default):** short, single-topic questions stay on a
  single retriever + reranker over the local sources. Complex,
  comparative or multi-source questions split across specialists.
- **Single / Multi:** the user can force either path.
- Every plan and run shows the gate reason plus an estimated token
  count, multiplier versus a single retriever and latency. These
  are labelled estimates, not billing figures.

## Sources — real versus unavailable

| Source | Status |
| --- | --- |
| Agent Memory | Real: hybrid vector/FTS/keyword/graph search with rerank |
| Local files & documents | Real: File Library documents, metadata + text preview search (PDF/binary text extraction is not in the library yet) |
| Planner | Real: page search + block text |
| Design memory | Real: ranked pattern search |
| Web | URL sources only: pages the user supplies, fetched through Browser Agent permissions and SSRF gates. LocalBotz has no web-search provider yet, so the Web Specialist says so instead of faking search results |
| Cloud | Only genuinely connected, implemented connectors with search/list tools (for example CRM/commerce/Drive-style connectors). AWS/Azure and other unconfigured or setup-guide services are labelled unavailable / setup-needed; results are never faked |

## Grounding rules

- Evidence is structured: source, specialist, title, snippet,
  reference (path/URL/id), score and retrieval time. Specialists
  return evidence, not invented prose.
- The model is prompted to answer only from numbered evidence and
  cite every claim. Answers with missing or invalid citations are
  discarded in favour of a clearly labelled extractive summary.
- With no model configured, the extractive summary is used and
  labelled as such. With no evidence, the run says so plainly.
- Conflict flags are a heuristic (same topic, different numbers
  or negation) and are labelled for verification.
- Queries containing secrets are refused; secrets are never
  stored in run history. Web/cloud runs ask for approval through
  the built-in tool gate. Agents cannot delete runs; deletion is
  user-initiated in the app.

## Where it lives

- `sidecar/multi_agent_rag.py` — aggregator, specialists,
  aggregation, grounded answering, SQLite run history under
  `<data_dir>/multi-agent-rag/rag.db`, `/multi-agent-rag/*`
  routes behind the sidecar bearer auth.
- Built-in tool 19, "Multi-Agent RAG" (overview / plan / search /
  ask / history; search and ask are approval-gated writes).
- Agents catalog: 117 verified agents; the Multi-Agent RAG role
  (tool + skill preset + prompt section) is on 36 research,
  knowledge and product agents, including three new specialists:
  Research Orchestrator, Evidence Checker and Source Specialist.
- `src/pages/MultiAgentRag.tsx` — live six-step diagram, source
  toggles with honest availability badges, plan and cost estimate,
  per-specialist status, evidence/citation panel, answer, and run
  history.

## Limits

- No web-search provider and no AWS/Azure connector exist in
  LocalBotz today; both are reported honestly in the UI.
- Planning decomposition is rule-based by source and aspect;
  model-assisted planning can be layered on later through the
  existing routing without changing the evidence contract.
- Inherited Browser Agent limits apply to web fetches (literal-IP
  SSRF checks; no DNS-rebinding or redirect re-validation yet).
