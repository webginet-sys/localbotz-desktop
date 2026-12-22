/**
 * Client for LocalBotz Feed & Ideas (sidecar routes /feed and /ideas).
 *
 * Contract:
 *   GET  /feed                          today's feed items
 *   POST /feed/generate                 make a fresh feed now
 *   POST /feed/dismiss                  { id }
 *   POST /feed/save-task                { id }  -> creates a task
 *   POST /feed/save-goal                { id }  -> creates a goal
 *   POST /feed/save-notebook            { id }  -> saves a notebook note
 *   GET  /feed/preferences
 *   POST /feed/preferences              { ...preferences }
 *   GET  /feed/rss                      list RSS sources
 *   POST /feed/rss                      { url, name, category } add one
 *   POST /feed/rss/delete               { id }
 *   POST /feed/rss/refresh              { id? }  (no id = refresh all)
 *
 *   GET  /ideas
 *   POST /ideas/generate                { prompt } brainstorm new ideas
 *   POST /ideas/create                  { title, category } quick-add
 *   POST /ideas/save                    { id }
 *   POST /ideas/dismiss                 { id }
 *   POST /ideas/more                    { id }  more ideas like this one
 *   POST /ideas/run                     { id }  start working on it
 *
 * Responses are normalised here (bare array or { items: [...] },
 * headline/title, why/rationale, steps as list or text, …) so the
 * pages can rely on one shape, the same approach as lib/reminders.ts.
 * Each item carries an `origin` ("ai" | "fallback" | "rss" | …) so
 * the UI can honestly label AI-made picks vs basic fallback picks.
 */
import { request } from "./sidecar";

// -- types -------------------------------------------------------------

export interface FeedItem {
  id: string;
  headline: string;
  summary: string;
  /** Where it came from, e.g. a site or feed name. */
  source: string;
  url: string;
  category: string;
  published_at: string | number | null;
  /** "ai" | "fallback" | "rss" | … — drives the AI/fallback label. */
  origin: string;
}

export interface FeedList {
  items: FeedItem[];
  /** How the whole list was made, when the sidecar says so. */
  generatedBy: string;
  generatedAt: string | number | null;
  message: string;
}

/**
 * Feed preferences. Known keys are typed; any extra keys the sidecar
 * returns are preserved as-is so saving never drops them.
 */
export interface FeedPreferences {
  include_topics: string[];
  avoid_topics: string[];
  quiet_hours_enabled: boolean;
  /** "HH:MM" 24-hour. */
  quiet_hours_start: string;
  quiet_hours_end: string;
  /** Make the feed automatically on a schedule. */
  schedule_enabled: boolean;
  schedule_morning: boolean;
  schedule_evening: boolean;
  /** "HH:MM" 24-hour, for the scheduled run. */
  schedule_time: string;
  [key: string]: unknown;
}

export const DEFAULT_FEED_PREFERENCES: FeedPreferences = {
  include_topics: [],
  avoid_topics: [],
  quiet_hours_enabled: false,
  quiet_hours_start: "22:00",
  quiet_hours_end: "07:00",
  schedule_enabled: false,
  schedule_morning: true,
  schedule_evening: false,
  schedule_time: "08:00",
};

export interface RssFeed {
  id: string;
  name: string;
  url: string;
  category: string;
  last_refreshed_at: string | number | null;
  error: string;
}

export interface Idea {
  id: string;
  title: string;
  /** Why this idea is worth doing. */
  why: string;
  /** Simple label, e.g. "Low", "Medium", "2/5". "" when unknown. */
  effort: string;
  impact: string;
  steps: string[];
  category: string;
  saved: boolean;
  status: string;
  /** "ai" | "fallback" | "manual" | … */
  origin: string;
  created_at: string | number | null;
}

export interface IdeaList {
  ideas: Idea[];
  generatedBy: string;
  message: string;
}

/** Result of an action (save/run/…): a human message when the
 * sidecar sends one, plus a session id when Run opened a chat. */
export interface ActionResult {
  message: string;
  sessionId: string;
}

// -- normalisation helpers (mirrors lib/reminders.ts) ------------------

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
    return ["true", "yes", "1", "on", "saved", "done"].includes(v.toLowerCase());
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
function strList(v: unknown): string[] {
  if (Array.isArray(v))
    return v.map((x) => str(x).trim()).filter(Boolean);
  if (typeof v === "string")
    return v.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
  return [];
}
function originOf(r: Raw): string {
  const o = str(
    pick(r, "origin", "generated_by", "source_type", "mode", "kind"),
  ).toLowerCase();
  if (o) return o;
  if (bool(pick(r, "is_ai", "ai_generated", "ai"))) return "ai";
  if (bool(pick(r, "is_fallback", "fallback"))) return "fallback";
  return "";
}
function timeOf(r: Raw, ...keys: string[]): string | number | null {
  const v = pick(r, ...keys);
  return typeof v === "string" || typeof v === "number" ? v : null;
}

/** Honest label for how an item was made. "" = do not show a label. */
export function originLabel(origin: string): string {
  const o = origin.toLowerCase();
  if (!o) return "";
  if (o.includes("fallback") || o.includes("template") || o.includes("basic"))
    return "Basic pick (no AI)";
  if (o.includes("rss")) return "From your RSS";
  if (o.includes("manual") || o.includes("user")) return "Added by you";
  if (o.includes("ai") || o.includes("model") || o.includes("llm"))
    return "Made by AI";
  return "";
}

export function toFeedItem(r: Raw): FeedItem {
  return {
    id: str(pick(r, "id")),
    headline: str(pick(r, "headline", "title", "name"), "Untitled"),
    summary: str(pick(r, "summary", "description", "body", "text", "detail")),
    source: str(pick(r, "source", "source_name", "site", "publisher", "feed")),
    url: str(pick(r, "url", "link", "href")),
    category: str(pick(r, "category", "topic", "tag")),
    published_at: timeOf(
      r, "published_at", "time", "created_at", "date", "timestamp", "at",
    ),
    origin: originOf(r),
  };
}

function toFeedList(data: unknown): FeedList {
  const r = asRaw(data);
  const generatedBy = originOf(r);
  const items = listOf(data, "feed", "stories", "cards").map(toFeedItem);
  // A list-level origin applies to items that do not carry their own.
  for (const it of items) if (!it.origin) it.origin = generatedBy;
  return {
    items,
    generatedBy,
    generatedAt: timeOf(r, "generated_at", "updated_at", "created_at"),
    message: str(pick(r, "message", "detail", "note")),
  };
}

function toPreferences(data: unknown): FeedPreferences {
  const r = oneOf(data, "preferences", "prefs", "settings");
  const quiet = asRaw(pick(r, "quiet_hours"));
  const scheduleRaw = pick(r, "schedule");
  const schedule = asRaw(scheduleRaw);
  const time = (v: unknown, fallback: string) => {
    const s = str(v);
    return /^\d{1,2}:\d{2}/.test(s) ? s.slice(0, 5).padStart(5, "0") : fallback;
  };
  return {
    ...r,
    include_topics: strList(
      pick(r, "include_topics", "topics_include", "interests", "topics", "include"),
    ),
    avoid_topics: strList(
      pick(r, "avoid_topics", "topics_avoid", "excluded_topics", "avoid"),
    ),
    quiet_hours_enabled: bool(
      pick(r, "quiet_hours_enabled") ?? pick(quiet, "enabled"),
    ),
    quiet_hours_start: time(
      pick(r, "quiet_hours_start", "quiet_start") ?? pick(quiet, "start", "from"),
      DEFAULT_FEED_PREFERENCES.quiet_hours_start,
    ),
    quiet_hours_end: time(
      pick(r, "quiet_hours_end", "quiet_end") ?? pick(quiet, "end", "to", "until"),
      DEFAULT_FEED_PREFERENCES.quiet_hours_end,
    ),
    schedule_enabled: bool(
      pick(r, "schedule_enabled", "auto_generate", "enabled") ??
        pick(schedule, "enabled") ??
        (typeof scheduleRaw === "boolean" ? scheduleRaw : undefined),
    ),
    schedule_morning: bool(
      pick(r, "schedule_morning", "morning_enabled", "morning") ??
        pick(schedule, "morning"),
      DEFAULT_FEED_PREFERENCES.schedule_morning,
    ),
    schedule_evening: bool(
      pick(r, "schedule_evening", "evening_enabled", "evening") ??
        pick(schedule, "evening"),
    ),
    schedule_time: time(
      pick(r, "schedule_time", "time") ?? pick(schedule, "time"),
      DEFAULT_FEED_PREFERENCES.schedule_time,
    ),
  };
}

export function toRssFeed(r: Raw): RssFeed {
  const url = str(pick(r, "url", "link", "href"));
  return {
    id: str(pick(r, "id")) || url,
    name: str(pick(r, "name", "title"), url),
    url,
    category: str(pick(r, "category", "topic")),
    last_refreshed_at: timeOf(
      r, "last_refreshed_at", "refreshed_at", "last_fetched_at", "updated_at",
    ),
    error: str(pick(r, "error", "last_error")),
  };
}

function levelLabel(v: unknown): string {
  if (typeof v === "number")
    return v >= 0 && v <= 5 ? `${v}/5` : String(v);
  const s = str(v).trim();
  if (!s) return "";
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function stepsOf(v: unknown): string[] {
  if (Array.isArray(v))
    return v
      .map((x) =>
        typeof x === "string"
          ? x.trim()
          : str(pick(asRaw(x), "title", "text", "step", "name")).trim(),
      )
      .filter(Boolean);
  if (typeof v === "string")
    return v
      .split(/\n+/)
      .map((x) => x.replace(/^\s*(?:[-*•]|\d+[.)])\s*/, "").trim())
      .filter(Boolean);
  return [];
}

export function toIdea(r: Raw): Idea {
  const status = str(pick(r, "status", "state")).toLowerCase();
  return {
    id: str(pick(r, "id")),
    title: str(pick(r, "title", "headline", "name"), "Untitled idea"),
    why: str(pick(r, "why", "rationale", "reason", "description", "summary", "detail")),
    effort: levelLabel(pick(r, "effort", "difficulty", "effort_level")),
    impact: levelLabel(pick(r, "impact", "value", "impact_level")),
    steps: stepsOf(pick(r, "steps", "plan", "next_steps", "how")),
    category: str(pick(r, "category", "topic", "tag")),
    saved:
      bool(pick(r, "saved", "is_saved")) ||
      ["saved", "running", "done"].includes(status),
    status,
    origin: originOf(r),
    created_at: timeOf(r, "created_at", "time", "date"),
  };
}

function toIdeaList(data: unknown): IdeaList {
  const r = asRaw(data);
  const generatedBy = originOf(r);
  const ideas = listOf(data, "ideas", "suggestions", "cards").map(toIdea);
  for (const i of ideas) if (!i.origin) i.origin = generatedBy;
  return {
    ideas,
    generatedBy,
    message: str(pick(r, "message", "detail", "note")),
  };
}

function toAction(data: unknown, fallback: string): ActionResult {
  const r = asRaw(data);
  return {
    message: str(pick(r, "message", "detail", "result", "note")) || fallback,
    sessionId: str(pick(r, "session_id", "sessionId")),
  };
}

/** "2 hours ago" / "Yesterday" / a date. "" when unknown. */
export function formatWhen(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "";
  const t =
    typeof v === "number" ? (v < 1e12 ? v * 1000 : v) : new Date(v).getTime();
  if (!Number.isFinite(t)) return typeof v === "string" ? v : "";
  const diff = Date.now() - t;
  if (diff < 60_000) return "just now";
  if (diff < 3_600_000) {
    const m = Math.floor(diff / 60_000);
    return m === 1 ? "1 minute ago" : `${m} minutes ago`;
  }
  if (diff < 86_400_000) {
    const h = Math.floor(diff / 3_600_000);
    return h === 1 ? "1 hour ago" : `${h} hours ago`;
  }
  if (diff < 172_800_000) return "Yesterday";
  return new Date(t).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

// -- Feed API ------------------------------------------------------------

export const feedApi = {
  list: async (): Promise<FeedList> =>
    toFeedList(await request("GET", "/feed")),

  /** Make a fresh feed now. Returns the new items when the sidecar
   * sends them; an empty list means "ask GET /feed again". */
  generate: async (): Promise<FeedList> =>
    toFeedList(await request("POST", "/feed/generate", {})),

  dismiss: async (id: string): Promise<ActionResult> =>
    toAction(await request("POST", "/feed/dismiss", { id }), "Removed from your feed."),

  saveTask: async (id: string): Promise<ActionResult> =>
    toAction(await request("POST", "/feed/save-task", { id }), "Task created."),

  saveGoal: async (id: string): Promise<ActionResult> =>
    toAction(await request("POST", "/feed/save-goal", { id }), "Goal created."),

  saveNotebook: async (id: string): Promise<ActionResult> =>
    toAction(
      await request("POST", "/feed/save-notebook", { id }),
      "Saved to your Notebook.",
    ),

  preferences: async (): Promise<FeedPreferences> =>
    toPreferences(await request("GET", "/feed/preferences")),

  savePreferences: async (prefs: FeedPreferences): Promise<FeedPreferences> => {
    // Canonical names first-class, common aliases alongside (the same
    // belt-and-braces approach reminders.ts uses), extra keys kept.
    const body: Record<string, unknown> = {
      ...prefs,
      include_topics: prefs.include_topics,
      topics_include: prefs.include_topics,
      interests: prefs.include_topics,
      avoid_topics: prefs.avoid_topics,
      topics_avoid: prefs.avoid_topics,
      excluded_topics: prefs.avoid_topics,
      quiet_hours_enabled: prefs.quiet_hours_enabled,
      quiet_hours_start: prefs.quiet_hours_start,
      quiet_start: prefs.quiet_hours_start,
      quiet_hours_end: prefs.quiet_hours_end,
      quiet_end: prefs.quiet_hours_end,
      quiet_hours: {
        enabled: prefs.quiet_hours_enabled,
        start: prefs.quiet_hours_start,
        end: prefs.quiet_hours_end,
      },
      schedule_enabled: prefs.schedule_enabled,
      auto_generate: prefs.schedule_enabled,
      schedule_morning: prefs.schedule_morning,
      morning_enabled: prefs.schedule_morning,
      schedule_evening: prefs.schedule_evening,
      evening_enabled: prefs.schedule_evening,
      schedule_time: prefs.schedule_time,
      schedule: {
        enabled: prefs.schedule_enabled,
        morning: prefs.schedule_morning,
        evening: prefs.schedule_evening,
        time: prefs.schedule_time,
      },
    };
    return toPreferences(await request("POST", "/feed/preferences", body));
  },

  rssList: async (): Promise<RssFeed[]> =>
    listOf(await request("GET", "/feed/rss"), "rss", "feeds", "sources").map(
      toRssFeed,
    ),

  rssAdd: async (input: {
    url: string;
    name?: string;
    category?: string;
  }): Promise<RssFeed> =>
    toRssFeed(
      oneOf(
        await request("POST", "/feed/rss", {
          url: input.url.trim(),
          name: (input.name ?? "").trim(),
          title: (input.name ?? "").trim(),
          category: (input.category ?? "").trim(),
        }),
        "rss",
        "feed",
        "source",
      ),
    ),

  rssDelete: async (feed: RssFeed): Promise<ActionResult> =>
    toAction(
      await request("POST", "/feed/rss/delete", { id: feed.id, url: feed.url }),
      "RSS source removed.",
    ),

  /** Refresh one source, or all of them when no id is given. */
  rssRefresh: async (id?: string): Promise<ActionResult> =>
    toAction(
      await request("POST", "/feed/rss/refresh", id ? { id } : {}),
      id ? "RSS source refreshed." : "All RSS sources refreshed.",
    ),
};

// -- Ideas API -----------------------------------------------------------

export const ideasApi = {
  list: async (): Promise<IdeaList> =>
    toIdeaList(await request("GET", "/ideas")),

  /** Brainstorm new ideas, optionally about a prompt/topic. */
  generate: async (prompt = ""): Promise<IdeaList> =>
    toIdeaList(
      await request("POST", "/ideas/generate", {
        prompt: prompt.trim(),
        topic: prompt.trim(),
      }),
    ),

  /** Quick-add your own idea. */
  create: async (input: { title: string; category?: string }): Promise<Idea> =>
    toIdea(
      oneOf(
        await request("POST", "/ideas/create", {
          title: input.title.trim(),
          category: (input.category ?? "").trim(),
        }),
        "idea",
      ),
    ),

  save: async (id: string): Promise<ActionResult> =>
    toAction(await request("POST", "/ideas/save", { id }), "Idea saved."),

  dismiss: async (id: string): Promise<ActionResult> =>
    toAction(await request("POST", "/ideas/dismiss", { id }), "Idea removed."),

  /** More ideas like this one. Returns the new ideas. */
  more: async (id: string): Promise<IdeaList> =>
    toIdeaList(await request("POST", "/ideas/more", { id })),

  /** Start working on this idea (may open a chat session). */
  run: async (id: string): Promise<ActionResult> =>
    toAction(
      await request("POST", "/ideas/run", { id }),
      "Started. LocalBotz is working on this idea.",
    ),
};

export const feedIdeas = { feed: feedApi, ideas: ideasApi };
