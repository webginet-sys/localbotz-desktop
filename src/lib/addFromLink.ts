/**
 * Client for "Add from link" — paste a video/GitHub/website link or
 * upload a file, review a plain-language draft, approve to install.
 * Webginet Team original. Nothing runs without approval.
 */
import { request } from "./sidecar";

export interface DraftWarning {
  level: "block" | "warn";
  message: string;
}

export interface LinkDraft {
  type: "skill" | "mcp";
  name: string;
  description: string;
  what_it_does: string;
  steps: string[];
  tools: string[];
  requirements: string[];
  permissions: string[];
  risks: string[];
  source_url: string;
  source_kind: string;
  source_title: string;
  license: string;
  skill_md?: string;
  mcp?: { command: string; args: string[]; env_names: string[] };
  warnings: DraftWarning[];
  blocked: boolean;
}

export interface AnalyzeResult {
  source: {
    kind: string; url: string; title: string; license: string;
    needs_pasted_text: boolean; note: string;
  };
  draft: LinkDraft | null;
  needs_pasted_text: boolean;
}

export interface McpServer {
  id: string;
  name: string;
  command: string;
  args: string[];
  env: Record<string, string>;
  enabled: boolean;
  status: string;
  tools: string[];
  error: string;
}

export const addFromLink = {
  analyze: (url: string, pastedText: string,
            upload?: { filename: string; content_b64: string }) =>
    request<AnalyzeResult>("POST", "/add-from-link/analyze",
      { url, pasted_text: pastedText, upload }),
  install: (draft: LinkDraft, envValues: Record<string, string>) =>
    request<{
      installed: boolean; type?: string; note?: string;
      skill?: { name: string }; server?: McpServer;
    }>("POST", "/add-from-link/install",
      { draft, approved: true, env_values: envValues }),
  mcpServers: () =>
    request<{ servers: McpServer[] }>("GET", "/library/mcp"),
  mcpTest: (id: string) =>
    request<McpServer>("POST", `/library/mcp/${id}/restart`, {}),
  mcpSetEnabled: (id: string, enabled: boolean) =>
    request<McpServer>("PATCH", `/library/mcp/${id}`, { enabled }),
  mcpRemove: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/library/mcp/${id}`),
};

const LINK_RE = /https?:\/\/[^\s)]+/;
const ADD_RE = /\b(add|install|use)\b[^.]*\b(skill|mcp|tool)\b/i;

/** "Show to agent" shortcut: a chat message with a link + "add this
 * skill/MCP" routes to the wizard with the link prefilled. */
export function detectAddFromLink(text: string): string | null {
  const link = text.match(LINK_RE)?.[0];
  if (!link || !ADD_RE.test(text)) return null;
  return link;
}

export function openAddFromLink(url: string) {
  try {
    sessionStorage.setItem("localbotz:add-from-link", url);
  } catch { /* storage unavailable — wizard still opens */ }
  window.dispatchEvent(
    new CustomEvent("localbotz-open-view", { detail: "addlink" }));
}

export function takePrefilledLink(): string {
  try {
    const url = sessionStorage.getItem("localbotz:add-from-link") ?? "";
    sessionStorage.removeItem("localbotz:add-from-link");
    return url;
  } catch {
    return "";
  }
}
