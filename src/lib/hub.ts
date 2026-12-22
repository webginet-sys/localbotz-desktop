/**
 * Client for the Creator Hub sidecar (merged provider engine).
 *
 * In the Tauri app the Rust shell spawns the hub (Node) next to the
 * Python sidecar and hands the frontend its URL + per-launch local
 * token via `get_hub_info`. In a browser (vite dev / preview) start
 * the hub by hand (`npm run hub`) and set:
 *   VITE_HUB_URL   (default http://127.0.0.1:18722)
 *   VITE_HUB_TOKEN (same value as CREATOR_HUB_LOCAL_TOKEN for the hub)
 *
 * The local token is admin for the hub on this machine only; it never
 * leaves the PC. Provider API keys live encrypted inside the hub and
 * are never returned by its API.
 */
import type { Plan } from "./types";

export interface HubInfo {
  url: string;
  token: string;
  available: boolean;
}

export interface HubPlanLimits {
  seats: number;
  cloudProviders: boolean;
  mcp: boolean;
  employeeKeys: boolean;
  videoKit: boolean;
}

/** LocalBotz plan -> hub limits. Mirrors PLAN_LIMITS in hub/server.js;
 * the hub enforces these, the UI only explains them. */
export const HUB_PLAN_LIMITS: Record<Plan, HubPlanLimits> = {
  free: { seats: 2, cloudProviders: false, mcp: false, employeeKeys: false, videoKit: false },
  pro: { seats: 10, cloudProviders: true, mcp: true, employeeKeys: false, videoKit: false },
  team: { seats: 50, cloudProviders: true, mcp: true, employeeKeys: true, videoKit: true },
};

export const HUB_ALIASES = [
  { id: "hub-cheap", label: "Hub Cheap", hint: "local / free models first" },
  { id: "hub-fast", label: "Hub Fast", hint: "quick cloud models" },
  { id: "hub-quality", label: "Hub Quality", hint: "best cloud models" },
] as const;

export interface HubProvider {
  id: string;
  name: string;
  type: string;
  baseUrl: string;
  hasApiKey: boolean;
  enabled: boolean;
  health: { status: string; lastError: string | null; cooldownUntil: string | null };
}

export interface HubUsage {
  totals: {
    requestsThisMonth: number;
    requestsToday: number;
    tokensThisMonth: number;
    errorsThisMonth: number;
    failoversThisMonth: number;
    activeProviders: number;
    totalProviders: number;
    activeHubKeys: number;
    totalHubKeys: number;
    estimatedCostThisMonthUsd: number;
  };
  perProvider: Record<string, { requests: number; tokens: number; errors: number; failovers: number; estimatedCostUsd: number }>;
}

export interface HubUsageAnalytics {
  range: "today" | "all";
  model: string | null;
  models: string[];
  totals: {
    requests: number;
    errors: number;
    failovers: number;
    inputTokens: number;
    outputTokens: number;
    cachedTokens: number;
    totalTokens: number;
    estimatedRows: number;
    estimatedCostUsd: number;
    avgGenerationSpeedTokPerSec: number | null;
    avgTtftMs: number | null;
    avgLatencyMs: number | null;
  };
  daily: { date: string; tokens: number; requests: number }[];
  tokensPastYear: number;
  streakDays: number;
}

export interface HubStatus {
  setupRequired: boolean;
  providers: number;
  hubKeys: number;
  aliases: string[];
  merged: boolean;
  license: {
    status: string;
    tier: string;
    plan: Plan | null;
    apiAllowed: boolean;
    seats: number;
    seatsUsed: number;
    cloudProviders?: boolean;
    mcp?: boolean;
    employeeKeys?: boolean;
  };
}

let cached: HubInfo | null = null;

declare global {
  interface Window {
    __TAURI__?: { core?: { invoke?: (cmd: string) => Promise<unknown> } };
  }
}

export async function getHubInfo(): Promise<HubInfo> {
  if (cached) return cached;
  const invoke = window.__TAURI__?.core?.invoke;
  if (invoke) {
    try {
      cached = (await invoke("get_hub_info")) as HubInfo;
      return cached;
    } catch {
      /* fall through to dev defaults */
    }
  }
  cached = {
    url: (import.meta.env.VITE_HUB_URL as string | undefined) || "http://127.0.0.1:18722",
    token: (import.meta.env.VITE_HUB_TOKEN as string | undefined) || "",
    available: true,
  };
  return cached;
}

async function hubRequest<T>(method: string, path: string, body?: unknown): Promise<T> {
  const info = await getHubInfo();
  let res: Response;
  try {
    res = await fetch(info.url + path, {
      method,
      headers: {
        "Content-Type": "application/json",
        ...(info.token ? { Authorization: `Bearer ${info.token}` } : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error(
      "Creator Hub is not running. In the desktop app it starts automatically; in dev run `npm run hub`.",
    );
  }
  const data = (await res.json().catch(() => ({}))) as { error?: { message?: string } };
  if (!res.ok) {
    throw new Error(data.error?.message || `Creator Hub answered HTTP ${res.status}`);
  }
  return data as T;
}

export const hub = {
  status: () => hubRequest<HubStatus>("GET", "/api/admin/status"),
  providers: () =>
    hubRequest<{ providers: HubProvider[] }>("GET", "/api/admin/providers"),
  aliases: () =>
    hubRequest<{ aliases: Record<string, { providerId: string; model: string }[]> }>(
      "GET",
      "/api/admin/aliases",
    ),
  usage: () => hubRequest<HubUsage>("GET", "/api/admin/usage"),
  usageAnalytics: (range: "today" | "all", model: string | null) =>
    hubRequest<HubUsageAnalytics>(
      "GET",
      `/api/admin/usage/analytics?range=${range}` +
        (model ? `&model=${encodeURIComponent(model)}` : ""),
    ),
  health: () =>
    hubRequest<{ ok: boolean; version: string; merged: boolean; plan: string | null }>(
      "GET",
      "/healthz",
    ),
  /** Tell the hub which LocalBotz plan is active (merged licensing). */
  pushPlan: (plan: Plan) =>
    hubRequest<{ ok: boolean }>("POST", "/api/admin/plan", { plan }).catch(() => null),
  /** Register/refresh LocalBotz Engine as a hub provider. The
   * engine endpoint lives on the Python sidecar and uses its
   * per-launch token, so refresh the stored key every app launch. */
  ensureEngineProvider: async (sidecarToken: string) => {
    const { providers } = await hub.providers();
    const existing = providers.find((p) => p.type === "localbotz-engine");
    if (existing) {
      await hubRequest("PATCH", `/api/admin/providers/${existing.id}`, {
        apiKey: sidecarToken,
        enabled: true,
      }).catch(() => null);
      return existing;
    }
    const created = await hubRequest<{ provider: HubProvider }>(
      "POST",
      "/api/admin/providers",
      {
        name: "LocalBotz Engine",
        type: "localbotz-engine",
        baseUrl: "http://127.0.0.1:18721/engine/v1",
        apiKey: sidecarToken,
      },
    );
    return created.provider;
  },
  addMagnitude: () =>
    hubRequest<{ provider: HubProvider }>("POST", "/api/admin/providers", {
      name: "Magnitude (local)",
      type: "magnitude",
      baseUrl: "http://127.0.0.1:10100/inference/v1",
    }),
  setSettings: (patch: { unloadIdleMinutes?: number; memoryLimitGb?: number }) =>
    hubRequest<{ settings: Record<string, unknown> }>("PUT", "/api/admin/settings", patch),
  /** Route an alias to a provider/model (keeps other aliases). */
  setAliasRoute: async (alias: string, providerId: string, model: string) => {
    const current = await hub.aliases();
    const aliases = { ...current.aliases, [alias]: [{ providerId, model }] };
    return hubRequest<{ aliases: typeof aliases }>("PUT", "/api/admin/aliases", { aliases });
  },
  /** Dedicated agent key for a connected coding tool (role coder).
   * Plaintext is returned once by the hub and written straight into
   * that tool's config by the sidecar; never displayed or stored. */
  createAgentKey: (toolName: string, alias: string, monthlyBudget: number) =>
    hubRequest<{ key: string }>("POST", "/api/admin/hub-keys", {
      name: `${toolName} (Connections)`,
      role: "coder",
      allowedAliases: [alias],
      monthlyRequestBudget: monthlyBudget,
    }),
  testProvider: (id: string) =>
    hubRequest<{ ok: boolean; status?: number; error?: string }>(
      "POST",
      `/api/admin/providers/${id}/test`,
    ),
};
