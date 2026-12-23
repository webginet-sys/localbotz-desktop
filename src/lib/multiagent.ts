/**
 * Client for LocalBotz multi-agent features (Team Chat, Canvas,
 * Notebook, encrypted backup and the safety switch).
 *
 * Original Webginet Team implementation. Agents run only on the
 * user's own official provider API keys (via the Hub aliases) or on
 * local models (engine:loaded) — no pooled consumer logins, cookies
 * or proxies are involved anywhere in this flow.
 */
import { request } from "./sidecar";

/* ------------------------------------------------------------------ */
/* Team Chat                                                           */
/* ------------------------------------------------------------------ */

export type TeamMode =
  | "parallel"
  | "review"
  | "relay"
  | "commander"
  | "broadcast";

export interface TeamAgent {
  name: string;
  role: string;
  model: string;
  use_memory?: boolean;
  skills?: string[];
}

export interface MemoryUsed {
  id: string;
  title: string;
  kind: string;
  scope: string;
}

export interface TeamMessage {
  agent: string;
  role: string;
  model: string;
  kind: string;
  text: string;
  tokens: number;
  cost_usd: number;
  provider: string;
  error: string | null;
  memories_used?: MemoryUsed[];
  skills_used?: string[];
}

export interface TeamTotals {
  tokens: number;
  cost_usd: number;
}

export interface TeamTranscript {
  id: string;
  mode: string;
  prompt: string;
  agents: TeamAgent[];
  messages: TeamMessage[];
  totals: TeamTotals;
  created_at: string;
}

export interface TeamRunResult {
  transcript: TeamTranscript;
  markdown: string;
}

export interface TranscriptSummary {
  id: string;
  mode: string;
  prompt: string;
  created_at: string;
  agents: TeamAgent[];
  totals: TeamTotals;
}

/* ------------------------------------------------------------------ */
/* Notebook                                                            */
/* ------------------------------------------------------------------ */

export interface Note {
  id: string;
  title: string;
  body: string;
  created_at?: string;
  updated_at?: string;
}

/* ------------------------------------------------------------------ */
/* Canvas                                                              */
/* ------------------------------------------------------------------ */

export type CanvasNodeType =
  | "prompt"
  | "model"
  | "tool"
  | "video"
  | "note"
  | "output";

export interface CanvasNodeConfig {
  text?: string;
  model?: string;
  tool?: string;
  approved?: boolean;
}

export interface CanvasNode {
  id: string;
  type: CanvasNodeType;
  x: number;
  y: number;
  label?: string;
  config: CanvasNodeConfig;
}

export interface CanvasEdge {
  id: string;
  from: string;
  to: string;
}

export interface CanvasWorkflow {
  id?: string;
  name: string;
  nodes: CanvasNode[];
  edges: CanvasEdge[];
  created_at?: string;
  updated_at?: string;
}

export interface CanvasNodeResult {
  text?: string;
  output?: string;
  error?: string | null;
  tokens?: number;
  cost_usd?: number;
  provider?: string;
  model?: string;
}

export interface CanvasRunResult {
  order: string[];
  results: Record<string, CanvasNodeResult>;
  totals: TeamTotals;
}

/* ------------------------------------------------------------------ */
/* Backup & safety                                                     */
/* ------------------------------------------------------------------ */

export interface BackupExport {
  filename: string;
  content_b64: string;
  includes_vault: boolean;
  warning: string;
  checksum: string;
  checksum_sha256?: string;
}

export interface BackupImport {
  imported: string[] | Record<string, unknown> | boolean;
  warning: string;
}

export interface SafetyStatus {
  stopped: boolean;
  reason: string;
  ts: string | number | null;
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

export const multiagent = {
  teamRun: (mode: TeamMode, prompt: string, agents: TeamAgent[]) =>
    request<TeamRunResult>("POST", "/team/run", { mode, prompt, agents }),

  teamBroadcast: (prompt: string, agents: TeamAgent[]) =>
    request<TeamRunResult>("POST", "/team/broadcast", { prompt, agents }),

  transcripts: () =>
    request<{ transcripts: TranscriptSummary[] }>("GET", "/team/transcripts"),

  transcript: (id: string) =>
    request<TeamRunResult>(
      "GET",
      `/team/transcripts/${encodeURIComponent(id)}`,
    ),

  deleteTranscript: (id: string) =>
    request<{ ok?: boolean }>("POST", "/team/transcripts/delete", { id }),

  notes: (q?: string) =>
    request<{ notes: Note[] }>(
      "GET",
      q ? `/notebook?q=${encodeURIComponent(q)}` : "/notebook",
    ),

  createNote: (title: string, body: string) =>
    request<{ note: Note }>("POST", "/notebook", { title, body }),

  updateNote: (id: string, title: string, body: string) =>
    request<{ note: Note }>("POST", "/notebook/update", { id, title, body }),

  deleteNote: (id: string) =>
    request<{ ok?: boolean }>("POST", "/notebook/delete", { id }),

  workflows: () =>
    request<{ workflows: CanvasWorkflow[] }>("GET", "/canvas/workflows"),

  saveWorkflow: (workflow: CanvasWorkflow) =>
    request<{ workflow: CanvasWorkflow }>("POST", "/canvas/workflows", {
      ...(workflow.id ? { id: workflow.id } : {}),
      name: workflow.name,
      nodes: workflow.nodes,
      edges: workflow.edges,
    }),

  deleteWorkflow: (id: string) =>
    request<{ ok?: boolean }>("POST", "/canvas/delete", { id }),

  runCanvas: (workflow: CanvasWorkflow, input: string) =>
    request<CanvasRunResult>("POST", "/canvas/run", { workflow, input }),

  backupExport: async (password: string, includeVault: boolean) => {
    const r = await request<BackupExport>("POST", "/backup/export", {
      password,
      include_vault: includeVault,
    });
    return { ...r, checksum: r.checksum ?? r.checksum_sha256 ?? "" };
  },

  backupImport: (password: string, contentB64: string) =>
    request<BackupImport>("POST", "/backup/import", {
      password,
      content_b64: contentB64,
    }),

  safetyStatus: () => request<SafetyStatus>("GET", "/safety/status"),

  emergencyStop: (reason: string) =>
    request<SafetyStatus>("POST", "/safety/emergency-stop", { reason }),

  safetyResume: () => request<SafetyStatus>("POST", "/safety/resume", {}),
};

/** Download text content as a file (markdown / JSON export). */
export function downloadText(filename: string, text: string, type = "text/plain") {
  const blob = new Blob([text], { type });
  downloadBlob(filename, blob);
}

/** Download a Blob as a file. */
export function downloadBlob(filename: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Decode base64 into a Blob (for the .lbbackup download). */
export function base64ToBlob(b64: string, type = "application/octet-stream"): Blob {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new Blob([bytes], { type });
}

/** Read a File as base64 (without the data: prefix). */
export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read that file."));
    reader.onload = () => {
      const result = String(reader.result ?? "");
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.readAsDataURL(file);
  });
}
