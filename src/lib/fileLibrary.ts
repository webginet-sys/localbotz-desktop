/**
 * Client for the LocalBotz Files & Media Library — Spaces, documents,
 * images, videos and podcasts stored on this machine by the sidecar.
 * Webginet Team original. Files are served by the sidecar only, with
 * the per-launch token, so binary content is fetched as a blob and
 * shown through a short-lived object URL.
 */
import { getSidecarInfo, request } from "./sidecar";

export type LibraryKind = "document" | "image" | "video" | "podcast";

export interface SpaceCounts {
  documents: number;
  images: number;
  videos: number;
  podcasts: number;
  memories: number;
  skills: number;
  agents: number;
}

export interface LibrarySpace {
  id: string;
  name: string;
  description: string;
  folder: string | null;
  memory_scope: string | null;
  skill_ids: string[];
  agent_names: string[];
  counts: SpaceCounts;
}

export interface LibraryItem {
  id: string;
  kind: LibraryKind | string;
  title: string;
  description: string;
  filename: string;
  ext: string;
  size: number;
  space_id: string | null;
  source: string;
  created_at: string | number;
  duration_sec: number | null;
  path: string;
  previewable: boolean;
  owned: boolean;
}

export interface SpaceInput {
  name: string;
  description: string;
  folder: string | null;
  memory_scope: string | null;
  skill_ids: string[];
  agent_names: string[];
}

export interface ItemPreview {
  item: LibraryItem;
  content: string;
  truncated: boolean;
}

/** Files picked in the browser are sent base64-encoded; anything
 * bigger is added by path so the sidecar reads it straight from disk. */
export const MAX_UPLOAD_BYTES = 30 * 1024 * 1024;

/** sessionStorage key Spaces uses to hand a space filter to Documents. */
export const SPACE_FILTER_KEY = "localbotz-library-space-filter";
export const SPACE_FILTER_EVENT = "localbotz-library-space-filter";

/** Open Documents filtered to one space (used by the Spaces page). */
export function openSpaceInDocuments(spaceId: string): void {
  try {
    sessionStorage.setItem(SPACE_FILTER_KEY, spaceId);
  } catch {
    /* storage unavailable — the event below still carries the id */
  }
  window.dispatchEvent(
    new CustomEvent(SPACE_FILTER_EVENT, { detail: spaceId }),
  );
  window.dispatchEvent(
    new CustomEvent("localbotz-open-view", { detail: "documents" }),
  );
}

function pickSpace(data: unknown): LibrarySpace | null {
  if (!data || typeof data !== "object") return null;
  const wrapped = (data as { space?: unknown }).space;
  const space = (wrapped ?? data) as LibrarySpace;
  return space && typeof space.id === "string" ? space : null;
}

function pickItem(data: unknown): LibraryItem | null {
  if (!data || typeof data !== "object") return null;
  const wrapped = (data as { item?: unknown }).item;
  const item = (wrapped ?? data) as LibraryItem;
  return item && typeof item.id === "string" ? item : null;
}

export const fileLibrary = {
  listSpaces: async (): Promise<LibrarySpace[]> => {
    const data = await request<{ spaces?: LibrarySpace[] }>(
      "GET",
      "/library/spaces",
    );
    return data.spaces ?? [];
  },

  createSpace: async (input: SpaceInput): Promise<LibrarySpace | null> =>
    pickSpace(await request("POST", "/library/spaces", input)),

  updateSpace: async (
    id: string,
    input: SpaceInput,
  ): Promise<LibrarySpace | null> =>
    pickSpace(
      await request("POST", "/library/spaces/update", { id, ...input }),
    ),

  deleteSpace: (id: string) =>
    request<{ ok?: boolean; deleted?: string }>(
      "POST",
      "/library/spaces/delete",
      { id },
    ),

  listItems: async (
    kind: LibraryKind,
    opts: { space?: string; q?: string } = {},
  ): Promise<{ items: LibraryItem[]; spaces: LibrarySpace[] }> => {
    const params = new URLSearchParams({ kind });
    // "all" and "unassigned" are UI filters, not space ids: "all"
    // sends no filter, and "unassigned" is applied here so it works
    // whatever the sidecar calls an empty space.
    if (opts.space && opts.space !== "all" && opts.space !== "unassigned") {
      params.set("space", opts.space);
    }
    if (opts.q?.trim()) params.set("q", opts.q.trim());
    const data = await request<{
      items?: LibraryItem[];
      spaces?: LibrarySpace[];
    }>("GET", `/library/items?${params.toString()}`);
    let items = data.items ?? [];
    if (opts.space === "unassigned") {
      items = items.filter((item) => !item.space_id);
    }
    return { items, spaces: data.spaces ?? [] };
  },

  addItem: async (body: {
    kind: LibraryKind;
    title: string;
    description: string;
    space_id: string | null;
    filename?: string;
    content_base64?: string;
    source_path?: string;
  }): Promise<LibraryItem | null> =>
    pickItem(await request("POST", "/library/items/add", body)),

  updateItem: async (
    id: string,
    patch: { title?: string; description?: string; space_id?: string | null },
  ): Promise<LibraryItem | null> =>
    pickItem(
      await request("POST", "/library/items/update", { id, ...patch }),
    ),

  renameItem: async (id: string, title: string): Promise<LibraryItem | null> =>
    pickItem(await request("POST", "/library/items/rename", { id, title })),

  deleteItem: (id: string) =>
    request<{ ok?: boolean; deleted?: string }>(
      "POST",
      "/library/items/delete",
      { id },
    ),

  previewItem: (id: string) =>
    request<ItemPreview>(
      "GET",
      `/library/items/preview?id=${encodeURIComponent(id)}`,
    ),

  /** Binary file content. The sidecar needs the auth header, so this
   * cannot be a plain <img src>/<video src> — fetch a blob instead. */
  fetchFileBlob: async (id: string): Promise<Blob> => {
    const info = await getSidecarInfo();
    const res = await fetch(
      `${info.url}/library/file?id=${encodeURIComponent(id)}`,
      {
        headers: info.token
          ? { Authorization: `Bearer ${info.token}` }
          : {},
      },
    );
    if (!res.ok) {
      let msg = `Could not load the file (HTTP ${res.status}).`;
      try {
        const data = (await res.json()) as { error?: string };
        if (data.error) msg = data.error;
      } catch {
        /* keep the plain message */
      }
      throw new Error(msg);
    }
    return res.blob();
  },

  generatePodcast: async (body: {
    title: string;
    description: string;
    script: string;
    voice_provider: "elevenlabs" | "ai33";
    voice_id: string;
    space_id: string | null;
  }): Promise<LibraryItem | null> =>
    pickItem(await request("POST", "/library/podcasts/generate", body)),
};

/** Read a picked file as base64 (chunked, so large files do not blow
 * the call stack the way a single String.fromCharCode spread would). */
export async function fileToBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function formatBytes(size: number | null | undefined): string {
  if (size === null || size === undefined || Number.isNaN(size)) return "—";
  if (size < 1024) return `${size} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = size / 1024;
  let unit = units[0];
  for (let i = 1; i < units.length && value >= 1024; i++) {
    value /= 1024;
    unit = units[i];
  }
  return `${value >= 100 ? value.toFixed(0) : value.toFixed(1)} ${unit}`;
}

export function formatDuration(
  seconds: number | null | undefined,
): string | null {
  if (seconds === null || seconds === undefined || seconds <= 0) return null;
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = h > 0 ? String(m).padStart(2, "0") : String(m);
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

export function formatItemDate(
  value: string | number | null | undefined,
): string {
  if (!value) return "";
  const date =
    typeof value === "number"
      ? new Date(value < 1e12 ? value * 1000 : value)
      : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}
