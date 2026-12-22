/**
 * Client for LocalBotz Life Tracking & Analytics (sidecar /track/*).
 *
 * Everything is local-first: trackers, entries and analytics live in
 * the sidecar's own store on this computer. Quick-parse and vision
 * only ever return a *proposal* — nothing is saved until the user
 * confirms it via /track/quick-confirm. Vision numbers are labelled
 * estimates, not measurements, and none of this is medical advice.
 */
import { request } from "./sidecar";

export interface TrackerField {
  key: string;
  label: string;
  type: string; // e.g. "number" | "text" | "select" | "boolean"
  unit?: string;
  options?: string[];
}

export interface Tracker {
  id: string;
  name: string;
  category: string;
  icon: string;
  color: string;
  unit: string;
  goal_daily: number | null;
  goal_direction: string; // e.g. "at_least" | "at_most"
  fields: TrackerField[];
  active: boolean;
  builtin: boolean;
  streak: number;
  today_total: number;
}

export interface TrackEntry {
  id: string;
  tracker_id: string;
  date: string; // YYYY-MM-DD
  time?: string;
  value: number;
  fields: Record<string, unknown>;
  note: string;
  source: string; // manual | quick | vision | import | ...
  created_at: string;
}

export interface TodayStat {
  total: number;
  count: number;
  goal: number | null;
  goal_pct: number | null;
  met: boolean;
  streak: number;
}

export interface FeedCard {
  title: string;
  lines: string[];
}

export interface TrackDashboard {
  date: string;
  disclaimer: string;
  trackers: Tracker[];
  today: Record<string, TodayStat>;
  entries: TrackEntry[];
  summary: Record<string, unknown>;
  feed_card: FeedCard;
}

export interface Proposal {
  tracker_id: string;
  tracker_name: string;
  value: number;
  fields: Record<string, unknown>;
  note: string;
  date: string;
  confidence: number | null;
  source: string;
  needs_confirm: boolean;
  raw_text?: string;
  estimates?: {
    calories?: number;
    protein_g?: number;
    carbs_g?: number;
    fat_g?: number;
    [key: string]: number | undefined;
  };
  labelled_estimate?: boolean;
}

export interface SeriesPoint {
  date: string;
  total: number;
  count: number;
}

export interface TrackerTotals {
  sum: number;
  avg: number;
  min: number;
  max: number;
  count: number;
  days_logged: number;
  streak: number;
  best_day: string | { date: string; total: number } | null;
}

export interface BreakdownSlice {
  label: string;
  total: number;
  count: number;
}

export interface Correlation {
  a: string;
  b: string;
  a_name: string;
  b_name: string;
  r: number;
  n: number;
  note: string;
}

export interface TrackAnalytics {
  days: number;
  series: Record<string, SeriesPoint[]>;
  totals: Record<string, TrackerTotals>;
  breakdowns: Record<string, BreakdownSlice[]>;
  correlations: Correlation[];
  insights: string[];
}

export interface AskResult {
  answer: string;
  query: {
    tracker_id: string | null;
    metric: string;
    group_by: string;
    from: string;
    to: string;
  };
  rows: { label: string; value: number; count: number }[];
  ai_used: boolean;
}

export interface TrackerInput {
  name: string;
  category: string;
  icon: string;
  color: string;
  unit: string;
  goal_daily: number | null;
  goal_direction: string;
  fields: TrackerField[];
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

const qs = (params: Record<string, string | number | undefined>) => {
  const parts = Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== "")
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`);
  return parts.length ? `?${parts.join("&")}` : "";
};

export const track = {
  dashboard: (date?: string) =>
    get<TrackDashboard>(`/track/dashboard${qs({ date })}`),

  createTracker: (data: TrackerInput) =>
    post<{ tracker: Tracker }>("/track/trackers", data),
  updateTracker: (id: string, data: Partial<TrackerInput> & {
    active?: boolean;
  }) => post<{ tracker: Tracker }>("/track/trackers/update",
    { id, ...data }),
  deleteTracker: (id: string) =>
    post<{ ok: boolean }>("/track/trackers/delete", { id }),

  entries: (params: {
    tracker_id?: string; from?: string; to?: string; limit?: number;
  } = {}) => get<{ entries: TrackEntry[] }>(
    `/track/entries${qs(params)}`),
  log: (data: {
    tracker_id: string; value: number;
    fields?: Record<string, unknown>; note?: string; date?: string;
  }) => post<{ entry: TrackEntry }>("/track/log", data),
  updateEntry: (id: string, data: {
    value?: number; fields?: Record<string, unknown>;
    note?: string; date?: string;
  }) => post<{ entry: TrackEntry }>("/track/entries/update",
    { id, ...data }),
  deleteEntry: (id: string) =>
    post<{ ok: boolean }>("/track/entries/delete", { id }),

  /** Parse free text ("drank 500ml water") into a proposal.
   * Nothing is saved until quickConfirm. */
  quickParse: (text: string) =>
    post<{ proposal: Proposal }>("/track/quick-parse", { text }),
  /** Estimate from a photo (e.g. a meal). Returns a labelled
   * estimate proposal; nothing is saved until quickConfirm. */
  vision: (imageBase64: string, mime: string, hint = "") =>
    post<{ proposal: Proposal }>("/track/vision",
      { image_base64: imageBase64, mime, hint }),
  quickConfirm: (proposal: Proposal) =>
    post<{ entry: TrackEntry }>("/track/quick-confirm",
      { proposal, confirmed: true }),

  analytics: (days = 30) =>
    get<TrackAnalytics>(`/track/analytics${qs({ days })}`),
  ask: (question: string) =>
    post<AskResult>("/track/ask", { question }),
  insights: (days = 30) =>
    post<{ insights: string[]; ai_used: boolean }>(
      "/track/insights", { days }),

  exportCsv: () =>
    get<{ filename: string; csv: string }>("/track/export"),
  importCsv: (csv: string) =>
    post<{ imported: number; skipped: number; errors: string[] }>(
      "/track/import", { csv }),

  reminder: (trackerId: string, time: string, title: string) =>
    post<{ reminder: unknown; note: string }>("/track/reminder",
      { tracker_id: trackerId, time, title }),
  goalLink: (trackerId: string, title: string,
             target: number | null, date: string) =>
    post<{ goal: unknown; note: string }>("/track/goal-link",
      { tracker_id: trackerId, title, target, date }),

  deleteAll: () =>
    post<{ ok: boolean }>("/track/delete-all", { confirm: "DELETE" }),
  feedCard: () => get<FeedCard>("/track/feed-card"),
};

/** Read a File as raw base64 (no data: prefix) plus a preview URL. */
export function fileToBase64Raw(
  file: File,
): Promise<{ base64: string; preview: string; mime: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result ?? "");
      const comma = dataUrl.indexOf(",");
      resolve({
        base64: comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl,
        preview: dataUrl,
        mime: file.type || "image/jpeg",
      });
    };
    reader.onerror = () => reject(new Error("Could not read file"));
    reader.readAsDataURL(file);
  });
}

export function downloadText(name: string, content: string,
                             type = "text/csv") {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  URL.revokeObjectURL(url);
}
