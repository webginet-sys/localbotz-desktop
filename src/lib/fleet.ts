/**
 * Client for LocalBotz Fleet / Agent IDE (sidecar /fleet/*).
 * Bots & employees grid, schedules/triggers/automations, run history,
 * chat<->terminal panes with saved split layouts, orchestration with
 * per-worker diff review, Design Mode element picking, SSH hosts,
 * mobile/server pairing and approvals. All local-first; tokens for
 * GitHub/Linear are passed per request and never stored by Fleet.
 */
import { request } from "./sidecar";

export type FleetStatus = "idle" | "running" | "needs_approval" | "error";
export type PaneKind = "agent" | "terminal" | "browser" | "diff" | "chat";

export interface FleetAgent {
  id: string; kind: string; name: string; role: string;
  department: string; model: string; status: FleetStatus;
  last_run_at: string; last_task: string; tasks_open: number;
}
export interface CliAgent {
  id: string; name: string; installed: boolean;
  command: string | null; status: string; install_url: string;
  note: string;
}
export interface FleetTrigger {
  kind: "time" | "webhook" | "github";
  time?: string; weekdays?: number[]; event?: string;
  repo?: string; branch?: string; poll_minutes?: number;
  filters?: Record<string, unknown>;
}
export interface FleetSchedule {
  id: string; name: string; agent: string; prompt: string;
  trigger: FleetTrigger; enabled: boolean;
  require_approval: boolean; template_id: string;
  created_at: string; last_run_at: string; last_status: string;
  next_run_at: string | null; webhook_path?: string;
  webhook_secret?: string; webhook_note?: string;
}
export interface AutomationTemplate {
  id: string; name: string; description: string;
  trigger: FleetTrigger; prompt: string;
}
export interface FleetRun {
  id: string; schedule_id: string; agent: string; title: string;
  source: string; status: string; prompt: string; result: string;
  error: string; started_at: string; finished_at: string;
}
export interface FleetPane {
  id: string; kind: PaneKind; title: string; ref: string;
}
export interface FleetLayout {
  id: string; name: string; panes: FleetPane[]; ratios: number[];
  direction: "row" | "column"; created_at?: string;
}
export interface Subtask {
  id: string; worker: string; title: string; prompt: string;
  status: string; result: string; diff: string; worktree: string;
  branch: string; decision: string; error: string;
}
export interface Orchestration {
  id: string; title: string; task: string; project: string;
  status: string; subtasks: Subtask[]; created_at: string;
}
export interface DiffLine { kind: string; text: string; new_line: number | null }
export interface DiffFile {
  path: string; additions: number; deletions: number;
  hunks: { header: string; lines: DiffLine[] }[];
}
export interface FleetReview {
  id: string; title: string; agent: string; project: string;
  worktree: string; diff: string; status: string;
  parsed: { files: DiffFile[]; additions: number; deletions: number;
    changed_files: number };
  comments: { id: string; file: string; line: number; body: string;
    author: string; at: string; sent: boolean }[];
  commit_message: string; pr_body: string;
  last_feedback_result?: string;
}
export interface FleetHost {
  id: string; name: string; host: string; user: string; port: number;
  key_path: string; key_exists: boolean; remote_dir: string;
  last_test: string; last_test_ok?: boolean;
}
export interface FleetApproval {
  id: string; kind: string; agent: string; title: string;
  detail: string; status: string; reply: string;
  created_at: string; decided_by: string;
  result?: unknown;
}
export interface TerminalSnapshot {
  id: string; label: string; argv: string[]; cwd: string;
  mode: string; note: string; running: boolean;
  exit_code: number | null; output: string; offset: number;
  full_output: string;
}
export interface FleetConversation {
  id: string; title: string; agent: string; mode: string;
  terminal_id: string; transcript?: string;
  terminal?: TerminalSnapshot;
  messages: { role: string; content: string; at?: string }[];
}
export interface DesignCapture {
  tag: string; selector: string; html: string; text: string;
  attributes: Record<string, string>;
  styles: Record<string, string>; source: string; prompt?: string;
}
export interface FleetIssue {
  id: string; number: string | number; title: string; body: string;
  url: string; labels: string[];
}
export interface FleetOverview {
  agents: FleetAgent[];
  counts: Record<FleetStatus, number>;
  cli_agents: CliAgent[];
  schedules: FleetSchedule[];
  templates: AutomationTemplate[];
  runs: FleetRun[];
  layouts: FleetLayout[];
  orchestrations: Orchestration[];
  reviews: FleetReview[];
  hosts: FleetHost[];
  approvals: FleetApproval[];
  devices: { id: string; name: string; kind: string;
    paired_at: string }[];
  terminals: TerminalSnapshot[];
  dictation: { browser: string; fallback: string };
  note: string;
}
export interface SearchItem {
  kind: string; id: string; title: string; subtitle: string;
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

export const fleetApi = {
  overview: () => get<FleetOverview>("/fleet/overview"),
  search: (q: string) =>
    get<{ items: SearchItem[] }>(`/fleet/search?q=${encodeURIComponent(q)}`),

  createSchedule: (data: Record<string, unknown>) =>
    post<{ schedule: FleetSchedule }>("/fleet/schedules/create", data),
  updateSchedule: (id: string, data: Record<string, unknown>) =>
    post<{ schedule: FleetSchedule }>("/fleet/schedules/update",
      { id, ...data }),
  deleteSchedule: (id: string) =>
    post<{ ok: boolean }>("/fleet/schedules/delete", { id }),
  runSchedule: (id: string, approved = false) =>
    post<{ run: FleetRun }>("/fleet/schedules/run", { id, approved }),
  runDue: () => post<{ runs: FleetRun[] }>("/fleet/run-due"),
  githubEvent: (payload: unknown) =>
    post<{ matched: number; runs: FleetRun[]; summary: string }>(
      "/fleet/github/event", { payload }),

  saveLayout: (layout: Partial<FleetLayout>) =>
    post<{ layout: FleetLayout }>("/fleet/layouts/save", layout),
  deleteLayout: (id: string) =>
    post<{ ok: boolean }>("/fleet/layouts/delete", { id }),

  startTerminal: (data: Record<string, unknown>) =>
    post<{ terminal: TerminalSnapshot }>("/fleet/terminal/start", data),
  pollTerminal: (id: string, since = 0) =>
    post<{ terminal: TerminalSnapshot }>("/fleet/terminal/poll",
      { id, since }),
  sendTerminal: (id: string, text: string) =>
    post<{ terminal: TerminalSnapshot }>("/fleet/terminal/send",
      { id, text }),
  closeTerminal: (id: string) =>
    post<{ terminal: TerminalSnapshot }>("/fleet/terminal/close", { id }),

  createConversation: (data: Record<string, unknown>) =>
    post<{ conversation: FleetConversation }>(
      "/fleet/conversations/create", data),
  messageConversation: (id: string, role: string, content: string) =>
    post<{ conversation: FleetConversation }>(
      "/fleet/conversations/message", { id, role, content }),
  convertConversation: (id: string, toMode: string,
    command = "", cwd = "") =>
    post<{ conversation: FleetConversation }>(
      "/fleet/conversations/convert",
      { id, to_mode: toMode, command, cwd }),

  orchestrate: (data: Record<string, unknown>) =>
    post<{ orchestration: Orchestration }>("/fleet/orchestrate", data),
  reviewOrchestration: (id: string,
    decisions: Record<string, string>, approved: boolean) =>
    post<{ orchestration: Orchestration }>(
      "/fleet/orchestrate/review", { id, decisions, approved }),

  createReview: (data: Record<string, unknown>) =>
    post<{ review: FleetReview }>("/fleet/reviews/create", data),
  commentReview: (id: string, file: string, line: number,
    body: string) =>
    post<{ review: FleetReview }>("/fleet/reviews/comment",
      { id, file, line, body }),
  feedbackReview: (id: string) =>
    post<{ review: FleetReview }>("/fleet/reviews/feedback", { id }),
  draftFromDiff: (diff: string, title: string) =>
    post<{ commit_message: string; pr_body: string }>(
      "/fleet/reviews/draft", { diff, title }),
  failingChecks: (payload: unknown, agent: string) =>
    post<{ run: FleetRun }>("/fleet/checks/failing",
      { payload, agent }),

  listIssues: (data: Record<string, unknown>) =>
    post<{ provider: string; issues: FleetIssue[]; note: string }>(
      "/fleet/issues", data),
  issueWorkspace: (data: Record<string, unknown>) =>
    post<{ workspace: { id: string; prompt: string; status: string;
      worktree: { path: string; branch: string };
      result: string } }>("/fleet/issues/workspace", data),

  designExtract: (html: string, selector = "", text = "") =>
    post<{ capture: DesignCapture; picker_script: string }>(
      "/fleet/design/extract", { html, selector, text }),
  designPicker: () =>
    get<{ picker_script: string }>("/fleet/design/picker"),

  createHost: (data: Record<string, unknown>) =>
    post<{ host: FleetHost }>("/fleet/hosts/create", data),
  deleteHost: (id: string) =>
    post<{ ok: boolean }>("/fleet/hosts/delete", { id }),
  testHost: (id: string) =>
    post<{ ok: boolean; output: string; argv: string[] }>(
      "/fleet/hosts/test", { id }),
  runRemote: (id: string, command: string, approved: boolean) =>
    post<{ ok: boolean; status?: string; output?: string;
      note?: string; approval?: FleetApproval }>(
      "/fleet/hosts/run", { id, command, approved }),

  createPairing: (kind: string, baseUrl: string, label = "") =>
    post<{ id: string; code: string; expires_at: string;
      expires_in_seconds: number; url: string; qr_data_url: string;
      note: string }>("/fleet/pairing/create",
      { kind, base_url: baseUrl, label }),
  revokeDevice: (id: string) =>
    post<{ ok: boolean }>("/fleet/devices/revoke", { id }),

  decideApproval: (id: string, decision: string, reply = "") =>
    post<{ approval: FleetApproval }>("/fleet/approvals/decide",
      { id, decision, reply }),
};

/** Weekday labels, Monday first (matches the sidecar trigger format). */
export const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function triggerLabel(trigger: FleetTrigger): string {
  if (trigger.kind === "time") {
    const days = (trigger.weekdays ?? []).map((d) => WEEKDAYS[d]);
    const label = days.length === 7 ? "Daily"
      : days.join(",") === "Mon,Tue,Wed,Thu,Fri" ? "Weekdays"
      : days.join(" ");
    return `${label} ${trigger.time ?? ""} UTC`;
  }
  if (trigger.kind === "webhook") {
    return `Webhook${trigger.event ? ` · ${trigger.event}` : ""}`;
  }
  return `GitHub · ${trigger.event ?? ""}` +
    `${trigger.repo ? ` · ${trigger.repo}` : ""}` +
    ` · poll ${trigger.poll_minutes ?? 15}m`;
}

export function statusLabel(status: string): string {
  return {
    idle: "Idle", running: "Running",
    needs_approval: "Needs approval", error: "Error",
    done: "Done", needs_review: "Needs review",
    accepted: "Accepted", rejected: "Rejected", merged: "Merged",
    queued: "Queued", approved: "Approved",
  }[status] ?? status;
}
