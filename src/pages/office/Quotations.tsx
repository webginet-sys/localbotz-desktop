import { useCallback, useEffect, useState } from "react";
import {
  billing, formatMoney, QUOTE_STATUSES,
  type BillingDashboard, type CatalogItem, type Company, type Quote,
} from "../../lib/billing";
import BillingEditor, { StatusPill } from "./BillingEditor";
import { Notice, OfficeHeader, State, errText, fmtDate, isOverdue } from "./shared";

/** Quotations — price offers for clients, with a billing summary on
 * top. Convert an accepted quotation into an invoice in one click.
 * Webginet Team original. */

export default function Quotations({ readOnly }: { readOnly: boolean }) {
  const [quotes, setQuotes] = useState<Quote[]>([]);
  const [dashboard, setDashboard] = useState<BillingDashboard | null>(null);
  const [company, setCompany] = useState<Company | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState("");
  /** undefined = list view, null = new quotation, Quote = editing. */
  const [editing, setEditing] = useState<Quote | null | undefined>(undefined);

  const refreshList = useCallback(async (st: string, q: string) => {
    setLoading(true);
    try {
      setQuotes(await billing.listQuotations(st, q));
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load quotations."));
    } finally {
      setLoading(false);
    }
  }, []);

  const refreshSide = useCallback(async () => {
    const [dash, comp, cat] = await Promise.allSettled([
      billing.dashboard(), billing.getCompany(), billing.listCatalog(),
    ]);
    if (dash.status === "fulfilled") setDashboard(dash.value);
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

  async function run(key: string, fn: () => Promise<void>, ok: string) {
    setBusy(key); setNotice("");
    try {
      await fn();
      if (ok) setNotice(ok);
      await refreshAll();
    } catch (e) {
      setNotice(errText(e, "Something went wrong. Please try again."));
    } finally { setBusy(""); }
  }

  const currency = dashboard?.currency || company?.currency || "";
  const cards = dashboard ? [
    {
      label: "Quotations sent",
      value: formatMoney(dashboard.quotes_sent_value, currency),
      sub: `${dashboard.quotes_sent_count} sent`,
    },
    {
      label: "Accepted value",
      value: formatMoney(dashboard.quotes_accepted_value, currency),
      sub: `${dashboard.quotes_accepted_count} accepted`,
    },
    {
      label: "Unpaid invoices",
      value: formatMoney(dashboard.unpaid_value, currency),
      sub: `${dashboard.unpaid_count} waiting for payment`,
    },
    {
      label: "Overdue",
      value: formatMoney(dashboard.overdue_value, currency),
      sub: `${dashboard.overdue_count} overdue`,
    },
  ] : [];

  if (editing !== undefined) {
    return (
      <div className="space-y-4">
        <OfficeHeader title="Quotations"
          sub="Price offers for your clients. Print, download or convert to an invoice." />
        <Notice text={notice} />
        <BillingEditor
          key={editing?.id ?? "new"}
          kind="quotation"
          doc={editing}
          company={company}
          catalog={catalog}
          readOnly={readOnly}
          onCancel={() => { setEditing(undefined); void refreshAll(); }}
          onSave={async (payload) => {
            if (editing?.id) {
              const saved = await billing.updateQuotation(editing.id, payload);
              setEditing(saved.id ? saved : editing);
            } else {
              const created = await billing.createQuotation(payload);
              setEditing(created.id ? created : null);
              setNotice("Quotation created. You can now print it or convert it to an invoice.");
            }
            await refreshAll();
          }}
          onDuplicate={editing?.id ? async () => {
            const copy = await billing.duplicateQuotation(editing.id);
            if (copy.id) setEditing(copy);
            setNotice("Quotation duplicated — you are now editing the copy.");
            await refreshAll();
          } : undefined}
          onConvert={editing?.id ? async () => {
            const inv = await billing.convertQuotation(editing.id);
            setEditing(undefined);
            setNotice(inv.number
              ? `Invoice ${inv.number} created from this quotation. Open Invoices to see it.`
              : "Invoice created from this quotation. Open Invoices to see it.");
            await refreshAll();
          } : undefined}
          onDelete={editing?.id ? async () => {
            await billing.deleteQuotation(editing.id);
            setEditing(undefined);
            setNotice("Quotation deleted.");
            await refreshAll();
          } : undefined}
          onUseTemplate={async (templateId) => {
            const created = await billing.fromTemplate(templateId);
            setEditing(created.id ? created : null);
            setNotice("Quotation created from the template. Check the details, then save.");
            await refreshAll();
          }}
          onCatalogChanged={() => void refreshSide()}
        />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Quotations"
        sub="Price offers for your clients. Print, download or convert to an invoice."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => { setNotice(""); setEditing(null); }}>
            New quotation
          </button>
        }
      />
      <Notice text={notice} />

      {cards.length > 0 && (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {cards.map((c) => (
            <section key={c.label} className="card">
              <p className="text-xs font-semibold uppercase tracking-wide"
                style={{ color: "var(--muted)" }}>{c.label}</p>
              <p className="mt-1 text-xl font-bold">{c.value}</p>
              <p className="text-sm" style={{ color: "var(--muted)" }}>{c.sub}</p>
            </section>
          ))}
        </div>
      )}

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
            {QUOTE_STATUSES.map((s) => (
              <option key={s.value} value={s.value}>{s.label}</option>
            ))}
          </select>
        </div>
      </div>

      <State loading={loading} error={error} empty={!quotes.length}
        emptyText={status || query
          ? "No quotations match your search. Try a different word or status."
          : "No quotations yet. Create your first quotation above."}
        onRetry={() => void refreshAll()} />

      {quotes.length > 0 && (
        <section className="card overflow-x-auto !p-0">
          <table className="w-full text-sm" style={{ minWidth: 780 }}>
            <thead>
              <tr className="text-left" style={{ color: "var(--muted)" }}>
                <th className="px-4 py-3 font-medium">Number</th>
                <th className="px-4 py-3 font-medium">Client</th>
                <th className="px-4 py-3 font-medium">Project</th>
                <th className="px-4 py-3 text-right font-medium">Total</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 font-medium">Valid until</th>
                <th className="px-4 py-3 font-medium"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {quotes.map((q) => (
                <tr key={q.id} className="border-t" style={{ borderColor: "var(--border)" }}>
                  <td className="px-4 py-3 font-semibold">{q.number || "—"}</td>
                  <td className="px-4 py-3">
                    {q.client_company || q.client_name || "—"}
                    {q.client_company && q.client_name && (
                      <span className="block text-xs" style={{ color: "var(--muted)" }}>
                        {q.client_name}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3">{q.project || q.title || "—"}</td>
                  <td className="px-4 py-3 text-right font-semibold">
                    {formatMoney(q.total, q.currency || currency)}
                  </td>
                  <td className="px-4 py-3"><StatusPill kind="quotation" status={q.status} /></td>
                  <td className="px-4 py-3">
                    {fmtDate(q.valid_until)}
                    {isOverdue(q.valid_until, ["accepted", "converted"].includes(q.status)) && (
                      <span className="block text-xs" style={{ color: "var(--muted)" }}>
                        Past validity
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex flex-wrap justify-end gap-1">
                      <button className="btn-ghost !px-2 !py-1 text-xs"
                        onClick={() => { setNotice(""); setEditing(q); }}>
                        Open
                      </button>
                      <button className="btn-ghost !px-2 !py-1 text-xs"
                        disabled={readOnly || !!busy}
                        onClick={() => void run(`dup-${q.id}`, async () => {
                          await billing.duplicateQuotation(q.id);
                        }, "Quotation duplicated.")}>
                        Duplicate
                      </button>
                      <button className="btn-ghost !px-2 !py-1 text-xs"
                        disabled={readOnly || !!busy}
                        onClick={() => void run(`conv-${q.id}`, async () => {
                          const inv = await billing.convertQuotation(q.id);
                          setNotice(inv.number
                            ? `Invoice ${inv.number} created. Open Invoices to see it.`
                            : "Invoice created. Open Invoices to see it.");
                        }, "")}>
                        To invoice
                      </button>
                      <button className="btn-ghost !px-2 !py-1 text-xs hover:text-red-600"
                        disabled={readOnly || !!busy}
                        onClick={() => {
                          if (window.confirm(
                            `Delete quotation ${q.number || ""}? This cannot be undone.`)) {
                            void run(`del-${q.id}`,
                              () => billing.deleteQuotation(q.id).then(() => undefined),
                              "Quotation deleted.");
                          }
                        }}>
                        Delete
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
