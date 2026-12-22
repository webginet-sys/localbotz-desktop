import { useCallback, useEffect, useState } from "react";
import {
  billing, formatMoney, INVOICE_STATUSES,
  type CatalogItem, type Company, type Invoice,
} from "../../lib/billing";
import BillingEditor, { StatusPill } from "./BillingEditor";
import { Notice, OfficeHeader, State, errText, fmtDate, isOverdue } from "./shared";

/** Invoices — bills for clients, with payments and balance due.
 * Webginet Team original. */

export default function Invoices({ readOnly }: { readOnly: boolean }) {
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [company, setCompany] = useState<Company | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState("");
  /** undefined = list view, null = new invoice, Invoice = editing. */
  const [editing, setEditing] = useState<Invoice | null | undefined>(undefined);

  const refreshList = useCallback(async (st: string, q: string) => {
    setLoading(true);
    try {
      setInvoices(await billing.listInvoices(st, q));
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load invoices."));
    } finally {
      setLoading(false);
    }
  }, []);

  const refreshSide = useCallback(async () => {
    const [comp, cat] = await Promise.allSettled([
      billing.getCompany(), billing.listCatalog(),
    ]);
    if (comp.status === "fulfilled") setCompany(comp.value);
    if (cat.status === "fulfilled") setCatalog(cat.value);
  }, []);

  useEffect(() => { void refreshSide(); }, [refreshSide]);

  useEffect(() => {
    const t = window.setTimeout(() => void refreshList(status, query.trim()), 300);
    return () => window.clearTimeout(t);
  }, [status, query, refreshList]);

  const refreshAll = useCallback(async () => {
    await Promise.all([refreshList(status, query.trim()), refreshSide()]);
  }, [refreshList, refreshSide, status, query]);

  const currency = company?.currency || "";

  if (editing !== undefined) {
    return (
      <div className="space-y-4">
        <OfficeHeader title="Invoices"
          sub="Bills for your clients. Record payments and watch the balance due." />
        <Notice text={notice} />
        <BillingEditor
          key={editing?.id ?? "new"}
          kind="invoice"
          doc={editing}
          company={company}
          catalog={catalog}
          readOnly={readOnly}
          onCancel={() => { setEditing(undefined); void refreshAll(); }}
          onSave={async (payload) => {
            if (editing?.id) {
              const saved = await billing.updateInvoice(editing.id, payload);
              if (saved.id) setEditing(saved);
            } else {
              const created = await billing.createInvoice(payload);
              setEditing(created.id ? created : null);
              setNotice("Invoice created. You can now print it and record payments.");
            }
            await refreshAll();
          }}
          onDelete={editing?.id ? async () => {
            await billing.deleteInvoice(editing.id);
            setEditing(undefined);
            setNotice("Invoice deleted.");
            await refreshAll();
          } : undefined}
          onCatalogChanged={() => void refreshSide()}
          onChanged={() => void refreshList(status, query.trim())}
        />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Invoices"
        sub="Bills for your clients. Record payments and watch the balance due."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => { setNotice(""); setEditing(null); }}>
            New invoice
          </button>
        }
      />
      <Notice text={notice} />

      <div className="flex flex-wrap gap-3">
        <div className="min-w-56 flex-1">
          <span className="label">Search</span>
          <input className="input" value={query}
            placeholder="Number, client or project…"
            onChange={(e) => setQuery(e.target.value)} />
        </div>
        <div className="w-52">
          <span className="label">Status</span>
          <select className="input" value={status}
            onChange={(e) => setStatus(e.target.value)}>
            <option value="">All statuses</option>
            {INVOICE_STATUSES.map((s) => (
              <option key={s.value} value={s.value}>{s.label}</option>
            ))}
          </select>
        </div>
      </div>

      <State loading={loading} error={error} empty={!invoices.length}
        emptyText={status || query
          ? "No invoices match your search. Try a different word or status."
          : "No invoices yet. Create one here, or convert an accepted quotation."}
        onRetry={() => void refreshAll()} />

      {invoices.length > 0 && (
        <section className="card overflow-x-auto !p-0">
          <table className="w-full text-sm" style={{ minWidth: 840 }}>
            <thead>
              <tr className="text-left" style={{ color: "var(--muted)" }}>
                <th className="px-4 py-3 font-medium">Number</th>
                <th className="px-4 py-3 font-medium">Client</th>
                <th className="px-4 py-3 font-medium">Project</th>
                <th className="px-4 py-3 text-right font-medium">Total</th>
                <th className="px-4 py-3 text-right font-medium">Balance due</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Due date</th>
                <th className="px-4 py-3 font-medium"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {invoices.map((inv) => {
                const settled = ["paid", "cancelled"].includes(inv.status) || inv.balance <= 0;
                const overdue = isOverdue(inv.due_date, settled);
                return (
                  <tr key={inv.id} className="border-t" style={{ borderColor: "var(--border)" }}>
                    <td className="px-4 py-3 font-semibold">{inv.number || "—"}</td>
                    <td className="px-4 py-3">
                      {inv.client_company || inv.client_name || "—"}
                      {inv.client_company && inv.client_name && (
                        <span className="block text-xs" style={{ color: "var(--muted)" }}>
                          {inv.client_name}
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3">{inv.project || inv.title || "—"}</td>
                    <td className="px-4 py-3 text-right">
                      {formatMoney(inv.total, inv.currency || currency)}
                    </td>
                    <td className="px-4 py-3 text-right font-semibold">
                      {formatMoney(Math.max(0, inv.balance), inv.currency || currency)}
                    </td>
                    <td className="px-4 py-3">
                      <StatusPill kind="invoice"
                        status={overdue && inv.status !== "overdue" ? "overdue" : inv.status} />
                    </td>
                    <td className="px-4 py-3">
                      {fmtDate(inv.due_date)}
                      {overdue && (
                        <span className="block text-xs" style={{ color: "var(--muted)" }}>
                          Overdue
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap justify-end gap-1">
                        <button className="btn-ghost !px-2 !py-1 text-xs"
                          onClick={() => { setNotice(""); setEditing(inv); }}>
                          Open
                        </button>
                        <button className="btn-ghost !px-2 !py-1 text-xs hover:text-red-600"
                          disabled={readOnly || !!busy}
                          onClick={() => {
                            if (window.confirm(
                              `Delete invoice ${inv.number || ""}? This cannot be undone.`)) {
                              setBusy(`del-${inv.id}`); setNotice("");
                              void (async () => {
                                try {
                                  await billing.deleteInvoice(inv.id);
                                  setNotice("Invoice deleted.");
                                  await refreshAll();
                                } catch (e) {
                                  setNotice(errText(e, "Could not delete the invoice."));
                                } finally { setBusy(""); }
                              })();
                            }
                          }}>
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
