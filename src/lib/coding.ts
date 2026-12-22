/**
 * Client for LocalBotz coding features (Coding Agent + App Builder).
 *
 * Original Webginet Team implementation. Coding tasks run only on
 * the user's own official provider API keys (via the Hub aliases)
 * or on a local model (engine:loaded) — no pooled consumer logins,
 * cookies or proxies are involved anywhere in this flow.
 *
 * Every change an agent proposes comes back as a diff the user can
 * accept or reject file by file, commands and commits need an
 * explicit approval tick, and nothing here publishes or hosts
 * anything: export produces a zip on the user's own computer.
 */
import { request } from "./sidecar";

/* ------------------------------------------------------------------ */
/* Shared                                                              */
/* ------------------------------------------------------------------ */

export const CODING_MODELS = [
  { id: "hub-cheap", label: "hub-cheap (lowest cost)" },
  { id: "hub-fast", label: "hub-fast (quickest)" },
  { id: "hub-quality", label: "hub-quality (best answer)" },
  { id: "engine:loaded", label: "engine:loaded (local model, free)" },
] as const;

export type CodingModel = (typeof CODING_MODELS)[number]["id"];

/* ------------------------------------------------------------------ */
/* Project + files                                                     */
/* ------------------------------------------------------------------ */

export interface CodingProject {
  path: string;
  name: string;
  is_git: boolean;
  branch: string | null;
}

/** One row of the file tree, flattened for display. */
export interface TreeNode {
  path: string;
  name: string;
  type: "file" | "dir";
  depth: number;
}

export interface OpenProjectResult {
  project: CodingProject;
  tree: TreeNode[];
}

export interface CodingFile {
  path: string;
  content: string;
  language: string;
}

/* ------------------------------------------------------------------ */
/* Agent turns                                                         */
/* ------------------------------------------------------------------ */

export interface TurnStage {
  name: string;
  status: string; // e.g. pending | running | done | error | skipped
  output: string;
}

export interface TurnChange {
  path: string;
  diff: string;
  status: string; // e.g. pending | accepted | rejected
  is_new: boolean;
}

export interface CodingTurn {
  id: string;
  task: string;
  stages: TurnStage[];
  changes: TurnChange[];
  summary: string;
  coding_guidelines?: boolean;
  diff_warnings?: { kind: string; path?: string;
    message: string }[];
}

export interface InstructionsPreview {
  project: string;
  detected: { name: string; languages: string[];
    test_command: string; build_command: string;
    is_git: boolean };
  files: { target: string; path: string; action: string;
    exists: boolean; diff: string; current_hash: string;
    new_hash: string }[];
}

/** The pipeline stages, in order, shown while a task runs and used
 * to order/label whatever the backend returns. */
export const PIPELINE_STAGES = [
  "Context finder",
  "Planner",
  "Implementer",
  "Reviewer",
  "Tester",
] as const;

export interface CommandResult {
  exit_code: number;
  output: string;
}

export interface GitStatus {
  branch: string | null;
  files: { path: string; status: string }[];
  diff: string;
}

export interface Worktree {
  name: string;
  path: string;
  branch: string;
  changed_files?: number;
  diff_stat?: string;
}

/* ------------------------------------------------------------------ */
/* App Builder                                                         */
/* ------------------------------------------------------------------ */

export type AppTemplate = "static" | "react";

export interface AppFile {
  path: string;
  size: number;
}

export interface GeneratedApp {
  slug: string;
  name: string;
  path: string;
  template: AppTemplate | string;
  generated_by: string;
  files: AppFile[];
}

export interface DeployGuide {
  id: string;
  title: string;
  steps: string[];
  commands: string[];
}

/* ------------------------------------------------------------------ */
/* Custom agents                                                       */
/* ------------------------------------------------------------------ */

export interface CustomAgent {
  name: string;
  model: string;
  tools: string[];
  prompt: string;
}

/* ------------------------------------------------------------------ */
/* Defensive tree normalisation                                        */
/* ------------------------------------------------------------------ */

interface RawTreeNode {
  path?: unknown;
  name?: unknown;
  type?: unknown;
  depth?: unknown;
  children?: unknown;
}

function nodeType(raw: unknown, hasChildren: boolean): "file" | "dir" {
  const t = String(raw ?? "").toLowerCase();
  if (t === "dir" || t === "directory" || t === "folder") return "dir";
  if (t === "file") return "file";
  return hasChildren ? "dir" : "file";
}

/**
 * Flatten a backend file tree into display rows. Handles both
 * shapes defensively: nested nodes with `children`, and a flat
 * list carrying a numeric `depth` per row.
 */
export function normalizeTree(raw: unknown): TreeNode[] {
  if (!Array.isArray(raw)) return [];
  const out: TreeNode[] = [];
  const walk = (nodes: unknown[], depth: number) => {
    for (const item of nodes) {
      if (!item || typeof item !== "object") continue;
      const n = item as RawTreeNode;
      const path = typeof n.path === "string" ? n.path : "";
      const fallbackName = path.split(/[\\/]/).filter(Boolean).pop() ?? path;
      const name = typeof n.name === "string" && n.name ? n.name : fallbackName;
      if (!path && !name) continue;
      const children = Array.isArray(n.children) ? n.children : null;
      const ownDepth =
        typeof n.depth === "number" && Number.isFinite(n.depth)
          ? Math.max(0, Math.floor(n.depth))
          : depth;
      out.push({
        path: path || name,
        name,
        type: nodeType(n.type, Boolean(children && children.length)),
        depth: ownDepth,
      });
      if (children && children.length) walk(children, ownDepth + 1);
    }
  };
  walk(raw, 0);
  return out;
}

/* ------------------------------------------------------------------ */
/* Tiny syntax highlighter (no dependencies)                           */
/* ------------------------------------------------------------------ */

export type TokenKind =
  | "keyword"
  | "string"
  | "comment"
  | "number"
  | "plain";

export interface CodeToken {
  text: string;
  kind: TokenKind;
}

const KEYWORDS = new Set([
  "async", "await", "break", "case", "catch", "class", "const",
  "continue", "def", "default", "delete", "do", "else", "export",
  "extends", "false", "finally", "for", "from", "function", "if",
  "import", "in", "instanceof", "interface", "let", "new", "None",
  "null", "of", "pass", "private", "protected", "public", "return",
  "static", "super", "switch", "this", "throw", "true", "try",
  "type", "typeof", "undefined", "var", "void", "while", "yield",
  "True", "False", "lambda", "with", "as", "not", "and", "or",
  "enum", "struct", "impl", "fn", "pub", "mut", "package", "func",
  "go", "defer", "SELECT", "FROM", "WHERE", "INSERT", "UPDATE",
]);

const TOKEN_RE =
  /(\/\/[^\n]*|#[^\n]*|\/\*[\s\S]*?\*\/|<!--[\s\S]*?-->)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|\b(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\b|([A-Za-z_$][\w$]*)/g;

/**
 * Split code into coloured tokens: comments, strings, numbers and
 * keywords. Everything else stays plain. Good enough for a readable
 * preview; it is not a real parser.
 */
export function tokenizeCode(code: string): CodeToken[] {
  const tokens: CodeToken[] = [];
  let last = 0;
  for (const m of code.matchAll(TOKEN_RE)) {
    const idx = m.index ?? 0;
    if (idx > last) tokens.push({ text: code.slice(last, idx), kind: "plain" });
    const [whole, comment, str, num, word] = m;
    if (comment !== undefined) tokens.push({ text: whole, kind: "comment" });
    else if (str !== undefined) tokens.push({ text: whole, kind: "string" });
    else if (num !== undefined) tokens.push({ text: whole, kind: "number" });
    else if (word !== undefined)
      tokens.push({ text: whole, kind: KEYWORDS.has(word) ? "keyword" : "plain" });
    last = idx + whole.length;
  }
  if (last < code.length) tokens.push({ text: code.slice(last), kind: "plain" });
  return tokens;
}

/** Tailwind classes per token kind (light + dark). */
export const TOKEN_CLASS: Record<TokenKind, string> = {
  keyword: "text-purple-700 dark:text-purple-300",
  string: "text-green-700 dark:text-green-300",
  comment: "italic text-gray-400 dark:text-slate-500",
  number: "text-orange-600 dark:text-orange-300",
  plain: "",
};

/** Colour class for one line of a unified diff. */
export function diffLineClass(line: string): string {
  if (line.startsWith("+++") || line.startsWith("---"))
    return "font-semibold text-gray-600 dark:text-slate-300";
  if (line.startsWith("+"))
    return "bg-green-50 text-green-900 dark:bg-green-950 dark:text-green-100";
  if (line.startsWith("-"))
    return "bg-red-50 text-red-900 dark:bg-red-950 dark:text-red-100";
  if (line.startsWith("@@"))
    return "bg-teal-50 text-teal-900 dark:bg-teal-950 dark:text-teal-100";
  return "";
}

export function formatBytes(size: number | undefined): string {
  if (size === undefined || !Number.isFinite(size)) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * Build a self-contained preview document for a static app: take
 * index.html and inline any linked .css / .js files from the app's
 * own file contents, so the iframe needs no server.
 */
export function buildStaticPreview(
  contents: Record<string, string>,
): string | null {
  const indexKey = Object.keys(contents).find(
    (p) => p === "index.html" || p.endsWith("/index.html"),
  );
  if (!indexKey) return null;
  let html = contents[indexKey];

  const lookup = (href: string): string | undefined => {
    const clean = href.replace(/^\.?\//, "").split(/[?#]/)[0];
    if (contents[clean] !== undefined) return contents[clean];
    const base = clean.split("/").pop() ?? clean;
    const key = Object.keys(contents).find(
      (p) => p === base || p.endsWith(`/${base}`),
    );
    return key ? contents[key] : undefined;
  };

  html = html.replace(
    /<link\b[^>]*href=["']([^"']+\.css)["'][^>]*>/gi,
    (tag, href: string) => {
      const css = lookup(href);
      return css === undefined ? tag : `<style>\n${css}\n</style>`;
    },
  );
  html = html.replace(
    /<script\b[^>]*src=["']([^"']+\.js)["'][^>]*>\s*<\/script>/gi,
    (tag, src: string) => {
      const js = lookup(src);
      return js === undefined
        ? tag
        : `<script>\n${js.replace(/<\/script>/gi, "<\\/script>")}\n</script>`;
    },
  );
  return html;
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

export const coding = {
  openProject: async (path: string): Promise<OpenProjectResult> => {
    const r = await request<{ project: CodingProject; tree: unknown }>(
      "POST",
      "/coding/project/open",
      { path },
    );
    return { project: r.project, tree: normalizeTree(r.tree) };
  },

  readFile: (project: string, path: string) =>
    request<CodingFile>("POST", "/coding/file/read", { project, path }),

  writeFile: (project: string, path: string, content: string) =>
    request<{ ok: boolean }>("POST", "/coding/file/write", {
      project,
      path,
      content,
    }),

  guidelines: () =>
    request<{ coding_guidelines: boolean }>(
      "GET", "/coding/guidelines"),

  setGuidelines: (enabled: boolean) =>
    request<{ coding_guidelines: boolean }>(
      "POST", "/coding/guidelines", { enabled }),

  previewInstructions: (project: string, targets: string[]) =>
    request<InstructionsPreview>(
      "POST", "/coding/instructions/preview",
      { project, targets }),

  applyInstructions: (project: string, targets: string[],
    expectedHashes: Record<string, string>) =>
    request<{ written: { path: string; action: string }[] }>(
      "POST", "/coding/instructions/apply",
      { project, targets, approved: true,
        expected_hashes: expectedHashes }),

  runTask: (project: string, task: string, model: string) =>
    request<{ turn: CodingTurn }>("POST", "/coding/task", {
      project,
      task,
      model,
    }),

  acceptTurn: (turnId: string, path?: string) =>
    request<{ turn: CodingTurn }>("POST", "/coding/turn/accept", {
      turn_id: turnId,
      ...(path ? { path } : {}),
    }),

  rejectTurn: (turnId: string, path?: string) =>
    request<{ turn: CodingTurn }>("POST", "/coding/turn/reject", {
      turn_id: turnId,
      ...(path ? { path } : {}),
    }),

  undoTurn: (turnId: string) =>
    request<{ turn: CodingTurn }>("POST", "/coding/turn/undo", {
      turn_id: turnId,
    }),

  runCommand: (project: string, command: string, approved: boolean) =>
    request<CommandResult>("POST", "/coding/command", {
      project,
      command,
      approved,
    }),

  gitStatus: (project: string) =>
    request<GitStatus>("POST", "/coding/git/status", { project }),

  gitCommit: (project: string, message: string, approved: boolean) =>
    request<{ ok: boolean; output: string }>("POST", "/coding/git/commit", {
      project,
      message,
      approved,
    }),

  createWorktree: (project: string, name: string) =>
    request<{ worktree: Worktree }>("POST", "/coding/worktrees/create", {
      project,
      name,
    }),

  listWorktrees: (project: string) =>
    request<{ worktrees: Worktree[] }>("POST", "/coding/worktrees/list", {
      project,
    }),

  removeWorktree: (project: string, name: string, force: boolean) =>
    request<{ ok: boolean }>("POST", "/coding/worktrees/remove", {
      project,
      name,
      force,
    }),

  mergeWorktree: (project: string, name: string, approved: boolean) =>
    request<{ ok: boolean; output: string }>(
      "POST",
      "/coding/worktrees/merge",
      { project, name, approved },
    ),

  generateApp: (name: string, description: string, template: AppTemplate) =>
    request<{ app: GeneratedApp }>("POST", "/coding/app/generate", {
      name,
      description,
      template,
    }),

  listApps: () => request<{ apps: GeneratedApp[] }>("GET", "/coding/app/list"),

  readAppFile: (slug: string, path: string) =>
    request<{ path: string; content: string }>("POST", "/coding/app/read", {
      slug,
      path,
    }),

  writeAppFile: (slug: string, path: string, content: string) =>
    request<{ ok: boolean }>("POST", "/coding/app/write", {
      slug,
      path,
      content,
    }),

  exportApp: (slug: string) =>
    request<{ zip_path: string; filename: string }>(
      "POST",
      "/coding/app/export",
      { slug },
    ),

  deployGuides: () =>
    request<{ guides: DeployGuide[] }>("GET", "/coding/app/deploy-guides"),

  saveAgent: (agent: CustomAgent) =>
    request<{ ok?: boolean; agent?: CustomAgent }>(
      "POST",
      "/coding/agents/save",
      { agent },
    ),

  listAgents: () =>
    request<{ agents: CustomAgent[] }>("GET", "/coding/agents/list"),

  runAgent: (name: string, input: string) =>
    request<{ output: string }>("POST", "/coding/agents/run", { name, input }),
};
