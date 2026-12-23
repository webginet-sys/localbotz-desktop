/**
 * Client for the Import Skill dialog: GitHub repo / any link /
 * uploaded zip-or-md -> parsed SKILL.md candidates with preview,
 * checksum and safety scan -> install the selected ones.
 * Webginet Team original. Scripts are stored, never auto-run.
 */
import { request } from "./sidecar";

export type SkillImportTab = "github" | "link" | "file";

export interface SkillCandidate {
  id: string;
  name: string;
  description: string;
  version: string;
  author: string;
  type: "skill" | "design" | "mcp";
  path: string;
  source: string;
  files: string[];
  scripts: string[];
  checksum: string;
  checksum_verified: boolean | null;
  warnings: { level: "block" | "warn"; message: string }[];
  blocked: boolean;
  installable: boolean;
  notes: string[];
  preview: string;
  installed: boolean;
}

export interface SkillParseResult {
  token: string;
  source: { kind: string; url: string; label: string };
  candidates: SkillCandidate[];
  note: string;
  needs_pasted_text?: boolean;
}

export interface SkillInstallResult {
  installed: {
    name: string; type: string; version?: string;
    checksum?: string; note?: string;
  }[];
  failures: { id: string; name?: string; error: string }[];
}

export const skillImport = {
  parse: (tab: SkillImportTab, payload: {
    url?: string; pasted_text?: string;
    upload?: { filename: string; content_b64: string };
  }) =>
    request<SkillParseResult>("POST", "/skill-import/parse",
      { tab, ...payload }),
  install: (token: string, ids: string[]) =>
    request<SkillInstallResult>("POST", "/skill-import/install",
      { token, ids }),
};

/** Read a File as base64 (chunked, no data: prefix). */
export async function fileToBase64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}
