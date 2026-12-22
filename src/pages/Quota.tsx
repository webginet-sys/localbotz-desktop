import { useCallback, useEffect, useState } from "react";
import {
  gateway,
  type QuotaProvider,
  type QuotaState,
  type QuotaUsageRow,
} from "../lib/gateway";

const num = (v: number | null | undefined) =>
  v === null || v === undefined ? "—" : v.toLocaleString();
const usd = (v: number | null | undefined) =>
  v === null || v === undefined ? "—" : `$${v.toFixed(2)}`;

function fmtReset(resetAt: string | null | undefined): string {
  if (!resetAt) return "";
  const d = new Date(resetAt);
  return Number.isNaN(d.getTime()) ? "" : `Resets ${d.toLocaleDateString()}`;
}

/** Remaining-budget bar. Only drawn when the total is known;
 * otherwise the remaining figure is shown as text alone. */
function BudgetBar({
  label,
  remaining,
  total,
  format,
  exceeded,
}: {
  label: string;
  remaining: number | null | undefined;
  total: number | null | undefined;
  format: (v: number) => string;
  exceeded?: boolean;
}) {
  if (remaining === null || remaining === undefined) return null;
  const pct =
    total && total > 0 ? Math.max(0, Math.min(100, (remaining / total) * 100)) : null;
  return (
    <div>
      <div className="flex flex-wrap justify-between gap-2 text-xs">
        <span className="text-gray-500">{label}</span>
        <span className={exceeded ? "font-medium text-red-600" : ""}>
          {format(remaining)} left
          {total && total > 0 ? ` of ${format(total)}` : ""}
          {exceeded ? " · budget reached" : ""}
        </span>
      </div>
      {pct !== null && (
        <div
          className="mt-1 h-2 overflow-hidden rounded-full bg-gray-100 dark:bg-slate-800"
          role="progressbar"
          aria-label={label}
          aria-valuenow={Math.round(pct)}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div
            className="h-full rounded-full"
            style={{
              width: `${pct}%`,
              background: exceeded || pct < 10 ? "#dc2626" : "var(--accent)",
            }}
          />
        </div>
      )}
    </div>
  );
}

function UsageTable({
  title,
  firstColumn,
  rows,
  labelOf,
}: {
  title: string;
  firstColumn: string;
  rows: QuotaUsageRow[];
  labelOf: (row: QuotaUsageRow) => string;
}) {
  return (
    <div className="card mt-4">
      <h2 className="section-title">{title}</h2>
      {rows.length === 0 ? (
        <p className="text-sm text-gray-500">No usage recorded yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="text-xs text-gray-500">
                <th className="py-1 pr-3 font-medium">{firstColumn}</th>
                <th className="py-1 pr-3 text-right font-medium">Requests</th>
                <th className="py-1 pr-3 text-right font-medium">Tokens</th>
                <th className="py-1 text-right font-medium">Est. cost</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i} className="border-t border-gray-100 dark:border-slate-800">
                  <td className="py-1.5 pr-3">{labelOf(row) || "—"}</td>
                  <td className="py-1.5 pr-3 text-right">{num(row.requests)}</td>
                  <td className="py-1.5 pr-3 text-right">{num(row.tokens)}</td>
                  <td className="py-1.5 text-right">{usd(row.costUsd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function providerBars(p: QuotaProvider) {
  const b = p.budget ?? {};
  const requestTotal = b.monthlyRequestBudget ?? p.monthlyRequestBudget;
  const costTotal = b.monthlyCostBudgetUsd ?? p.monthlyCostBudgetUsd;
  const hasBudget =
    (b.requestsRemaining !== null && b.requestsRemaining !== undefined) ||
    (b.costRemainingUsd !== null && b.costRemainingUsd !== undefined);
  return { b, requestTotal, costTotal, hasBudget };
}

/** Quota — provider and hub-key budgets with what is left, plus
 * usage and estimated cost by model, agent and day. Costs are
 * estimates from the prices entered in the hub; local models are $0. */
export default function Quota({ readOnly }: { readOnly: boolean }) {
  const [quota, setQuota] = useState<QuotaState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setQuota(await gateway.quota());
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

  const maxDayRequests = Math.max(1, ...(quota?.byDay.map((d) => d.requests) ?? [0]));

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Quota</h1>
          <p className="page-sub">
            Budgets and usage for your providers and hub keys. Costs are
            estimates from the prices entered in Creator Hub; local models
            cost $0.
            {readOnly ? " Read-only mode: viewing only." : ""}
          </p>
        </div>
        <button className="btn-ghost" onClick={() => void refresh()} disabled={loading}>
          {loading ? "Checking…" : "Refresh"}
        </button>
      </div>

      {error && (
        <div className="mt-6 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          <p>Could not load quota: {error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh()}>
            Try again
          </button>
        </div>
      )}
      {loading && !quota && !error && (
        <p className="mt-6 text-sm text-gray-500">Loading quota…</p>
      )}

      {quota && (
        <>
          <h2 className="mt-6 mb-2 text-xs font-bold tracking-wide text-gray-400 uppercase">
            Provider budgets
          </h2>
          {quota.providers.length === 0 ? (
            <div className="card text-sm text-gray-500">
              No providers yet. Add one on the Creator Hub page.
            </div>
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              {quota.providers.map((p, i) => {
                const { b, requestTotal, costTotal, hasBudget } = providerBars(p);
                return (
                  <div key={p.id ?? i} className="card">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{p.name}</span>
                      {p.type && <span className="text-xs text-gray-500">{p.type}</span>}
                      {p.enabled === false && <span className="pill warn">disabled</span>}
                      {b.exceeded && <span className="pill bad">budget reached</span>}
                    </div>
                    {hasBudget ? (
                      <div className="mt-3 space-y-3">
                        <BudgetBar
                          label="Requests this month"
                          remaining={b.requestsRemaining}
                          total={requestTotal}
                          format={(v) => v.toLocaleString()}
                          exceeded={b.exceeded}
                        />
                        <BudgetBar
                          label="Estimated cost budget"
                          remaining={b.costRemainingUsd}
                          total={costTotal}
                          format={(v) => `$${v.toFixed(2)}`}
                          exceeded={b.exceeded}
                        />
                      </div>
                    ) : (
                      <p className="mt-2 text-sm text-gray-500">
                        No monthly budget set for this provider.
                      </p>
                    )}
                    {fmtReset(b.resetAt) && (
                      <p className="mt-2 text-xs text-gray-500">{fmtReset(b.resetAt)}</p>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          <h2 className="mt-6 mb-2 text-xs font-bold tracking-wide text-gray-400 uppercase">
            Hub key budgets
          </h2>
          {quota.hubKeys.length === 0 ? (
            <div className="card text-sm text-gray-500">
              No hub keys yet. Employee and agent keys are created in the
              Creator Hub dashboard.
            </div>
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              {quota.hubKeys.map((k, i) => (
                <div key={k.id ?? i} className="card">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{k.name}</span>
                    {k.role && <span className="text-xs text-gray-500">{k.role}</span>}
                    {k.enabled === false && <span className="pill warn">disabled</span>}
                  </div>
                  {k.monthlyRequestBudget && k.monthlyRequestBudget > 0 ? (
                    <div className="mt-3">
                      <BudgetBar
                        label="Requests this month"
                        remaining={
                          k.requestsRemaining ??
                          Math.max(0, k.monthlyRequestBudget - (k.requestsUsed ?? 0))
                        }
                        total={k.monthlyRequestBudget}
                        format={(v) => v.toLocaleString()}
                        exceeded={(k.requestsRemaining ?? 1) <= 0}
                      />
                      <p className="mt-1 text-xs text-gray-500">
                        {num(k.requestsUsed)} used
                      </p>
                    </div>
                  ) : (
                    <p className="mt-2 text-sm text-gray-500">
                      No monthly request budget
                      {k.requestsUsed !== null && k.requestsUsed !== undefined
                        ? ` · ${num(k.requestsUsed)} requests used`
                        : ""}
                      .
                    </p>
                  )}
                  {fmtReset(k.resetAt) && (
                    <p className="mt-2 text-xs text-gray-500">{fmtReset(k.resetAt)}</p>
                  )}
                </div>
              ))}
            </div>
          )}

          <UsageTable
            title="Usage by model"
            firstColumn="Model"
            rows={quota.byModel}
            labelOf={(r) => r.model ?? ""}
          />
          <UsageTable
            title="Usage by agent / hub key"
            firstColumn="Agent / key"
            rows={quota.byAgent}
            labelOf={(r) => r.hubKeyName ?? r.model ?? ""}
          />

          <div className="card mt-4">
            <h2 className="section-title">Usage by day</h2>
            {quota.byDay.length === 0 ? (
              <p className="text-sm text-gray-500">No usage recorded yet.</p>
            ) : (
              <>
                <div className="flex h-28 items-end gap-1" aria-hidden="true">
                  {quota.byDay.map((d) => (
                    <div
                      key={d.day}
                      className="min-w-2 flex-1 rounded-t"
                      style={{
                        height: `${Math.max(3, (d.requests / maxDayRequests) * 100)}%`,
                        background: "var(--accent)",
                      }}
                      title={`${d.day}: ${d.requests} requests, ${d.tokens.toLocaleString()} tokens, ${usd(d.costUsd)}`}
                    />
                  ))}
                </div>
                <div className="mt-1 flex justify-between text-xs text-gray-500">
                  <span>{quota.byDay[0]?.day}</span>
                  <span>requests per day</span>
                  <span>{quota.byDay[quota.byDay.length - 1]?.day}</span>
                </div>
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="text-xs text-gray-500">
                        <th className="py-1 pr-3 font-medium">Day</th>
                        <th className="py-1 pr-3 text-right font-medium">Requests</th>
                        <th className="py-1 pr-3 text-right font-medium">Tokens</th>
                        <th className="py-1 text-right font-medium">Est. cost</th>
                      </tr>
                    </thead>
                    <tbody>
                      {[...quota.byDay].reverse().map((d) => (
                        <tr key={d.day} className="border-t border-gray-100 dark:border-slate-800">
                          <td className="py-1.5 pr-3">{d.day}</td>
                          <td className="py-1.5 pr-3 text-right">{num(d.requests)}</td>
                          <td className="py-1.5 pr-3 text-right">{num(d.tokens)}</td>
                          <td className="py-1.5 text-right">{usd(d.costUsd)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}
