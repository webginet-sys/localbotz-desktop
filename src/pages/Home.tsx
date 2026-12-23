import { useCallback, useEffect, useRef, useState } from "react";
import { sidecar } from "../lib/sidecar";
import type { DashboardStats, LicenseState } from "../lib/types";
import type { ViewId } from "../lib/nav";
import { office, type OfficeDashboard } from "../lib/office";
import { FeedPreview } from "./Feed";
import { IdeasPreview } from "./Ideas";
import { useSettings } from "../lib/settings";
import { employeesApi, type Employee, type EmployeeTask } from "../lib/employees";
import { fleetApi, type FleetHost } from "../lib/fleet";
import { hub, HUB_ALIASES } from "../lib/hub";
import { AgentAvatar } from "../components/Rail";
import CreateAgentDialog from "../components/CreateAgentDialog";
import {
  buildNewsItems,
  greetingLine,
  homeModelOptions,
  modelLabelFor,
  parseEnvSelection,
  resolveEnv,
  serializeEnvSelection,
  sessionModelFor,
  type EnvSelection,
  type NewsItem,
} from "../lib/home";

/**
 * Home — greeting + ask box first (agent, execution environment,
 * model), then the honest local dashboard (office/feed/ideas
 * previews and activity stats from the local database).
 * Original LocalBotz branding and mascot.
 */

function relTime(ts: number): string {
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  const d = Math.floor(diff / 86400);
  return d === 1 ? "Yesterday" : `${d}d ago`;
}

function fmt(n: number): string {
  return n.toLocaleString("en-US");
}

function shortDate(iso: string): string {
  const d = new Date(`${iso}T12:00:00`);
  return d.toLocaleDateString("en-US", { weekday: "short", day: "numeric" });
}

/** Botz, the LocalBotz mascot — original simple robot, waving. */
function BotzMascot() {
  return (
    <svg
      viewBox="0 0 120 120"
      className="hidden h-28 w-28 shrink-0 sm:block"
      role="img"
      aria-label="Botz, the LocalBotz mascot"
    >
      <line x1="60" y1="18" x2="60" y2="34" stroke="var(--accent)" strokeWidth="5" strokeLinecap="round" />
      <circle cx="60" cy="14" r="7" fill="#f59e0b" />
      <rect x="28" y="34" width="64" height="52" rx="16" fill="var(--accent)" />
      <rect x="38" y="46" width="44" height="30" rx="12" fill="#ecfdf5" />
      <circle cx="52" cy="60" r="5" fill="#134e4a" />
      <circle cx="68" cy="60" r="5" fill="#134e4a" />
      <path d="M52 70 Q60 76 68 70" stroke="#134e4a" strokeWidth="3" fill="none" strokeLinecap="round" />
      <circle cx="44" cy="68" r="4" fill="#fda4af" opacity="0.8" />
      <circle cx="76" cy="68" r="4" fill="#fda4af" opacity="0.8" />
      <path d="M92 52 Q108 40 104 24" stroke="var(--accent)" strokeWidth="9" fill="none" strokeLinecap="round" />
      <circle cx="104" cy="22" r="8" fill="#f59e0b" />
      <path d="M28 58 Q16 66 18 80" stroke="var(--accent)" strokeWidth="9" fill="none" strokeLinecap="round" />
      <rect x="44" y="90" width="32" height="14" rx="7" fill="#134e4a" />
      <circle cx="60" cy="97" r="4" fill="#f59e0b" />
    </svg>
  );
}

/** Tokens per day as vertical SVG bars. */
function TokensChart({ daily }: { daily: DashboardStats["daily"] }) {
  const max = Math.max(1, ...daily.map((d) => d.tokens));
  const w = 560;
  const h = 170;
  const gap = 4;
  const bw = (w - gap * (daily.length - 1)) / daily.length;
  const step = daily.length > 14 ? 5 : daily.length > 7 ? 2 : 1;
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="w-full" role="img" aria-label="Tokens per day" data-testid="tokens-chart">
      {daily.map((d, i) => {
        const bh = Math.max(d.tokens > 0 ? 4 : 0, (d.tokens / max) * (h - 34));
        const x = i * (bw + gap);
        return (
          <g key={d.date}>
            <rect x={x} y={h - 24 - bh} width={bw} height={bh} rx={3} fill="var(--accent)" data-testid="tokens-bar">
              <title>{`${d.date}: ${fmt(d.tokens)} tokens, ${d.messages} messages`}</title>
            </rect>
            {i % step === 0 && (
              <text x={x + bw / 2} y={h - 8} textAnchor="middle" className="fill-gray-500 text-[10px]">
                {shortDate(d.date)}
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

function ModelBars({ byModel }: { byModel: DashboardStats["by_model"] }) {
  const max = Math.max(1, ...byModel.map((m) => m.tokens));
  return (
    <div className="space-y-3" data-testid="model-bars">
      {byModel.map((m) => (
        <div key={m.model}>
          <div className="flex justify-between text-sm">
            <span className="font-medium">{m.model}</span>
            <span className="text-gray-500">{fmt(m.tokens)} tokens · {m.messages} messages</span>
          </div>
          <div className="mt-1 h-3 overflow-hidden rounded-full bg-gray-100 dark:bg-slate-700">
            <div className="h-full rounded-full" style={{ width: `${Math.max(2, (m.tokens / max) * 100)}%`, background: "var(--accent)" }} data-testid="model-bar" />
          </div>
        </div>
      ))}
    </div>
  );
}

type ActivityItem = { kind: "session" | "artifact" | "tool"; label: string; detail: string; ts: number; icon: string };

function OfficePreview({ onNavigate }: { onNavigate?: (view: ViewId) => void }) {
  const [data, setData] = useState<OfficeDashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await office.dashboard());
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);
  const cells: { label: string; value: string; view: ViewId }[] = data
    ? [
        { label: "Meetings today", value: String(data.today_meetings.length), view: "meetings" },
        { label: "Tasks due today", value: String(data.today_tasks.length), view: "tasks" },
        { label: "Overdue tasks", value: String(data.overdue_tasks.length), view: "tasks" },
        { label: "Sales this month", value: `${data.sales_currency ? `${data.sales_currency} ` : ""}${data.sales_this_month_total.toLocaleString()} (${data.sales_this_month_count})`, view: "sales" },
      ]
    : [];
  return (
    <section className="card md:col-span-2" aria-label="Office preview">
      <div className="flex items-center justify-between gap-2">
        <h2 className="section-title !mb-0">🏢 Office</h2>
        {onNavigate && (
          <div className="flex gap-1">
            <button className="btn-ghost !px-3 !py-1.5 text-sm" onClick={() => onNavigate("reminders")}>Reminders</button>
            <button className="btn-ghost !px-3 !py-1.5 text-sm" onClick={() => onNavigate("office")}>Open office</button>
          </div>
        )}
      </div>
      {loading && !data ? (
        <p className="mt-2 text-sm text-gray-500">Loading your office…</p>
      ) : error && !data ? (
        <p className="mt-2 text-sm text-red-700 dark:text-red-300">
          Could not load your office. <button className="underline" onClick={() => void load()}>Try again</button>
        </p>
      ) : (
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
          {cells.map((c) => (
            <button key={c.label} className="rounded-md bg-gray-50 p-3 text-left dark:bg-slate-800" onClick={() => onNavigate?.(c.view)} disabled={!onNavigate}>
              <div className="text-xs text-gray-500">{c.label}</div>
              <div className="text-xl font-bold">{c.value}</div>
            </button>
          ))}
        </div>
      )}
    </section>
  );
}

const SUGGESTED_PROMPTS = [
  "Plan my day from my tasks and meetings",
  "Draft a quotation for a new client",
  "Write a script for my next video",
  "Review this week's sales and suggest next steps",
];

interface Attachment { name: string; text: string }
interface DispatchResult {
  title: string;
  status: string;
  body?: string;
  actionLabel?: string;
  actionView?: ViewId;
  error?: boolean;
}

function shellQuote(text: string): string {
  return `'${text.replace(/'/g, `'\\''`)}'`;
}

export default function Home({
  onOpenSessions,
  onNavigate,
  onOpenSettings,
  onOpenSession,
  license,
  readOnly,
}: {
  onOpenSessions: () => void;
  onNavigate?: (view: ViewId) => void;
  onOpenSettings?: (page: string) => void;
  onOpenSession?: (sessionId: string) => void;
  license?: LicenseState;
  readOnly?: boolean;
}) {
  const { settings, update } = useSettings();
  const [range, setRange] = useState<"7d" | "30d">("7d");
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [prompt, setPrompt] = useState("");
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [agents, setAgents] = useState<Employee[]>([]);
  const [recentTasks, setRecentTasks] = useState<EmployeeTask[]>([]);
  const [hosts, setHosts] = useState<FleetHost[]>([]);
  const [hostsError, setHostsError] = useState("");
  const [ollamaModels, setOllamaModels] = useState<string[]>([]);
  const [news, setNews] = useState<NewsItem[]>([]);
  const [envOpen, setEnvOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [machinesOpen, setMachinesOpen] = useState(false);
  const [cloudUrlDraft, setCloudUrlDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [result, setResult] = useState<DispatchResult | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const envSel = parseEnvSelection(settings.homeExecutionEnv);
  const resolved = resolveEnv(envSel, hosts, settings.cloudSandboxUrl);
  const agent = agents.find((a) => a.handle === settings.homeAgentHandle) ?? null;
  const modelOptions = homeModelOptions([...HUB_ALIASES], ollamaModels);
  const greeting = greetingLine(new Date(), settings.profileName, license?.claims?.sub);

  const refresh = useCallback(async (r: "7d" | "30d") => {
    setLoading(true);
    try {
      setStats(await sidecar.getDashboardStats(r));
      setError("");
    } catch (e) {
      setError(`Could not load your activity: ${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(range); }, [range, refresh]);

  const loadAgents = useCallback(async () => {
    try {
      const data = await employeesApi.list();
      setAgents(data.employees ?? []);
    } catch { /* Botz still works */ }
    try {
      const data = await employeesApi.tasks();
      setRecentTasks((data.tasks ?? []).slice(0, 3));
    } catch { /* no recent tasks */ }
  }, []);

  useEffect(() => {
    void loadAgents();
    const handler = () => void loadAgents();
    window.addEventListener("localbotz-agents-changed", handler);
    return () => window.removeEventListener("localbotz-agents-changed", handler);
  }, [loadAgents]);

  useEffect(() => {
    fleetApi.overview()
      .then((o) => { setHosts(o.hosts ?? []); setHostsError(""); })
      .catch((e: Error) => setHostsError(e.message));
  }, []);

  // New-models news from real provider lists + release check.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const [aliases, ollama, updateInfo] = await Promise.all([
        hub.aliases().catch(() => null),
        sidecar.ollamaModels().catch(() => null),
        sidecar.updatesLatest().catch(() => null),
      ]);
      if (cancelled) return;
      const localModels = ollama?.running ? ollama.models.map((m) => m.name) : [];
      setOllamaModels(localModels);
      const routes = aliases
        ? Object.entries(aliases.aliases).flatMap(([alias, list]) =>
            (list ?? []).map((r) => ({ alias, providerId: r.providerId, model: r.model })))
        : [];
      setNews(buildNewsItems({
        aliasRoutes: routes,
        ollamaModels: localModels,
        updateVersion: updateInfo?.update_available
          ? (updateInfo.version ?? updateInfo.manifest?.version ?? null)
          : null,
        dismissedIds: settings.homeDismissedNews,
      }));
    })();
    return () => { cancelled = true; };
    // Dismissals are applied locally on click; reload only on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => () => {
    if (pollRef.current) clearInterval(pollRef.current);
  }, []);

  function pickEnv(sel: EnvSelection) {
    void update({ homeExecutionEnv: serializeEnvSelection(sel) });
    setEnvOpen(false);
    setMachinesOpen(false);
  }

  function dismissNews(item: NewsItem) {
    setNews((prev) => prev.filter((n) => n.id !== item.id));
    void update({
      homeDismissedNews: [...settings.homeDismissedNews, item.id],
    });
  }

  async function onAttach(files: FileList | null) {
    if (!files) return;
    const added: Attachment[] = [];
    for (const file of Array.from(files).slice(0, 5)) {
      if (file.size <= 200_000 && /text|json|csv|md|plain/.test(file.type || file.name)) {
        added.push({ name: file.name, text: await file.text().catch(() => "") });
      } else {
        added.push({ name: file.name, text: "" });
      }
    }
    setAttachments((prev) => [...prev, ...added]);
  }

  function fullPrompt(): string {
    const base = prompt.trim();
    if (attachments.length === 0) return base;
    const blocks = attachments.map((a) =>
      a.text
        ? `\n\n--- Attached file: ${a.name} ---\n${a.text.slice(0, 20000)}`
        : `\n\n[Attached file: ${a.name} — binary/large, name only]`);
    return base + blocks.join("");
  }

  async function send() {
    const text = fullPrompt();
    if (!prompt.trim() || sending) return;
    if (readOnly) {
      setResult({ title: "Read-only", status: "Your plan is read-only right now — activate or renew to run tasks.", error: true, actionLabel: "Open account settings", actionView: "settings" });
      return;
    }
    if (!resolved.ready) {
      setResult({ title: resolved.label, status: resolved.status, error: true });
      return;
    }
    setSending(true);
    setResult({ title: agent ? agent.name : "Botz", status: `Starting on ${resolved.label}…` });
    try {
      if (resolved.effective === "ssh" && resolved.host) {
        const command = agent
          ? `localbotz assign @${agent.handle} ${shellQuote(text)}`
          : `localbotz chat ${shellQuote(text)}`;
        const out = await fleetApi.runRemote(resolved.host.id, command, false);
        setResult({
          title: `Cloud machine · ${resolved.label}`,
          status: out.approval
            ? "Waiting for your approval in Fleet — remote runs never start without it."
            : (out.status ?? out.note ?? "Sent to the machine."),
          body: out.output || undefined,
          actionLabel: "Open Fleet",
          actionView: "fleet",
        });
      } else if (resolved.effective === "cloud") {
        const url = settings.cloudSandboxUrl.trim().replace(/\/$/, "");
        const res = await fetch(`${url}/v1/tasks`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            prompt: text,
            agent: agent?.handle ?? "botz",
            model: settings.homeModel,
          }),
        });
        const body = (await res.text().catch(() => "")).slice(0, 2000);
        setResult({
          title: "Cloud sandbox",
          status: res.ok
            ? `Sandbox accepted the task (HTTP ${res.status}).`
            : `Sandbox answered HTTP ${res.status} — check the sandbox URL and its task API.`,
          body: body || undefined,
          error: !res.ok,
        });
      } else if (agent) {
        let note = "";
        if (settings.homeModel.startsWith("hub:")) {
          const alias = settings.homeModel.slice(4);
          if (alias !== agent.model) {
            await employeesApi.setModel(agent.handle, alias);
            note = ` Model switched to ${alias}.`;
            void loadAgents();
          }
        } else if (settings.homeModel !== "auto") {
          note = ` ${modelLabelFor(settings.homeModel, modelOptions)} is not applied to AI Employees — ${agent.name} uses ${agent.model}.`;
        }
        const { task } = await employeesApi.createTask(agent.handle, text, "general");
        setResult({
          title: `${agent.name} · ${task.code}`,
          status: `Task ${task.code} is ${task.status} on this computer.${note}`,
          body: task.answer || task.error || undefined,
          error: Boolean(task.error),
          actionLabel: "Open AI Employees",
          actionView: "employees",
        });
        void loadAgents();
      } else {
        const run = await sidecar.startRun({
          message: text,
          model: sessionModelFor(settings.homeModel),
          permission_mode: settings.defaultPermission,
        });
        const showRun = (state: typeof run) => {
          setResult({
            title: "Botz · this computer",
            status:
              state.status === "waiting_approval"
                ? "Botz needs your approval for a step — open Sessions to decide."
                : state.status === "done"
                  ? "Done."
                  : state.status === "error"
                    ? `Stopped with an error${state.error ? `: ${state.error}` : ""}.`
                    : `Working… (${state.status})`,
            body: state.final_reply || state.current_text || undefined,
            error: state.status === "error",
            actionLabel: "Open Sessions",
            actionView: "sessions",
          });
          if (["done", "error", "stopped", "capped", "waiting_approval"].includes(state.status)) {
            if (pollRef.current) clearInterval(pollRef.current);
            pollRef.current = null;
            void refresh(range);
          }
        };
        showRun(run);
        if (pollRef.current) clearInterval(pollRef.current);
        pollRef.current = setInterval(() => {
          sidecar.getRun(run.run_id).then(showRun).catch(() => {});
        }, 1500);
      }
      setPrompt("");
      setAttachments([]);
    } catch (e) {
      setResult({
        title: resolved.label,
        status: `Could not start the task: ${(e as Error).message}`,
        error: true,
      });
    } finally {
      setSending(false);
    }
  }

  const t = stats?.totals;
  const isEmpty = !!t && t.sessions === 0 && t.messages === 0 && t.tool_calls === 0 && t.artifacts === 0;
  const activity: ActivityItem[] = stats
    ? [
        ...stats.recent.sessions.map((s) => ({ kind: "session" as const, label: s.title, detail: `${s.messages} message${s.messages === 1 ? "" : "s"}`, ts: s.updated_at, icon: "💬" })),
        ...stats.recent.artifacts.map((a) => ({ kind: "artifact" as const, label: a.title, detail: a.kind, ts: a.created_at, icon: "📄" })),
        ...stats.recent.tool_calls.map((c) => ({ kind: "tool" as const, label: `${c.tool} ${c.target}`.trim(), detail: c.allowed ? "allowed" : "denied", ts: c.ts, icon: "🔧" })),
      ].sort((a, b) => b.ts - a.ts).slice(0, 8)
    : [];
  const today = new Date().toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
  const newsItem = news[0] ?? null;

  const envOption = (
    sel: EnvSelection,
    icon: string,
    label: string,
    badge?: string,
    hint?: string,
  ) => {
    const selected = serializeEnvSelection(envSel) === serializeEnvSelection(sel);
    return (
      <button
        className="flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm hover:bg-teal-50 dark:hover:bg-teal-950"
        onClick={() => pickEnv(sel)}
      >
        <span aria-hidden>{icon}</span>
        <span className="min-w-0 flex-1">
          <span className="block font-medium">
            {label}
            {badge && (
              <span className="ml-2 rounded bg-teal-100 px-1.5 py-0.5 text-xs font-semibold text-teal-800 dark:bg-teal-900 dark:text-teal-100">
                {badge}
              </span>
            )}
          </span>
          {hint && <span className="block text-xs text-gray-500">{hint}</span>}
        </span>
        {selected && <span aria-label="Selected">✓</span>}
      </button>
    );
  };

  return (
    <div className="mx-auto max-w-4xl px-6 py-6">
      {/* Agent + greeting */}
      <div className="mx-auto max-w-3xl">
        <div className="flex items-end justify-between gap-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <AgentAvatar
                name={agent?.name ?? "Botz"}
                emoji={agent?.avatar?.emoji ?? (agent ? "🧑‍💼" : "🤖")}
                color={agent?.avatar?.color}
                size={26}
              />
              {agent ? `${agent.name} · ${agent.role}` : "Botz"}
              <button
                className="btn-ghost !px-2 !py-1 text-xs"
                onClick={() => setCreateOpen(true)}
                title="Add agent"
              >
                + Add agent
              </button>
            </div>
            {createOpen && (
              <CreateAgentDialog
                plan={license?.claims?.plan ?? "free"}
                licenseStatus={license?.status}
                readOnly={readOnly}
                onClose={() => setCreateOpen(false)}
                onCreated={(employee) => {
                  void update({ homeAgentHandle: employee.handle });
                  void loadAgents();
                }}
                onUpgrade={() => onOpenSettings?.("account")}
                onOpenFleet={() => {
                  setCreateOpen(false);
                  onNavigate?.("fleet");
                }}
              />
            )}
            <h1 className="mt-2 text-3xl font-bold">{greeting}</h1>
            <p className="mt-1 text-sm text-gray-500">{today}</p>
          </div>
          <BotzMascot />
        </div>

        {/* New models news bar */}
        {newsItem && (
          <div className="mt-4 flex items-center gap-3 rounded-full border border-gray-200 bg-white px-4 py-2 text-sm shadow-sm dark:border-slate-700 dark:bg-slate-900" role="status">
            <span aria-hidden>✨</span>
            <span className="min-w-0 flex-1 truncate">{newsItem.text}</span>
            <button
              className="font-semibold text-teal-700 hover:underline dark:text-teal-300"
              onClick={() => {
                if (newsItem.model) {
                  void update({ homeModel: newsItem.model });
                  dismissNews(newsItem);
                } else {
                  onOpenSettings?.("about");
                }
              }}
            >
              {newsItem.actionLabel}
            </button>
            <button
              className="text-gray-400 hover:text-gray-700"
              aria-label="Dismiss news"
              onClick={() => dismissNews(newsItem)}
            >
              ✕
            </button>
          </div>
        )}

        {/* Ask box */}
        <div className="card relative mt-4 !rounded-2xl shadow-sm">
          <textarea
            className="w-full resize-none bg-transparent text-base outline-none"
            rows={3}
            placeholder="Ask, create, or start a task"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
            aria-label="Ask, create, or start a task"
          />
          {attachments.length > 0 && (
            <div className="flex flex-wrap gap-1 pb-2">
              {attachments.map((a, i) => (
                <span key={`${a.name}-${i}`} className="flex items-center gap-1 rounded-full bg-gray-100 px-2 py-1 text-xs dark:bg-slate-800">
                  📎 {a.name}
                  <button
                    aria-label={`Remove ${a.name}`}
                    onClick={() => setAttachments((prev) => prev.filter((_, j) => j !== i))}
                  >
                    ✕
                  </button>
                </span>
              ))}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              multiple
              className="hidden"
              onChange={(e) => {
                void onAttach(e.target.files);
                e.target.value = "";
              }}
            />
            <button
              className="btn-ghost !px-3 !py-1.5 text-base"
              title="Attach files"
              aria-label="Attach files"
              onClick={() => fileRef.current?.click()}
            >
              +
            </button>

            {/* Execution environment selector */}
            <div className="relative">
              <button
                className="btn-ghost flex items-center gap-2 !px-3 !py-1.5 text-sm"
                onClick={() => { setEnvOpen((v) => !v); setModelOpen(false); }}
                aria-haspopup="menu"
                aria-expanded={envOpen}
              >
                <span aria-hidden>{resolved.effective === "local" ? "💻" : resolved.effective === "cloud" ? "☁️" : "🖥️"}</span>
                {resolved.label} <span aria-hidden>▾</span>
              </button>
              {envOpen && (
                <>
                  <button className="fixed inset-0 z-10 cursor-default" aria-label="Close environment menu" onClick={() => setEnvOpen(false)} />
                  <div className="card absolute left-0 top-full z-20 mt-1 w-80 !p-2 shadow-lg" role="menu" aria-label="Execution environment">
                    <div className="flex items-center justify-between px-2 py-1">
                      <span className="text-xs font-semibold text-gray-500">Execution environment</span>
                      <button
                        className="text-xs font-medium text-teal-700 hover:underline dark:text-teal-300"
                        onClick={() => { setEnvOpen(false); onNavigate?.("fleet"); }}
                      >
                        ⚙ Manage
                      </button>
                    </div>
                    {envOption({ kind: "auto" }, "🔀", "Auto-select device")}
                    {envOption({ kind: "local" }, "💻", "This computer", undefined, "Run agents with access to your computer")}
                    {envOption(
                      { kind: "cloud" },
                      "☁️",
                      "Cloud sandbox",
                      settings.cloudSandboxUrl.trim() ? "Configured" : "Set up",
                      settings.cloudSandboxUrl.trim()
                        ? settings.cloudSandboxUrl.trim()
                        : "Your own VPS — add its URL below",
                    )}
                    <button
                      className="flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm hover:bg-teal-50 dark:hover:bg-teal-950"
                      onClick={() => setMachinesOpen((v) => !v)}
                      aria-expanded={machinesOpen}
                    >
                      <span aria-hidden>🖥️</span>
                      <span className="flex-1 font-medium">Cloud machines</span>
                      <span className="text-xs text-gray-500">{hosts.length} SSH host{hosts.length === 1 ? "" : "s"}</span>
                      <span aria-hidden>{machinesOpen ? "▾" : "›"}</span>
                    </button>
                    {machinesOpen && (
                      <div className="ml-4 border-l border-gray-100 pl-2 dark:border-slate-800">
                        {hosts.length === 0 ? (
                          <p className="px-2 py-1.5 text-xs text-gray-500">
                            {hostsError
                              ? `Could not load Fleet hosts: ${hostsError}`
                              : "No SSH machines yet — add one in Fleet / Agent IDE."}
                          </p>
                        ) : (
                          hosts.map((h) =>
                            envOption(
                              { kind: "ssh", hostId: h.id },
                              "🖥️",
                              h.name || h.host,
                              h.key_exists ? undefined : "No key",
                              `${h.user}@${h.host}:${h.port}`,
                            ),
                          )
                        )}
                        <button
                          className="px-2 py-1.5 text-xs font-medium text-teal-700 hover:underline dark:text-teal-300"
                          onClick={() => { setEnvOpen(false); onNavigate?.("fleet"); }}
                        >
                          Add a machine in Fleet
                        </button>
                      </div>
                    )}
                    <div className="mt-1 flex items-center gap-2 border-t border-gray-100 px-2 py-2 text-sm dark:border-slate-800">
                      <span aria-hidden>⬇️</span>
                      <span>
                        <span className="block font-medium">Desktop app</span>
                        <span className="block text-xs text-gray-500">You are using it — agents run on this computer.</span>
                      </span>
                    </div>
                  </div>
                </>
              )}
            </div>

            <div className="flex-1" />

            {/* Model selector */}
            <div className="relative">
              <button
                className="btn-ghost flex items-center gap-2 !px-3 !py-1.5 text-sm"
                onClick={() => { setModelOpen((v) => !v); setEnvOpen(false); }}
                aria-haspopup="menu"
                aria-expanded={modelOpen}
              >
                {modelLabelFor(settings.homeModel, modelOptions)} <span aria-hidden>▾</span>
              </button>
              {modelOpen && (
                <>
                  <button className="fixed inset-0 z-10 cursor-default" aria-label="Close model menu" onClick={() => setModelOpen(false)} />
                  <div className="card absolute right-0 top-full z-20 mt-1 w-72 !p-2 shadow-lg" role="menu" aria-label="Model">
                    {modelOptions.map((o) => (
                      <button
                        key={o.value}
                        className="flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-sm hover:bg-teal-50 dark:hover:bg-teal-950"
                        onClick={() => {
                          void update({ homeModel: o.value });
                          setModelOpen(false);
                        }}
                      >
                        <span className="min-w-0 flex-1">
                          <span className="block font-medium">{o.label}</span>
                          <span className="block text-xs text-gray-500">{o.note}</span>
                        </span>
                        {settings.homeModel === o.value && <span aria-label="Selected">✓</span>}
                      </button>
                    ))}
                    <button
                      className="px-2 py-1.5 text-xs font-medium text-teal-700 hover:underline dark:text-teal-300"
                      onClick={() => { setModelOpen(false); onNavigate?.("models"); }}
                    >
                      More models…
                    </button>
                  </div>
                </>
              )}
            </div>

            <button
              className="btn-primary flex h-10 w-10 items-center justify-center !rounded-full !p-0 text-lg"
              title="Send"
              aria-label="Send"
              disabled={sending || !prompt.trim()}
              onClick={() => void send()}
            >
              {sending ? "…" : "↑"}
            </button>
          </div>
          <p className="pt-2 text-xs text-gray-500">{resolved.status}</p>
        </div>

        {/* Cloud sandbox setup */}
        {envSel.kind === "cloud" && !settings.cloudSandboxUrl.trim() && (
          <div className="card mt-3">
            <h2 className="font-bold">Set up your cloud sandbox</h2>
            <p className="mt-1 text-sm text-gray-500">
              Point LocalBotz at your own VPS running the LocalBotz task API
              (POST /v1/tasks). Nothing runs in the cloud until this is set —
              tasks are never sent to a server you did not choose.
            </p>
            <div className="mt-3 flex gap-2">
              <input
                className="input flex-1"
                placeholder="https://sandbox.your-company.com"
                value={cloudUrlDraft}
                onChange={(e) => setCloudUrlDraft(e.target.value)}
                aria-label="Cloud sandbox URL"
              />
              <button
                className="btn-primary"
                disabled={!/^https?:\/\/.+/.test(cloudUrlDraft.trim())}
                onClick={() => void update({ cloudSandboxUrl: cloudUrlDraft.trim() })}
              >
                Save
              </button>
            </div>
            <button
              className="mt-2 text-xs font-medium text-teal-700 hover:underline dark:text-teal-300"
              onClick={() => onOpenSettings?.("environment")}
            >
              Manage in Settings → Environment
            </button>
          </div>
        )}

        {/* Dispatch result */}
        {result && (
          <div className={`card mt-3 ${result.error ? "!border-red-300" : ""}`} role="status">
            <div className="flex items-center justify-between gap-2">
              <div className="font-bold">{result.title}</div>
              <button className="text-gray-400 hover:text-gray-700" aria-label="Dismiss result" onClick={() => setResult(null)}>✕</button>
            </div>
            <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">{result.status}</p>
            {result.body && (
              <p className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap text-sm">{result.body}</p>
            )}
            {result.actionView && (
              <button
                className="btn-ghost mt-3 text-sm"
                onClick={() => {
                  if (result.actionView === "settings") onOpenSettings?.("account");
                  else if (result.actionView === "sessions") onOpenSessions();
                  else onNavigate?.(result.actionView!);
                }}
              >
                {result.actionLabel}
              </button>
            )}
          </div>
        )}

        {/* Quick chips: recent + suggested */}
        <div className="mt-4 flex flex-wrap gap-2" aria-label="Quick prompts">
          {recentTasks.map((task) => (
            <button
              key={task.code}
              className="btn-ghost !rounded-full !px-3 !py-1.5 text-sm"
              title={`${task.code} · ${task.status}`}
              onClick={() => onNavigate?.("employees")}
            >
              {task.code} · {(task.title || task.prompt).slice(0, 42)}
            </button>
          ))}
          {(stats?.recent.sessions ?? []).slice(0, 2).map((s) => (
            <button
              key={s.id}
              className="btn-ghost !rounded-full !px-3 !py-1.5 text-sm"
              onClick={() => (onOpenSession ? onOpenSession(s.id) : onOpenSessions())}
            >
              💬 {s.title.slice(0, 42)}
            </button>
          ))}
          {SUGGESTED_PROMPTS.map((s) => (
            <button
              key={s}
              className="btn-ghost !rounded-full !px-3 !py-1.5 text-sm"
              onClick={() => setPrompt(s)}
            >
              {s}
            </button>
          ))}
        </div>
      </div>

      {/* Dashboard below the ask box */}
      <div className="mt-10 flex flex-wrap items-end justify-between gap-3">
        <h2 className="text-lg font-bold">Your workspace</h2>
        <div className="flex gap-1" role="group" aria-label="Date range">
          {(["7d", "30d"] as const).map((r) => (
            <button key={r} className={`btn-ghost ${range === r ? "!bg-teal-700 !text-white" : ""}`} onClick={() => setRange(r)}>
              {r === "7d" ? "Last 7 days" : "Last 30 days"}
            </button>
          ))}
        </div>
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <OfficePreview onNavigate={onNavigate} />
        <FeedPreview onOpen={onNavigate ? () => onNavigate("feed") : undefined} />
        <IdeasPreview onOpen={onNavigate ? () => onNavigate("ideas") : undefined} />
      </div>

      {loading && !stats && <p className="mt-6 text-sm text-gray-500">Loading your activity…</p>}

      {error && (
        <div className="card mt-6">
          <p className="text-sm text-red-800">{error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh(range)}>Try again</button>
        </div>
      )}

      {stats && isEmpty && (
        <div className="card mt-6" data-testid="home-empty">
          <p className="font-bold">No activity yet</p>
          <p className="mt-1 text-sm text-gray-500">
            No sessions yet — your first prompt above starts one. Your
            activity will show up here as you use LocalBotz.
          </p>
          <button className="btn-primary mt-4" onClick={onOpenSessions}>Start a session</button>
        </div>
      )}

      {stats && !isEmpty && (
        <>
          <div className="mt-6 grid grid-cols-2 gap-3 md:grid-cols-4">
            <div className="card" data-testid="stat-sessions">
              <div className="text-xs text-gray-500">Sessions</div>
              <div className="text-2xl font-bold">{fmt(t!.sessions)}</div>
              <div className="text-xs text-gray-500">in the last {stats.range_days} days</div>
            </div>
            <div className="card" data-testid="stat-tokens">
              <div className="text-xs text-gray-500">Tokens</div>
              <div className="text-2xl font-bold">{fmt(t!.tokens)}</div>
              <div className="text-xs text-gray-500">{fmt(t!.messages)} messages</div>
            </div>
            <div className="card" data-testid="stat-tools">
              <div className="text-xs text-gray-500">Tool calls</div>
              <div className="text-2xl font-bold">{fmt(t!.tool_calls)}</div>
              <div className="text-xs text-gray-500">
                {fmt(t!.tool_calls_allowed)} allowed · {fmt(t!.tool_calls_denied)} denied · {fmt(t!.runs)} runs
              </div>
            </div>
            <div className="card" data-testid="stat-artifacts">
              <div className="text-xs text-gray-500">Artifacts</div>
              <div className="text-2xl font-bold">{fmt(t!.artifacts)}</div>
              <div className="text-xs text-gray-500">created in the range</div>
            </div>
          </div>

          <div className="card mt-4">
            <h2 className="font-bold">Tokens per day</h2>
            <p className="text-xs text-gray-500">{stats.start_date} – {stats.end_date}</p>
            <div className="mt-3"><TokensChart daily={stats.daily} /></div>
          </div>

          {stats.by_model.length > 0 && (
            <div className="card mt-4">
              <h2 className="font-bold">Tokens by model</h2>
              <div className="mt-3"><ModelBars byModel={stats.by_model} /></div>
            </div>
          )}

          {activity.length > 0 && (
            <div className="card mt-4">
              <h2 className="font-bold">Recent activity</h2>
              <ul className="mt-2 divide-y divide-gray-100 dark:divide-slate-700">
                {activity.map((a, i) => (
                  <li key={`${a.kind}-${i}`} className="flex items-center gap-3 py-2 text-sm">
                    <span aria-hidden>{a.icon}</span>
                    <span className="min-w-0 flex-1 truncate font-medium">{a.label}</span>
                    <span className="shrink-0 text-gray-500">{a.detail}</span>
                    <span className="w-16 shrink-0 text-right text-gray-500">{relTime(a.ts)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}
