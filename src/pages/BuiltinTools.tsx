import { useCallback, useEffect, useState } from "react";
import {
  builtinToolsApi, type BuiltinTool, type RichCard as CardData,
  type ToolAgent, type ToolApproval, type ToolPermission,
} from "../lib/builtinTools";
import RichCard from "../components/RichCard";

/** Built-in Tools — the 16 tools every LocalBotz agent can use,
 * with per-agent enable/disable, ask/allow/deny permission, a
 * test button, usage counts and the approval queue.
 * Original Webginet Team implementation. */

const PERMISSIONS: { id: ToolPermission; label: string }[] = [
  { id: "ask", label: "Ask" },
  { id: "allow", label: "Allow" },
  { id: "deny", label: "Deny" },
];

export default function BuiltinTools(
  { readOnly }: { readOnly: boolean }) {
  const [agent, setAgent] = useState("localbotz");
  const [agents, setAgents] = useState<ToolAgent[]>([]);
  const [tools, setTools] = useState<BuiltinTool[]>([]);
  const [approvals, setApprovals] = useState<ToolApproval[]>([]);
  const [cards, setCards] = useState<CardData[]>([]);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [expression, setExpression] = useState("2 + 3 * 4");
  const [calcResult, setCalcResult] = useState("");

  const refresh = useCallback(async (forAgent: string) => {
    const data = await builtinToolsApi.list(forAgent);
    setAgents(data.agents);
    setTools(data.tools);
    setApprovals(data.approvals);
  }, []);

  useEffect(() => {
    void refresh(agent).catch((e) => setError((e as Error).message));
  }, [agent, refresh]);

  const act = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setError("");
    try {
      await fn();
      await refresh(agent);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const setTool = (tool: BuiltinTool,
                   patch: { enabled?: boolean;
                            permission?: ToolPermission }) =>
    act(tool.id, async () => {
      await builtinToolsApi.set(agent, tool.id, patch);
    });

  const testTool = (tool: BuiltinTool) =>
    act(`test-${tool.id}`, async () => {
      const out = await builtinToolsApi.test(agent, tool.id);
      setNotice(out.ok
        ? `✅ ${out.message}`
        : `⚠️ ${tool.name}: ${out.message}`);
      if (tool.id === "cards" && out.ok) {
        const result = out.result as { cards?: CardData[] };
        setCards(result.cards || []);
      }
    });

  const calculate = () =>
    act("calc", async () => {
      const out = await builtinToolsApi.call(
        agent, "calculator", "calculate", { expression });
      const result = out.result as { result?: unknown };
      setCalcResult(`${expression} = ${String(result?.result ?? "")}`);
    });

  const decide = (approval: ToolApproval,
                  decision: "approve" | "deny") =>
    act(approval.id, async () => {
      await builtinToolsApi.decide(approval.id, decision);
      setNotice(decision === "approve"
        ? `Approved ${approval.tool_name}.${approval.action}.`
        : `Denied ${approval.tool_name}.${approval.action}.`);
    });

  const shown = tools.filter((t) =>
    !query || `${t.name} ${t.description} ${t.module}`
      .toLowerCase().includes(query.toLowerCase()));
  const enabledCount = tools.filter((t) => t.enabled).length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Built-in Tools</h1>
          <p className="text-sm text-neutral-500">
            Built-in {tools.length} · {enabledCount} on for this
            agent. Ask = approval before changes, Allow = run
            straight away, Deny = blocked. Sending messages and
            credential fills always ask.
          </p>
        </div>
        <label className="text-sm">
          <span className="mr-2 text-neutral-500">Agent</span>
          <select className="input" value={agent}
            onChange={(e) => setAgent(e.target.value)}>
            {agents.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name} ({a.kind})
              </option>
            ))}
          </select>
        </label>
      </div>

      <input className="input w-full" placeholder="Filter tools…"
        value={query} onChange={(e) => setQuery(e.target.value)} />

      {notice && <div className="card border-emerald-300">{notice}</div>}
      {error && <div className="card border-red-300">{error}</div>}

      {approvals.length > 0 && (
        <section className="card space-y-3 border-amber-300">
          <h2 className="font-semibold">
            ⏳ Waiting for your approval ({approvals.length})
          </h2>
          {approvals.map((approval) => (
            <div key={approval.id}
              className="flex flex-wrap items-center gap-3">
              <span className="text-sm">
                <strong>{approval.agent}</strong> wants{" "}
                <strong>{approval.tool_name}.{approval.action}</strong>
                {" "}<code className="text-xs">
                  {JSON.stringify(approval.args)}
                </code>
              </span>
              <span className="ml-auto flex gap-2">
                <button className="btn-primary !py-1.5 text-sm"
                  disabled={readOnly || busy === approval.id}
                  onClick={() => void decide(approval, "approve")}>
                  Approve
                </button>
                <button className="btn-ghost !py-1.5 text-sm"
                  disabled={readOnly || busy === approval.id}
                  onClick={() => void decide(approval, "deny")}>
                  Deny
                </button>
              </span>
            </div>
          ))}
        </section>
      )}

      <section className="card space-y-2">
        <h2 className="font-semibold">🧮 Try the Calculator</h2>
        <div className="flex flex-wrap gap-2">
          <input className="input flex-1" value={expression}
            onChange={(e) => setExpression(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void calculate();
            }} />
          <button className="btn-primary" disabled={busy === "calc"}
            onClick={() => void calculate()}>
            Calculate
          </button>
        </div>
        {calcResult && <p className="text-sm">{calcResult}</p>}
      </section>

      <div className="space-y-2">
        {shown.map((tool) => (
          <section key={tool.id}
            className={`card flex flex-wrap items-center gap-3 !py-3 ${
              tool.enabled ? "" : "opacity-60"}`}>
            <span className="text-2xl" aria-hidden>{tool.icon}</span>
            <div className="min-w-56 flex-1">
              <div className="font-medium">{tool.name}</div>
              <p className="text-sm text-neutral-500">
                {tool.description}
              </p>
              <p className="text-xs text-neutral-400">
                {tool.module} · used {tool.usage_count}×
                {tool.error_count > 0 &&
                  ` · ${tool.error_count} errors`}
                {tool.last_used &&
                  ` · last ${new Date(tool.last_used)
                    .toLocaleString()}`}
                {" · "}actions: {tool.actions
                  .map((a) => a.name).join(", ")}
              </p>
            </div>
            <div className="flex items-center gap-1" role="group"
              aria-label={`${tool.name} permission`}>
              {PERMISSIONS.map((p) => (
                <button key={p.id}
                  className={tool.permission === p.id
                    ? "btn-primary !px-2 !py-1 text-sm"
                    : "btn-ghost !px-2 !py-1 text-sm"}
                  disabled={readOnly || busy === tool.id}
                  onClick={() => void setTool(
                    tool, { permission: p.id })}>
                  {p.label}
                </button>
              ))}
            </div>
            <button className="btn-ghost !py-1.5 text-sm"
              disabled={busy === `test-${tool.id}`}
              onClick={() => void testTool(tool)}>
              {busy === `test-${tool.id}` ? "Testing…" : "Test"}
            </button>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={tool.enabled}
                disabled={readOnly || busy === tool.id}
                onChange={(e) => void setTool(
                  tool, { enabled: e.target.checked })} />
              On
            </label>
          </section>
        ))}
        {shown.length === 0 && (
          <p className="text-sm text-neutral-500">
            No built-in tools match that filter.
          </p>
        )}
      </div>

      {cards.length > 0 && (
        <section className="space-y-2">
          <h2 className="font-semibold">🃏 Recent cards</h2>
          {cards.slice(0, 5).map((card) => (
            <RichCard key={card.id} card={card}
              onAction={(value) => setNotice(`Card action: ${value}`)} />
          ))}
        </section>
      )}
    </div>
  );
}
