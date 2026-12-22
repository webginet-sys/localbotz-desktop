/**
 * Client for LocalBotz Permissions (sidecar routes under /permissions).
 *
 * Contract:
 *   GET  /permissions            current state
 *   POST /permissions/defaults   { action_default, web_default }
 *   POST /permissions/item       { category, item, decision }
 *   POST /permissions/revoke     { category, item }
 *   GET  /permissions/audit      audit log
 *   POST /permissions/decision   { category, item, choice, risk }
 *                                choice: "allow_once" | "always" | "deny"
 *
 * Responses are normalised here (wrapped or bare state, items grouped
 * by category or in one flat list, a few spelling aliases for category
 * / decision / default values) so the page and ApprovalCard can rely
 * on one shape, the same approach as lib/reminders.ts.
 */
import { request } from "./sidecar";

export type PermissionCategory =
  | "connectors"
  | "websites"
  | "spaces"
  | "scheduled_tasks"
  | "direct_network_protocols";

/** What LocalBotz may do with one item without asking first. */
export type PermissionDecision = "allow" | "ask" | "deny";

/** Default behaviour before any per-item rule exists. */
export type PermissionDefault = "ask_some" | "always_ask";

/** Answer to one approval card. "always" also saves an allow rule. */
export type ApprovalChoice = "allow_once" | "always" | "deny";

export interface PermissionItem {
  category: PermissionCategory;
  /** Stable id sent back to the sidecar, e.g. a domain or connector id. */
  item: string;
  label: string;
  detail: string;
  /** Saved rule, or null when nothing is saved for this item yet. */
  decision: PermissionDecision | null;
  /** ISO date-time, or null when never used. */
  lastUsed: string | null;
}

export interface PermissionState {
  actionDefault: PermissionDefault;
  webDefault: PermissionDefault;
  items: Record<PermissionCategory, PermissionItem[]>;
  counts: Record<PermissionCategory, number>;
}

export interface PermissionAuditEntry {
  id: string;
  /** ISO date-time, or null when the sidecar sent no usable time. */
  time: string | null;
  category: string;
  item: string;
  /** e.g. "allow", "allow_once", "always", "deny", "revoke". */
  decision: string;
  detail: string;
  risk: string;
}

export const PERMISSION_CATEGORIES: {
  id: PermissionCategory;
  label: string;
  hint: string;
  icon: string;
}[] = [
  {
    id: "connectors",
    label: "Connectors",
    hint: "Apps and services LocalBotz can use for you.",
    icon: "🔌",
  },
  {
    id: "websites",
    label: "Websites",
    hint: "Websites LocalBotz can open.",
    icon: "🌐",
  },
  {
    id: "spaces",
    label: "Spaces",
    hint: "Your Spaces and the files in them.",
    icon: "🗂️",
  },
  {
    id: "scheduled_tasks",
    label: "Scheduled tasks",
    hint: "Tasks that run on their own, at a set time.",
    icon: "⏰",
  },
  {
    id: "direct_network_protocols",
    label: "Direct network protocols",
    hint: "Direct connections that do not use the normal web browser.",
    icon: "📡",
  },
];

/**
 * Protocols shown when the sidecar has not seeded any yet, so the
 * toggles are still usable: turning one on saves it with POST /item.
 * All start unsaved (toggle off) — nothing is allowed by default.
 */
export const DEFAULT_PROTOCOLS: { item: string; label: string; detail: string }[] = [
  { item: "ssh", label: "SSH", detail: "Sign in to another computer (port 22)." },
  { item: "ftp", label: "FTP", detail: "Send and receive files the old way (port 21)." },
  { item: "telnet", label: "Telnet", detail: "Old remote sign-in with no encryption (port 23)." },
  { item: "smtp", label: "SMTP", detail: "Send email directly (ports 25, 465, 587)." },
  { item: "imap_pop3", label: "IMAP / POP3", detail: "Read email directly (ports 143, 993, 110, 995)." },
  { item: "rdp", label: "Remote Desktop (RDP)", detail: "Control a Windows desktop (port 3389)." },
  { item: "smb", label: "SMB file sharing", detail: "Open shared folders on a network (port 445)." },
  { item: "database", label: "Databases", detail: "Connect to MySQL, PostgreSQL and similar directly." },
  { item: "mqtt", label: "MQTT", detail: "Talk to smart-home and sensor devices (port 1883)." },
];

const CATEGORY_ALIASES: Record<string, PermissionCategory> = {
  connector: "connectors",
  connectors: "connectors",
  website: "websites",
  websites: "websites",
  web: "websites",
  space: "spaces",
  spaces: "spaces",
  scheduled_task: "scheduled_tasks",
  scheduled_tasks: "scheduled_tasks",
  "scheduled-tasks": "scheduled_tasks",
  scheduledtasks: "scheduled_tasks",
  tasks: "scheduled_tasks",
  routines: "scheduled_tasks",
  direct_network_protocol: "direct_network_protocols",
  direct_network_protocols: "direct_network_protocols",
  "direct-network-protocols": "direct_network_protocols",
  network_protocols: "direct_network_protocols",
  protocols: "direct_network_protocols",
  protocol: "direct_network_protocols",
};

export function normalizeCategory(raw: unknown): PermissionCategory | null {
  if (typeof raw !== "string") return null;
  return CATEGORY_ALIASES[raw.trim().toLowerCase()] ?? null;
}

function normalizeDecision(raw: unknown): PermissionDecision | null {
  if (typeof raw !== "string") return null;
  switch (raw.trim().toLowerCase()) {
    case "allow":
    case "allowed":
    case "always":
    case "always_allow":
      return "allow";
    case "ask":
    case "prompt":
    case "ask_first":
      return "ask";
    case "deny":
    case "denied":
    case "block":
    case "blocked":
    case "never":
      return "deny";
    default:
      return null;
  }
}

function normalizeDefault(raw: unknown, fallback: PermissionDefault): PermissionDefault {
  if (typeof raw !== "string") return fallback;
  const v = raw.trim().toLowerCase();
  if (v === "always_ask" || v === "always" || v === "ask_always") return "always_ask";
  if (
    v === "ask_some" ||
    v === "ask_for_some" ||
    v === "some" ||
    v === "ask_risky" ||
    v === "risky_only"
  ) {
    return "ask_some";
  }
  return fallback;
}

type Raw = Record<string, unknown>;

function asRecord(v: unknown): Raw {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Raw) : {};
}

function str(...values: unknown[]): string {
  for (const v of values) {
    if (typeof v === "string" && v.trim()) return v.trim();
    if (typeof v === "number") return String(v);
  }
  return "";
}

function timeStr(...values: unknown[]): string | null {
  for (const v of values) {
    if (typeof v === "string" && v.trim()) return v.trim();
    if (typeof v === "number" && v > 0) {
      // Seconds or milliseconds since epoch.
      return new Date(v < 1e12 ? v * 1000 : v).toISOString();
    }
  }
  return null;
}

function emptyItems(): Record<PermissionCategory, PermissionItem[]> {
  return {
    connectors: [],
    websites: [],
    spaces: [],
    scheduled_tasks: [],
    direct_network_protocols: [],
  };
}

function normalizeItem(raw: unknown, fallbackCategory?: PermissionCategory): PermissionItem | null {
  if (typeof raw === "string") {
    if (!fallbackCategory || !raw.trim()) return null;
    return {
      category: fallbackCategory,
      item: raw.trim(),
      label: raw.trim(),
      detail: "",
      decision: null,
      lastUsed: null,
    };
  }
  const r = asRecord(raw);
  const category = normalizeCategory(r.category ?? r.kind ?? r.type) ?? fallbackCategory;
  const item = str(r.item, r.id, r.key, r.name, r.domain, r.host, r.url);
  if (!category || !item) return null;
  return {
    category,
    item,
    label: str(r.label, r.title, r.display_name, r.name) || item,
    detail: str(r.detail, r.description, r.hint, r.note),
    decision: normalizeDecision(r.decision ?? r.permission ?? r.status ?? r.rule),
    lastUsed: timeStr(r.last_used, r.lastUsed, r.last_used_at, r.last_seen, r.updated_at),
  };
}

/** Normalise any plausible GET /permissions payload into PermissionState. */
export function normalizePermissionState(raw: unknown): PermissionState {
  const root = asRecord(raw);
  const state = asRecord(root.state ?? root.permissions ?? root.data ?? root);
  const defaults = asRecord(state.defaults);

  const items = emptyItems();
  const add = (it: PermissionItem | null) => {
    if (!it) return;
    const list = items[it.category];
    const at = list.findIndex((x) => x.item === it.item);
    if (at >= 0) list[at] = { ...list[at], ...it, label: it.label || list[at].label };
    else list.push(it);
  };
  const addList = (list: unknown, category?: PermissionCategory) => {
    if (Array.isArray(list)) for (const entry of list) add(normalizeItem(entry, category));
  };

  // Flat list of every saved rule.
  addList(state.items ?? state.rules ?? state.grants);
  // Grouped by category: { categories: { connectors: [...] } } or
  // { categories: [{ id, items: [...] }] }, or top-level category keys.
  const grouped = state.categories;
  if (Array.isArray(grouped)) {
    for (const entry of grouped) {
      const r = asRecord(entry);
      const category = normalizeCategory(r.id ?? r.category ?? r.name);
      if (category) addList(r.items ?? r.rules ?? r.grants, category);
    }
  } else {
    const byCategory = asRecord(grouped);
    for (const meta of PERMISSION_CATEGORIES) {
      const bucket = byCategory[meta.id] ?? state[meta.id];
      if (Array.isArray(bucket)) addList(bucket, meta.id);
      else {
        const r = asRecord(bucket);
        addList(r.items ?? r.rules ?? r.grants, meta.id);
      }
    }
  }

  const rawCounts = asRecord(state.counts);
  const counts = {} as Record<PermissionCategory, number>;
  for (const meta of PERMISSION_CATEGORIES) {
    const given = rawCounts[meta.id];
    counts[meta.id] =
      items[meta.id].length > 0
        ? items[meta.id].length
        : typeof given === "number"
          ? given
          : 0;
  }

  return {
    actionDefault: normalizeDefault(
      state.action_default ?? state.actionDefault ?? defaults.action_default ?? defaults.action,
      "ask_some",
    ),
    webDefault: normalizeDefault(
      state.web_default ?? state.webDefault ?? defaults.web_default ?? defaults.web,
      "ask_some",
    ),
    items,
    counts,
  };
}

/** Normalise any plausible GET /permissions/audit payload. Newest first. */
export function normalizeAudit(raw: unknown): PermissionAuditEntry[] {
  const root = asRecord(raw);
  const list = Array.isArray(raw)
    ? raw
    : (root.audit ?? root.entries ?? root.log ?? root.items ?? []);
  if (!Array.isArray(list)) return [];
  const entries = list.map((entry, i) => {
    const r = asRecord(entry);
    return {
      id: str(r.id) || `audit-${i}`,
      time: timeStr(r.time, r.ts, r.timestamp, r.created_at, r.at),
      category: str(r.category, r.kind),
      item: str(r.item, r.label, r.name, r.title),
      decision: str(r.decision, r.choice, r.action, r.result),
      detail: str(r.detail, r.description, r.message, r.note),
      risk: str(r.risk, r.risk_level),
    };
  });
  return entries.sort((a, b) => (b.time ?? "").localeCompare(a.time ?? ""));
}

export const permissions = {
  getState: async (): Promise<PermissionState> =>
    normalizePermissionState(await request<unknown>("GET", "/permissions")),

  /** Both defaults are always sent, as the contract asks. */
  setDefaults: (actionDefault: PermissionDefault, webDefault: PermissionDefault) =>
    request<unknown>("POST", "/permissions/defaults", {
      action_default: actionDefault,
      web_default: webDefault,
    }),

  setItem: (category: PermissionCategory, item: string, decision: PermissionDecision) =>
    request<unknown>("POST", "/permissions/item", { category, item, decision }),

  revoke: (category: PermissionCategory, item: string) =>
    request<unknown>("POST", "/permissions/revoke", { category, item }),

  getAudit: async (): Promise<PermissionAuditEntry[]> =>
    normalizeAudit(await request<unknown>("GET", "/permissions/audit")),

  /** Record one approval-card answer. "always" saves an allow rule. */
  decide: (
    category: string,
    item: string,
    choice: ApprovalChoice,
    risk?: string,
  ) =>
    request<unknown>("POST", "/permissions/decision", {
      category,
      item,
      choice,
      risk: risk ?? "",
    }),
};
