import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { planner, download, fileToB64, SLASH, renderInline, Block, Page, PageSummary, Prop, DbView, Row } from "../lib/planner";

const uid = () => Math.random().toString(16).slice(2, 10);
const VIEW_TYPES = ["table", "board", "list", "gallery", "calendar", "timeline", "chart", "form", "feed"];
const PROP_TYPES = ["text", "number", "select", "multi", "status", "date", "checkbox", "url", "email", "phone", "person", "formula", "relation", "rollup", "button"];

export default function Planner({ readOnly }: { readOnly?: boolean }) {
  const [ov, setOv] = useState<any>(null);
  const [page, setPage] = useState<Page | null>(null);
  const [meta, setMeta] = useState<any>({});
  const [db, setDb] = useState<any>(null);
  const [viewId, setViewId] = useState<string>("");
  const [err, setErr] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<PageSummary[]>([]);
  const [aiOpen, setAiOpen] = useState(false);
  const [aiPrompt, setAiPrompt] = useState("");
  const [proposal, setProposal] = useState<any>(null);
  const [showTrash, setShowTrash] = useState(false);
  const [comment, setComment] = useState("");
  const [filterProp, setFilterProp] = useState("");
  const [filterVal, setFilterVal] = useState("");
  const [sortProp, setSortProp] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);

  const loadOv = useCallback(async () => {
    try { setOv(await planner.overview()); } catch (e: any) { setErr(e.message); }
  }, []);
  const open = useCallback(async (id: string) => {
    try {
      const r = await planner.page(id);
      setPage(r.page); setMeta(r); setDb(null); setProposal(null);
      if (r.page.kind === "database") {
        const q = await planner.queryDb(id);
        setDb(q); setViewId(q.views[0]?.id || "");
      }
    } catch (e: any) { setErr(e.message); }
  }, []);
  useEffect(() => { loadOv(); }, [loadOv]);
  useEffect(() => {
    if (ov?.pages?.length && !page) {
      const first = ov.pages.find((p: any) => p.title === "Content plan") || ov.pages[0];
      open(first.id);
    }
  }, [ov]); // eslint-disable-line
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "p") { e.preventDefault(); setSearchOpen(true); }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "j") { e.preventDefault(); setAiOpen(true); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    if (!searchOpen) return;
    planner.search(query).then((r) => setResults(r.results)).catch(() => {});
  }, [query, searchOpen]);

  const saveBlocks = async (blocks: Block[]) => {
    if (!page) return;
    setPage({ ...page, data: { ...page.data, blocks } });
    await planner.update({ id: page.id, blocks }).catch((e) => setErr(e.message));
  };
  const refreshDb = async (view?: any) => {
    if (!page) return;
    setDb(await planner.queryDb(page.id, view));
  };
  const currentView: DbView | undefined = db?.views?.find((v: DbView) => v.id === viewId) || db?.views?.[0];

  const tree = (parent: string | null, depth: number): any[] =>
    (ov?.pages || []).filter((p: PageSummary) => (p.parent_id || null) === parent && p.kind !== "row")
      .map((p: PageSummary) => (
        <div key={p.id}>
          <div className="lb-tree" style={{ paddingLeft: 8 + depth * 16, fontWeight: page?.id === p.id ? 700 : 400 }}
            onClick={() => open(p.id)}>
            {p.icon} {p.title}
            <button title="Add sub-page" onClick={async (e) => { e.stopPropagation(); const r = await planner.create({ title: "Untitled", parent_id: p.id }); await loadOv(); open(r.page.id); }}>+</button>
          </div>
          {tree(p.id, depth + 1)}
        </div>
      ));

  const doExport = async (format: string) => {
    try {
      const r = await planner.exportData(format, page?.id);
      download(r.filename, r.content, r.mime);
      if (r.note) setErr(r.note);
    } catch (e: any) { setErr(e.message); }
  };
  const doImport = async (file: File) => {
    try {
      const r = await planner.importFile(file.name, await fileToB64(file));
      await loadOv();
      if (r.created[0]) open(r.created[0].id);
    } catch (e: any) { setErr(e.message); }
  };

  if (!ov) return <div className="card">Loading Planner… {err}</div>;
  const toc = (page?.data.blocks || []).filter((b) => ["h1", "h2", "h3"].includes(b.type));

  return (
    <div style={{ display: "flex", gap: 16, alignItems: "flex-start" }}>
      <style>{`.lb-tree{cursor:pointer;padding:4px 6px;border-radius:6px;display:flex;justify-content:space-between}
      .lb-tree:hover{background:var(--surface2,#eef2ef)} .lb-link{color:#0a7a5c}
      .lb-block{width:100%;border:none;background:transparent;font:inherit;padding:3px 6px;outline:none}
      .lb-block:focus{background:var(--surface2,#f3f6f4);border-radius:6px}`}</style>
      <aside className="card" style={{ width: 250, flexShrink: 0, position: "sticky", top: 12 }}>
        <h3>📒 Planner</h3>
        <button onClick={() => setSearchOpen(true)}>🔍 Search (Ctrl+P)</button>{" "}
        <button onClick={() => setAiOpen(true)}>✨ AI (Ctrl+J)</button>
        <h4>⭐ Favorites</h4>
        {ov.favorites.map((p: any) => <div key={p.id} className="lb-tree" onClick={() => open(p.id)}>{p.icon} {p.title}</div>)}
        <h4>🕘 Recent</h4>
        {ov.recent.slice(0, 5).map((p: any) => <div key={p.id} className="lb-tree" onClick={() => open(p.id)}>{p.icon} {p.title}</div>)}
        <h4>Pages</h4>
        {tree(null, 0)}
        <p>
          <button disabled={readOnly} onClick={async () => { const r = await planner.create({ title: "Untitled" }); await loadOv(); open(r.page.id); }}>+ Page</button>{" "}
          <button disabled={readOnly} onClick={async () => { const r = await planner.create({ title: "New database", kind: "database", icon: "🗂️" }); await loadOv(); open(r.page.id); }}>+ Database</button>
        </p>
        <h4>Templates</h4>
        {ov.templates.map((t: any) => (
          <div key={t.id} className="lb-tree" onClick={async () => { const r = await planner.create({ title: "Untitled", template: t.id }); await loadOv(); open(r.page.id); }}>{t.icon} {t.name}</div>
        ))}
        <h4>Import / Export</h4>
        <input ref={fileRef} type="file" hidden accept=".md,.markdown,.txt,.html,.htm,.csv,.tsv,.docx,.zip"
          onChange={(e) => e.target.files?.[0] && doImport(e.target.files[0])} />
        <button onClick={() => fileRef.current?.click()}>⬆ Import</button>
        <p style={{ fontSize: 12 }}>Markdown, HTML, CSV/TSV, Word, Notion zip, Obsidian zip.</p>
        {["markdown", "html", "pdf", "csv", "portable", "backup"].map((f) => (
          <button key={f} onClick={() => doExport(f)} style={{ margin: 2 }}>
            {f === "portable" ? "One-file notebook" : f === "backup" ? "Backup" : `Export ${f.toUpperCase()}`}
          </button>
        ))}
        <h4><button onClick={() => setShowTrash(!showTrash)}>🗑 Trash (30 days)</button></h4>
        {showTrash && ov.trash.map((p: any) => (
          <div key={p.id} className="lb-tree">{p.icon} {p.title}
            <span><button onClick={async () => { await planner.trash(p.id, true); loadOv(); }}>Restore</button>
            <button onClick={async () => { await planner.deleteForever(p.id); loadOv(); }}>Delete</button></span></div>
        ))}
      </aside>

      <main style={{ flex: 1, minWidth: 0 }}>
        {err && <div className="card" role="alert">{err} <button onClick={() => setErr("")}>✕</button></div>}
        {page && (
          <>
            <div style={{ fontSize: 13, opacity: 0.8 }}>
              {(meta.breadcrumbs || []).map((b: any, i: number) => (
                <span key={b.id}>{i > 0 && " / "}<a href="#" onClick={(e) => { e.preventDefault(); open(b.id); }}>{b.icon} {b.title}</a></span>
              ))}
            </div>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input value={page.icon} style={{ width: 44, fontSize: 24 }} disabled={readOnly}
                onChange={(e) => setPage({ ...page, icon: e.target.value })}
                onBlur={() => planner.update({ id: page.id, icon: page.icon }).then(loadOv)} />
              <input value={page.title} style={{ fontSize: 28, fontWeight: 700, flex: 1, border: "none", background: "transparent" }} disabled={readOnly}
                onChange={(e) => setPage({ ...page, title: e.target.value })}
                onBlur={() => planner.update({ id: page.id, title: page.title }).then(loadOv)} />
              <button onClick={async () => { await planner.update({ id: page.id, favorite: !page.favorite }); setPage({ ...page, favorite: !page.favorite }); loadOv(); }}>
                {page.favorite ? "★" : "☆"}</button>
              <button disabled={readOnly} onClick={async () => { await planner.trash(page.id); setPage(null); loadOv(); }}>🗑</button>
            </div>

            {toc.length > 0 && <div className="card"><strong>Contents</strong>{toc.map((b) => <div key={b.id} style={{ paddingLeft: b.type === "h1" ? 0 : 14 }}>{b.text}</div>)}</div>}

            <BlockEditor blocks={page.data.blocks || []} readOnly={!!readOnly} onChange={saveBlocks} />

            {page.kind === "database" && db && (
              <DatabaseView db={db} view={currentView} page={page} readOnly={!!readOnly}
                onView={setViewId} refresh={refreshDb} open={open}
                filterProp={filterProp} setFilterProp={setFilterProp}
                filterVal={filterVal} setFilterVal={setFilterVal}
                sortProp={sortProp} setSortProp={setSortProp}
                reloadPage={() => open(page.id)} setErr={setErr} />
            )}

            {(meta.backlinks || []).length > 0 && (
              <div className="card"><strong>↩ Backlinks</strong>
                {meta.backlinks.map((b: any) => <div key={b.id} className="lb-tree" onClick={() => open(b.id)}>{b.icon} {b.title}</div>)}
              </div>
            )}
            <div className="card">
              <strong>💬 Comments</strong>
              {(meta.comments || []).map((c: any) => (
                <div key={c.id} style={{ opacity: c.resolved ? 0.5 : 1 }}>{c.author}: {c.text}
                  {!c.resolved && <button onClick={async () => { await planner.comment({ resolve: c.id }); open(page.id); }}>Resolve</button>}</div>
              ))}
              <input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Add a comment…" />
              <button onClick={async () => { await planner.comment({ page_id: page.id, text: comment }); setComment(""); open(page.id); }}>Comment</button>
            </div>
            <div className="card">
              <strong>🕘 Version history</strong>
              {(meta.versions || []).slice(0, 10).map((v: any) => (
                <div key={v.id}>{new Date(v.created * 1000).toLocaleString()}
                  <button onClick={async () => { await planner.restoreVersion(page.id, v.id); open(page.id); }}>Restore</button></div>
              ))}
            </div>
          </>
        )}
      </main>

      {searchOpen && (
        <div className="card" style={{ position: "fixed", inset: "12% 25% auto", zIndex: 50, boxShadow: "0 12px 40px #0004" }}>
          <input autoFocus value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search pages… (Ctrl+P)" style={{ width: "100%", fontSize: 18 }} />
          {results.map((r) => <div key={r.id} className="lb-tree" onClick={() => { setSearchOpen(false); open(r.id); }}>{r.icon} {r.title}</div>)}
          <button onClick={() => setSearchOpen(false)}>Close</button>
        </div>
      )}
      {aiOpen && page && (
        <div className="card" style={{ position: "fixed", right: 16, top: 70, width: 420, zIndex: 50, boxShadow: "0 12px 40px #0004" }}>
          <h3>✨ Planner AI</h3>
          <p style={{ fontSize: 13 }}>Uses your Hub / Ollama / provider keys. It asks Allow / Deny before every change.</p>
          <textarea value={aiPrompt} onChange={(e) => setAiPrompt(e.target.value)} rows={3} style={{ width: "100%" }}
            placeholder="e.g. Turn this into a checklist with dates" />
          <button onClick={async () => setProposal(await planner.aiPropose(page.id, aiPrompt))}>Propose change</button>{" "}
          <button onClick={() => setAiOpen(false)}>Close</button>
          {proposal && (
            <div>
              <p>{proposal.note}</p>
              <strong>Proposed diff</strong>
              <pre style={{ whiteSpace: "pre-wrap", maxHeight: 260, overflow: "auto", background: "#f3f6f4", padding: 8 }}>
                {diffLines(proposal.current_markdown, proposal.proposed_markdown)}
              </pre>
              <button onClick={async () => { await planner.aiApply(page.id, proposal.proposed_markdown); setProposal(null); setAiOpen(false); open(page.id); }}>✅ Allow</button>{" "}
              <button onClick={() => setProposal(null)}>🚫 Deny</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function diffLines(a: string, b: string) {
  const as = new Set(a.split("\n")), bs = new Set(b.split("\n"));
  return [...b.split("\n").map((l) => (as.has(l) ? "  " : "+ ") + l),
          ...a.split("\n").filter((l) => !bs.has(l)).map((l) => "- " + l)].join("\n");
}

function BlockEditor({ blocks, onChange, readOnly }: { blocks: Block[]; onChange: (b: Block[]) => void; readOnly: boolean }) {
  const [slashFor, setSlashFor] = useState<string | null>(null);
  const update = (id: string, patch: Partial<Block>) =>
    onChange(blocks.map((b) => (b.id === id ? { ...b, ...patch } : b)));
  const addAfter = (id: string, type = "text") => {
    const i = blocks.findIndex((b) => b.id === id);
    const nb: Block = { id: uid(), type, text: "", rows: type === "table" ? [["Column 1", "Column 2"], ["", ""]] : [] };
    onChange([...blocks.slice(0, i + 1), nb, ...blocks.slice(i + 1)]);
  };
  const shortcut = (b: Block, text: string) => {
    const map: Record<string, string> = { "# ": "h1", "## ": "h2", "### ": "h3", "- ": "bullet", "[] ": "todo", "> ": "quote", "---": "divider" };
    for (const [prefix, type] of Object.entries(map)) {
      if (text.startsWith(prefix)) { update(b.id, { type, text: text.slice(prefix.length) }); return; }
    }
    if (text === "/") setSlashFor(b.id);
    update(b.id, { text });
  };
  const wrap = (b: Block, mark: string) => update(b.id, { text: `${mark}${b.text}${mark}` });
  return (
    <div className="card">
      {blocks.map((b) => (
        <div key={b.id} style={{ display: "flex", gap: 4, alignItems: "flex-start" }}>
          {b.type === "todo" && <input type="checkbox" checked={!!b.checked} disabled={readOnly}
            onChange={(e) => update(b.id, { checked: e.target.checked })} />}
          {b.type === "divider" ? <hr style={{ flex: 1 }} /> :
           b.type === "image" ? (
             <div style={{ flex: 1 }}>
               {b.url && <img src={b.url} alt={b.text} style={{ maxWidth: "100%" }} />}
               <input className="lb-block" placeholder="Image URL…" value={b.url || ""} disabled={readOnly}
                 onChange={(e) => update(b.id, { url: e.target.value })} />
             </div>) :
           b.type === "table" ? (
             <table style={{ flex: 1 }}><tbody>
               {(b.rows || []).map((row, ri) => (
                 <tr key={ri}>{row.map((cell, ci) => (
                   <td key={ci}><input value={cell} disabled={readOnly} onChange={(e) => {
                     const rows = (b.rows || []).map((r) => [...r]); rows[ri][ci] = e.target.value;
                     update(b.id, { rows });
                   }} /></td>))}</tr>
               ))}
             </tbody></table>) : (
            <div style={{ flex: 1 }}>
              <input className="lb-block" value={b.text} disabled={readOnly}
                placeholder={b.type === "text" ? "Type / for blocks…" : b.type}
                style={{ fontSize: b.type === "h1" ? 26 : b.type === "h2" ? 21 : 15,
                         fontWeight: b.type.startsWith("h") ? 700 : 400,
                         fontFamily: b.type === "code" ? "monospace" : undefined,
                         borderLeft: ["quote", "callout"].includes(b.type) ? "3px solid #0a7a5c" : undefined,
                         textDecoration: b.type === "todo" && b.checked ? "line-through" : undefined }}
                onChange={(e) => shortcut(b, e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") { e.preventDefault(); addAfter(b.id, b.type === "todo" ? "todo" : "text"); }
                  if (e.key === "Backspace" && !b.text) onChange(blocks.filter((x) => x.id !== b.id));
                }} />
              {b.text && !b.type.startsWith("h") && b.type !== "code" &&
                <div style={{ padding: "0 6px", opacity: 0.75, fontSize: 13 }}
                  dangerouslySetInnerHTML={{ __html: renderInline(b.text) }} />}
              {b.type === "toggle" && (
                <div style={{ paddingLeft: 18 }}>
                  <BlockEditor blocks={b.children || []} readOnly={readOnly}
                    onChange={(children) => update(b.id, { children })} />
                </div>
              )}
            </div>
          )}
          {!readOnly && <span style={{ whiteSpace: "nowrap" }}>
            <button title="Bold" onClick={() => wrap(b, "**")}>B</button>
            <button title="Italic" onClick={() => wrap(b, "*")}>I</button>
            <button title="Code" onClick={() => wrap(b, "`")}>{"</>"}</button>
            <button title="Highlight" onClick={() => wrap(b, "==")}>🖍</button>
            <button title="Link" onClick={() => update(b.id, { text: `[${b.text || "link"}](https://)` })}>🔗</button>
            <button title="Add block" onClick={() => addAfter(b.id)}>+</button>
            <button title="Delete block" onClick={() => onChange(blocks.filter((x) => x.id !== b.id))}>✕</button>
          </span>}
          {slashFor === b.id && (
            <div className="card" style={{ position: "absolute", zIndex: 20 }}>
              {SLASH.map(([type, label]) => (
                <div key={type} className="lb-tree" onClick={() => { update(b.id, { type, text: "", rows: type === "table" ? [["Column 1", "Column 2"], ["", ""]] : [] }); setSlashFor(null); }}>
                  /{type} — {label}</div>
              ))}
            </div>
          )}
        </div>
      ))}
      {!readOnly && <button onClick={() => onChange([...blocks, { id: uid(), type: "text", text: "" }])}>+ Add block</button>}
    </div>
  );
}

function DatabaseView(props: any) {
  const { db, view, page, readOnly, onView, refresh, open, reloadPage } = props;
  const [newProp, setNewProp] = useState("");
  const [newPropType, setNewPropType] = useState("text");
  const [formula, setFormula] = useState("");
  const propsList: Prop[] = db.properties;
  const rows: Row[] = db.rows;
  const applyFilterSort = () => {
    const v = { ...view };
    v.filters = props.filterProp ? [{ prop: props.filterProp, op: "contains", value: props.filterVal }] : [];
    v.sorts = props.sortProp ? [{ prop: props.sortProp, dir: "asc" }] : [];
    refresh(v);
  };
  const saveView = async (patch: any) => {
    const views = page.data.views.map((v: DbView) => v.id === view.id ? { ...v, ...patch } : v);
    await planner.update({ id: page.id, views }); reloadPage();
  };
  const cell = (row: Row, p: Prop) => {
    const val = row.props[p.id];
    const set = async (v: any) => {
      const r = await planner.page(row.id);
      await planner.update({ id: row.id, props: { ...r.page.data.props, [p.id]: v } });
      refresh(view);
    };
    if (p.type === "checkbox") return <input type="checkbox" checked={!!val} disabled={readOnly} onChange={(e) => set(e.target.checked)} />;
    if (["select", "status"].includes(p.type)) return (
      <select value={val || ""} disabled={readOnly} onChange={(e) => set(e.target.value)}>
        <option value="">—</option>{(p.options || []).map((o) => <option key={o}>{o}</option>)}
      </select>);
    if (p.type === "multi") return <input value={(val || []).join(", ")} disabled={readOnly}
      onChange={(e) => set(e.target.value.split(",").map((s) => s.trim()).filter(Boolean))} />;
    if (p.type === "button") return <button disabled={readOnly} onClick={async () => { await planner.button({ db_id: page.id, row_id: row.id, prop_id: p.id }); refresh(view); }}>{p.name}</button>;
    if (["formula", "rollup"].includes(p.type)) return <span>{String(val ?? "")}</span>;
    if (p.type === "relation") return <span>{(val || []).length} linked</span>;
    return <input type={p.type === "number" ? "number" : p.type === "date" ? "date" : p.type === "email" ? "email" : p.type === "url" ? "url" : p.type === "phone" ? "tel" : "text"}
      value={val ?? ""} disabled={readOnly}
      onChange={(e) => set(p.type === "number" ? Number(e.target.value) : e.target.value)} />;
  };
  const groupProp = propsList.find((p) => p.id === view?.group_by) ||
    propsList.find((p) => p.type === "status");
  const groups = useMemo(() => {
    const g: Record<string, Row[]> = {};
    (groupProp?.options || []).forEach((o) => { g[o] = []; });
    rows.forEach((r) => { const k = String(r.props[groupProp?.id || ""] || "No value"); (g[k] = g[k] || []).push(r); });
    return g;
  }, [rows, groupProp]);

  return (
    <div className="card">
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        {db.views.map((v: DbView) => (
          <button key={v.id} style={{ fontWeight: view?.id === v.id ? 700 : 400 }} onClick={() => onView(v.id)}>{v.name}</button>
        ))}
        <select defaultValue="" onChange={async (e) => {
          if (!e.target.value) return;
          const views = [...page.data.views, { id: uid(), name: e.target.value, type: e.target.value, group_by: groupProp?.id }];
          await planner.update({ id: page.id, views }); reloadPage();
        }}>
          <option value="">+ View…</option>{VIEW_TYPES.map((t) => <option key={t}>{t}</option>)}
        </select>
        {view && <select value={view.type} onChange={(e) => saveView({ type: e.target.value, name: e.target.value })}>
          {VIEW_TYPES.map((t) => <option key={t}>{t}</option>)}</select>}
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", margin: "8px 0" }}>
        <select value={props.filterProp} onChange={(e) => props.setFilterProp(e.target.value)}>
          <option value="">Filter property…</option>{propsList.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <input value={props.filterVal} onChange={(e) => props.setFilterVal(e.target.value)} placeholder="contains…" />
        <select value={props.sortProp} onChange={(e) => props.setSortProp(e.target.value)}>
          <option value="">Sort by…</option><option value="title">Name</option>
          {propsList.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        <button onClick={applyFilterSort}>Apply</button>
        <button onClick={() => refresh(view)}>Clear</button>
        <button disabled={readOnly} onClick={async () => {
          const r = await planner.addRow({ db_id: page.id, title: "Untitled" }); refresh(view); open(r.row.id);
        }}>+ New row</button>
        {(db.row_templates || []).map((t: any) => (
          <button key={t.id} onClick={async () => { await planner.addRow({ db_id: page.id, template: t.id }); refresh(view); }}>Template: {t.name}</button>
        ))}
        <button disabled={readOnly} onClick={async () => {
          const templates = [...(page.data.row_templates || []), { id: uid(), name: "Row template", title: "New item", props: {} }];
          await planner.update({ id: page.id, row_templates: templates }); reloadPage();
        }}>+ Row template</button>
      </div>

      {view?.type === "board" && (
        <div style={{ display: "flex", gap: 10, overflowX: "auto" }}>
          {Object.entries(groups).map(([name, items]) => (
            <div key={name} style={{ minWidth: 200, background: "#f3f6f4", borderRadius: 10, padding: 8 }}
              onDragOver={(e) => e.preventDefault()}
              onDrop={async (e) => {
                const rowId = e.dataTransfer.getData("text/plain");
                const r = await planner.page(rowId);
                await planner.update({ id: rowId, props: { ...r.page.data.props, [groupProp!.id]: name } });
                refresh(view);
              }}>
              <strong>{name} ({items.length})</strong>
              {items.map((r) => (
                <div key={r.id} draggable className="card" style={{ margin: "6px 0", cursor: "grab" }}
                  onDragStart={(e) => e.dataTransfer.setData("text/plain", r.id)}
                  onClick={() => open(r.id)}>{r.title}</div>
              ))}
              <button disabled={readOnly} onClick={async () => {
                await planner.addRow({ db_id: page.id, title: "Untitled", props: { [groupProp!.id]: name } }); refresh(view);
              }}>+ Card</button>
            </div>
          ))}
        </div>
      )}
      {view?.type === "table" && (
        <table style={{ width: "100%" }}><thead><tr>
          {propsList.map((p) => <th key={p.id}>{p.name} <small>({p.type})</small></th>)}<th></th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id}>
              {propsList.map((p, i) => <td key={p.id}>{i === 0
                ? <a href="#" onClick={(e) => { e.preventDefault(); open(r.id); }}>{r.title}</a>
                : cell(r, p)}</td>)}
              <td><button onClick={async () => { await planner.addRow({ db_id: page.id, title: "Sub-item", parent_row: r.id }); refresh(view); }}>+ sub</button></td>
            </tr>))}
          </tbody>
          <tfoot><tr>{propsList.map((p) => <td key={p.id}>{db.totals[p.id]
            ? `Σ ${db.totals[p.id].sum} · avg ${Math.round(db.totals[p.id].average * 100) / 100} · n=${db.totals[p.id].count}` : ""}</td>)}<td /></tr></tfoot>
        </table>
      )}
      {view?.type === "list" && rows.map((r) => <div key={r.id} className="lb-tree" onClick={() => open(r.id)}>• {r.title} <small>{String(r.props[groupProp?.id || ""] || "")}</small></div>)}
      {view?.type === "gallery" && <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill,minmax(170px,1fr))", gap: 10 }}>
        {rows.map((r) => <div key={r.id} className="card" onClick={() => open(r.id)}><div style={{ fontSize: 34 }}>🖼️</div>{r.title}</div>)}</div>}
      {view?.type === "feed" && rows.map((r) => <div key={r.id} className="card" style={{ margin: 6 }} onClick={() => open(r.id)}><strong>{r.title}</strong><div>{new Date(r.updated * 1000).toLocaleString()}</div></div>)}
      {view?.type === "calendar" && <Calendar rows={rows} propsList={propsList} open={open} />}
      {view?.type === "timeline" && <Timeline rows={rows} propsList={propsList} open={open} />}
      {view?.type === "chart" && <Chart rows={rows} propsList={propsList} view={view} saveView={saveView} />}
      {view?.type === "form" && <RowForm propsList={propsList} onSubmit={async (title: string, vals: any) => {
        await planner.addRow({ db_id: page.id, title, props: vals }); refresh(view);
      }} />}

      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 10 }}>
        <input value={newProp} onChange={(e) => setNewProp(e.target.value)} placeholder="New property name" />
        <select value={newPropType} onChange={(e) => setNewPropType(e.target.value)}>
          {PROP_TYPES.map((t) => <option key={t}>{t}</option>)}</select>
        {newPropType === "formula" && <input value={formula} onChange={(e) => setFormula(e.target.value)}
          placeholder='Formula e.g. prop("Views") * 2' />}
        <button disabled={readOnly || !newProp} onClick={async () => {
          const prop: Prop = { id: uid(), name: newProp, type: newPropType,
            options: ["select", "status", "multi"].includes(newPropType) ? ["Option 1", "Option 2"] : [],
            formula: newPropType === "formula" ? formula : undefined };
          await planner.update({ id: page.id, properties: [...propsList, prop] });
          setNewProp(""); reloadPage();
        }}>+ Property</button>
      </div>
    </div>
  );
}

function Calendar({ rows, propsList, open }: any) {
  const dateProp = propsList.find((p: Prop) => p.type === "date");
  const byDay: Record<string, Row[]> = {};
  rows.forEach((r: Row) => { const d = String(r.props[dateProp?.id] || "No date"); (byDay[d] = byDay[d] || []).push(r); });
  return <div>{Object.entries(byDay).sort().map(([d, items]) => (
    <div key={d}><strong>📅 {d}</strong>{items.map((r) => <div key={r.id} className="lb-tree" onClick={() => open(r.id)}>{r.title}</div>)}</div>))}</div>;
}
function Timeline({ rows, propsList, open }: any) {
  const dateProp = propsList.find((p: Prop) => p.type === "date");
  const sorted = [...rows].sort((a, b) => String(a.props[dateProp?.id] || "").localeCompare(String(b.props[dateProp?.id] || "")));
  return <div>{sorted.map((r, i) => (
    <div key={r.id} style={{ marginLeft: i * 18 }} className="lb-tree" onClick={() => open(r.id)}>
      ▬▬ {r.title} <small>{String(r.props[dateProp?.id] || "")}</small></div>))}</div>;
}
function Chart({ rows, propsList, view, saveView }: any) {
  const [kind, setKind] = useState(view.chart_type || "bar");
  const group = propsList.find((p: Prop) => ["status", "select"].includes(p.type));
  const counts: Record<string, number> = {};
  rows.forEach((r: Row) => { const k = String(r.props[group?.id] || "No value"); counts[k] = (counts[k] || 0) + 1; });
  const max = Math.max(1, ...Object.values(counts));
  const total = Math.max(1, rows.length);
  let acc = 0;
  const colors = ["#0a7a5c", "#e8a13a", "#4a7dd4", "#c44a6a", "#7a5cd4"];
  const segments = Object.entries(counts).map(([, v], i) => {
    const start = (acc / total) * 360; acc += v;
    return `${colors[i % colors.length]} ${start}deg ${(acc / total) * 360}deg`;
  }).join(",");
  return <div>
    {["bar", "line", "donut"].map((k) => <button key={k} style={{ fontWeight: kind === k ? 700 : 400 }}
      onClick={() => { setKind(k); saveView({ chart_type: k }); }}>{k}</button>)}
    {kind === "donut"
      ? <div style={{ width: 180, height: 180, borderRadius: "50%", background: `conic-gradient(${segments})`, margin: 12 }} />
      : <svg width="100%" height="180">{Object.entries(counts).map(([k, v], i) => kind === "bar"
          ? <g key={k}><rect x={30 + i * 90} y={160 - (v / max) * 130} width="54" height={(v / max) * 130} fill={colors[i % colors.length]} />
              <text x={30 + i * 90} y={176} fontSize="12">{k} ({v})</text></g>
          : <g key={k}><circle cx={50 + i * 90} cy={160 - (v / max) * 130} r="6" fill={colors[i % colors.length]} />
              <text x={30 + i * 90} y={176} fontSize="12">{k} ({v})</text></g>)}
        </svg>}
    {Object.entries(counts).map(([k, v]) => <div key={k}>{k}: {v}</div>)}
  </div>;
}
function RowForm({ propsList, onSubmit }: any) {
  const [title, setTitle] = useState("");
  const [vals, setVals] = useState<any>({});
  return <form onSubmit={(e) => { e.preventDefault(); onSubmit(title || "Untitled", vals); setTitle(""); setVals({}); }}>
    <p><label>Name <input value={title} onChange={(e) => setTitle(e.target.value)} required /></label></p>
    {propsList.slice(1).map((p: Prop) => (
      <p key={p.id}><label>{p.name} {["select", "status"].includes(p.type)
        ? <select value={vals[p.id] || ""} onChange={(e) => setVals({ ...vals, [p.id]: e.target.value })}>
            <option value="">—</option>{(p.options || []).map((o) => <option key={o}>{o}</option>)}</select>
        : <input type={p.type === "date" ? "date" : p.type === "number" ? "number" : "text"}
            value={vals[p.id] || ""} onChange={(e) => setVals({ ...vals, [p.id]: e.target.value })} />}</label></p>
    ))}
    <button type="submit">Submit</button>
  </form>;
}
