/**
 * Client for the LocalBotz Browser Agent (sidecar routes under /browser).
 *
 * Contract (all paths are on the local sidecar, see lib/sidecar.ts):
 *   GET  /browser/status          engine + current-task status
 *   GET  /browser/permissions     Ask / Allow / Deny for each card below
 *   POST /browser/permissions     save those choices (see setPermissions)
 *   POST /browser/task            { prompt, url } — start a task
 *   GET  /browser/task?id=…       one task: steps, approvals, downloads
 *   POST /browser/pause           { id, step }
 *   POST /browser/resume          { id, step }
 *   POST /browser/stop            { id, step }
 *   POST /browser/approve         { id, step, decision, approved }
 *                                 decision: "approve" | "deny"
 *   GET  /browser/history         past tasks, newest first
 *   POST /browser/history/clear   forget the history list
 *   GET  /browser/websites        saved per-website choices
 *   POST /browser/websites        { domain, decision }
 *                                 decision: "ask" | "allow" | "deny"
 *
 * Responses are normalised here (wrapped or bare, snake_case or
 * camelCase, a few spelling aliases) so the pages can rely on one
 * shape — the same approach as lib/permissions.ts and lib/reminders.ts.
 * Nothing here invents data: a field the sidecar did not send stays
 * empty / null, and the pages say so in plain words.
 */
import { request } from "./sidecar";

/** What LocalBotz may do without asking first. */
export type BrowserDecision = "ask" | "allow" | "deny";

export type BrowserPermissionKey =
  | "other_devices"
  | "visit_websites"
  | "fill_saved_credentials"
  | "download"
  | "upload"
  | "background_sync";

export type BrowserPermissions = Record<BrowserPermissionKey, BrowserDecision>;

/** The permission cards, in the order Settings shows them. */
export const BROWSER_PERMISSION_CARDS: {
  key: BrowserPermissionKey;
  label: string;
  hint: string;
  icon: string;
}[] = [
  {
    key: "other_devices",
    label: "Other devices",
    hint: "Use a browser or device on your network, not just this computer.",
    icon: "📱",
  },
  {
    key: "visit_websites",
    label: "Visit websites",
    hint: "Open websites and move around them for you.",
    icon: "🌐",
  },
  {
    key: "fill_saved_credentials",
    label: "Fill saved credentials",
    hint: "Type a saved username or password into a sign-in form.",
    icon: "🔑",
  },
  {
    key: "download",
    label: "Download",
    hint: "Save files from a website onto this computer.",
    icon: "⬇️",
  },
  {
    key: "upload",
    label: "Upload",
    hint: "Send files from this computer to a website.",
    icon: "⬆️",
  },
  {
    key: "background_sync",
    label: "Background sync",
    hint: "Keep working on a task while you do other things in LocalBotz.",
    icon: "🔄",
  },
];

/** Safe starting point: ask about everything, allow nothing silently. */
export const DEFAULT_BROWSER_PERMISSIONS: BrowserPermissions = {
  other_devices: "ask",
  visit_websites: "ask",
  fill_saved_credentials: "ask",
  download: "ask",
  upload: "ask",
  background_sync: "ask",
};

/** Other spellings a sidecar might use for the same card. */
const PERMISSION_ALIASES: Record<string, BrowserPermissionKey> = {
  other_devices: "other_devices",
  otherdevices: "other_devices",
  devices: "other_devices",
  device: "other_devices",
  visit_websites: "visit_websites",
  visitwebsites: "visit_websites",
  visit: "visit_websites",
  websites: "visit_websites",
  website: "visit_websites",
  browse: "visit_websites",
  browsing: "visit_websites",
  navigation: "visit_websites",
  fill_saved_credentials: "fill_saved_credentials",
  fillsavedcredentials: "fill_saved_credentials",
  fill_credentials: "fill_saved_credentials",
  credentials: "fill_saved_credentials",
  saved_credentials: "fill_saved_credentials",
  passwords: "fill_saved_credentials",
  autofill: "fill_saved_credentials",
  download: "download",
  downloads: "download",
  upload: "upload",
  uploads: "upload",
  background_sync: "background_sync",
  backgroundsync: "background_sync",
  sync: "background_sync",
  background: "background_sync",
};

export function normalizeBrowserDecision(raw: unknown): BrowserDecision | null {
  if (typeof raw === "boolean") return raw ? "allow" : "deny";
  if (typeof raw !== "string") return null;
  switch (raw.trim().toLowerCase()) {
    case "allow":
    case "allowed":
    case "always":
    case "always_allow":
    case "yes":
    case "on":
      return "allow";
    case "ask":
    case "prompt":
    case "ask_first":
    case "ask_each_time":
      return "ask";
    case "deny":
    case "denied":
    case "block":
    case "blocked":
    case "never":
    case "no":
    case "off":
      return "deny";
    default:
      return null;
  }
}

export interface BrowserStatus {
  /** False when the sidecar says no browser engine is ready. */
  available: boolean;
  /** A task is running right now. */
  running: boolean;
  /** Engine / browser name as the sidecar reports it, e.g. "Chromium". */
  engine: string;
  /** Plain-words status note from the sidecar, or "". */
  message: string;
  currentTaskId: string | null;
  currentUrl: string;
  downloads: BrowserDownload[];
}

export interface BrowserStep {
  /** Stable id sent back as `step` to pause / approve / stop. */
  id: string;
  /** 1-based position in the log. */
  index: number;
  title: string;
  detail: string;
  /** e.g. "pending" | "running" | "done" | "failed" | "waiting_approval". */
  status: string;
  /** ISO date-time, or null when the sidecar sent no usable time. */
  time: string | null;
  url: string;
  risk: string;
  /** True when this step is waiting for the user's Allow / Deny. */
  needsApproval: boolean;
}

export interface BrowserApproval {
  /** Sent back as `step` to POST /browser/approve. */
  step: string;
  title: string;
  detail: string;
  risk: string;
  url: string;
  domain: string;
}

export interface BrowserDownload {
  id: string;
  name: string;
  url: string;
  /** Where the file was saved on this computer, or "". */
  path: string;
  /** Size in bytes, or null when not reported. */
  size: number | null;
  status: string;
  time: string | null;
}

export interface BrowserTask {
  id: string;
  prompt: string;
  /** The address the task started on ("" when the agent chose). */
  url: string;
  /** The address the browser is on now ("" when not reported). */
  currentUrl: string;
  title: string;
  /** e.g. "queued" | "running" | "paused" | "waiting_approval" |
   *  "completed" | "failed" | "stopped". Kept as sent, lower-cased. */
  status: string;
  steps: BrowserStep[];
  approvals: BrowserApproval[];
  downloads: BrowserDownload[];
  /** Final answer / summary text, or "". */
  result: string;
  error: string;
  /**
   * Screenshot of the agent's browser as an image URL or data URL,
   * when the sidecar sends one. "" when it does not — the page then
   * falls back to an embedded view of currentUrl, which some sites
   * block, and says so.
   */
  screenshot: string;
  /**
   * Whether the sidecar says currentUrl may be shown inside the app.
   * null = not reported (the page tries, with an honest fallback).
   */
  embedAllowed: boolean | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface BrowserHistoryEntry {
  id: string;
  prompt: string;
  url: string;
  status: string;
  result: string;
  time: string | null;
}

export interface BrowserWebsite {
  domain: string;
  decision: BrowserDecision;
  lastUsed: string | null;
}

/** Task states where the agent is still working or waiting on the user. */
export const ACTIVE_TASK_STATUSES = [
  "queued",
  "pending",
  "starting",
  "running",
  "paused",
  "waiting",
  "waiting_approval",
  "needs_approval",
  "approval",
];

export function isActiveTask(task: BrowserTask | null): boolean {
  return !!task && ACTIVE_TASK_STATUSES.includes(task.status);
}

/* ------------------------------------------------------------------ */
/* Normalising helpers                                                 */
/* ------------------------------------------------------------------ */

type Raw = Record<string, unknown>;

function asRecord(v: unknown): Raw {
  return typeof v === "object" && v !== null && !Array.isArray(v)
    ? (v as Raw)
    : {};
}

function str(...values: unknown[]): string {
  for (const v of values) {
    if (typeof v === "string" && v.trim()) return v.trim();
    if (typeof v === "number" && Number.isFinite(v)) return String(v);
  }
  return "";
}

function boolOrNull(...values: unknown[]): boolean | null {
  for (const v of values) {
    if (typeof v === "boolean") return v;
    if (typeof v === "string") {
      const s = v.trim().toLowerCase();
      if (["true", "yes", "on", "1"].includes(s)) return true;
      if (["false", "no", "off", "0"].includes(s)) return false;
    }
  }
  return null;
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

function listOf(raw: unknown, ...keys: string[]): unknown[] {
  if (Array.isArray(raw)) return raw;
  const r = asRecord(raw);
  for (const key of keys) {
    if (Array.isArray(r[key])) return r[key] as unknown[];
  }
  return [];
}

/** Unwrap { task: … } / { data: … } / { result: … } style envelopes. */
function unwrap(raw: unknown, ...keys: string[]): Raw {
  const root = asRecord(raw);
  for (const key of keys) {
    const inner = asRecord(root[key]);
    if (Object.keys(inner).length > 0) return { ...root, ...inner };
  }
  return root;
}

function normalizeStatus(raw: unknown, fallback = ""): string {
  const s = str(raw).toLowerCase().replace(/[\s-]+/g, "_");
  switch (s) {
    case "complete":
    case "done":
    case "success":
    case "succeeded":
    case "finished":
      return "completed";
    case "error":
    case "failure":
      return "failed";
    case "cancelled":
    case "canceled":
    case "aborted":
      return "stopped";
    case "waiting_for_approval":
    case "awaiting_approval":
      return "waiting_approval";
    default:
      return s || fallback;
  }
}

export function domainOf(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return url.replace(/^https?:\/\//i, "").split("/")[0] ?? "";
  }
}

/** Normalise any plausible GET /browser/permissions payload. */
export function normalizeBrowserPermissions(raw: unknown): BrowserPermissions {
  const root = unwrap(raw, "permissions", "settings", "data");
  const out: BrowserPermissions = { ...DEFAULT_BROWSER_PERMISSIONS };
  const apply = (key: unknown, value: unknown) => {
    if (typeof key !== "string") return;
    const card =
      PERMISSION_ALIASES[key.trim().toLowerCase().replace(/[\s-]+/g, "_")] ??
      PERMISSION_ALIASES[key.trim().toLowerCase().replace(/[\s_-]+/g, "")];
    const decision = normalizeBrowserDecision(value);
    if (card && decision) out[card] = decision;
  };
  // Map shape: { download: "ask", … }
  for (const [key, value] of Object.entries(root)) apply(key, value);
  // List shape: [{ key|id|name, decision|value }, …]
  for (const entry of listOf(raw, "permissions", "items", "cards", "rules")) {
    const r = asRecord(entry);
    apply(r.key ?? r.id ?? r.name ?? r.permission, r.decision ?? r.value ?? r.status);
  }
  return out;
}

function normalizeDownload(raw: unknown, i: number): BrowserDownload | null {
  if (typeof raw === "string" && raw.trim()) {
    return {
      id: `download-${i}`,
      name: raw.trim().split("/").pop() || raw.trim(),
      url: /^https?:\/\//i.test(raw.trim()) ? raw.trim() : "",
      path: /^https?:\/\//i.test(raw.trim()) ? "" : raw.trim(),
      size: null,
      status: "",
      time: null,
    };
  }
  const r = asRecord(raw);
  const name = str(r.name, r.filename, r.file_name, r.title);
  const url = str(r.url, r.href, r.source_url);
  const path = str(r.path, r.saved_to, r.savedTo, r.local_path, r.file_path);
  if (!name && !url && !path) return null;
  const sizeRaw = r.size ?? r.size_bytes ?? r.bytes;
  return {
    id: str(r.id) || `download-${i}`,
    name: name || (path || url).split("/").pop() || "Download",
    url,
    path,
    size: typeof sizeRaw === "number" && sizeRaw >= 0 ? sizeRaw : null,
    status: normalizeStatus(r.status ?? r.state),
    time: timeStr(r.time, r.ts, r.timestamp, r.created_at, r.finished_at),
  };
}

function normalizeDownloads(raw: unknown): BrowserDownload[] {
  return listOf(raw, "downloads", "files", "items")
    .map((entry, i) => normalizeDownload(entry, i))
    .filter((d): d is BrowserDownload => d !== null);
}

function normalizeStep(raw: unknown, i: number): BrowserStep | null {
  if (typeof raw === "string" && raw.trim()) {
    return {
      id: String(i),
      index: i + 1,
      title: raw.trim(),
      detail: "",
      status: "",
      time: null,
      url: "",
      risk: "",
      needsApproval: false,
    };
  }
  const r = asRecord(raw);
  const title = str(r.title, r.label, r.action, r.name, r.description, r.message, r.text);
  if (!title && !str(r.id, r.step)) return null;
  const status = normalizeStatus(r.status ?? r.state);
  const needsApproval =
    boolOrNull(r.needs_approval, r.needsApproval, r.requires_approval, r.pending_approval) ??
    ["waiting_approval", "needs_approval", "approval"].includes(status);
  return {
    id: str(r.id, r.step_id, r.stepId, r.step) || String(i),
    index: typeof r.index === "number" ? r.index + 1 : i + 1,
    title: title || `Step ${i + 1}`,
    detail:
      [r.detail, r.description, r.message, r.note, r.result, r.output]
        .map((v) => str(v))
        .find((v) => v && v !== title) ?? "",
    status,
    time: timeStr(r.time, r.ts, r.timestamp, r.created_at, r.at),
    url: str(r.url, r.href),
    risk: str(r.risk, r.risk_level).toLowerCase(),
    needsApproval,
  };
}

function normalizeApproval(raw: unknown, i: number): BrowserApproval | null {
  const r = asRecord(raw);
  const step = str(r.step, r.step_id, r.stepId, r.id) || String(i);
  const title = str(r.title, r.label, r.action, r.question, r.message);
  if (!title && !str(r.detail, r.description)) return null;
  const url = str(r.url, r.href);
  return {
    step,
    title: title || "Allow this step?",
    detail: str(r.detail, r.description, r.message, r.reason),
    risk: str(r.risk, r.risk_level).toLowerCase(),
    url,
    domain: str(r.domain, r.host) || (url ? domainOf(url) : ""),
  };
}

/** Normalise any plausible task payload (POST /task, GET /task?id=). */
export function normalizeBrowserTask(raw: unknown): BrowserTask {
  const r = unwrap(raw, "task", "data", "result");
  const steps = listOf(r, "steps", "log", "actions", "events")
    .map((entry, i) => normalizeStep(entry, i))
    .filter((s): s is BrowserStep => s !== null);

  let approvals = listOf(r, "approvals", "pending_approvals", "pendingApprovals")
    .map((entry, i) => normalizeApproval(entry, i))
    .filter((a): a is BrowserApproval => a !== null);
  const single = normalizeApproval(r.pending_approval ?? r.pendingApproval ?? r.approval, 0);
  if (single && !approvals.some((a) => a.step === single.step)) {
    approvals = [single, ...approvals];
  }
  // A step that says it is waiting is an approval card too, even when
  // the sidecar sends no separate approvals list.
  for (const step of steps) {
    if (step.needsApproval && !approvals.some((a) => a.step === step.id)) {
      approvals.push({
        step: step.id,
        title: step.title,
        detail: step.detail,
        risk: step.risk,
        url: step.url,
        domain: step.url ? domainOf(step.url) : "",
      });
    }
  }

  const url = str(r.url, r.start_url, r.startUrl);
  return {
    id: str(r.id, r.task_id, r.taskId),
    prompt: str(r.prompt, r.task_prompt, r.request, r.goal),
    url,
    currentUrl: str(r.current_url, r.currentUrl, r.page_url, r.pageUrl) || url,
    title: str(r.title, r.page_title, r.pageTitle),
    status: normalizeStatus(r.status ?? r.state, "running"),
    steps,
    approvals,
    downloads: normalizeDownloads(r.downloads ?? r.files),
    result: str(r.result, r.summary, r.answer, r.output),
    error: str(r.error, r.error_message),
    screenshot: str(r.screenshot, r.screenshot_url, r.screenshotUrl, r.preview),
    embedAllowed: boolOrNull(
      r.embed_allowed,
      r.embedAllowed,
      r.can_embed,
      r.canEmbed,
      r.frame_allowed,
    ),
    createdAt: timeStr(r.created_at, r.createdAt, r.started_at),
    updatedAt: timeStr(r.updated_at, r.updatedAt, r.finished_at),
  };
}

/** Normalise any plausible GET /browser/status payload. */
export function normalizeBrowserStatus(raw: unknown): BrowserStatus {
  const r = unwrap(raw, "status", "data");
  const task = asRecord(r.current_task ?? r.currentTask ?? r.task);
  const available =
    boolOrNull(r.available, r.ready, r.installed, r.enabled) ??
    // A status answer at all means the route exists; only an explicit
    // "not available" message says otherwise.
    !/not (installed|available|ready)|no browser/i.test(str(r.message, r.detail));
  return {
    available,
    running:
      boolOrNull(r.running, r.busy, r.active) ??
      normalizeStatus(task.status ?? task.state) === "running",
    engine: str(r.engine, r.browser, r.browser_name, r.name),
    message: str(r.message, r.detail, r.note),
    currentTaskId: str(r.current_task_id, r.currentTaskId, task.id, task.task_id) || null,
    currentUrl: str(r.current_url, r.currentUrl, task.current_url, task.url),
    downloads: normalizeDownloads(r.downloads ?? r.files),
  };
}

/** Normalise any plausible GET /browser/history payload. Newest first. */
export function normalizeBrowserHistory(raw: unknown): BrowserHistoryEntry[] {
  const entries = listOf(raw, "history", "tasks", "items", "entries")
    .map((entry, i) => {
      const r = asRecord(entry);
      const prompt = str(r.prompt, r.task_prompt, r.request, r.goal, r.title);
      const id = str(r.id, r.task_id, r.taskId);
      if (!prompt && !id) return null;
      return {
        id: id || `history-${i}`,
        prompt: prompt || "(no task text saved)",
        url: str(r.url, r.current_url, r.currentUrl, r.start_url),
        status: normalizeStatus(r.status ?? r.state),
        result: str(r.result, r.summary, r.answer),
        time: timeStr(
          r.time, r.ts, r.timestamp, r.created_at, r.started_at, r.finished_at, r.updated_at,
        ),
      } satisfies BrowserHistoryEntry;
    })
    .filter((e): e is BrowserHistoryEntry => e !== null);
  return entries.sort((a, b) => (b.time ?? "").localeCompare(a.time ?? ""));
}

/** Normalise any plausible GET /browser/websites payload. */
export function normalizeBrowserWebsites(raw: unknown): BrowserWebsite[] {
  const out: BrowserWebsite[] = [];
  const add = (domain: unknown, decision: unknown, lastUsed: unknown) => {
    const d = typeof domain === "string" ? domainOf(domain.trim()) : "";
    if (!d) return;
    const at = out.findIndex((w) => w.domain === d);
    const entry: BrowserWebsite = {
      domain: d,
      decision: normalizeBrowserDecision(decision) ?? "ask",
      lastUsed: timeStr(lastUsed),
    };
    if (at >= 0) out[at] = entry;
    else out.push(entry);
  };
  // Map shape: { "example.com": "allow", … }
  const root = unwrap(raw, "websites", "sites", "data");
  for (const [domain, decision] of Object.entries(root)) {
    if (domain.includes(".")) add(domain, decision, null);
  }
  // List shape: [{ domain, decision, last_used }, …] or ["example.com"]
  for (const entry of listOf(raw, "websites", "sites", "items", "rules")) {
    if (typeof entry === "string") add(entry, "ask", null);
    else {
      const r = asRecord(entry);
      add(
        r.domain ?? r.host ?? r.site ?? r.url,
        r.decision ?? r.permission ?? r.status ?? r.rule,
        r.last_used ?? r.lastUsed ?? r.updated_at,
      );
    }
  }
  return out.sort((a, b) => a.domain.localeCompare(b.domain));
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

export const browserAgent = {
  status: async (): Promise<BrowserStatus> =>
    normalizeBrowserStatus(await request<unknown>("GET", "/browser/status")),

  getPermissions: async (): Promise<BrowserPermissions> =>
    normalizeBrowserPermissions(await request<unknown>("GET", "/browser/permissions")),

  /**
   * Save all six choices at once. The map is sent flat and nested
   * under `permissions`, plus the one card that just changed as
   * { key, decision }, so either backend reading style picks it up
   * (the same both-spellings approach as lib/reminders.ts). Returns
   * the saved state when the sidecar sends it back, else what was sent.
   */
  setPermissions: async (
    next: BrowserPermissions,
    changed?: { key: BrowserPermissionKey; decision: BrowserDecision },
  ): Promise<BrowserPermissions> => {
    const raw = await request<unknown>("POST", "/browser/permissions", {
      ...next,
      permissions: next,
      ...(changed ? { key: changed.key, decision: changed.decision } : {}),
    });
    const echoed = normalizeBrowserPermissions(raw);
    // An empty echo ({ ok: true }) normalises to all-"ask"; only trust
    // the echo when it actually carried a choice.
    const carried = JSON.stringify(raw ?? {}).match(/allow|deny|ask/);
    return carried ? echoed : next;
  },

  /** Start a task. `url` may be "" — the agent then starts blank. */
  startTask: async (prompt: string, url: string): Promise<BrowserTask> =>
    normalizeBrowserTask(
      await request<unknown>("POST", "/browser/task", { prompt, url }),
    ),

  getTask: async (id: string): Promise<BrowserTask> =>
    normalizeBrowserTask(
      await request<unknown>("GET", `/browser/task?id=${encodeURIComponent(id)}`),
    ),

  pause: (id: string, step?: string) =>
    request<unknown>("POST", "/browser/pause", { id, step: step ?? null }),

  resume: (id: string, step?: string) =>
    request<unknown>("POST", "/browser/resume", { id, step: step ?? null }),

  stop: (id: string, step?: string) =>
    request<unknown>("POST", "/browser/stop", { id, step: step ?? null }),

  /**
   * Answer one approval card. "deny" goes to the same endpoint with
   * decision: "deny" / approved: false — there is no separate deny
   * route in the contract.
   */
  approve: (id: string, step: string, decision: "approve" | "deny" = "approve") =>
    request<unknown>("POST", "/browser/approve", {
      id,
      step,
      decision,
      approved: decision === "approve",
    }),

  history: async (): Promise<BrowserHistoryEntry[]> =>
    normalizeBrowserHistory(await request<unknown>("GET", "/browser/history")),

  clearHistory: () => request<unknown>("POST", "/browser/history/clear", {}),

  websites: async (): Promise<BrowserWebsite[]> =>
    normalizeBrowserWebsites(await request<unknown>("GET", "/browser/websites")),

  setWebsite: (domain: string, decision: BrowserDecision) =>
    request<unknown>("POST", "/browser/websites", { domain, decision }),
};

/* ------------------------------------------------------------------ */
/* Engine picker: built-in fetch / Lightpanda / Chrome-Edge CDP       */
/* ------------------------------------------------------------------ */

export interface EngineInfo {
  settings: { engine: string; obey_robots: boolean;
    lightpanda_port: number; chrome_port: number };
  lightpanda: { installed: boolean; path: string; version: string;
    serving: boolean;
    guidance: { releases_url: string; docs_url: string;
      license: string; windows_note: string; steps: string[] } };
  chrome: { cdp_answering: boolean; browser: string; note: string };
  builtin: { installed: boolean; note: string };
}

export const browserEngine = {
  info: () => request<EngineInfo>("GET", "/browser/engine"),
  setSettings: (patch: Record<string, unknown>) =>
    request<{ settings: EngineInfo["settings"] }>(
      "POST", "/browser/engine/settings", patch),
  serveStart: () => request<Record<string, unknown>>(
    "POST", "/browser/engine/serve/start", {}),
  serveStop: () => request<Record<string, unknown>>(
    "POST", "/browser/engine/serve/stop", {}),
  fetchDump: (url: string, dump: string) =>
    request<{ kind: string; text: string; size: number;
      base64?: string; data?: unknown; note?: string;
      seconds?: number }>(
      "POST", "/browser/engine/fetch", { url, dump }),
  task: (steps: Record<string, unknown>[], engine: string,
    recordName = "") =>
    request<{ session_id: string; engine: string;
      results: { tool: string; text: string;
        is_error: boolean }[] }>(
      "POST", "/browser/engine/task",
      { steps, engine, record_name: recordName }),
  scripts: () => request<{ scripts: { name: string;
    engine: string; steps: number; saved_at: string }[] }>(
    "GET", "/browser/engine/scripts"),
  replay: (name: string) =>
    request<{ replayed: string;
      results: { tool: string; text: string }[] }>(
      "POST", "/browser/engine/scripts/replay", { name }),
  benchmark: (urls: string[]) =>
    request<Record<string, unknown>>(
      "POST", "/browser/engine/benchmark", { urls }),
};
