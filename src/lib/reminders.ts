/**
 * Client for LocalBotz Reminders (sidecar routes under
 * /office/reminders). Webginet Team original.
 *
 * Contract:
 *   GET  /office/reminders?filter=today|overdue|upcoming|done|all
 *   POST /office/reminders            create
 *   POST /office/reminders/update     { id, ...fields }
 *   POST /office/reminders/delete     { id }
 *   POST /office/reminders/done       { id, done }
 *   POST /office/reminders/snooze     { id, preset: "10m"|"1h"|"tomorrow" }
 *   POST /office/reminders/quick-add  { text }   (natural language)
 *   GET  /office/reminders/due        due now (for the bell/badge)
 *   GET  /office/reminders/settings
 *   POST /office/reminders/settings   { ...settings }
 *   POST /office/reminders/sync-auto  make auto reminders from office items
 *
 * Responses are normalised here (bare array or { reminders: [...] },
 * remind_at/due_at, done/status, …) so pages can rely on one shape,
 * the same approach as lib/office.ts.
 */
import { request } from "./sidecar";

export type ReminderFilter = "today" | "overdue" | "upcoming" | "done" | "all";
export type SnoozePreset = "10m" | "1h" | "tomorrow";
export type ReminderRepeat =
  | "none" | "daily" | "weekdays" | "weekly" | "monthly" | "yearly" | string;
export type ReminderPriority = "low" | "normal" | "high" | "urgent" | string;

export interface Reminder {
  id: string;
  title: string;
  note: string;
  /** ISO date-time the reminder fires. */
  remind_at: string | null;
  repeat: ReminderRepeat;
  priority: ReminderPriority;
  /** e.g. "task" | "meeting" | "goal" | "sale" | "file" | "" */
  linked_type: string;
  linked_id: string;
  client: string;
  done: boolean;
  done_at: string | null;
  snoozed_until: string | null;
  /** "manual" | "quick" | "auto" | … — "auto" rows come from sync-auto. */
  source: string;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface ReminderInput {
  title: string;
  note?: string;
  remind_at: string | null;
  repeat?: ReminderRepeat;
  priority?: ReminderPriority;
  linked_type?: string;
  linked_id?: string;
  client?: string;
}

/**
 * Reminder settings. Known keys are typed; any extra boolean keys the
 * sidecar returns (new auto-reminder switches) are preserved as-is so
 * the page can show a toggle for them and saving never drops them.
 */
export interface ReminderSettings {
  sound_enabled: boolean;
  auto_tasks: boolean;
  auto_meetings: boolean;
  auto_goals: boolean;
  [key: string]: unknown;
}

export const SNOOZE_PRESETS: { id: SnoozePreset; label: string }[] = [
  { id: "10m", label: "10 min" },
  { id: "1h", label: "1 hour" },
  { id: "tomorrow", label: "Tomorrow" },
];

export const REPEAT_OPTIONS: { id: string; label: string }[] = [
  { id: "none", label: "Does not repeat" },
  { id: "daily", label: "Every day" },
  { id: "weekdays", label: "Weekdays (Mon–Fri)" },
  { id: "weekly", label: "Every week" },
  { id: "monthly", label: "Every month" },
  { id: "yearly", label: "Every year" },
];

export const LINKED_TYPES: { id: string; label: string }[] = [
  { id: "", label: "Nothing" },
  { id: "task", label: "Task" },
  { id: "meeting", label: "Meeting" },
  { id: "goal", label: "Goal" },
  { id: "sale", label: "Sale" },
  { id: "file", label: "File" },
  { id: "other", label: "Something else" },
];

// -- normalisation helpers (mirrors lib/office.ts) --------------------

type Raw = Record<string, unknown>;

function asRaw(v: unknown): Raw {
  return v && typeof v === "object" ? (v as Raw) : {};
}
function str(v: unknown, fallback = ""): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return fallback;
}
function bool(v: unknown, fallback = false): boolean {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v !== 0;
  if (typeof v === "string")
    return ["true", "yes", "1", "done", "completed"].includes(v.toLowerCase());
  return fallback;
}
function pick(r: Raw, ...keys: string[]): unknown {
  for (const k of keys)
    if (r[k] !== undefined && r[k] !== null && r[k] !== "") return r[k];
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
  for (const k of keys)
    if (r[k] && typeof r[k] === "object") return asRaw(r[k]);
  return r;
}

export function toReminder(r: Raw): Reminder {
  const status = str(pick(r, "status", "state")).toLowerCase();
  return {
    id: str(pick(r, "id")),
    title: str(pick(r, "title", "name", "text"), "Reminder"),
    note: str(pick(r, "note", "notes", "description", "detail")),
    remind_at:
      str(pick(r, "remind_at", "due_at", "due_date", "when", "at", "time")) ||
      null,
    repeat: str(pick(r, "repeat", "recurrence"), "none").toLowerCase(),
    priority: str(pick(r, "priority"), "normal").toLowerCase(),
    linked_type: str(pick(r, "linked_type", "link_type", "type")).toLowerCase(),
    linked_id: str(pick(r, "linked_id", "link_id")),
    client: str(pick(r, "client", "customer")),
    done: bool(pick(r, "done", "completed")) ||
      ["done", "completed", "complete", "closed"].includes(status),
    done_at: str(pick(r, "done_at", "completed_at")) || null,
    snoozed_until: str(pick(r, "snoozed_until", "snooze_until")) || null,
    source: str(pick(r, "source", "origin"), "manual").toLowerCase(),
    created_at: (pick(r, "created_at") as string | number) ?? null,
    updated_at: (pick(r, "updated_at") as string | number) ?? null,
  };
}

function toSettings(data: unknown): ReminderSettings {
  const r = oneOf(data, "settings");
  const out: ReminderSettings = {
    ...r,
    sound_enabled: bool(pick(r, "sound_enabled", "sound", "play_sound")),
    auto_tasks: bool(pick(r, "auto_tasks", "tasks")),
    auto_meetings: bool(pick(r, "auto_meetings", "meetings")),
    auto_goals: bool(pick(r, "auto_goals", "goals")),
  };
  return out;
}

function bodyOf(input: ReminderInput): Record<string, unknown> {
  return {
    title: input.title.trim(),
    note: input.note ?? "",
    // remind_at is canonical; due_at is sent as an alias, the same
    // belt-and-braces approach office.ts uses for task moves.
    remind_at: input.remind_at,
    due_at: input.remind_at,
    repeat: input.repeat ?? "none",
    priority: input.priority ?? "normal",
    linked_type: input.linked_type ?? "",
    linked_id: input.linked_id ?? "",
    client: input.client ?? "",
  };
}

// -- API ---------------------------------------------------------------

export const reminders = {
  list: async (filter: ReminderFilter = "all"): Promise<Reminder[]> =>
    listOf(
      await request("GET", `/office/reminders?filter=${filter}`),
      "reminders",
    ).map(toReminder),

  create: async (input: ReminderInput): Promise<Reminder> =>
    toReminder(
      oneOf(await request("POST", "/office/reminders", bodyOf(input)), "reminder"),
    ),

  update: async (id: string, input: ReminderInput): Promise<Reminder> =>
    toReminder(
      oneOf(
        await request("POST", "/office/reminders/update", { id, ...bodyOf(input) }),
        "reminder",
      ),
    ),

  delete: (id: string) => request("POST", "/office/reminders/delete", { id }),

  /** done=false re-opens a finished reminder. */
  setDone: (id: string, done: boolean) =>
    request("POST", "/office/reminders/done", { id, done }),

  snooze: (id: string, preset: SnoozePreset) =>
    request("POST", "/office/reminders/snooze", { id, preset }),

  /** Natural language, e.g. "remind me tomorrow 10am to call client". */
  quickAdd: async (text: string): Promise<Reminder> =>
    toReminder(
      oneOf(
        await request("POST", "/office/reminders/quick-add", { text }),
        "reminder",
      ),
    ),

  /** Reminders due now and not done — drives the bell badge/toasts. */
  due: async (): Promise<Reminder[]> =>
    listOf(await request("GET", "/office/reminders/due"), "reminders", "due")
      .map(toReminder)
      .filter((r) => !r.done),

  settings: async (): Promise<ReminderSettings> =>
    toSettings(await request("GET", "/office/reminders/settings")),

  saveSettings: async (
    settings: ReminderSettings,
  ): Promise<ReminderSettings> => {
    // Send the sound switch under both names so either backend
    // spelling picks it up; every other key goes back untouched.
    const body = { ...settings, sound: settings.sound_enabled };
    return toSettings(
      await request("POST", "/office/reminders/settings", body),
    );
  },

  /** Ask the sidecar to create/refresh auto reminders (tasks,
   * meetings, goals…). Returns a human message when it sends one. */
  syncAuto: async (): Promise<string> => {
    const data = await request<unknown>("POST", "/office/reminders/sync-auto", {});
    const r = asRaw(data);
    const msg = str(pick(r, "message", "detail", "result"));
    if (msg) return msg;
    const made = pick(r, "created", "added", "synced", "count");
    if (typeof made === "number")
      return made === 0
        ? "Auto reminders are up to date. Nothing new to add."
        : `Auto reminders updated (${made} new).`;
    return "Auto reminders updated.";
  },
};

/** True when this reminder is due now (or past) and not done. */
export function isDueNow(r: Reminder, now = new Date()): boolean {
  if (r.done || !r.remind_at) return false;
  const t = new Date(r.remind_at).getTime();
  return Number.isFinite(t) && t <= now.getTime();
}
