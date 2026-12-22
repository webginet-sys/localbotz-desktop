import { useCallback, useEffect, useState } from "react";
import {
  MEMORY_KINDS, MEMORY_TYPES, memory,
  type BenchmarkResult, type ConnectorProvider,
  type ConsolidationReport, type GraphEdge, type GraphEntity,
  type Memory as MemoryItem, type MemorySettings, type MemoryStats,
} from "../lib/memory";

/** Memory — LocalBotz Agent Memory. Local SQLite store: search,
 * add/edit/pin/archive/forget, Review queue for auto-captured
 * candidates, stats and settings. Nothing leaves this machine;
 * secrets are refused at save time. */

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

const emptyDraft = {
  title: "", content: "", scope: "user", kind: "fact", tags: "",
  memory_type: "", session_id: "", ttl_hours: "24",
};

export default function Memory({ readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<
    "memories" | "graph" | "consolidation" | "connectors" |
    "benchmark" | "review" | "settings">("memories");
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [candidates, setCandidates] = useState<MemoryItem[]>([]);
  const [stats, setStats] = useState<MemoryStats | null>(null);
  const [settings, setSettings] = useState<MemorySettings | null>(null);
  const [query, setQuery] = useState("");
  const [scopeFilter, setScopeFilter] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [showArchived, setShowArchived] = useState(false);
  const [method, setMethod] = useState("");
  const [draft, setDraft] = useState(emptyDraft);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [duplicate, setDuplicate] = useState<string>("");
  const [captureText, setCaptureText] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [asOf, setAsOf] = useState("");
  const [supersedingId, setSupersedingId] = useState<string | null>(null);
  const [graphEntities, setGraphEntities] = useState<GraphEntity[]>([]);
  const [graphEdges, setGraphEdges] = useState<GraphEdge[]>([]);
  const [selectedEntity, setSelectedEntity] = useState<GraphEntity | null>(null);
  const [entityMemories, setEntityMemories] = useState<MemoryItem[]>([]);
  const [consolidation, setConsolidation] =
    useState<ConsolidationReport | null>(null);
  const [connectors, setConnectors] = useState<ConnectorProvider[]>([]);
  const [connectorDrafts, setConnectorDrafts] =
    useState<Record<string, { base_url: string; api_key: string;
                              collection: string; agent_id: string }>>({});
  const [benchmark, setBenchmark] = useState<BenchmarkResult | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [list, review, meta] = await Promise.all([
        query.trim()
          ? memory.search(query.trim(), scopeFilter, kindFilter,
                          typeFilter, asOf)
              .then((r) => {
                setMethod(r.hybrid
                  ? `hybrid (${(r.signals ?? []).join(" + ")})`
                  : r.method);
                return r.results;
              })
          : memory.list({
              scope: scopeFilter || undefined,
              kind: kindFilter || undefined,
              archived: showArchived,
              type: typeFilter || undefined,
              asOf: asOf || undefined,
              superseded: Boolean(asOf),
            }).then((r) => { setMethod(""); return r.memories; }),
        memory.review(),
        memory.stats(),
      ]);
      setItems(list);
      setCandidates(review.candidates ?? []);
      setStats(meta.stats);
      setSettings(meta.settings);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [query, scopeFilter, kindFilter, showArchived, typeFilter, asOf]);

  useEffect(() => {
    const t = setTimeout(() => { void refresh(); }, query ? 300 : 0);
    return () => clearTimeout(t);
  }, [refresh, query]);

  const scopes = stats ? Object.keys(stats.by_scope) : ["user", "team"];

  const save = async (allowDuplicate = false) => {
    setBusy("save"); setError(""); setDuplicate("");
    const payload = {
      title: draft.title.trim(), content: draft.content.trim(),
      scope: draft.scope.trim() || "user", kind: draft.kind,
      tags: draft.tags.split(",").map((t) => t.trim()).filter(Boolean),
      ...(draft.memory_type
        ? { memory_type: draft.memory_type } : {}),
      ...(draft.memory_type === "working"
        ? { session_id: draft.session_id.trim(),
            ttl_seconds: Math.max(1, Number(draft.ttl_hours) || 24)
              * 3600 }
        : {}),
    };
    try {
      const r = supersedingId
        ? await memory.supersede(supersedingId, payload)
        : editingId
          ? await memory.update(editingId, payload)
          : await memory.add(payload, allowDuplicate);
      if (!r.saved && r.duplicate) {
        setDuplicate(r.suggestion ?? "This is already remembered.");
        return;
      }
      setNotice(supersedingId
        ? `Memory “${r.memory.title}” saved; the old fact is kept ` +
          "as history (search with an as-of date to see it)."
        : `Memory “${r.memory.title}” saved.`);
      setDraft(emptyDraft); setEditingId(null);
      setSupersedingId(null);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const act = async (label: string, fn: () => Promise<unknown>,
                     done: string) => {
    setBusy(label); setError("");
    try {
      await fn();
      setNotice(done);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const edit = (m: MemoryItem) => {
    setEditingId(m.id);
    setSupersedingId(null);
    setDraft({
      title: m.title, content: m.content, scope: m.scope,
      kind: m.kind, tags: m.tags.join(", "),
      memory_type: m.memory_type ?? "", session_id: m.session_id ?? "",
      ttl_hours: "24",
    });
    setTab("memories");
  };

  const supersede = (m: MemoryItem) => {
    setSupersedingId(m.id);
    setEditingId(null);
    setDraft({
      title: m.title, content: "", scope: m.scope, kind: m.kind,
      tags: m.tags.join(", "), memory_type: m.memory_type ?? "",
      session_id: "", ttl_hours: "24",
    });
    setNotice(`Write the new version of “${m.title}” — the old ` +
      "fact stays queryable as history.");
    setTab("memories");
  };

  const loadGraph = useCallback(async () => {
    try {
      const g = await memory.graph();
      setGraphEntities(g.entities ?? []);
      setGraphEdges(g.edges ?? []);
    } catch (e) { setError((e as Error).message); }
  }, []);

  const loadConnectors = useCallback(async () => {
    try {
      const c = await memory.connectors();
      setConnectors(c.providers ?? []);
      setConnectorDrafts(Object.fromEntries((c.providers ?? []).map(
        (provider) => [provider.id, {
          base_url: provider.base_url, api_key: "",
          collection: provider.collection,
          agent_id: provider.agent_id,
        }])));
    } catch (e) { setError((e as Error).message); }
  }, []);

  useEffect(() => {
    if (tab === "graph") void loadGraph();
    if (tab === "connectors") void loadConnectors();
    if (tab === "consolidation") {
      void memory.consolidation()
        .then((r) => setConsolidation(r.last))
        .catch((e) => setError((e as Error).message));
    }
  }, [tab, loadGraph, loadConnectors]);

  const pickEntity = async (entity: GraphEntity) => {
    setSelectedEntity(entity);
    try {
      const r = await memory.entityMemories(entity.id);
      setEntityMemories(r.memories ?? []);
    } catch (e) { setError((e as Error).message); }
  };

  const exportAll = async () => {
    const data = await memory.exportJson();
    const blob = new Blob([JSON.stringify(data, null, 2)],
      { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "localbotz-memories.json";
    a.click();
    URL.revokeObjectURL(url);
  };

  const importFile = async (file: File) => {
    setBusy("import"); setError("");
    try {
      const payload = JSON.parse(await file.text());
      const r = await memory.importJson(payload);
      setNotice(`Imported ${r.imported} memories ` +
        `(${r.duplicates} duplicates, ${r.skipped} skipped).`);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const card = (m: MemoryItem, review = false) => (
    <li key={m.id} className="card">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-sm font-semibold">
            {m.pinned && "📌 "}{m.title}
            {m.archived && <span className="ml-2 text-xs text-gray-400">archived</span>}
            {m.superseded_by && <span className="ml-2 text-xs text-amber-600">superseded</span>}
            {m.quarantined && <span className="ml-2 text-xs font-semibold text-red-600">⚠ integrity check failed — quarantined</span>}
          </p>
          <p className="mt-0.5 text-xs text-gray-500">
            {m.kind} · {m.memory_type ?? "semantic"} · {m.scope} · {m.source}
            {m.trust_level && ` · trust: ${m.trust_level}`}
            {m.confidence < 1 && ` · confidence ${Math.round(m.confidence * 100)}%`}
            {m.use_count > 0 && ` · used ${m.use_count}×`}
            {m.match && ` · match: ${m.match}`}
            {m.session_id && ` · session ${m.session_id}`}
            {m.expires_at && ` · expires ${m.expires_at.slice(0, 16).replace("T", " ")}`}
            {m.valid_from && ` · valid from ${m.valid_from.slice(0, 10)}`}
            {m.valid_until && ` until ${m.valid_until.slice(0, 10)}`}
            {m.reason && ` · ${m.reason}`}
          </p>
        </div>
        <div className="flex flex-wrap gap-1">
          {review ? (
            <>
              <button className="btn-primary" disabled={readOnly || busy === m.id}
                onClick={() => void act(m.id, () => memory.approveReview(m.id),
                  `Memory “${m.title}” approved and saved.`)}>
                Approve
              </button>
              <button className="btn-ghost" disabled={readOnly || busy === m.id}
                onClick={() => edit(m)}>Edit</button>
              <button className="btn-ghost" disabled={readOnly || busy === m.id}
                onClick={() => void act(m.id, () => memory.rejectReview(m.id),
                  "Candidate rejected.")}>
                Reject
              </button>
            </>
          ) : (
            <>
              <button className="btn-ghost" disabled={readOnly || busy === m.id}
                onClick={() => void act(m.id,
                  () => memory.update(m.id, { pinned: !m.pinned }),
                  m.pinned ? "Unpinned." : "Pinned — always recalled.")}>
                {m.pinned ? "Unpin" : "Pin"}
              </button>
              <button className="btn-ghost" disabled={readOnly}
                onClick={() => edit(m)}>Edit</button>
              {!m.superseded_by && (
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => supersede(m)}
                  title="Save a newer version; keep this as history">
                  Supersede
                </button>
              )}
              <button className="btn-ghost" disabled={readOnly || busy === m.id}
                onClick={() => void act(m.id,
                  () => memory.update(m.id, { archived: !m.archived }),
                  m.archived ? "Restored." : "Archived.")}>
                {m.archived ? "Restore" : "Archive"}
              </button>
              <button className="btn-ghost text-red-600"
                disabled={readOnly || busy === m.id}
                onClick={() => {
                  if (window.confirm(
                    `Forget “${m.title}” permanently? This cannot be undone.`)) {
                    void act(m.id, () => memory.forget(m.id),
                      "Forgotten permanently.");
                  }
                }}>
                Forget
              </button>
            </>
          )}
        </div>
      </div>
      <p className="mt-2 whitespace-pre-wrap text-sm">{m.content}</p>
      {m.explain && (
        <p className="mt-1 text-xs text-gray-400">
          score {m.explain.total.toFixed(3)}
          {([["vector", m.explain.vector], ["fts", m.explain.fts],
             ["keyword", m.explain.keyword], ["graph", m.explain.graph],
             ["recency", m.explain.recency], ["pin", m.explain.pinned],
             ["use", m.explain.use_count], ["trust", m.explain.trust],
            ] as const)
            .filter(([, v]) => v)
            .map(([name, v]) => ` · ${name} ${Number(v).toFixed(2)}`)
            .join("")}
        </p>
      )}
      {m.tags.length > 0 && (
        <p className="mt-2 flex flex-wrap gap-1">
          {m.tags.map((t) => (
            <span key={t}
              className="rounded-full bg-teal-50 px-2 py-0.5 text-xs text-teal-800 dark:bg-teal-950 dark:text-teal-200">
              {t}
            </span>
          ))}
        </p>
      )}
    </li>
  );

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">🧠 Memory</h1>
      <p className="page-sub">
        Advanced Agent Memory — episodic, semantic, procedural and
        working memories with hybrid search, a knowledge graph,
        temporal validity and consolidation. Stored locally in
        SQLite; recalled into runs when relevant. Secrets are
        refused, tampered rows are quarantined.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}{" "}
          <button className="underline" onClick={() => void refresh()}>Retry</button>
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {stats && (
        <div className="mt-4 grid gap-3 sm:grid-cols-4">
          {[
            [`${stats.active}`, "active memories"],
            [`${stats.pinned}`, "pinned"],
            [`${stats.review_pending}`, "waiting for review"],
            [stats.fts5 ? "FTS5" : "Keyword", "search index"],
          ].map(([value, label]) => (
            <div key={label} className="card text-center">
              <p className="text-xl font-bold">{value}</p>
              <p className="text-xs text-gray-500">{label}</p>
            </div>
          ))}
        </div>
      )}
      {stats && (
        <p className="mt-2 text-xs text-gray-500">
          By kind: {Object.entries(stats.by_kind)
            .map(([k, v]) => `${k} ${v}`).join(" · ") || "—"}
          {"  |  "}By scope: {Object.entries(stats.by_scope)
            .map(([k, v]) => `${k} ${v}`).join(" · ") || "—"}
          {stats.by_type && (
            <>{"  |  "}By type: {Object.entries(stats.by_type)
              .map(([k, v]) => `${k} ${v}`).join(" · ")}</>
          )}
          {stats.entities !== undefined && (
            <>{"  |  "}Graph: {stats.entities} entities, {stats.edges ?? 0} edges</>
          )}
          {!!stats.quarantined && (
            <span className="font-semibold text-red-600">
              {"  |  "}{stats.quarantined} quarantined (integrity)
            </span>
          )}
        </p>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        {([["memories", "Memories"],
           ["graph", "Graph"],
           ["consolidation", "Consolidation"],
           ["connectors", "Connectors"],
           ["benchmark", "Benchmark"],
           ["review", `Review queue (${candidates.length})`],
           ["settings", "Settings"]] as const).map(([id, label]) => (
          <button key={id}
            className={tab === id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>

      {tab === "memories" && (
        <>
          <div className="card mt-4">
            <h2 className="section-title">
              {supersedingId ? "Supersede memory (new version)"
                : editingId ? "Edit memory" : "Add a memory"}
            </h2>
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <input className={inputCls} value={draft.title}
                placeholder="Title — e.g. Prefers short answers"
                aria-label="Memory title" disabled={readOnly}
                onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
              <div className="grid grid-cols-2 gap-3">
                <select className={inputCls} value={draft.kind}
                  aria-label="Memory kind" disabled={readOnly}
                  onChange={(e) => setDraft({ ...draft, kind: e.target.value })}>
                  {MEMORY_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
                </select>
                <input className={inputCls} value={draft.scope}
                  placeholder="user / team / agent:Name / project:Name"
                  aria-label="Memory scope" disabled={readOnly}
                  onChange={(e) => setDraft({ ...draft, scope: e.target.value })} />
              </div>
            </div>
            <textarea className={`${inputCls} mt-3 min-h-24`} value={draft.content}
              placeholder="What should agents remember? One clear fact per memory works best."
              aria-label="Memory content" disabled={readOnly}
              onChange={(e) => setDraft({ ...draft, content: e.target.value })} />
            <div className="mt-3 grid gap-3 sm:grid-cols-3">
              <select className={inputCls} value={draft.memory_type}
                aria-label="Memory type" disabled={readOnly}
                onChange={(e) => setDraft({ ...draft, memory_type: e.target.value })}>
                <option value="">type: auto from kind</option>
                {MEMORY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
              </select>
              {draft.memory_type === "working" && (
                <>
                  <input className={inputCls} value={draft.session_id}
                    placeholder="Session id (required)"
                    aria-label="Working memory session" disabled={readOnly}
                    onChange={(e) => setDraft({ ...draft, session_id: e.target.value })} />
                  <input className={inputCls} type="number" min={1}
                    value={draft.ttl_hours} aria-label="TTL hours"
                    placeholder="TTL hours" disabled={readOnly}
                    onChange={(e) => setDraft({ ...draft, ttl_hours: e.target.value })} />
                </>
              )}
            </div>
            {draft.memory_type === "working" && (
              <p className="mt-1 text-xs text-gray-500">
                Working memory is short-lived scratch space for one
                session and expires automatically after the TTL.
              </p>
            )}
            <input className={`${inputCls} mt-3`} value={draft.tags}
              placeholder="Tags, comma separated"
              aria-label="Memory tags" disabled={readOnly}
              onChange={(e) => setDraft({ ...draft, tags: e.target.value })} />
            {duplicate && (
              <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
                {duplicate}{" "}
                <button className="underline" disabled={readOnly}
                  onClick={() => void save(true)}>
                  Save anyway
                </button>
              </p>
            )}
            <div className="mt-3 flex gap-2">
              <button className="btn-primary"
                disabled={readOnly || busy === "save"}
                onClick={() => void save()}>
                {busy === "save" ? "Saving…"
                  : supersedingId ? "Save new version"
                  : editingId ? "Save changes" : "Remember this"}
              </button>
              {(editingId || supersedingId) && (
                <button className="btn-ghost"
                  onClick={() => {
                    setEditingId(null); setSupersedingId(null);
                    setDraft(emptyDraft);
                  }}>
                  Cancel
                </button>
              )}
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <input className={`${inputCls} max-w-sm`} value={query}
              placeholder="Search memories…" aria-label="Search memories"
              onChange={(e) => setQuery(e.target.value)} />
            <select className={`${inputCls} max-w-44`} value={scopeFilter}
              aria-label="Filter by scope"
              onChange={(e) => setScopeFilter(e.target.value)}>
              <option value="">All scopes</option>
              {scopes.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <select className={`${inputCls} max-w-44`} value={kindFilter}
              aria-label="Filter by kind"
              onChange={(e) => setKindFilter(e.target.value)}>
              <option value="">All kinds</option>
              {MEMORY_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            <select className={`${inputCls} max-w-44`} value={typeFilter}
              aria-label="Filter by memory type"
              onChange={(e) => setTypeFilter(e.target.value)}>
              <option value="">All types</option>
              {MEMORY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <label className="flex items-center gap-1 text-sm">
              as of
              <input type="date" className={`${inputCls} max-w-40`}
                value={asOf} aria-label="As-of date"
                onChange={(e) => setAsOf(e.target.value)} />
            </label>
            <label className="flex items-center gap-1 text-sm">
              <input type="checkbox" checked={showArchived}
                onChange={(e) => setShowArchived(e.target.checked)} />
              Archived
            </label>
            <span className="ml-auto flex gap-2">
              <button className="btn-ghost" onClick={() => void exportAll()}>
                Export JSON
              </button>
              <label className="btn-ghost cursor-pointer">
                Import JSON
                <input type="file" accept=".json,application/json" className="hidden"
                  disabled={readOnly || busy === "import"}
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) void importFile(f);
                    e.target.value = "";
                  }} />
              </label>
            </span>
          </div>
          {method && (
            <p className="mt-2 text-xs text-gray-500">
              Search method: {method}
              {method === "semantic"
                ? " (embedding similarity)"
                : method === "fts" ? " (full-text ranking)" : ""}
            </p>
          )}
          {loading && items.length === 0 ? (
            <p className="mt-4 text-sm text-gray-500">Loading memories…</p>
          ) : items.length === 0 ? (
            <p className="mt-4 text-sm text-gray-500">
              {query ? "No memories match that search."
                : "No memories yet — add your first one above."}
            </p>
          ) : (
            <ul className="mt-4 grid gap-3">{items.map((m) => card(m))}</ul>
          )}
        </>
      )}

      {tab === "graph" && (
        <div className="mt-4 grid gap-4 lg:grid-cols-3">
          <div className="card lg:col-span-2">
            <h2 className="section-title">Knowledge graph</h2>
            <p className="mt-1 text-xs text-gray-500">
              Entities and relations extracted when memories are
              saved. Click an entity to see its memories.
            </p>
            {graphEntities.length === 0 ? (
              <p className="mt-3 text-sm text-gray-500">
                No entities yet — add memories mentioning people,
                projects or places.
              </p>
            ) : (
              <svg viewBox="0 0 640 420" className="mt-2 w-full"
                role="img" aria-label="Memory knowledge graph">
                {graphEdges.map((edge) => {
                  const pos = (id: string) => {
                    const i = graphEntities.findIndex((e) => e.id === id);
                    const angle = (2 * Math.PI * Math.max(i, 0)) /
                      Math.max(graphEntities.length, 1);
                    return [320 + 240 * Math.cos(angle),
                            210 + 160 * Math.sin(angle)] as const;
                  };
                  const [x1, y1] = pos(edge.src_entity_id);
                  const [x2, y2] = pos(edge.dst_entity_id);
                  return (
                    <g key={edge.id}>
                      <line x1={x1} y1={y1} x2={x2} y2={y2}
                        stroke="currentColor" strokeOpacity={0.25} />
                      <title>{`${edge.src_name ?? ""} ${edge.relation} ${edge.dst_name ?? ""}`}</title>
                    </g>
                  );
                })}
                {graphEntities.map((entity, i) => {
                  const angle = (2 * Math.PI * i) /
                    Math.max(graphEntities.length, 1);
                  const x = 320 + 240 * Math.cos(angle);
                  const y = 210 + 160 * Math.sin(angle);
                  const selected = selectedEntity?.id === entity.id;
                  return (
                    <g key={entity.id} className="cursor-pointer"
                      onClick={() => void pickEntity(entity)}>
                      <circle cx={x} cy={y}
                        r={10 + Math.min(10, entity.mention_count * 2)}
                        className={selected
                          ? "fill-teal-500" : "fill-teal-200 dark:fill-teal-800"}
                        stroke="currentColor" strokeOpacity={0.3} />
                      <text x={x} y={y - 16} textAnchor="middle"
                        className="fill-current text-[11px]">
                        {entity.name}
                      </text>
                      <title>{`${entity.name} (${entity.type}, ${entity.scope})`}</title>
                    </g>
                  );
                })}
              </svg>
            )}
            {graphEdges.length > 0 && (
              <p className="mt-2 text-xs text-gray-500">
                {graphEdges.slice(0, 12).map((e) =>
                  `${e.src_name} —${e.relation}→ ${e.dst_name}`)
                  .join(" · ")}
              </p>
            )}
          </div>
          <div className="card">
            <h2 className="section-title">
              {selectedEntity
                ? `${selectedEntity.name} (${selectedEntity.type})`
                : "Entity memories"}
            </h2>
            {!selectedEntity ? (
              <p className="mt-2 text-sm text-gray-500">
                Click a node in the graph.
              </p>
            ) : entityMemories.length === 0 ? (
              <p className="mt-2 text-sm text-gray-500">
                No current memories mention this entity.
              </p>
            ) : (
              <ul className="mt-2 grid gap-2">
                {entityMemories.map((m) => (
                  <li key={m.id} className="text-sm">
                    <strong>{m.title}</strong>
                    <span className="text-gray-500">
                      {" "}· {m.kind}/{m.scope}
                    </span>
                    <p className="text-gray-600 dark:text-gray-300">
                      {m.content}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {tab === "consolidation" && (
        <div className="card mt-4">
          <h2 className="section-title">Consolidation</h2>
          <p className="mt-1 text-sm text-gray-500">
            Dedupes exact copies, merges near-duplicates, proposes
            summaries of old episodic memories, archives stale
            unused memories, and flags conflicts (same subject,
            different value) into the Review queue. Dry-run first —
            nothing changes until you apply.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button className="btn-primary" disabled={busy === "consolidate"}
              onClick={() => void act("consolidate", async () => {
                setConsolidation(await memory.consolidate(true));
              }, "Dry run complete — review the report, then apply.")}>
              Dry run
            </button>
            <button className="btn-ghost"
              disabled={readOnly || busy === "consolidate"}
              onClick={() => {
                if (window.confirm(
                  "Apply consolidation? Duplicates/stale memories " +
                  "are archived (not deleted); summaries and " +
                  "conflicts go to the Review queue.")) {
                  void act("consolidate", async () => {
                    setConsolidation(await memory.consolidate(false));
                  }, "Consolidation applied.");
                }
              }}>
              Apply
            </button>
            {settings && (
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox"
                  checked={Boolean(settings.consolidation_nightly)}
                  disabled={readOnly}
                  onChange={(e) => void act("settings",
                    () => memory.updateSettings({
                      consolidation_nightly: e.target.checked }),
                    "Nightly consolidation setting saved.")} />
                Run nightly (at {settings.consolidation_hour ?? 3}:00 UTC)
              </label>
            )}
          </div>
          {consolidation ? (
            <div className="mt-4">
              <p className="text-sm">
                {consolidation.dry_run ? "Dry run" : "Applied"} ·{" "}
                {consolidation.at?.slice(0, 16).replace("T", " ")} ·{" "}
                examined {consolidation.examined} ·{" "}
                {consolidation.actions.length} action(s)
                {Object.entries(consolidation.counts).map(
                  ([k, v]) => ` · ${k}: ${v}`).join("")}
                {consolidation.proposals_queued !== undefined &&
                  ` · ${consolidation.proposals_queued} proposal(s) queued for review`}
              </p>
              {consolidation.actions.length === 0 ? (
                <p className="mt-2 text-sm text-gray-500">
                  Nothing to tidy — the store is already clean.
                </p>
              ) : (
                <ul className="mt-2 grid gap-1 text-sm">
                  {consolidation.actions.map((action, i) => (
                    <li key={i}>
                      <span className="rounded bg-teal-50 px-1.5 py-0.5 text-xs text-teal-800 dark:bg-teal-950 dark:text-teal-200">
                        {action.type}
                      </span>{" "}
                      {action.detail ?? action.title ?? action.subject}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ) : (
            <p className="mt-3 text-sm text-gray-500">
              No consolidation run yet.
            </p>
          )}
        </div>
      )}

      {tab === "connectors" && (
        <div className="mt-4">
          <p className="text-sm text-gray-500">
            Optional mirrors/importers. Local SQLite stays the
            default and source of truth — nothing is sent anywhere
            until you configure a connector and press push. Keys go
            to the LocalBotz secret store, never into config files,
            and are never shown again. Self-hosted endpoints work:
            point the base URL at your own server.
          </p>
          <div className="mt-3 grid gap-3 md:grid-cols-2">
            {connectors.map((provider) => {
              const draft = connectorDrafts[provider.id] ?? {
                base_url: provider.base_url, api_key: "",
                collection: provider.collection,
                agent_id: provider.agent_id,
              };
              const setDraft = (patch: Partial<typeof draft>) =>
                setConnectorDrafts((all) => ({
                  ...all, [provider.id]: { ...draft, ...patch },
                }));
              return (
                <div key={provider.id} className="card">
                  <p className="text-sm font-semibold">
                    {provider.label}
                    {provider.enabled &&
                      <span className="ml-2 text-xs text-teal-600">enabled</span>}
                    {provider.key_saved &&
                      <span className="ml-2 text-xs text-gray-400">key saved</span>}
                  </p>
                  <p className="mt-0.5 text-xs text-gray-500">
                    {provider.note}
                    {provider.needs_vectors &&
                      " Push needs embeddings on your memories."}
                  </p>
                  <input className={`${inputCls} mt-2`}
                    value={draft.base_url} disabled={readOnly}
                    aria-label={`${provider.label} base URL`}
                    onChange={(e) => setDraft({ base_url: e.target.value })} />
                  <div className="mt-2 grid grid-cols-2 gap-2">
                    <input className={inputCls} value={draft.collection}
                      placeholder="collection / dataset"
                      aria-label={`${provider.label} collection`}
                      disabled={readOnly}
                      onChange={(e) => setDraft({ collection: e.target.value })} />
                    <input className={inputCls} type="password"
                      value={draft.api_key} autoComplete="off"
                      placeholder={provider.key_saved
                        ? "key saved — paste to replace"
                        : "API key (secret store)"}
                      aria-label={`${provider.label} API key`}
                      disabled={readOnly}
                      onChange={(e) => setDraft({ api_key: e.target.value })} />
                  </div>
                  {provider.id === "letta" && (
                    <input className={`${inputCls} mt-2`}
                      value={draft.agent_id} placeholder="Letta agent_id"
                      aria-label="Letta agent id" disabled={readOnly}
                      onChange={(e) => setDraft({ agent_id: e.target.value })} />
                  )}
                  <div className="mt-2 flex flex-wrap gap-1">
                    <button className="btn-primary"
                      disabled={readOnly || busy === provider.id}
                      onClick={() => void act(provider.id, async () => {
                        await memory.configureConnector(provider.id, {
                          base_url: draft.base_url,
                          collection: draft.collection,
                          agent_id: draft.agent_id,
                          enabled: true,
                          ...(draft.api_key
                            ? { api_key: draft.api_key } : {}),
                        });
                        await loadConnectors();
                      }, `${provider.label} configured.`)}>
                      Save
                    </button>
                    <button className="btn-ghost" disabled={busy === provider.id}
                      onClick={() => void act(provider.id, async () => {
                        const r = await memory.testConnector(provider.id);
                        if (!r.ok) throw new Error(r.error ?? "Test failed");
                        await loadConnectors();
                      }, `${provider.label} connection OK.`)}>
                      Test
                    </button>
                    <button className="btn-ghost"
                      disabled={readOnly || busy === provider.id}
                      onClick={() => void act(provider.id, async () => {
                        const r = await memory.syncConnector(
                          provider.id, "push");
                        await loadConnectors();
                        return r;
                      }, `Pushed memories to ${provider.label}.`)}>
                      Push
                    </button>
                    <button className="btn-ghost"
                      disabled={readOnly || busy === provider.id}
                      onClick={() => void act(provider.id, async () => {
                        const r = await memory.syncConnector(
                          provider.id, "pull");
                        await loadConnectors();
                        return r;
                      }, `Pulled from ${provider.label} into the Review queue.`)}>
                      Pull to review
                    </button>
                  </div>
                  {provider.last_status && (
                    <p className="mt-2 text-xs text-gray-400">
                      Last: {provider.last_status}
                      {provider.last_sync &&
                        ` (${provider.last_sync.slice(0, 16).replace("T", " ")})`}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {tab === "benchmark" && (
        <div className="card mt-4">
          <h2 className="section-title">Recall benchmark</h2>
          <p className="mt-1 text-sm text-gray-500">
            Seeds sample memories into a throwaway store (your real
            memories are untouched) and measures hit rate@5 and
            search latency for the built-in query set.
          </p>
          <button className="btn-primary mt-3"
            disabled={busy === "benchmark"}
            onClick={() => void act("benchmark", async () => {
              setBenchmark(await memory.benchmark(5));
            }, "Benchmark complete.")}>
            {busy === "benchmark" ? "Running…" : "Run benchmark"}
          </button>
          {benchmark && (
            <div className="mt-4">
              <div className="grid gap-3 sm:grid-cols-4">
                {[
                  [`${Math.round(benchmark.hit_rate_at_k * 100)}%`,
                   `hit rate@${benchmark.k}`],
                  [`${benchmark.hits}/${benchmark.total}`, "hits"],
                  [`${benchmark.mean_latency_ms} ms`, "mean latency"],
                  [benchmark.mrr.toFixed(2), "MRR"],
                ].map(([value, label]) => (
                  <div key={label} className="card text-center">
                    <p className="text-xl font-bold">{value}</p>
                    <p className="text-xs text-gray-500">{label}</p>
                  </div>
                ))}
              </div>
              <table className="mt-3 w-full text-left text-sm">
                <thead>
                  <tr className="text-xs text-gray-500">
                    <th className="py-1">Query</th><th>Expected</th>
                    <th>Rank</th><th>Latency</th><th>Method</th>
                  </tr>
                </thead>
                <tbody>
                  {benchmark.cases.map((c) => (
                    <tr key={c.query}
                      className="border-t border-gray-200 dark:border-slate-700">
                      <td className="py-1">{c.query}</td>
                      <td>{c.expected_title}</td>
                      <td>{c.hit ? `#${c.rank}` : "miss"}</td>
                      <td>{c.latency_ms} ms</td>
                      <td>{c.method}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === "review" && (
        <>
          <p className="mt-4 text-sm text-gray-500">
            Auto-captured candidates wait here. Approve to save, edit
            first if needed, or reject. Nothing is remembered without
            your approval.
          </p>
          <div className="card mt-3">
            <h2 className="section-title">Capture from a conversation</h2>
            <textarea className={`${inputCls} mt-3 min-h-24`} value={captureText}
              placeholder="Paste a chat transcript — hub-cheap extracts candidate memories for review."
              aria-label="Transcript to capture from" disabled={readOnly}
              onChange={(e) => setCaptureText(e.target.value)} />
            <button className="btn-primary mt-3"
              disabled={readOnly || busy === "capture" || !captureText.trim()}
              onClick={() => void act("capture", async () => {
                const r = await memory.capture(captureText);
                setCaptureText("");
                return r;
              }, "Candidates queued for review below.")}>
              {busy === "capture" ? "Extracting…" : "Extract candidates"}
            </button>
          </div>
          {candidates.length === 0 ? (
            <p className="mt-4 text-sm text-gray-500">
              Review queue is empty.
            </p>
          ) : (
            <ul className="mt-4 grid gap-3">
              {candidates.map((m) => card(m, true))}
            </ul>
          )}
        </>
      )}

      {tab === "settings" && settings && (
        <div className="card mt-4 grid gap-4">
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" checked={settings.recall}
              disabled={readOnly}
              onChange={(e) => void act("settings",
                () => memory.updateSettings({ recall: e.target.checked }),
                "Recall setting saved.")} />
            <span><strong>Recall in runs</strong> — inject relevant
              memories into agent/team system prompts and show which
              were used.</span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" checked={settings.auto_capture}
              disabled={readOnly}
              onChange={(e) => void act("settings",
                () => memory.updateSettings({ auto_capture: e.target.checked }),
                "Auto-capture setting saved.")} />
            <span><strong>Auto-capture</strong> — after Team Chat runs,
              extract candidate memories with hub-cheap into the Review
              queue (never saved without approval).</span>
          </label>
          <div>
            <label className="text-sm font-medium" htmlFor="mem-embed">
              Embedding model (optional, semantic search)
            </label>
            <input id="mem-embed" className={`${inputCls} mt-1 max-w-md`}
              defaultValue={settings.embedding_model} disabled={readOnly}
              placeholder="e.g. text-embedding-3-small — blank = full-text only"
              onBlur={(e) => {
                if (e.target.value.trim() !== settings.embedding_model) {
                  void act("settings",
                    () => memory.updateSettings({
                      embedding_model: e.target.value.trim() }),
                    "Embedding model saved. New memories will be embedded.");
                }
              }} />
            <p className="mt-1 text-xs text-gray-500">
              Uses the hub OpenAI-compatible /v1/embeddings route with
              your own provider key. Without it, search is local
              full-text — no cloud needed.
            </p>
          </div>
          <div>
            <label className="text-sm font-medium" htmlFor="mem-limit">
              Memories recalled per run
            </label>
            <input id="mem-limit" type="number" min={1} max={20}
              className={`${inputCls} mt-1 max-w-28`}
              defaultValue={settings.recall_limit} disabled={readOnly}
              onBlur={(e) => void act("settings",
                () => memory.updateSettings({
                  recall_limit: Number(e.target.value) || 5 }),
                "Recall limit saved.")} />
          </div>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox"
              checked={Boolean(settings.consolidation_nightly)}
              disabled={readOnly}
              onChange={(e) => void act("settings",
                () => memory.updateSettings({
                  consolidation_nightly: e.target.checked }),
                "Nightly consolidation setting saved.")} />
            <span><strong>Nightly consolidation</strong> — dedupe,
              merge, summarize and archive stale memories once a
              day at {settings.consolidation_hour ?? 3}:00 UTC.
              Summaries/conflicts still wait in Review.</span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox"
              checked={Boolean(settings.graph_model_extraction)}
              disabled={readOnly}
              onChange={(e) => void act("settings",
                () => memory.updateSettings({
                  graph_model_extraction: e.target.checked }),
                "Graph extraction setting saved.")} />
            <span><strong>Model-assisted graph extraction</strong> —
              also ask hub-cheap for entities/relations on save
              (rule-based extraction always runs; model failures
              fall back to rules).</span>
          </label>
          <div>
            <label className="text-sm font-medium" htmlFor="mem-ttl">
              Working-memory TTL (hours)
            </label>
            <input id="mem-ttl" type="number" min={1} max={720}
              className={`${inputCls} mt-1 max-w-28`}
              defaultValue={settings.working_ttl_hours ?? 24}
              disabled={readOnly}
              onBlur={(e) => void act("settings",
                () => memory.updateSettings({
                  working_ttl_hours: Number(e.target.value) || 24 }),
                "Working TTL saved.")} />
          </div>
          {readOnly && (
            <p className="text-xs text-gray-500">
              Read-only mode — activate a licence to change memory.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
