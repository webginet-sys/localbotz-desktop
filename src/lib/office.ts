/**
 * Client for the LocalBotz Office hub (sidecar routes under /office/*).
 * Webginet Team original. Goals, meeting board, meetings, tasks, sales
 * reports, email centre and office files — all stored on this machine
 * by the sidecar. Responses are normalised here so pages can rely on
 * one shape even if the sidecar wraps lists ({ goals: [...] }) or
 * returns a bare array, and progress may arrive as 0–1 or 0–100.
 */
import { request } from "./sidecar";

export type GoalStatus = "active" | "completed" | "archived" | string;
export type TaskStatus = "todo" | "in_progress" | "review" | "done";
export type Priority = "low" | "normal" | "high" | "urgent" | string;

export interface GoalMilestone {
  id: string;
  title: string;
  done: boolean;
  due_date?: string | null;
}

export interface GoalActivity {
  id?: string;
  text: string;
  created_at?: string | number | null;
}

export interface Goal {
  id: string;
  title: string;
  description: string;
  category: string;
  status: GoalStatus;
  status_note: string;
  /** 0–100 */
  progress: number;
  due_date: string | null;
  owner: string;
  space: string;
  project: string;
  tracking: boolean;
  milestones: GoalMilestone[];
  tasks: Task[];
  activity: GoalActivity[];
  file_id?: string | null;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface Task {
  id: string;
  title: string;
  description: string;
  status: TaskStatus;
  priority: Priority;
  type: string;
  assignee: string;
  due_date: string | null;
  client: string;
  goal_id: string | null;
  meeting_id: string | null;
  file_id?: string | null;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface MeetingActionItem {
  id?: string;
  text: string;
  assignee?: string;
  due_date?: string | null;
  done?: boolean;
  task_id?: string | null;
}

export interface Meeting {
  id: string;
  title: string;
  starts_at: string | null;
  ends_at: string | null;
  location: string;
  attendees: string[];
  agenda: string;
  notes: string;
  reminder_minutes: number | null;
  action_items: MeetingActionItem[];
  client: string;
  goal_id: string | null;
  file_id?: string | null;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface SalesEntry {
  id: string;
  date: string | null;
  client: string;
  item: string;
  amount: number;
  currency: string;
  status: string;
  salesperson: string;
  document_id: string | null;
  file_id?: string | null;
  notes: string;
  created_at?: string | number | null;
}

export interface SalesReport {
  month: string;
  total: number;
  count: number;
  currency: string;
  by_status: { label: string; total: number; count: number }[];
  by_salesperson: { label: string; total: number; count: number }[];
  by_month: { label: string; total: number; count: number }[];
  entries: SalesEntry[];
}

export interface EmailDraft {
  id: string;
  to: string;
  cc: string;
  subject: string;
  body: string;
  status: string;
  template_id: string | null;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface EmailTemplate {
  id: string;
  name: string;
  subject: string;
  body: string;
  category: string;
}

export interface EmailSettings {
  smtp_host: string;
  smtp_port: number | null;
  smtp_user: string;
  smtp_from: string;
  smtp_use_tls: boolean;
  imap_host: string;
  imap_port: number | null;
  imap_user: string;
  imap_use_ssl: boolean;
  /** Write-only: never populated from the server. */
  smtp_password?: string;
  imap_password?: string;
  smtp_password_set: boolean;
  imap_password_set: boolean;
  configured: boolean;
  inbox_configured: boolean;
}

export interface InboxMessage {
  id: string;
  from: string;
  subject: string;
  date: string | null;
  preview: string;
  unread?: boolean;
}

export interface OfficeFile {
  id: string;
  title: string;
  filename: string;
  kind: string;
  size: number | null;
  source: string;
  space_id: string | null;
  created_at?: string | number | null;
  /** What it is linked to, when the sidecar knows (goal/meeting/sale). */
  linked_to: string;
}

export interface OfficeDashboard {
  today_meetings: Meeting[];
  today_tasks: Task[];
  overdue_tasks: Task[];
  goals: Goal[];
  sales_this_month_total: number;
  sales_this_month_count: number;
  sales_currency: string;
  counts: Record<string, number>;
}

// -- normalisation helpers -------------------------------------------

type Raw = Record<string, unknown>;

function asRaw(v: unknown): Raw {
  return v && typeof v === "object" ? (v as Raw) : {};
}
function str(v: unknown, fallback = ""): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return fallback;
}
function num(v: unknown, fallback = 0): number {
  const n = typeof v === "string" ? Number(v) : (v as number);
  return typeof n === "number" && Number.isFinite(n) ? n : fallback;
}
function bool(v: unknown, fallback = false): boolean {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v !== 0;
  if (typeof v === "string") return ["true", "yes", "1", "done"].includes(v.toLowerCase());
  return fallback;
}
function pick(r: Raw, ...keys: string[]): unknown {
  for (const k of keys) if (r[k] !== undefined && r[k] !== null && r[k] !== "") return r[k];
  return undefined;
}
function listOf(data: unknown, ...keys: string[]): Raw[] {
  if (Array.isArray(data)) return data.map(asRaw);
  const r = asRaw(data);
  for (const k of [...keys, "items", "results", "data"]) {
    if (Array.isArray(r[k])) return (r[k] as unknown[]).map(asRaw);
  }
  return [];
}
function oneOf(data: unknown, ...keys: string[]): Raw {
  const r = asRaw(data);
  for (const k of keys) if (r[k] && typeof r[k] === "object") return asRaw(r[k]);
  return r;
}
function progress100(v: unknown): number {
  const n = num(v, 0);
  const pct = n > 0 && n <= 1 ? n * 100 : n;
  return Math.max(0, Math.min(100, Math.round(pct)));
}
function stringList(v: unknown): string[] {
  if (Array.isArray(v)) return v.map((x) => str(asRaw(x).name ?? asRaw(x).email ?? x)).filter(Boolean);
  if (typeof v === "string") return v.split(/[,;\n]/).map((s) => s.trim()).filter(Boolean);
  return [];
}

export function normalizeTaskStatus(v: unknown): TaskStatus {
  const s = str(v, "todo").toLowerCase().replace(/[\s-]+/g, "_");
  if (["in_progress", "doing", "started", "wip"].includes(s)) return "in_progress";
  if (["review", "in_review", "checking"].includes(s)) return "review";
  if (["done", "completed", "complete", "closed"].includes(s)) return "done";
  return "todo";
}

function toTask(r: Raw): Task {
  return {
    id: str(pick(r, "id")),
    title: str(pick(r, "title", "name"), "Untitled task"),
    description: str(pick(r, "description", "notes", "detail")),
    status: normalizeTaskStatus(pick(r, "status", "column", "state")),
    priority: str(pick(r, "priority"), "normal").toLowerCase(),
    type: str(pick(r, "type", "kind", "category"), "Task"),
    assignee: str(pick(r, "assignee", "owner", "assigned_to")),
    due_date: str(pick(r, "due_date", "due", "deadline")) || null,
    client: str(pick(r, "client", "customer")),
    goal_id: str(pick(r, "goal_id", "goal")) || null,
    meeting_id: str(pick(r, "meeting_id", "meeting")) || null,
    file_id: str(pick(r, "file_id", "document_id")) || null,
    created_at: (pick(r, "created_at") as string | number) ?? null,
    updated_at: (pick(r, "updated_at") as string | number) ?? null,
  };
}

function toGoal(r: Raw): Goal {
  const milestones = listOf(r.milestones ?? [], "milestones").map((m, i) => ({
    id: str(pick(m, "id"), String(i)),
    title: str(pick(m, "title", "name", "text"), "Milestone"),
    done: bool(pick(m, "done", "completed", "checked")),
    due_date: str(pick(m, "due_date", "due")) || null,
  }));
  const activityRaw = r.activity ?? r.history ?? r.updates ?? [];
  return {
    id: str(pick(r, "id")),
    title: str(pick(r, "title", "name"), "Untitled goal"),
    description: str(pick(r, "description", "detail")),
    category: str(pick(r, "category", "type"), "Something else"),
    status: str(pick(r, "status", "state"), "active").toLowerCase(),
    status_note: str(pick(r, "status_note", "note", "latest_update", "update")),
    progress: progress100(pick(r, "progress", "percent", "completion")),
    due_date: str(pick(r, "due_date", "due", "target_date", "deadline")) || null,
    owner: str(pick(r, "owner", "assignee")),
    space: str(pick(r, "space", "space_name", "space_id")),
    project: str(pick(r, "project", "project_name")),
    tracking: bool(pick(r, "tracking", "tracked"), true),
    milestones,
    tasks: listOf(r.tasks ?? [], "tasks").map(toTask),
    activity: (Array.isArray(activityRaw) ? activityRaw : []).map((a) => {
      const ar = asRaw(a);
      return {
        id: str(pick(ar, "id")) || undefined,
        text: typeof a === "string" ? a : str(pick(ar, "text", "note", "message", "title")),
        created_at: (pick(ar, "created_at", "at", "date") as string | number) ?? null,
      };
    }).filter((a) => a.text),
    file_id: str(pick(r, "file_id", "document_id")) || null,
    created_at: (pick(r, "created_at") as string | number) ?? null,
    updated_at: (pick(r, "updated_at") as string | number) ?? null,
  };
}

function toMeeting(r: Raw): Meeting {
  const actions = r.action_items ?? r.actions ?? r.actionItems ?? [];
  return {
    id: str(pick(r, "id")),
    title: str(pick(r, "title", "name", "subject"), "Untitled meeting"),
    starts_at: str(pick(r, "starts_at", "start", "start_at", "date", "when", "time")) || null,
    ends_at: str(pick(r, "ends_at", "end", "end_at")) || null,
    location: str(pick(r, "location", "place", "room")),
    attendees: stringList(r.attendees ?? r.people ?? r.guests),
    agenda: str(pick(r, "agenda")),
    notes: str(pick(r, "notes", "minutes", "description")),
    reminder_minutes:
      pick(r, "reminder_minutes", "reminder") === undefined
        ? null
        : num(pick(r, "reminder_minutes", "reminder")),
    action_items: (Array.isArray(actions) ? actions : []).map((a) => {
      const ar = asRaw(a);
      return {
        id: str(pick(ar, "id")) || undefined,
        text: typeof a === "string" ? a : str(pick(ar, "text", "title", "name")),
        assignee: str(pick(ar, "assignee", "owner")),
        due_date: str(pick(ar, "due_date", "due")) || null,
        done: bool(pick(ar, "done", "completed")),
        task_id: str(pick(ar, "task_id")) || null,
      };
    }).filter((a) => a.text),
    client: str(pick(r, "client", "customer")),
    goal_id: str(pick(r, "goal_id", "goal")) || null,
    file_id: str(pick(r, "file_id", "document_id")) || null,
    created_at: (pick(r, "created_at") as string | number) ?? null,
    updated_at: (pick(r, "updated_at") as string | number) ?? null,
  };
}

function toSales(r: Raw): SalesEntry {
  return {
    id: str(pick(r, "id")),
    date: str(pick(r, "date", "sold_at", "created_at")) || null,
    client: str(pick(r, "client", "customer", "company")),
    item: str(pick(r, "item", "product", "service", "title", "description")),
    amount: num(pick(r, "amount", "value", "total", "price")),
    currency: str(pick(r, "currency"), ""),
    status: str(pick(r, "status", "state"), "pending").toLowerCase(),
    salesperson: str(pick(r, "salesperson", "owner", "sold_by", "assignee")),
    document_id: str(pick(r, "document_id", "doc_id")) || null,
    file_id: str(pick(r, "file_id")) || null,
    notes: str(pick(r, "notes", "note")),
    created_at: (pick(r, "created_at") as string | number) ?? null,
  };
}

function toDraft(r: Raw): EmailDraft {
  return {
    id: str(pick(r, "id")),
    to: str(pick(r, "to", "recipient", "recipients")),
    cc: str(pick(r, "cc")),
    subject: str(pick(r, "subject", "title")),
    body: str(pick(r, "body", "text", "content")),
    status: str(pick(r, "status", "state"), "draft").toLowerCase(),
    template_id: str(pick(r, "template_id")) || null,
    created_at: (pick(r, "created_at") as string | number) ?? null,
    updated_at: (pick(r, "updated_at") as string | number) ?? null,
  };
}

function toTemplate(r: Raw): EmailTemplate {
  return {
    id: str(pick(r, "id")),
    name: str(pick(r, "name", "title"), "Template"),
    subject: str(pick(r, "subject")),
    body: str(pick(r, "body", "text", "content")),
    category: str(pick(r, "category")),
  };
}

function totalsList(v: unknown): { label: string; total: number; count: number }[] {
  if (Array.isArray(v)) {
    return v.map((x) => {
      const r = asRaw(x);
      return {
        label: str(pick(r, "label", "name", "status", "salesperson", "month", "key"), "—"),
        total: num(pick(r, "total", "amount", "value")),
        count: num(pick(r, "count", "entries")),
      };
    });
  }
  if (v && typeof v === "object") {
    return Object.entries(v as Raw).map(([label, val]) => {
      const r = asRaw(val);
      return typeof val === "number"
        ? { label, total: val, count: 0 }
        : { label, total: num(pick(r, "total", "amount")), count: num(pick(r, "count")) };
    });
  }
  return [];
}

// -- API ---------------------------------------------------------------

export const office = {
  dashboard: async (): Promise<OfficeDashboard> => {
    const data = await request<unknown>("GET", "/office/dashboard");
    const r = oneOf(data, "dashboard");
    const sales = asRaw(r.sales_this_month ?? r.sales ?? {});
    const counts: Record<string, number> = {};
    for (const [k, v] of Object.entries(asRaw(r.counts))) counts[k] = num(v);
    return {
      today_meetings: listOf(r.today_meetings ?? r.meetings_today ?? r.meetings ?? [], "meetings").map(toMeeting),
      today_tasks: listOf(r.today_tasks ?? r.tasks_today ?? r.tasks ?? [], "tasks").map(toTask),
      overdue_tasks: listOf(r.overdue_tasks ?? r.overdue ?? [], "tasks").map(toTask),
      goals: listOf(r.goals ?? r.tracking_goals ?? [], "goals").map(toGoal),
      sales_this_month_total: num(pick(sales, "total", "amount") ?? r.sales_this_month_total),
      sales_this_month_count: num(pick(sales, "count", "entries") ?? r.sales_this_month_count),
      sales_currency: str(pick(sales, "currency") ?? r.sales_currency ?? r.currency),
      counts,
    };
  },

  // Goals
  listGoals: async (): Promise<Goal[]> =>
    listOf(await request("GET", "/office/goals"), "goals").map(toGoal),
  createGoal: async (body: Record<string, unknown>): Promise<Goal> =>
    toGoal(oneOf(await request("POST", "/office/goals", body), "goal")),
  updateGoal: (id: string, patch: Record<string, unknown>) =>
    request("POST", "/office/goals/update", { id, ...patch }),
  deleteGoal: (id: string) => request("POST", "/office/goals/delete", { id }),
  completeGoal: (id: string) => request("POST", "/office/goals/complete", { id }),
  archiveGoal: (id: string) => request("POST", "/office/goals/archive", { id }),
  addMilestone: (goalId: string, title: string, dueDate?: string) =>
    request("POST", "/office/goals/milestone", {
      goal_id: goalId, id: goalId, title, due_date: dueDate || null,
    }),
  toggleMilestone: (goalId: string, milestoneId: string, done: boolean) =>
    request("POST", "/office/goals/milestone-toggle", {
      goal_id: goalId, id: goalId, milestone_id: milestoneId, done,
    }),
  /** Agent help: ask the sidecar to draft a plan for a goal. The reply
   * may carry plan text and/or suggested milestones. */
  planGoal: async (id: string, prompt?: string): Promise<{ plan: string; milestones: string[] }> => {
    const data = await request<unknown>("POST", "/office/goals/plan", { id, goal_id: id, prompt: prompt || "" });
    const r = oneOf(data, "plan_result", "result");
    const ms = r.milestones ?? r.steps ?? [];
    return {
      plan: str(pick(r, "plan", "text", "reply", "message", "draft")),
      milestones: (Array.isArray(ms) ? ms : []).map((m) =>
        typeof m === "string" ? m : str(pick(asRaw(m), "title", "text", "name")),
      ).filter(Boolean),
    };
  },

  // Board + tasks
  board: async (): Promise<Record<TaskStatus, Task[]>> => {
    const data = await request<unknown>("GET", "/office/board");
    const r = oneOf(data, "board", "columns");
    const cols: Record<TaskStatus, Task[]> = { todo: [], in_progress: [], review: [], done: [] };
    const flat = listOf(data, "tasks", "cards");
    if (flat.length) {
      for (const t of flat.map(toTask)) cols[t.status].push(t);
      return cols;
    }
    const aliases: [TaskStatus, string[]][] = [
      ["todo", ["todo", "to_do", "backlog"]],
      ["in_progress", ["in_progress", "doing", "inprogress"]],
      ["review", ["review", "in_review"]],
      ["done", ["done", "completed"]],
    ];
    for (const [status, keys] of aliases) {
      for (const k of keys) {
        if (Array.isArray(r[k])) cols[status] = (r[k] as unknown[]).map((x) => toTask(asRaw(x)));
      }
    }
    return cols;
  },
  listTasks: async (): Promise<Task[]> =>
    listOf(await request("GET", "/office/tasks"), "tasks").map(toTask),
  createTask: async (body: Record<string, unknown>): Promise<Task> =>
    toTask(oneOf(await request("POST", "/office/tasks", body), "task")),
  updateTask: (id: string, patch: Record<string, unknown>) =>
    request("POST", "/office/tasks/update", { id, ...patch }),
  moveTask: (id: string, status: TaskStatus) =>
    request("POST", "/office/tasks/move", { id, status, column: status }),
  deleteTask: (id: string) => request("POST", "/office/tasks/delete", { id }),

  // Meetings
  listMeetings: async (): Promise<Meeting[]> =>
    listOf(await request("GET", "/office/meetings"), "meetings").map(toMeeting),
  createMeeting: async (body: Record<string, unknown>): Promise<Meeting> =>
    toMeeting(oneOf(await request("POST", "/office/meetings", body), "meeting")),
  updateMeeting: (id: string, patch: Record<string, unknown>) =>
    request("POST", "/office/meetings/update", { id, ...patch }),
  deleteMeeting: (id: string) => request("POST", "/office/meetings/delete", { id }),
  actionToTask: (meetingId: string, action: MeetingActionItem) =>
    request("POST", "/office/meetings/action-task", {
      meeting_id: meetingId, id: meetingId,
      action_id: action.id || null, text: action.text, title: action.text,
      assignee: action.assignee || "", due_date: action.due_date || null,
    }),
  minutes: async (id: string): Promise<{ markdown: string; filename: string }> => {
    const data = await request<unknown>("GET", `/office/meetings/minutes?id=${encodeURIComponent(id)}`);
    if (typeof data === "string") return { markdown: data, filename: "meeting-minutes.md" };
    const r = asRaw(data);
    return {
      markdown: str(pick(r, "markdown", "minutes", "text", "content")),
      filename: str(pick(r, "filename"), "meeting-minutes.md"),
    };
  },

  // Sales
  listSales: async (): Promise<SalesEntry[]> =>
    listOf(await request("GET", "/office/sales"), "sales", "entries").map(toSales),
  createSale: async (body: Record<string, unknown>): Promise<SalesEntry> =>
    toSales(oneOf(await request("POST", "/office/sales", body), "sale", "entry")),
  updateSale: (id: string, patch: Record<string, unknown>) =>
    request("POST", "/office/sales/update", { id, ...patch }),
  deleteSale: (id: string) => request("POST", "/office/sales/delete", { id }),
  salesReport: async (month: string): Promise<SalesReport> => {
    const data = await request<unknown>(
      "GET", `/office/sales/report${month ? `?month=${encodeURIComponent(month)}` : ""}`,
    );
    const r = oneOf(data, "report");
    return {
      month: str(pick(r, "month"), month),
      total: num(pick(r, "total", "amount")),
      count: num(pick(r, "count", "entries_count")),
      currency: str(pick(r, "currency")),
      by_status: totalsList(r.by_status ?? r.status_totals),
      by_salesperson: totalsList(r.by_salesperson ?? r.salesperson_totals),
      by_month: totalsList(r.by_month ?? r.monthly ?? r.months),
      entries: listOf(r.entries ?? r.sales ?? [], "entries").map(toSales),
    };
  },
  salesCsv: async (): Promise<{ csv: string; filename: string }> => {
    const data = await request<unknown>("GET", "/office/sales/csv");
    if (typeof data === "string") return { csv: data, filename: "sales.csv" };
    const r = asRaw(data);
    return { csv: str(pick(r, "csv", "text", "content")), filename: str(pick(r, "filename"), "sales.csv") };
  },

  // Email centre
  listDrafts: async (): Promise<EmailDraft[]> =>
    listOf(await request("GET", "/office/email/drafts"), "drafts").map(toDraft),
  createDraft: async (body: Record<string, unknown>): Promise<EmailDraft> =>
    toDraft(oneOf(await request("POST", "/office/email/drafts", body), "draft")),
  updateDraft: (id: string, patch: Record<string, unknown>) =>
    request("POST", "/office/email/drafts/update", { id, ...patch }),
  deleteDraft: (id: string) => request("POST", "/office/email/drafts/delete", { id }),
  sendDraft: (id: string) => request<{ ok?: boolean; message?: string }>("POST", "/office/email/drafts/send", { id }),
  aiDraft: async (prompt: string, draftId?: string): Promise<{ subject: string; body: string }> => {
    const data = await request<unknown>("POST", "/office/email/drafts/ai", {
      prompt, id: draftId || null, draft_id: draftId || null,
    });
    const r = oneOf(data, "draft", "result");
    return {
      subject: str(pick(r, "subject", "title")),
      body: str(pick(r, "body", "text", "reply", "draft", "content")),
    };
  },
  listTemplates: async (): Promise<EmailTemplate[]> =>
    listOf(await request("GET", "/office/email/templates"), "templates").map(toTemplate),
  updateTemplate: (id: string, patch: Record<string, unknown>) =>
    request("POST", "/office/email/templates/update", { id, ...patch }),
  eml: async (id: string): Promise<{ eml: string; filename: string }> => {
    const data = await request<unknown>("GET", `/office/email/eml?id=${encodeURIComponent(id)}`);
    if (typeof data === "string") return { eml: data, filename: "email.eml" };
    const r = asRaw(data);
    return { eml: str(pick(r, "eml", "text", "content")), filename: str(pick(r, "filename"), "email.eml") };
  },
  emailSettings: async (): Promise<EmailSettings> => {
    const data = await request<unknown>("GET", "/office/email/settings");
    const r = oneOf(data, "settings");
    const smtp = asRaw(r.smtp ?? {});
    const imap = asRaw(r.imap ?? {});
    const g = (...keys: string[]) => pick(r, ...keys);
    return {
      smtp_host: str(g("smtp_host") ?? smtp.host),
      smtp_port: (g("smtp_port") ?? smtp.port) === undefined ? null : num(g("smtp_port") ?? smtp.port),
      smtp_user: str(g("smtp_user", "smtp_username") ?? smtp.user ?? smtp.username),
      smtp_from: str(g("smtp_from", "from_address", "from") ?? smtp.from),
      smtp_use_tls: bool(g("smtp_use_tls", "smtp_tls") ?? smtp.use_tls ?? smtp.tls, true),
      imap_host: str(g("imap_host") ?? imap.host),
      imap_port: (g("imap_port") ?? imap.port) === undefined ? null : num(g("imap_port") ?? imap.port),
      imap_user: str(g("imap_user", "imap_username") ?? imap.user ?? imap.username),
      imap_use_ssl: bool(g("imap_use_ssl", "imap_ssl") ?? imap.use_ssl ?? imap.ssl, true),
      smtp_password_set: bool(g("smtp_password_set", "has_smtp_password") ?? smtp.password_set),
      imap_password_set: bool(g("imap_password_set", "has_imap_password") ?? imap.password_set),
      configured: bool(g("configured", "smtp_configured")),
      inbox_configured: bool(g("inbox_configured", "imap_configured")),
    };
  },
  /** Passwords are write-only: sent once when typed, never read back. */
  saveEmailSettings: (body: Record<string, unknown>) =>
    request("POST", "/office/email/settings", body),
  testEmail: async (): Promise<string> => {
    const data = await request<unknown>("POST", "/office/email/test", {});
    const r = asRaw(data);
    return str(pick(r, "message", "detail", "result"), "Connection looks good.");
  },
  inbox: async (): Promise<InboxMessage[]> =>
    listOf(await request("GET", "/office/email/inbox"), "messages", "inbox", "emails").map((r) => ({
      id: str(pick(r, "id", "uid")),
      from: str(pick(r, "from", "sender")),
      subject: str(pick(r, "subject", "title"), "(no subject)"),
      date: str(pick(r, "date", "received_at")) || null,
      preview: str(pick(r, "preview", "snippet", "body")),
      unread: bool(pick(r, "unread")),
    })),

  // Files
  listFiles: async (): Promise<OfficeFile[]> =>
    listOf(await request("GET", "/office/files"), "files", "items").map((r) => ({
      id: str(pick(r, "id")),
      title: str(pick(r, "title", "name", "filename"), "File"),
      filename: str(pick(r, "filename", "name")),
      kind: str(pick(r, "kind", "type"), "document"),
      size: pick(r, "size") === undefined ? null : num(pick(r, "size")),
      source: str(pick(r, "source")),
      space_id: str(pick(r, "space_id")) || null,
      created_at: (pick(r, "created_at") as string | number) ?? null,
      linked_to: str(pick(r, "linked_to", "link", "linked")),
    })),
};

export const GOAL_CATEGORIES = [
  "Sales", "Meetings", "Projects", "Finance", "Clients", "Team",
  "Productivity", "Something else",
] as const;

export const TASK_COLUMNS: { status: TaskStatus; label: string }[] = [
  { status: "todo", label: "To do" },
  { status: "in_progress", label: "In progress" },
  { status: "review", label: "Review" },
  { status: "done", label: "Done" },
];
