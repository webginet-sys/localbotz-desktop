import { useCallback, useEffect, useState } from "react";
import { sidecar } from "../lib/sidecar";
import type { DashboardStats } from "../lib/types";
import type { ViewId } from "../lib/nav";
import { office, type OfficeDashboard } from "../lib/office";
import { FeedPreview } from "./Feed";
import { IdeasPreview } from "./Ideas";

/**
 * Home dashboard — the screen the user sees every day. Every number
 * comes from GET /dashboard/stats, which aggregates only the local
 * SQLite database (sessions, messages, tool calls, artifacts). There
 * is no character greeting or morning brief in this app yet, so the
 * header is a plain time-of-day greeting and today's date. An empty
 * database shows an honest empty state, never sample data.
 *
 * (There was no Home page in this app before — the default view was
 * Sessions. This page is new, and it is now the default tab.)
 */

function greeting(): string {
  const h = new Date().getHours();
  if (h < 12) return "Good morning";
  if (h < 18) return "Good afternoon";
  return "Good evening";
}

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

/** Tokens per day as vertical SVG bars (same teal as the artifact charts). */
function TokensChart({ daily }: { daily: DashboardStats["daily"] }) {
  const max = Math.max(1, ...daily.map((d) => d.tokens));
  const w = 560;
  const h = 170;
  const gap = 4;
  const bw = (w - gap * (daily.length - 1)) / daily.length;
  const step = daily.length > 14 ? 5 : daily.length > 7 ? 2 : 1;
  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      className="w-full"
      role="img"
      aria-label="Tokens per day"
      data-testid="tokens-chart"
    >
      {daily.map((d, i) => {
        const bh = Math.max(d.tokens > 0 ? 4 : 0, (d.tokens / max) * (h - 34));
        const x = i * (bw + gap);
        return (
          <g key={d.date}>
            <rect
              x={x}
              y={h - 24 - bh}
              width={bw}
              height={bh}
              rx={3}
              fill="var(--accent)"
              data-testid="tokens-bar"
            >
              <title>{`${d.date}: ${fmt(d.tokens)} tokens, ${d.messages} messages`}</title>
            </rect>
            {i % step === 0 && (
              <text
                x={x + bw / 2}
                y={h - 8}
                textAnchor="middle"
                className="fill-gray-500 text-[10px]"
              >
                {shortDate(d.date)}
              </text>
            )}
          </g>
        );
      })}
    </svg>
  );
}

/** Tokens by model as horizontal bars, like the artifact chart. */
function ModelBars({ byModel }: { byModel: DashboardStats["by_model"] }) {
  const max = Math.max(1, ...byModel.map((m) => m.tokens));
  return (
    <div className="space-y-3" data-testid="model-bars">
      {byModel.map((m) => (
        <div key={m.model}>
          <div className="flex justify-between text-sm">
            <span className="font-medium">{m.model}</span>
            <span className="text-gray-500">
              {fmt(m.tokens)} tokens · {m.messages} messages
            </span>
          </div>
          <div className="mt-1 h-3 overflow-hidden rounded-full bg-gray-100 dark:bg-slate-700">
            <div
              className="h-full rounded-full"
              style={{
                width: `${Math.max(2, (m.tokens / max) * 100)}%`,
                background: "var(--accent)",
              }}
              data-testid="model-bar"
            />
          </div>
        </div>
      ))}
    </div>
  );
}

type ActivityItem = {
  kind: "session" | "artifact" | "tool";
  label: string;
  detail: string;
  ts: number;
  icon: string;
};

/** Office at a glance, from GET /office/dashboard (real local data
 * only; an unreachable sidecar shows an honest error + retry). */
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
  useEffect(() => {
    void load();
  }, [load]);
  const cells: { label: string; value: string; view: ViewId }[] = data
    ? [
        { label: "Meetings today", value: String(data.today_meetings.length), view: "meetings" },
        { label: "Tasks due today", value: String(data.today_tasks.length), view: "tasks" },
        { label: "Overdue tasks", value: String(data.overdue_tasks.length), view: "tasks" },
        {
          label: "Sales this month",
          value: `${data.sales_currency ? `${data.sales_currency} ` : ""}${data.sales_this_month_total.toLocaleString()} (${data.sales_this_month_count})`,
          view: "sales",
        },
      ]
    : [];
  return (
    <section className="card md:col-span-2" aria-label="Office preview">
      <div className="flex items-center justify-between gap-2">
        <h2 className="section-title !mb-0">🏢 Office</h2>
        {onNavigate && (
          <div className="flex gap-1">
            <button className="btn-ghost !px-3 !py-1.5 text-sm" onClick={() => onNavigate("reminders")}>
              Reminders
            </button>
            <button className="btn-ghost !px-3 !py-1.5 text-sm" onClick={() => onNavigate("office")}>
              Open office
            </button>
          </div>
        )}
      </div>
      {loading && !data ? (
        <p className="mt-2 text-sm text-gray-500">Loading your office…</p>
      ) : error && !data ? (
        <p className="mt-2 text-sm text-red-700 dark:text-red-300">
          Could not load your office.{" "}
          <button className="underline" onClick={() => void load()}>
            Try again
          </button>
        </p>
      ) : (
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
          {cells.map((c) => (
            <button
              key={c.label}
              className="rounded-md bg-gray-50 p-3 text-left dark:bg-slate-800"
              onClick={() => onNavigate?.(c.view)}
              disabled={!onNavigate}
            >
              <div className="text-xs text-gray-500">{c.label}</div>
              <div className="text-xl font-bold">{c.value}</div>
            </button>
          ))}
        </div>
      )}
    </section>
  );
}

export default function Home({
  onOpenSessions,
  onNavigate,
}: {
  onOpenSessions: () => void;
  onNavigate?: (view: ViewId) => void;
}) {
  const [range, setRange] = useState<"7d" | "30d">("7d");
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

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

  useEffect(() => {
    void refresh(range);
  }, [range, refresh]);

  const t = stats?.totals;
  const isEmpty =
    !!t &&
    t.sessions === 0 &&
    t.messages === 0 &&
    t.tool_calls === 0 &&
    t.artifacts === 0;

  const activity: ActivityItem[] = stats
    ? [
        ...stats.recent.sessions.map((s) => ({
          kind: "session" as const,
          label: s.title,
          detail: `${s.messages} message${s.messages === 1 ? "" : "s"}`,
          ts: s.updated_at,
          icon: "💬",
        })),
        ...stats.recent.artifacts.map((a) => ({
          kind: "artifact" as const,
          label: a.title,
          detail: a.kind,
          ts: a.created_at,
          icon: "📄",
        })),
        ...stats.recent.tool_calls.map((c) => ({
          kind: "tool" as const,
          label: `${c.tool} ${c.target}`.trim(),
          detail: c.allowed ? "allowed" : "denied",
          ts: c.ts,
          icon: "🔧",
        })),
      ]
        .sort((a, b) => b.ts - a.ts)
        .slice(0, 8)
    : [];

  const today = new Date().toLocaleDateString("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
  });

  return (
    <div className="mx-auto max-w-4xl px-6 py-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">{greeting()}</h1>
          <p className="text-sm text-gray-500">{today}</p>
        </div>
        <div className="flex gap-1" role="group" aria-label="Date range">
          {(["7d", "30d"] as const).map((r) => (
            <button
              key={r}
              className={`btn-ghost ${range === r ? "!bg-teal-700 !text-white" : ""}`}
              onClick={() => setRange(r)}
            >
              {r === "7d" ? "Last 7 days" : "Last 30 days"}
            </button>
          ))}
        </div>
      </div>

      <div className="mt-6 grid gap-4 md:grid-cols-2">
        <OfficePreview onNavigate={onNavigate} />
        <FeedPreview onOpen={onNavigate ? () => onNavigate("feed") : undefined} />
        <IdeasPreview onOpen={onNavigate ? () => onNavigate("ideas") : undefined} />
      </div>

      {loading && !stats && <p className="mt-6 text-sm text-gray-500">Loading your activity…</p>}

      {error && (
        <div className="card mt-6">
          <p className="text-sm text-red-800">{error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh(range)}>
            Try again
          </button>
        </div>
      )}

      {stats && isEmpty && (
        <div className="card mt-6" data-testid="home-empty">
          <p className="font-bold">No activity yet</p>
          <p className="mt-1 text-sm text-gray-500">
            No sessions yet — your first prompt starts one. Your activity will
            show up here as you use LocalBotz.
          </p>
          <button className="btn-primary mt-4" onClick={onOpenSessions}>
            Start a session
          </button>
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
                {fmt(t!.tool_calls_allowed)} allowed · {fmt(t!.tool_calls_denied)} denied ·{" "}
                {fmt(t!.runs)} runs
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
            <p className="text-xs text-gray-500">
              {stats.start_date} – {stats.end_date}
            </p>
            <div className="mt-3">
              <TokensChart daily={stats.daily} />
            </div>
          </div>

          {stats.by_model.length > 0 && (
            <div className="card mt-4">
              <h2 className="font-bold">Tokens by model</h2>
              <div className="mt-3">
                <ModelBars byModel={stats.by_model} />
              </div>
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
                    <span className="w-16 shrink-0 text-right text-gray-500">
                      {relTime(a.ts)}
                    </span>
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
