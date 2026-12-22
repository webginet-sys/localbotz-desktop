import { useEffect, useRef, useState } from "react";
import {
  fileToBase64, skillImport,
  type SkillCandidate, type SkillImportTab, type SkillParseResult,
} from "../lib/skillImport";

/** Import skill dialog — GitHub / Link / File tabs.
 * GitHub: paste a repository URL, Parse skills lists every
 * SKILL.md in the repo with preview, checksum and safety scan;
 * select and install. Link: any URL (drafted for review when it
 * is not a skill file). File: upload a zip or a single .md.
 * Scripts are stored, never auto-run. Original Webginet Team UI. */

const TABS: { id: SkillImportTab; label: string; icon: string }[] = [
  { id: "github", label: "GitHub", icon: "🐙" },
  { id: "link", label: "Link", icon: "🔗" },
  { id: "file", label: "File", icon: "📄" },
];

export default function ImportSkillDialog({
  readOnly, initialTab = "github", onClose, onInstalled,
}: {
  readOnly?: boolean;
  initialTab?: SkillImportTab;
  onClose: () => void;
  onInstalled?: (names: string[]) => void;
}) {
  const [tab, setTab] = useState<SkillImportTab>(initialTab);
  const [githubUrl, setGithubUrl] = useState("");
  const [linkUrl, setLinkUrl] = useState("");
  const [pastedText, setPastedText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [parsed, setParsed] = useState<SkillParseResult | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [previewId, setPreviewId] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const canParse = !readOnly && !busy && (
    (tab === "github" && githubUrl.trim().length > 0) ||
    (tab === "link" && linkUrl.trim().length > 0) ||
    (tab === "file" && file !== null));

  const parse = async () => {
    setBusy("parse"); setError(""); setNotice("");
    try {
      const result = tab === "file" && file
        ? await skillImport.parse("file", {
            upload: {
              filename: file.name,
              content_b64: await fileToBase64(file),
            },
          })
        : await skillImport.parse(tab, {
            url: (tab === "github" ? githubUrl : linkUrl).trim(),
            pasted_text: tab === "link" ? pastedText : "",
          });
      setParsed(result);
      setSelected(result.candidates
        .filter((c) => c.installable && !c.installed)
        .map((c) => c.id));
      setPreviewId("");
    } catch (e) {
      setParsed(null);
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const install = async () => {
    if (!parsed?.token || selected.length === 0) return;
    setBusy("install"); setError("");
    try {
      const result = await skillImport.install(parsed.token, selected);
      const names = result.installed.map((i) => i.name);
      if (result.failures.length > 0) {
        setError(result.failures
          .map((f) => `${f.name ?? f.id}: ${f.error}`).join(" "));
      }
      if (names.length > 0) {
        setNotice(`Installed ${names.join(", ")}. ` +
          "Scripts (if any) were stored, never run.");
        setParsed((prev) => prev && {
          ...prev,
          candidates: prev.candidates.map((c) =>
            names.includes(c.name) ? { ...c, installed: true } : c),
        });
        setSelected((prev) => prev.filter((id) =>
          !result.installed.some((i) =>
            parsed.candidates.find((c) => c.id === id)?.name
              === i.name)));
        onInstalled?.(names);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const toggle = (candidate: SkillCandidate, on: boolean) =>
    setSelected((prev) => on
      ? [...new Set([...prev, candidate.id])]
      : prev.filter((id) => id !== candidate.id));

  const candidateCard = (c: SkillCandidate) => (
    <li key={c.id}
      className="rounded-xl border border-gray-200 p-3 dark:border-slate-700">
      <div className="flex items-start gap-3">
        <input type="checkbox" className="mt-1"
          aria-label={`Select ${c.name}`}
          disabled={!c.installable || busy !== ""}
          checked={selected.includes(c.id)}
          onChange={(e) => toggle(c, e.target.checked)} />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">
            {c.type === "design" ? "🎨" : c.type === "mcp"
              ? "🔌" : "🧩"} {c.name}
            <span className="ml-2 text-xs font-normal text-gray-500">
              v{c.version} · {c.author}
            </span>
            {c.installed && (
              <span className="ml-2 text-xs text-teal-700 dark:text-teal-300">
                installed ✓ (reinstall updates)
              </span>)}
            {c.blocked && (
              <span className="ml-2 text-xs font-semibold text-red-600">
                safety scan: blocked
              </span>)}
          </p>
          <p className="mt-0.5 text-sm text-gray-600 dark:text-gray-300">
            {c.description}
          </p>
          <p className="mt-1 break-all text-xs text-gray-400">
            {c.path} · {c.files.length} file(s)
            {c.scripts.length > 0 &&
              ` · scripts stored, never auto-run: ${c.scripts.join(", ")}`}
          </p>
          {c.checksum && (
            <p className="mt-0.5 text-xs text-gray-400">
              SHA-256 {c.checksum.slice(0, 16)}…
              {c.checksum_verified === true &&
                " · ✓ verified against registry.json"}
              {c.checksum_verified === false &&
                " · ✗ does not match registry.json"}
            </p>)}
          {c.warnings.map((w) => (
            <p key={w.message}
              className={`mt-1 text-xs ${w.level === "block"
                ? "font-semibold text-red-600" : "text-amber-600"}`}>
              {w.level === "block" ? "⛔" : "⚠️"} {w.message}
            </p>))}
          {c.notes.map((note) => (
            <p key={note} className="mt-1 text-xs text-gray-500">
              {note}
            </p>))}
          <button className="btn-ghost mt-2 text-xs"
            onClick={() => setPreviewId(
              previewId === c.id ? "" : c.id)}>
            {previewId === c.id ? "Hide preview" : "Preview"}
          </button>
          {previewId === c.id && (
            <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap rounded-lg bg-gray-50 p-3 text-xs dark:bg-slate-800">
              {c.preview || "(no preview)"}
            </pre>)}
        </div>
      </div>
    </li>
  );

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-4 sm:items-center"
      role="dialog" aria-modal="true" aria-label="Import skill"
      onClick={onClose}>
      <div className="w-full max-w-2xl rounded-2xl bg-white p-5 shadow-xl dark:bg-slate-900"
        onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-base font-semibold">Import skill</h2>
          <button className="btn-ghost" aria-label="Close"
            onClick={onClose}>✕</button>
        </div>

        <div className="mt-4 grid grid-cols-3 gap-1 rounded-xl bg-gray-100 p-1 dark:bg-slate-800"
          role="tablist" aria-label="Import source">
          {TABS.map((t) => (
            <button key={t.id} role="tab"
              aria-selected={tab === t.id}
              className={`rounded-lg px-3 py-2 text-sm font-medium ${
                tab === t.id
                  ? "bg-white shadow dark:bg-slate-900"
                  : "text-gray-500"}`}
              onClick={() => { setTab(t.id); setError(""); }}>
              {t.icon} {t.label}
            </button>
          ))}
        </div>

        {tab === "github" && (
          <div className="mt-4">
            <input className="input w-full" value={githubUrl}
              placeholder="https://github.com/owner/repository"
              aria-label="GitHub repository URL"
              disabled={readOnly}
              onChange={(e) => setGithubUrl(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && canParse) void parse();
              }} />
            <p className="mt-2 text-xs text-gray-500">
              Any public repo — every SKILL.md inside is listed for
              review. A folder URL narrows it down.
            </p>
          </div>
        )}
        {tab === "link" && (
          <div className="mt-4 grid gap-2">
            <input className="input w-full" value={linkUrl}
              placeholder="https://… (skill file, video, article, MCP page)"
              aria-label="Link URL" disabled={readOnly}
              onChange={(e) => setLinkUrl(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && canParse) void parse();
              }} />
            <textarea className="input w-full" rows={3}
              value={pastedText} disabled={readOnly}
              placeholder="Optional: paste the description or transcript (needed when the page cannot be read)"
              aria-label="Pasted description or transcript"
              onChange={(e) => setPastedText(e.target.value)} />
          </div>
        )}
        {tab === "file" && (
          <div className={`mt-4 rounded-xl border-2 border-dashed p-6 text-center ${
              dragOver ? "border-teal-500" : "border-gray-300 dark:border-slate-600"}`}
            onDragOver={(e) => {
              e.preventDefault(); setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => {
              e.preventDefault(); setDragOver(false);
              const dropped = e.dataTransfer.files[0];
              if (dropped) setFile(dropped);
            }}>
            <p className="text-sm">
              {file ? `📦 ${file.name}` :
                "Drop a .zip of skills or a single SKILL.md here"}
            </p>
            <button className="btn-ghost mt-2" disabled={readOnly}
              onClick={() => fileInput.current?.click()}>
              Choose file
            </button>
            <input ref={fileInput} type="file" className="hidden"
              accept=".zip,.md,.markdown,.txt"
              aria-label="Skill file"
              onChange={(e) =>
                setFile(e.target.files?.[0] ?? null)} />
            <p className="mt-2 text-xs text-gray-500">
              Nothing in the upload is run — it is read and
              safety-scanned first.
            </p>
          </div>
        )}

        {error && (
          <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
            {error}
          </p>)}
        {notice && (
          <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
            {notice}
          </p>)}

        {parsed && (
          <div className="mt-4">
            <p className="text-sm font-medium">
              {parsed.source.label}
            </p>
            {parsed.note && (
              <p className="mt-1 text-xs text-gray-500">
                {parsed.note}
              </p>)}
            {parsed.candidates.length === 0 ? (
              <p className="mt-3 text-sm text-gray-500">
                No skills found in this source.
              </p>
            ) : (
              <>
                <div className="mt-3 flex flex-wrap gap-2">
                  <button className="btn-ghost text-xs"
                    onClick={() => setSelected(parsed.candidates
                      .filter((c) => c.installable)
                      .map((c) => c.id))}>
                    Select all installable
                  </button>
                  <button className="btn-ghost text-xs"
                    onClick={() => setSelected([])}>
                    Clear selection
                  </button>
                </div>
                <ul className="mt-3 grid max-h-[45vh] gap-3 overflow-y-auto pr-1">
                  {parsed.candidates.map(candidateCard)}
                </ul>
              </>
            )}
          </div>
        )}

        <div className="mt-5 flex flex-wrap items-center justify-end gap-2">
          <button className="btn-ghost" onClick={onClose}>
            Close
          </button>
          <button className="btn-primary" disabled={!canParse}
            onClick={() => void parse()}>
            {busy === "parse" ? "Parsing…" : "Parse skills"}
          </button>
          {parsed && parsed.candidates.length > 0 && (
            <button className="btn-primary"
              disabled={readOnly || busy !== "" ||
                selected.length === 0 || !parsed.token}
              onClick={() => void install()}>
              {busy === "install" ? "Installing…"
                : `Install selected (${selected.length})`}
            </button>)}
        </div>
      </div>
    </div>
  );
}
