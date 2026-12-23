import { useCallback, useEffect, useState } from "react";
import {
  gateway,
  pluginPages,
  pluginTools,
  scanVerdict,
  type Plugin,
  type PluginManifest,
  type PluginScan,
} from "../lib/gateway";

interface ScanState {
  source: string;
  scan: PluginScan;
  manifest: PluginManifest;
}

function verdictPill(scan: PluginScan | null | undefined) {
  const verdict = scanVerdict(scan);
  if (verdict === "block") return <span className="pill bad">scan: blocked</span>;
  if (verdict === "warn") return <span className="pill warn">scan: warnings</span>;
  return <span className="pill">scan: ok</span>;
}

function ScanReport({ scan }: { scan: PluginScan }) {
  const findings = scan.findings ?? [];
  const verdict = scanVerdict(scan);
  return (
    <div className="mt-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">Safety scan</span>
        {verdictPill(scan)}
      </div>
      {findings.length === 0 ? (
        <p className="mt-1 text-sm text-gray-500">
          {verdict === "ok"
            ? "No problems found."
            : "The scan did not pass cleanly. Review before installing."}
        </p>
      ) : (
        <ul className="mt-2 space-y-1 text-sm">
          {findings.map((f, i) => {
            const sev = String(f.severity ?? f.level ?? "info").toLowerCase();
            return (
              <li
                key={i}
                className="rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
              >
                <span
                  className={`pill ${
                    sev === "block" || sev === "error" || sev === "critical"
                      ? "bad"
                      : sev === "warn" || sev === "warning"
                        ? "warn"
                        : ""
                  }`}
                >
                  {sev}
                </span>{" "}
                <span className="font-medium">{f.title ?? f.pattern ?? f.kind ?? "Finding"}</span>
                {(f.message ?? f.detail) && (
                  <div className="mt-0.5 text-gray-600 dark:text-gray-300">
                    {f.message ?? f.detail}
                  </div>
                )}
                {f.file && (
                  <div className="text-xs text-gray-400">
                    <code>
                      {f.file}
                      {f.line ? `:${f.line}` : ""}
                    </code>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Plugins — install from a local folder or a GitHub URL, but only
 * after a safety scan. A blocked scan cannot be installed; warnings
 * need an explicit approval tick. Plugin tools run only with an
 * approval tick, one run at a time. */
export default function Plugins({ readOnly }: { readOnly: boolean }) {
  const [plugins, setPlugins] = useState<Plugin[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [source, setSource] = useState("");
  const [scanState, setScanState] = useState<ScanState | null>(null);
  const [approveInstall, setApproveInstall] = useState(false);
  // Per-tool run state, keyed "slug:tool".
  const [toolArgs, setToolArgs] = useState<Record<string, string>>({});
  const [toolApproved, setToolApproved] = useState<Record<string, boolean>>({});
  const [toolOutput, setToolOutput] = useState<
    Record<string, { output: string; exitCode: number } | { error: string }>
  >({});

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setPlugins(await gateway.plugins());
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const scan = async () => {
    const src = source.trim();
    if (!src) return;
    setBusy("scan");
    setNotice("");
    setScanState(null);
    setApproveInstall(false);
    try {
      const r = await gateway.scanPlugin(src);
      setScanState({ source: src, scan: r.scan, manifest: r.manifest ?? {} });
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const install = async () => {
    if (!scanState) return;
    setBusy("install");
    setNotice("");
    try {
      const r = await gateway.installPlugin(scanState.source, approveInstall);
      setNotice(
        `Plugin “${r.plugin.manifest?.name ?? r.plugin.slug}” installed. ` +
          "It stays off until you enable it below.",
      );
      setSource("");
      setScanState(null);
      setApproveInstall(false);
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const setEnabled = async (plugin: Plugin, enabled: boolean) => {
    setBusy(plugin.slug);
    setNotice("");
    try {
      await gateway.setPluginEnabled(plugin.slug, enabled);
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const remove = async (plugin: Plugin) => {
    const name = plugin.manifest?.name ?? plugin.slug;
    if (!window.confirm(`Remove plugin “${name}”? Its files are deleted from this PC.`))
      return;
    setBusy(plugin.slug);
    setNotice("");
    try {
      await gateway.removePlugin(plugin.slug);
      setNotice(`Plugin “${name}” removed.`);
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const runTool = async (plugin: Plugin, toolName: string) => {
    const key = `${plugin.slug}:${toolName}`;
    let args: Record<string, unknown> = {};
    const rawArgs = (toolArgs[key] ?? "").trim();
    if (rawArgs) {
      try {
        const parsed: unknown = JSON.parse(rawArgs);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
          throw new Error("not an object");
        args = parsed as Record<string, unknown>;
      } catch {
        setToolOutput((o) => ({
          ...o,
          [key]: { error: 'Arguments must be a JSON object, e.g. {"text": "hello"}.' },
        }));
        return;
      }
    }
    setBusy(key);
    try {
      const r = await gateway.runPluginTool(
        plugin.slug,
        toolName,
        args,
        Boolean(toolApproved[key]),
      );
      setToolOutput((o) => ({
        ...o,
        [key]: { output: r.output ?? "", exitCode: r.exit_code },
      }));
    } catch (e) {
      setToolOutput((o) => ({ ...o, [key]: { error: (e as Error).message } }));
    } finally {
      setBusy("");
    }
  };

  const scanVerdictNow = scanState ? scanVerdict(scanState.scan) : null;

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Plugins</h1>
          <p className="page-sub">
            Add extra tools and pages from a local folder or a GitHub URL.
            Every plugin is safety-scanned before it can be installed, and
            its tools run only when you approve each run.
            {readOnly ? " Read-only mode: installing and running are off." : ""}
          </p>
        </div>
        <button className="btn-ghost" onClick={() => void refresh()} disabled={loading}>
          {loading ? "Checking…" : "Refresh"}
        </button>
      </div>

      {error && (
        <div className="mt-6 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          <p>Could not load plugins: {error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh()}>
            Try again
          </button>
        </div>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="card mt-4">
        <h2 className="section-title">Install a plugin</h2>
        <label className="label" htmlFor="plugin-source">
          Local folder path or GitHub URL
        </label>
        <div className="flex flex-wrap gap-2">
          <input
            id="plugin-source"
            className="input min-w-64 flex-1"
            placeholder="C:\\plugins\\my-plugin  or  https://github.com/owner/repo"
            value={source}
            onChange={(e) => {
              setSource(e.target.value);
              setScanState(null);
              setApproveInstall(false);
            }}
          />
          <button
            className="btn-primary"
            disabled={busy === "scan" || !source.trim()}
            onClick={() => void scan()}
          >
            {busy === "scan" ? "Scanning…" : "Scan first"}
          </button>
        </div>
        <p className="mt-2 text-xs text-gray-500">
          Nothing is installed by scanning. Only install plugins from people
          you trust — a plugin's tools run on this PC when you approve them.
        </p>

        {scanState && (
          <div className="mt-4 rounded-md border border-gray-200 px-4 py-3 dark:border-slate-700">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">
                {scanState.manifest.name ?? "Unnamed plugin"}
              </span>
              {scanState.manifest.version && (
                <span className="text-xs text-gray-500">
                  v{scanState.manifest.version}
                </span>
              )}
              {scanState.manifest.author && (
                <span className="text-xs text-gray-500">
                  by {scanState.manifest.author}
                </span>
              )}
            </div>
            {scanState.manifest.description && (
              <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
                {scanState.manifest.description}
              </p>
            )}
            <p className="mt-1 text-xs text-gray-500">
              {pluginTools(scanState.manifest).length} tool(s)
              {pluginPages(scanState.manifest).length > 0
                ? ` · pages: ${pluginPages(scanState.manifest).join(", ")}`
                : ""}
              {Array.isArray(scanState.manifest.permissions) &&
              scanState.manifest.permissions.length > 0
                ? ` · asks for: ${scanState.manifest.permissions.join(", ")}`
                : ""}
            </p>
            <ScanReport scan={scanState.scan} />
            {scanVerdictNow === "block" ? (
              <p className="mt-3 text-sm font-medium text-red-700 dark:text-red-300">
                This plugin is blocked by the safety scan and cannot be
                installed.
              </p>
            ) : (
              <>
                {scanVerdictNow === "warn" && (
                  <label className="mt-3 flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={approveInstall}
                      disabled={readOnly}
                      onChange={(e) => setApproveInstall(e.target.checked)}
                    />
                    <span>
                      I read the warnings above and approve installing this
                      plugin anyway.
                    </span>
                  </label>
                )}
                <button
                  className="btn-primary mt-3"
                  disabled={
                    readOnly ||
                    busy === "install" ||
                    (scanVerdictNow === "warn" && !approveInstall)
                  }
                  onClick={() => void install()}
                >
                  {busy === "install" ? "Installing…" : "Install plugin"}
                </button>
              </>
            )}
          </div>
        )}
      </div>

      <h2 className="mt-6 mb-2 text-xs font-bold tracking-wide text-gray-400 uppercase">
        Installed plugins
      </h2>
      {loading && !plugins.length && !error ? (
        <p className="text-sm text-gray-500">Loading plugins…</p>
      ) : plugins.length === 0 ? (
        <div className="card text-sm text-gray-500">
          No plugins installed yet. Scan a local folder or GitHub URL above
          to add one.
        </div>
      ) : (
        <div className="space-y-3">
          {plugins.map((plugin) => {
            const tools = pluginTools(plugin.manifest);
            const pages = pluginPages(plugin.manifest);
            return (
              <div key={plugin.slug} className="card">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">
                        {plugin.manifest?.name ?? plugin.slug}
                      </span>
                      {plugin.manifest?.version && (
                        <span className="text-xs text-gray-500">
                          v{plugin.manifest.version}
                        </span>
                      )}
                      <span className={`pill ${plugin.enabled ? "" : "warn"}`}>
                        {plugin.enabled ? "enabled" : "disabled"}
                      </span>
                      {plugin.scan && verdictPill(plugin.scan)}
                    </div>
                    {plugin.manifest?.description && (
                      <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
                        {plugin.manifest.description}
                      </p>
                    )}
                    <div className="text-xs text-gray-400">
                      <code>{plugin.slug}</code>
                    </div>
                  </div>
                  <div className="flex gap-2">
                    <button
                      className="btn-ghost !py-1 text-sm"
                      disabled={readOnly || busy === plugin.slug}
                      onClick={() => void setEnabled(plugin, !plugin.enabled)}
                    >
                      {plugin.enabled ? "Disable" : "Enable"}
                    </button>
                    <button
                      className="btn-ghost !py-1 text-sm"
                      disabled={readOnly || busy === plugin.slug}
                      onClick={() => void remove(plugin)}
                    >
                      Remove
                    </button>
                  </div>
                </div>

                {pages.length > 0 && (
                  <p className="mt-3 text-sm text-gray-500">
                    Pages from this plugin: {pages.join(", ")}. They are
                    listed here for review; open them from the app navigation
                    when the plugin is enabled.
                  </p>
                )}

                {tools.length > 0 && (
                  <div className="mt-3 space-y-3">
                    <h3 className="text-sm font-semibold">Tools</h3>
                    {tools.map((tool) => {
                      const key = `${plugin.slug}:${tool.name}`;
                      const out = toolOutput[key];
                      return (
                        <div
                          key={tool.name}
                          className="rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                        >
                          <div className="font-medium">
                            <code className="text-sm">{tool.name}</code>
                          </div>
                          {typeof tool.description === "string" && tool.description && (
                            <p className="text-sm text-gray-500">{tool.description}</p>
                          )}
                          <label className="label mt-2" htmlFor={`args-${key}`}>
                            Arguments (JSON, optional)
                          </label>
                          <textarea
                            id={`args-${key}`}
                            className="input min-h-16 font-mono text-sm"
                            placeholder='{"text": "hello"}'
                            disabled={readOnly || !plugin.enabled}
                            value={toolArgs[key] ?? ""}
                            onChange={(e) =>
                              setToolArgs((a) => ({ ...a, [key]: e.target.value }))
                            }
                          />
                          <div className="mt-2 flex flex-wrap items-center gap-3">
                            <label className="flex items-center gap-2 text-sm">
                              <input
                                type="checkbox"
                                checked={Boolean(toolApproved[key])}
                                disabled={readOnly || !plugin.enabled}
                                onChange={(e) =>
                                  setToolApproved((a) => ({
                                    ...a,
                                    [key]: e.target.checked,
                                  }))
                                }
                              />
                              I approve running this tool once
                            </label>
                            <button
                              className="btn-primary !py-1 text-sm"
                              disabled={
                                readOnly ||
                                !plugin.enabled ||
                                !toolApproved[key] ||
                                busy === key
                              }
                              onClick={() => void runTool(plugin, tool.name)}
                            >
                              {busy === key ? "Running…" : "Run"}
                            </button>
                            {!plugin.enabled && (
                              <span className="text-xs text-gray-500">
                                Enable the plugin to run its tools.
                              </span>
                            )}
                          </div>
                          {out && "error" in out && (
                            <p className="mt-2 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
                              {out.error}
                            </p>
                          )}
                          {out && "output" in out && (
                            <div className="mt-2">
                              <div className="text-xs text-gray-500">
                                Exit code {out.exitCode}
                              </div>
                              <pre className="mt-1 max-h-64 overflow-auto rounded-md bg-gray-50 px-3 py-2 text-sm whitespace-pre-wrap dark:bg-slate-800">
                                {out.output || "(no output)"}
                              </pre>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
