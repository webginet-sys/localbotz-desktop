import { useCallback, useEffect, useState } from "react";
import type { LicenseState } from "../../lib/types";
import { mcpApi } from "../../lib/libraryMcp";
import type { McpLog, McpServer } from "../../lib/libraryMcp";

const SOURCES = ["claude", "cursor", "file", "json"] as const;

const STATUS_STYLE: Record<McpServer["status"], string> = {
  running: "bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200",
  stopped: "bg-gray-100 text-gray-600 dark:bg-slate-700 dark:text-slate-300",
  error: "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200",
};

/** One arg per line; env as KEY=VALUE lines. Saved values are never
 * shown back, so editing env means re-entering the values. */
function parseArgs(text: string): string[] {
  return text.split("\n").map((l) => l.trim()).filter(Boolean);
}

function parseEnv(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const eq = trimmed.indexOf("=");
    if (eq <= 0) throw new Error(`Bad env line "${trimmed}" — use KEY=value.`);
    out[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1).trim();
  }
  return out;
}

/** MCP servers tab — import from Claude, Cursor, a file, or pasted
 * JSON; each server can be edited, disabled, removed, restarted,
 * signed in, and its logs opened. Enabling/restart runs one short
 * probe (no process is kept running); live tool calling is a later
 * step, so "Running" here means the probe found the server's tools.
 */
export default function McpTab({
  license,
  readOnly,
}: {
  license: LicenseState;
  readOnly: boolean;
}) {
  const plan = license.claims?.plan ?? "free";
  const freeLimit = plan === "free" ? 1 : null;
  const [servers, setServers] = useState<McpServer[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  const [showAdd, setShowAdd] = useState(false);
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [argsText, setArgsText] = useState("");
  const [envText, setEnvText] = useState("");

  const [importSource, setImportSource] =
    useState<(typeof SOURCES)[number]>("claude");
  const [importText, setImportText] = useState("");

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editCommand, setEditCommand] = useState("");
  const [editArgs, setEditArgs] = useState("");
  const [editEnv, setEditEnv] = useState("");

  const [signingId, setSigningId] = useState<string | null>(null);
  const [signToken, setSignToken] = useState("");

  const [logsId, setLogsId] = useState<string | null>(null);
  const [logs, setLogs] = useState<Record<string, McpLog[]>>({});

  const load = useCallback(async () => {
    setError("");
    try {
      setServers(await mcpApi.list());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load MCP servers.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function run<T>(key: string, fn: () => Promise<T>): Promise<T | null> {
    setBusy(key);
    setError("");
    try {
      return await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
      return null;
    } finally {
      setBusy("");
    }
  }

  async function refreshAfter<T>(key: string, fn: () => Promise<T>) {
    const result = await run(key, fn);
    if (result !== null) await load();
    return result;
  }

  function startEdit(srv: McpServer) {
    setEditingId(srv.id);
    setEditName(srv.name);
    setEditCommand(srv.command);
    setEditArgs(srv.args.join("\n"));
    setEditEnv("");
  }

  async function saveEdit(srv: McpServer) {
    let env: Record<string, string>;
    try {
      env = parseEnv(editEnv);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Bad env.");
      return;
    }
    const patch: Partial<McpServer> = {
      name: editName,
      command: editCommand,
      args: parseArgs(editArgs),
    };
    if (editEnv.trim()) patch.env = env;
    const updated = await run(`edit-${srv.id}`, () =>
      mcpApi.update(srv.id, patch),
    );
    if (updated) {
      setEditingId(null);
      await load();
    }
  }

  async function openLogs(srv: McpServer) {
    if (logsId === srv.id) {
      setLogsId(null);
      return;
    }
    const lines = await run(`logs-${srv.id}`, () => mcpApi.logs(srv.id));
    if (lines) {
      setLogs((prev) => ({ ...prev, [srv.id]: lines }));
      setLogsId(srv.id);
    }
  }

  function onFilePicked(file: File | undefined) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => setImportText(String(reader.result ?? ""));
    reader.readAsText(file);
  }

  const atLimit = freeLimit !== null && servers.length >= freeLimit;

  if (loading) return <p className="text-sm text-gray-500">Loading MCP servers…</p>;

  return (
    <div>
      <p className="text-sm text-gray-500">
        Servers run locally and extend what agents can do. Enabling one
        probes it once to discover its tools — no server process is kept
        running.
        {freeLimit !== null && (
          <span className="pill ml-2">Free allows {freeLimit} MCP server</span>
        )}
      </p>
      {readOnly && (
        <p className="mt-2 text-sm text-amber-700">
          LocalBotz is read-only until you sign in again — servers cannot be changed.
        </p>
      )}
      {error && (
        <p className="mt-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-900 dark:text-red-200">
          {error}
        </p>
      )}

      {/* Add + import */}
      <div className="mt-4 flex flex-wrap gap-2">
        <button
          className="btn-primary"
          disabled={readOnly || atLimit || busy !== ""}
          onClick={() => setShowAdd((v) => !v)}
        >
          Add server
        </button>
      </div>
      {atLimit && !readOnly && (
        <p className="mt-2 text-sm text-gray-500">
          Free allows 1 MCP server. Upgrade to add more.
        </p>
      )}

      {showAdd && (
        <div className="card mt-4 space-y-3">
          <div>
            <label className="label">Name</label>
            <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Files" />
          </div>
          <div>
            <label className="label">Command</label>
            <input className="input" value={command} onChange={(e) => setCommand(e.target.value)} placeholder="e.g. npx or /usr/local/bin/my-server" />
            <p className="mt-1 text-xs text-gray-500">A plain executable path or name — no pipes or redirects.</p>
          </div>
          <div>
            <label className="label">Args (one per line)</label>
            <textarea className="input" rows={2} value={argsText} onChange={(e) => setArgsText(e.target.value)} placeholder={"-y\n@scope/my-mcp-server"} />
          </div>
          <div>
            <label className="label">Env (KEY=value, one per line)</label>
            <textarea className="input" rows={2} value={envText} onChange={(e) => setEnvText(e.target.value)} placeholder="API_KEY=…" />
            <p className="mt-1 text-xs text-gray-500">Values are kept in the keychain, never shown back.</p>
          </div>
          <div className="flex gap-2">
            <button
              className="btn-primary"
              disabled={busy !== ""}
              onClick={async () => {
                let env: Record<string, string>;
                try {
                  env = parseEnv(envText);
                } catch (e) {
                  setError(e instanceof Error ? e.message : "Bad env.");
                  return;
                }
                const created = await run("add", () =>
                  mcpApi.create({ name, command, args: parseArgs(argsText), env }),
                );
                if (created) {
                  setShowAdd(false);
                  setName(""); setCommand(""); setArgsText(""); setEnvText("");
                  await load();
                }
              }}
            >
              Add server
            </button>
            <button className="btn-ghost" onClick={() => setShowAdd(false)}>Cancel</button>
          </div>
        </div>
      )}

      <div className="card mt-4 space-y-3">
        <h2 className="section-title">Import servers</h2>
        <div className="flex flex-wrap items-center gap-2">
          <select
            className="input w-auto"
            value={importSource}
            onChange={(e) => setImportSource(e.target.value as (typeof SOURCES)[number])}
          >
            {SOURCES.map((s) => (
              <option key={s} value={s}>
                {s === "claude" ? "Claude config" : s === "cursor" ? "Cursor config" : s === "file" ? "File" : "Pasted JSON"}
              </option>
            ))}
          </select>
          {(importSource === "file" || importSource === "claude" || importSource === "cursor") && (
            <input
              type="file"
              accept=".json,application/json"
              onChange={(e) => onFilePicked(e.target.files?.[0])}
            />
          )}
        </div>
        <textarea
          className="input font-mono text-xs"
          rows={5}
          value={importText}
          onChange={(e) => setImportText(e.target.value)}
          placeholder={
            importSource === "json"
              ? '{"name": "My server", "command": "npx", "args": ["-y", "@scope/server"]}'
              : '{"mcpServers": {"notes": {"command": "npx", "args": ["-y", "@scope/server"]}}}'
          }
        />
        <button
          className="btn-primary"
          disabled={readOnly || atLimit || busy !== "" || !importText.trim()}
          onClick={async () => {
            const imported = await run("import", () =>
              mcpApi.import({ source: importSource, data: importText }),
            );
            if (imported) {
              setImportText("");
              await load();
            }
          }}
        >
          Import
        </button>
      </div>

      {/* Server list */}
      {servers.length === 0 ? (
        <div className="card mt-6">
          <p className="font-medium">No MCP servers yet.</p>
          <p className="mt-1 text-sm text-gray-500">
            Add a server above, or import one from Claude, Cursor or a JSON
            file — its tools then extend what your agents can do.
          </p>
          <button
            className="btn-primary mt-3"
            disabled={readOnly || atLimit || busy !== ""}
            onClick={() => setShowAdd(true)}
          >
            Add your first server
          </button>
        </div>
      ) : (
        <div className="mt-6 space-y-4">
          {servers.map((srv) => (
            <div key={srv.id} className="card">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-semibold">{srv.name}</span>
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[srv.status]}`}>
                      {srv.status === "running" ? "Running" : srv.status === "error" ? "Error" : "Stopped"}
                    </span>
                    <span className="text-xs text-gray-500">
                      {srv.signed_in ? "Signed in" : "Not signed in"}
                    </span>
                  </div>
                  <p className="mt-1 font-mono text-xs text-gray-500">
                    {srv.command} {srv.args.join(" ")}
                  </p>
                  {srv.tools.length > 0 && (
                    <p className="mt-1 text-xs text-gray-500">
                      Tools: {srv.tools.join(", ")}
                    </p>
                  )}
                  {srv.error && (
                    <p className="mt-1 text-xs text-red-700 dark:text-red-300">
                      {srv.error}
                    </p>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  <button className="btn-ghost" disabled={readOnly || busy !== ""} onClick={() => startEdit(srv)}>Edit</button>
                  <button
                    className="btn-ghost"
                    disabled={readOnly || busy !== ""}
                    onClick={() => refreshAfter(`toggle-${srv.id}`, () =>
                      mcpApi.update(srv.id, { enabled: !srv.enabled }),
                    )}
                  >
                    {srv.enabled ? "Disable" : "Enable"}
                  </button>
                  <button
                    className="btn-ghost"
                    disabled={readOnly || busy !== ""}
                    onClick={() => refreshAfter(`restart-${srv.id}`, () => mcpApi.restart(srv.id))}
                  >
                    Restart
                  </button>
                  <button
                    className="btn-ghost"
                    disabled={readOnly || busy !== ""}
                    onClick={() => {
                      setSigningId(signingId === srv.id ? null : srv.id);
                      setSignToken("");
                    }}
                  >
                    Sign in
                  </button>
                  <button className="btn-ghost" disabled={busy !== ""} onClick={() => openLogs(srv)}>
                    {logsId === srv.id ? "Hide logs" : "Logs"}
                  </button>
                  <button
                    className="btn-ghost"
                    disabled={readOnly || busy !== ""}
                    onClick={async () => {
                      if (window.confirm(`Remove MCP server "${srv.name}"?`)) {
                        await refreshAfter(`del-${srv.id}`, () => mcpApi.remove(srv.id));
                      }
                    }}
                  >
                    Remove
                  </button>
                </div>
              </div>

              {editingId === srv.id && (
                <div className="mt-4 space-y-3 border-t border-gray-200 pt-4 dark:border-slate-700">
                  <div>
                    <label className="label">Name</label>
                    <input className="input" value={editName} onChange={(e) => setEditName(e.target.value)} />
                  </div>
                  <div>
                    <label className="label">Command</label>
                    <input className="input" value={editCommand} onChange={(e) => setEditCommand(e.target.value)} />
                  </div>
                  <div>
                    <label className="label">Args (one per line)</label>
                    <textarea className="input" rows={2} value={editArgs} onChange={(e) => setEditArgs(e.target.value)} />
                  </div>
                  <div>
                    <label className="label">Env (KEY=value — only sent values change; saved values are never shown)</label>
                    <textarea className="input" rows={2} value={editEnv} onChange={(e) => setEditEnv(e.target.value)} placeholder="API_KEY=new-value" />
                    {Object.keys(srv.env).length > 0 && (
                      <p className="mt-1 text-xs text-gray-500">Saved keys: {Object.keys(srv.env).join(", ")}</p>
                    )}
                  </div>
                  <div className="flex gap-2">
                    <button className="btn-primary" disabled={busy !== ""} onClick={() => saveEdit(srv)}>Save</button>
                    <button className="btn-ghost" onClick={() => setEditingId(null)}>Cancel</button>
                  </div>
                </div>
              )}

              {signingId === srv.id && (
                <div className="mt-4 flex flex-wrap gap-2 border-t border-gray-200 pt-4 dark:border-slate-700">
                  <input
                    className="input flex-1"
                    type="password"
                    value={signToken}
                    onChange={(e) => setSignToken(e.target.value)}
                    placeholder="Paste the server token"
                  />
                  <button
                    className="btn-primary"
                    disabled={busy !== "" || !signToken.trim()}
                    onClick={async () => {
                      const signed = await run(`signin-${srv.id}`, () =>
                        mcpApi.signIn(srv.id, signToken),
                      );
                      if (signed) {
                        setSigningId(null);
                        setSignToken("");
                        await load();
                      }
                    }}
                  >
                    Save token
                  </button>
                  <button className="btn-ghost" onClick={() => setSigningId(null)}>Cancel</button>
                </div>
              )}

              {logsId === srv.id && (
                <pre className="mt-4 max-h-48 overflow-auto rounded bg-gray-50 p-3 font-mono text-xs whitespace-pre-wrap dark:bg-slate-900">
                  {(logs[srv.id] ?? []).length === 0
                    ? "No log lines yet."
                    : (logs[srv.id] ?? [])
                        .map((l) => `${new Date(l.ts * 1000).toLocaleString()}  ${l.line}`)
                        .join("\n")}
                </pre>
              )}
            </div>
          ))}
        </div>
      )}
      {busy !== "" && <p className="mt-3 text-sm text-gray-500">Working…</p>}
    </div>
  );
}
