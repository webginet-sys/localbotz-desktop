import type {
  HubLive,
  HubLiveProvider,
  HubLiveUsageRow,
} from "../lib/hub";

/** Shared defensive formatters for live rows (also used by the
 * Agents dashboard, which receives the same polled snapshot). */
export function fmtNum(v: unknown): string {
  return typeof v === "number" && Number.isFinite(v)
    ? v.toLocaleString()
    : "—";
}

export function fmtTime(v: unknown): string {
  if (typeof v === "number" && v > 0) {
    // Seconds vs milliseconds epoch.
    return new Date(v < 1e12 ? v * 1000 : v).toLocaleTimeString();
  }
  if (typeof v === "string" && v) {
    const d = new Date(v);
    return Number.isNaN(d.getTime()) ? v : d.toLocaleTimeString();
  }
  return "";
}

export function usageLabel(r: HubLiveUsageRow): string {
  const who = r.hubKeyName || r.keyName || r.agent || "hub";
  const what = r.alias || r.model || "request";
  const via = r.providerName || r.provider;
  return `${who} → ${what}${via ? ` via ${via}` : ""}`;
}

export function usageMeta(r: HubLiveUsageRow): string {
  const bits: string[] = [];
  const t = fmtTime(r.ts ?? r.timestamp ?? r.createdAt ?? r.time);
  if (t) bits.push(t);
  const tokens = r.totalTokens ?? r.tokens;
  if (typeof tokens === "number") bits.push(`${fmtNum(tokens)} tokens`);
  if (typeof r.latencyMs === "number") bits.push(`${fmtNum(Math.round(r.latencyMs))} ms`);
  if (typeof r.estimatedCostUsd === "number" && r.estimatedCostUsd > 0)
    bits.push(`$${r.estimatedCostUsd.toFixed(4)}`);
  if (r.failover) bits.push("failover");
  if (r.error) bits.push(String(r.error));
  else if (r.status !== undefined) bits.push(`status ${r.status}`);
  return bits.join(" · ");
}

export function usageFailed(r: HubLiveUsageRow): boolean {
  if (r.error) return true;
  if (r.ok === false) return true;
  if (typeof r.status === "number") return r.status >= 400;
  if (typeof r.status === "string")
    return /error|fail/i.test(r.status);
  return false;
}

function healthDot(p: HubLiveProvider): { colour: string; label: string } {
  if (!p.enabled) return { colour: "#9ca3af", label: "disabled" };
  const s = (p.health?.status ?? "").toLowerCase();
  if (p.health?.cooldownUntil || /cool|degrad|warn|limit/.test(s))
    return { colour: "#f59e0b", label: p.health?.cooldownUntil ? "cooling down" : s };
  if (/error|down|fail|unreachable/.test(s))
    return { colour: "#ef4444", label: s };
  return { colour: "#10b981", label: s || "ready" };
}

function providerRequests(p: HubLiveProvider, live: HubLive): number | null {
  if (typeof p.month?.requests === "number") return p.month.requests;
  if (typeof p.requestsThisMonth === "number") return p.requestsThisMonth;
  if (typeof p.requests === "number") return p.requests;
  const per = live.totals.perProvider?.[p.id]?.requests;
  return typeof per === "number" ? per : null;
}

/** Normalise aliases (record or array form) into display rows,
 * known cheap/fast/quality aliases first. */
function aliasRows(live: HubLive) {
  const known = ["hub-cheap", "hub-fast", "hub-quality", "cheap", "fast", "quality"];
  const entries: { alias: string; routes: { providerId: string; model: string }[] }[] =
    Array.isArray(live.aliases)
      ? live.aliases.map((a) => ({
          alias: a.alias ?? a.id ?? "alias",
          routes: Array.isArray(a.routes) ? a.routes : [],
        }))
      : Object.entries(live.aliases).map(([alias, routes]) => ({
          alias,
          routes: Array.isArray(routes) ? routes : [],
        }));
  for (const k of ["hub-cheap", "hub-fast", "hub-quality"]) {
    if (!entries.some((e) => e.alias === k)) entries.push({ alias: k, routes: [] });
  }
  return entries.sort((a, b) => {
    const ia = known.indexOf(a.alias);
    const ib = known.indexOf(b.alias);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.alias.localeCompare(b.alias);
  });
}

function Connector() {
  return (
    <div className="hidden items-center lg:flex" aria-hidden="true">
      <svg width="44" height="24" viewBox="0 0 44 24" className="shrink-0">
        <line x1="0" y1="12" x2="34" y2="12" stroke="var(--accent)" strokeWidth="2" strokeDasharray="4 3" />
        <polygon points="34,6 44,12 34,18" fill="var(--accent)" />
      </svg>
    </div>
  );
}

/** Live Map — Providers → Creator Hub (aliases) → Agents/Employees,
 * fed by the Hub page's 5-second poll of GET /api/admin/live. */
export default function LiveMap({
  live,
  loading,
  error,
  paused,
  lastUpdated,
  onTogglePause,
  onRefresh,
}: {
  live: HubLive | null;
  loading: boolean;
  error: string;
  paused: boolean;
  lastUpdated: Date | null;
  onTogglePause: () => void;
  onRefresh: () => void;
}) {
  const providerName = (id: string) =>
    live?.providers.find((p) => p.id === id)?.name ?? id;

  return (
    <section className="card mt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="section-title !mb-0">Live Map</h2>
          <p className="text-xs text-gray-500">
            Providers feed Creator Hub aliases; agents and employees spend
            through their own keys.
            {lastUpdated &&
              ` Updated ${lastUpdated.toLocaleTimeString()}${paused ? " (paused)" : " · refreshes every 5s"}.`}
          </p>
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost !py-1 text-sm" onClick={onTogglePause}>
            {paused ? "Resume live" : "Pause"}
          </button>
          <button className="btn-ghost !py-1 text-sm" onClick={onRefresh} disabled={loading}>
            {loading ? "Refreshing…" : "Refresh now"}
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          Live data unavailable: {error}
          {live ? " Showing the last good snapshot." : ""}
        </div>
      )}
      {loading && !live && !error && (
        <p className="mt-3 text-sm text-gray-500">Loading the live map…</p>
      )}
      {!loading && !live && !error && (
        <p className="mt-3 text-sm text-gray-500">
          No live snapshot yet — start Creator Hub and refresh.
        </p>
      )}

      {live && (
        <>
          <div className="mt-4 grid gap-3 lg:grid-cols-[1fr_auto_1.15fr_auto_1fr]">
            {/* Providers */}
            <div>
              <h3 className="label">Providers</h3>
              {live.providers.length === 0 ? (
                <p className="rounded-md border border-dashed border-gray-300 px-3 py-3 text-sm text-gray-500 dark:border-slate-700">
                  No providers yet. Add a local model or an official cloud
                  API key below, then route an alias to it.
                </p>
              ) : (
                <div className="space-y-2">
                  {live.providers.map((p) => {
                    const dot = healthDot(p);
                    const req = providerRequests(p, live);
                    return (
                      <div
                        key={p.id}
                        className="rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                      >
                        <div className="flex items-center gap-2">
                          <span
                            className="h-2.5 w-2.5 shrink-0 rounded-full"
                            style={{ background: dot.colour }}
                            title={dot.label}
                          />
                          <span className="min-w-0 flex-1 truncate font-medium">{p.name}</span>
                          {req !== null && (
                            <span className="pill">{fmtNum(req)} req</span>
                          )}
                        </div>
                        <div className="mt-0.5 text-xs text-gray-500">
                          {p.type} · {dot.label}
                          {p.hasApiKey ? " · key saved" : ""}
                        </div>
                        {p.budget && (p.budget.monthlyRequestBudget > 0 || p.budget.monthlyCostBudgetUsd > 0) ? (
                          <div className={`text-xs ${p.budget.exceeded ? "font-semibold text-red-600" : "text-gray-500"}`}>
                            {p.budget.monthlyRequestBudget > 0 &&
                              `${fmtNum(p.budget.requestsRemaining)} of ${fmtNum(p.budget.monthlyRequestBudget)} requests left`}
                            {p.budget.monthlyRequestBudget > 0 && p.budget.monthlyCostBudgetUsd > 0 && " · "}
                            {p.budget.monthlyCostBudgetUsd > 0 &&
                              `$${(p.budget.costRemainingUsd ?? 0).toFixed(2)} of $${p.budget.monthlyCostBudgetUsd.toFixed(2)} left`}
                            {` · resets ${new Date(p.budget.resetAt).toLocaleDateString()}`}
                            {p.budget.exceeded ? " · budget reached, route skipped" : ""}
                          </div>
                        ) : (
                          <div className="text-xs text-gray-400">
                            {fmtNum(p.budget?.month.requests ?? req ?? 0)} requests this month · no budget cap
                          </div>
                        )}
                        {p.health?.lastError && (
                          <div className="text-xs text-red-600">{p.health.lastError}</div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <Connector />

            {/* Creator Hub centre */}
            <div
              className="rounded-lg border-2 px-3 py-3"
              style={{ borderColor: "var(--accent)", background: "var(--accent-soft)" }}
            >
              <div className="text-center">
                <div className="font-bold">Creator Hub</div>
                <div className="text-xs text-gray-500">
                  one local API · load balancing + failover
                </div>
              </div>
              <div className="mt-3 space-y-2">
                {aliasRows(live).map(({ alias, routes }) => (
                  <div
                    key={alias}
                    className="rounded-md border border-gray-200 bg-[var(--surface)] px-3 py-2 dark:border-slate-700"
                  >
                    <code className="text-sm font-semibold">{alias}</code>
                    {routes.length === 0 ? (
                      <div className="text-xs text-amber-700 dark:text-amber-300">
                        No route yet
                      </div>
                    ) : (
                      <div className="text-xs text-gray-500">
                        {routes
                          .map((r) => `${providerName(r.providerId)} · ${r.model}`)
                          .join("  →  ")}
                      </div>
                    )}
                  </div>
                ))}
              </div>
              <div className="mt-3 grid grid-cols-3 gap-2 text-center text-xs">
                <div>
                  <div className="text-base font-semibold">
                    {fmtNum(live.totals.requestsToday ?? live.totals.requestsThisMonth)}
                  </div>
                  requests
                </div>
                <div>
                  <div className="text-base font-semibold">{fmtNum(live.totals.tokensThisMonth)}</div>
                  tokens / mo
                </div>
                <div>
                  <div className="text-base font-semibold">
                    {typeof live.totals.estimatedCostThisMonthUsd === "number"
                      ? `$${live.totals.estimatedCostThisMonthUsd.toFixed(2)}`
                      : "—"}
                  </div>
                  est. cost / mo
                </div>
              </div>
            </div>

            <Connector />

            {/* Agents / employees */}
            <div>
              <h3 className="label">Agents &amp; employees</h3>
              {live.hubKeys.length === 0 ? (
                <p className="rounded-md border border-dashed border-gray-300 px-3 py-3 text-sm text-gray-500 dark:border-slate-700">
                  No agent or employee keys yet. Create one in the full
                  dashboard (Team plan) or connect a coding tool on the
                  Connections page.
                </p>
              ) : (
                <div className="space-y-2">
                  {live.hubKeys.map((k) => (
                    <div
                      key={k.id}
                      className="rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                    >
                      <div className="flex items-center gap-2">
                        <span
                          className="h-2.5 w-2.5 shrink-0 rounded-full"
                          style={{ background: k.enabled ? "#10b981" : "#9ca3af" }}
                          title={k.enabled ? "enabled" : "disabled"}
                        />
                        <span className="min-w-0 flex-1 truncate font-medium">{k.name}</span>
                        <span className="pill">
                          {fmtNum(k.month?.requests ?? k.requestsThisMonth)} req
                        </span>
                      </div>
                      <div className="mt-0.5 text-xs text-gray-500">
                        {k.role}
                        {k.prefix ? ` · ${k.prefix}…` : ""}
                        {k.enabled ? "" : " · disabled"}
                      </div>
                      {k.allowedAliases?.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {k.allowedAliases.map((a) => (
                            <span key={a} className="pill">{a}</span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Recent feed + alerts */}
          <div className="mt-4 grid gap-3 lg:grid-cols-2">
            <div>
              <h3 className="label">Recent requests</h3>
              {live.recent.length === 0 ? (
                <p className="text-sm text-gray-500">
                  Nothing yet — requests through the hub will appear here.
                </p>
              ) : (
                <ul className="space-y-1 text-sm">
                  {live.recent.slice(0, 10).map((r, i) => (
                    <li
                      key={i}
                      className="flex items-start gap-2 rounded-md border border-gray-100 px-2 py-1.5 dark:border-slate-800"
                    >
                      <span
                        className="mt-1.5 h-2 w-2 shrink-0 rounded-full"
                        style={{ background: usageFailed(r) ? "#ef4444" : "#10b981" }}
                      />
                      <span className="min-w-0">
                        <span className="block truncate">{usageLabel(r)}</span>
                        <span className="block text-xs text-gray-500">{usageMeta(r)}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <h3 className="label">Alerts</h3>
              {live.alerts.length === 0 ? (
                <p className="text-sm text-gray-500">
                  ✓ No alerts — providers, budgets and queues look healthy.
                </p>
              ) : (
                <div className="space-y-2">
                  {live.alerts.map((a, i) => (
                    <div
                      key={i}
                      className={`rounded-md px-3 py-2 text-sm ${
                        /crit|error|high/i.test(a.severity)
                          ? "bg-red-50 text-red-900 dark:bg-red-950 dark:text-red-100"
                          : "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-100"
                      }`}
                    >
                      <span className="font-semibold">
                        {a.severity ? `${a.severity}: ` : ""}
                        {a.title}
                      </span>
                      {a.detail && <div>{a.detail}</div>}
                      {a.fix && <div className="text-xs opacity-80">Fix: {a.fix}</div>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
