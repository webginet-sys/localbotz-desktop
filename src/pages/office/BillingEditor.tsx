import { useEffect, useMemo, useRef, useState } from "react";
import {
  billing, computeTotals, formatMoney, lineTotal,
  COMMON_CURRENCIES, INVOICE_STATUSES, PAYMENT_METHODS, QUOTE_STATUSES,
  type CatalogItem, type Company, type Invoice, type Payment,
  type Quote, type QuoteTemplate,
} from "../../lib/billing";
import { Field, Notice, dayKey, errText, todayKey } from "./shared";

/** Shared quotation / invoice editor. Webginet Team original.
 * The parent page owns create/update/delete; export, save-to-Documents,
 * catalog quick-add and invoice payments are handled here. */

export type BillingKind = "quotation" | "invoice";

export function statusLabel(kind: BillingKind, status: string): string {
  const list = kind === "quotation" ? QUOTE_STATUSES : INVOICE_STATUSES;
  return list.find((s) => s.value === status)?.label
    ?? status.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function StatusPill({ kind, status }: { kind: BillingKind; status: string }) {
  const bad = ["rejected", "expired", "overdue", "cancelled"].includes(status);
  const warn = ["sent", "unpaid", "partially_paid"].includes(status);
  return (
    <span className={bad ? "pill bad" : warn ? "pill warn" : "pill"}>
      {statusLabel(kind, status)}
    </span>
  );
}

interface ItemRow {
  key: number;
  description: string;
  detail: string;
  quantity: string;
  unit: string;
  unit_price: string;
  discount_percent: string;
}

const p = (s: string) => {
  const n = Number(s);
  return Number.isFinite(n) ? n : 0;
};

function addDays(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() + (Number.isFinite(days) && days > 0 ? days : 30));
  return dayKey(d.toISOString());
}

function downloadBlob(filename: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function base64Blob(b64: string, type: string): Blob {
  const clean = b64.replace(/^data:[^;]+;base64,/, "").replace(/\s/g, "");
  const bin = atob(clean);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new Blob([bytes], { type });
}

export default function BillingEditor({
  kind, doc, company, catalog, readOnly,
  onSave, onCancel, onDuplicate, onConvert, onDelete,
  onUseTemplate, onCatalogChanged, onChanged,
}: {
  kind: BillingKind;
  /** null = creating a new document. */
  doc: Quote | Invoice | null;
  company: Company | null;
  catalog: CatalogItem[];
  readOnly: boolean;
  onSave: (payload: Record<string, unknown>) => Promise<void>;
  onCancel: () => void;
  onDuplicate?: () => Promise<void>;
  onConvert?: () => Promise<void>;
  onDelete?: () => Promise<void>;
  onUseTemplate?: (templateId: string) => Promise<void>;
  onCatalogChanged?: () => void;
  /** List behind the editor changed (e.g. a payment was added). */
  onChanged?: () => void;
}) {
  const isQuote = kind === "quotation";
  const noun = isQuote ? "quotation" : "invoice";
  const keyRef = useRef(1000);
  const nextKey = () => ++keyRef.current;

  const blankRow = (): ItemRow => ({
    key: nextKey(), description: "", detail: "", quantity: "1",
    unit: "pcs", unit_price: "", discount_percent: "0",
  });

  const [form, setForm] = useState(() => ({
    number: doc?.number ?? "",
    status: doc?.status ?? "draft",
    title: doc?.title ?? "",
    client_name: doc?.client_name ?? "",
    client_company: doc?.client_company ?? "",
    client_email: doc?.client_email ?? "",
    client_phone: doc?.client_phone ?? "",
    client_address: doc?.client_address ?? "",
    project: doc?.project ?? "",
    currency: doc?.currency || company?.currency || "",
    issue_date: dayKey(doc?.issue_date) || todayKey(),
    valid_until: isQuote
      ? dayKey((doc as Quote | null)?.valid_until) || addDays(company?.quotation_validity_days ?? 30)
      : "",
    due_date: !isQuote
      ? dayKey((doc as Invoice | null)?.due_date) || addDays(company?.invoice_due_days ?? 30)
      : "",
    discount_percent: String(doc?.discount_percent ?? company?.default_discount_percent ?? 0),
    tax_rate: String(doc?.tax_rate ?? company?.default_tax_rate ?? 0),
    terms: doc?.terms ?? company?.default_terms ?? "",
    notes: doc?.notes ?? company?.default_notes ?? "",
    goal_id: doc?.goal_id ?? "",
    sales_id: doc?.sales_id ?? "",
    document_id: doc?.document_id ?? "",
  }));
  const [items, setItems] = useState<ItemRow[]>(() =>
    doc?.items.length
      ? doc.items.map((i) => ({
          key: nextKey(), description: i.description, detail: i.detail,
          quantity: String(i.quantity), unit: i.unit,
          unit_price: String(i.unit_price),
          discount_percent: String(i.discount_percent),
        }))
      : [blankRow()]);
  const [payments, setPayments] = useState<Payment[]>(
    () => (!isQuote && doc ? (doc as Invoice).payments : []));
  const [payForm, setPayForm] = useState({
    date: todayKey(), amount: "", method: PAYMENT_METHODS[0] as string, note: "",
  });
  const [catalogPick, setCatalogPick] = useState("");
  const [templates, setTemplates] = useState<QuoteTemplate[]>([]);
  const [templatePick, setTemplatePick] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [dirty, setDirty] = useState(false);

  const set = (patch: Partial<typeof form>) => {
    setForm((f) => ({ ...f, ...patch }));
    setDirty(true);
  };
  const setItem = (key: number, patch: Partial<ItemRow>) => {
    setItems((rows) => rows.map((r) => (r.key === key ? { ...r, ...patch } : r)));
    setDirty(true);
  };

  useEffect(() => {
    if (!isQuote || doc?.id) return;
    let live = true;
    billing.listTemplates()
      .then((t) => { if (live) setTemplates(t); })
      .catch(() => { /* templates are optional */ });
    return () => { live = false; };
  }, [isQuote, doc?.id]);

  const numericItems = useMemo(() => items.map((r) => ({
    quantity: p(r.quantity), unit_price: p(r.unit_price),
    discount_percent: p(r.discount_percent),
  })), [items]);
  const totals = useMemo(
    () => computeTotals(numericItems, p(form.discount_percent), p(form.tax_rate)),
    [numericItems, form.discount_percent, form.tax_rate]);
  const paid = payments.reduce((s, x) => s + x.amount, 0);
  const balance = Math.round((totals.total - paid) * 100) / 100;
  const currency = form.currency.trim().toUpperCase();
  const money = (n: number) => formatMoney(n, currency);

  async function run(key: string, fn: () => Promise<string>) {
    setBusy(key); setNotice("");
    try {
      setNotice(await fn());
    } catch (e) {
      setNotice(errText(e, "Something went wrong. Please try again."));
    } finally { setBusy(""); }
  }

  async function save() {
    if (!form.client_name.trim() && !form.client_company.trim()) {
      setNotice("Add the client name or company first.");
      return;
    }
    const clean = items.filter((r) => r.description.trim());
    if (!clean.length) {
      setNotice("Add at least one item with a description.");
      return;
    }
    await run("save", async () => {
      const payload: Record<string, unknown> = {
        number: form.number.trim() || undefined,
        status: form.status,
        title: form.title.trim(),
        client_name: form.client_name.trim(),
        client: form.client_name.trim() || form.client_company.trim(),
        client_company: form.client_company.trim(),
        client_email: form.client_email.trim(),
        client_phone: form.client_phone.trim(),
        client_address: form.client_address.trim(),
        project: form.project.trim(),
        currency,
        issue_date: form.issue_date || null,
        ...(isQuote
          ? { valid_until: form.valid_until || null }
          : { due_date: form.due_date || null }),
        items: clean.map((r) => {
          const n = {
            quantity: p(r.quantity), unit_price: p(r.unit_price),
            discount_percent: p(r.discount_percent),
          };
          return {
            description: r.description.trim(), detail: r.detail.trim(),
            quantity: n.quantity, unit: r.unit.trim() || "pcs",
            unit_price: n.unit_price, discount_percent: n.discount_percent,
            amount: lineTotal(n),
          };
        }),
        discount_percent: p(form.discount_percent),
        tax_rate: p(form.tax_rate),
        subtotal: totals.subtotal,
        discount_amount: totals.discount_amount,
        tax_amount: totals.tax_amount,
        total: totals.total,
        terms: form.terms,
        notes: form.notes,
        goal_id: form.goal_id.trim() || null,
        sales_id: form.sales_id.trim() || null,
        document_id: form.document_id.trim() || null,
      };
      await onSave(payload);
      setDirty(false);
      return doc?.id ? `${noun[0].toUpperCase()}${noun.slice(1)} saved.` : "";
    });
  }

  async function exportAs(format: "html" | "csv" | "pdf") {
    if (!doc?.id) return;
    await run(`export-${format}`, async () => {
      const r = await billing.exportDocument(doc.id, kind, format);
      if (!r.content) {
        throw new Error(r.error
          || (format === "pdf"
            ? "PDF is not available on this machine. Use Print (HTML) and save as PDF from the print window."
            : `Could not create the ${format.toUpperCase()} file.`));
      }
      if (format === "html") {
        const win = window.open("", "_blank");
        if (!win) {
          downloadBlob(r.filename || `${noun}.html`,
            new Blob([r.content], { type: "text/html" }));
          return "Print window was blocked, so the HTML file was downloaded instead. Open it and print.";
        }
        win.document.open();
        win.document.write(r.content);
        win.document.close();
        win.focus();
        window.setTimeout(() => { try { win.print(); } catch { /* user can print manually */ } }, 400);
        return "Opened the print view. Choose “Save as PDF” there if you need a PDF.";
      }
      if (format === "pdf") {
        downloadBlob(r.filename || `${noun}.pdf`,
          base64Blob(r.content, r.content_type || "application/pdf"));
        return "PDF downloaded.";
      }
      downloadBlob(r.filename || `${noun}.csv`,
        new Blob([r.content], { type: r.content_type || "text/csv" }));
      return "CSV downloaded.";
    });
  }

  function addFromCatalog() {
    const item = catalog.find((c) => c.id === catalogPick);
    if (!item) return;
    setItems((rows) => [...rows.filter((r) => r.description.trim() || rows.length > 1), {
      key: nextKey(), description: item.name, detail: item.description,
      quantity: "1", unit: item.unit || "pcs",
      unit_price: String(item.unit_price), discount_percent: "0",
    }]);
    setDirty(true);
    setCatalogPick("");
  }

  async function saveRowToCatalog(row: ItemRow) {
    if (!row.description.trim()) { setNotice("Give the item a description first."); return; }
    await run(`catalog-${row.key}`, async () => {
      await billing.createCatalogItem({
        name: row.description.trim(), description: row.detail.trim(),
        unit: row.unit.trim() || "pcs", unit_price: p(row.unit_price), currency,
      });
      onCatalogChanged?.();
      return `“${row.description.trim()}” saved to the item catalog.`;
    });
  }

  async function addPayment() {
    if (!doc?.id) return;
    const amount = p(payForm.amount);
    if (amount <= 0) { setNotice("Enter a payment amount above zero."); return; }
    await run("payment", async () => {
      const inv = await billing.addPayment(doc.id, {
        date: payForm.date || todayKey(), amount,
        method: payForm.method, note: payForm.note.trim(),
      });
      if (inv.payments.length) setPayments(inv.payments);
      else setPayments((prev) => [...prev, {
        id: String(Date.now()), date: payForm.date, amount,
        method: payForm.method, note: payForm.note.trim(),
      }]);
      setPayForm({ ...payForm, amount: "", note: "" });
      onChanged?.();
      return "Payment recorded.";
    });
  }

  const statuses = isQuote ? QUOTE_STATUSES : INVOICE_STATUSES;

  return (
    <section className="card space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="section-title">
            {doc?.id
              ? `${isQuote ? "Quotation" : "Invoice"} ${doc.number || ""}`.trim()
              : `New ${noun}`}
          </h2>
          {doc?.id && dirty && (
            <p className="text-xs" style={{ color: "var(--muted)" }}>
              You have unsaved changes. Export and print use the last saved version.
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn-ghost !py-1.5 text-sm" onClick={onCancel}>
            Back to list
          </button>
          {isQuote && doc?.id && onDuplicate && (
            <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || !!busy}
              onClick={() => void run("duplicate", async () => {
                await onDuplicate(); return "Quotation duplicated.";
              })}>
              Duplicate
            </button>
          )}
          {isQuote && doc?.id && onConvert && (
            <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || !!busy}
              onClick={() => void run("convert", async () => {
                await onConvert(); return "";
              })}>
              Convert to invoice
            </button>
          )}
          {doc?.id && onDelete && (
            <button className="btn-ghost !py-1.5 text-sm hover:text-red-600"
              disabled={readOnly || !!busy}
              onClick={() => {
                if (window.confirm(`Delete this ${noun}? This cannot be undone.`)) {
                  void run("delete", async () => { await onDelete(); return ""; });
                }
              }}>
              Delete
            </button>
          )}
        </div>
      </div>

      <Notice text={notice} />
      {readOnly && (
        <p className="text-sm" style={{ color: "var(--muted)" }}>
          Read-only mode: you can view, print and download, but not change anything.
        </p>
      )}

      {isQuote && !doc?.id && templates.length > 0 && onUseTemplate && (
        <div className="flex flex-wrap items-end gap-2 rounded-lg p-3"
          style={{ background: "var(--accent-soft)" }}>
          <div className="min-w-56 flex-1">
            <Field label="Start from a template">
              <select className="input" value={templatePick} disabled={readOnly}
                onChange={(e) => setTemplatePick(e.target.value)}>
                <option value="">Choose a template…</option>
                {templates.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}{t.category ? ` (${t.category})` : ""}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <button className="btn-ghost !py-1.5 text-sm"
            disabled={readOnly || !templatePick || !!busy}
            onClick={() => void run("template", async () => {
              await onUseTemplate(templatePick); return "";
            })}>
            {busy === "template" ? "Creating…" : "Use template"}
          </button>
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="Client name">
          <input className="input" value={form.client_name} disabled={readOnly}
            placeholder="e.g. Ahmed Khan"
            onChange={(e) => set({ client_name: e.target.value })} />
        </Field>
        <Field label="Client company">
          <input className="input" value={form.client_company} disabled={readOnly}
            onChange={(e) => set({ client_company: e.target.value })} />
        </Field>
        <Field label="Client email">
          <input className="input" type="email" value={form.client_email} disabled={readOnly}
            onChange={(e) => set({ client_email: e.target.value })} />
        </Field>
        <Field label="Client phone">
          <input className="input" value={form.client_phone} disabled={readOnly}
            onChange={(e) => set({ client_phone: e.target.value })} />
        </Field>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Client address">
          <textarea className="input" rows={2} value={form.client_address} disabled={readOnly}
            onChange={(e) => set({ client_address: e.target.value })} />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Project">
            <input className="input" value={form.project} disabled={readOnly}
              placeholder="e.g. CCTV for 6 buildings"
              onChange={(e) => set({ project: e.target.value })} />
          </Field>
          <Field label="Title (optional)">
            <input className="input" value={form.title} disabled={readOnly}
              onChange={(e) => set({ title: e.target.value })} />
          </Field>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <Field label={`${isQuote ? "Quotation" : "Invoice"} number`}>
          <input className="input" value={form.number} disabled={readOnly}
            placeholder="Blank = auto number"
            onChange={(e) => set({ number: e.target.value })} />
        </Field>
        <Field label="Status">
          <select className="input" value={form.status} disabled={readOnly}
            onChange={(e) => set({ status: e.target.value })}>
            {statuses.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            {!statuses.some((s) => s.value === form.status) && (
              <option value={form.status}>{statusLabel(kind, form.status)}</option>
            )}
          </select>
        </Field>
        <Field label="Currency">
          <input className="input" value={form.currency} disabled={readOnly}
            placeholder="e.g. QAR" list="billing-currencies" maxLength={3}
            onChange={(e) => set({ currency: e.target.value.toUpperCase() })} />
          <datalist id="billing-currencies">
            {COMMON_CURRENCIES.map((c) => <option key={c} value={c} />)}
          </datalist>
        </Field>
        <Field label="Issue date">
          <input className="input" type="date" value={form.issue_date} disabled={readOnly}
            onChange={(e) => set({ issue_date: e.target.value })} />
        </Field>
        {isQuote ? (
          <Field label="Valid until">
            <input className="input" type="date" value={form.valid_until} disabled={readOnly}
              onChange={(e) => set({ valid_until: e.target.value })} />
          </Field>
        ) : (
          <Field label="Due date">
            <input className="input" type="date" value={form.due_date} disabled={readOnly}
              onChange={(e) => set({ due_date: e.target.value })} />
          </Field>
        )}
      </div>

      <div>
        <div className="flex flex-wrap items-end justify-between gap-2">
          <h3 className="section-title">Items</h3>
          {catalog.length > 0 && (
            <div className="flex items-end gap-2">
              <div className="w-64 max-w-full">
                <Field label="Quick-add from catalog">
                  <select className="input" value={catalogPick} disabled={readOnly}
                    onChange={(e) => setCatalogPick(e.target.value)}>
                    <option value="">Choose a saved item…</option>
                    {catalog.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name} — {formatMoney(c.unit_price, c.currency || currency)}
                      </option>
                    ))}
                  </select>
                </Field>
              </div>
              <button className="btn-ghost shrink-0 !py-1.5 text-sm"
                disabled={readOnly || !catalogPick} onClick={addFromCatalog}>
                Add
              </button>
            </div>
          )}
        </div>

        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-sm" style={{ minWidth: 760 }}>
            <thead>
              <tr className="text-left" style={{ color: "var(--muted)" }}>
                <th className="py-1 pr-2 font-medium">Description</th>
                <th className="py-1 pr-2 font-medium" style={{ width: 80 }}>Qty</th>
                <th className="py-1 pr-2 font-medium" style={{ width: 90 }}>Unit</th>
                <th className="py-1 pr-2 font-medium" style={{ width: 130 }}>Unit price</th>
                <th className="py-1 pr-2 font-medium" style={{ width: 90 }}>Disc %</th>
                <th className="py-1 pr-2 text-right font-medium" style={{ width: 130 }}>Line total</th>
                <th className="py-1 font-medium" style={{ width: 110 }}><span className="sr-only">Row actions</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((row, i) => (
                <tr key={row.key} className="align-top">
                  <td className="py-1 pr-2">
                    <input className="input" value={row.description} disabled={readOnly}
                      placeholder="What are you supplying?"
                      aria-label={`Item ${i + 1} description`}
                      onChange={(e) => setItem(row.key, { description: e.target.value })} />
                    <input className="input mt-1 !py-1 text-xs" value={row.detail}
                      disabled={readOnly} placeholder="Extra detail (optional)"
                      aria-label={`Item ${i + 1} detail`}
                      onChange={(e) => setItem(row.key, { detail: e.target.value })} />
                  </td>
                  <td className="py-1 pr-2">
                    <input className="input" type="number" min="0" step="any"
                      value={row.quantity} disabled={readOnly}
                      aria-label={`Item ${i + 1} quantity`}
                      onChange={(e) => setItem(row.key, { quantity: e.target.value })} />
                  </td>
                  <td className="py-1 pr-2">
                    <input className="input" value={row.unit} disabled={readOnly}
                      placeholder="pcs" aria-label={`Item ${i + 1} unit`}
                      onChange={(e) => setItem(row.key, { unit: e.target.value })} />
                  </td>
                  <td className="py-1 pr-2">
                    <input className="input" type="number" min="0" step="any"
                      value={row.unit_price} disabled={readOnly}
                      aria-label={`Item ${i + 1} unit price`}
                      onChange={(e) => setItem(row.key, { unit_price: e.target.value })} />
                  </td>
                  <td className="py-1 pr-2">
                    <input className="input" type="number" min="0" max="100" step="any"
                      value={row.discount_percent} disabled={readOnly}
                      aria-label={`Item ${i + 1} discount percent`}
                      onChange={(e) => setItem(row.key, { discount_percent: e.target.value })} />
                  </td>
                  <td className="py-2 pr-2 text-right font-semibold">
                    {money(lineTotal(numericItems[i]))}
                  </td>
                  <td className="py-1">
                    <div className="flex flex-col gap-1">
                      <button className="btn-ghost !px-2 !py-1 text-xs"
                        disabled={readOnly || !!busy}
                        title="Save this item to the catalog for next time"
                        onClick={() => void saveRowToCatalog(row)}>
                        Save to catalog
                      </button>
                      <button className="btn-ghost !px-2 !py-1 text-xs hover:text-red-600"
                        disabled={readOnly || items.length <= 1}
                        onClick={() => {
                          setItems((rows) => rows.filter((r) => r.key !== row.key));
                          setDirty(true);
                        }}>
                        Remove
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <button className="btn-ghost mt-2 !py-1.5 text-sm" disabled={readOnly}
          onClick={() => { setItems((rows) => [...rows, blankRow()]); setDirty(true); }}>
          Add item
        </button>
      </div>

      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="grid min-w-64 flex-1 gap-3 sm:grid-cols-2">
          <Field label="Overall discount %">
            <input className="input" type="number" min="0" max="100" step="any"
              value={form.discount_percent} disabled={readOnly}
              onChange={(e) => set({ discount_percent: e.target.value })} />
          </Field>
          <Field label="Tax %">
            <input className="input" type="number" min="0" step="any"
              value={form.tax_rate} disabled={readOnly}
              onChange={(e) => set({ tax_rate: e.target.value })} />
          </Field>
        </div>
        <dl className="w-72 max-w-full space-y-1 text-sm">
          <div className="flex justify-between"><dt>Subtotal</dt><dd>{money(totals.subtotal)}</dd></div>
          <div className="flex justify-between">
            <dt>Discount</dt><dd>−{money(totals.discount_amount)}</dd>
          </div>
          <div className="flex justify-between">
            <dt>Tax ({p(form.tax_rate)}%)</dt><dd>{money(totals.tax_amount)}</dd>
          </div>
          <div className="flex justify-between border-t pt-1 text-base font-bold"
            style={{ borderColor: "var(--border)" }}>
            <dt>Total</dt><dd>{money(totals.total)}</dd>
          </div>
          {!isQuote && (
            <>
              <div className="flex justify-between"><dt>Paid</dt><dd>{money(paid)}</dd></div>
              <div className="flex justify-between font-semibold">
                <dt>Balance due</dt><dd>{money(balance)}</dd>
              </div>
            </>
          )}
        </dl>
      </div>

      {!isQuote && (
        <div className="space-y-3 rounded-lg p-3" style={{ background: "var(--accent-soft)" }}>
          <h3 className="section-title">Payments</h3>
          {payments.length === 0
            ? <p className="text-sm" style={{ color: "var(--muted)" }}>No payments recorded yet.</p>
            : (
              <ul className="space-y-1 text-sm">
                {payments.map((pay) => (
                  <li key={pay.id} className="flex flex-wrap gap-x-3">
                    <span className="font-semibold">{money(pay.amount)}</span>
                    <span>{pay.method || "Payment"}</span>
                    {pay.date && <span style={{ color: "var(--muted)" }}>{dayKey(pay.date)}</span>}
                    {pay.note && <span style={{ color: "var(--muted)" }}>{pay.note}</span>}
                  </li>
                ))}
              </ul>
            )}
          {doc?.id ? (
            <div className="grid items-end gap-3 sm:grid-cols-2 lg:grid-cols-5">
              <Field label="Payment date">
                <input className="input" type="date" value={payForm.date} disabled={readOnly}
                  onChange={(e) => setPayForm({ ...payForm, date: e.target.value })} />
              </Field>
              <Field label="Amount">
                <input className="input" type="number" min="0" step="any"
                  value={payForm.amount} disabled={readOnly}
                  placeholder={balance > 0 ? String(balance) : ""}
                  onChange={(e) => setPayForm({ ...payForm, amount: e.target.value })} />
              </Field>
              <Field label="Method">
                <select className="input" value={payForm.method} disabled={readOnly}
                  onChange={(e) => setPayForm({ ...payForm, method: e.target.value })}>
                  {PAYMENT_METHODS.map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
              </Field>
              <Field label="Note / reference">
                <input className="input" value={payForm.note} disabled={readOnly}
                  onChange={(e) => setPayForm({ ...payForm, note: e.target.value })} />
              </Field>
              <button className="btn-primary !py-2 text-sm"
                disabled={readOnly || busy === "payment"}
                onClick={() => void addPayment()}>
                {busy === "payment" ? "Adding…" : "Add payment"}
              </button>
            </div>
          ) : (
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              Save the invoice first, then you can record payments here.
            </p>
          )}
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Terms & conditions">
          <textarea className="input" rows={4} value={form.terms} disabled={readOnly}
            placeholder="Payment terms, delivery, warranty…"
            onChange={(e) => set({ terms: e.target.value })} />
        </Field>
        <Field label="Notes">
          <textarea className="input" rows={4} value={form.notes} disabled={readOnly}
            placeholder="Notes shown on the document"
            onChange={(e) => set({ notes: e.target.value })} />
        </Field>
      </div>

      <div>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Linked goal ID (optional)">
            <input className="input" value={form.goal_id} disabled={readOnly}
              onChange={(e) => set({ goal_id: e.target.value })} />
          </Field>
          <Field label="Linked sales entry ID (optional)">
            <input className="input" value={form.sales_id} disabled={readOnly}
              onChange={(e) => set({ sales_id: e.target.value })} />
          </Field>
          <Field label="Linked document ID (optional)">
            <input className="input" value={form.document_id} disabled={readOnly}
              onChange={(e) => set({ document_id: e.target.value })} />
          </Field>
        </div>
        <p className="mt-1 text-xs" style={{ color: "var(--muted)" }}>
          Paste an ID to link this {noun} to a goal, sales entry or document.
        </p>
      </div>

      <div className="flex flex-wrap gap-2 border-t pt-3" style={{ borderColor: "var(--border)" }}>
        <button className="btn-primary" disabled={readOnly || busy === "save"}
          onClick={() => void save()}>
          {busy === "save" ? "Saving…" : doc?.id ? `Save ${noun}` : `Create ${noun}`}
        </button>
        {doc?.id && (
          <>
            <button className="btn-ghost !py-1.5 text-sm" disabled={!!busy}
              onClick={() => void exportAs("html")}>
              {busy === "export-html" ? "Opening…" : "Print / preview"}
            </button>
            <button className="btn-ghost !py-1.5 text-sm" disabled={!!busy}
              onClick={() => void exportAs("csv")}>
              Download CSV
            </button>
            <button className="btn-ghost !py-1.5 text-sm" disabled={!!busy}
              onClick={() => void exportAs("pdf")}>
              Download PDF
            </button>
            <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || !!busy}
              onClick={() => void run("save-doc", () => billing.saveDocument(kind, doc.id))}>
              {busy === "save-doc" ? "Saving…" : "Save copy to Documents"}
            </button>
          </>
        )}
      </div>
    </section>
  );
}
