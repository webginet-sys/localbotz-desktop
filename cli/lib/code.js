/*
 * LocalBotz CLI — "code" command helpers: project context collection,
 * strict proposal parsing, and safe file application.
 *
 * Safety rules (by design, not configurable):
 *  - Nothing is written without --apply (enforced in cli.js).
 *  - --apply only accepts a strict JSON { files: [{path, content}] }.
 *  - Every path must resolve inside the target folder: absolute paths,
 *    drive letters, ".." traversal and symlink escapes are rejected.
 *  - All files are validated before any file is written.
 *  - Existing files are backed up under .localbotz-backup/<timestamp>/.
 *
 * Original implementation by the Webginet Team (www.webginet.com).
 */

import fs from 'node:fs';
import path from 'node:path';

export const MAX_TREE_ENTRIES = 400;
export const MAX_CONTEXT_FILES = 12;
export const MAX_FILE_BYTES = 16 * 1024;
export const MAX_CONTEXT_BYTES = 96 * 1024;
export const MAX_PROPOSAL_FILES = 50;
export const MAX_PROPOSAL_FILE_BYTES = 512 * 1024;

const SKIP_DIRS = new Set([
  '.git', 'node_modules', 'dist', 'build', 'target', '.next', '.venv',
  'venv', '__pycache__', '.localbotz-backup', '.idea', '.vscode',
]);

const TEXT_EXTENSIONS = new Set([
  '.js', '.mjs', '.cjs', '.ts', '.tsx', '.jsx', '.py', '.rs', '.go',
  '.java', '.c', '.h', '.cpp', '.hpp', '.cs', '.rb', '.php', '.sh',
  '.ps1', '.bat', '.html', '.css', '.scss', '.json', '.toml', '.yaml',
  '.yml', '.md', '.txt', '.sql', '.xml', '.ini', '.cfg', '.env.example',
]);

const ENTRY_NAMES = new Set([
  'package.json', 'readme.md', 'main.py', 'app.py', 'index.js',
  'index.ts', 'main.js', 'main.ts', 'cargo.toml', 'pyproject.toml',
]);

function isTextFile(name) {
  const lower = name.toLowerCase();
  if (ENTRY_NAMES.has(lower)) return true;
  if (lower === 'dockerfile' || lower === 'makefile') return true;
  return TEXT_EXTENSIONS.has(path.extname(lower));
}

/**
 * Walk `rootDir` (bounded) and return relative file paths.
 * Skips VCS/dependency/build folders and hidden files, except a small
 * allowlist of well-known config names.
 */
export function listProjectFiles(rootDir, { maxEntries = MAX_TREE_ENTRIES } = {}) {
  const files = [];
  const queue = [''];
  while (queue.length > 0 && files.length < maxEntries) {
    const rel = queue.shift();
    let entries;
    try {
      entries = fs.readdirSync(path.join(rootDir, rel), { withFileTypes: true });
    } catch {
      continue;
    }
    entries.sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      if (files.length >= maxEntries) break;
      const childRel = rel ? `${rel}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        if (!SKIP_DIRS.has(entry.name) && !entry.name.startsWith('.')) {
          queue.push(childRel);
        }
      } else if (entry.isFile()) {
        if (entry.name.startsWith('.') && entry.name !== '.env.example') continue;
        files.push(childRel);
      }
    }
  }
  return files.sort();
}

function relevanceScore(relPath, taskWords) {
  const lower = relPath.toLowerCase();
  let score = 0;
  if (ENTRY_NAMES.has(path.basename(lower))) score += 3;
  if (!lower.includes('/')) score += 1; // top-level files first
  for (const word of taskWords) {
    if (word.length >= 3 && lower.includes(word)) score += 5;
  }
  return score;
}

/**
 * Build the context sent to the hub: the file tree plus contents of a
 * few small, relevant text files. Bounded so a huge repo cannot blow
 * up the prompt (or your provider bill).
 */
export function collectContext(rootDir, task) {
  const tree = listProjectFiles(rootDir);
  const taskWords = String(task || '').toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const candidates = tree
    .filter((rel) => isTextFile(rel))
    .map((rel) => ({ rel, score: relevanceScore(rel, taskWords) }))
    .sort((a, b) => b.score - a.score || a.rel.localeCompare(b.rel));

  const included = [];
  let totalBytes = 0;
  for (const { rel } of candidates) {
    if (included.length >= MAX_CONTEXT_FILES) break;
    let stat;
    try {
      stat = fs.statSync(path.join(rootDir, rel));
    } catch {
      continue;
    }
    if (!stat.isFile() || stat.size > MAX_FILE_BYTES) continue;
    if (totalBytes + stat.size > MAX_CONTEXT_BYTES) continue;
    let content;
    try {
      content = fs.readFileSync(path.join(rootDir, rel), 'utf8');
    } catch {
      continue;
    }
    if (content.includes('\0')) continue; // binary that slipped through
    included.push({ path: rel, content });
    totalBytes += stat.size;
  }
  return { tree, included };
}

export function buildCodePrompt(task, context) {
  const treeText = context.tree.length > 0 ? context.tree.join('\n') : '(empty folder)';
  const filesText = context.included
    .map((f) => `--- FILE: ${f.path} ---\n${f.content}`)
    .join('\n\n');
  return [
    `Task: ${task}`,
    '',
    'Project file tree (relative paths):',
    treeText,
    '',
    filesText
      ? `Contents of selected files:\n\n${filesText}`
      : 'No file contents were included (empty or binary-only project).',
    '',
    'Reply with a short summary of the change, then exactly one JSON',
    'code block in this strict shape (complete new content per file,',
    'paths relative to the project root, no absolute paths, no ".."):',
    '```json',
    '{"summary": "what changed and why", "files": [{"path": "src/example.js", "content": "full file content"}]}',
    '```',
    'Only include files that need to change or be created.',
  ].join('\n');
}

/**
 * Extract and validate the strict JSON proposal from a model reply.
 * Returns { summary, files: [{path, content}] } or throws with a
 * clear reason. Accepts a fenced ```json block or a bare JSON object.
 */
export function extractCodeProposal(text) {
  if (typeof text !== 'string' || text.trim() === '') {
    throw new Error('The model reply was empty, so there is no proposal to apply.');
  }
  const candidates = [];
  const fence = /```(?:json)?\s*([\s\S]*?)```/gi;
  let match;
  while ((match = fence.exec(text)) !== null) candidates.push(match[1].trim());
  candidates.push(text.trim());
  // Last resort: first "{" to last "}" in the reply.
  const firstBrace = text.indexOf('{');
  const lastBrace = text.lastIndexOf('}');
  if (firstBrace !== -1 && lastBrace > firstBrace) {
    candidates.push(text.slice(firstBrace, lastBrace + 1));
  }

  let parsed = null;
  for (const candidate of candidates) {
    try {
      const value = JSON.parse(candidate);
      if (value && typeof value === 'object' && Array.isArray(value.files)) {
        parsed = value;
        break;
      }
    } catch {
      // try the next candidate
    }
  }
  if (!parsed) {
    throw new Error(
      'No strict JSON proposal found in the model reply. Expected ' +
        '{"summary": "...", "files": [{"path": "...", "content": "..."}]}. ' +
        'Nothing was written. Try again, or apply the change manually.',
    );
  }
  return validateProposal(parsed);
}

export function validateProposal(parsed) {
  const files = parsed.files;
  if (!Array.isArray(files) || files.length === 0) {
    throw new Error('The proposal contains no files. Nothing was written.');
  }
  if (files.length > MAX_PROPOSAL_FILES) {
    throw new Error(
      `The proposal touches ${files.length} files (limit ${MAX_PROPOSAL_FILES}). ` +
        'Split the task into smaller steps. Nothing was written.',
    );
  }
  const seen = new Set();
  const clean = files.map((file, index) => {
    if (!file || typeof file !== 'object') {
      throw new Error(`Proposal file #${index + 1} is not an object. Nothing was written.`);
    }
    const rel = validateRelativePath(file.path);
    if (typeof file.content !== 'string') {
      throw new Error(`Proposal file "${rel}" has no string "content". Nothing was written.`);
    }
    if (Buffer.byteLength(file.content, 'utf8') > MAX_PROPOSAL_FILE_BYTES) {
      throw new Error(`Proposal file "${rel}" is too large to apply safely. Nothing was written.`);
    }
    if (seen.has(rel)) {
      throw new Error(`Proposal lists "${rel}" twice. Nothing was written.`);
    }
    seen.add(rel);
    return { path: rel, content: file.content };
  });
  return {
    summary: typeof parsed.summary === 'string' ? parsed.summary.trim() : '',
    files: clean,
  };
}

/**
 * Validate a model-supplied relative path. Rejects absolute paths,
 * Windows drive/UNC paths, NUL bytes, empty segments and any ".."
 * traversal. Returns the normalized POSIX-style relative path.
 */
export function validateRelativePath(rawPath) {
  if (typeof rawPath !== 'string' || rawPath.trim() === '') {
    throw new Error('A proposal file has an empty path. Nothing was written.');
  }
  const p = rawPath.trim();
  if (p.includes('\0')) {
    throw new Error(`Proposal path "${rawPath}" contains a NUL byte. Nothing was written.`);
  }
  if (path.posix.isAbsolute(p) || path.win32.isAbsolute(p) || /^[a-zA-Z]:/.test(p) || p.startsWith('\\\\')) {
    throw new Error(`Proposal path "${rawPath}" is absolute; only paths inside the project are allowed. Nothing was written.`);
  }
  const rawSegments = p.replace(/\\/g, '/').split('/');
  if (rawSegments.some((s) => s === '' || s === '.' || s === '..')) {
    throw new Error(
      `Proposal path "${rawPath}" escapes the project folder or is malformed. Nothing was written.`,
    );
  }
  const normalized = path.posix.normalize(p.replace(/\\/g, '/'));
  const segments = normalized.split('/');
  if (
    normalized === '.' ||
    segments.some((s) => s === '..' || s === '' || s === '.') ||
    segments[0] === '.git' ||
    segments[0] === '.localbotz-backup'
  ) {
    throw new Error(
      `Proposal path "${rawPath}" escapes the project folder or targets a protected folder. Nothing was written.`,
    );
  }
  return normalized;
}

/**
 * Resolve `rel` inside `rootDir`, also checking that no existing
 * ancestor is a symlink pointing outside the root.
 */
export function resolveInside(rootDir, rel) {
  const root = path.resolve(rootDir);
  const target = path.resolve(root, ...rel.split('/'));
  if (target !== root && !target.startsWith(root + path.sep)) {
    throw new Error(`Proposal path "${rel}" escapes the project folder. Nothing was written.`);
  }
  // Symlink check on the deepest existing ancestor.
  let ancestor = path.dirname(target);
  while (ancestor !== root && !fs.existsSync(ancestor)) {
    ancestor = path.dirname(ancestor);
  }
  if (fs.existsSync(ancestor)) {
    const realRoot = fs.realpathSync(root);
    const realAncestor = fs.realpathSync(ancestor);
    if (realAncestor !== realRoot && !realAncestor.startsWith(realRoot + path.sep)) {
      throw new Error(
        `Proposal path "${rel}" passes through a symlink that leaves the project folder. Nothing was written.`,
      );
    }
  }
  return target;
}

/**
 * Write a validated proposal. Validates every path first; backs up
 * overwritten files to .localbotz-backup/<timestamp>/<rel path>.
 * Returns { written: [rel...], backupDir: string|null }.
 */
export function applyProposal(rootDir, proposal, { now = new Date() } = {}) {
  const root = path.resolve(rootDir);
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    throw new Error(`Folder does not exist or is not a directory: ${rootDir}`);
  }
  // Validate everything before writing anything.
  const targets = proposal.files.map((file) => ({
    ...file,
    target: resolveInside(root, file.path),
  }));

  const stamp = now.toISOString().replace(/[:.]/g, '-');
  const backupDir = path.join(root, '.localbotz-backup', stamp);
  let madeBackup = false;

  for (const { target, path: rel } of targets) {
    if (fs.existsSync(target)) {
      if (!fs.statSync(target).isFile()) {
        throw new Error(`"${rel}" exists and is not a regular file. Nothing was written.`);
      }
      const backupPath = path.join(backupDir, ...rel.split('/'));
      fs.mkdirSync(path.dirname(backupPath), { recursive: true });
      fs.copyFileSync(target, backupPath);
      madeBackup = true;
    }
  }
  const written = [];
  for (const { target, path: rel, content } of targets) {
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, content, 'utf8');
    written.push(rel);
  }
  return { written, backupDir: madeBackup ? backupDir : null };
}

/** Human-readable summary lines for a proposal (no file contents). */
export function summarizeProposal(rootDir, proposal) {
  const lines = [];
  if (proposal.summary) lines.push(proposal.summary, '');
  lines.push(`Proposed file changes (${proposal.files.length}):`);
  for (const file of proposal.files) {
    const exists = fs.existsSync(path.join(rootDir, ...file.path.split('/')));
    const bytes = Buffer.byteLength(file.content, 'utf8');
    lines.push(`  ${exists ? 'modify' : 'create'}  ${file.path}  (${bytes} bytes)`);
  }
  return lines.join('\n');
}
