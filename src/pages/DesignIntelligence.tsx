import { useCallback, useEffect, useState } from "react";
import {
  designIntelligence, type DesignPattern,
} from "../lib/designIntelligence";
import { DESIGN_MODULES, DESIGN_STYLES, DESIGN_TOKENS }
  from "../lib/designTokens";

type Tab = "overview" | "analyze" | "memory" | "strategy"
  | "evaluations" | "tokens";
const TABS: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "analyze", label: "Analyze a website" },
  { id: "memory", label: "Design memory" },
  { id: "strategy", label: "Strategy & workflow" },
  { id: "evaluations", label: "Evaluations" },
  { id: "tokens", label: "Design tokens" },
];

function pct(v: number | undefined) {
  return v === undefined || v === null ? "—"
    : `${Math.round(v * 100)}%`;
}
function Counts({ title, data }: { title: string; data: any }) {
  const entries = Object.entries(data ?? {}) as [string, number][];
  return (
    <div className="card">
      <div className="section-title">{title}</div>
      {entries.length === 0
        ? <p style={{ color: "var(--muted)" }}>Nothing yet.</p>
        : entries.sort((a, b) => b[1] - a[1]).map(([k, v]) => (
          <div key={k} className="flex justify-between py-1">
            <span>{k}</span><strong>{v}</strong>
          </div>))}
    </div>
  );
}
function Scores({ scores }: { scores: any }) {
  if (!scores) return null;
  return (
    <div className="flex flex-wrap gap-2">
      {Object.entries(scores).map(([k, v]: any) => (
        <span key={k} className="pill">
          {k.replace(/_/g, " ")}: {pct(v)}
        </span>))}
    </div>
  );
}

export default function DesignIntelligence(
  { readOnly }: { readOnly?: boolean }) {
  const [tab, setTab] = useState<Tab>("overview");
  const [overview, setOverview] = useState<any>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  // analyze
  const [url, setUrl] = useState("");
  const [html, setHtml] = useState("");
  const [analysis, setAnalysis] = useState<any>(null);
  // memory
  const [query, setQuery] = useState("");
  const [moduleFilter, setModuleFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [patterns, setPatterns] = useState<DesignPattern[]>([]);
  const [selected, setSelected] = useState<DesignPattern | null>(null);
  // strategy / workflow
  const [requestText, setRequestText] = useState(
    "Improve the restaurant listing page");
  const [module, setModule] = useState("restaurant-management");
  const [style, setStyle] = useState("food-delivery");
  const [strategy, setStrategy] = useState<any>(null);
  const [workflows, setWorkflows] = useState<any[]>([]);
  const [evaluations, setEvaluations] = useState<any[]>([]);

  const load = useCallback(async () => {
    try {
      const [ov, wf, ev] = await Promise.all([
        designIntelligence.overview(),
        designIntelligence.workflows(),
        designIntelligence.evaluations()]);
      setOverview(ov); setWorkflows(wf.workflows ?? []);
      setEvaluations(ev.evaluations ?? []);
    } catch (e: any) { setError(e.message); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try { setNotice(await fn()); await load(); }
    catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  };

  const search = () => act(async () => {
    const out = await designIntelligence.search(
      query, moduleFilter, statusFilter);
    setPatterns(out.results ?? []);
    return `${out.count} pattern(s) found (${out.method}).`;
  });

  const analyze = (save: boolean) => act(async () => {
    const out = await designIntelligence.analyze(
      url.trim()
        ? { url: url.trim(), approved: true,
            save_candidate: save, module }
        : { html, save_candidate: save, module });
    if (out.status === "needs_approval") {
      return `Browser permission asks first for ${out.host}: ${out.reason}`;
    }
    setAnalysis(out.analysis);
    return save && out.candidate
      ? "Analyzed and saved as a candidate pattern (not auto-approved)."
      : "Analysis complete — measured from HTML/CSS, not visual opinion.";
  });

  return (
    <div>
      <h1 className="page-title">Design Intelligence</h1>
      <p className="page-sub">
        Browse → observe → understand → extract → remember → reason →
        design → code → test → improve. Reference sites are
        inspiration only; patterns are stored as original guidance,
        and major changes stop at your approval gate.
      </p>
      <div className="mt-4 flex flex-wrap gap-1">
        {TABS.map((t) => (
          <button key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
      </div>
      {notice && <div className="card mt-4">{notice}</div>}
      {error && (
        <div className="card mt-4" role="alert">{error}</div>)}

      {tab === "overview" && (
        overview ? (
          <div className="mt-4 grid gap-4"
            style={{ gridTemplateColumns:
              "repeat(auto-fit,minmax(220px,1fr))" }}>
            <div className="card">
              <div className="section-title">Design memory</div>
              <p><strong>{overview.patterns}</strong> patterns ·
                average quality {pct(overview.average_quality)}</p>
              <p>{overview.evaluations} evaluations ·{" "}
                {overview.workflow_runs} workflow runs</p>
              <p style={{ color: "var(--muted)" }}>
                Screenshot capture:{" "}
                {overview.screenshot?.available
                  ? `available (${overview.screenshot.engine})`
                  : overview.screenshot?.note}
              </p>
              <p style={{ color: "var(--muted)" }}>
                Token validation:{" "}
                {overview.token_validation?.ok
                  ? `passed (${pct(overview.token_validation.score)})`
                  : overview.token_validation?.defects?.join(" ")}
              </p>
            </div>
            <Counts title="By category" data={overview.by_category} />
            <Counts title="By module" data={overview.by_module} />
            <Counts title="By status" data={overview.by_status} />
            <Counts title="By style" data={overview.by_style} />
          </div>
        ) : <div className="card mt-4">Loading design memory…</div>
      )}

      {tab === "analyze" && (
        <div className="mt-4 grid gap-4">
          <div className="card">
            <label className="label" htmlFor="di-url">
              Public page URL (Browser Agent permissions apply)
            </label>
            <input id="di-url" className="input" value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://example.com" />
            <label className="label" htmlFor="di-html">
              …or paste HTML/CSS
            </label>
            <textarea id="di-html" className="input" rows={6}
              value={html} onChange={(e) => setHtml(e.target.value)}
              placeholder="<html>…</html>" />
            <div className="mt-3 flex flex-wrap gap-2">
              <button className="btn-primary" disabled={busy}
                onClick={() => analyze(false)}>Analyze</button>
              <button className="btn-ghost"
                disabled={busy || readOnly}
                onClick={() => analyze(true)}>
                Analyze + save candidate pattern</button>
            </div>
            <p style={{ color: "var(--muted)" }}>
              Responsive verdicts are inferred from breakpoints
              unless a real browser screenshot was captured.
            </p>
          </div>
          {analysis && (
            <div className="card">
              <div className="section-title">
                {analysis.title || analysis.url || "Analysis"}
              </div>
              <Scores scores={analysis.scores} />
              <p className="mt-3">
                <strong>Components:</strong>{" "}
                {Object.entries(analysis.components ?? {})
                  .map(([k, v]) => `${k} (${v})`).join(", ")
                  || "none detected"}
              </p>
              <p><strong>Breakpoints:</strong>{" "}
                {(analysis.responsive?.breakpoints_px ?? [])
                  .join(", ") || "none found"} px ·{" "}
                {analysis.responsive?.mobile}</p>
              <p><strong>Palette:</strong></p>
              <div className="flex flex-wrap gap-2">
                {(analysis.palette ?? []).map((c: any) => (
                  <span key={c.color} className="pill">
                    <span style={{
                      display: "inline-block", width: 12,
                      height: 12, borderRadius: 3,
                      background: c.color,
                      border: "1px solid var(--border)",
                      marginRight: 6 }} />
                    {c.color} ×{c.uses}
                  </span>))}
              </div>
              <p className="mt-3"><strong>Typography:</strong>{" "}
                {(analysis.typography?.families ?? [])
                  .map((f: any) => f.family).join(", ")
                  || "not declared"} · sizes{" "}
                {(analysis.typography?.sizes ?? [])
                  .map((s: any) => s.size).join(", ") || "—"}</p>
              <p><strong>Accessibility:</strong>{" "}
                {analysis.accessibility?.images_with_alt}/
                {analysis.accessibility?.images} images with alt ·{" "}
                {analysis.accessibility?.inputs_labelled}/
                {analysis.accessibility?.inputs} fields labelled ·{" "}
                focus style{" "}
                {analysis.accessibility?.focus_style ? "yes" : "no"}
              </p>
              {(analysis.weaknesses ?? []).length > 0 && (
                <>
                  <div className="section-title mt-3">Weaknesses</div>
                  <ul>{analysis.weaknesses.map((w: string) => (
                    <li key={w}>• {w}</li>))}</ul>
                </>)}
            </div>
          )}
        </div>
      )}

      {tab === "memory" && (
        <div className="mt-4 grid gap-4">
          <div className="card flex flex-wrap items-end gap-2">
            <div>
              <label className="label" htmlFor="di-q">Search</label>
              <input id="di-q" className="input" value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="checkout, cards, dashboard…" />
            </div>
            <div>
              <label className="label" htmlFor="di-mod">Module</label>
              <select id="di-mod" className="input"
                value={moduleFilter}
                onChange={(e) => setModuleFilter(e.target.value)}>
                <option value="">All modules</option>
                {DESIGN_MODULES.map((m) => (
                  <option key={m} value={m}>{m}</option>))}
              </select>
            </div>
            <div>
              <label className="label" htmlFor="di-status">Status</label>
              <select id="di-status" className="input"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}>
                <option value="">Active (no rejected/superseded)</option>
                {["candidate", "approved", "successful", "failed",
                  "rejected", "superseded"].map((s) => (
                  <option key={s} value={s}>{s}</option>))}
              </select>
            </div>
            <button className="btn-primary" disabled={busy}
              onClick={search}>Search memory</button>
          </div>
          {patterns.length === 0
            ? <div className="card">No patterns shown yet — search
                the memory above. Seed patterns cover every module.</div>
            : patterns.map((p) => (
              <div key={p.id} className="card">
                <div className="flex flex-wrap justify-between gap-2">
                  <strong>{p.title}</strong>
                  <span className="pill">{p.status} · quality{" "}
                    {pct(p.quality)}</span>
                </div>
                <p style={{ color: "var(--muted)" }}>
                  {p.category} · {p.module} · {p.component_type} ·{" "}
                  {p.visual_style} · source {p.source}
                </p>
                <p>{p.guidance}</p>
                {p.do && <p><strong>Do:</strong> {p.do}</p>}
                {p.dont && <p><strong>Don't:</strong> {p.dont}</p>}
                <div className="flex flex-wrap gap-2">
                  <button className="btn-ghost" disabled={readOnly}
                    onClick={() => act(async () => {
                      await designIntelligence.setStatus(
                        p.id, "approved");
                      return `Approved: ${p.title}`;
                    })}>Approve</button>
                  <button className="btn-ghost" disabled={readOnly}
                    onClick={() => act(async () => {
                      await designIntelligence.setStatus(
                        p.id, "rejected");
                      return `Rejected: ${p.title}`;
                    })}>Reject</button>
                  <button className="btn-ghost"
                    onClick={() => act(async () => {
                      const out = await designIntelligence
                        .pattern(p.id);
                      setSelected(out.pattern);
                      return `History for ${p.title} below.`;
                    })}>History</button>
                </div>
                {selected?.id === p.id && (
                  <ul className="mt-2">
                    {(selected.history ?? []).map((h, i) => (
                      <li key={i}>• {h.created} — {h.event}{" "}
                        {h.detail}</li>))}
                  </ul>)}
              </div>))}
        </div>
      )}

      {tab === "strategy" && (
        <div className="mt-4 grid gap-4">
          <div className="card">
            <label className="label" htmlFor="di-req">Request</label>
            <input id="di-req" className="input" value={requestText}
              onChange={(e) => setRequestText(e.target.value)} />
            <div className="mt-2 flex flex-wrap gap-2">
              <div>
                <label className="label" htmlFor="di-module">
                  Module</label>
                <select id="di-module" className="input" value={module}
                  onChange={(e) => setModule(e.target.value)}>
                  {DESIGN_MODULES.map((m) => (
                    <option key={m} value={m}>{m}</option>))}
                </select>
              </div>
              <div>
                <label className="label" htmlFor="di-style">Style</label>
                <select id="di-style" className="input" value={style}
                  onChange={(e) => setStyle(e.target.value)}>
                  {DESIGN_STYLES.map((s) => (
                    <option key={s} value={s}>{s}</option>))}
                </select>
              </div>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <button className="btn-primary" disabled={busy}
                onClick={() => act(async () => {
                  const out = await designIntelligence.strategy(
                    { request: requestText, module, style });
                  setStrategy(out.strategy);
                  return "Strategy ready — approval is required "
                    + "before major code changes.";
                })}>Build strategy</button>
              <button className="btn-ghost"
                disabled={busy || readOnly}
                onClick={() => act(async () => {
                  const out = await designIntelligence.workflow(
                    { request: requestText, module, style });
                  setStrategy(out.workflow.strategy);
                  return `Workflow ${out.workflow.id} is `
                    + "awaiting your approval below.";
                })}>Start workflow (approval gate)</button>
            </div>
          </div>
          {strategy && (
            <div className="card">
              <div className="section-title">
                Strategy — {strategy.module} · {strategy.style}
              </div>
              <p><strong>Selected patterns:</strong>{" "}
                {strategy.selected_patterns
                  ?.map((p: any) => p.title).join(" · ")}</p>
              <p><strong>Layout:</strong></p>
              <ul>{strategy.layout_plan?.map((l: string) => (
                <li key={l}>• {l}</li>))}</ul>
              <p><strong>Risks:</strong></p>
              <ul>{strategy.risks?.map((r: string) => (
                <li key={r}>• {r}</li>))}</ul>
              <div className="section-title mt-3">
                Design brief for the Coding Agent</div>
              <pre style={{ whiteSpace: "pre-wrap",
                fontFamily: "var(--font-code)", fontSize: 12 }}>
                {strategy.design_brief}</pre>
            </div>
          )}
          <div className="card">
            <div className="section-title">Workflow runs</div>
            {workflows.length === 0
              ? <p style={{ color: "var(--muted)" }}>
                  No runs yet. Start one above; it stops at the
                  approval gate before any code change.</p>
              : workflows.map((w) => (
                <div key={w.id} className="py-2">
                  <strong>{w.request}</strong>{" "}
                  <span className="pill">{w.status}</span>
                  <div style={{ color: "var(--muted)" }}>
                    {w.steps?.map((s: any) =>
                      `${s.step}: ${s.status}`).join(" → ")}
                  </div>
                  {w.status === "awaiting-approval" && (
                    <div className="mt-1 flex gap-2">
                      <button className="btn-primary"
                        disabled={readOnly || busy}
                        onClick={() => act(async () => {
                          await designIntelligence.decideWorkflow(
                            w.id, "approve");
                          return "Approved. Hand the design brief "
                            + "to the Coding Agent; per-file accept "
                            + "still applies, nothing auto-deploys.";
                        })}>Approve</button>
                      <button className="btn-ghost"
                        disabled={readOnly || busy}
                        onClick={() => act(async () => {
                          await designIntelligence.decideWorkflow(
                            w.id, "reject");
                          return "Workflow rejected and stopped.";
                        })}>Reject</button>
                    </div>)}
                </div>))}
          </div>
        </div>
      )}

      {tab === "evaluations" && (
        <div className="mt-4 grid gap-4">
          {evaluations.length === 0
            ? <div className="card">No evaluations yet. Evaluate an
                implementation from the Analyze tab data or through
                an agent's Design Intelligence tool; outcomes feed
                back into pattern quality.</div>
            : evaluations.map((ev) => (
              <div key={ev.id} className="card">
                <strong>{ev.target}</strong>{" "}
                <span className="pill">
                  {ev.outcome || "no outcome"} · {ev.created}</span>
                <div className="mt-2"><Scores scores={ev.scores} /></div>
                <ul className="mt-2">
                  {(ev.defects ?? []).map((d: any, i: number) => (
                    <li key={i}>• [{d.severity}] {d.defect}{" "}
                      Fix: {d.fix}</li>))}
                </ul>
              </div>))}
        </div>
      )}

      {tab === "tokens" && (
        <div className="mt-4 grid gap-4"
          style={{ gridTemplateColumns:
            "repeat(auto-fit,minmax(260px,1fr))" }}>
          {(["light", "dark"] as const).map((mode) => (
            <div key={mode} className="card">
              <div className="section-title">{mode} theme</div>
              {Object.entries(DESIGN_TOKENS.color[mode])
                .map(([k, v]) => (
                  <div key={k} className="flex items-center gap-2 py-1">
                    <span style={{ width: 20, height: 20,
                      borderRadius: 4, background: v,
                      border: "1px solid var(--border)" }} />
                    <span>{k}</span>
                    <code style={{ marginLeft: "auto" }}>{v}</code>
                  </div>))}
            </div>))}
          <div className="card">
            <div className="section-title">Scales</div>
            <p>Spacing (4px base):{" "}
              {DESIGN_TOKENS.spacing.scale.join(", ")}</p>
            <p>Type: {Object.entries(DESIGN_TOKENS.typography.scale)
              .map(([k, v]) => `${k} ${v}px`).join(" · ")}</p>
            <p>Radius: {Object.entries(DESIGN_TOKENS.radius)
              .map(([k, v]) => `${k} ${v}`).join(" · ")}</p>
            <p>Breakpoints:{" "}
              {Object.entries(DESIGN_TOKENS.breakpoints)
                .map(([k, v]) => `${k} ${v}px`).join(" · ")}</p>
            <p>Animation: {DESIGN_TOKENS.animation.fast}/
              {DESIGN_TOKENS.animation.base}/
              {DESIGN_TOKENS.animation.slow}ms ·{" "}
              {DESIGN_TOKENS.animation.reducedMotion}</p>
          </div>
          <div className="card">
            <div className="section-title">Accessibility rules</div>
            <ul>{DESIGN_TOKENS.accessibility.rules.map((r) => (
              <li key={r}>• {r}</li>))}</ul>
          </div>
        </div>
      )}
    </div>
  );
}
