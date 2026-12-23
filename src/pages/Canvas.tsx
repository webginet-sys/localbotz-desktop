import { useCallback, useEffect, useRef, useState } from "react";
import Markdown from "../components/Markdown";
import {
  downloadText,
  multiagent,
  type CanvasEdge,
  type CanvasNode,
  type CanvasNodeResult,
  type CanvasNodeType,
  type CanvasWorkflow,
} from "../lib/multiagent";

/** Canvas — a simple visual workflow builder. Drag nodes, connect
 * them in order, save/load workflows as JSON, and run the graph:
 * each node's output feeds the next. Model nodes run on your own
 * official provider API keys or a local model; tool nodes only run
 * when you tick "approved" for that node (high-risk tools always
 * need explicit approval). No external graph library — plain SVG
 * edges under absolutely-positioned node cards. */

const NODE_TYPES: { id: CanvasNodeType; label: string; hint: string }[] = [
  { id: "prompt", label: "Prompt", hint: "Fixed text / instructions" },
  { id: "model", label: "Model", hint: "Ask a Hub alias or local model" },
  { id: "tool", label: "Tool", hint: "Run a tool (needs approval)" },
  { id: "video", label: "Video", hint: "Video step / scene text" },
  { id: "note", label: "Note", hint: "Annotation, not executed" },
  { id: "output", label: "Output", hint: "Collect the final result" },
];

const MODELS = ["hub-cheap", "hub-fast", "hub-quality", "engine:loaded"];
const NODE_W = 190;
const NODE_H = 86;

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

let seq = 0;
const uid = (p: string) =>
  `${p}-${Date.now().toString(36)}-${(seq++).toString(36)}`;

/** Accept both nested config and flat fields from saved workflows. */
function normaliseNode(raw: unknown, i: number): CanvasNode {
  const n = (raw ?? {}) as Record<string, unknown>;
  const cfg = (n.config ?? {}) as Record<string, unknown>;
  const pick = (k: string) => (cfg[k] ?? n[k]) as string | undefined;
  const type = NODE_TYPES.some((t) => t.id === n.type)
    ? (n.type as CanvasNodeType)
    : "prompt";
  return {
    id: typeof n.id === "string" ? n.id : uid("node"),
    type,
    x: typeof n.x === "number" ? n.x : 40 + (i % 4) * 220,
    y: typeof n.y === "number" ? n.y : 40 + Math.floor(i / 4) * 130,
    label: typeof n.label === "string" ? n.label : undefined,
    config: {
      text: pick("text") ?? pick("prompt") ?? "",
      model: pick("model") ?? "hub-fast",
      tool: pick("tool") ?? "",
      approved: Boolean(cfg.approved ?? n.approved),
    },
  };
}

function normaliseWorkflow(raw: unknown): CanvasWorkflow {
  const w = (raw ?? {}) as Record<string, unknown>;
  const nodes = Array.isArray(w.nodes) ? w.nodes.map(normaliseNode) : [];
  const edges: CanvasEdge[] = (Array.isArray(w.edges) ? w.edges : [])
    .map((e) => {
      const o = (e ?? {}) as Record<string, unknown>;
      const from = (o.from ?? o.source) as string;
      const to = (o.to ?? o.target) as string;
      return { id: typeof o.id === "string" ? o.id : uid("edge"), from, to };
    })
    .filter((e) => e.from && e.to);
  return {
    id: typeof w.id === "string" ? w.id : undefined,
    name: typeof w.name === "string" ? w.name : "Untitled workflow",
    nodes,
    edges,
  };
}

export default function Canvas({ readOnly }: { readOnly: boolean }) {
  const [workflow, setWorkflow] = useState<CanvasWorkflow>({
    name: "Untitled workflow",
    nodes: [
      { id: uid("node"), type: "prompt", x: 40, y: 60, config: { text: "" } },
      { id: uid("node"), type: "model", x: 300, y: 60, config: { text: "", model: "hub-fast" } },
      { id: uid("node"), type: "output", x: 560, y: 60, config: { text: "" } },
    ],
    edges: [],
  });
  const [saved, setSaved] = useState<CanvasWorkflow[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [connectFrom, setConnectFrom] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [running, setRunning] = useState(false);
  const [order, setOrder] = useState<string[]>([]);
  const [results, setResults] = useState<Record<string, CanvasNodeResult>>({});
  const [totals, setTotals] = useState<{ tokens: number; cost_usd: number } | null>(null);
  const [importText, setImportText] = useState("");
  const [showImport, setShowImport] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const boardRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{ id: string; dx: number; dy: number } | null>(null);

  const refreshSaved = useCallback(async () => {
    try {
      const r = await multiagent.workflows();
      setSaved((r.workflows ?? []).map(normaliseWorkflow));
    } catch {
      /* endpoint may not be live yet */
    }
  }, []);

  useEffect(() => { void refreshSaved(); }, [refreshSaved]);

  const selected = workflow.nodes.find((n) => n.id === selectedId) ?? null;
  const nodeById = (id: string) => workflow.nodes.find((n) => n.id === id);

  const patchNode = (id: string, patch: Partial<CanvasNode>) =>
    setWorkflow((w) => ({
      ...w,
      nodes: w.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)),
    }));

  const patchConfig = (id: string, patch: Partial<CanvasNode["config"]>) =>
    setWorkflow((w) => ({
      ...w,
      nodes: w.nodes.map((n) =>
        n.id === id ? { ...n, config: { ...n.config, ...patch } } : n),
    }));

  const addNode = (type: CanvasNodeType) => {
    const n: CanvasNode = {
      id: uid("node"), type,
      x: 60 + (workflow.nodes.length % 5) * 60,
      y: 60 + (workflow.nodes.length % 4) * 50,
      config: { text: "", model: "hub-fast", tool: "", approved: false },
    };
    setWorkflow((w) => ({ ...w, nodes: [...w.nodes, n] }));
    setSelectedId(n.id);
  };

  const deleteNode = (id: string) => {
    setWorkflow((w) => ({
      ...w,
      nodes: w.nodes.filter((n) => n.id !== id),
      edges: w.edges.filter((e) => e.from !== id && e.to !== id),
    }));
    if (selectedId === id) setSelectedId(null);
    if (connectFrom === id) setConnectFrom(null);
  };

  const deleteEdge = (id: string) =>
    setWorkflow((w) => ({ ...w, edges: w.edges.filter((e) => e.id !== id) }));

  const onNodeClick = (id: string) => {
    if (connectFrom) {
      if (connectFrom !== id &&
          !workflow.edges.some((e) => e.from === connectFrom && e.to === id)) {
        setWorkflow((w) => ({
          ...w,
          edges: [...w.edges, { id: uid("edge"), from: connectFrom, to: id }],
        }));
        setNotice("Connected. Click another node to keep chaining, or press Connect again to stop.");
        setConnectFrom(id);
      } else {
        setConnectFrom(null);
      }
      setSelectedId(id);
      return;
    }
    setSelectedId(id);
  };

  const onPointerDown = (e: React.PointerEvent, node: CanvasNode) => {
    if (readOnly) return;
    const board = boardRef.current;
    if (!board) return;
    const rect = board.getBoundingClientRect();
    dragRef.current = {
      id: node.id,
      dx: e.clientX - rect.left - node.x + board.scrollLeft,
      dy: e.clientY - rect.top - node.y + board.scrollTop,
    };
    (e.target as HTMLElement).setPointerCapture?.(e.pointerId);
  };

  const onPointerMove = (e: React.PointerEvent) => {
    const drag = dragRef.current;
    const board = boardRef.current;
    if (!drag || !board) return;
    const rect = board.getBoundingClientRect();
    patchNode(drag.id, {
      x: Math.max(0, e.clientX - rect.left - drag.dx + board.scrollLeft),
      y: Math.max(0, e.clientY - rect.top - drag.dy + board.scrollTop),
    });
  };

  const save = async () => {
    setError("");
    try {
      const r = await multiagent.saveWorkflow(workflow);
      const savedWf = normaliseWorkflow(r.workflow ?? workflow);
      setWorkflow(savedWf);
      setNotice(`Workflow “${savedWf.name}” saved.`);
      void refreshSaved();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const load = (w: CanvasWorkflow) => {
    setWorkflow(normaliseWorkflow(w));
    setSelectedId(null);
    setConnectFrom(null);
    setResults({});
    setOrder([]);
    setTotals(null);
    setNotice(`Loaded “${w.name}”.`);
  };

  const removeSaved = async (w: CanvasWorkflow) => {
    if (!w.id) return;
    try {
      await multiagent.deleteWorkflow(w.id);
      setNotice(`Workflow “${w.name}” deleted.`);
      void refreshSaved();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const exportJson = () =>
    downloadText(
      `${workflow.name.replace(/[^\w-]+/g, "-").toLowerCase() || "workflow"}.json`,
      JSON.stringify(workflow, null, 2),
      "application/json",
    );

  const importJson = (text: string) => {
    try {
      const parsed: unknown = JSON.parse(text);
      const w = normaliseWorkflow(
        (parsed as Record<string, unknown>)?.workflow ?? parsed,
      );
      if (!w.nodes.length) throw new Error("That JSON has no nodes.");
      setWorkflow({ ...w, id: undefined });
      setSelectedId(null);
      setResults({});
      setOrder([]);
      setShowImport(false);
      setImportText("");
      setNotice(`Imported “${w.name}” (${w.nodes.length} nodes). Save to keep it.`);
      setError("");
    } catch (e) {
      setError(`Import failed: ${(e as Error).message}`);
    }
  };

  const run = async () => {
    if (!workflow.nodes.length) { setError("Add at least one node first."); return; }
    setRunning(true);
    setError("");
    setNotice("");
    setResults({});
    setOrder([]);
    setTotals(null);
    try {
      const r = await multiagent.runCanvas(workflow, input);
      // Results may arrive as a map or a list — normalise to a map.
      const raw = r.results as unknown;
      const map: Record<string, CanvasNodeResult> = {};
      if (Array.isArray(raw)) {
        for (const item of raw) {
          const o = item as Record<string, unknown>;
          const id = (o.node_id ?? o.id) as string | undefined;
          if (id) map[id] = o as CanvasNodeResult;
        }
      } else if (raw && typeof raw === "object") {
        Object.assign(map, raw as Record<string, CanvasNodeResult>);
      }
      setResults(map);
      setOrder(r.order ?? Object.keys(map));
      setTotals(r.totals ?? null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRunning(false);
    }
  };

  const boardW = Math.max(900, ...workflow.nodes.map((n) => n.x + NODE_W + 60));
  const boardH = Math.max(420, ...workflow.nodes.map((n) => n.y + NODE_H + 80));
  const resultText = (r?: CanvasNodeResult) => r?.text ?? r?.output ?? "";

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">Canvas</h1>
      <p className="page-sub">
        Build a workflow visually: drag nodes, connect them in order, then
        run it — each step's output feeds the next. Model nodes use your
        own official API keys or local model.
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

      <div className="card mt-4">
        <div className="flex flex-wrap items-center gap-2">
          <input className={`${inputCls} max-w-64`} value={workflow.name}
            aria-label="Workflow name" disabled={readOnly}
            onChange={(e) => setWorkflow({ ...workflow, name: e.target.value })} />
          <button className="btn-primary" disabled={readOnly} onClick={() => void save()}>
            Save workflow
          </button>
          <button className="btn-ghost"
            onClick={() => load({ name: "Untitled workflow", nodes: [], edges: [] })}>
            New
          </button>
          <button className="btn-ghost" onClick={exportJson}>Export JSON</button>
          <button className="btn-ghost" disabled={readOnly}
            onClick={() => setShowImport((s) => !s)}>
            Import JSON
          </button>
        </div>

        {showImport && (
          <div className="mt-3">
            <textarea className={`${inputCls} min-h-28 font-mono text-xs`}
              value={importText} placeholder="Paste workflow JSON here…"
              onChange={(e) => setImportText(e.target.value)} />
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button className="btn-primary" disabled={!importText.trim()}
                onClick={() => importJson(importText)}>
                Import pasted JSON
              </button>
              <label className="btn-ghost cursor-pointer">
                Import from file…
                <input type="file" accept=".json,application/json" className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) void f.text().then(importJson);
                    e.target.value = "";
                  }} />
              </label>
            </div>
          </div>
        )}

        {saved.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <span className="text-xs text-gray-500">Saved:</span>
            {saved.map((w) => (
              <span key={w.id ?? w.name} className="inline-flex items-center gap-1">
                <button className="pill" onClick={() => load(w)}>
                  {w.name} ({w.nodes.length})
                </button>
                {w.id && (
                  <button className="text-xs text-gray-400 hover:text-red-600"
                    title={`Delete ${w.name}`} disabled={readOnly}
                    onClick={() => void removeSaved(w)}>✕</button>
                )}
              </span>
            ))}
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <span className="text-xs text-gray-500">Add node:</span>
          {NODE_TYPES.map((t) => (
            <button key={t.id} className="btn-ghost" disabled={readOnly}
              title={t.hint} onClick={() => addNode(t.id)}>
              + {t.label}
            </button>
          ))}
          <button
            className={connectFrom ? "btn-primary" : "btn-ghost"}
            disabled={readOnly}
            onClick={() => {
              setConnectFrom(connectFrom ? null : selectedId);
              if (!connectFrom && !selectedId) {
                setNotice("Select a source node first, then press Connect and click the target node.");
              }
            }}>
            {connectFrom ? "Connecting… (click target)" : "Connect"}
          </button>
        </div>
        <p className="mt-2 text-xs text-gray-500">
          Drag a node's header to move it. Click a node to edit it. To
          connect: select the source, press Connect, then click the target.
        </p>

        <div ref={boardRef}
          className="relative mt-3 overflow-auto rounded-md border border-gray-200 bg-gray-50 dark:border-slate-700 dark:bg-slate-900"
          style={{ maxHeight: 560 }}
          onPointerMove={onPointerMove}
          onPointerUp={() => { dragRef.current = null; }}>
          <div className="relative" style={{ width: boardW, height: boardH }}>
            <svg className="absolute inset-0" width={boardW} height={boardH}>
              <defs>
                <marker id="canvas-arrow" markerWidth="8" markerHeight="8"
                  refX="7" refY="3" orient="auto">
                  <path d="M0,0 L7,3 L0,6 Z" className="fill-teal-600" />
                </marker>
              </defs>
              {workflow.edges.map((e) => {
                const a = nodeById(e.from);
                const b = nodeById(e.to);
                if (!a || !b) return null;
                const x1 = a.x + NODE_W, y1 = a.y + NODE_H / 2;
                const x2 = b.x, y2 = b.y + NODE_H / 2;
                const mx = Math.max(30, Math.abs(x2 - x1) / 2);
                return (
                  <path key={e.id}
                    d={`M ${x1} ${y1} C ${x1 + mx} ${y1}, ${x2 - mx} ${y2}, ${x2} ${y2}`}
                    fill="none" strokeWidth={2} markerEnd="url(#canvas-arrow)"
                    className="stroke-teal-600" />
                );
              })}
            </svg>
            {workflow.nodes.map((n) => {
              const r = results[n.id];
              const isSel = n.id === selectedId;
              const isSrc = n.id === connectFrom;
              return (
                <div key={n.id}
                  className={`absolute rounded-md border bg-white shadow-sm dark:bg-slate-800 ${
                    isSrc
                      ? "border-teal-500 ring-2 ring-teal-400"
                      : isSel
                        ? "border-teal-600 ring-1 ring-teal-500"
                        : "border-gray-300 dark:border-slate-600"
                  }`}
                  style={{ left: n.x, top: n.y, width: NODE_W, minHeight: NODE_H }}
                  onClick={() => onNodeClick(n.id)}>
                  <div
                    className="cursor-grab select-none rounded-t-md bg-gray-100 px-2 py-1 text-xs font-semibold capitalize dark:bg-slate-700"
                    onPointerDown={(e) => onPointerDown(e, n)}>
                    {n.label || n.type}
                    {n.type === "model" && (
                      <span className="ml-1 font-normal text-gray-500">
                        {n.config.model}
                      </span>
                    )}
                    {n.type === "tool" && (
                      <span className="ml-1 font-normal text-gray-500">
                        {n.config.tool || "no tool"}
                      </span>
                    )}
                  </div>
                  <div className="px-2 py-1.5 text-xs text-gray-600 dark:text-gray-300">
                    <span className="line-clamp-2 whitespace-pre-wrap break-words">
                      {n.config.text || NODE_TYPES.find((t) => t.id === n.type)?.hint}
                    </span>
                    {running && <span className="mt-1 block text-teal-600">Queued…</span>}
                    {r?.error && (
                      <span className="mt-1 block text-red-600">
                        Error: {String(r.error).slice(0, 90)}
                      </span>
                    )}
                    {r && !r.error && resultText(r) && (
                      <span className="mt-1 block line-clamp-2 text-teal-700 dark:text-teal-300">
                        ✓ {resultText(r).slice(0, 90)}
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
            {workflow.nodes.length === 0 && (
              <p className="absolute left-4 top-4 text-sm text-gray-500">
                Empty canvas — add a node above to start.
              </p>
            )}
          </div>
        </div>

        {workflow.edges.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
            <span className="text-gray-500">Connections:</span>
            {workflow.edges.map((e) => (
              <span key={e.id} className="pill">
                {nodeById(e.from)?.label || nodeById(e.from)?.type} →{" "}
                {nodeById(e.to)?.label || nodeById(e.to)?.type}
                <button className="ml-1 text-gray-400 hover:text-red-600"
                  title="Delete connection" disabled={readOnly}
                  onClick={() => deleteEdge(e.id)}>✕</button>
              </span>
            ))}
          </div>
        )}

        {selected && (
          <div className="mt-4 rounded-md border border-gray-200 p-3 dark:border-slate-700">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold capitalize">
                Edit {selected.type} node
              </h3>
              <button className="btn-ghost" disabled={readOnly}
                onClick={() => deleteNode(selected.id)}>
                Delete node
              </button>
            </div>
            <label className="mt-2 block text-sm">
              <span className="mb-1 block text-xs text-gray-500">Label (optional)</span>
              <input className={inputCls} value={selected.label ?? ""}
                disabled={readOnly} placeholder={selected.type}
                onChange={(e) => patchNode(selected.id, { label: e.target.value })} />
            </label>
            <label className="mt-2 block text-sm">
              <span className="mb-1 block text-xs text-gray-500">
                {selected.type === "model"
                  ? "Instruction (the upstream output is added automatically)"
                  : selected.type === "note"
                    ? "Note text"
                    : "Text"}
              </span>
              <textarea className={`${inputCls} min-h-20`}
                value={selected.config.text ?? ""} disabled={readOnly}
                onChange={(e) => patchConfig(selected.id, { text: e.target.value })} />
            </label>
            {(selected.type === "model" || selected.type === "video") && (
              <label className="mt-2 block text-sm">
                <span className="mb-1 block text-xs text-gray-500">Model</span>
                <span className="flex gap-2">
                  <select className={inputCls} disabled={readOnly}
                    value={MODELS.includes(selected.config.model ?? "")
                      ? selected.config.model
                      : "__custom"}
                    onChange={(e) => {
                      if (e.target.value !== "__custom") {
                        patchConfig(selected.id, { model: e.target.value });
                      }
                    }}>
                    {MODELS.map((m) => <option key={m} value={m}>{m}</option>)}
                    <option value="__custom">Custom…</option>
                  </select>
                  <input className={inputCls} value={selected.config.model ?? ""}
                    disabled={readOnly} placeholder="model id"
                    onChange={(e) => patchConfig(selected.id, { model: e.target.value })} />
                </span>
              </label>
            )}
            {selected.type === "tool" && (
              <div className="mt-2">
                <label className="block text-sm">
                  <span className="mb-1 block text-xs text-gray-500">Tool name</span>
                  <input className={inputCls} value={selected.config.tool ?? ""}
                    disabled={readOnly} placeholder="e.g. web_search"
                    onChange={(e) => patchConfig(selected.id, { tool: e.target.value })} />
                </label>
                <label className="mt-3 flex items-start gap-2 text-sm">
                  <input type="checkbox" className="mt-0.5"
                    checked={Boolean(selected.config.approved)} disabled={readOnly}
                    onChange={(e) =>
                      patchConfig(selected.id, { approved: e.target.checked })} />
                  <span>
                    I approve this tool node to run.
                    <span className="block text-xs text-amber-700 dark:text-amber-300">
                      ⚠ High-risk tools (files, shell, sending messages,
                      purchases) can change things outside this app. Only
                      approve tools you trust, and review the workflow
                      before every run. Unapproved tool nodes are skipped
                      / blocked at run time.
                    </span>
                  </span>
                </label>
              </div>
            )}
            {results[selected.id] && (
              <div className="mt-3 rounded-md bg-gray-50 p-3 dark:bg-slate-900">
                <div className="text-xs font-semibold text-gray-500">
                  Last run result
                  {results[selected.id].tokens
                    ? ` · ${results[selected.id].tokens} tokens`
                    : ""}
                  {results[selected.id].provider
                    ? ` · via ${results[selected.id].provider}`
                    : ""}
                </div>
                {results[selected.id].error ? (
                  <p className="mt-1 text-sm text-red-700 dark:text-red-300">
                    {String(results[selected.id].error)}
                  </p>
                ) : (
                  <div className="mt-1">
                    <Markdown text={resultText(results[selected.id]) || "_(no output)_"} />
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-end gap-2">
          <label className="min-w-64 flex-1 text-sm">
            <span className="mb-1 block text-xs text-gray-500">
              Run input (fed into the first node)
            </span>
            <input className={inputCls} value={input} disabled={readOnly}
              placeholder="e.g. Write a launch post for LocalBotz"
              onChange={(e) => setInput(e.target.value)} />
          </label>
          <button className="btn-primary" disabled={readOnly || running}
            onClick={() => void run()}>
            {running ? "Running…" : "Run workflow"}
          </button>
        </div>
        {totals && (
          <p className="mt-2 text-xs text-gray-500">
            Run total: {totals.tokens.toLocaleString()} tokens · $
            {totals.cost_usd.toFixed(4)}
            {order.length ? ` · order: ${order.map((id) =>
              nodeById(id)?.label || nodeById(id)?.type || id).join(" → ")}` : ""}
          </p>
        )}
      </div>

      {order.length > 0 && (
        <div className="card mt-4">
          <h2 className="section-title">Run results</h2>
          <div className="mt-3 space-y-3">
            {order.map((id) => {
              const n = nodeById(id);
              const r = results[id];
              if (!r) return null;
              return (
                <div key={id} className="rounded-md border border-gray-200 p-3 dark:border-slate-700">
                  <div className="text-sm font-semibold capitalize">
                    {n?.label || n?.type || id}
                    <span className="ml-2 text-xs font-normal text-gray-500">
                      {r.model ?? ""}
                      {r.provider ? ` · via ${r.provider}` : ""}
                      {r.tokens ? ` · ${r.tokens} tokens` : ""}
                      {r.cost_usd ? ` · $${r.cost_usd.toFixed(4)}` : ""}
                    </span>
                  </div>
                  {r.error ? (
                    <p className="mt-1 text-sm text-red-700 dark:text-red-300">
                      {String(r.error)}
                    </p>
                  ) : (
                    <div className="mt-1">
                      <Markdown text={resultText(r) || "_(no output)_"} />
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
