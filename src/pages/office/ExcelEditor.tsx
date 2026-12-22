import { useCallback, useEffect, useRef, useState } from "react";
import {
  NUMBER_FORMATS, blankSheet, cellRawText, cellRef, colName, emptyCell,
  evaluateCell, formatCellValue, officeDocs, parseCellInput, printHtml,
  sheetToCsv, sheetToHtml, sheetToRowObjects, sheetsToText, textToSheet,
  downloadTextFile,
  type AgentResult, type Sheet, type SheetCell,
} from "../../lib/officeDocs";
import { Notice, OfficeHeader, errText } from "./shared";

/**
 * Excel editor — open .xlsx / .csv from the Files library or from
 * this computer, edit cells and formulas, save back as .xlsx,
 * export CSV, print, send rows to quotations or sales, and ask the
 * agent to summarize or clean the sheet (you approve before it
 * changes anything). Webginet Team original.
 */

const MIN_ROWS = 18;
const MIN_COLS = 8;
const FILLS = ["", "#fef3c7", "#dcfce7", "#dbeafe", "#fee2e2", "#f3e8ff", "#e5e7eb"];

export default function ExcelEditor({
  readOnly, initialItemId,
}: { readOnly: boolean; initialItemId?: string }) {
  const [sheets, setSheets] = useState<Sheet[]>(() => [blankSheet()]);
  const [active, setActive] = useState(0);
  const [filename, setFilename] = useState("Untitled.xlsx");
  const [itemId, setItemId] = useState<string | undefined>(initialItemId);
  const [sel, setSel] = useState({ row: 0, col: 0 });
  const [focused, setFocused] = useState<string | null>(null);
  const [formulaDraft, setFormulaDraft] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [dirty, setDirty] = useState(false);
  const [agentPrompt, setAgentPrompt] = useState("");
  const [agentResult, setAgentResult] = useState<
    { action: "summarize" | "clean"; result: AgentResult } | null
  >(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const sheet = sheets[Math.min(active, sheets.length - 1)] ?? blankSheet();
  const rowCount = Math.max(MIN_ROWS, sheet.rows.length + 2);
  const colCount = Math.max(
    MIN_COLS, ...sheet.rows.map((r) => r.length + 1), 1,
  );
  const selectedCell: SheetCell =
    sheet.rows[sel.row]?.[sel.col] ?? emptyCell();
  const selectedValue = evaluateCell(sheet, sel.row, sel.col);

  const openItem = useCallback(async (id: string) => {
    setBusy("open"); setNotice("");
    try {
      const doc = await officeDocs.open({ item_id: id });
      if (doc.document && !doc.sheets) {
        setNotice("That file is a Word document. Open it in the Word editor.");
        return;
      }
      setSheets(doc.sheets?.length ? doc.sheets : [blankSheet()]);
      setFilename(doc.filename || "Untitled.xlsx");
      setItemId(doc.item_id ?? id);
      setActive(0); setSel({ row: 0, col: 0 }); setDirty(false);
      setAgentResult(null);
    } catch (e) {
      setNotice(errText(e, "Could not open that file."));
    } finally { setBusy(""); }
  }, []);

  useEffect(() => {
    if (initialItemId) void openItem(initialItemId);
  }, [initialItemId, openItem]);

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key); setNotice("");
    try { await fn(); }
    catch (e) { setNotice(errText(e, "Something went wrong. Please try again.")); }
    finally { setBusy(""); }
  }

  function updateSheet(next: Sheet) {
    setSheets((prev) => prev.map((s, i) => (i === active ? next : s)));
    setDirty(true);
  }

  function setCell(row: number, col: number, cell: SheetCell) {
    const rows = sheet.rows.map((r) => [...r]);
    while (rows.length <= row) rows.push([]);
    while (rows[row].length <= col) rows[row].push(emptyCell());
    rows[row][col] = cell;
    updateSheet({ ...sheet, rows });
  }

  function commitCell(row: number, col: number, raw: string) {
    const old = sheet.rows[row]?.[col] ?? emptyCell();
    const parsed = parseCellInput(raw);
    // Keep the style when only the value changes.
    setCell(row, col, {
      ...parsed, bold: old.bold, fill: old.fill, number_format: old.number_format,
    });
  }

  function patchSelected(patch: Partial<SheetCell>) {
    setCell(sel.row, sel.col, { ...selectedCell, ...patch });
  }

  function addRow() {
    const rows = sheet.rows.map((r) => [...r]);
    while (rows.length <= sel.row) rows.push([]);
    rows.splice(sel.row + 1, 0, Array.from({ length: colCount }, () => emptyCell()));
    updateSheet({ ...sheet, rows });
  }
  function deleteRow() {
    if (sheet.rows.length <= 1) return;
    updateSheet({ ...sheet, rows: sheet.rows.filter((_, i) => i !== sel.row) });
    setSel((s) => ({ ...s, row: Math.max(0, s.row - 1) }));
  }
  function addCol() {
    updateSheet({
      ...sheet,
      rows: sheet.rows.map((row) => {
        const next = [...row];
        while (next.length <= sel.col) next.push(emptyCell());
        next.splice(sel.col + 1, 0, emptyCell());
        return next;
      }),
    });
  }
  function deleteCol() {
    updateSheet({
      ...sheet,
      rows: sheet.rows.map((row) => row.filter((_, i) => i !== sel.col)),
    });
    setSel((s) => ({ ...s, col: Math.max(0, s.col - 1) }));
  }
  function addSheet() {
    const name = `Sheet${sheets.length + 1}`;
    setSheets((prev) => [...prev, blankSheet(name)]);
    setActive(sheets.length);
    setDirty(true);
  }
  function deleteSheet() {
    if (sheets.length <= 1) return;
    setSheets((prev) => prev.filter((_, i) => i !== active));
    setActive(0);
    setDirty(true);
  }

  async function onPickFile(file: File | undefined) {
    if (!file) return;
    await run("open", async () => {
      const doc = await officeDocs.openFile(file);
      if (doc.document && !doc.sheets) {
        setNotice("That file is a Word document. Open it in the Word editor.");
        return;
      }
      setSheets(doc.sheets?.length ? doc.sheets : [blankSheet()]);
      setFilename(doc.filename || file.name);
      setItemId(doc.item_id);
      setActive(0); setSel({ row: 0, col: 0 }); setDirty(false);
      setAgentResult(null);
      setNotice(`Opened ${file.name}.`);
    });
  }

  function newWorkbook() {
    setSheets([blankSheet()]);
    setFilename("Untitled.xlsx");
    setItemId(undefined);
    setActive(0); setSel({ row: 0, col: 0 }); setDirty(false);
    setAgentResult(null); setNotice("");
  }

  async function save() {
    const name = /\.xlsx$/i.test(filename) ? filename
      : `${filename.replace(/\.[^.]+$/, "") || "Untitled"}.xlsx`;
    await run("save", async () => {
      const saved = await officeDocs.save({
        kind: "xlsx", filename: name, sheets, item_id: itemId,
      });
      setFilename(saved.filename || name);
      if (saved.item_id) setItemId(saved.item_id);
      setDirty(false);
      setNotice(`Saved ${saved.filename || name} to your Files library.`);
    });
  }

  async function exportCsv() {
    const base = filename.replace(/\.[^.]+$/, "") || "sheet";
    await run("csv", async () => {
      try {
        const out = await officeDocs.exportDoc({
          kind: "xlsx", format: "csv", filename, sheets: [sheet],
        });
        if (!out.text) throw new Error("Empty export");
        downloadTextFile(out.filename || `${base}.csv`, out.text, "text/csv");
      } catch {
        downloadTextFile(`${base}.csv`, sheetToCsv(sheet), "text/csv");
      }
      setNotice(`Exported ${sheet.name} as CSV.`);
    });
  }

  function print() {
    const ok = printHtml(filename, sheets.map(sheetToHtml).join(""));
    if (!ok) setNotice("Your browser blocked the print window. Allow pop-ups and try again.");
  }

  async function importRows(kind: "items" | "sales") {
    const rows = sheetToRowObjects(sheet);
    if (!rows.length) {
      setNotice("No data rows found. Put headings in the first row, then data below.");
      return;
    }
    await run(kind, async () => {
      const out = kind === "items"
        ? await officeDocs.importItems(rows)
        : await officeDocs.importSales(rows);
      const count = out.imported ?? out.count ?? rows.length;
      setNotice(out.message || (kind === "items"
        ? `Sent ${count} row(s) to quotation items.`
        : `Sent ${count} row(s) to sales.`));
    });
  }

  async function askAgent(action: "summarize" | "clean") {
    await run(action, async () => {
      const result = await officeDocs.agent({
        action,
        content: sheetsToText(sheets),
        prompt: agentPrompt.trim() || undefined,
      });
      if (!result.text && !result.sheets) {
        setNotice("The agent gave no answer. Check a model is ready, then try again.");
        return;
      }
      setAgentResult({ action, result });
    });
  }

  function applyAgent() {
    if (!agentResult) return;
    const { action, result } = agentResult;
    if (action === "clean") {
      const cleaned = result.sheets?.length
        ? result.sheets
        : (() => {
            const parsed = textToSheet(result.text, sheet.name);
            return parsed ? [parsed] : null;
          })();
      if (!cleaned) {
        setNotice("The cleaned answer was not a table, so nothing was changed.");
        return;
      }
      setSheets(cleaned);
      setActive(0); setSel({ row: 0, col: 0 });
      setNotice("Cleaned sheet applied. Save to keep it.");
    } else {
      const summary = blankSheet("Summary", 2, 1);
      summary.rows[0][0] = { value: "Summary", bold: true };
      summary.rows[1][0] = { value: result.text };
      setSheets((prev) => [...prev.filter((s) => s.name !== "Summary"), summary]);
      setNotice("Summary added as a new sheet. Save to keep it.");
    }
    setDirty(true);
    setAgentResult(null);
  }

  const formulaValue = formulaDraft ?? cellRawText(selectedCell);
  const btn = "btn-ghost !px-2.5 !py-1.5 text-sm";

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Excel editor"
        sub="Open, edit and save spreadsheets. Formulas like =SUM(B2:B9) work here."
        action={
          <div className="flex flex-wrap gap-2">
            <button className={btn} disabled={readOnly || !!busy} onClick={newWorkbook}>
              New sheet
            </button>
            <button className={btn} disabled={!!busy} onClick={() => fileRef.current?.click()}>
              Open file…
            </button>
            <input
              ref={fileRef} type="file" accept=".xlsx,.csv" className="hidden"
              onChange={(e) => { void onPickFile(e.target.files?.[0]); e.target.value = ""; }}
            />
            <button className="btn-primary !px-3 !py-1.5 text-sm"
              disabled={readOnly || !!busy} onClick={() => void save()}>
              {busy === "save" ? "Saving…" : "Save as Excel"}
            </button>
          </div>
        }
      />
      <Notice text={notice} />
      {readOnly && (
        <p className="card !py-2 text-sm">
          Read-only mode: you can look, export and print, but not change or save.
        </p>
      )}

      <div className="card space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <input
            className="input !w-64" value={filename} disabled={readOnly}
            aria-label="File name"
            onChange={(e) => { setFilename(e.target.value); setDirty(true); }}
          />
          {dirty && <span className="pill warn">Not saved</span>}
          <span className="flex-1" />
          <button className={btn} disabled={!!busy} onClick={() => void exportCsv()}>
            Export CSV
          </button>
          <button className={btn} onClick={print}>Print</button>
          <button className={btn} disabled={readOnly || !!busy}
            onClick={() => void importRows("items")}>
            Send rows to quotation items
          </button>
          <button className={btn} disabled={readOnly || !!busy}
            onClick={() => void importRows("sales")}>
            Send rows to sales
          </button>
        </div>

        {/* Formula bar */}
        <div className="flex flex-wrap items-center gap-2">
          <span className="pill" aria-label="Selected cell">{cellRef(sel.row, sel.col)}</span>
          <span className="text-sm" style={{ color: "var(--muted)" }}>fx</span>
          <input
            className="input min-w-52 flex-1" value={formulaValue}
            disabled={readOnly} aria-label="Formula bar"
            placeholder="Type a value, or a formula like =SUM(B2:B9)"
            onChange={(e) => setFormulaDraft(e.target.value)}
            onBlur={() => {
              if (formulaDraft !== null) commitCell(sel.row, sel.col, formulaDraft);
              setFormulaDraft(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") (e.target as HTMLInputElement).blur();
              if (e.key === "Escape") setFormulaDraft(null);
            }}
          />
          {selectedCell.formula && (
            <span className="text-sm">
              Result: <strong>{formatCellValue(sheet, sel.row, sel.col) || "—"}</strong>
              {selectedValue !== null && typeof selectedValue === "string"
                && selectedValue.startsWith("#") && (
                <span style={{ color: "var(--muted)" }}>
                  {" "}(check the formula or the cells it uses)
                </span>
              )}
            </span>
          )}
        </div>

        {/* Style + structure toolbar */}
        <div className="flex flex-wrap items-center gap-2">
          <button className={btn} disabled={readOnly}
            aria-pressed={!!selectedCell.bold}
            style={selectedCell.bold ? { background: "var(--accent-soft)" } : undefined}
            onClick={() => patchSelected({ bold: selectedCell.bold ? undefined : true })}>
            <strong>B</strong> Bold
          </button>
          <label className="flex items-center gap-1 text-sm">
            Fill
            <span className="flex gap-1">
              {FILLS.map((fill) => (
                <button
                  key={fill || "none"} type="button" disabled={readOnly}
                  aria-label={fill ? `Fill ${fill}` : "No fill"}
                  title={fill ? "Fill colour" : "No fill"}
                  className="h-6 w-6 rounded border"
                  style={{
                    background: fill || "transparent",
                    borderColor: (selectedCell.fill ?? "") === fill
                      ? "var(--accent)" : "var(--border)",
                    borderWidth: (selectedCell.fill ?? "") === fill ? 2 : 1,
                  }}
                  onClick={() => patchSelected({ fill: fill || undefined })}
                >
                  {!fill && <span aria-hidden>×</span>}
                </button>
              ))}
              <input
                type="color" disabled={readOnly} aria-label="Custom fill colour"
                className="h-6 w-8 cursor-pointer"
                value={/^#[0-9a-f]{6}$/i.test(selectedCell.fill ?? "")
                  ? selectedCell.fill : "#fef3c7"}
                onChange={(e) => patchSelected({ fill: e.target.value })}
              />
            </span>
          </label>
          <label className="flex items-center gap-1 text-sm">
            Number format
            <select
              className="input !w-auto !py-1.5" disabled={readOnly}
              value={selectedCell.number_format ?? "General"}
              onChange={(e) => patchSelected({
                number_format: e.target.value === "General" ? undefined : e.target.value,
              })}
            >
              {NUMBER_FORMATS.map((f) => (
                <option key={f.value} value={f.value}>{f.label}</option>
              ))}
              {selectedCell.number_format
                && !NUMBER_FORMATS.some((f) => f.value === selectedCell.number_format) && (
                <option value={selectedCell.number_format}>{selectedCell.number_format}</option>
              )}
            </select>
          </label>
          <span className="flex-1" />
          <button className={btn} disabled={readOnly} onClick={addRow}>+ Row</button>
          <button className={btn} disabled={readOnly} onClick={deleteRow}>− Row</button>
          <button className={btn} disabled={readOnly} onClick={addCol}>+ Column</button>
          <button className={btn} disabled={readOnly} onClick={deleteCol}>− Column</button>
        </div>

        {/* Grid */}
        <div className="overflow-auto" style={{ maxHeight: "55vh" }}>
          <table className="border-collapse text-sm">
            <thead>
              <tr>
                <th className="border px-2 py-1" style={{ borderColor: "var(--border)", background: "var(--accent-soft)" }} />
                {Array.from({ length: colCount }, (_, c) => (
                  <th key={c} className="border px-2 py-1 font-semibold"
                    style={{
                      borderColor: "var(--border)",
                      background: c === sel.col ? "var(--accent-soft)" : "var(--surface)",
                      color: "var(--muted)",
                    }}>
                    {colName(c)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {Array.from({ length: rowCount }, (_, r) => (
                <tr key={r}>
                  <th className="border px-2 py-0.5 font-semibold"
                    style={{
                      borderColor: "var(--border)",
                      background: r === sel.row ? "var(--accent-soft)" : "var(--surface)",
                      color: "var(--muted)",
                    }}>
                    {r + 1}
                  </th>
                  {Array.from({ length: colCount }, (_, c) => {
                    const cell = sheet.rows[r]?.[c] ?? emptyCell();
                    const key = `${r}:${c}`;
                    const isSel = r === sel.row && c === sel.col;
                    return (
                      <td key={c} className="border p-0"
                        style={{
                          borderColor: "var(--border)",
                          background: cell.fill || undefined,
                          outline: isSel ? "2px solid var(--accent)" : undefined,
                          outlineOffset: -2,
                        }}>
                        <input
                          className="w-28 bg-transparent px-2 py-1 outline-none"
                          style={{ fontWeight: cell.bold ? 700 : 400, color: "inherit" }}
                          aria-label={`Cell ${cellRef(r, c)}`}
                          readOnly={readOnly}
                          value={focused === key
                            ? cellRawText(cell)
                            : formatCellValue(sheet, r, c)}
                          onFocus={() => { setSel({ row: r, col: c }); setFocused(key); }}
                          onChange={(e) => commitCell(r, c, e.target.value)}
                          onBlur={() => setFocused(null)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                          }}
                        />
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Sheet tabs */}
        <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Sheets">
          {sheets.map((s, i) => (
            <button
              key={`${s.name}-${i}`} role="tab" aria-selected={i === active}
              className={`tab ${i === active ? "active" : ""}`}
              onClick={() => { setActive(i); setSel({ row: 0, col: 0 }); }}
            >
              {s.name}
            </button>
          ))}
          <button className={btn} disabled={readOnly} onClick={addSheet}>+ Sheet</button>
          <input
            className="input !w-40 !py-1.5" value={sheet.name} disabled={readOnly}
            aria-label="Sheet name"
            onChange={(e) => updateSheet({ ...sheet, name: e.target.value })}
          />
          <button className={btn} disabled={readOnly || sheets.length <= 1}
            onClick={deleteSheet}>
            Delete sheet
          </button>
        </div>
        <p className="text-xs" style={{ color: "var(--muted)" }}>
          Tip: click a cell, then use the formula bar. Sending rows uses the
          first row as headings (for example: Item, Qty, Price).
        </p>
      </div>

      {/* Agent help */}
      <div className="card space-y-3">
        <h2 className="section-title">Ask the agent</h2>
        <div className="flex flex-wrap gap-2">
          <input
            className="input min-w-52 flex-1" value={agentPrompt}
            placeholder="Optional: tell the agent what to focus on"
            aria-label="Agent instruction"
            onChange={(e) => setAgentPrompt(e.target.value)}
          />
          <button className={btn} disabled={!!busy}
            onClick={() => void askAgent("summarize")}>
            {busy === "summarize" ? "Working…" : "Summarize"}
          </button>
          <button className={btn} disabled={readOnly || !!busy}
            onClick={() => void askAgent("clean")}>
            {busy === "clean" ? "Working…" : "Clean up data"}
          </button>
        </div>
        {agentResult && (
          <div className="space-y-2 rounded border p-3" style={{ borderColor: "var(--border)" }}>
            <p className="pill">
              {agentResult.action === "clean" ? "Cleaned data — check before applying" : "Summary"}
            </p>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap text-sm">
              {agentResult.result.text
                || (agentResult.result.sheets
                  ? sheetsToText(agentResult.result.sheets)
                  : "")}
            </pre>
            <div className="flex flex-wrap gap-2">
              <button className="btn-primary !px-3 !py-1.5 text-sm" disabled={readOnly}
                onClick={applyAgent}>
                {agentResult.action === "clean"
                  ? "Approve and replace sheet"
                  : "Approve and add Summary sheet"}
              </button>
              <button className={btn} onClick={() => setAgentResult(null)}>
                Discard
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
