/**
 * Client for Excel / Word documents in the Files library
 * (sidecar routes under /library/docs/*). Webginet Team original.
 *
 * Canonical shapes sent to the sidecar:
 *   sheets:   [{ name, rows: [[{ value, formula?, bold?, fill?,
 *                                number_format? }]] }]
 *   document: { title?, blocks: [{ type, text?, runs?, items?,
 *                                  rows?, ordered?, alt?, src? }] }
 *     block type: heading1|heading2|heading3|paragraph|list|table|image
 *     runs: [{ text, bold?, italic? }]
 *
 * Replies are normalised here, so the editors also accept plainer
 * variants (bare cell values, sheets as an object, paragraphs as
 * strings, result wrapped in { result: ... }, and so on).
 */
import { request } from "./sidecar";
import { fileToBase64 } from "./fileLibrary";

export type DocKind = "xlsx" | "docx" | "csv";
export type CellValue = string | number | boolean | null;

export interface SheetCell {
  value: CellValue;
  /** e.g. "=SUM(B2:B9)" — value then holds the last known result. */
  formula?: string;
  bold?: boolean;
  /** Fill colour, e.g. "#fef3c7". */
  fill?: string;
  /** Excel-style format: General | 0 | 0.00 | #,##0.00 | 0% | 0.00% */
  number_format?: string;
}

export interface Sheet {
  name: string;
  rows: SheetCell[][];
}

export type BlockType =
  | "heading1" | "heading2" | "heading3"
  | "paragraph" | "list" | "table" | "image";

export interface TextRun {
  text: string;
  bold?: boolean;
  italic?: boolean;
}

export interface DocBlock {
  id: string;
  type: BlockType;
  /** Plain text mirror of runs (kept in sync by the editor). */
  text: string;
  runs?: TextRun[];
  /** list blocks */
  items?: string[];
  ordered?: boolean;
  /** table blocks: rows of plain-text cells */
  rows?: string[][];
  /** image blocks */
  alt?: string;
  src?: string;
}

export interface WordDocument {
  title?: string;
  blocks: DocBlock[];
}

export interface OpenedDoc {
  kind: DocKind;
  filename: string;
  item_id?: string;
  sheets?: Sheet[];
  document?: WordDocument;
}

export interface DocTemplate {
  id: string;
  name: string;
  kind: string;
  description: string;
}

export type AgentAction = "summarize" | "clean" | "draft" | "rewrite";

export interface AgentResult {
  /** Plain-text answer (summary, draft, cleaned CSV/TSV, ...). */
  text: string;
  /** Structured answer, when the agent returns one. */
  sheets?: Sheet[];
  document?: WordDocument;
}

export const NUMBER_FORMATS = [
  { value: "General", label: "General" },
  { value: "0", label: "Number (0)" },
  { value: "0.00", label: "Number (0.00)" },
  { value: "#,##0", label: "Thousands (1,000)" },
  { value: "#,##0.00", label: "Money (1,000.00)" },
  { value: "0%", label: "Percent (0%)" },
  { value: "0.00%", label: "Percent (0.00%)" },
  { value: "yyyy-mm-dd", label: "Date (yyyy-mm-dd)" },
] as const;

// -- small helpers ----------------------------------------------------

type Raw = Record<string, unknown>;

function asRaw(v: unknown): Raw {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Raw) : {};
}
function str(v: unknown, fallback = ""): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return fallback;
}
function pick(r: Raw, ...keys: string[]): unknown {
  for (const k of keys) if (r[k] !== undefined && r[k] !== null && r[k] !== "") return r[k];
  return undefined;
}

let blockSeq = 0;
export function newBlockId(): string {
  blockSeq += 1;
  return `b${Date.now().toString(36)}-${blockSeq}`;
}

export function emptyCell(): SheetCell {
  return { value: null };
}

export function blankSheet(name = "Sheet1", rows = 12, cols = 6): Sheet {
  return {
    name,
    rows: Array.from({ length: rows }, () =>
      Array.from({ length: cols }, () => emptyCell()),
    ),
  };
}

export function blankDocument(): WordDocument {
  return {
    title: "",
    blocks: [
      { id: newBlockId(), type: "heading1", text: "Untitled document" },
      { id: newBlockId(), type: "paragraph", text: "" },
    ],
  };
}

/** 0 -> A, 25 -> Z, 26 -> AA */
export function colName(index: number): string {
  let n = index + 1;
  let out = "";
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

export function cellRef(row: number, col: number): string {
  return `${colName(col)}${row + 1}`;
}

/** "B12" -> { row: 11, col: 1 }, or null. */
export function parseRef(ref: string): { row: number; col: number } | null {
  const m = /^\$?([A-Za-z]+)\$?(\d+)$/.exec(ref.trim());
  if (!m) return null;
  let col = 0;
  for (const ch of m[1].toUpperCase()) col = col * 26 + (ch.charCodeAt(0) - 64);
  return { row: Number(m[2]) - 1, col: col - 1 };
}

/** What the user typed in a cell -> stored value (number/bool/text). */
export function parseCellInput(raw: string): SheetCell {
  const text = raw.trim();
  if (text.startsWith("=") && text.length > 1) return { value: null, formula: text };
  if (text === "") return { value: null };
  if (/^-?\d+(\.\d+)?$/.test(text)) return { value: Number(text) };
  if (/^(true|false)$/i.test(text)) return { value: text.toLowerCase() === "true" };
  return { value: raw };
}

/** Raw text shown in the formula bar for a cell. */
export function cellRawText(cell: SheetCell | undefined): string {
  if (!cell) return "";
  if (cell.formula) return cell.formula;
  return cell.value === null || cell.value === undefined ? "" : String(cell.value);
}

// -- formula evaluation -------------------------------------------------
// Safe mini evaluator: numbers, cell refs (A1), ranges (A1:B9) inside
// SUM / AVERAGE / MIN / MAX / COUNT, + - * / and parentheses.

export function evaluateCell(
  sheet: Sheet, row: number, col: number, seen = new Set<string>(),
): CellValue {
  const cell = sheet.rows[row]?.[col];
  if (!cell) return null;
  if (!cell.formula) return cell.value;
  const key = `${row}:${col}`;
  if (seen.has(key)) return "#CYCLE!";
  seen.add(key);
  try {
    const value = evalFormula(sheet, cell.formula.replace(/^=/, ""), seen);
    return Number.isFinite(value) ? Math.round(value * 1e10) / 1e10 : "#VALUE!";
  } catch {
    return cell.value !== null && cell.value !== undefined ? cell.value : "#VALUE!";
  } finally {
    seen.delete(key);
  }
}

function cellNumber(sheet: Sheet, ref: string, seen: Set<string>): number {
  const at = parseRef(ref);
  if (!at) throw new Error(`Bad cell ${ref}`);
  const v = evaluateCell(sheet, at.row, at.col, seen);
  if (v === null || v === "") return 0;
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) throw new Error("Not a number");
  return n;
}

function rangeNumbers(sheet: Sheet, from: string, to: string, seen: Set<string>): number[] {
  const a = parseRef(from);
  const b = parseRef(to);
  if (!a || !b) throw new Error("Bad range");
  const out: number[] = [];
  for (let r = Math.min(a.row, b.row); r <= Math.max(a.row, b.row); r++) {
    for (let c = Math.min(a.col, b.col); c <= Math.max(a.col, b.col); c++) {
      const cell = sheet.rows[r]?.[c];
      if (!cell || (cell.value === null && !cell.formula)) continue;
      out.push(cellNumber(sheet, cellRef(r, c), seen));
    }
  }
  return out;
}

function evalFormula(sheet: Sheet, expr: string, seen: Set<string>): number {
  const tokens: string[] = [];
  const re = /\s*(\d+(?:\.\d+)?|[A-Za-z]+\d*(?::[A-Za-z]+\d+)?|[+\-*/(),])/g;
  let m: RegExpExecArray | null;
  let consumed = 0;
  while ((m = re.exec(expr)) !== null) {
    tokens.push(m[1]);
    consumed = re.lastIndex;
  }
  if (expr.slice(consumed).trim() !== "" || tokens.length === 0) {
    throw new Error("Cannot read formula");
  }
  let pos = 0;
  const peek = () => tokens[pos];
  const next = () => tokens[pos++];

  function parseExpr(): number {
    let value = parseTerm();
    while (peek() === "+" || peek() === "-") {
      const op = next();
      const rhs = parseTerm();
      value = op === "+" ? value + rhs : value - rhs;
    }
    return value;
  }
  function parseTerm(): number {
    let value = parseFactor();
    while (peek() === "*" || peek() === "/") {
      const op = next();
      const rhs = parseFactor();
      value = op === "*" ? value * rhs : value / rhs;
    }
    return value;
  }
  function parseFactor(): number {
    const tok = next();
    if (tok === undefined) throw new Error("Short formula");
    if (tok === "-") return -parseFactor();
    if (tok === "+") return parseFactor();
    if (tok === "(") {
      const value = parseExpr();
      if (next() !== ")") throw new Error("Missing )");
      return value;
    }
    if (/^\d/.test(tok)) return Number(tok);
    const upper = tok.toUpperCase();
    if (["SUM", "AVERAGE", "AVG", "MIN", "MAX", "COUNT"].includes(upper)) {
      if (next() !== "(") throw new Error("Missing (");
      const nums: number[] = [];
      for (;;) {
        const arg = next();
        if (arg === undefined) throw new Error("Short formula");
        if (arg.includes(":")) {
          const [from, to] = arg.split(":");
          nums.push(...rangeNumbers(sheet, from, to, seen));
        } else if (/^[A-Za-z]+\d+$/.test(arg)) {
          nums.push(cellNumber(sheet, arg, seen));
        } else if (/^\d/.test(arg)) {
          nums.push(Number(arg));
        } else {
          throw new Error("Bad argument");
        }
        const sep = next();
        if (sep === ")") break;
        if (sep !== ",") throw new Error("Bad separator");
      }
      if (upper === "SUM") return nums.reduce((a, b) => a + b, 0);
      if (upper === "COUNT") return nums.length;
      if (nums.length === 0) return 0;
      if (upper === "MIN") return Math.min(...nums);
      if (upper === "MAX") return Math.max(...nums);
      return nums.reduce((a, b) => a + b, 0) / nums.length;
    }
    if (/^[A-Za-z]+\d+$/.test(tok)) return cellNumber(sheet, tok, seen);
    throw new Error(`Unknown ${tok}`);
  }

  const value = parseExpr();
  if (pos !== tokens.length) throw new Error("Extra text in formula");
  return value;
}

/** Display text for a cell: computed value + number format. */
export function formatCellValue(sheet: Sheet, row: number, col: number): string {
  const cell = sheet.rows[row]?.[col];
  if (!cell) return "";
  const value = evaluateCell(sheet, row, col);
  if (value === null || value === undefined) return "";
  if (typeof value !== "number") return String(value);
  const fmt = cell.number_format || "General";
  if (fmt === "0") return value.toFixed(0);
  if (fmt === "0.00") return value.toFixed(2);
  if (fmt === "#,##0") return Math.round(value).toLocaleString();
  if (fmt === "#,##0.00") {
    return value.toLocaleString(undefined, {
      minimumFractionDigits: 2, maximumFractionDigits: 2,
    });
  }
  if (fmt === "0%") return `${Math.round(value * 100)}%`;
  if (fmt === "0.00%") return `${(value * 100).toFixed(2)}%`;
  if (fmt === "yyyy-mm-dd") {
    // Excel serial date (days since 1899-12-30).
    const d = new Date(Date.UTC(1899, 11, 30) + value * 86400000);
    return Number.isNaN(d.getTime()) ? String(value) : d.toISOString().slice(0, 10);
  }
  return String(value);
}

// -- normalisation ------------------------------------------------------

function toCell(v: unknown): SheetCell {
  if (v === null || v === undefined) return emptyCell();
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
    return typeof v === "string" && v.startsWith("=") && v.length > 1
      ? { value: null, formula: v }
      : { value: v };
  }
  const r = asRaw(v);
  const rawValue = pick(r, "value", "v", "text", "display");
  const formula = str(pick(r, "formula", "f")) || undefined;
  return {
    value:
      typeof rawValue === "number" || typeof rawValue === "boolean"
        ? rawValue
        : rawValue === undefined
          ? null
          : str(rawValue),
    formula: formula ? (formula.startsWith("=") ? formula : `=${formula}`) : undefined,
    bold: r.bold === true || r.b === true ? true : undefined,
    fill: str(pick(r, "fill", "bg", "background", "color")) || undefined,
    number_format:
      str(pick(r, "number_format", "format", "numFmt", "numberFormat")) || undefined,
  };
}

function rowsFromCellsDict(cells: Raw): SheetCell[][] {
  const rows: SheetCell[][] = [];
  for (const [ref, v] of Object.entries(cells)) {
    const at = parseRef(ref);
    if (!at) continue;
    while (rows.length <= at.row) rows.push([]);
    while (rows[at.row].length <= at.col) rows[at.row].push(emptyCell());
    rows[at.row][at.col] = toCell(v);
  }
  return rows;
}

export function normalizeSheets(v: unknown): Sheet[] {
  if (Array.isArray(v)) {
    // A bare 2-D array is one sheet.
    if (v.length && Array.isArray(v[0]) && !asRaw(v[0]).rows && !asRaw(v[0]).name) {
      return [{ name: "Sheet1", rows: (v as unknown[][]).map((row) =>
        (Array.isArray(row) ? row : [row]).map(toCell)) }];
    }
    return v.map((entry, i) => {
      const r = asRaw(entry);
      const rawRows = r.rows ?? r.data ?? r.values;
      const rows = Array.isArray(rawRows)
        ? rawRows.map((row) => (Array.isArray(row) ? row : [row]).map(toCell))
        : rowsFromCellsDict(asRaw(r.cells));
      return { name: str(pick(r, "name", "title"), `Sheet${i + 1}`), rows };
    });
  }
  const r = asRaw(v);
  if (Object.keys(r).length) {
    // { Sheet1: [[...]], Sheet2: [[...]] }
    return Object.entries(r).map(([name, rows]) => ({
      name,
      rows: Array.isArray(rows)
        ? rows.map((row) => (Array.isArray(row) ? row : [row]).map(toCell))
        : rowsFromCellsDict(asRaw(rows)),
    }));
  }
  return [];
}

function toBlock(v: unknown): DocBlock {
  if (typeof v === "string") {
    return { id: newBlockId(), type: "paragraph", text: v };
  }
  const r = asRaw(v);
  const rawType = str(pick(r, "type", "kind", "style"), "paragraph").toLowerCase();
  const level = Number(pick(r, "level")) || 0;
  let type: BlockType = "paragraph";
  if (rawType.includes("heading") || rawType === "title" || /^h[123]$/.test(rawType)) {
    const n = level || Number(rawType.replace(/\D/g, "")) || 1;
    type = n <= 1 ? "heading1" : n === 2 ? "heading2" : "heading3";
  } else if (rawType.includes("list") || rawType.includes("bullet")) type = "list";
  else if (rawType.includes("table")) type = "table";
  else if (rawType.includes("image") || rawType.includes("picture")) type = "image";

  const runsRaw = r.runs;
  const runs: TextRun[] | undefined = Array.isArray(runsRaw)
    ? runsRaw.map((run) => {
        const rr = asRaw(run);
        return {
          text: typeof run === "string" ? run : str(pick(rr, "text", "value")),
          bold: rr.bold === true ? true : undefined,
          italic: rr.italic === true ? true : undefined,
        };
      }).filter((run) => run.text)
    : undefined;
  const text = str(pick(r, "text", "content", "value")) ||
    (runs ? runs.map((run) => run.text).join("") : "");
  const itemsRaw = r.items ?? r.lines;
  const rowsRaw = r.rows;
  return {
    id: str(pick(r, "id")) || newBlockId(),
    type,
    text,
    runs: runs && runs.length ? runs : undefined,
    items: Array.isArray(itemsRaw)
      ? itemsRaw.map((item) =>
          typeof item === "string" ? item : str(pick(asRaw(item), "text", "value")))
      : type === "list" && text
        ? text.split("\n").filter(Boolean)
        : undefined,
    ordered: r.ordered === true || rawType.includes("number") ? true : undefined,
    rows: Array.isArray(rowsRaw)
      ? rowsRaw.map((row) =>
          (Array.isArray(row) ? row : [row]).map((c) =>
            typeof c === "string" || typeof c === "number"
              ? String(c)
              : str(pick(asRaw(c), "text", "value"))))
      : undefined,
    alt: str(pick(r, "alt", "caption", "description")) || undefined,
    src: str(pick(r, "src", "url", "href")) || undefined,
  };
}

export function normalizeDocument(v: unknown): WordDocument {
  if (typeof v === "string") return { blocks: parseTextToBlocks(v) };
  const r = asRaw(v);
  const rawBlocks = r.blocks ?? r.paragraphs ?? r.content ?? r.sections;
  const blocks = Array.isArray(rawBlocks)
    ? rawBlocks.map(toBlock)
    : typeof rawBlocks === "string"
      ? parseTextToBlocks(rawBlocks)
      : [];
  return {
    title: str(pick(r, "title", "name")) || undefined,
    blocks: blocks.length ? blocks : blankDocument().blocks,
  };
}

function normalizeOpened(data: unknown, fallbackName: string): OpenedDoc {
  const r = asRaw(data);
  const inner = asRaw(r.doc ?? r.document_result ?? r.result);
  const src = Object.keys(inner).length && (inner.sheets || inner.document || inner.kind)
    ? inner
    : r;
  const filename = str(pick(src, "filename", "name"), fallbackName);
  const ext = filename.split(".").pop()?.toLowerCase() ?? "";
  const kindRaw = str(pick(src, "kind", "type")).toLowerCase();
  const kind: DocKind =
    kindRaw === "docx" || ext === "docx" ? "docx"
    : kindRaw === "csv" || ext === "csv" ? "csv"
    : "xlsx";
  const sheets = src.sheets !== undefined ? normalizeSheets(src.sheets) : undefined;
  const document = src.document !== undefined
    ? normalizeDocument(src.document)
    : kind === "docx"
      ? normalizeDocument(src.blocks ?? src)
      : undefined;
  return {
    kind,
    filename,
    item_id: str(pick(src, "item_id", "id")) || undefined,
    sheets: sheets && sheets.length ? sheets : kind === "docx" ? undefined : [blankSheet()],
    document,
  };
}

// -- text conversion (export fallback, agent content, print) -----------

export function sheetsToText(sheets: Sheet[], maxRows = 200): string {
  return sheets.map((sheet) => {
    const lines = sheet.rows.slice(0, maxRows).map((row, r) =>
      row.map((_, c) => formatCellValue(sheet, r, c)).join("\t").replace(/\t+$/, ""));
    while (lines.length && !lines[lines.length - 1]) lines.pop();
    return `Sheet: ${sheet.name}\n${lines.join("\n")}`;
  }).join("\n\n");
}

export function sheetToCsv(sheet: Sheet): string {
  const esc = (s: string) => (/[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s);
  return sheet.rows
    .map((row, r) => row.map((_, c) => esc(formatCellValue(sheet, r, c))).join(","))
    .join("\n");
}

/** Header row + data rows as objects, for import-items / import-sales. */
export function sheetToRowObjects(sheet: Sheet): Record<string, string>[] {
  const grid = sheet.rows.map((row, r) => row.map((_, c) => formatCellValue(sheet, r, c)));
  const firstData = grid.findIndex((row) => row.some((c) => c.trim()));
  if (firstData < 0) return [];
  const headers = grid[firstData].map((h, i) => h.trim() || colName(i));
  return grid.slice(firstData + 1)
    .filter((row) => row.some((c) => c.trim()))
    .map((row) => {
      const obj: Record<string, string> = {};
      headers.forEach((h, i) => { obj[h] = (row[i] ?? "").trim(); });
      return obj;
    });
}

/** Parse CSV/TSV text (e.g. an agent "clean" answer) into a sheet. */
export function textToSheet(text: string, name: string): Sheet | null {
  const lines = text.split(/\r?\n/).filter((l) => l.trim());
  if (lines.length < 1) return null;
  const delim = lines[0].includes("\t") ? "\t" : ",";
  const rows = lines.map((line) => {
    if (delim === "\t") return line.split("\t").map((c) => parseCellInput(c.trim()));
    const cells: string[] = [];
    let cur = "";
    let quoted = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (quoted && ch === '"' && line[i + 1] === '"') { cur += '"'; i++; }
      else if (ch === '"') quoted = !quoted;
      else if (ch === "," && !quoted) { cells.push(cur); cur = ""; }
      else cur += ch;
    }
    cells.push(cur);
    return cells.map((c) => parseCellInput(c.trim()));
  });
  return rows.some((row) => row.length > 1) || rows.length > 1
    ? { name, rows }
    : null;
}

export function documentToText(doc: WordDocument): string {
  return doc.blocks.map((b) => {
    if (b.type === "list") return (b.items ?? []).map((i) => `- ${i}`).join("\n");
    if (b.type === "table") return (b.rows ?? []).map((r) => r.join(" | ")).join("\n");
    if (b.type === "image") return `[Image: ${b.alt || "image"}]`;
    return b.text;
  }).filter(Boolean).join("\n\n");
}

export function documentToMarkdown(doc: WordDocument): string {
  return doc.blocks.map((b) => {
    const rich = b.runs && b.runs.length
      ? b.runs.map((r) =>
          `${r.bold ? "**" : ""}${r.italic ? "*" : ""}${r.text}${r.italic ? "*" : ""}${r.bold ? "**" : ""}`,
        ).join("")
      : b.text;
    if (b.type === "heading1") return `# ${rich}`;
    if (b.type === "heading2") return `## ${rich}`;
    if (b.type === "heading3") return `### ${rich}`;
    if (b.type === "list") {
      return (b.items ?? []).map((item, i) =>
        b.ordered ? `${i + 1}. ${item}` : `- ${item}`).join("\n");
    }
    if (b.type === "table" && b.rows && b.rows.length) {
      const [head, ...rest] = b.rows;
      const sep = head.map(() => "---").join(" | ");
      return [`| ${head.join(" | ")} |`, `| ${sep} |`,
        ...rest.map((r) => `| ${r.join(" | ")} |`)].join("\n");
    }
    if (b.type === "image") return `![${b.alt || "image"}](${b.src || ""})`;
    return rich;
  }).filter((s) => s.trim()).join("\n\n") + "\n";
}

/** Plain / light-markdown text (agent answers) -> blocks. */
export function parseTextToBlocks(text: string): DocBlock[] {
  const blocks: DocBlock[] = [];
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  let list: string[] | null = null;
  let ordered = false;
  const flushList = () => {
    if (list && list.length) {
      blocks.push({ id: newBlockId(), type: "list", text: "", items: list, ordered });
    }
    list = null;
  };
  for (const raw of lines) {
    const line = raw.trim();
    const bullet = /^[-*•]\s+(.*)$/.exec(line);
    const numbered = /^\d+[.)]\s+(.*)$/.exec(line);
    if (bullet || numbered) {
      const isOrdered = !!numbered;
      if (!list || ordered !== isOrdered) { flushList(); list = []; ordered = isOrdered; }
      list.push((bullet ?? numbered)![1]);
      continue;
    }
    flushList();
    if (!line) continue;
    const heading = /^(#{1,3})\s+(.*)$/.exec(line);
    if (heading) {
      const type = heading[1].length === 1 ? "heading1"
        : heading[1].length === 2 ? "heading2" : "heading3";
      blocks.push({ id: newBlockId(), type, text: stripMd(heading[2]) });
    } else if (line.startsWith("|") && line.endsWith("|")) {
      const cells = line.slice(1, -1).split("|").map((c) => stripMd(c.trim()));
      if (cells.every((c) => /^-+$/.test(c))) continue;
      const last = blocks[blocks.length - 1];
      if (last && last.type === "table" && last.rows) last.rows.push(cells);
      else blocks.push({ id: newBlockId(), type: "table", text: "", rows: [cells] });
    } else {
      blocks.push({ id: newBlockId(), type: "paragraph", text: stripMd(line) });
    }
  }
  flushList();
  return blocks.length ? blocks : [{ id: newBlockId(), type: "paragraph", text: "" }];
}

function stripMd(s: string): string {
  return s.replace(/\*\*(.+?)\*\*/g, "$1").replace(/\*(.+?)\*/g, "$1");
}

export function escapeHtml(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function sheetToHtml(sheet: Sheet): string {
  const rows = sheet.rows.map((row, r) =>
    `<tr>${row.map((cell, c) =>
      `<td style="${cell.bold ? "font-weight:700;" : ""}` +
      `${cell.fill ? `background:${escapeHtml(cell.fill)};` : ""}">` +
      `${escapeHtml(formatCellValue(sheet, r, c))}</td>`).join("")}</tr>`,
  ).join("");
  return `<h2>${escapeHtml(sheet.name)}</h2>` +
    `<table border="1" cellspacing="0" cellpadding="4">${rows}</table>`;
}

export function documentToHtml(doc: WordDocument): string {
  return doc.blocks.map((b) => {
    const rich = b.runs && b.runs.length
      ? b.runs.map((r) =>
          `${r.bold ? "<strong>" : ""}${r.italic ? "<em>" : ""}` +
          `${escapeHtml(r.text)}${r.italic ? "</em>" : ""}${r.bold ? "</strong>" : ""}`,
        ).join("")
      : escapeHtml(b.text);
    if (b.type === "heading1") return `<h1>${rich}</h1>`;
    if (b.type === "heading2") return `<h2>${rich}</h2>`;
    if (b.type === "heading3") return `<h3>${rich}</h3>`;
    if (b.type === "list") {
      const tag = b.ordered ? "ol" : "ul";
      return `<${tag}>${(b.items ?? []).map((i) => `<li>${escapeHtml(i)}</li>`).join("")}</${tag}>`;
    }
    if (b.type === "table") {
      return `<table border="1" cellspacing="0" cellpadding="6">${(b.rows ?? [])
        .map((row) => `<tr>${row.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`)
        .join("")}</table>`;
    }
    if (b.type === "image") {
      return b.src
        ? `<p><img src="${escapeHtml(b.src)}" alt="${escapeHtml(b.alt || "")}" style="max-width:100%"></p>`
        : `<p>[Image: ${escapeHtml(b.alt || "image")}]</p>`;
    }
    return `<p>${rich}</p>`;
  }).join("\n");
}

/** Open a print window (the user can print or save as PDF). */
export function printHtml(title: string, bodyHtml: string): boolean {
  const win = window.open("", "_blank");
  if (!win) return false;
  win.document.write(
    `<!doctype html><html><head><title>${escapeHtml(title)}</title>` +
    `<style>body{font-family:system-ui,sans-serif;margin:40px;color:#111}` +
    `table{border-collapse:collapse}td{padding:4px 8px}</style></head>` +
    `<body>${bodyHtml}</body></html>`,
  );
  win.document.close();
  win.focus();
  win.print();
  return true;
}

export function downloadTextFile(filename: string, text: string, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** Drop fully-empty trailing rows/columns before saving. */
export function trimSheet(sheet: Sheet): Sheet {
  const used = (cell: SheetCell) =>
    cell.formula !== undefined || cell.bold || cell.fill ||
    (cell.value !== null && cell.value !== "");
  let lastRow = sheet.rows.length - 1;
  while (lastRow > 0 && !sheet.rows[lastRow].some(used)) lastRow--;
  const rows = sheet.rows.slice(0, lastRow + 1);
  let lastCol = 0;
  rows.forEach((row) => row.forEach((cell, c) => { if (used(cell)) lastCol = Math.max(lastCol, c); }));
  return { name: sheet.name, rows: rows.map((row) => row.slice(0, lastCol + 1)) };
}

// -- API ----------------------------------------------------------------

export const officeDocs = {
  /** Open a library item, or an uploaded file (filename + base64). */
  open: async (body: {
    item_id?: string; filename?: string; content_base64?: string;
  }): Promise<OpenedDoc> =>
    normalizeOpened(
      await request("POST", "/library/docs/open", body),
      body.filename || "document",
    ),

  openFile: async (file: File): Promise<OpenedDoc> =>
    officeDocs.open({ filename: file.name, content_base64: await fileToBase64(file) }),

  save: async (body: {
    kind: DocKind;
    filename: string;
    sheets?: Sheet[];
    document?: WordDocument;
    item_id?: string;
    space_id?: string;
  }): Promise<{ item_id?: string; filename: string }> => {
    const data = await request<unknown>("POST", "/library/docs/save", {
      ...body,
      sheets: body.sheets?.map(trimSheet),
    });
    const r = asRaw(data);
    const item = asRaw(r.item);
    return {
      item_id: str(pick(item, "id") ?? pick(r, "item_id", "id")) || body.item_id,
      filename: str(pick(item, "filename", "name") ?? pick(r, "filename"), body.filename),
    };
  },

  /** Returns the exported text (csv / md / html). */
  exportDoc: async (body: {
    kind: DocKind;
    format: "csv" | "md" | "html";
    filename?: string;
    sheets?: Sheet[];
    document?: WordDocument;
  }): Promise<{ text: string; filename: string }> => {
    const data = await request<unknown>("POST", "/library/docs/export", {
      ...body,
      sheets: body.sheets?.map(trimSheet),
    });
    if (typeof data === "string") return { text: data, filename: "" };
    const r = asRaw(data);
    const text = str(pick(r, "content", "text", "csv", "md", "markdown", "html", "result"));
    if (!text && typeof r.content_base64 === "string") {
      const bytes = Uint8Array.from(atob(r.content_base64), (c) => c.charCodeAt(0));
      return {
        text: new TextDecoder().decode(bytes),
        filename: str(pick(r, "filename")),
      };
    }
    return { text, filename: str(pick(r, "filename")) };
  },

  templates: async (): Promise<DocTemplate[]> => {
    const data = await request<unknown>("GET", "/library/docs/templates");
    const r = asRaw(data);
    const list = Array.isArray(data) ? data
      : Array.isArray(r.templates) ? r.templates
      : Array.isArray(r.items) ? r.items
      : [];
    return list.map((entry) => {
      const t = asRaw(entry);
      const id = typeof entry === "string" ? entry : str(pick(t, "id", "name", "title"));
      return {
        id,
        name: typeof entry === "string" ? entry : str(pick(t, "name", "title", "id"), "Template"),
        kind: str(pick(t, "kind", "type")).toLowerCase(),
        description: str(pick(t, "description", "detail")),
      };
    }).filter((t) => t.id);
  },

  fromTemplate: async (template: string): Promise<OpenedDoc> =>
    normalizeOpened(
      await request("POST", "/library/docs/from-template", { template }),
      template,
    ),

  agent: async (body: {
    action: AgentAction; content: string; prompt?: string;
  }): Promise<AgentResult> => {
    const data = await request<unknown>("POST", "/library/docs/agent", body);
    if (typeof data === "string") return { text: data };
    const r = asRaw(data);
    const result = r.result ?? r.text ?? r.reply ?? r.content ?? r.output;
    if (typeof result === "string") {
      return {
        text: result,
        sheets: r.sheets !== undefined ? normalizeSheets(r.sheets) : undefined,
        document: r.document !== undefined ? normalizeDocument(r.document) : undefined,
      };
    }
    const rr = asRaw(result);
    return {
      text: str(pick(rr, "text", "content", "summary", "draft", "reply")),
      sheets: (rr.sheets ?? r.sheets) !== undefined
        ? normalizeSheets(rr.sheets ?? r.sheets) : undefined,
      document: (rr.document ?? r.document) !== undefined
        ? normalizeDocument(rr.document ?? r.document) : undefined,
    };
  },

  /** Send sheet rows to the quotation item catalogue. */
  importItems: (rows: Record<string, string>[]) =>
    request<{ ok?: boolean; imported?: number; count?: number; message?: string }>(
      "POST", "/library/docs/import-items", { rows },
    ),

  /** Send sheet rows to sales entries. */
  importSales: (rows: Record<string, string>[]) =>
    request<{ ok?: boolean; imported?: number; count?: number; message?: string }>(
      "POST", "/library/docs/import-sales", { rows },
    ),
};
