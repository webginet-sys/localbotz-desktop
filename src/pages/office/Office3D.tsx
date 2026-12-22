/**
 * 3D Office Dashboard — CRM inside a live 3D office.
 * Webginet Team original. Real LocalBotz data: hub employee/agent
 * keys, meetings, tasks, sales, quotations, invoices. Avatar
 * movement is a visual simulation from those statuses — it does
 * not track people.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import Office3DScene, { type SceneSelection } from "../../components/Office3DScene";
import { office, type Meeting, type SalesEntry, type Task } from "../../lib/office";
import { billing, formatMoney, type Invoice, type Quote } from "../../lib/billing";
import { hub, type HubLive } from "../../lib/hub";
import {
  buildContacts,
  buildDeals,
  buildTeam,
  pipelineTotals,
  stageToStatus,
  DEAL_STAGES,
  STATUS_COLORS,
  STATUS_LABELS,
  type Deal,
  type DealStage,
  type TeamMember,
} from "../../lib/office3d";
import type { ViewId } from "../../lib/nav";
import { Notice, OfficeHeader, State } from "./shared";

type Tab = "office" | "pipeline" | "contacts" | "meetings" | "team" | "tasks" | "reports" | "settings";
const TABS: { id: Tab; label: string; icon: string }[] = [
  { id: "office", label: "Office", icon: "🏢" },
  { id: "pipeline", label: "Pipeline", icon: "🎯" },
  { id: "contacts", label: "Contacts", icon: "👥" },
  { id: "meetings", label: "Meetings", icon: "🤝" },
  { id: "team", label: "Team", icon: "🧑‍💼" },
  { id: "tasks", label: "Tasks", icon: "✅" },
  { id: "reports", label: "Reports", icon: "📊" },
  { id: "settings", label: "Settings", icon: "⚙️" },
];

interface Data {
  meetings: Meeting[];
  tasks: Task[];
  sales: SalesEntry[];
  quotes: Quote[];
  invoices: Invoice[];
  live: HubLive | null;
}

const EMPTY: Data = { meetings: [], tasks: [], sales: [], quotes: [], invoices: [], live: null };

function fmtWhen(v: string | null): string {
  if (!v) return "—";
  const d = new Date(v);
  return Number.isNaN(d.getTime())
    ? v
    : d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

export default function Office3D({
  readOnly,
  onNavigate,
}: {
  readOnly: boolean;
  onNavigate?: (view: ViewId) => void;
}) {
  const [tab, setTab] = useState<Tab>("office");
  const [data, setData] = useState<Data>(EMPTY);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [dark, setDark] = useState(false);
  const [paused, setPaused] = useState(false);
  const [lowQuality, setLowQuality] = useState(false);
  const [selected, setSelected] = useState<SceneSelection | null>(null);
  const [dragDeal, setDragDeal] = useState<Deal | null>(null);
  const [assistant, setAssistant] = useState<{ role: "user" | "assistant"; text: string }[]>([]);
  const [assistantInput, setAssistantInput] = useState("");
  const [assistantBusy, setAssistantBusy] = useState(false);
  const [pendingTask, setPendingTask] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [meetings, tasks, sales, quotes, invoices, live] = await Promise.all([
        office.listMeetings().catch(() => []),
        office.listTasks().catch(() => []),
        office.listSales().catch(() => []),
        billing.listQuotations().catch(() => []),
        billing.listInvoices().catch(() => []),
        hub.live().catch(() => null),
      ]);
      setData({ meetings, tasks, sales, quotes, invoices, live });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const team = useMemo(
    () => buildTeam(data.live?.hubKeys ?? [], data.meetings, data.tasks, data.sales),
    [data],
  );
  const deals = useMemo(() => buildDeals(data.quotes, data.sales), [data]);
  const totals = useMemo(() => pipelineTotals(deals), [deals]);
  const contacts = useMemo(
    () => buildContacts(data.quotes, data.invoices, data.sales, data.tasks, data.meetings),
    [data],
  );
  const today = new Date().toDateString();
  const meetingsToday = data.meetings.filter(
    (m) => m.starts_at && new Date(m.starts_at).toDateString() === today,
  );
  const openTasks = data.tasks.filter((t) => t.status !== "done");
  const currency = data.quotes[0]?.currency || data.sales[0]?.currency || "";
  const pipelineValue = deals
    .filter((d) => d.stage !== "won" && d.stage !== "lost")
    .reduce((s, d) => s + d.amount, 0);
  const selectedMember: TeamMember | undefined =
    selected?.kind === "member" ? team.find((m) => m.id === selected.id) : undefined;

  const moveDeal = async (deal: Deal, stage: DealStage) => {
    if (readOnly || deal.stage === stage) return;
    const status = stageToStatus(deal.source, stage);
    try {
      if (deal.source === "quotation") await billing.updateQuotation(deal.id, { status });
      else await office.updateSale(deal.id, { status });
      setNotice(`${deal.title} moved to ${DEAL_STAGES.find((s) => s.id === stage)?.label}.`);
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  };

  const askAssistant = async (prompt: string) => {
    const text = prompt.trim();
    if (!text || assistantBusy) return;
    setAssistant((a) => [...a, { role: "user", text }]);
    setAssistantInput("");
    setAssistantBusy(true);
    const context = [
      `Team: ${team.map((m) => `${m.name} (${STATUS_LABELS[m.status]})`).join(", ") || "none yet"}`,
      `Meetings today: ${meetingsToday.map((m) => m.title).join(", ") || "none"}`,
      `Open tasks: ${openTasks.length}; pipeline value: ${formatMoney(pipelineValue, currency)}`,
      `Deals by stage: ${DEAL_STAGES.map((s) => `${s.label} ${totals[s.id].count}`).join(", ")}`,
    ].join("\n");
    try {
      const r = await office.aiDraft(
        `You are the LocalBotz office assistant. Answer briefly and practically.\n${context}\n\nRequest: ${text}`,
      );
      setAssistant((a) => [...a, { role: "assistant", text: r.body || r.subject || "No reply." }]);
    } catch (e) {
      setAssistant((a) => [...a, {
        role: "assistant",
        text: `Assistant unavailable (${e instanceof Error ? e.message : String(e)}). Add a provider key or local model in Hub, then try again.`,
      }]);
    } finally {
      setAssistantBusy(false);
    }
  };

  const confirmPendingTask = async () => {
    if (!pendingTask) return;
    try {
      await office.createTask({ title: pendingTask, status: "todo", priority: "normal" });
      setNotice(`Task created: ${pendingTask}`);
      setPendingTask(null);
      await load();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e));
    }
  };

  const kpis = [
    { label: "Team in office", value: String(team.length), sub: `${team.filter((m) => m.status === "meeting").length} in meetings` },
    { label: "Meetings today", value: String(meetingsToday.length), sub: meetingsToday[0]?.title || "Nothing scheduled" },
    { label: "Open tasks", value: String(openTasks.length), sub: `${openTasks.filter((t) => t.priority === "high" || t.priority === "urgent").length} high priority` },
    { label: "Pipeline value", value: formatMoney(pipelineValue, currency), sub: `${deals.length} deals tracked` },
  ];

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="3D Office"
        sub="Your CRM inside a live 3D office. Avatars move by real meeting, task and agent status — a visual simulation, not people tracking."
        action={
          <div className="flex flex-wrap gap-2">
            <button className="btn-ghost !py-1.5 text-sm" onClick={() => setDark((d) => !d)}>
              {dark ? "☀️ Day" : "🌙 Night"}
            </button>
            <button className="btn-ghost !py-1.5 text-sm" onClick={() => setPaused((p) => !p)}>
              {paused ? "▶ Resume" : "⏸ Pause"}
            </button>
            <button className="btn-ghost !py-1.5 text-sm" onClick={() => void load()}>↻ Refresh</button>
          </div>
        }
      />
      <Notice text={notice} />
      <State loading={loading} error={error} empty={false} emptyText="" onRetry={load} />

      <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="3D Office pages">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            className={tab === t.id ? "btn !py-1.5 text-sm" : "btn-ghost !py-1.5 text-sm"}
            onClick={() => setTab(t.id)}
          >
            {t.icon} {t.label}
          </button>
        ))}
      </div>

      {tab === "office" && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            {kpis.map((k) => (
              <div key={k.label} className="card">
                <p className="text-xs font-semibold uppercase tracking-wide" style={{ color: "var(--muted)" }}>{k.label}</p>
                <p className="mt-1 text-2xl font-bold">{k.value}</p>
                <p className="truncate text-sm" style={{ color: "var(--muted)" }}>{k.sub}</p>
              </div>
            ))}
          </div>

          <div className="grid gap-4 xl:grid-cols-[1fr_340px]">
            <div className="card !p-2">
              {team.length === 0 && !loading ? (
                <div className="p-6 text-sm">
                  <p className="font-semibold">Your 3D office is empty — for now.</p>
                  <p className="mt-1" style={{ color: "var(--muted)" }}>
                    Add employee/agent keys in Hub, or assign tasks and meetings to people,
                    and they will appear here at their desks.
                  </p>
                  {onNavigate && (
                    <button className="btn mt-3 !py-1.5 text-sm" onClick={() => onNavigate("hub")}>
                      Open Hub
                    </button>
                  )}
                </div>
              ) : (
                <Office3DScene
                  members={team}
                  dark={dark}
                  paused={paused}
                  lowQuality={lowQuality}
                  onSelect={setSelected}
                />
              )}
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-2 py-2 text-xs" style={{ color: "var(--muted)" }}>
                <span>Drag to orbit · scroll to zoom · click a person or desk</span>
                {Object.entries(STATUS_LABELS).map(([s, label]) => (
                  <span key={s} className="inline-flex items-center gap-1">
                    <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: STATUS_COLORS[s as keyof typeof STATUS_COLORS] }} />
                    {label}
                  </span>
                ))}
              </div>
            </div>

            <div className="space-y-4">
              <div className="card">
                <h2 className="section-title">Detail</h2>
                {selectedMember ? (
                  <div className="mt-2 space-y-1 text-sm">
                    <p className="text-base font-bold">{selectedMember.name}</p>
                    <p style={{ color: "var(--muted)" }}>
                      {selectedMember.kind === "agent" ? "AI agent" : "Team member"} · {selectedMember.role}
                    </p>
                    <p>
                      <span className="pill" style={{ background: STATUS_COLORS[selectedMember.status], color: "#fff" }}>
                        {STATUS_LABELS[selectedMember.status]}
                      </span>
                    </p>
                    <p>{selectedMember.statusNote}</p>
                    <p style={{ color: "var(--muted)" }}>
                      {selectedMember.openTasks} open tasks · {selectedMember.requestsThisMonth} hub requests this month
                      {selectedMember.errorsThisMonth ? ` · ${selectedMember.errorsThisMonth} errors` : ""}
                    </p>
                  </div>
                ) : selected ? (
                  <p className="mt-2 text-sm">{selected.label} — click a person to see their status, tasks and hub usage.</p>
                ) : (
                  <p className="mt-2 text-sm" style={{ color: "var(--muted)" }}>
                    Click any avatar or desk in the office.
                  </p>
                )}
              </div>

              <div className="card">
                <h2 className="section-title">AI assistant</h2>
                <div className="mt-2 max-h-56 space-y-2 overflow-y-auto text-sm">
                  {assistant.length === 0 && (
                    <p style={{ color: "var(--muted)" }}>
                      Ask about today, or use a quick action. Writes always need your approval.
                    </p>
                  )}
                  {assistant.map((m, i) => (
                    <p key={i} className={m.role === "user" ? "font-semibold" : ""}>
                      {m.role === "user" ? "You: " : "Assistant: "}{m.text}
                    </p>
                  ))}
                  {assistantBusy && <p style={{ color: "var(--muted)" }}>Thinking…</p>}
                </div>
                <div className="mt-3 flex flex-wrap gap-1.5">
                  <button className="btn-ghost !py-1 text-xs" disabled={assistantBusy}
                    onClick={() => void askAssistant("Summarize today for the office in 5 bullet points.")}>
                    Summarize today
                  </button>
                  <button className="btn-ghost !py-1 text-xs" disabled={assistantBusy}
                    onClick={() => void askAssistant("Draft a short follow-up message for our most valuable open deal.")}>
                    Draft follow-up
                  </button>
                  <button className="btn-ghost !py-1 text-xs" disabled={readOnly}
                    onClick={() => setPendingTask("Follow up on open pipeline deals")}>
                    Create follow-up task
                  </button>
                </div>
                {pendingTask && (
                  <div className="mt-3 rounded-xl border p-3 text-sm">
                    <p>Create task “{pendingTask}”?</p>
                    <div className="mt-2 flex gap-2">
                      <button className="btn !py-1 text-sm" onClick={() => void confirmPendingTask()}>Approve</button>
                      <button className="btn-ghost !py-1 text-sm" onClick={() => setPendingTask(null)}>Cancel</button>
                    </div>
                  </div>
                )}
                <form
                  className="mt-3 flex gap-2"
                  onSubmit={(e) => { e.preventDefault(); void askAssistant(assistantInput); }}
                >
                  <input
                    className="input flex-1"
                    placeholder="Ask the office assistant…"
                    value={assistantInput}
                    onChange={(e) => setAssistantInput(e.target.value)}
                  />
                  <button className="btn !py-1.5 text-sm" disabled={assistantBusy}>Ask</button>
                </form>
              </div>
            </div>
          </div>
        </div>
      )}

      {tab === "pipeline" && (
        <div className="grid gap-3 md:grid-cols-3 xl:grid-cols-5">
          {DEAL_STAGES.map((stage) => (
            <div
              key={stage.id}
              className="card min-h-48"
              onDragOver={(e) => e.preventDefault()}
              onDrop={() => { if (dragDeal) void moveDeal(dragDeal, stage.id); setDragDeal(null); }}
            >
              <p className="flex items-center justify-between font-bold">
                <span><span className="mr-1 inline-block h-2.5 w-2.5 rounded-full" style={{ background: stage.color }} />{stage.label}</span>
                <span className="text-sm" style={{ color: "var(--muted)" }}>{totals[stage.id].count}</span>
              </p>
              <p className="text-sm" style={{ color: "var(--muted)" }}>{formatMoney(totals[stage.id].value, currency)}</p>
              <div className="mt-3 space-y-2">
                {deals.filter((d) => d.stage === stage.id).map((d) => (
                  <div
                    key={`${d.source}-${d.id}`}
                    className="cursor-grab rounded-xl border p-2.5 text-sm active:cursor-grabbing"
                    draggable={!readOnly}
                    onDragStart={() => setDragDeal(d)}
                  >
                    <p className="font-semibold">{d.title}</p>
                    <p style={{ color: "var(--muted)" }}>{d.client}{d.owner ? ` · ${d.owner}` : ""}</p>
                    <p className="font-semibold">{formatMoney(d.amount, d.currency || currency)}</p>
                    <p className="text-xs" style={{ color: "var(--muted)" }}>
                      {d.source === "quotation" ? "Quotation" : "Sale"} · {d.rawStatus}
                    </p>
                  </div>
                ))}
                {totals[stage.id].count === 0 && (
                  <p className="text-sm" style={{ color: "var(--muted)" }}>Drop deals here</p>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {tab === "contacts" && (
        <div className="card overflow-x-auto">
          {contacts.length === 0 ? (
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              No contacts yet. Clients appear here from quotations, invoices, sales, tasks and meetings.
            </p>
          ) : (
            <table className="w-full text-left text-sm">
              <thead><tr style={{ color: "var(--muted)" }}>
                <th className="py-2">Client</th><th>Deals</th><th>Quotes</th><th>Invoices</th>
                <th>Open tasks</th><th>Meetings</th><th>Value</th><th>Unpaid</th>
              </tr></thead>
              <tbody>
                {contacts.map((c) => (
                  <tr key={c.name} className="border-t">
                    <td className="py-2 font-semibold">{c.name}</td>
                    <td>{c.deals}</td><td>{c.quotes}</td><td>{c.invoices}</td>
                    <td>{c.openTasks}</td><td>{c.meetings}</td>
                    <td>{formatMoney(c.value, c.currency || currency)}</td>
                    <td>{c.unpaid ? formatMoney(c.unpaid, c.currency || currency) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {tab === "meetings" && (
        <div className="grid gap-3 md:grid-cols-2">
          {data.meetings.length === 0 && (
            <p className="card text-sm" style={{ color: "var(--muted)" }}>No meetings yet. Add one in Office → Meetings and attendees will walk to the glass room.</p>
          )}
          {[...data.meetings]
            .sort((a, b) => String(a.starts_at).localeCompare(String(b.starts_at)))
            .map((m) => (
              <div key={m.id} className="card text-sm">
                <p className="font-bold">{m.title}</p>
                <p style={{ color: "var(--muted)" }}>{fmtWhen(m.starts_at)}{m.location ? ` · ${m.location}` : ""}</p>
                <p className="mt-1">{m.attendees.join(", ") || "No attendees listed"}</p>
                {m.agenda && <p className="mt-1" style={{ color: "var(--muted)" }}>{m.agenda}</p>}
              </div>
            ))}
        </div>
      )}

      {tab === "team" && (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {team.length === 0 && (
            <p className="card text-sm" style={{ color: "var(--muted)" }}>No team yet. Add employee/agent keys in Hub.</p>
          )}
          {team.map((m) => (
            <button key={m.id} className="card text-left text-sm" onClick={() => { setSelected({ kind: "member", id: m.id, label: m.name }); setTab("office"); }}>
              <p className="font-bold">{m.kind === "agent" ? "🤖" : "🧑"} {m.name}</p>
              <p style={{ color: "var(--muted)" }}>{m.role} · {m.openTasks} open tasks</p>
              <p className="mt-1">
                <span className="pill" style={{ background: STATUS_COLORS[m.status], color: "#fff" }}>
                  {STATUS_LABELS[m.status]}
                </span>{" "}
                {m.statusNote}
              </p>
            </button>
          ))}
        </div>
      )}

      {tab === "tasks" && (
        <div className="card text-sm">
          {data.tasks.length === 0 && <p style={{ color: "var(--muted)" }}>No tasks yet.</p>}
          <ul className="divide-y">
            {data.tasks.map((t) => (
              <li key={t.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <span><strong>{t.title}</strong>{" "}
                  <span style={{ color: "var(--muted)" }}>{t.assignee || "Unassigned"}{t.client ? ` · ${t.client}` : ""}</span>
                </span>
                <span className="flex items-center gap-2">
                  <span className="pill">{t.status.replace("_", " ")}</span>
                  {!readOnly && t.status !== "done" && (
                    <button className="btn-ghost !py-1 text-xs"
                      onClick={() => void office.moveTask(t.id, "done").then(load)}>
                      Done
                    </button>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {tab === "reports" && (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="card">
            <h2 className="section-title">Pipeline by stage</h2>
            <div className="mt-3 space-y-2 text-sm">
              {DEAL_STAGES.map((s) => {
                const max = Math.max(1, ...DEAL_STAGES.map((x) => totals[x.id].value));
                return (
                  <div key={s.id}>
                    <p className="flex justify-between"><span>{s.label}</span>
                      <span>{totals[s.id].count} · {formatMoney(totals[s.id].value, currency)}</span></p>
                    <div className="h-2.5 rounded-full" style={{ background: "var(--accent-soft)" }}>
                      <div className="h-full rounded-full" style={{ width: `${(totals[s.id].value / max) * 100}%`, background: s.color }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
          <div className="card text-sm">
            <h2 className="section-title">Sales & hub usage</h2>
            <p className="mt-2">Sales entries: <strong>{data.sales.length}</strong> · won value{" "}
              <strong>{formatMoney(totals.won.value, currency)}</strong></p>
            <p>Quotations: <strong>{data.quotes.length}</strong> · Invoices: <strong>{data.invoices.length}</strong> ·
              unpaid <strong>{formatMoney(data.invoices.reduce((s, i) => s + (i.balance || 0), 0), currency)}</strong></p>
            <p>Hub requests this month: <strong>{String(data.live?.totals.requestsThisMonth ?? "—")}</strong> ·
              errors <strong>{String(data.live?.totals.errorsThisMonth ?? "—")}</strong></p>
            {onNavigate && (
              <div className="mt-3 flex gap-2">
                <button className="btn-ghost !py-1.5 text-sm" onClick={() => onNavigate("sales")}>Sales Reports</button>
                <button className="btn-ghost !py-1.5 text-sm" onClick={() => onNavigate("hub")}>Hub usage</button>
              </div>
            )}
          </div>
        </div>
      )}

      {tab === "settings" && (
        <div className="card max-w-2xl space-y-4 text-sm">
          <h2 className="section-title">3D Office settings</h2>
          <label className="flex items-center justify-between gap-3">
            <span>Night mode (dark scene + warm lights)</span>
            <input type="checkbox" checked={dark} onChange={(e) => setDark(e.target.checked)} />
          </label>
          <label className="flex items-center justify-between gap-3">
            <span>Pause avatar animation (performance)</span>
            <input type="checkbox" checked={paused} onChange={(e) => setPaused(e.target.checked)} />
          </label>
          <label className="flex items-center justify-between gap-3">
            <span>Low quality (no shadows, lower resolution — older GPUs)</span>
            <input type="checkbox" checked={lowQuality} onChange={(e) => setLowQuality(e.target.checked)} />
          </label>
          <p style={{ color: "var(--muted)" }}>
            Team, meetings, tasks, pipeline and contacts come from your existing LocalBotz
            Office, Billing and Hub data — nothing is duplicated or sent anywhere.
          </p>
          {onNavigate && (
            <div className="flex flex-wrap gap-2">
              <button className="btn-ghost !py-1.5" onClick={() => onNavigate("settings")}>App Settings</button>
              <button className="btn-ghost !py-1.5" onClick={() => onNavigate("hub")}>Hub & agent keys</button>
              <button className="btn-ghost !py-1.5" onClick={() => onNavigate("company")}>Company profile</button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
