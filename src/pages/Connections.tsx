import { useCallback, useEffect, useState } from "react";
import { sidecar, type ConnectionTool } from "../lib/sidecar";
import { getHubInfo, hub, HUB_ALIASES } from "../lib/hub";
import { gateway, type RoutingGroup } from "../lib/gateway";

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
  // Per-agent model choice (Phase 2C): current model + choices from
  // the sidecar, routing groups from the hub, custom text allowed.
  const [groups, setGroups] = useState<RoutingGroup[]>([]);
  const [agentModels, setAgentModels] = useState<
    Record<string, { current: string | null; choices: string[] }>
  >({});
  const [modelChoice, setModelChoice] = useState<Record<string, string>>({});
  const [customModel, setCustomModel] = useState<Record<string, string>>({});
  const [modelResult, setModelResult] = useState<Record<string, string>>({});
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
      // Routing groups + each installed agent's current model.
      // Failures here only empty the pickers; detection still worked.
      gateway
        .routingGroups()
        .then((g) => setGroups(g.groups))
        .catch(() => setGroups([]));
      for (const tool of r.tools.filter((t) => t.installed)) {
        gateway
          .agentModels(tool.id)
          .then((m) => {
            setAgentModels((v) => ({
              ...v,
              [tool.id]: { current: m.current, choices: m.choices ?? [] },
            }));
            if (m.current)
              setModelChoice((v) => (v[tool.id] ? v : { ...v, [tool.id]: m.current! }));
          })
          .catch(() => null);
      }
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


  const setModel = async (tool: ConnectionTool) => {
    const choice = modelChoice[tool.id] ?? "";
    const model = (choice === "__custom" ? customModel[tool.id] ?? "" : choice).trim();
    if (!model) return;
    setBusy(`model:${tool.id}`);
    setNotice("");
    try {
      const r = await gateway.setAgentModel(tool.id, model);
      setAgentModels((v) => ({
        ...v,
        [tool.id]: { current: r.model, choices: v[tool.id]?.choices ?? [] },
      }));
      setModelResult((v) => ({
        ...v,
        [tool.id]:
          `${tool.name} now uses ${r.model}` +
          (r.previous ? ` (was ${r.previous})` : "") +
          "." +
          (r.backup_path ? ` Config backup: ${r.backup_path}.` : "") +
          (r.config_path ? ` Config: ${r.config_path}.` : "") +
          " Only the model entry changed — the tool's own sign-in was not read or touched.",
      }));
    } catch (e) {
      setModelResult((v) => ({ ...v, [tool.id]: (e as Error).message }));
    } finally {
      setBusy("");
    }
  };

  /** Dropdown options for one agent: hub aliases, routing groups,
   * sidecar-reported choices, its current model, then custom text. */
  const modelOptions = (tool: ConnectionTool): { value: string; label: string }[] => {
    const seen = new Set<string>();
    const options: { value: string; label: string }[] = [];
    const add = (value: string, label: string) => {
      if (value && !seen.has(value)) {
        seen.add(value);
        options.push({ value, label });
      }
    };
    for (const a of HUB_ALIASES) add(a.id, `${a.id} — ${a.hint}`);
    for (const g of groups) add(g.name, `${g.name} (routing group)`);
    for (const c of agentModels[tool.id]?.choices ?? []) add(c, c);
    const current = agentModels[tool.id]?.current;
    if (current) add(current, `${current} (current)`);
    return options;
  };

  const installed = tools.filter((t) => t.installed);
  const notInstalled = tools.filter((t) => !t.installed);

  const row = (tool: ConnectionTool) => (
    <div
      key={tool.id}
      className="border-t border-gray-100 px-4 py-3 first:border-t-0 dark:border-slate-800"
    >
    <div className="flex flex-wrap items-center justify-between gap-3">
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
    {tool.installed && (
      <div className="mt-3 ml-14 flex flex-wrap items-end gap-2">
        <label className="text-sm">
          <span className="mb-1 block text-xs text-gray-500">
            Model for {tool.name}
            {agentModels[tool.id]?.current
              ? ` (now: ${agentModels[tool.id].current})`
              : ""}
          </span>
          <select
            className="rounded-md border border-gray-300 bg-transparent px-2 py-1.5 dark:border-slate-600"
            aria-label={`Model for ${tool.name}`}
            disabled={readOnly}
            value={modelChoice[tool.id] ?? ""}
            onChange={(e) =>
              setModelChoice((v) => ({ ...v, [tool.id]: e.target.value }))
            }
          >
            <option value="">Choose a model…</option>
            {modelOptions(tool).map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
            <option value="__custom">Custom model name…</option>
          </select>
        </label>
        {modelChoice[tool.id] === "__custom" && (
          <input
            className="w-56 rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600"
            aria-label={`Custom model for ${tool.name}`}
            placeholder="Model, alias or group name"
            disabled={readOnly}
            value={customModel[tool.id] ?? ""}
            onChange={(e) =>
              setCustomModel((v) => ({ ...v, [tool.id]: e.target.value }))
            }
          />
        )}
        <button
          className="btn-ghost !py-1.5 text-sm"
          disabled={
            readOnly ||
            busy === `model:${tool.id}` ||
            !(modelChoice[tool.id] === "__custom"
              ? (customModel[tool.id] ?? "").trim()
              : modelChoice[tool.id])
          }
          onClick={() => void setModel(tool)}
        >
          {busy === `model:${tool.id}` ? "Setting…" : "Set model"}
        </button>
        <p className="w-full text-xs text-gray-500">
          A backup of the config file is saved first. Only the model entry
          changes — {tool.name}&rsquo;s own sign-in is never read or touched.
        </p>
        {modelResult[tool.id] && (
          <p className="w-full rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
            {modelResult[tool.id]}
          </p>
        )}
      </div>
    )}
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
