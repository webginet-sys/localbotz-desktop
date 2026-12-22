/**
 * Phase 2C gateway clients: privacy masking, routing groups,
 * profiles, provider presets, quota (Creator Hub admin API) and
 * per-agent model choice + plugins (Python sidecar).
 *
 * Hub admin requests reuse the same pattern as src/lib/hub.ts
 * (its `hubRequest` helper is not exported): the per-launch local
 * token from getHubInfo() as a Bearer token, JSON in/out, and the
 * hub's { error: { message } } shape turned into an Error.
 * Sidecar calls go through request() from src/lib/sidecar.ts.
 *
 * Boundary: official provider API keys and local models only.
 * Nothing here reads consumer sign-in files or pools subscriptions.
 */
import { getHubInfo, type HubProvider } from "./hub";
import { request } from "./sidecar";

async function hubAdmin<T>(method: string, path: string, body?: unknown): Promise<T> {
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
  const data = (await res.json().catch(() => ({}))) as {
    error?: { message?: string } | string;
  };
  if (!res.ok) {
    const msg =
      typeof data.error === "string" ? data.error : data.error?.message;
    throw new Error(msg || `Creator Hub answered HTTP ${res.status}`);
  }
  return data as T;
}

const enc = encodeURIComponent;

// ------------------------------------------------------------------
// Privacy masking
// ------------------------------------------------------------------

export type MaskingKind =
  | "api_key"
  | "email"
  | "card"
  | "iban"
  | "private_key"
  | "custom";

export type MaskingMode = "mask" | "warn" | "block";

export const MASKING_KINDS: { id: MaskingKind; label: string; hint: string }[] = [
  { id: "api_key", label: "API keys", hint: "Keys and tokens that look like provider secrets" },
  { id: "email", label: "Email addresses", hint: "Anything that looks like an email address" },
  { id: "card", label: "Card numbers", hint: "Payment card numbers" },
  { id: "iban", label: "IBANs", hint: "Bank account IBANs" },
  { id: "private_key", label: "Private keys", hint: "PEM private-key blocks" },
  { id: "custom", label: "Custom words & patterns", hint: "Your own words and patterns below" },
];

export interface MaskingCustomPattern {
  name: string;
  pattern: string;
}

export interface MaskingSettings {
  enabled: boolean;
  modes: Record<MaskingKind, MaskingMode>;
  /** One word/phrase per entry. A newline-joined string from an
   * older hub is normalised to an array by normaliseMasking(). */
  customWords: string[];
  customPatterns: MaskingCustomPattern[];
  neverMask: string[];
}

export interface MaskingLogEntry {
  ts: string | number;
  kind: string;
  length: number;
  /** First few characters only — the full value is never logged. */
  firstChars: string;
  action: string;
  alias?: string | null;
  hubKeyName?: string | null;
}

export interface MaskingState {
  settings: MaskingSettings;
  log: MaskingLogEntry[];
}

export interface MaskingTestResult {
  masked: string;
  found: { kind: string; placeholder: string; length: number; firstChars: string }[];
  restored: string;
}

export const DEFAULT_MASKING_SETTINGS: MaskingSettings = {
  enabled: false,
  modes: {
    api_key: "mask",
    email: "mask",
    card: "mask",
    iban: "mask",
    private_key: "mask",
    custom: "mask",
  },
  customWords: [],
  customPatterns: [],
  neverMask: [],
};

function toStringList(v: unknown): string[] {
  if (Array.isArray(v)) return v.map(String).filter((s) => s.trim() !== "");
  if (typeof v === "string")
    return v.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  return [];
}

/** Fill defaults so the settings page never crashes on a partial
 * payload from the hub. */
export function normaliseMasking(raw: (Partial<MaskingState> & { masking?: Partial<MaskingSettings> }) | null | undefined): MaskingState {
  const s = (raw?.settings ?? raw?.masking ?? {}) as Partial<MaskingSettings>;
  const modes = { ...DEFAULT_MASKING_SETTINGS.modes };
  for (const k of Object.keys(modes) as MaskingKind[]) {
    const m = s.modes?.[k];
    if (m === "mask" || m === "warn" || m === "block") modes[k] = m;
  }
  return {
    settings: {
      enabled: Boolean(s.enabled),
      modes,
      customWords: toStringList(s.customWords),
      customPatterns: Array.isArray(s.customPatterns)
        ? s.customPatterns
            .filter((p) => p && typeof p === "object")
            .map((p) => ({ name: String(p.name ?? ""), pattern: String(p.pattern ?? "") }))
        : [],
      neverMask: toStringList(s.neverMask),
    },
    log: Array.isArray(raw?.log) ? raw.log : [],
  };
}

// ------------------------------------------------------------------
// Routing groups & profiles
// ------------------------------------------------------------------

export interface RoutingGroupMember {
  providerId: string;
  model: string;
}

export interface RoutingGroup {
  id: string;
  name: string;
  strategy: string;
  members: RoutingGroupMember[];
}

/** Strategies offered in the UI. The hub may accept more; an unknown
 * strategy on an existing group is preserved when editing. */
/** Matches ROUTING_STRATEGIES in hub/src/gateway.js. Every strategy
 * still fails over to the next member when one errors or is limited. */
export const ROUTING_STRATEGIES: { id: string; label: string; hint: string }[] = [
  { id: "smart", label: "Smart", hint: "Healthy members first, then fewest recent errors and quickest replies" },
  { id: "round-robin", label: "Round robin", hint: "Take turns across members" },
  { id: "cheapest", label: "Cheapest first", hint: "Lowest estimated cost first" },
  { id: "fastest", label: "Fastest first", hint: "Quickest recent responses first" },
];

export interface RoutingGroupsState {
  groups: RoutingGroup[];
  /** alias -> groupId. May be absent on older hubs. */
  aliasGroups?: Record<string, string>;
}

export interface GatewayProfile {
  id: string;
  name: string;
  description?: string;
  aliasGroups?: Record<string, string>;
  aliases?: Record<string, RoutingGroupMember[]>;
  builtin?: boolean;
}

export interface ProfilesState {
  profiles: GatewayProfile[];
  activeProfileId: string | null;
}

// ------------------------------------------------------------------
// Provider presets & models
// ------------------------------------------------------------------

export interface ProviderPreset {
  type: string;
  label: string;
  baseUrl: string;
  apiStyle?: string;
  local?: boolean;
  keyRequired?: boolean;
  defaultModels?: string[];
}

export interface NewProvider {
  name: string;
  type: string;
  baseUrl: string;
  /** Official provider API key. Sent once to the local hub, stored
   * encrypted there, never returned. Omit for local providers. */
  apiKey?: string;
}

// ------------------------------------------------------------------
// Quota
// ------------------------------------------------------------------

export interface QuotaProvider {
  id?: string;
  name: string;
  type?: string;
  enabled?: boolean;
  monthlyRequestBudget?: number | null;
  monthlyCostBudgetUsd?: number | null;
  budget?: {
    requestsRemaining?: number | null;
    costRemainingUsd?: number | null;
    resetAt?: string | null;
    exceeded?: boolean;
    requestsUsed?: number | null;
    costUsedUsd?: number | null;
    monthlyRequestBudget?: number | null;
    monthlyCostBudgetUsd?: number | null;
  } | null;
}

export interface QuotaHubKey {
  id?: string;
  name: string;
  role?: string;
  enabled?: boolean;
  monthlyRequestBudget?: number | null;
  requestsUsed?: number | null;
  requestsRemaining?: number | null;
  resetAt?: string | null;
}

export interface QuotaUsageRow {
  model?: string;
  hubKeyName?: string;
  requests: number;
  tokens: number;
  costUsd: number;
}

export interface QuotaDayRow {
  day: string;
  requests: number;
  tokens: number;
  costUsd: number;
}

export interface QuotaState {
  providers: QuotaProvider[];
  hubKeys: QuotaHubKey[];
  byModel: QuotaUsageRow[];
  byAgent: QuotaUsageRow[];
  byDay: QuotaDayRow[];
}

// ------------------------------------------------------------------
// Sidecar: per-agent model choice
// ------------------------------------------------------------------

export interface AgentModels {
  agent: string;
  current: string | null;
  choices: string[];
}

export interface SetAgentModelResult {
  agent: string;
  model: string;
  previous: string | null;
  backup_path: string | null;
  config_path: string | null;
}

// ------------------------------------------------------------------
// Sidecar: plugins
// ------------------------------------------------------------------

export interface PluginTool {
  name: string;
  description?: string;
  [key: string]: unknown;
}

export interface PluginManifest {
  name?: string;
  version?: string;
  description?: string;
  author?: string;
  tools?: PluginTool[] | Record<string, unknown>;
  pages?: (string | { id?: string; title?: string; name?: string })[];
  permissions?: string[];
  [key: string]: unknown;
}

export interface PluginScanFinding {
  severity?: string;
  level?: string;
  kind?: string;
  pattern?: string;
  line?: number;
  title?: string;
  message?: string;
  detail?: string;
  file?: string;
  [key: string]: unknown;
}

export interface PluginScan {
  ok?: boolean;
  verdict?: string;
  status?: string;
  level?: string;
  findings?: PluginScanFinding[];
  [key: string]: unknown;
}

export type ScanVerdict = "ok" | "warn" | "block";

export interface Plugin {
  slug: string;
  manifest: PluginManifest;
  enabled: boolean;
  scan?: PluginScan | null;
}

/** One verdict for the UI, whatever shape the sidecar used:
 * block beats warn beats ok; an explicit ok:false is a block. */
export function scanVerdict(scan: PluginScan | null | undefined): ScanVerdict {
  if (!scan) return "ok";
  const word = String(scan.verdict ?? scan.status ?? scan.level ?? "").toLowerCase();
  if (word === "block" || word === "blocked" || word === "error" || word === "fail")
    return "block";
  let verdict: ScanVerdict =
    word === "warn" || word === "warning" ? "warn" : "ok";
  for (const f of scan.findings ?? []) {
    const sev = String(f.severity ?? f.level ?? "").toLowerCase();
    if (sev === "block" || sev === "blocked" || sev === "error" || sev === "critical")
      return "block";
    if (sev === "warn" || sev === "warning") verdict = "warn";
  }
  if (scan.ok === false && verdict === "ok") return "block";
  return verdict;
}

export function pluginTools(manifest: PluginManifest | null | undefined): PluginTool[] {
  const tools = manifest?.tools;
  if (Array.isArray(tools))
    return tools
      .filter((t) => t && typeof t === "object")
      .map((t) => ({ ...t, name: String((t as PluginTool).name ?? "") }))
      .filter((t) => t.name);
  if (tools && typeof tools === "object")
    return Object.entries(tools).map(([name, v]) => ({
      name,
      ...(v && typeof v === "object" ? (v as Record<string, unknown>) : {}),
    }));
  return [];
}

export function pluginPages(manifest: PluginManifest | null | undefined): string[] {
  if (!Array.isArray(manifest?.pages)) return [];
  return manifest.pages
    .map((p) =>
      typeof p === "string" ? p : String(p.title ?? p.name ?? p.id ?? ""),
    )
    .filter(Boolean);
}

// ------------------------------------------------------------------
// Clients
// ------------------------------------------------------------------

export const gateway = {
  // Privacy masking (hub admin)
  masking: async (): Promise<MaskingState> =>
    normaliseMasking(await hubAdmin<Partial<MaskingState>>("GET", "/api/admin/masking")),
  saveMasking: async (settings: MaskingSettings): Promise<MaskingState> =>
    normaliseMasking(
      await hubAdmin<Partial<MaskingState>>("PUT", "/api/admin/masking", { masking: settings }),
    ),
  testMasking: (text: string) =>
    hubAdmin<MaskingTestResult>("POST", "/api/admin/masking/test", { text }),

  // Routing groups (hub admin)
  routingGroups: async (): Promise<RoutingGroupsState> => {
    const raw = await hubAdmin<Partial<RoutingGroupsState> & { routingGroups?: RoutingGroup[] }>(
      "GET",
      "/api/admin/routing-groups",
    );
    return {
      groups: Array.isArray(raw.groups) ? raw.groups
        : Array.isArray(raw.routingGroups) ? raw.routingGroups : [],
      aliasGroups: raw.aliasGroups ?? {},
    };
  },
  createRoutingGroup: (group: Omit<RoutingGroup, "id">) =>
    hubAdmin<{ group?: RoutingGroup; groups?: RoutingGroup[] }>(
      "POST",
      "/api/admin/routing-groups",
      group,
    ),
  updateRoutingGroup: (id: string, group: Omit<RoutingGroup, "id">) =>
    hubAdmin<{ group?: RoutingGroup; groups?: RoutingGroup[] }>(
      "PUT",
      `/api/admin/routing-groups/${enc(id)}`,
      group,
    ),
  deleteRoutingGroup: (id: string) =>
    hubAdmin<{ ok?: boolean }>("DELETE", `/api/admin/routing-groups/${enc(id)}`),
  setAliasGroups: (aliasGroups: Record<string, string>) =>
    hubAdmin<{ aliasGroups?: Record<string, string> }>(
      "PUT",
      "/api/admin/alias-groups",
      { aliasGroups },
    ),

  // Profiles (hub admin)
  profiles: async (): Promise<ProfilesState> => {
    const raw = await hubAdmin<Partial<ProfilesState>>("GET", "/api/admin/profiles");
    return {
      profiles: Array.isArray(raw.profiles) ? raw.profiles : [],
      activeProfileId: raw.activeProfileId ?? null,
    };
  },
  createProfile: (profile: Omit<GatewayProfile, "id">) =>
    hubAdmin<{ profile?: GatewayProfile; profiles?: GatewayProfile[] }>(
      "POST",
      "/api/admin/profiles",
      profile,
    ),
  updateProfile: (id: string, profile: Omit<GatewayProfile, "id">) =>
    hubAdmin<{ profile?: GatewayProfile }>(
      "PUT",
      `/api/admin/profiles/${enc(id)}`,
      profile,
    ),
  deleteProfile: (id: string) =>
    hubAdmin<{ ok?: boolean }>("DELETE", `/api/admin/profiles/${enc(id)}`),
  applyProfile: (id: string) =>
    hubAdmin<{ ok?: boolean; activeProfileId?: string }>(
      "POST",
      `/api/admin/profiles/${enc(id)}/apply`,
      {},
    ),

  // Provider presets / models / add provider (hub admin)
  providerPresets: async (): Promise<ProviderPreset[]> => {
    const raw = await hubAdmin<{ presets?: ProviderPreset[] }>(
      "GET",
      "/api/admin/provider-presets",
    );
    return Array.isArray(raw.presets) ? raw.presets : [];
  },
  providerModels: async (providerId: string): Promise<string[]> => {
    const raw = await hubAdmin<{ models?: unknown }>(
      "GET",
      `/api/admin/providers/${enc(providerId)}/models`,
    );
    if (!Array.isArray(raw.models)) return [];
    return raw.models
      .map((m) =>
        typeof m === "string"
          ? m
          : String((m as { id?: unknown; name?: unknown })?.id ??
              (m as { name?: unknown })?.name ??
              ""),
      )
      .filter(Boolean);
  },
  createProvider: (provider: NewProvider) =>
    hubAdmin<{ provider: HubProvider }>("POST", "/api/admin/providers", provider),

  // Quota (hub admin)
  quota: async (): Promise<QuotaState> => {
    const raw = await hubAdmin<Partial<QuotaState>>("GET", "/api/admin/quota");
    return {
      providers: Array.isArray(raw.providers) ? raw.providers : [],
      hubKeys: Array.isArray(raw.hubKeys) ? raw.hubKeys : [],
      byModel: Array.isArray(raw.byModel) ? raw.byModel : [],
      byAgent: Array.isArray(raw.byAgent) ? raw.byAgent : [],
      byDay: Array.isArray(raw.byDay) ? raw.byDay : [],
    };
  },

  // Per-agent model choice (sidecar). Only the model entry in the
  // agent's config changes; its own sign-in is never read or touched.
  agentModels: async (agent: string): Promise<AgentModels> => {
    // Contract shape is { agent, current, choices }; tolerate the
    // sidecar helper's { current_model, available: [{id,label}] } too.
    const raw = await request<{
      agent?: string;
      current?: string | null;
      current_model?: string | null;
      choices?: unknown;
      available?: unknown;
    }>("GET", `/connections/models?agent=${enc(agent)}`);
    const list = Array.isArray(raw.choices) ? raw.choices : raw.available;
    return {
      agent: raw.agent ?? agent,
      current: raw.current ?? raw.current_model ?? null,
      choices: Array.isArray(list)
        ? list
            .map((c) =>
              typeof c === "string"
                ? c
                : String((c as { id?: unknown })?.id ?? ""),
            )
            .filter(Boolean)
        : [],
    };
  },
  setAgentModel: (agent: string, model: string) =>
    request<SetAgentModelResult>("POST", "/connections/model", { agent, model }),

  // Plugins (sidecar)
  plugins: async (): Promise<Plugin[]> => {
    const raw = await request<{ plugins?: Plugin[] }>("GET", "/plugins/list");
    return Array.isArray(raw.plugins) ? raw.plugins : [];
  },
  scanPlugin: (source: string) =>
    request<{ scan: PluginScan; manifest: PluginManifest }>("POST", "/plugins/scan", {
      source,
    }),
  installPlugin: (source: string, approved: boolean) =>
    request<{ plugin: Plugin; scan: PluginScan }>("POST", "/plugins/install", {
      source,
      approved,
    }),
  setPluginEnabled: (slug: string, enabled: boolean) =>
    request<{ ok?: boolean; plugin?: Plugin }>("POST", "/plugins/enable", {
      slug,
      enabled,
    }),
  removePlugin: (slug: string) =>
    request<{ ok?: boolean }>("POST", "/plugins/remove", { slug, confirm: true }),
  runPluginTool: (slug: string, tool: string, args: Record<string, unknown>, approved: boolean) =>
    request<{ output: string; exit_code: number }>("POST", "/plugins/tool/run", {
      slug,
      tool,
      args,
      approved,
    }),
};
