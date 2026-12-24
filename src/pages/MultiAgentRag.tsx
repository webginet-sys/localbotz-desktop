import { useCallback, useEffect, useState } from "react";
import { multiAgentRag } from "../lib/multiAgentRag";

/** Multi-Agent RAG — one question, many specialists, with a cost
 * gate. Simple questions stay on a single retriever + reranker;
 * complex ones split across specialist agents over memory, files,
 * Planner, design memory, supplied web pages and configured cloud
 * connectors, then answer only from cited evidence.
 * Original Webginet Team implementation. */

const DEFAULT_STEPS = [
  { id: "query", label: "Query", status: "pending" },
  { id: "aggregator", label: "Aggregator (memory + planning)",
    status: "pending" },
  { id: "specialists", label: "Specialist agents",
    status: "pending" },
  { id: "mcp", label: "MCP sources", status: "pending" },
  { id: "merge", label: "Merge & check", status: "pending" },
  { id: "answer", label: "Answer + sources", status: "pending" },
];

function StepDiagram({ steps }: { steps: any[] }) {
  return (
    <div className="grid gap-2" style={{
      gridTemplateColumns: "repeat(auto-fit,minmax(150px,1fr))",
    }}>
      {steps.map((s, i) => (
        <div key={s.id} className="card" style={{
          border: s.status === "done"
            ? "2px solid var(--accent)"
            : "1px solid var(--border)",
          opacity: s.status === "pending" ? 0.65 : 1,
        }}>
          <div className="section-title">
            {i + 1}. {s.label}
          </div>
          <span className={
            "pill" + (s.status === "empty" ? " warn" : "")}>
            {s.status}
          </span>
          {s.detail && (
            <p style={{ color: "var(--muted)" }}>{s.detail}</p>
          )}
        </div>
      ))}
    </div>
  );
}

export default function MultiAgentRag(
  { readOnly }: { readOnly?: boolean }) {
  const [overview, setOverview] = useState<any>(null);
  const [history, setHistory] = useState<any[]>([]);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState("auto");
  const [urls, setUrls] = useState("");
  const [approved, setApproved] = useState(false);
  const [selected, setSelected] = useState<string[]>(
    ["memory", "files", "planner", "design"]);
  const [plan, setPlan] = useState<any>(null);
  const [run, setRun] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [ov, hist] = await Promise.all([
        multiAgentRag.overview(), multiAgentRag.history()]);
      setOverview(ov);
      setHistory(hist.runs || []);
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const body = () => ({
    query, mode, sources: selected,
    urls: urls.split(/\s+/).filter(Boolean),
    approved,
  });

  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  const toggle = (id: string) => setSelected((prev) =>
    prev.includes(id) ? prev.filter((s) => s !== id)
      : [...prev, id]);

  const steps = run?.steps || DEFAULT_STEPS;
  const sources = overview?.sources || [];

  return (
    <div>
      <h1 className="page-title">Multi-Agent RAG</h1>
      <p className="page-sub">
        One question, many specialists — with a cost gate. Simple
        questions use one retriever + reranker; complex,
        multi-source questions split across specialist agents and
        answer only from cited evidence.
      </p>
      {error && (
        <div className="card mt-4" role="alert">{error}</div>
      )}

      <div className="mt-4">
        <StepDiagram steps={steps} />
      </div>

      <div className="card mt-4">
        <label className="label" htmlFor="rag-query">Question</label>
        <textarea id="rag-query" className="input" rows={3}
          value={query} onChange={(e) => setQuery(e.target.value)}
          placeholder={"e.g. Compare what our files, Planner "
            + "and memory say about the CCTV quotation storage"} />
        <div className="mt-3 flex flex-wrap gap-2">
          {["auto", "single", "multi"].map((m) => (
            <button key={m}
              className={mode === m ? "btn-primary" : "btn-ghost"}
              onClick={() => setMode(m)}>
              {m === "auto" ? "Auto (cost gate)"
                : m === "single" ? "Single retriever"
                : "Multi-agent"}
            </button>
          ))}
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          {sources.map((s: any) => (
            <button key={s.id}
              className={selected.includes(s.id)
                ? "btn-primary" : "btn-ghost"}
              onClick={() => toggle(s.id)}
              title={s.detail}>
              {s.specialist}{" "}
              <span className="pill">
                {s.available ? s.status : "unavailable"}
              </span>
            </button>
          ))}
        </div>
        {sources.filter((s: any) => !s.available).map((s: any) => (
          <p key={s.id} style={{ color: "var(--muted)" }}>
            {s.name}: {s.detail}
          </p>
        ))}
        <label className="label mt-3" htmlFor="rag-urls">
          Web page URLs (optional — no web-search provider is
          configured, so the Web Specialist reads pages you supply)
        </label>
        <textarea id="rag-urls" className="input" rows={2}
          value={urls} onChange={(e) => setUrls(e.target.value)}
          placeholder="https://example.com/page" />
        <label className="mt-2 flex items-center gap-2">
          <input type="checkbox" checked={approved}
            onChange={(e) => setApproved(e.target.checked)} />
          Approve web/cloud fetching for this run
        </label>
        <div className="mt-3 flex flex-wrap gap-2">
          <button className="btn-ghost" disabled={busy || !query}
            onClick={() => act(async () => {
              const out = await multiAgentRag.plan(body());
              setPlan(out.plan);
            })}>
            Show plan + cost gate
          </button>
          <button className="btn-primary"
            disabled={busy || readOnly || !query}
            onClick={() => act(async () => {
              const out = await multiAgentRag.ask(body());
              setRun(out.run);
              setPlan(null);
              await load();
            })}>
            {busy ? "Researching…" : "Ask"}
          </button>
        </div>
      </div>

      {plan && (
        <div className="card mt-4">
          <div className="section-title">
            Plan — {plan.mode_effective === "multi"
              ? "multi-agent" : "single retriever"}
          </div>
          <p>{plan.gate.reason}</p>
          <p style={{ color: "var(--muted)" }}>
            Estimate: ~{plan.estimates.estimated_tokens} tokens
            ({plan.estimates.token_multiplier_vs_single}× a single
            retriever), ~{plan.estimates.estimated_latency_ms} ms.
            {" "}{plan.estimates.basis}.
          </p>
          <ul>
            {plan.subtasks.map((s: any) => (
              <li key={s.id}>
                <strong>{s.specialist}</strong> — {s.title}
              </li>
            ))}
          </ul>
        </div>
      )}

      {run && (
        <>
          <div className="card mt-4">
            <div className="section-title">
              Answer ({run.answer_type}, {run.mode_effective},
              {" "}{run.duration_ms} ms)
            </div>
            <p style={{ color: "var(--muted)" }}>
              {run.gate.reason} Estimate was
              ~{run.estimates.estimated_tokens} tokens
              ({run.estimates.token_multiplier_vs_single}× single).
            </p>
            <pre style={{ whiteSpace: "pre-wrap" }}>
              {run.answer}
            </pre>
            <p style={{ color: "var(--muted)" }}>
              Check: {run.check.coverage};{" "}
              {run.check.evidence_found} evidence item(s),{" "}
              {run.check.after_dedupe} after dedupe, quality
              score {run.check.quality_score}.
            </p>
            {(run.check.conflicts || []).map(
              (c: any, i: number) => (
                <p key={i}>
                  <span className="pill warn">conflict</span>{" "}
                  [{c.citations.join("] vs [")}] {c.note}
                </p>
              ))}
          </div>

          <div className="grid gap-4 mt-4" style={{
            gridTemplateColumns:
              "repeat(auto-fit,minmax(260px,1fr))",
          }}>
            {run.subtasks.map((s: any) => (
              <div key={s.id} className="card min-w-0">
                <div className="section-title">{s.specialist}</div>
                <span className="pill">{s.status}</span>{" "}
                <span className="pill">
                  {s.evidence_count ?? 0} evidence
                </span>{" "}
                <span className="pill">{s.duration_ms ?? 0} ms</span>
                <p style={{ color: "var(--muted)" }}>{s.title}</p>
                {s.error && <p>{s.error}</p>}
              </div>
            ))}
          </div>

          <div className="card mt-4">
            <div className="section-title">
              Evidence & sources
            </div>
            {run.evidence.length === 0 && (
              <p>No evidence was found in the selected sources.
                Nothing was invented to fill the gap.</p>
            )}
            {run.evidence.map((e: any) => (
              <div key={e.citation} className="mt-3">
                <strong>[{e.citation}] {e.title}</strong>{" "}
                <span className="pill">{e.source}</span>{" "}
                <span className="pill">
                  score {e.rank_score}
                </span>
                <p>{e.snippet}</p>
                <p style={{
                  color: "var(--muted)",
                  fontFamily: "var(--font-code)",
                }}>{e.ref}</p>
              </div>
            ))}
          </div>
        </>
      )}

      <div className="card mt-4">
        <div className="section-title">Run history</div>
        {history.length === 0 && (
          <p style={{ color: "var(--muted)" }}>
            No research runs yet. Ask a question above and it will
            be saved here with its plan, evidence and sources.
          </p>
        )}
        {history.map((r: any) => (
          <div key={r.id}
            className="mt-2 flex flex-wrap items-center gap-2">
            <button className="btn-ghost"
              onClick={() => setRun(r)}>
              {r.query}
            </button>
            <span className="pill">{r.mode_effective}</span>
            <span className="pill">{r.answer_type}</span>
            <button className="btn-ghost"
              disabled={busy || readOnly}
              onClick={() => act(async () => {
                await multiAgentRag.deleteRun(r.id);
                if (run?.id === r.id) setRun(null);
                await load();
              })}>
              Delete
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
