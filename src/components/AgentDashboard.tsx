import type { HubLive, HubLiveJob } from "../lib/hub";
import { fmtNum, fmtTime, usageFailed, usageLabel, usageMeta } from "./LiveMap";

function expiryLabel(expiresAt: string | null): string {
  if (!expiresAt) return "no expiry";
  const d = new Date(expiresAt);
  if (Number.isNaN(d.getTime())) return `expires ${expiresAt}`;
  return d.getTime() < Date.now()
    ? `expired ${d.toLocaleDateString()}`
    : `expires ${d.toLocaleDateString()}`;
}

function jobLabel(j: HubLiveJob): string {
  return j.title || j.name || j.type || j.id || "job";
}

function jobMeta(j: HubLiveJob): string {
  const bits: string[] = [];
  const who = j.hubKeyName || j.agent;
  if (who) bits.push(String(who));
  const t = fmtTime(j.updatedAt ?? j.startedAt ?? j.createdAt);
  if (t) bits.push(t);
  if (typeof j.progress === "number")
    bits.push(`${Math.round(j.progress <= 1 ? j.progress * 100 : j.progress)}%`);
  if (j.error) bits.push(String(j.error));
  return bits.join(" · ");
}

const COUNT_STYLE: Record<string, string> = {
  queued: "bg-gray-100 text-gray-700 dark:bg-slate-800 dark:text-gray-200",
  running: "bg-teal-100 text-teal-900 dark:bg-teal-900 dark:text-teal-100",
  done: "bg-emerald-100 text-emerald-900 dark:bg-emerald-900 dark:text-emerald-100",
  failed: "bg-red-100 text-red-900 dark:bg-red-900 dark:text-red-100",
  stalled: "bg-amber-100 text-amber-900 dark:bg-amber-900 dark:text-amber-100",
};

/** Agents dashboard — one card per agent/employee hub key, the
 * resource queue, and the manager log. Receives the same polled
 * live snapshot as the Live Map (single fetch in the Hub page). */
export default function AgentDashboard({
  live,
  loading,
  error,
}: {
  live: HubLive | null;
  loading: boolean;
  error: string;
}) {
  return (
    <section className="card mt-4">
      <h2 className="section-title !mb-0">Agents &amp; employees</h2>
      <p className="text-xs text-gray-500">
        Every agent and employee spends through their own hub key, with
        its own budget, aliases and audit trail.
      </p>

      {live && live.counts.stalled > 0 && (
        <div className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          <span className="font-semibold">Stall watcher:</span>{" "}
          {live.counts.stalled} job{live.counts.stalled === 1 ? "" : "s"} stalled.
          Check the queue below — a provider may be cooling down, out of
          budget, or a local model may still be loading. Failover routes
          on the alias keep other work moving.
        </div>
      )}

      {error && !live && (
        <p className="mt-3 text-sm text-gray-500">
          Agent data unavailable until Creator Hub answers ({error}).
        </p>
      )}
      {loading && !live && !error && (
        <p className="mt-3 text-sm text-gray-500">Loading agents…</p>
      )}

      {live && (
        <>
          {live.hubKeys.length === 0 ? (
            <p className="mt-3 rounded-md border border-dashed border-gray-300 px-3 py-3 text-sm text-gray-500 dark:border-slate-700">
              No agent or employee keys yet. Employee keys are a Team-plan
              feature — create them in the full dashboard, or connect a
              coding tool from the Connections page to mint its agent key.
            </p>
          ) : (
            <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {live.hubKeys.map((k) => {
                const used = k.month?.requests ?? k.requestsThisMonth ?? 0;
                const budget = k.monthlyRequestBudget;
                const pct =
                  budget && budget > 0
                    ? Math.min(100, Math.round((used / budget) * 100))
                    : null;
                return (
                  <div
                    key={k.id}
                    className="rounded-md border border-gray-200 px-3 py-3 dark:border-slate-700"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="truncate font-semibold">{k.name}</div>
                        <div className="text-xs text-gray-500">
                          {k.role}
                          {k.prefix ? ` · ${k.prefix}…` : ""} · {expiryLabel(k.expiresAt)}
                        </div>
                      </div>
                      <span className={`pill ${k.enabled ? "" : "bad"}`}>
                        {k.enabled ? "enabled" : "disabled"}
                      </span>
                    </div>

                    <div className="mt-2">
                      <div className="flex justify-between text-xs text-gray-500">
                        <span>
                          {fmtNum(used)} requests this month
                          {budget && budget > 0
                            ? ` of ${fmtNum(budget)} · ${fmtNum(k.requestsRemaining ?? Math.max(0, budget - used))} left${k.budgetResetAt ? ` · resets ${new Date(k.budgetResetAt).toLocaleDateString()}` : ""}`
                            : " · no budget cap"}
                        </span>
                        {pct !== null && <span>{pct}%</span>}
                      </div>
                      {pct !== null && (
                        <div
                          className="mt-1 h-2 overflow-hidden rounded-full bg-gray-200 dark:bg-slate-700"
                          role="progressbar"
                          aria-valuenow={pct}
                          aria-valuemin={0}
                          aria-valuemax={100}
                          aria-label={`${k.name} budget used`}
                        >
                          <div
                            className="h-full rounded-full"
                            style={{
                              width: `${pct}%`,
                              background:
                                pct >= 90 ? "#ef4444" : pct >= 70 ? "#f59e0b" : "var(--accent)",
                            }}
                          />
                        </div>
                      )}
                    </div>

                    <div className="mt-2 grid grid-cols-3 gap-2 text-center text-xs text-gray-500">
                      <div>
                        <div className="text-sm font-semibold text-[var(--text)]">
                          {fmtNum(k.month?.tokens)}
                        </div>
                        tokens
                      </div>
                      <div>
                        <div className="text-sm font-semibold text-[var(--text)]">
                          {typeof k.month?.estimatedCostUsd === "number"
                            ? `$${k.month.estimatedCostUsd.toFixed(2)}`
                            : "—"}
                        </div>
                        est. cost
                      </div>
                      <div>
                        <div className="text-sm font-semibold text-[var(--text)]">
                          {fmtNum(k.month?.errors)}
                        </div>
                        errors
                      </div>
                    </div>

                    {k.allowedAliases?.length > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1">
                        {k.allowedAliases.map((a) => (
                          <span key={a} className="pill">{a}</span>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {/* Resource queue */}
          <h3 className="label mt-5">Resource queue</h3>
          <div className="flex flex-wrap gap-2">
            {(["queued", "running", "done", "failed", "stalled"] as const).map((s) => (
              <span
                key={s}
                className={`rounded-full px-3 py-1 text-sm font-medium ${COUNT_STYLE[s]}`}
              >
                {s}: {fmtNum(live.counts[s])}
              </span>
            ))}
          </div>
          {live.jobs.length === 0 ? (
            <p className="mt-2 text-sm text-gray-500">
              No jobs in the queue. Long agent runs and batch work will
              show up here with their status.
            </p>
          ) : (
            <ul className="mt-2 space-y-1 text-sm">
              {live.jobs.slice(0, 10).map((j, i) => (
                <li
                  key={j.id ?? i}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-100 px-2 py-1.5 dark:border-slate-800"
                >
                  <span className="min-w-0">
                    <span className="block truncate font-medium">{jobLabel(j)}</span>
                    <span className="block text-xs text-gray-500">{jobMeta(j)}</span>
                  </span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                      COUNT_STYLE[(j.status ?? "").toLowerCase()] ?? COUNT_STYLE.queued
                    }`}
                  >
                    {j.status ?? "unknown"}
                  </span>
                </li>
              ))}
            </ul>
          )}

          {/* Manager log */}
          <h3 className="label mt-5">Manager log</h3>
          {live.recent.length === 0 ? (
            <p className="text-sm text-gray-500">
              No requests logged yet this session.
            </p>
          ) : (
            <ul className="space-y-1 text-sm">
              {live.recent.slice(0, 15).map((r, i) => (
                <li key={i} className="flex items-start gap-2 px-1 py-0.5">
                  <span
                    className="mt-1.5 h-2 w-2 shrink-0 rounded-full"
                    style={{ background: usageFailed(r) ? "#ef4444" : "#10b981" }}
                  />
                  <span className="min-w-0">
                    {usageLabel(r)}{" "}
                    <span className="text-xs text-gray-500">{usageMeta(r)}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
