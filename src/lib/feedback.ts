/**
 * Client for LocalBotz Visual Feedback (the Annotate page).
 *
 * Original Webginet Team implementation. A "sheet" is a set of
 * screenshots / video frames ("pages", up to 64) that the user marks
 * up with numbered annotations, reviews in a pending → done /
 * changed loop, and can then turn into a plain-text change list for
 * the Coding Agent, or export/import as a zip package.
 *
 * Images come from file import, clipboard paste, drag-and-drop or a
 * paused video frame — there is no desktop screen capture here.
 * Everything is stored by the local sidecar under /feedback/*.
 */
import { request } from "./sidecar";

/* ------------------------------------------------------------------ */
/* Types                                                               */
/* ------------------------------------------------------------------ */

export type PageStatus = "pending" | "done" | "changed";
export type AnnotationStatus = "pending" | "done" | "changed" | string;
export type AnnotationKind =
  | "point"
  | "box"
  | "circle"
  | "arrow"
  | "text"
  | "drag";

export interface SheetSummary {
  id: string;
  title: string;
  page_count: number;
  created_at?: string;
  updated_at?: string;
}

export interface GroupComment {
  author: string;
  text: string;
  ts?: string;
}

export interface DragPoint {
  x: number;
  y: number;
}

/**
 * A drag-reposition record: where a box was (`from`), where the user
 * moved it to (`to`), and the difference (`delta`). All values are
 * normalized 0–1 coordinates relative to the page image.
 */
export interface DragInfo {
  from: DragPoint;
  to: DragPoint;
  delta: DragPoint;
}

export interface Annotation {
  id: string;
  number: number;
  kind: AnnotationKind | string;
  /** Normalized 0–1 geometry. x/y is the anchor (top-left for
   * box/circle/drag, the point itself for point/text, the tail for
   * arrow); w/h size the box/circle; x2/y2 is the arrow head. */
  x: number;
  y: number;
  w?: number;
  h?: number;
  x2?: number;
  y2?: number;
  text: string;
  color: string;
  status: AnnotationStatus;
  drag?: DragInfo | null;
}

export interface FeedbackPage {
  id: string;
  title: string;
  video_timestamp_s?: number | null;
  status: PageStatus;
  group_comments: GroupComment[];
  annotations: Annotation[];
}

export interface Sheet {
  id: string;
  title: string;
  pages: FeedbackPage[];
}

export interface ChangeListItem {
  [key: string]: unknown;
}

export interface ChangeListResult {
  text: string;
  items: ChangeListItem[] | string[];
}

export interface SendToCodingResult {
  /** Present when the backend ran a coding turn. */
  turn?: {
    id?: string;
    summary?: string;
    task?: string;
    [key: string]: unknown;
  } | null;
  /** Present when the backend only prepared the task text. */
  task_text?: string;
  feedback_json?: unknown;
  message?: string;
  [key: string]: unknown;
}

export interface ExportResult {
  zip_path: string;
  filename: string;
}

/** What the Annotate page sends when creating an annotation. */
export interface NewAnnotation {
  kind: AnnotationKind;
  x: number;
  y: number;
  w?: number;
  h?: number;
  x2?: number;
  y2?: number;
  text: string;
  color: string;
  drag?: DragInfo;
}

export const MAX_PAGES_PER_SHEET = 64;

export const ANNOTATION_COLORS = [
  "#e11d48",
  "#f59e0b",
  "#0f766e",
  "#2563eb",
  "#9333ea",
  "#111827",
] as const;

/* ------------------------------------------------------------------ */
/* Defensive normalisation (backend fields may be absent)              */
/* ------------------------------------------------------------------ */

function num(v: unknown, fallback = 0): number {
  return typeof v === "number" && Number.isFinite(v) ? v : fallback;
}

function str(v: unknown, fallback = ""): string {
  return typeof v === "string" ? v : fallback;
}

function pageStatus(v: unknown): PageStatus {
  return v === "done" || v === "changed" ? v : "pending";
}

function dragPoint(v: unknown): DragPoint {
  const p = (v ?? {}) as Record<string, unknown>;
  return { x: num(p.x), y: num(p.y) };
}

export function normalizeAnnotation(raw: unknown): Annotation {
  const a = (raw ?? {}) as Record<string, unknown>;
  const dragRaw = a.drag as Record<string, unknown> | null | undefined;
  return {
    id: str(a.id),
    number: num(a.number),
    kind: str(a.kind, "point"),
    x: num(a.x),
    y: num(a.y),
    w: typeof a.w === "number" ? a.w : undefined,
    h: typeof a.h === "number" ? a.h : undefined,
    x2: typeof a.x2 === "number" ? a.x2 : undefined,
    y2: typeof a.y2 === "number" ? a.y2 : undefined,
    text: str(a.text),
    color: str(a.color, ANNOTATION_COLORS[0]),
    status: str(a.status, "pending"),
    drag: dragRaw
      ? {
          from: dragPoint(dragRaw.from),
          to: dragPoint(dragRaw.to),
          delta: dragPoint(dragRaw.delta),
        }
      : null,
  };
}

export function normalizePage(raw: unknown): FeedbackPage {
  const p = (raw ?? {}) as Record<string, unknown>;
  const comments = Array.isArray(p.group_comments) ? p.group_comments : [];
  const annotations = Array.isArray(p.annotations) ? p.annotations : [];
  return {
    id: str(p.id),
    title: str(p.title, "Untitled page"),
    video_timestamp_s:
      typeof p.video_timestamp_s === "number" ? p.video_timestamp_s : null,
    status: pageStatus(p.status),
    group_comments: comments.map((c) => {
      const cm = (c ?? {}) as Record<string, unknown>;
      return {
        author: str(cm.author, "Me"),
        text: str(cm.text),
        ts: typeof cm.ts === "string" ? cm.ts : undefined,
      };
    }),
    annotations: annotations
      .map(normalizeAnnotation)
      .sort((a, b) => a.number - b.number),
  };
}

export function normalizeSheet(raw: unknown): Sheet {
  const s = (raw ?? {}) as Record<string, unknown>;
  const pages = Array.isArray(s.pages) ? s.pages : [];
  return {
    id: str(s.id),
    title: str(s.title, "Untitled sheet"),
    pages: pages.map(normalizePage),
  };
}

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
/* ------------------------------------------------------------------ */

/** "0:07" / "1:23:45" for a video timestamp in seconds. */
export function formatTimestamp(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds))
    return "";
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = h > 0 ? String(m).padStart(2, "0") : String(m);
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** File extension without the dot, from a name or a mime type. */
export function extOf(name: string, mime = ""): string {
  const fromName = name.includes(".")
    ? name.split(".").pop()!.toLowerCase().replace(/[^a-z0-9]/g, "")
    : "";
  if (fromName) return fromName === "jpeg" ? "jpg" : fromName;
  const fromMime = mime.split("/")[1]?.toLowerCase() ?? "";
  if (fromMime === "jpeg") return "jpg";
  return fromMime.replace(/[^a-z0-9]/g, "") || "png";
}

/** Read a File/Blob as base64 (no data: prefix) plus its data URL. */
export function readFileBase64(
  file: Blob,
): Promise<{ base64: string; dataUrl: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read that file."));
    reader.onload = () => {
      const dataUrl = String(reader.result ?? "");
      resolve({ base64: dataUrl.split(",")[1] ?? "", dataUrl });
    };
    reader.readAsDataURL(file);
  });
}

/** Strip the data: prefix off a data URL, leaving plain base64. */
export function dataUrlBase64(dataUrl: string): string {
  return dataUrl.split(",")[1] ?? "";
}

export const clamp01 = (v: number) => Math.min(1, Math.max(0, v));

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

export const feedback = {
  listSheets: () =>
    request<{ sheets: SheetSummary[] }>("GET", "/feedback/sheets"),

  createSheet: async (title: string): Promise<Sheet> => {
    const r = await request<{ sheet: unknown }>("POST", "/feedback/sheets", {
      title,
    });
    return normalizeSheet(r.sheet);
  },

  getSheet: async (sheetId: string): Promise<Sheet> => {
    const r = await request<{ sheet: unknown }>(
      "GET",
      `/feedback/sheets/${encodeURIComponent(sheetId)}`,
    );
    return normalizeSheet(r.sheet);
  },

  deleteSheet: (sheetId: string) =>
    request<{ ok?: boolean }>("POST", "/feedback/sheets/delete", {
      sheet_id: sheetId,
    }),

  addPage: async (input: {
    sheetId: string;
    title: string;
    imageBase64: string;
    ext: string;
    videoTimestampS?: number;
    source?: string;
  }): Promise<FeedbackPage> => {
    const r = await request<{ page: unknown }>("POST", "/feedback/pages", {
      sheet_id: input.sheetId,
      title: input.title,
      image_base64: input.imageBase64,
      ext: input.ext,
      ...(input.videoTimestampS !== undefined
        ? { video_timestamp_s: input.videoTimestampS }
        : {}),
      ...(input.source ? { source: input.source } : {}),
    });
    return normalizePage(r.page);
  },

  deletePage: (pageId: string) =>
    request<{ ok?: boolean }>("POST", "/feedback/pages/delete", {
      page_id: pageId,
    }),

  setPageStatus: async (
    pageId: string,
    status: PageStatus,
  ): Promise<FeedbackPage | null> => {
    const r = await request<{ page?: unknown }>(
      "POST",
      "/feedback/pages/status",
      { page_id: pageId, status },
    );
    return r.page ? normalizePage(r.page) : null;
  },

  addGroupComment: async (
    pageId: string,
    author: string,
    text: string,
  ): Promise<FeedbackPage> => {
    const r = await request<{ page: unknown }>(
      "POST",
      "/feedback/pages/comment",
      { page_id: pageId, author, text },
    );
    return normalizePage(r.page);
  },

  addAnnotation: async (
    pageId: string,
    annotation: NewAnnotation,
  ): Promise<{ annotation: Annotation; page: FeedbackPage }> => {
    const r = await request<{ annotation: unknown; page: unknown }>(
      "POST",
      "/feedback/annotations",
      { page_id: pageId, annotation },
    );
    return {
      annotation: normalizeAnnotation(r.annotation),
      page: normalizePage(r.page),
    };
  },

  updateAnnotation: async (
    pageId: string,
    annotationId: string,
    changes: Partial<NewAnnotation> & { status?: string },
  ): Promise<FeedbackPage> => {
    const r = await request<{ page: unknown }>(
      "POST",
      "/feedback/annotations/update",
      { page_id: pageId, annotation_id: annotationId, changes },
    );
    return normalizePage(r.page);
  },

  deleteAnnotation: async (
    pageId: string,
    annotationId: string,
  ): Promise<FeedbackPage> => {
    const r = await request<{ page: unknown }>(
      "POST",
      "/feedback/annotations/delete",
      { page_id: pageId, annotation_id: annotationId },
    );
    return normalizePage(r.page);
  },

  pageImage: (pageId: string) =>
    request<{ data_url: string }>(
      "GET",
      `/feedback/pages/${encodeURIComponent(pageId)}/image`,
    ),

  changeList: (sheetId: string) =>
    request<ChangeListResult>("POST", "/feedback/change-list", {
      sheet_id: sheetId,
    }),

  sendToCoding: (sheetId: string, project: string, model: string) =>
    request<SendToCodingResult>("POST", "/feedback/send-to-coding", {
      sheet_id: sheetId,
      project,
      model,
    }),

  exportSheet: (sheetId: string) =>
    request<ExportResult>("POST", "/feedback/export", { sheet_id: sheetId }),

  importSheet: async (zipBase64: string): Promise<Sheet> => {
    const r = await request<{ sheet: unknown }>("POST", "/feedback/import", {
      zip_base64: zipBase64,
    });
    return normalizeSheet(r.sheet);
  },
};
