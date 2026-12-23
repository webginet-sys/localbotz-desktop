import { useCallback, useEffect, useMemo, useState } from "react";
import {
  buildStaticPreview,
  coding,
  formatBytes,
  type AppTemplate,
  type CodingTurn,
  type DeployGuide,
  type GeneratedApp,
} from "../lib/coding";
import {
  CodeEditor,
  ModelSelect,
  TurnView,
  codingInputCls,
} from "./CodingAgent";

/** App Builder — describe an app, generate it on your own computer,
 * preview it live, edit the code or ask the agent to change it, and
 * export a zip. LocalBotz does not host your app: the deploy guides
 * below show how to put the exported files on GitHub Pages,
 * Netlify, Vercel or your own VPS yourself. Generation and edits
 * run on your own official provider API keys (Hub aliases) or your
 * loaded local model — no pooled consumer logins, cookies or
 * proxies. */

const TEXT_EXT =
  /\.(html?|css|m?js|tsx?|jsx|json|md|txt|svg|xml|ya?ml|toml)$/i;

export default function AppBuilder({ readOnly }: { readOnly: boolean }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [template, setTemplate] = useState<AppTemplate>("static");

  const [apps, setApps] = useState<GeneratedApp[]>([]);
  const [app, setApp] = useState<GeneratedApp | null>(null);
  const [contents, setContents] = useState<Record<string, string>>({});
  const [openPath, setOpenPath] = useState("");
  const [editorText, setEditorText] = useState("");
  const [savedText, setSavedText] = useState("");

  const [instruction, setInstruction] = useState("");
  const [model, setModel] = useState<string>("hub-quality");
  const [turn, setTurn] = useState<CodingTurn | null>(null);
  const [editRunning, setEditRunning] = useState(false);

  const [exported, setExported] = useState<{
    zip_path: string;
    filename: string;
  } | null>(null);
  const [guides, setGuides] = useState<DeployGuide[]>([]);
  const [copied, setCopied] = useState("");

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const dirty = openPath !== "" && editorText !== savedText;
  const isStatic = (app?.template ?? "static") === "static";

  const previewDoc = useMemo(() => {
    if (!app || !isStatic) return null;
    // Use the editor's current text for the open file so unsaved
    // tweaks show in the preview too.
    const merged =
      openPath && dirty
        ? { ...contents, [openPath]: editorText }
        : contents;
    return buildStaticPreview(merged);
  }, [app, isStatic, contents, openPath, dirty, editorText]);

  /** Read every text file of an app (for the editor + preview). */
  const loadContents = useCallback(
    async (target: GeneratedApp): Promise<Record<string, string>> => {
      const files = (target.files ?? [])
        .filter((f) => TEXT_EXT.test(f.path) && (f.size ?? 0) <= 512 * 1024)
        .slice(0, 40);
      const entries = await Promise.allSettled(
        files.map(async (f) => {
          const r = await coding.readAppFile(target.slug, f.path);
          return [f.path, r.content ?? ""] as const;
        }),
      );
      const map: Record<string, string> = {};
      for (const entry of entries) {
        if (entry.status === "fulfilled") map[entry.value[0]] = entry.value[1];
      }
      return map;
    },
    [],
  );

  const selectApp = useCallback(
    async (target: GeneratedApp, keepOpenPath?: string) => {
      setApp(target);
      setExported(null);
      setTurn(null);
      setBusy(`load:${target.slug}`);
      try {
        const map = await loadContents(target);
        setContents(map);
        const preferred =
          keepOpenPath && map[keepOpenPath] !== undefined
            ? keepOpenPath
            : map["index.html"] !== undefined
              ? "index.html"
              : (target.files?.find((f) => TEXT_EXT.test(f.path))?.path ?? "");
        setOpenPath(preferred);
        setEditorText(preferred ? (map[preferred] ?? "") : "");
        setSavedText(preferred ? (map[preferred] ?? "") : "");
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setBusy("");
      }
    },
    [loadContents],
  );

  const refreshApps = useCallback(async (): Promise<GeneratedApp[]> => {
    try {
      const r = await coding.listApps();
      const list = r.apps ?? [];
      setApps(list);
      return list;
    } catch {
      setApps([]);
      return [];
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const [list, guideResult] = await Promise.allSettled([
        coding.listApps(),
        coding.deployGuides(),
      ]);
      if (cancelled) return;
      if (list.status === "fulfilled") setApps(list.value.apps ?? []);
      if (guideResult.status === "fulfilled")
        setGuides(guideResult.value.guides ?? []);
      setLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const generate = async () => {
    if (!name.trim() || !description.trim()) {
      setError("Give your app a name and describe what it should do.");
      return;
    }
    setBusy("generate");
    setError("");
    setNotice("");
    try {
      const r = await coding.generateApp(
        name.trim(),
        description.trim(),
        template,
      );
      setNotice(
        `Generated “${r.app.name}” (${r.app.template})${r.app.generated_by ? ` with ${r.app.generated_by}` : ""}. Files are on this computer at ${r.app.path}.`,
      );
      await refreshApps();
      await selectApp(r.app);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const openFile = async (path: string) => {
    if (!app) return;
    if (contents[path] !== undefined) {
      setOpenPath(path);
      setEditorText(contents[path]);
      setSavedText(contents[path]);
      return;
    }
    setBusy(`file:${path}`);
    setError("");
    try {
      const r = await coding.readAppFile(app.slug, path);
      setContents((prev) => ({ ...prev, [path]: r.content ?? "" }));
      setOpenPath(path);
      setEditorText(r.content ?? "");
      setSavedText(r.content ?? "");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveFile = async () => {
    if (!app || !openPath) return;
    setBusy("save-file");
    setError("");
    try {
      await coding.writeAppFile(app.slug, openPath, editorText);
      setSavedText(editorText);
      setContents((prev) => ({ ...prev, [openPath]: editorText }));
      setNotice(`Saved ${openPath}. The preview is up to date.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const refreshPreview = async () => {
    if (!app) return;
    setBusy("refresh");
    setError("");
    try {
      const list = await refreshApps();
      const fresh = list.find((a) => a.slug === app.slug) ?? app;
      await selectApp(fresh, openPath || undefined);
      setNotice("Reloaded the app files from disk.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const runEdit = async () => {
    if (!app) return;
    if (!instruction.trim()) {
      setError("Describe the change you want first.");
      return;
    }
    setEditRunning(true);
    setError("");
    setNotice("");
    setTurn(null);
    try {
      const r = await coding.runTask(app.path, instruction.trim(), model);
      setTurn(r.turn);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setEditRunning(false);
    }
  };

  const decideTurn = async (
    action: "accept" | "reject" | "undo",
    path?: string,
  ) => {
    if (!app || !turn) return;
    setBusy(`turn-${action}`);
    setError("");
    try {
      const r =
        action === "accept"
          ? await coding.acceptTurn(turn.id, path)
          : action === "reject"
            ? await coding.rejectTurn(turn.id, path)
            : await coding.undoTurn(turn.id);
      setTurn(r.turn);
      setNotice(
        action === "undo"
          ? "Edit undone."
          : `${action === "accept" ? "Accepted" : "Rejected"} ${path ?? "all changes"}.`,
      );
      // Reload files so the editor + preview match what is on disk,
      // but keep the turn visible for the remaining decisions.
      const list = await refreshApps();
      const fresh = list.find((a) => a.slug === app.slug) ?? app;
      setApp(fresh);
      const map = await loadContents(fresh);
      setContents(map);
      if (openPath && map[openPath] !== undefined && !dirty) {
        setEditorText(map[openPath]);
        setSavedText(map[openPath]);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const exportZip = async () => {
    if (!app) return;
    setBusy("export");
    setError("");
    try {
      const r = await coding.exportApp(app.slug);
      setExported(r);
      setNotice(`Exported ${r.filename}.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const copyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(label);
      setTimeout(() => setCopied(""), 2000);
    } catch {
      setError("Copy failed — select the text and copy it manually.");
    }
  };

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">App Builder</h1>
      <p className="page-sub">
        Describe an app and LocalBotz builds it on your own computer.
        Preview it live, edit the code, ask the agent for changes, then
        export a zip. Honest note: no hosting is included — your app
        lives on this computer until you deploy the exported files
        yourself with the guides below.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}
      {readOnly && (
        <p className="mt-4 text-xs text-gray-500">
          Read-only mode — you can open, preview and copy deploy steps,
          but generating, editing and exporting need an active licence.
        </p>
      )}

      <div className="card mt-4">
        <h2 className="section-title">Describe your app</h2>
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <label className="block text-sm">
            <span className="mb-1 block text-xs text-gray-500">App name</span>
            <input
              className={codingInputCls}
              value={name}
              disabled={readOnly}
              placeholder="e.g. Bakery Menu"
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label className="block text-sm">
            <span className="mb-1 block text-xs text-gray-500">Template</span>
            <select
              className={codingInputCls}
              value={template}
              disabled={readOnly}
              onChange={(e) => setTemplate(e.target.value as AppTemplate)}
            >
              <option value="static">
                Static (HTML/CSS/JS — live preview here)
              </option>
              <option value="react">
                React (needs npm to run — code view here)
              </option>
            </select>
          </label>
          <label className="block text-sm md:col-span-2">
            <span className="mb-1 block text-xs text-gray-500">
              What should the app do?
            </span>
            <textarea
              className={`${codingInputCls} min-h-24`}
              value={description}
              disabled={readOnly}
              placeholder="e.g. A one-page menu for my bakery with prices, opening hours and a WhatsApp order button. Warm colours."
              onChange={(e) => setDescription(e.target.value)}
            />
          </label>
        </div>
        <button
          className="btn-primary mt-3"
          disabled={readOnly || busy !== ""}
          onClick={() => void generate()}
        >
          {busy === "generate" ? "Generating…" : "Generate app"}
        </button>

        <h3 className="section-title mt-6">Your apps</h3>
        {loading ? (
          <p className="mt-2 text-sm text-gray-500">Loading your apps…</p>
        ) : apps.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500">
            No apps yet — generate your first one above.
          </p>
        ) : (
          <ul className="mt-2 divide-y divide-gray-100 dark:divide-slate-800">
            {apps.map((a) => (
              <li
                key={a.slug}
                className="flex flex-wrap items-center gap-2 py-2 text-sm"
              >
                <span className="font-semibold">{a.name}</span>
                <span className="pill">{a.template}</span>
                {a.generated_by && (
                  <span className="text-xs text-gray-500">
                    by {a.generated_by}
                  </span>
                )}
                <span
                  className="min-w-0 flex-1 truncate font-mono text-xs text-gray-500"
                  title={a.path}
                >
                  {a.path}
                </span>
                <button
                  className={app?.slug === a.slug ? "btn-primary" : "btn-ghost"}
                  disabled={busy !== ""}
                  onClick={() => void selectApp(a)}
                >
                  {busy === `load:${a.slug}` ? "Opening…" : "Open"}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {app && (
        <>
          <div className="mt-4 grid items-start gap-4 lg:grid-cols-2">
            <div className="card min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="section-title min-w-0 flex-1 truncate">
                  {app.name}
                  <span className="ml-2 text-sm font-normal text-gray-500">
                    {app.template}
                    {app.generated_by ? ` · by ${app.generated_by}` : ""}
                  </span>
                </h2>
                <button
                  className="btn-ghost"
                  disabled={busy !== ""}
                  onClick={() => void refreshPreview()}
                >
                  Reload from disk
                </button>
              </div>
              <p
                className="mt-1 truncate font-mono text-xs text-gray-500"
                title={app.path}
              >
                {app.path}
              </p>

              {(app.files ?? []).length === 0 ? (
                <p className="mt-3 text-sm text-gray-500">
                  No file list came back for this app. Try “Reload from
                  disk”, or generate it again.
                </p>
              ) : (
                <ul className="mt-3 flex flex-wrap gap-2">
                  {(app.files ?? []).map((f) => (
                    <li key={f.path}>
                      <button
                        className={
                          f.path === openPath ? "btn-primary" : "btn-ghost"
                        }
                        disabled={busy === `file:${f.path}`}
                        title={f.path}
                        onClick={() => void openFile(f.path)}
                      >
                        📄 {f.path}
                        {f.size !== undefined && (
                          <span className="ml-1 text-xs opacity-70">
                            {formatBytes(f.size)}
                          </span>
                        )}
                      </button>
                    </li>
                  ))}
                </ul>
              )}

              <div className="mt-3 flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 truncate font-mono text-sm font-semibold">
                  {openPath || "No file selected"}
                  {dirty && (
                    <span className="ml-2 font-sans text-sm font-normal text-orange-600 dark:text-orange-300">
                      ● unsaved changes
                    </span>
                  )}
                </span>
                <button
                  className="btn-primary"
                  disabled={readOnly || !openPath || !dirty || busy !== ""}
                  onClick={() => void saveFile()}
                >
                  {busy === "save-file" ? "Saving…" : "Save file"}
                </button>
              </div>
              <div className="mt-2">
                <CodeEditor
                  value={editorText}
                  onChange={setEditorText}
                  readOnly={readOnly || !openPath}
                  heightCls="h-80"
                  placeholder="Pick a file above to view and edit its code."
                />
              </div>
            </div>

            <div className="card min-w-0">
              <h2 className="section-title">Live preview</h2>
              {isStatic ? (
                previewDoc ? (
                  <>
                    <iframe
                      title={`Preview of ${app.name}`}
                      className="mt-3 h-[28rem] w-full rounded-md border border-gray-300 bg-white dark:border-slate-600"
                      sandbox="allow-scripts"
                      srcDoc={previewDoc}
                    />
                    <p className="mt-2 text-xs text-gray-500">
                      Preview runs your index.html with its CSS and JS
                      inlined, in a sandboxed frame. Unsaved edits to
                      the open file show here too — save to keep them.
                    </p>
                  </>
                ) : (
                  <p className="mt-3 text-sm text-gray-500">
                    No index.html found yet, so there is nothing to
                    preview. Reload from disk, or check the file list.
                  </p>
                )
              ) : (
                <div className="mt-3 rounded-md bg-teal-50 px-4 py-3 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
                  <p className="font-semibold">
                    React apps cannot preview inside LocalBotz.
                  </p>
                  <p className="mt-1">
                    React needs a build step (npm) before a browser can
                    run it. Read and edit the code on the left, export
                    the zip below, then run{" "}
                    <code className="font-mono">npm install</code> and{" "}
                    <code className="font-mono">npm run dev</code> in the
                    exported folder — or follow a deploy guide, which
                    builds it for you.
                  </p>
                </div>
              )}

              <h3 className="section-title mt-6">Export</h3>
              <p className="mt-1 text-sm text-gray-500">
                Pack this app into a zip on this computer, ready to
                upload to a host or share.
              </p>
              <button
                className="btn-primary mt-2"
                disabled={readOnly || busy !== ""}
                onClick={() => void exportZip()}
              >
                {busy === "export" ? "Exporting…" : "Export zip"}
              </button>
              {exported && (
                <p className="mt-2 text-sm">
                  Saved{" "}
                  <span className="font-semibold">{exported.filename}</span>{" "}
                  at{" "}
                  <span className="font-mono text-xs break-all">
                    {exported.zip_path}
                  </span>
                  <button
                    className="btn-ghost ml-2"
                    onClick={() =>
                      void copyText("zip-path", exported.zip_path)
                    }
                  >
                    {copied === "zip-path" ? "Copied ✓" : "Copy path"}
                  </button>
                </p>
              )}
            </div>
          </div>

          <div className="card mt-4">
            <h2 className="section-title">Edit with chat</h2>
            <p className="mt-1 text-sm text-gray-500">
              Tell the agent what to change. You will see a diff for
              every file and choose what to accept — same as the
              Coding Agent page.
            </p>
            <textarea
              className={`${codingInputCls} mt-3 min-h-20`}
              value={instruction}
              disabled={readOnly || editRunning}
              placeholder="e.g. Make the header dark green and add a contact section with a phone number."
              onChange={(e) => setInstruction(e.target.value)}
            />
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <div className="w-64">
                <ModelSelect
                  value={model}
                  onChange={setModel}
                  disabled={readOnly || editRunning}
                />
              </div>
              <button
                className="btn-primary"
                disabled={readOnly || editRunning}
                onClick={() => void runEdit()}
              >
                {editRunning ? "Agent working…" : "Send instruction"}
              </button>
            </div>
            {editRunning && (
              <p className="mt-3 flex items-center gap-2 text-sm text-gray-500">
                <span className="inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-teal-500" />
                The agent is working through Context finder → Planner →
                Implementer → Reviewer → Tester…
              </p>
            )}
            {turn && !editRunning && (
              <TurnView
                turn={turn}
                readOnly={readOnly}
                busy={busy}
                onAccept={(path) => void decideTurn("accept", path)}
                onReject={(path) => void decideTurn("reject", path)}
                onUndo={() => void decideTurn("undo")}
              />
            )}
          </div>
        </>
      )}

      <div className="card mt-4">
        <h2 className="section-title">Put your app online (deploy guides)</h2>
        <p className="mt-1 text-sm text-gray-500">
          LocalBotz does not host your app and does not upload anything
          for you. Export the zip, then follow one of these guides to
          publish it on GitHub Pages, Netlify, Vercel or your own VPS.
          Hosting accounts and any costs are yours.
        </p>
        {guides.length === 0 ? (
          <p className="mt-3 text-sm text-gray-500">
            {loading
              ? "Loading deploy guides…"
              : "Deploy guides are not available yet — check back after the app updates."}
          </p>
        ) : (
          <div className="mt-4 grid items-start gap-3 md:grid-cols-2">
            {guides.map((guide) => (
              <div
                key={guide.id}
                className="rounded-md border border-gray-200 p-4 dark:border-slate-700"
              >
                <h3 className="font-semibold">{guide.title}</h3>
                {(guide.steps ?? []).length > 0 && (
                  <ol className="mt-2 list-decimal space-y-1 pl-5 text-sm text-gray-600 dark:text-slate-300">
                    {guide.steps.map((step, i) => (
                      <li key={i}>{step}</li>
                    ))}
                  </ol>
                )}
                {(guide.commands ?? []).length > 0 && (
                  <div className="mt-3">
                    <pre className="overflow-auto rounded-md bg-gray-50 p-3 font-mono text-xs whitespace-pre-wrap dark:bg-slate-900">
                      {guide.commands.join("\n")}
                    </pre>
                    <button
                      className="btn-ghost mt-2"
                      onClick={() =>
                        void copyText(
                          `guide:${guide.id}`,
                          guide.commands.join("\n"),
                        )
                      }
                    >
                      {copied === `guide:${guide.id}`
                        ? "Copied ✓"
                        : "Copy commands"}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
