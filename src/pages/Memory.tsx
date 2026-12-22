import { useCallback, useEffect, useState } from "react";
import {
  MEMORY_KINDS, memory,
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
};

export default function Memory({ readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<"memories" | "review" | "settings">("memories");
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

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [list, review, meta] = await Promise.all([
        query.trim()
          ? memory.search(query.trim(), scopeFilter, kindFilter)
              .then((r) => { setMethod(r.method); return r.results; })
          : memory.list({
              scope: scopeFilter || undefined,
              kind: kindFilter || undefined,
              archived: showArchived,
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
  }, [query, scopeFilter, kindFilter, showArchived]);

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
    };
    try {
      const r = editingId
        ? await memory.update(editingId, payload)
        : await memory.add(payload, allowDuplicate);
      if (!r.saved && r.duplicate) {
        setDuplicate(r.suggestion ?? "This is already remembered.");
        return;
      }
      setNotice(`Memory “${r.memory.title}” saved.`);
      setDraft(emptyDraft); setEditingId(null);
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
    setDraft({
      title: m.title, content: m.content, scope: m.scope,
      kind: m.kind, tags: m.tags.join(", "),
    });
    setTab("memories");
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
          </p>
          <p className="mt-0.5 text-xs text-gray-500">
            {m.kind} · {m.scope} · {m.source}
            {m.confidence < 1 && ` · confidence ${Math.round(m.confidence * 100)}%`}
            {m.use_count > 0 && ` · used ${m.use_count}×`}
            {m.match && ` · match: ${m.match}`}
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
        Agent Memory — facts, preferences and decisions your agents
        remember across sessions. Stored locally in SQLite; recalled
        into runs when relevant. Secrets are refused.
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
        </p>
      )}

      <div className="mt-4 flex gap-2">
        {([["memories", "Memories"],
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
              {editingId ? "Edit memory" : "Add a memory"}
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
                  : editingId ? "Save changes" : "Remember this"}
              </button>
              {editingId && (
                <button className="btn-ghost"
                  onClick={() => { setEditingId(null); setDraft(emptyDraft); }}>
                  Cancel edit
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
