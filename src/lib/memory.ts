/**
 * Client for LocalBotz Agent Memory — our own local-first memory
 * system (SQLite + FTS5 on this machine, optional embeddings via the
 * hub). Webginet Team original. Auto-captured candidates wait in a
 * Review queue; nothing is saved without the user's approval, and
 * secrets are refused at save time.
 */
import { request } from "./sidecar";

export const MEMORY_KINDS = [
  "fact", "preference", "decision", "person", "project", "task",
  "lesson",
] as const;
export type MemoryKind = (typeof MEMORY_KINDS)[number];

export interface Memory {
  id: string;
  scope: string;
  kind: string;
  title: string;
  content: string;
  tags: string[];
  source: string;
  confidence: number;
  pinned: boolean;
  archived: boolean;
  use_count: number;
  last_used: string | null;
  created_at: string;
  updated_at: string;
  score?: number;
  match?: string;
}

export interface MemoryDraft {
  title: string;
  content: string;
  scope: string;
  kind: string;
  tags: string[];
  confidence?: number;
  pinned?: boolean;
}

export interface MemorySaveResult {
  saved: boolean;
  duplicate?: boolean;
  exact?: boolean;
  overlap?: number;
  suggestion?: string;
  memory: Memory;
}

export interface MemoryStats {
  total: number;
  active: number;
  archived: number;
  pinned: number;
  by_kind: Record<string, number>;
  by_scope: Record<string, number>;
  review_pending: number;
  embedded: number;
  fts5: boolean;
}

export interface MemorySettings {
  auto_capture: boolean;
  recall: boolean;
  embedding_model: string;
  recall_limit: number;
  fts5: boolean;
}

export const memory = {
  list: (params: { scope?: string; kind?: string; archived?: boolean } = {}) => {
    const q = new URLSearchParams();
    if (params.scope) q.set("scope", params.scope);
    if (params.kind) q.set("kind", params.kind);
    if (params.archived) q.set("archived", "1");
    const suffix = q.toString() ? `?${q}` : "";
    return request<{ memories: Memory[] }>("GET", `/memory/list${suffix}`);
  },
  search: (query: string, scope = "", kind = "") => {
    const q = new URLSearchParams({ q: query, limit: "50" });
    if (scope) q.set("scope", scope);
    if (kind) q.set("kind", kind);
    return request<{ method: string; results: Memory[] }>(
      "GET", `/memory/search?${q}`);
  },
  stats: () =>
    request<{ stats: MemoryStats; settings: MemorySettings }>(
      "GET", "/memory/stats"),
  updateSettings: (patch: Partial<MemorySettings>) =>
    request<{ settings: MemorySettings }>("POST", "/memory/settings", patch),
  add: (draft: MemoryDraft, allowDuplicate = false) =>
    request<MemorySaveResult>("POST", "/memory/add",
      { ...draft, allow_duplicate: allowDuplicate }),
  update: (id: string, patch: Partial<MemoryDraft> & {
    pinned?: boolean; archived?: boolean;
  }) => request<MemorySaveResult>("POST", "/memory/update", { id, ...patch }),
  forget: (id: string) =>
    request<{ deleted: boolean; id: string }>("POST", "/memory/forget", { id }),
  review: () =>
    request<{ candidates: Memory[] }>("GET", "/memory/review"),
  approveReview: (id: string, edits?: Partial<MemoryDraft>) =>
    request<MemorySaveResult>("POST", "/memory/review/approve", { id, edits }),
  rejectReview: (id: string) =>
    request<{ deleted: boolean }>("POST", "/memory/review/reject", { id }),
  capture: (transcript: string) =>
    request<{ queued: number; skipped: number }>(
      "POST", "/memory/capture", { transcript }),
  exportJson: () => request<Record<string, unknown>>("GET", "/memory/export"),
  importJson: (payload: unknown) =>
    request<{ imported: number; duplicates: number; skipped: number }>(
      "POST", "/memory/import", { payload }),
};
