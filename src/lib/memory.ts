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

export const MEMORY_TYPES = [
  "episodic", "semantic", "procedural", "working",
] as const;
export type MemoryType = (typeof MEMORY_TYPES)[number];

export const TRUST_LEVELS = [
  "user", "verified", "team", "agent", "import", "external",
  "untrusted",
] as const;

export interface ScoreExplain {
  vector?: number; fts?: number; keyword?: number; graph?: number;
  relevance?: number; recency?: number; pinned?: number;
  use_count?: number; trust?: number; confidence?: number;
  total: number; reasons?: string[];
}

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
  memory_type?: string;
  session_id?: string;
  expires_at?: string | null;
  valid_from?: string | null;
  valid_until?: string | null;
  superseded_by?: string | null;
  trust_level?: string;
  trust_score?: number;
  quarantined?: boolean;
  integrity_ok?: boolean;
  reason?: string;
  explain?: ScoreExplain;
}

export interface MemoryDraft {
  title: string;
  content: string;
  scope: string;
  kind: string;
  tags: string[];
  confidence?: number;
  pinned?: boolean;
  memory_type?: string;
  session_id?: string;
  ttl_seconds?: number;
  trust_level?: string;
  valid_from?: string;
  valid_until?: string;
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
  by_type?: Record<string, number>;
  entities?: number;
  edges?: number;
  quarantined?: number;
  superseded?: number;
  last_consolidation?: { at: string; dry_run: boolean } | null;
}

export interface MemorySettings {
  auto_capture: boolean;
  recall: boolean;
  embedding_model: string;
  recall_limit: number;
  fts5: boolean;
  consolidation_nightly?: boolean;
  consolidation_hour?: number;
  graph_model_extraction?: boolean;
  working_ttl_hours?: number;
}

export interface GraphEntity {
  id: string; name: string; type: string; scope: string;
  mention_count: number; memory_count?: number;
}
export interface GraphEdge {
  id: string; src_entity_id: string; dst_entity_id: string;
  src_name?: string; dst_name?: string; relation: string;
  weight?: number;
}
export interface ConsolidationReport {
  dry_run: boolean; at: string; examined: number;
  actions: { type: string; detail?: string; title?: string;
             subject?: string }[];
  counts: Record<string, number>; proposals: number;
  proposals_queued?: number; note?: string;
}
export interface ConnectorProvider {
  id: string; label: string; note: string; default_base_url: string;
  needs_vectors: boolean; self_hosted: boolean; enabled: boolean;
  base_url: string; collection: string; collection_id: string;
  agent_id: string; database: string; user_id: string;
  key_saved: boolean; last_sync: string | null; last_status: string;
}
export interface BenchmarkResult {
  k: number; seeded: boolean; hit_rate_at_k: number; hits: number;
  total: number; mean_latency_ms: number; mrr: number;
  cases: { query: string; expected_title: string; hit: boolean;
           rank: number | null; latency_ms: number; method: string;
           top: string[] }[];
}

export const memory = {
  list: (params: { scope?: string; kind?: string; archived?: boolean;
                   type?: string; asOf?: string;
                   superseded?: boolean } = {}) => {
    const q = new URLSearchParams();
    if (params.scope) q.set("scope", params.scope);
    if (params.kind) q.set("kind", params.kind);
    if (params.archived) q.set("archived", "1");
    if (params.type) q.set("type", params.type);
    if (params.asOf) q.set("as_of", params.asOf);
    if (params.superseded) q.set("superseded", "1");
    const suffix = q.toString() ? `?${q}` : "";
    return request<{ memories: Memory[] }>("GET", `/memory/list${suffix}`);
  },
  search: (query: string, scope = "", kind = "", type = "",
           asOf = "") => {
    const q = new URLSearchParams({ q: query, limit: "50" });
    if (scope) q.set("scope", scope);
    if (kind) q.set("kind", kind);
    if (type) q.set("type", type);
    if (asOf) q.set("as_of", asOf);
    return request<{ method: string; hybrid?: boolean;
                     signals?: string[]; results: Memory[] }>(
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
  supersede: (id: string, draft: MemoryDraft) =>
    request<MemorySaveResult & { superseded: Memory }>(
      "POST", "/memory/supersede", { id, ...draft }),
  expireWorking: () =>
    request<{ expired: number }>("POST", "/memory/expire-working", {}),
  graph: () =>
    request<{ entities: GraphEntity[]; edges: GraphEdge[] }>(
      "GET", "/memory/graph"),
  entityMemories: (entity: string) =>
    request<{ entity: GraphEntity; memories: Memory[] }>(
      "GET", `/memory/graph/entity?entity=${encodeURIComponent(entity)}`),
  neighbors: (entity: string, depth = 1) =>
    request<{ entity: GraphEntity; entities: GraphEntity[];
              edges: GraphEdge[]; memories: Memory[] }>(
      "GET", `/memory/graph/neighbors?entity=${
        encodeURIComponent(entity)}&depth=${depth}`),
  consolidate: (dryRun: boolean) =>
    request<ConsolidationReport>("POST", "/memory/consolidate",
      { dry_run: dryRun }),
  consolidation: () =>
    request<{ last: ConsolidationReport | null;
              settings: MemorySettings }>(
      "GET", "/memory/consolidation"),
  benchmark: (k = 5) =>
    request<BenchmarkResult>("POST", "/memory/benchmark",
      { k, seed: true }),
  connectors: () =>
    request<{ local_default: boolean;
              providers: ConnectorProvider[] }>(
      "GET", "/memory/connectors"),
  configureConnector: (provider: string,
                       patch: Record<string, unknown>) =>
    request<{ configured: string; key_saved: boolean }>(
      "POST", "/memory/connectors/configure", { provider, ...patch }),
  testConnector: (provider: string) =>
    request<{ provider: string; ok: boolean; error?: string }>(
      "POST", "/memory/connectors/test", { provider }),
  syncConnector: (provider: string, direction: string) =>
    request<Record<string, unknown>>(
      "POST", "/memory/connectors/sync", { provider, direction }),
};
