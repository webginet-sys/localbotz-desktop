import { useCallback, useEffect, useRef, useState } from "react";
import { office, type OfficeFile } from "../../lib/office";
import {
  fileLibrary, fileToBase64, formatBytes, MAX_UPLOAD_BYTES,
} from "../../lib/fileLibrary";
import { OfficeHeader, State, Notice, fmtDate, errText } from "./shared";

/** Office files — documents for goals, meetings and sales. Uploads go
 * into the LocalBotz Files library on this PC; copy a file's ID to
 * link it from a goal, meeting or sale (file_id / document_id).
 * Webginet Team original. */

export default function OfficeFiles({ readOnly }: { readOnly: boolean }) {
  const [files, setFiles] = useState<OfficeFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [query, setQuery] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [officeFiles, library] = await Promise.all([
        office.listFiles(),
        fileLibrary.listItems("document").catch(() => ({ items: [], spaces: [] })),
      ]);
      const seen = new Set(officeFiles.map((f) => f.id));
      const extra: OfficeFile[] = library.items
        .filter((i) => !seen.has(i.id))
        .map((i) => ({
          id: i.id, title: i.title, filename: i.filename, kind: i.kind,
          size: i.size, source: i.source || "library", space_id: i.space_id,
          created_at: i.created_at, linked_to: "",
        }));
      setFiles([...officeFiles, ...extra]);
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load office files."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const visible = files.filter((f) =>
    !query.trim() ||
    `${f.title} ${f.filename} ${f.kind} ${f.linked_to}`
      .toLowerCase().includes(query.trim().toLowerCase()));

  async function upload(file: File) {
    if (file.size > MAX_UPLOAD_BYTES) {
      setNotice(
        `That file is ${formatBytes(file.size)}. Please add files up to ` +
        `${formatBytes(MAX_UPLOAD_BYTES)} here, or add it by path in the Library.`,
      );
      return;
    }
    setBusy("upload"); setNotice("");
    try {
      const item = await fileLibrary.addItem({
        kind: "document",
        title: file.name.replace(/\.[^.]+$/, ""),
        description: "Office file",
        space_id: null,
        filename: file.name,
        content_base64: await fileToBase64(file),
      });
      setNotice(item
        ? `Uploaded “${file.name}”. Its file ID is ${item.id} — copy it to link the file to a goal, meeting or sale.`
        : `Uploaded “${file.name}”.`);
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Upload failed. Please try again."));
    } finally {
      setBusy("");
      if (fileRef.current) fileRef.current.value = "";
    }
  }

  async function copyId(f: OfficeFile) {
    try {
      await navigator.clipboard.writeText(f.id);
      setNotice(`File ID copied: ${f.id}. Paste it into a goal, meeting or sale to link this file.`);
    } catch {
      setNotice(`File ID: ${f.id}`);
    }
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Office Files"
        sub="Documents for your goals, meetings and sales — stored on this PC."
        action={
          <>
            <input ref={fileRef} type="file" className="hidden" disabled={readOnly}
              aria-label="Choose a file to upload"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void upload(f);
              }} />
            <button className="btn-primary" disabled={readOnly || busy === "upload"}
              onClick={() => fileRef.current?.click()}>
              {busy === "upload" ? "Uploading…" : "Upload a file"}
            </button>
          </>
        }
      />
      <Notice text={notice} />

      <section className="card !py-3 text-sm" style={{ color: "var(--muted)" }}>
        <strong style={{ color: "var(--text)" }}>Linking files:</strong> copy a file's
        ID below, then paste it where a goal or meeting asks for a file ID, or in a
        sale's “Linked document ID” field. That keeps the document attached to the
        work it belongs to.
      </section>

      <label className="block max-w-sm">
        <span className="label">Search files</span>
        <input className="input" value={query} placeholder="Name, type or link…"
          onChange={(e) => setQuery(e.target.value)} />
      </label>

      <State loading={loading} error={error} empty={!visible.length}
        emptyText={files.length
          ? "No files match your search."
          : "No office files yet. Upload your first document above."}
        onRetry={() => void refresh()} />

      <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {visible.map((f) => (
          <article key={f.id} className="card space-y-1">
            <p className="font-semibold">{f.title || f.filename}</p>
            <p className="text-xs" style={{ color: "var(--muted)" }}>
              {f.kind}
              {f.size !== null ? ` · ${formatBytes(f.size)}` : ""}
              {f.created_at ? ` · ${fmtDate(f.created_at)}` : ""}
              {f.source ? ` · ${f.source}` : ""}
            </p>
            {f.filename && f.filename !== f.title && (
              <p className="text-xs" style={{ color: "var(--muted)" }}>{f.filename}</p>
            )}
            {f.linked_to && <p className="pill">Linked: {f.linked_to}</p>}
            <p className="break-all text-xs" style={{ color: "var(--muted)" }}>
              File ID: {f.id}
            </p>
            <button className="btn-ghost !py-1.5 text-sm" onClick={() => void copyId(f)}>
              Copy file ID
            </button>
          </article>
        ))}
      </section>
    </div>
  );
}
