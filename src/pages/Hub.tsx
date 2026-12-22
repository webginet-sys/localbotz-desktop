import { useCallback, useEffect, useState } from "react";
import {
  HUB_ALIASES,
  HUB_PLAN_LIMITS,
  getHubInfo,
  hub,
  type HubLive,
  type HubProvider,
  type HubStatus,
  type HubUsage,
} from "../lib/hub";
import type { LicenseState } from "../lib/types";
import LiveMap from "../components/LiveMap";
import AgentDashboard from "../components/AgentDashboard";
import MachineCard from "../components/MachineCard";
import UsageAnalytics from "../components/UsageAnalytics";
import { getSidecarInfo } from "../lib/sidecar";

/** Hub page — Creator Hub inside LocalBotz: providers, model aliases
 * (load balancing + failover), employee keys, usage and cost.
 * Native summary here; the full dashboard (provider keys, routes,
 * employee keys, jobs, doctor) opens from the button below. */
export default function Hub({
  license,
  readOnly,
  onOpenSessions,
  onOpenSettings,
}: {
  license: LicenseState;
  readOnly: boolean;
  onOpenSessions: () => void;
  onOpenSettings: (page: string) => void;
}) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<HubStatus | null>(null);
  const [providers, setProviders] = useState<HubProvider[]>([]);
  const [aliases, setAliases] = useState<Record<string, { providerId: string; model: string }[]>>({});
  const [usage, setUsage] = useState<HubUsage | null>(null);
  const [hubUrl, setHubUrl] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  // Live snapshot: one 5s poll feeds both the Live Map and the
  // Agents dashboard. Pausable; a failed poll keeps the last good
  // snapshot and only updates the error line.
  const [live, setLive] = useState<HubLive | null>(null);
  const [liveLoading, setLiveLoading] = useState(true);
  const [liveError, setLiveError] = useState("");
  const [livePaused, setLivePaused] = useState(false);
  const [liveUpdated, setLiveUpdated] = useState<Date | null>(null);

  const refreshLive = useCallback(async () => {
    try {
      const data = await hub.live();
      setLive(data);
      setLiveError("");
      setLiveUpdated(new Date());
    } catch (e) {
      setLiveError((e as Error).message);
    } finally {
      setLiveLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshLive();
    if (livePaused) return;
    const timer = setInterval(() => void refreshLive(), 5000);
    return () => clearInterval(timer);
  }, [refreshLive, livePaused]);

  const plan = license.claims?.plan ?? "free";
  const limits = HUB_PLAN_LIMITS[plan];

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const info = await getHubInfo();
      setHubUrl(info.url);
      const [st, prov, al, us] = await Promise.all([
        hub.status(),
        hub.providers().catch(() => ({ providers: [] as HubProvider[] })),
        hub.aliases().catch(() => ({ aliases: {} })),
        hub.usage().catch(() => null),
      ]);
      setStatus(st);
      setProviders(prov.providers);
      setAliases(al.aliases);
      setUsage(us);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    // LocalBotz Engine is the built-in provider: register it (and
    // refresh its per-launch token) so hub-cheap can route to it.
    getSidecarInfo()
      .then((info) => hub.ensureEngineProvider(info.token))
      .then(() => refresh())
      .catch(() => null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const providerName = (id: string) =>
    providers.find((p) => p.id === id)?.name ?? "removed provider";

  const addMagnitude = async () => {
    setBusy("magnitude");
    setNotice("");
    try {
      await hub.addMagnitude();
      setNotice(
        "Magnitude added. Open the full dashboard → Load Balancer and route hub-cheap to your Magnitude model.",
      );
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const test = async (p: HubProvider) => {
    setBusy(p.id);
    setNotice("");
    try {
      const r = await hub.testProvider(p.id);
      setNotice(
        r.ok
          ? `${p.name} answered OK.`
          : `${p.name} did not answer (${r.error || `HTTP ${r.status}`}). Is it running / is the key right?`,
      );
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const stat = (label: string, value: string, hint: string) => (
    <div className="card">
      <div className="text-xs uppercase tracking-wide text-gray-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold">{value}</div>
      <div className="text-xs text-gray-500">{hint}</div>
    </div>
  );

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Creator Hub</h1>
          <p className="page-sub">
            All your AI providers behind one local API — load balancing,
            automatic failover, employee keys, budgets and cost tracking.
            Official provider APIs only; keys stay encrypted on this PC.
          </p>
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost" onClick={() => void refresh()} disabled={loading}>
            {loading ? "Checking…" : "Refresh"}
          </button>
          <button
            className="btn-primary"
            disabled={!hubUrl}
            onClick={() => window.open(hubUrl, "_blank", "noopener")}
          >
            Open full dashboard
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-6 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          <p className="font-medium">Creator Hub is not reachable.</p>
          <p className="mt-1">{error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh()}>
            Try again
          </button>
        </div>
      )}

      {loading && !status && !error && (
        <p className="mt-6 text-sm text-gray-500">Checking the hub…</p>
      )}

      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {status && (
        <>
          <div className="mt-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
            {stat(
              "Plan",
              plan.charAt(0).toUpperCase() + plan.slice(1),
              `${status.license.seatsUsed}/${limits.seats} hub keys used`,
            )}
            {stat(
              "Providers",
              `${usage?.totals.activeProviders ?? providers.filter((p) => p.enabled).length} active`,
              `${providers.length} configured`,
            )}
            {stat(
              "Requests this month",
              String(usage?.totals.requestsThisMonth ?? 0),
              `${usage?.totals.failoversThisMonth ?? 0} automatic failovers`,
            )}
            {stat(
              "Est. cost this month",
              `$${(usage?.totals.estimatedCostThisMonthUsd ?? 0).toFixed(2)}`,
              "from your entered prices; local models are $0",
            )}
          </div>

          <LiveMap
            live={live}
            loading={liveLoading}
            error={liveError}
            paused={livePaused}
            lastUpdated={liveUpdated}
            onTogglePause={() => setLivePaused((v) => !v)}
            onRefresh={() => void refreshLive()}
          />

          <AgentDashboard live={live} loading={liveLoading} error={liveError} />

          <div className="card mt-4">
            <h2 className="section-title">Model aliases — pick these in Sessions</h2>
            <div className="space-y-2">
              {HUB_ALIASES.map((a) => {
                const routes = aliases[a.id] ?? [];
                return (
                  <div
                    key={a.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                  >
                    <div>
                      <span className="font-medium">{a.label}</span>{" "}
                      <code className="text-xs text-gray-500">{a.id}</code>
                      <div className="text-xs text-gray-500">{a.hint}</div>
                    </div>
                    <div className="text-sm">
                      {routes.length === 0 ? (
                        <span className="text-amber-700 dark:text-amber-300">
                          No route yet — add one in the dashboard
                        </span>
                      ) : (
                        routes
                          .map((r) => `${providerName(r.providerId)} · ${r.model}`)
                          .join("  →  ")
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
            <p className="mt-2 text-xs text-gray-500">
              Two routes on one alias = automatic failover when a provider
              hits its limit or goes down.
            </p>
            <button className="btn-ghost mt-3" onClick={onOpenSessions} disabled={readOnly}>
              Chat with a hub alias →
            </button>
          </div>

          <div className="card mt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="section-title">Providers</h2>
              {!providers.some((p) => p.type === "magnitude") && (
                <button
                  className="btn-ghost"
                  onClick={() => void addMagnitude()}
                  disabled={busy === "magnitude" || readOnly}
                >
                  {busy === "magnitude" ? "Adding…" : "Add Magnitude (free local)"}
                </button>
              )}
            </div>
            {providers.length === 0 ? (
              <div className="text-sm text-gray-500">
                <p>
                  No providers yet. Start free: add <strong>Magnitude</strong>{" "}
                  or <strong>Ollama</strong> for local models at $0, or open
                  the full dashboard to add an official cloud API key
                  (Gemini has a free tier; Claude, OpenAI and OpenRouter
                  work too).
                </p>
                {!limits.cloudProviders && (
                  <p className="mt-2">
                    Your Free plan includes local providers. Cloud providers
                    unlock with Pro; employee keys with Team.
                  </p>
                )}
              </div>
            ) : (
              <div className="space-y-2">
                {providers.map((p) => (
                  <div
                    key={p.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                  >
                    <div>
                      <span className="font-medium">{p.name}</span>{" "}
                      <span className="text-xs text-gray-500">
                        {p.type} · {p.enabled ? "enabled" : "disabled"} ·{" "}
                        {p.health?.status ?? "unknown"}
                        {p.health?.cooldownUntil ? " · cooling down" : ""}
                      </span>
                      {p.health?.lastError && (
                        <div className="text-xs text-red-600">{p.health.lastError}</div>
                      )}
                    </div>
                    <button
                      className="btn-ghost !py-1 text-sm"
                      onClick={() => void test(p)}
                      disabled={busy === p.id}
                    >
                      {busy === p.id ? "Testing…" : "Test"}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          <MachineCard hubProviders={providers} readOnly={readOnly} />

          <UsageAnalytics />

          <div className="card mt-4">
            <h2 className="section-title">What your plan includes</h2>
            <ul className="space-y-1 text-sm">
              <li>✓ Local providers (Magnitude, Ollama) — free, private, $0 tokens</li>
              <li>{limits.cloudProviders ? "✓" : "🔒"} Cloud providers (Gemini, Claude, OpenAI, OpenRouter) — Pro &amp; Team</li>
              <li>{limits.mcp ? "✓" : "🔒"} MCP server for coding agents — Pro &amp; Team</li>
              <li>{limits.employeeKeys ? "✓" : "🔒"} Employee/agent hub keys with budgets — Team</li>
              <li>{limits.videoKit ? "✓" : "🔒"} Video Kit — Team</li>
            </ul>
            <p className="mt-2 text-xs text-gray-500">
              Employee keys, routes, jobs and the Hub Doctor live in the full
              dashboard. Keys you add there are encrypted on this PC and never
              shown back.
            </p>
            <button className="btn-ghost mt-3" onClick={() => onOpenSettings("models")}>
              Settings → Models
            </button>
          </div>
        </>
      )}
    </div>
  );
}
