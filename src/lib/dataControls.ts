/**
 * Client for LocalBotz Data Controls (sidecar routes under
 * /data-controls).
 *
 * Contract:
 *   GET  /data-controls/status         current privacy/retention state
 *   POST /data-controls/settings       save the settings below
 *   GET  /data-controls/storage        how much space each kind of
 *                                      data uses on this computer
 *   POST /data-controls/export         { encrypted, password }
 *   POST /data-controls/import-memory  { filename, content }
 *   POST /data-controls/reset          { scope, confirm_text,
 *                                        backup_first }
 *
 * Settings sent to POST /settings (flat, plus the same retention
 * values nested under `retention` for backends that prefer that):
 *   {
 *     share_anonymous_usage: boolean,      // off by default
 *     chats_retention_days: number | null, // null = keep forever
 *     memory_retention_days: number | null,
 *     logs_retention_days: number | null,
 *     retention: { chats_days, memory_days, logs_days }
 *   }
 *
 * Responses are normalised here (wrapped or bare payloads, a few
 * spelling aliases, storage as a list or as a map) so the page can
 * rely on one shape, the same approach as lib/permissions.ts.
 */
import { request } from "./sidecar";

/** Days to keep something; null means keep it forever. */
export type RetentionDays = number | null;

export interface DataControlSettings {
  /** Off by default. See the page for the honest "nothing is sent
   * today" note — this only records the user's choice for now. */
  shareAnonymousUsage: boolean;
  chatsRetentionDays: RetentionDays;
  memoryRetentionDays: RetentionDays;
  logsRetentionDays: RetentionDays;
}

export const DEFAULT_DATA_CONTROL_SETTINGS: DataControlSettings = {
  shareAnonymousUsage: false,
  chatsRetentionDays: null,
  memoryRetentionDays: null,
  logsRetentionDays: null,
};

export interface DataControlStatus {
  settings: DataControlSettings;
  /** ISO date-time of the last export, or null if none/unknown. */
  lastExportAt: string | null;
  /** ISO date-time of the last memory import, or null. */
  lastImportAt: string | null;
  /** Plain-words note from the sidecar, "" when it sent none. */
  message: string;
}

export interface StorageItem {
  /** Stable id from the sidecar, e.g. "chats", "memory", "models". */
  id: string;
  label: string;
  bytes: number;
  /** Number of things stored, when the sidecar reports it. */
  count: number | null;
}

export interface StorageSummary {
  items: StorageItem[];
  /** Total LocalBotz data; sum of the items when not reported. */
  totalBytes: number;
  /** Free / total disk space, when the sidecar reports them. */
  diskFreeBytes: number | null;
  diskTotalBytes: number | null;
  /** Where the data lives on this computer, "" when not reported. */
  dataDir: string;
}

/** What one reset can delete. Sent as `scope` to POST /reset. */
export type ResetScope = "chats" | "memory" | "files" | "settings" | "all";

export const RESET_SCOPES: { id: ResetScope; label: string; hint: string }[] = [
  {
    id: "chats",
    label: "Chats only",
    hint: "Delete chat history. Memory, files and settings stay.",
  },
  {
    id: "memory",
    label: "Memory only",
    hint: "Delete what LocalBotz remembers about you. Chats stay.",
  },
  {
    id: "files",
    label: "Files only",
    hint: "Delete files and documents saved in LocalBotz. Chats stay.",
  },
  {
    id: "settings",
    label: "Settings only",
    hint: "Put settings back to how they started. Your data stays.",
  },
  {
    id: "all",
    label: "Everything",
    hint: "Delete chats, memory, files and settings. This cannot be undone.",
  },
];

export interface ExportResult {
  filename: string;
  encrypted: boolean;
  /** File contents as text, "" when the sidecar saved it itself. */
  content: string;
  /** File contents as base64, "" when not sent that way. */
  contentB64: string;
  /** Where the sidecar saved the file, "" when it sent the file. */
  path: string;
  warning: string;
  message: string;
}

export interface ImportMemoryResult {
  /** How many memories were added, when reported. */
  imported: number | null;
  /** How many were skipped (already known / unreadable), when reported. */
  skipped: number | null;
  message: string;
}

export interface ResetResult {
  scope: string;
  /** Name/path of the backup made first, "" when none was made. */
  backup: string;
  /** Backup file contents, when the sidecar sends them to download. */
  backupContent: string;
  backupContentB64: string;
  message: string;
}

/** "1.2 GB" / "340 MB" / "12 KB" / "900 B" for storage bars. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const at = Math.min(
    units.length - 1,
    Math.floor(Math.log(bytes) / Math.log(1024)),
  );
  const value = bytes / 1024 ** at;
  return `${value >= 100 || at === 0 ? Math.round(value) : value.toFixed(1)} ${units[at]}`;
}

/** Open the Guide page (App.tsx listens for this event). */
export function openGuide(): void {
  window.dispatchEvent(
    new CustomEvent("localbotz-open-view", { detail: "guide" }),
  );
}

// ------------------------------------------------------------------
// Normalising sidecar payloads
// ------------------------------------------------------------------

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

function num(...values: unknown[]): number | null {
  for (const v of values) {
    if (typeof v === "number" && Number.isFinite(v)) return v;
    if (typeof v === "string" && v.trim() && Number.isFinite(Number(v))) {
      return Number(v);
    }
  }
  return null;
}

function bool(...values: unknown[]): boolean | null {
  for (const v of values) {
    if (typeof v === "boolean") return v;
    if (v === "true" || v === 1) return true;
    if (v === "false" || v === 0) return false;
  }
  return null;
}

function timeStr(...values: unknown[]): string | null {
  for (const v of values) {
    if (typeof v === "string" && v.trim()) return v.trim();
    if (typeof v === "number" && v > 0) {
      return new Date(v < 1e12 ? v * 1000 : v).toISOString();
    }
  }
  return null;
}

/**
 * One retention value. null / "forever" / 0 / a missing key all mean
 * keep forever; anything else is a positive number of days.
 */
function retentionDays(...values: unknown[]): RetentionDays {
  for (const v of values) {
    if (v === null || v === undefined) continue;
    if (typeof v === "string") {
      const s = v.trim().toLowerCase();
      if (!s || s === "forever" || s === "never" || s === "keep") return null;
    }
    const n = num(v);
    if (n !== null) return n > 0 ? Math.round(n) : null;
  }
  return null;
}

/** Normalise any plausible status/settings payload. */
export function normalizeDataControlStatus(raw: unknown): DataControlStatus {
  const root = asRecord(raw);
  const state = asRecord(root.status ?? root.data ?? root);
  const settings = asRecord(state.settings ?? state);
  const retention = asRecord(settings.retention ?? state.retention);

  return {
    settings: {
      shareAnonymousUsage:
        bool(
          settings.share_anonymous_usage,
          settings.shareAnonymousUsage,
          settings.anonymous_usage,
          settings.share_usage,
          settings.telemetry,
          state.share_anonymous_usage,
        ) ?? false,
      chatsRetentionDays: retentionDays(
        settings.chats_retention_days,
        settings.chat_retention_days,
        retention.chats_days,
        retention.chats,
        retention.chat_days,
      ),
      memoryRetentionDays: retentionDays(
        settings.memory_retention_days,
        retention.memory_days,
        retention.memory,
      ),
      logsRetentionDays: retentionDays(
        settings.logs_retention_days,
        settings.log_retention_days,
        retention.logs_days,
        retention.logs,
        retention.log_days,
      ),
    },
    lastExportAt: timeStr(
      state.last_export_at,
      state.lastExportAt,
      state.last_export,
    ),
    lastImportAt: timeStr(
      state.last_import_at,
      state.lastImportAt,
      state.last_import,
      state.last_memory_import_at,
    ),
    message: str(state.message, root.message),
  };
}

const STORAGE_LABELS: Record<string, string> = {
  chats: "Chats",
  sessions: "Chats",
  chat: "Chats",
  memory: "Memory",
  memories: "Memory",
  files: "Files and documents",
  documents: "Files and documents",
  library: "Files and documents",
  models: "Downloaded models",
  model: "Downloaded models",
  settings: "Settings",
  logs: "Logs",
  log: "Logs",
  usage: "Usage history",
  backups: "Backups",
  backup: "Backups",
  bots: "Bots",
  routines: "Routines",
  artifacts: "Artifacts",
  other: "Other",
  data: "App data",
};

function storageLabel(id: string): string {
  return (
    STORAGE_LABELS[id.toLowerCase()] ??
    id.replace(/[_-]+/g, " ").replace(/^./, (c) => c.toUpperCase())
  );
}

function normalizeStorageItem(
  raw: unknown,
  fallbackId?: string,
): StorageItem | null {
  if (typeof raw === "number") {
    if (!fallbackId) return null;
    return { id: fallbackId, label: storageLabel(fallbackId), bytes: raw, count: null };
  }
  const r = asRecord(raw);
  const id = str(r.id, r.key, r.name, r.category, r.kind) || fallbackId || "";
  const bytes = num(r.bytes, r.size_bytes, r.size, r.used_bytes, r.total_bytes);
  if (!id || bytes === null) return null;
  return {
    id,
    label: str(r.label, r.title) || storageLabel(id),
    bytes: Math.max(0, bytes),
    count: num(r.count, r.items, r.files, r.entries),
  };
}

/**
 * Normalise any plausible GET /storage payload: an `items` /
 * `categories` list, a map of name → bytes (or name → {bytes}), or
 * flat `<name>_bytes` fields. Biggest first.
 */
export function normalizeStorage(raw: unknown): StorageSummary {
  const root = asRecord(raw);
  const state = asRecord(root.storage ?? root.data ?? root);

  const items: StorageItem[] = [];
  const add = (item: StorageItem | null) => {
    if (!item) return;
    const at = items.findIndex((x) => x.id === item.id);
    if (at >= 0) items[at] = item;
    else items.push(item);
  };

  const list = state.items ?? state.categories ?? state.breakdown ?? state.parts;
  if (Array.isArray(list)) {
    for (const entry of list) add(normalizeStorageItem(entry));
  } else if (list && typeof list === "object") {
    for (const [id, value] of Object.entries(list as Raw)) {
      add(normalizeStorageItem(value, id));
    }
  }

  if (items.length === 0) {
    // Flat fields: chats_bytes, memory_bytes, models_bytes, …
    for (const [key, value] of Object.entries(state)) {
      if (!key.endsWith("_bytes")) continue;
      const id = key.slice(0, -"_bytes".length);
      if (["total", "disk_total", "disk_free", "free"].includes(id)) continue;
      add(normalizeStorageItem(value, id));
    }
  }

  items.sort((a, b) => b.bytes - a.bytes);
  const summed = items.reduce((sum, item) => sum + item.bytes, 0);

  return {
    items,
    totalBytes: num(state.total_bytes, state.used_bytes, state.data_bytes) ?? summed,
    diskFreeBytes: num(state.disk_free_bytes, state.free_bytes),
    diskTotalBytes: num(state.disk_total_bytes),
    dataDir: str(state.data_dir, state.dataDir, state.path),
  };
}

function normalizeExport(raw: unknown, encrypted: boolean): ExportResult {
  const root = asRecord(raw);
  const r = asRecord(root.export ?? root.data ?? root);
  const content =
    typeof r.content === "string"
      ? r.content
      : typeof r.text === "string"
        ? r.text
        : "";
  const contentB64 = str(r.content_b64, r.contentB64, r.file_b64, r.data_b64);
  return {
    filename:
      str(r.filename, r.name, r.file) ||
      (encrypted
        ? "localbotz-export-encrypted.json"
        : "localbotz-export.json"),
    encrypted: bool(r.encrypted) ?? encrypted,
    content,
    contentB64,
    path: str(r.path, r.saved_to, r.saved_path),
    warning: str(r.warning),
    message: str(r.message, root.message),
  };
}

function normalizeImport(raw: unknown): ImportMemoryResult {
  const root = asRecord(raw);
  const r = asRecord(root.result ?? root.data ?? root);
  return {
    imported: num(r.imported, r.imported_count, r.added, r.count),
    skipped: num(r.skipped, r.skipped_count, r.duplicates),
    message: str(r.message, root.message),
  };
}

function normalizeReset(raw: unknown, scope: ResetScope): ResetResult {
  const root = asRecord(raw);
  const r = asRecord(root.result ?? root.data ?? root);
  const backup = asRecord(r.backup);
  return {
    scope: str(r.scope) || scope,
    backup:
      str(r.backup, r.backup_filename, r.backup_path, backup.filename, backup.path),
    backupContent:
      typeof r.backup_content === "string"
        ? r.backup_content
        : typeof backup.content === "string"
          ? backup.content
          : "",
    backupContentB64: str(
      r.backup_content_b64,
      backup.content_b64,
      backup.contentB64,
    ),
    message: str(r.message, root.message),
  };
}

/** The exact body POST /settings receives for these settings. */
export function settingsPayload(settings: DataControlSettings): Raw {
  return {
    share_anonymous_usage: settings.shareAnonymousUsage,
    chats_retention_days: settings.chatsRetentionDays,
    memory_retention_days: settings.memoryRetentionDays,
    logs_retention_days: settings.logsRetentionDays,
    retention: {
      chats_days: settings.chatsRetentionDays,
      memory_days: settings.memoryRetentionDays,
      logs_days: settings.logsRetentionDays,
    },
  };
}

export const dataControls = {
  getStatus: async (): Promise<DataControlStatus> =>
    normalizeDataControlStatus(
      await request<unknown>("GET", "/data-controls/status"),
    ),

  /** Save settings; returns the state the sidecar reports back. */
  saveSettings: async (
    settings: DataControlSettings,
  ): Promise<DataControlStatus> =>
    normalizeDataControlStatus(
      await request<unknown>(
        "POST",
        "/data-controls/settings",
        settingsPayload(settings),
      ),
    ),

  getStorage: async (): Promise<StorageSummary> =>
    normalizeStorage(await request<unknown>("GET", "/data-controls/storage")),

  exportData: async (
    encrypted: boolean,
    password: string,
  ): Promise<ExportResult> =>
    normalizeExport(
      await request<unknown>("POST", "/data-controls/export", {
        encrypted,
        password: encrypted ? password : "",
      }),
      encrypted,
    ),

  importMemory: async (
    filename: string,
    content: string,
  ): Promise<ImportMemoryResult> =>
    normalizeImport(
      await request<unknown>("POST", "/data-controls/import-memory", {
        filename,
        content,
      }),
    ),

  reset: async (
    scope: ResetScope,
    confirmText: string,
    backupFirst: boolean,
  ): Promise<ResetResult> =>
    normalizeReset(
      await request<unknown>("POST", "/data-controls/reset", {
        scope,
        confirm_text: confirmText,
        backup_first: backupFirst,
      }),
      scope,
    ),
};
