import { useCallback, useEffect, useState } from "react";
import Markdown from "../components/Markdown";
import { multiagent, type Note } from "../lib/multiagent";

/** Notebook — local markdown notes. Search, create, edit with a live
 * preview, delete. Notes stay on this machine (sidecar storage);
 * include them in an encrypted backup from Backup & Safety. */

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

export default function Notebook({ readOnly }: { readOnly: boolean }) {
  const [notes, setNotes] = useState<Note[]>([]);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [dirty, setDirty] = useState(false);
  const [showPreview, setShowPreview] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async (q?: string) => {
    setLoading(true);
    try {
      const r = await multiagent.notes(q?.trim() || undefined);
      setNotes(r.notes ?? []);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  // Debounced search.
  useEffect(() => {
    const t = setTimeout(() => { void refresh(query); }, 300);
    return () => clearTimeout(t);
  }, [query, refresh]);

  const open = (note: Note) => {
    setSelectedId(note.id);
    setTitle(note.title ?? "");
    setBody(note.body ?? "");
    setDirty(false);
    setNotice("");
  };

  const newNote = () => {
    setSelectedId(null);
    setTitle("");
    setBody("");
    setDirty(false);
    setNotice("");
  };

  const save = async () => {
    if (!title.trim() && !body.trim()) {
      setError("Write a title or some text first.");
      return;
    }
    setBusy("save");
    setError("");
    try {
      const finalTitle = title.trim() || "Untitled note";
      const r = selectedId
        ? await multiagent.updateNote(selectedId, finalTitle, body)
        : await multiagent.createNote(finalTitle, body);
      setSelectedId(r.note.id);
      setTitle(r.note.title ?? finalTitle);
      setBody(r.note.body ?? body);
      setDirty(false);
      setNotice(`Note “${r.note.title ?? finalTitle}” saved.`);
      void refresh(query);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const remove = async (note: Note) => {
    setBusy(note.id);
    try {
      await multiagent.deleteNote(note.id);
      if (selectedId === note.id) newNote();
      setNotice(`Note “${note.title}” deleted.`);
      void refresh(query);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const fmtDate = (n: Note) => {
    const d = n.updated_at ?? n.created_at;
    return d ? new Date(d).toLocaleString() : "";
  };

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">Notebook</h1>
      <p className="page-sub">
        Local markdown notes — prompts, research, drafts. Stored on this
        machine only.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}{" "}
          <button className="underline" onClick={() => void refresh(query)}>
            Retry
          </button>
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="mt-4 grid items-start gap-4 lg:grid-cols-[300px_1fr]">
        <div className="card">
          <div className="flex items-center justify-between gap-2">
            <h2 className="section-title">Notes ({notes.length})</h2>
            <button className="btn-ghost" disabled={readOnly} onClick={newNote}>
              + New
            </button>
          </div>
          <input className={`${inputCls} mt-3`} value={query}
            placeholder="Search notes…" aria-label="Search notes"
            onChange={(e) => setQuery(e.target.value)} />
          {loading && notes.length === 0 ? (
            <p className="mt-3 text-sm text-gray-500">Loading notes…</p>
          ) : notes.length === 0 ? (
            <p className="mt-3 text-sm text-gray-500">
              {query ? "No notes match that search." : "No notes yet — write your first one."}
            </p>
          ) : (
            <ul className="mt-2 divide-y divide-gray-100 dark:divide-slate-800">
              {notes.map((n) => (
                <li key={n.id} className="py-2">
                  <button
                    className={`block w-full text-left ${
                      n.id === selectedId ? "font-semibold text-teal-700 dark:text-teal-300" : ""
                    }`}
                    onClick={() => open(n)}>
                    <span className="block truncate text-sm">{n.title || "Untitled note"}</span>
                    <span className="block truncate text-xs text-gray-500">
                      {(n.body ?? "").replace(/\s+/g, " ").slice(0, 80) || "—"}
                    </span>
                    {fmtDate(n) && (
                      <span className="block text-[11px] text-gray-400">{fmtDate(n)}</span>
                    )}
                  </button>
                  <button className="mt-1 text-xs text-gray-400 hover:text-red-600"
                    disabled={readOnly || busy === n.id}
                    onClick={() => void remove(n)}>
                    Delete
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="card">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="section-title">
              {selectedId ? "Edit note" : "New note"}
              {dirty && <span className="ml-2 text-xs font-normal text-amber-600">unsaved changes</span>}
            </h2>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={showPreview}
                onChange={(e) => setShowPreview(e.target.checked)} />
              Preview
            </label>
          </div>
          <input className={`${inputCls} mt-3`} value={title}
            placeholder="Title" aria-label="Note title" disabled={readOnly}
            onChange={(e) => { setTitle(e.target.value); setDirty(true); }} />
          <div className={`mt-3 grid gap-3 ${showPreview ? "xl:grid-cols-2" : ""}`}>
            <textarea
              className={`${inputCls} min-h-80 font-mono text-[13px] leading-relaxed`}
              value={body} disabled={readOnly}
              placeholder={"Write in markdown…\n\n# Heading\n- bullet\n**bold**, `code`"}
              aria-label="Note body (markdown)"
              onChange={(e) => { setBody(e.target.value); setDirty(true); }} />
            {showPreview && (
              <div className="min-h-80 rounded-md border border-gray-200 p-3 dark:border-slate-700">
                {body.trim() ? (
                  <Markdown text={body} />
                ) : (
                  <p className="text-sm text-gray-400">Preview appears here.</p>
                )}
              </div>
            )}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button className="btn-primary" disabled={readOnly || busy === "save"}
              onClick={() => void save()}>
              {busy === "save" ? "Saving…" : selectedId ? "Save changes" : "Create note"}
            </button>
            {selectedId && (
              <button className="btn-ghost" disabled={readOnly}
                onClick={() => {
                  const n = notes.find((x) => x.id === selectedId);
                  if (n) void remove(n);
                }}>
                Delete note
              </button>
            )}
            {readOnly && (
              <span className="text-xs text-gray-500">
                Read-only mode — activate a licence to edit notes.
              </span>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
