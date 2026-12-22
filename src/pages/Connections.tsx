import { useCallback, useEffect, useState } from "react";
import { sidecar, type ConnectionTool } from "../lib/sidecar";
import { getHubInfo, hub } from "../lib/hub";

/** Connections — connect installed coding agents to Creator Hub.
 * Connect shows exactly what will change first, creates a dedicated
 * agent hub key (role coder, budget, chosen alias), and the sidecar
 * writes that tool's config with a backup. Disconnect removes only
 * our entries. Tools' own logins/subscriptions are never touched. */
export default function Connections({ readOnly }: { readOnly: boolean }) {
  const [tools, setTools] = useState<ConnectionTool[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [alias, setAlias] = useState("hub-quality");
  const [budget, setBudget] = useState(0);
  const [preview, setPreview] = useState<{
    tool: ConnectionTool;
    changes: string[];
    configPath: string | null;
  } | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const r = await sidecar.connections();
      setTools(r.tools);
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

  const startConnect = async (tool: ConnectionTool) => {
    setBusy(tool.id);
    setNotice("");
    try {
      const info = await getHubInfo();
      const p = await sidecar.connectionPreview(tool.id, info.url, alias);
      setPreview({ tool, changes: p.changes, configPath: p.config_path });
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const confirmConnect = async () => {
    if (!preview) return;
    const tool = preview.tool;
    setBusy(tool.id);
    setNotice("");
    try {
      const info = await getHubInfo();
      // Dedicated agent key; plaintext goes straight into the tool
      // config via the sidecar and is never shown or stored here.
      const { key } = await hub.createAgentKey(tool.name, alias, budget);
      const r = await sidecar.connectionConnect(tool.id, info.url, key, alias);
      setNotice(
        `${tool.name} connected to Creator Hub (${alias}).` +
          (r.backup ? ` Backup saved: ${r.backup}` : "") +
          (r.note ? ` ${r.note}` : ""),
      );
      setPreview(null);
      await refresh();
    } catch (e) {
      setNotice(
        `${(e as Error).message} (Agent hub keys are a Team-plan feature; ` +
          `on Free/Pro use the Hub dashboard key in the generic entry.)`,
      );
    } finally {
      setBusy("");
    }
  };

  const disconnect = async (tool: ConnectionTool) => {
    if (!window.confirm(`Disconnect ${tool.name} from Creator Hub? Only LocalBotz entries are removed.`)) return;
    setBusy(tool.id);
    try {
      const r = await sidecar.connectionDisconnect(tool.id);
      setNotice(`${tool.name} disconnected.${r.note ? ` ${r.note}` : ""}`);
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const installed = tools.filter((t) => t.installed);
  const notInstalled = tools.filter((t) => !t.installed);

  const row = (tool: ConnectionTool) => (
    <div
      key={tool.id}
      className="flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 px-4 py-3 first:border-t-0 dark:border-slate-800"
    >
      <div className="flex items-center gap-3">
        <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-gray-900 text-base font-bold text-white dark:bg-slate-700">
          {tool.name.slice(0, 1)}
        </span>
        <div>
        <span className="font-medium">{tool.name}</span>{" "}
        <span
          className={`rounded px-1.5 py-0.5 text-xs ${
            tool.status === "connected"
              ? "bg-teal-100 text-teal-900 dark:bg-teal-900 dark:text-teal-100"
              : tool.status === "not_connected"
                ? "bg-amber-100 text-amber-900 dark:bg-amber-900 dark:text-amber-100"
                : "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300"
          }`}
        >
          ● {tool.status === "connected"
            ? "Connected"
            : tool.status === "not_connected"
              ? "Not connected"
              : "Not installed"}
        </span>
        {tool.mcp && <span className="ml-1 text-xs text-gray-500">MCP</span>}
        <div className="text-xs text-gray-500">{tool.note}</div>
        {tool.config_path && (
          <div className="text-xs text-gray-400">
            <code>{tool.config_path}</code>
          </div>
        )}
        </div>
      </div>
      <div className="flex gap-2">
        {tool.status === "connected" ? (
          <button className="btn-ghost !py-1 text-sm" disabled={busy === tool.id || readOnly}
            onClick={() => void disconnect(tool)}>
            Disconnect
          </button>
        ) : tool.installed ? (
          <button className="btn-primary !py-1 text-sm" disabled={busy === tool.id || readOnly}
            onClick={() => void startConnect(tool)}>
            {busy === tool.id ? "Checking…" : "Connect"}
          </button>
        ) : (
          tool.install_url && (
            <button className="btn-ghost !py-1 text-sm"
              onClick={() => window.open(tool.install_url, "_blank", "noopener")}>
              Install
            </button>
          )
        )}
      </div>
    </div>
  );

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <h1 className="page-title">Connections</h1>
      <p className="page-sub">
        Connect your coding agents to Creator Hub — one local API, your
        providers, load balancing and budgets. Each connection gets its
        own agent hub key; the tool's own login is never touched.
      </p>

      <div className="card mt-4 flex flex-wrap items-end gap-3">
        <label className="text-sm">
          <span className="mb-1 block text-xs text-gray-500">Model alias for connected tools</span>
          <select className="rounded-md border border-gray-300 bg-transparent px-2 py-1.5 dark:border-slate-600"
            value={alias} onChange={(e) => setAlias(e.target.value)}>
            <option value="hub-quality">hub-quality (best)</option>
            <option value="hub-fast">hub-fast</option>
            <option value="hub-cheap">hub-cheap (local/free)</option>
          </select>
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-xs text-gray-500">Monthly request budget (0 = unlimited)</span>
          <input type="number" min={0} className="w-36 rounded-md border border-gray-300 bg-transparent px-2 py-1.5 dark:border-slate-600"
            value={budget} onChange={(e) => setBudget(Math.max(0, Number(e.target.value) || 0))} />
        </label>
        <button className="btn-ghost ml-auto" onClick={() => void refresh()} disabled={loading}>
          {loading ? "Detecting…" : "Re-detect"}
        </button>
      </div>

      {error && (
        <div className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          Could not detect tools: {error}{" "}
          <button className="underline" onClick={() => void refresh()}>Retry</button>
        </div>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {preview && (
        <div className="card mt-4 border-teal-300 dark:border-teal-700">
          <h2 className="section-title">Connect {preview.tool.name}?</h2>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {preview.changes.map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
          {preview.configPath && (
            <p className="mt-2 text-xs text-gray-500">
              Config file: <code>{preview.configPath}</code>
            </p>
          )}
          <div className="mt-3 flex gap-2">
            <button className="btn-primary" disabled={busy === preview.tool.id}
              onClick={() => void confirmConnect()}>
              {busy === preview.tool.id ? "Connecting…" : "Yes, connect"}
            </button>
            <button className="btn-ghost" onClick={() => setPreview(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {loading && !tools.length ? (
        <p className="mt-6 text-sm text-gray-500">Detecting installed tools…</p>
      ) : (
        <>
          <h2 className="mt-6 mb-2 text-xs font-bold uppercase tracking-wide text-gray-400">Installed on your machine</h2>
          <div className="card !p-0 overflow-hidden">
            {installed.length ? installed.map(row) : (
              <p className="text-sm text-gray-500">No coding agents detected yet.</p>
            )}
          </div>
          {notInstalled.length > 0 && (
            <>
              <h2 className="mt-6 mb-2 text-xs font-bold uppercase tracking-wide text-gray-400">Not installed</h2>
              <div className="card !p-0 overflow-hidden">{notInstalled.map(row)}</div>
            </>
          )}
        </>
      )}
    </div>
  );
}
