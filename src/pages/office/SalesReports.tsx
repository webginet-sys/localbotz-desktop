import { useCallback, useEffect, useMemo, useState } from "react";
import { office, type SalesEntry, type SalesReport } from "../../lib/office";
import {
  OfficeHeader, State, Notice, Field, fmtDate, fmtMoney, errText,
  downloadText, dayKey,
} from "./shared";

/** Sales reports — record sales, see totals by status and salesperson,
 * a simple month chart, and export CSV. Webginet Team original. */

const STATUSES = ["pending", "confirmed", "invoiced", "paid", "cancelled"];
const EMPTY = {
  date: "", client: "", item: "", amount: "", currency: "",
  status: "pending", salesperson: "", document_id: "", notes: "",
};

function groupTotals(
  entries: SalesEntry[], key: (e: SalesEntry) => string,
): { label: string; total: number; count: number }[] {
  const map = new Map<string, { label: string; total: number; count: number }>();
  for (const e of entries) {
    const label = key(e) || "—";
    const row = map.get(label) ?? { label, total: 0, count: 0 };
    row.total += e.amount; row.count += 1;
    map.set(label, row);
  }
  return [...map.values()].sort((a, b) => b.total - a.total);
}

export default function SalesReports({ readOnly }: { readOnly: boolean }) {
  const [entries, setEntries] = useState<SalesEntry[]>([]);
  const [report, setReport] = useState<SalesReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [month, setMonth] = useState(() => new Date().toISOString().slice(0, 7));
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [list, rep] = await Promise.all([
        office.listSales(),
        office.salesReport(month).catch(() => null),
      ]);
      setEntries(list);
      setReport(rep);
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load sales."));
    } finally { setLoading(false); }
  }, [month]);

  useEffect(() => { void refresh(); }, [refresh]);

  const monthEntries = useMemo(
    () => entries.filter((e) => !month || dayKey(e.date).startsWith(month)),
    [entries, month],
  );
  const currency = report?.currency || monthEntries.find((e) => e.currency)?.currency || "";
  const total = report && report.month === month && report.total
    ? report.total
    : monthEntries.reduce((n, e) => n + e.amount, 0);
  const byStatus = report?.by_status.length
    ? report.by_status : groupTotals(monthEntries, (e) => e.status);
  const byPerson = report?.by_salesperson.length
    ? report.by_salesperson : groupTotals(monthEntries, (e) => e.salesperson);
  const byMonth = useMemo(() => {
    if (report?.by_month.length) return [...report.by_month].sort((a, b) => a.label.localeCompare(b.label));
    return groupTotals(entries, (e) => dayKey(e.date).slice(0, 7))
      .sort((a, b) => a.label.localeCompare(b.label));
  }, [report, entries]);
  const maxMonth = Math.max(1, ...byMonth.map((m) => m.total));

  function startEdit(e: SalesEntry) {
    setEditingId(e.id); setShowForm(true);
    setForm({
      date: dayKey(e.date), client: e.client, item: e.item,
      amount: String(e.amount), currency: e.currency, status: e.status,
      salesperson: e.salesperson, document_id: e.document_id ?? "", notes: e.notes,
    });
  }

  async function save() {
    if (!form.client.trim() && !form.item.trim()) {
      setNotice("Add at least a client or what was sold."); return;
    }
    if (form.amount === "" || Number.isNaN(Number(form.amount))) {
      setNotice("Enter the sale amount as a number."); return;
    }
    setBusy("save"); setNotice("");
    const body = {
      ...form, amount: Number(form.amount), date: form.date || null,
      document_id: form.document_id || null,
    };
    try {
      if (editingId) await office.updateSale(editingId, body);
      else await office.createSale(body);
      setForm(EMPTY); setEditingId(null); setShowForm(false);
      setNotice(editingId ? "Sale saved." : "Sale recorded.");
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not save the sale."));
    } finally { setBusy(""); }
  }

  async function act(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key); setNotice("");
    try { await fn(); setNotice(ok); await refresh(); }
    catch (e) { setNotice(errText(e, "Something went wrong.")); }
    finally { setBusy(""); }
  }

  async function exportCsv() {
    setBusy("csv"); setNotice("");
    try {
      const r = await office.salesCsv();
      const fallback = [
        "date,client,item,amount,currency,status,salesperson,document_id",
        ...entries.map((e) => [dayKey(e.date), e.client, e.item, e.amount,
          e.currency, e.status, e.salesperson, e.document_id ?? ""]
          .map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")),
      ].join("\n");
      downloadText(r.filename || "sales.csv", r.csv || fallback, "text/csv");
      setNotice("Sales CSV downloaded.");
    } catch (e) {
      setNotice(errText(e, "Could not export the CSV."));
    } finally { setBusy(""); }
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Sales Reports"
        sub="Record sales and see how the month is going."
        action={
          <div className="flex gap-2">
            <button className="btn-ghost" disabled={busy === "csv"}
              onClick={() => void exportCsv()}>
              {busy === "csv" ? "Preparing…" : "Download CSV"}
            </button>
            <button className="btn-primary" disabled={readOnly}
              onClick={() => { setShowForm((s) => !s); setEditingId(null); setForm(EMPTY); }}>
              {showForm ? "Close" : "Record a sale"}
            </button>
          </div>
        }
      />
      <Notice text={notice} />

      <label className="block w-48">
        <span className="label">Month</span>
        <input className="input" type="month" value={month}
          onChange={(e) => setMonth(e.target.value)} />
      </label>

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">{editingId ? "Edit sale" : "Record a sale"}</h2>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="Date">
              <input className="input" type="date" value={form.date} disabled={readOnly}
                onChange={(e) => setForm({ ...form, date: e.target.value })} />
            </Field>
            <Field label="Client">
              <input className="input" value={form.client} disabled={readOnly}
                onChange={(e) => setForm({ ...form, client: e.target.value })} />
            </Field>
            <Field label="What was sold">
              <input className="input" value={form.item} disabled={readOnly}
                placeholder="Product or service"
                onChange={(e) => setForm({ ...form, item: e.target.value })} />
            </Field>
            <Field label="Amount">
              <input className="input" type="number" step="any" value={form.amount}
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, amount: e.target.value })} />
            </Field>
            <Field label="Currency">
              <input className="input" value={form.currency} disabled={readOnly}
                placeholder="e.g. QAR, USD"
                onChange={(e) => setForm({ ...form, currency: e.target.value })} />
            </Field>
            <Field label="Status">
              <select className="input" value={form.status} disabled={readOnly}
                onChange={(e) => setForm({ ...form, status: e.target.value })}>
                {STATUSES.map((s) => <option key={s}>{s}</option>)}
              </select>
            </Field>
            <Field label="Salesperson">
              <input className="input" value={form.salesperson} disabled={readOnly}
                onChange={(e) => setForm({ ...form, salesperson: e.target.value })} />
            </Field>
            <Field label="Linked document ID (optional)">
              <input className="input" value={form.document_id} disabled={readOnly}
                placeholder="Invoice or quotation file ID"
                onChange={(e) => setForm({ ...form, document_id: e.target.value })} />
            </Field>
          </div>
          <Field label="Notes (optional)">
            <input className="input" value={form.notes} disabled={readOnly}
              onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </Field>
          <div className="flex gap-2">
            <button className="btn-primary" disabled={readOnly || busy === "save"}
              onClick={() => void save()}>
              {busy === "save" ? "Saving…" : editingId ? "Save sale" : "Record sale"}
            </button>
            <button className="btn-ghost" onClick={() => {
              setShowForm(false); setEditingId(null); setForm(EMPTY);
            }}>Cancel</button>
          </div>
        </section>
      )}

      <State loading={loading} error={error} empty={!entries.length}
        emptyText="No sales recorded yet. Record your first sale above."
        onRetry={() => void refresh()} />

      {!loading && !error && entries.length > 0 && (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <section className="card">
              <p className="label">Total {month ? `in ${month}` : ""}</p>
              <p className="text-2xl font-bold">{fmtMoney(total, currency)}</p>
              <p className="text-sm" style={{ color: "var(--muted)" }}>
                {monthEntries.length} sale{monthEntries.length === 1 ? "" : "s"}
              </p>
            </section>
            <section className="card">
              <p className="label">By status</p>
              {byStatus.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>Nothing this month.</p>
                : byStatus.map((r) => (
                  <p key={r.label} className="flex justify-between text-sm">
                    <span>{r.label} ({r.count})</span>
                    <strong>{fmtMoney(r.total, currency)}</strong>
                  </p>
                ))}
            </section>
            <section className="card">
              <p className="label">By salesperson</p>
              {byPerson.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>Nothing this month.</p>
                : byPerson.map((r) => (
                  <p key={r.label} className="flex justify-between text-sm">
                    <span>{r.label} ({r.count})</span>
                    <strong>{fmtMoney(r.total, currency)}</strong>
                  </p>
                ))}
            </section>
          </div>

          <section className="card">
            <h2 className="section-title">Sales by month</h2>
            {byMonth.length === 0
              ? <p className="text-sm" style={{ color: "var(--muted)" }}>No monthly data yet.</p>
              : (
                <div className="flex items-end gap-3 overflow-x-auto pt-2"
                  role="img" aria-label="Bar chart of sales totals by month">
                  {byMonth.map((m) => (
                    <div key={m.label} className="flex min-w-14 flex-col items-center gap-1">
                      <span className="text-xs font-semibold">{fmtMoney(m.total, currency)}</span>
                      <div className="w-10 rounded-t"
                        style={{
                          height: `${Math.max(4, Math.round((m.total / maxMonth) * 120))}px`,
                          background: "var(--accent)",
                        }} />
                      <span className="text-xs" style={{ color: "var(--muted)" }}>{m.label}</span>
                    </div>
                  ))}
                </div>
              )}
          </section>

          <section className="space-y-2">
            <h2 className="section-title">
              Sales {month ? `in ${month}` : ""} ({monthEntries.length})
            </h2>
            {monthEntries.length === 0 && (
              <p className="card text-sm" style={{ color: "var(--muted)" }}>
                No sales in this month. Pick another month above.
              </p>
            )}
            {monthEntries.map((e) => (
              <article key={e.id} className="card flex flex-wrap items-center gap-3 !py-3">
                <div className="min-w-48 flex-1">
                  <p className="font-semibold">{e.client || e.item || "Sale"}</p>
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    {fmtDate(e.date)}
                    {e.item && e.client ? ` · ${e.item}` : ""}
                    {e.salesperson ? ` · ${e.salesperson}` : ""}
                    {e.document_id ? ` · Document ${e.document_id}` : ""}
                  </p>
                </div>
                <span className="pill">{e.status}</span>
                <strong>{fmtMoney(e.amount, e.currency || currency)}</strong>
                <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                  onClick={() => startEdit(e)}>Edit</button>
                <button className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                  disabled={readOnly || busy === e.id}
                  onClick={() => void act(e.id, () => office.deleteSale(e.id), "Sale deleted.")}>
                  Delete
                </button>
              </article>
            ))}
          </section>
        </>
      )}
    </div>
  );
}
