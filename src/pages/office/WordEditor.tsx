import { useCallback, useEffect, useRef, useState } from "react";
import {
  blankDocument, documentToHtml, documentToMarkdown, documentToText,
  downloadTextFile, escapeHtml, newBlockId, officeDocs, parseTextToBlocks,
  printHtml,
  type AgentAction, type AgentResult, type BlockType, type DocBlock,
  type DocTemplate, type TextRun, type WordDocument,
} from "../../lib/officeDocs";
import { Notice, OfficeHeader, errText } from "./shared";

/**
 * Word editor — open .docx from the Files library or from this
 * computer, edit simple blocks (headings, text, lists, tables,
 * images), start from a template, save back as .docx, export
 * Markdown, print / save as PDF, and ask the agent to draft,
 * rewrite or summarize (you approve before it changes anything).
 * Webginet Team original.
 */

const BLOCK_LABELS: { type: BlockType; label: string }[] = [
  { type: "heading1", label: "Heading 1" },
  { type: "heading2", label: "Heading 2" },
  { type: "heading3", label: "Heading 3" },
  { type: "paragraph", label: "Text" },
  { type: "list", label: "List" },
  { type: "table", label: "Table" },
  { type: "image", label: "Image" },
];

/** Used only if the sidecar has no templates yet. */
const LOCAL_TEMPLATES: (DocTemplate & { make: () => WordDocument })[] = [
  {
    id: "local:letter", name: "Business letter", kind: "docx",
    description: "Simple letter with date and signature.",
    make: () => ({ blocks: [
      { id: newBlockId(), type: "heading1", text: "Business letter" },
      { id: newBlockId(), type: "paragraph", text: "Date: " },
      { id: newBlockId(), type: "paragraph", text: "Dear Sir / Madam," },
      { id: newBlockId(), type: "paragraph", text: "Write your letter here." },
      { id: newBlockId(), type: "paragraph", text: "Kind regards," },
      { id: newBlockId(), type: "paragraph", text: "Your name" },
    ] }),
  },
  {
    id: "local:quotation-cover", name: "Quotation cover note", kind: "docx",
    description: "Short note to send with a quotation.",
    make: () => ({ blocks: [
      { id: newBlockId(), type: "heading1", text: "Quotation" },
      { id: newBlockId(), type: "paragraph", text: "Dear Customer," },
      { id: newBlockId(), type: "paragraph",
        text: "Thank you for asking us for a price. Please find our quotation attached." },
      { id: newBlockId(), type: "list", text: "", items: [
        "Prices include delivery.", "Payment terms: ", "Valid until: ",
      ] },
      { id: newBlockId(), type: "paragraph",
        text: "Please tell us if you need any change." },
    ] }),
  },
  {
    id: "local:meeting-notes", name: "Meeting notes", kind: "docx",
    description: "Agenda, notes and action list.",
    make: () => ({ blocks: [
      { id: newBlockId(), type: "heading1", text: "Meeting notes" },
      { id: newBlockId(), type: "paragraph", text: "Date:    People: " },
      { id: newBlockId(), type: "heading2", text: "Agenda" },
      { id: newBlockId(), type: "list", text: "", ordered: true,
        items: ["First topic", "Second topic"] },
      { id: newBlockId(), type: "heading2", text: "Notes" },
      { id: newBlockId(), type: "paragraph", text: "" },
      { id: newBlockId(), type: "heading2", text: "Actions" },
      { id: newBlockId(), type: "table", text: "",
        rows: [["Action", "Owner", "Due date"], ["", "", ""]] },
    ] }),
  },
  {
    id: "local:report", name: "Simple report", kind: "docx",
    description: "Summary, details and next steps.",
    make: () => ({ blocks: [
      { id: newBlockId(), type: "heading1", text: "Report title" },
      { id: newBlockId(), type: "heading2", text: "Summary" },
      { id: newBlockId(), type: "paragraph", text: "" },
      { id: newBlockId(), type: "heading2", text: "Details" },
      { id: newBlockId(), type: "paragraph", text: "" },
      { id: newBlockId(), type: "heading2", text: "Next steps" },
      { id: newBlockId(), type: "list", text: "", items: [""] },
    ] }),
  },
];

function runsToHtml(block: DocBlock): string {
  if (block.runs && block.runs.length) {
    return block.runs.map((r) =>
      `${r.bold ? "<strong>" : ""}${r.italic ? "<em>" : ""}` +
      `${escapeHtml(r.text)}${r.italic ? "</em>" : ""}${r.bold ? "</strong>" : ""}`,
    ).join("");
  }
  return escapeHtml(block.text);
}

/** Read a contentEditable element back into bold/italic runs. */
function runsFromDom(el: HTMLElement): TextRun[] {
  const runs: TextRun[] = [];
  const walk = (node: Node, bold: boolean, italic: boolean) => {
    if (node.nodeType === Node.TEXT_NODE) {
      const text = node.textContent ?? "";
      if (text) runs.push({ text, bold: bold || undefined, italic: italic || undefined });
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    const tag = (node as HTMLElement).tagName;
    if (tag === "BR") { runs.push({ text: "\n" }); return; }
    const b = bold || tag === "STRONG" || tag === "B";
    const i = italic || tag === "EM" || tag === "I";
    node.childNodes.forEach((child) => walk(child, b, i));
    if (tag === "DIV" || tag === "P") runs.push({ text: "\n" });
  };
  el.childNodes.forEach((child) => walk(child, false, false));
  // Merge neighbours with the same style; trim the trailing newline.
  const merged: TextRun[] = [];
  for (const run of runs) {
    const last = merged[merged.length - 1];
    if (last && !!last.bold === !!run.bold && !!last.italic === !!run.italic) {
      last.text += run.text;
    } else merged.push({ ...run });
  }
  while (merged.length && merged[merged.length - 1].text === "\n") merged.pop();
  if (merged.length) {
    merged[merged.length - 1].text =
      merged[merged.length - 1].text.replace(/\n+$/, "");
  }
  return merged.filter((r) => r.text);
}

export default function WordEditor({
  readOnly, initialItemId,
}: { readOnly: boolean; initialItemId?: string }) {
  const [doc, setDoc] = useState<WordDocument>(() => blankDocument());
  const [filename, setFilename] = useState("Untitled.docx");
  const [itemId, setItemId] = useState<string | undefined>(initialItemId);
  const [selected, setSelected] = useState(0);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [dirty, setDirty] = useState(false);
  /** Bumped when content is replaced from outside (open/template/agent)
   * so the contentEditable blocks remount with the new text. */
  const [version, setVersion] = useState(0);
  const [templates, setTemplates] = useState<DocTemplate[]>([]);
  const [templatePick, setTemplatePick] = useState("");
  const [agentPrompt, setAgentPrompt] = useState("");
  const [agentResult, setAgentResult] = useState<
    { action: AgentAction; result: AgentResult } | null
  >(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const replaceDoc = useCallback((
    next: WordDocument, name: string, id: string | undefined,
  ) => {
    setDoc(next.blocks.length ? next : blankDocument());
    setFilename(name);
    setItemId(id);
    setSelected(0);
    setDirty(false);
    setAgentResult(null);
    setVersion((v) => v + 1);
  }, []);

  const openItem = useCallback(async (id: string) => {
    setBusy("open"); setNotice("");
    try {
      const opened = await officeDocs.open({ item_id: id });
      if (opened.sheets && !opened.document) {
        setNotice("That file is a spreadsheet. Open it in the Excel editor.");
        return;
      }
      replaceDoc(opened.document ?? blankDocument(),
        opened.filename || "Untitled.docx", opened.item_id ?? id);
    } catch (e) {
      setNotice(errText(e, "Could not open that file."));
    } finally { setBusy(""); }
  }, [replaceDoc]);

  useEffect(() => {
    if (initialItemId) void openItem(initialItemId);
  }, [initialItemId, openItem]);

  useEffect(() => {
    let live = true;
    officeDocs.templates()
      .then((list) => {
        if (!live) return;
        const word = list.filter((t) =>
          !t.kind || t.kind === "docx" || t.kind === "word" || t.kind === "document");
        setTemplates(word.length ? word : list.length ? list : LOCAL_TEMPLATES);
      })
      .catch(() => { if (live) setTemplates(LOCAL_TEMPLATES); });
    return () => { live = false; };
  }, []);

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key); setNotice("");
    try { await fn(); }
    catch (e) { setNotice(errText(e, "Something went wrong. Please try again.")); }
    finally { setBusy(""); }
  }

  function updateBlock(index: number, patch: Partial<DocBlock>) {
    setDoc((prev) => ({
      ...prev,
      blocks: prev.blocks.map((b, i) => (i === index ? { ...b, ...patch } : b)),
    }));
    setDirty(true);
  }

  function addBlock(type: BlockType, after = selected) {
    const block: DocBlock = {
      id: newBlockId(), type, text: "",
      items: type === "list" ? [""] : undefined,
      rows: type === "table" ? [["", ""], ["", ""]] : undefined,
      alt: type === "image" ? "Image" : undefined,
    };
    setDoc((prev) => {
      const blocks = [...prev.blocks];
      blocks.splice(Math.min(after + 1, blocks.length), 0, block);
      return { ...prev, blocks };
    });
    setSelected(after + 1);
    setDirty(true);
  }

  function deleteBlock(index: number) {
    setDoc((prev) => ({
      ...prev,
      blocks: prev.blocks.length <= 1
        ? blankDocument().blocks
        : prev.blocks.filter((_, i) => i !== index),
    }));
    setSelected((s) => Math.max(0, Math.min(s, doc.blocks.length - 2)));
    setDirty(true);
    setVersion((v) => v + 1);
  }

  function moveBlock(index: number, dir: -1 | 1) {
    const target = index + dir;
    if (target < 0 || target >= doc.blocks.length) return;
    setDoc((prev) => {
      const blocks = [...prev.blocks];
      [blocks[index], blocks[target]] = [blocks[target], blocks[index]];
      return { ...prev, blocks };
    });
    setSelected(target);
    setDirty(true);
    setVersion((v) => v + 1);
  }

  function changeType(index: number, type: BlockType) {
    const block = doc.blocks[index];
    updateBlock(index, {
      type,
      items: type === "list" ? (block.items?.length ? block.items : [block.text]) : block.items,
      rows: type === "table"
        ? (block.rows?.length ? block.rows : [[block.text, ""], ["", ""]])
        : block.rows,
      alt: type === "image" ? (block.alt || block.text || "Image") : block.alt,
    });
    setVersion((v) => v + 1);
  }

  /** Bold/italic: the highlighted text if there is a selection inside
   * a block, otherwise the whole selected block. */
  function applyMark(mark: "bold" | "italic") {
    const sel = window.getSelection();
    const anchor = sel?.anchorNode;
    const host = anchor instanceof HTMLElement
      ? anchor.closest("[data-block-editor]")
      : anchor?.parentElement?.closest("[data-block-editor]");
    if (host && sel && !sel.isCollapsed) {
      document.execCommand(mark);
      return;
    }
    const block = doc.blocks[selected];
    if (!block || block.type === "list" || block.type === "table"
      || block.type === "image") {
      setNotice("Select some text first, then press Bold or Italic.");
      return;
    }
    const runs = block.runs?.length ? block.runs : [{ text: block.text }];
    const turnOn = !runs.every((r) => r[mark]);
    updateBlock(selected, {
      runs: runs.map((r) => ({ ...r, [mark]: turnOn || undefined })),
    });
    setVersion((v) => v + 1);
  }

  async function onPickFile(file: File | undefined) {
    if (!file) return;
    await run("open", async () => {
      const opened = await officeDocs.openFile(file);
      if (opened.sheets && !opened.document) {
        setNotice("That file is a spreadsheet. Open it in the Excel editor.");
        return;
      }
      replaceDoc(opened.document ?? blankDocument(),
        opened.filename || file.name, opened.item_id);
      setNotice(`Opened ${file.name}.`);
    });
  }

  async function useTemplate() {
    if (!templatePick) return;
    const local = LOCAL_TEMPLATES.find((t) => t.id === templatePick);
    if (local) {
      replaceDoc(local.make(), `${local.name}.docx`, undefined);
      setDirty(true);
      setNotice(`Started from the "${local.name}" template.`);
      return;
    }
    await run("template", async () => {
      const opened = await officeDocs.fromTemplate(templatePick);
      if (opened.sheets && !opened.document) {
        setNotice("That template is a spreadsheet. Use it in the Excel editor.");
        return;
      }
      const name = templates.find((t) => t.id === templatePick)?.name ?? "Template";
      replaceDoc(opened.document ?? blankDocument(),
        opened.filename && opened.filename !== templatePick
          ? opened.filename : `${name}.docx`,
        opened.item_id);
      setDirty(true);
      setNotice(`Started from the "${name}" template.`);
    });
  }

  async function save() {
    const name = /\.docx$/i.test(filename) ? filename
      : `${filename.replace(/\.[^.]+$/, "") || "Untitled"}.docx`;
    await run("save", async () => {
      const saved = await officeDocs.save({
        kind: "docx", filename: name, document: doc, item_id: itemId,
      });
      setFilename(saved.filename || name);
      if (saved.item_id) setItemId(saved.item_id);
      setDirty(false);
      setNotice(`Saved ${saved.filename || name} to your Files library.`);
    });
  }

  async function exportMarkdown() {
    const base = filename.replace(/\.[^.]+$/, "") || "document";
    await run("md", async () => {
      try {
        const out = await officeDocs.exportDoc({
          kind: "docx", format: "md", filename, document: doc,
        });
        if (!out.text) throw new Error("Empty export");
        downloadTextFile(out.filename || `${base}.md`, out.text, "text/markdown");
      } catch {
        downloadTextFile(`${base}.md`, documentToMarkdown(doc), "text/markdown");
      }
      setNotice("Exported as Markdown.");
    });
  }

  async function printPdf() {
    await run("print", async () => {
      let html = "";
      try {
        const out = await officeDocs.exportDoc({
          kind: "docx", format: "html", filename, document: doc,
        });
        html = out.text;
      } catch { /* fall back to local HTML below */ }
      const ok = printHtml(filename, html || documentToHtml(doc));
      if (!ok) {
        setNotice("Your browser blocked the print window. Allow pop-ups and try again.");
      } else {
        setNotice("In the print window, choose “Save as PDF” to make a PDF file.");
      }
    });
  }

  async function askAgent(action: AgentAction) {
    const block = doc.blocks[selected];
    const content = action === "rewrite" && block && block.text
      ? block.text
      : documentToText(doc);
    await run(action, async () => {
      const result = await officeDocs.agent({
        action, content, prompt: agentPrompt.trim() || undefined,
      });
      if (!result.text && !result.document) {
        setNotice("The agent gave no answer. Check a model is ready, then try again.");
        return;
      }
      setAgentResult({ action, result });
    });
  }

  function agentBlocks(): DocBlock[] {
    if (!agentResult) return [];
    return agentResult.result.document?.blocks.length
      ? agentResult.result.document.blocks
      : parseTextToBlocks(agentResult.result.text);
  }

  function applyAgent(mode: "replace" | "append" | "block" | "summary") {
    if (!agentResult) return;
    const blocks = agentBlocks();
    if (!blocks.length) return;
    if (mode === "replace") {
      setDoc({ ...doc, blocks });
      setSelected(0);
    } else if (mode === "append") {
      setDoc({ ...doc, blocks: [...doc.blocks, ...blocks] });
    } else if (mode === "summary") {
      setDoc({
        ...doc,
        blocks: [
          { id: newBlockId(), type: "heading2", text: "Summary" },
          ...blocks, ...doc.blocks,
        ],
      });
      setSelected(0);
    } else {
      // Replace the selected block with the rewritten text.
      const text = blocks.map((b) => b.text).filter(Boolean).join("\n");
      setDoc({
        ...doc,
        blocks: doc.blocks.map((b, i) =>
          i === selected ? { ...b, text, runs: undefined } : b),
      });
    }
    setDirty(true);
    setAgentResult(null);
    setVersion((v) => v + 1);
    setNotice("Agent text applied. Save to keep it.");
  }

  const btn = "btn-ghost !px-2.5 !py-1.5 text-sm";
  const headingClass = (type: BlockType) =>
    type === "heading1" ? "text-2xl font-bold"
    : type === "heading2" ? "text-xl font-bold"
    : type === "heading3" ? "text-base font-bold"
    : "text-sm leading-relaxed";

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Word editor"
        sub="Write documents in simple blocks. Save as Word, export Markdown, or print to PDF."
        action={
          <div className="flex flex-wrap gap-2">
            <button className={btn} disabled={readOnly || !!busy}
              onClick={() => replaceDoc(blankDocument(), "Untitled.docx", undefined)}>
              New document
            </button>
            <button className={btn} disabled={!!busy}
              onClick={() => fileRef.current?.click()}>
              Open file…
            </button>
            <input
              ref={fileRef} type="file" accept=".docx" className="hidden"
              onChange={(e) => { void onPickFile(e.target.files?.[0]); e.target.value = ""; }}
            />
            <button className="btn-primary !px-3 !py-1.5 text-sm"
              disabled={readOnly || !!busy} onClick={() => void save()}>
              {busy === "save" ? "Saving…" : "Save as Word"}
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
          <label className="flex items-center gap-1 text-sm">
            Template
            <select
              className="input !w-auto !py-1.5" value={templatePick}
              disabled={readOnly} aria-label="Template"
              onChange={(e) => setTemplatePick(e.target.value)}
            >
              <option value="">Choose…</option>
              {templates.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}{t.description ? ` — ${t.description}` : ""}
                </option>
              ))}
            </select>
          </label>
          <button className={btn} disabled={readOnly || !templatePick || !!busy}
            onClick={() => void useTemplate()}>
            Use template
          </button>
          <button className={btn} disabled={!!busy} onClick={() => void exportMarkdown()}>
            Export Markdown
          </button>
          <button className={btn} disabled={!!busy} onClick={() => void printPdf()}>
            Print / PDF
          </button>
        </div>

        {/* Formatting toolbar */}
        <div className="flex flex-wrap items-center gap-2">
          <button className={btn} disabled={readOnly}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => applyMark("bold")}>
            <strong>B</strong> Bold
          </button>
          <button className={btn} disabled={readOnly}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => applyMark("italic")}>
            <em>I</em> Italic
          </button>
          <span className="text-sm" style={{ color: "var(--muted)" }}>
            Highlight text first, or it applies to the whole block.
          </span>
          <span className="flex-1" />
          {BLOCK_LABELS.map(({ type, label }) => (
            <button key={type} className={btn} disabled={readOnly}
              onClick={() => addBlock(type)}>
              + {label}
            </button>
          ))}
        </div>

        {/* Blocks — a plain "page" */}
        <div
          className="mx-auto w-full max-w-3xl space-y-2 rounded border p-6"
          style={{ borderColor: "var(--border)", background: "var(--surface)" }}
        >
          {doc.blocks.map((block, index) => (
            <div
              key={`${block.id}-${version}`}
              className="group rounded p-1"
              style={index === selected
                ? { outline: "1px solid var(--border)" } : undefined}
              onClick={() => setSelected(index)}
            >
              <div className="mb-1 flex flex-wrap items-center gap-1">
                <select
                  className="input !w-auto !px-1.5 !py-0.5 text-xs"
                  value={block.type} disabled={readOnly}
                  aria-label={`Block ${index + 1} type`}
                  onChange={(e) => changeType(index, e.target.value as BlockType)}
                >
                  {BLOCK_LABELS.map(({ type, label }) => (
                    <option key={type} value={type}>{label}</option>
                  ))}
                </select>
                {block.type === "list" && (
                  <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                    onClick={() => updateBlock(index, { ordered: !block.ordered })}>
                    {block.ordered ? "Numbered" : "Bullets"}
                  </button>
                )}
                <span className="flex-1" />
                <button className="btn-ghost !px-2 !py-0.5 text-xs"
                  disabled={readOnly || index === 0}
                  aria-label="Move block up" onClick={() => moveBlock(index, -1)}>↑</button>
                <button className="btn-ghost !px-2 !py-0.5 text-xs"
                  disabled={readOnly || index === doc.blocks.length - 1}
                  aria-label="Move block down" onClick={() => moveBlock(index, 1)}>↓</button>
                <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                  onClick={() => deleteBlock(index)}>Delete</button>
              </div>

              {(block.type === "paragraph" || block.type.startsWith("heading")) && (
                <div
                  data-block-editor
                  className={`${headingClass(block.type)} min-h-6 rounded px-1 outline-none`}
                  contentEditable={!readOnly}
                  suppressContentEditableWarning
                  role="textbox" aria-multiline="true"
                  aria-label={BLOCK_LABELS.find((b) => b.type === block.type)?.label}
                  dangerouslySetInnerHTML={{ __html: runsToHtml(block) }}
                  onFocus={() => setSelected(index)}
                  onBlur={(e) => {
                    const runs = runsFromDom(e.currentTarget);
                    updateBlock(index, {
                      runs: runs.length ? runs : undefined,
                      text: runs.map((r) => r.text).join(""),
                    });
                  }}
                />
              )}

              {block.type === "list" && (
                <div className="space-y-1 pl-2">
                  {(block.items?.length ? block.items : [""]).map((item, i) => (
                    <div key={i} className="flex items-center gap-2">
                      <span className="w-6 text-right text-sm"
                        style={{ color: "var(--muted)" }}>
                        {block.ordered ? `${i + 1}.` : "•"}
                      </span>
                      <input
                        className="input !py-1 text-sm" value={item} readOnly={readOnly}
                        aria-label={`List item ${i + 1}`}
                        onFocus={() => setSelected(index)}
                        onChange={(e) => {
                          const items = [...(block.items ?? [""])];
                          items[i] = e.target.value;
                          updateBlock(index, { items });
                        }}
                      />
                      <button className="btn-ghost !px-2 !py-0.5 text-xs"
                        disabled={readOnly} aria-label="Remove list item"
                        onClick={() => updateBlock(index, {
                          items: (block.items ?? []).filter((_, j) => j !== i),
                        })}>
                        ×
                      </button>
                    </div>
                  ))}
                  <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                    onClick={() => updateBlock(index, {
                      items: [...(block.items ?? []), ""],
                    })}>
                    + Item
                  </button>
                </div>
              )}

              {block.type === "table" && (
                <div className="space-y-2 overflow-auto">
                  <table className="border-collapse text-sm">
                    <tbody>
                      {(block.rows?.length ? block.rows : [[""]]).map((row, r) => (
                        <tr key={r}>
                          {row.map((cell, c) => (
                            <td key={c} className="border p-0"
                              style={{ borderColor: "var(--border)" }}>
                              <input
                                className="w-36 bg-transparent px-2 py-1 outline-none"
                                style={{ fontWeight: r === 0 ? 600 : 400, color: "inherit" }}
                                value={cell} readOnly={readOnly}
                                aria-label={`Table row ${r + 1} column ${c + 1}`}
                                onFocus={() => setSelected(index)}
                                onChange={(e) => {
                                  const rows = (block.rows ?? [[""]])
                                    .map((x) => [...x]);
                                  rows[r][c] = e.target.value;
                                  updateBlock(index, { rows });
                                }}
                              />
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <div className="flex flex-wrap gap-1">
                    <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                      onClick={() => updateBlock(index, {
                        rows: [...(block.rows ?? []),
                          Array.from({ length: block.rows?.[0]?.length ?? 1 }, () => "")],
                      })}>
                      + Row
                    </button>
                    <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                      onClick={() => updateBlock(index, {
                        rows: (block.rows ?? []).slice(0, -1),
                      })}>
                      − Row
                    </button>
                    <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                      onClick={() => updateBlock(index, {
                        rows: (block.rows ?? [[""]]).map((row) => [...row, ""]),
                      })}>
                      + Column
                    </button>
                    <button className="btn-ghost !px-2 !py-0.5 text-xs" disabled={readOnly}
                      onClick={() => updateBlock(index, {
                        rows: (block.rows ?? [[""]]).map((row) => row.slice(0, -1)),
                      })}>
                      − Column
                    </button>
                  </div>
                </div>
              )}

              {block.type === "image" && (
                <div className="space-y-2">
                  {block.src ? (
                    <img src={block.src} alt={block.alt || "Image"}
                      className="max-w-full rounded" />
                  ) : (
                    <div
                      className="flex min-h-28 items-center justify-center rounded border border-dashed text-sm"
                      style={{ borderColor: "var(--border)", color: "var(--muted)" }}
                    >
                      Image placeholder — {block.alt || "add a caption below"}
                    </div>
                  )}
                  <div className="flex flex-wrap gap-2">
                    <input
                      className="input min-w-40 flex-1 !py-1 text-sm"
                      value={block.alt ?? ""} readOnly={readOnly}
                      placeholder="Caption (what the image shows)"
                      aria-label="Image caption"
                      onChange={(e) => updateBlock(index, { alt: e.target.value })}
                    />
                    <input
                      className="input min-w-40 flex-1 !py-1 text-sm"
                      value={block.src ?? ""} readOnly={readOnly}
                      placeholder="Image link (optional)"
                      aria-label="Image link"
                      onChange={(e) => updateBlock(index, { src: e.target.value })}
                    />
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>
        <p className="text-xs" style={{ color: "var(--muted)" }}>
          Tip: click a block to select it. The + buttons above add a new
          block after the selected one.
        </p>
      </div>

      {/* Agent help */}
      <div className="card space-y-3">
        <h2 className="section-title">Ask the agent</h2>
        <div className="flex flex-wrap gap-2">
          <input
            className="input min-w-52 flex-1" value={agentPrompt}
            placeholder="Optional: e.g. “a short letter asking for payment”"
            aria-label="Agent instruction"
            onChange={(e) => setAgentPrompt(e.target.value)}
          />
          <button className={btn} disabled={readOnly || !!busy}
            onClick={() => void askAgent("draft")}>
            {busy === "draft" ? "Working…" : "Draft for me"}
          </button>
          <button className={btn} disabled={readOnly || !!busy}
            onClick={() => void askAgent("rewrite")}>
            {busy === "rewrite" ? "Working…" : "Rewrite selected block"}
          </button>
          <button className={btn} disabled={!!busy}
            onClick={() => void askAgent("summarize")}>
            {busy === "summarize" ? "Working…" : "Summarize"}
          </button>
        </div>
        {agentResult && (
          <div className="space-y-2 rounded border p-3" style={{ borderColor: "var(--border)" }}>
            <p className="pill">
              {agentResult.action === "draft" ? "Draft — check before applying"
                : agentResult.action === "rewrite" ? "Rewrite — check before applying"
                : "Summary"}
            </p>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap text-sm">
              {agentResult.result.text
                || (agentResult.result.document
                  ? documentToText(agentResult.result.document)
                  : "")}
            </pre>
            <div className="flex flex-wrap gap-2">
              {agentResult.action === "rewrite" && (
                <button className="btn-primary !px-3 !py-1.5 text-sm" disabled={readOnly}
                  onClick={() => applyAgent("block")}>
                  Approve and replace selected block
                </button>
              )}
              {agentResult.action === "summarize" ? (
                <button className="btn-primary !px-3 !py-1.5 text-sm" disabled={readOnly}
                  onClick={() => applyAgent("summary")}>
                  Approve and add summary at top
                </button>
              ) : (
                <>
                  <button className="btn-ghost !px-3 !py-1.5 text-sm" disabled={readOnly}
                    onClick={() => applyAgent("append")}>
                    Add to end
                  </button>
                  <button className="btn-ghost !px-3 !py-1.5 text-sm" disabled={readOnly}
                    onClick={() => applyAgent("replace")}>
                    Replace whole document
                  </button>
                </>
              )}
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
