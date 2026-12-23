import { useCallback, useEffect, useState } from "react";
import {
  addFromLink, takePrefilledLink,
  type LinkDraft, type McpServer,
} from "../lib/addFromLink";

/** Add from link — for everyone, no tech words needed.
 * 1 Paste a link (or upload) → 2 Review what we found → 3 Install.
 * Nothing runs without approval; warnings are in plain words. */

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-3 py-2 text-base dark:border-slate-600";

export default function AddFromLink({ readOnly }: { readOnly: boolean }) {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [url, setUrl] = useState("");
  const [pasted, setPasted] = useState("");
  const [upload, setUpload] = useState<
    { filename: string; content_b64: string } | null>(null);
  const [sourceNote, setSourceNote] = useState("");
  const [needsPasted, setNeedsPasted] = useState(false);
  const [draft, setDraft] = useState<LinkDraft | null>(null);
  const [envValues, setEnvValues] = useState<Record<string, string>>({});
  const [installedNote, setInstalledNote] = useState("");
  const [servers, setServers] = useState<McpServer[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  const refreshServers = useCallback(async () => {
    try {
      const r = await addFromLink.mcpServers();
      setServers(r.servers ?? []);
    } catch { /* MCP list unavailable — wizard still works */ }
  }, []);

  useEffect(() => {
    const prefilled = takePrefilledLink();
    if (prefilled) setUrl(prefilled);
    void refreshServers();
  }, [refreshServers]);

  const analyze = async () => {
    setBusy("analyze"); setError("");
    try {
      const r = await addFromLink.analyze(
        url.trim(), pasted.trim(), upload ?? undefined);
      setSourceNote(r.source.note ?? "");
      setNeedsPasted(r.needs_pasted_text);
      if (r.draft) {
        setDraft(r.draft);
        setStep(2);
      } else {
        setError(
          "We need a little more text to understand this. Paste the " +
          "video description or transcript in the box below, then " +
          "press the button again.");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const install = async () => {
    if (!draft) return;
    setBusy("install"); setError("");
    try {
      const r = await addFromLink.install(draft, envValues);
      setInstalledNote(
        r.type === "mcp"
          ? `“${draft.name}” is installed but not running yet. ` +
            "Test it below, then switch it on when you are ready."
          : `“${draft.name}” is installed and switched on. Pick it ` +
            "in Team Chat, or just ask your agent to use it.");
      setStep(3);
      void refreshServers();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const onFile = async (file: File) => {
    const buffer = await file.arrayBuffer();
    let binary = "";
    const bytes = new Uint8Array(buffer);
    for (let i = 0; i < bytes.length; i += 8192) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
    }
    setUpload({ filename: file.name, content_b64: btoa(binary) });
  };

  const serverAction = async (label: string,
                              fn: () => Promise<unknown>) => {
    setBusy(label); setError("");
    try {
      await fn();
      await refreshServers();
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const list = (title: string, items: string[]) =>
    items.length > 0 && (
      <div>
        <p className="text-sm font-semibold">{title}</p>
        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm">
          {items.map((item, i) => <li key={i}>{item}</li>)}
        </ul>
      </div>
    );

  return (
    <div className="mx-auto max-w-4xl px-6 py-8">
      <h1 className="page-title">🔗 Add from link</h1>
      <p className="page-sub">
        Saw a video or page showing a skill or tool? Paste the link —
        we will read it, explain it in simple words, and add it only
        when you approve.
      </p>

      <div className="mt-5 flex flex-wrap gap-2 text-sm font-medium">
        {["1 · Paste", "2 · Review", "3 · Install"].map((label, i) => (
          <span key={label}
            className={`rounded-full px-3 py-1 ${
              step === i + 1
                ? "bg-teal-600 text-white"
                : "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300"
            }`}>
            {label}
          </span>
        ))}
      </div>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}
        </p>
      )}

      {step === 1 && (
        <div className="card mt-4 grid gap-4">
          <div>
            <label className="text-base font-semibold" htmlFor="afl-url">
              Paste the link here
            </label>
            <p className="text-sm text-gray-500">
              YouTube, Facebook, GitHub, or any website showing a
              skill or MCP tool.
            </p>
            <input id="afl-url" className={`${inputCls} mt-2`} value={url}
              placeholder="https://…"
              disabled={readOnly}
              onChange={(e) => setUrl(e.target.value)} />
          </div>
          <div>
            <label className="text-sm font-semibold" htmlFor="afl-pasted">
              Or paste the description / transcript text
            </label>
            <textarea id="afl-pasted" className={`${inputCls} mt-2 min-h-28`}
              value={pasted} disabled={readOnly}
              placeholder="Copy the text from the video description or post and paste it here. This helps when a site will not let us read it."
              onChange={(e) => setPasted(e.target.value)} />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <label className="btn-ghost cursor-pointer">
              📁 Upload a file or zip instead
              <input type="file" className="hidden" disabled={readOnly}
                accept=".zip,.md,.txt,.json"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) void onFile(f);
                  e.target.value = "";
                }} />
            </label>
            {upload && (
              <span className="text-sm text-gray-500">
                {upload.filename} ready{" "}
                <button className="underline"
                  onClick={() => setUpload(null)}>remove</button>
              </span>
            )}
          </div>
          {needsPasted && sourceNote && (
            <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
              {sourceNote}
            </p>
          )}
          <button className="btn-primary justify-self-start px-5 py-2.5 text-base"
            disabled={readOnly || busy === "analyze" ||
              (!url.trim() && !pasted.trim() && !upload)}
            onClick={() => void analyze()}>
            {busy === "analyze"
              ? "Reading it for you…"
              : "Show me what this is →"}
          </button>
          {readOnly && (
            <p className="text-xs text-gray-500">
              Read-only mode — activate a licence to add skills.
            </p>
          )}
        </div>
      )}

      {step === 2 && draft && (
        <div className="card mt-4 grid gap-4">
          <div>
            <p className="text-sm text-gray-500">
              {draft.type === "mcp" ? "🔌 MCP tool" : "🧩 Skill"}
              {draft.source_title && ` · from “${draft.source_title}”`}
              {draft.license && ` · licence: ${draft.license}`}
            </p>
            {draft.source_url && (
              <p className="break-all text-xs text-gray-400">
                Source: {draft.source_url}
              </p>
            )}
            {sourceNote && (
              <p className="mt-1 text-xs text-gray-500">{sourceNote}</p>
            )}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="text-sm font-semibold" htmlFor="afl-name">
                Name
              </label>
              <input id="afl-name" className={`${inputCls} mt-1`}
                value={draft.name} disabled={readOnly}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </div>
            <div>
              <label className="text-sm font-semibold" htmlFor="afl-desc">
                Short description
              </label>
              <input id="afl-desc" className={`${inputCls} mt-1`}
                value={draft.description} disabled={readOnly}
                onChange={(e) =>
                  setDraft({ ...draft, description: e.target.value })} />
            </div>
          </div>

          <div>
            <p className="text-sm font-semibold">What it does</p>
            <p className="mt-1 text-sm">{draft.what_it_does}</p>
          </div>
          {list("Steps your agent will follow", draft.steps)}
          {list("Tools it uses", draft.tools)}
          {list("You may need", draft.requirements)}
          {list("Permissions it needs", draft.permissions)}
          {list("Things to be careful about", draft.risks)}

          {draft.type === "mcp" && draft.mcp && (
            <div className="rounded-md bg-gray-50 p-3 dark:bg-slate-900">
              <p className="text-sm font-semibold">
                It will run this command (only when you switch it on):
              </p>
              <code className="mt-1 block break-all text-sm">
                {draft.mcp.command} {draft.mcp.args.join(" ")}
              </code>
              {draft.mcp.env_names.map((name) => (
                <div key={name} className="mt-3">
                  <label className="text-sm font-medium"
                    htmlFor={`env-${name}`}>
                    {name} (your own key — stored safely, never shown)
                  </label>
                  <input id={`env-${name}`} type="password"
                    className={`${inputCls} mt-1`} disabled={readOnly}
                    autoComplete="off"
                    value={envValues[name] ?? ""}
                    onChange={(e) => setEnvValues(
                      { ...envValues, [name]: e.target.value })} />
                </div>
              ))}
            </div>
          )}

          {draft.type === "skill" && draft.skill_md && (
            <details>
              <summary className="cursor-pointer text-sm font-semibold">
                See the skill file we wrote for you
              </summary>
              <textarea className={`${inputCls} mt-2 min-h-56 font-mono text-xs`}
                value={draft.skill_md} disabled={readOnly}
                aria-label="Skill file"
                onChange={(e) =>
                  setDraft({ ...draft, skill_md: e.target.value })} />
            </details>
          )}

          {draft.warnings.length > 0 && (
            <div className={`rounded-md px-4 py-3 text-sm ${
              draft.blocked
                ? "bg-red-50 text-red-900 dark:bg-red-950 dark:text-red-100"
                : "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-100"
            }`}>
              <p className="font-semibold">
                {draft.blocked
                  ? "⛔ We found something dangerous — this cannot be installed as-is:"
                  : "⚠️ Please check these things first:"}
              </p>
              <ul className="mt-1 list-disc space-y-0.5 pl-5">
                {draft.warnings.map((w, i) => (
                  <li key={i}>{w.message}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="flex flex-wrap gap-2">
            <button className="btn-ghost" onClick={() => setStep(1)}>
              ← Back
            </button>
            <button className="btn-primary px-5 py-2.5 text-base"
              disabled={readOnly || busy === "install" || draft.blocked}
              onClick={() => void install()}>
              {busy === "install" ? "Installing…"
                : draft.blocked ? "Blocked — see warnings above"
                : "✅ Yes, install this"}
            </button>
          </div>
          <p className="text-xs text-gray-500">
            Nothing runs automatically. MCP tools stay switched off
            until you test and enable them.
          </p>
        </div>
      )}

      {step === 3 && (
        <div className="card mt-4 grid gap-3">
          <p className="text-base">🎉 {installedNote}</p>
          <button className="btn-ghost justify-self-start"
            onClick={() => {
              setStep(1); setUrl(""); setPasted("");
              setUpload(null); setDraft(null); setInstalledNote("");
            }}>
            Add another link
          </button>
        </div>
      )}

      {servers.length > 0 && (
        <>
          <h2 className="section-title mt-8">Your MCP tools</h2>
          <ul className="mt-3 grid gap-3">
            {servers.map((s) => (
              <li key={s.id} className="card">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <p className="text-sm font-semibold">
                      🔌 {s.name}
                      <span className="ml-2 text-xs font-normal text-gray-500">
                        {s.enabled ? s.status : "switched off"}
                      </span>
                    </p>
                    <code className="text-xs text-gray-500">
                      {s.command} {s.args.join(" ")}
                    </code>
                    {s.tools.length > 0 && (
                      <p className="mt-1 text-xs text-teal-700 dark:text-teal-300">
                        Tools found: {s.tools.join(", ")}
                      </p>
                    )}
                    {s.error && (
                      <p className="mt-1 text-xs text-red-600">{s.error}</p>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    <button className="btn-ghost"
                      disabled={readOnly || busy === s.id}
                      onClick={() => void serverAction(s.id,
                        () => addFromLink.mcpTest(s.id))}>
                      Test connection
                    </button>
                    <button className="btn-ghost"
                      disabled={readOnly || busy === s.id}
                      onClick={() => void serverAction(s.id,
                        () => addFromLink.mcpSetEnabled(s.id, !s.enabled))}>
                      {s.enabled ? "Switch off" : "Switch on"}
                    </button>
                    <button className="btn-ghost text-red-600"
                      disabled={readOnly || busy === s.id}
                      onClick={() => {
                        if (window.confirm(`Remove ${s.name}?`)) {
                          void serverAction(s.id,
                            () => addFromLink.mcpRemove(s.id));
                        }
                      }}>
                      Remove
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
