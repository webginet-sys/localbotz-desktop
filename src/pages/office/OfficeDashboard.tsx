import { useCallback, useEffect, useState } from "react";
import { office, type OfficeDashboard as DashboardData } from "../../lib/office";
import {
  OfficeHeader, State, ProgressBar, fmtDate, fmtDateTime, fmtMoney,
  errText, PriorityPill,
} from "./shared";

/** Office dashboard — today at a glance: meetings, tasks, overdue
 * work, this month's sales and tracked goals. Webginet Team original. */

export default function OfficeDashboard({ readOnly }: { readOnly: boolean }) {
  void readOnly; // read-only view; editing happens on each Office page
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setData(await office.dashboard());
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load the office dashboard."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const tracked = (data?.goals ?? []).filter((g) => g.tracking && g.status !== "archived");
  const goalsToShow = tracked.length ? tracked : (data?.goals ?? []);

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Office"
        sub="Today at a glance — meetings, tasks, sales and goals."
        action={
          <button className="btn-ghost" disabled={loading} onClick={() => void refresh()}>
            {loading ? "Refreshing…" : "Refresh"}
          </button>
        }
      />

      <State loading={loading} error={error} empty={false} emptyText=""
        onRetry={() => void refresh()} />

      {!loading && !error && data && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <section className="card">
              <p className="label">Meetings today</p>
              <p className="text-2xl font-bold">{data.today_meetings.length}</p>
            </section>
            <section className="card">
              <p className="label">Tasks due today</p>
              <p className="text-2xl font-bold">{data.today_tasks.length}</p>
            </section>
            <section className="card">
              <p className="label">Overdue tasks</p>
              <p className="text-2xl font-bold">
                {data.overdue_tasks.length}{" "}
                {data.overdue_tasks.length > 0 && <span className="pill bad">needs attention</span>}
              </p>
            </section>
            <section className="card">
              <p className="label">Sales this month</p>
              <p className="text-2xl font-bold">
                {fmtMoney(data.sales_this_month_total, data.sales_currency)}
              </p>
              <p className="text-sm" style={{ color: "var(--muted)" }}>
                {data.sales_this_month_count} sale{data.sales_this_month_count === 1 ? "" : "s"}
              </p>
            </section>
          </div>

          <div className="grid items-start gap-4 lg:grid-cols-2">
            <section className="card space-y-2">
              <h2 className="section-title">Today's meetings</h2>
              {data.today_meetings.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>
                    No meetings today. Enjoy the quiet — or plan one on the Meetings page.
                  </p>
                : data.today_meetings.map((m) => (
                  <div key={m.id} className="flex flex-wrap gap-2 text-sm">
                    <strong className="flex-1">{m.title}</strong>
                    <span style={{ color: "var(--muted)" }}>
                      {m.starts_at ? fmtDateTime(m.starts_at) : ""}
                      {m.location ? ` · ${m.location}` : ""}
                    </span>
                  </div>
                ))}
            </section>

            <section className="card space-y-2">
              <h2 className="section-title">Tasks due today</h2>
              {data.today_tasks.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>
                    Nothing due today.
                  </p>
                : data.today_tasks.map((t) => (
                  <div key={t.id} className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="flex-1">{t.title}
                      {t.assignee ? ` — ${t.assignee}` : ""}</span>
                    <PriorityPill priority={t.priority} />
                    <span className="pill">{t.status.replace("_", " ")}</span>
                  </div>
                ))}
            </section>

            <section className="card space-y-2">
              <h2 className="section-title">Overdue</h2>
              {data.overdue_tasks.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>
                    Nothing overdue. Well done!
                  </p>
                : data.overdue_tasks.map((t) => (
                  <div key={t.id} className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="flex-1">{t.title}
                      {t.assignee ? ` — ${t.assignee}` : ""}</span>
                    <span className="pill bad">due {fmtDate(t.due_date)}</span>
                    <PriorityPill priority={t.priority} />
                  </div>
                ))}
            </section>

            <section className="card space-y-3">
              <h2 className="section-title">Goals being tracked</h2>
              {goalsToShow.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>
                    No tracked goals yet. Tick a goal on the Goals page to see it here.
                  </p>
                : goalsToShow.map((g) => (
                  <div key={g.id} className="space-y-1">
                    <div className="flex flex-wrap gap-2 text-sm">
                      <strong className="flex-1">{g.title}</strong>
                      <span className="pill">{g.category}</span>
                      {g.due_date && (
                        <span style={{ color: "var(--muted)" }}>due {fmtDate(g.due_date)}</span>
                      )}
                    </div>
                    {g.status_note && (
                      <p className="text-sm" style={{ color: "var(--muted)" }}>{g.status_note}</p>
                    )}
                    <ProgressBar value={g.progress} />
                  </div>
                ))}
            </section>
          </div>
        </>
      )}
    </div>
  );
}
