import { useCallback, useEffect, useState } from "react";
import { billing, COMMON_CURRENCIES, type Company } from "../../lib/billing";
import { Field, Notice, OfficeHeader, State, errText } from "./shared";

/** Company profile — your details, logo, bank and defaults used on
 * every quotation and invoice. Webginet Team original. */

type Form = Omit<Company,
  "default_tax_rate" | "default_discount_percent"
  | "quotation_validity_days" | "invoice_due_days"> & {
  default_tax_rate: string;
  default_discount_percent: string;
  quotation_validity_days: string;
  invoice_due_days: string;
};

function toForm(c: Company): Form {
  return {
    ...c,
    default_tax_rate: String(c.default_tax_rate),
    default_discount_percent: String(c.default_discount_percent),
    quotation_validity_days: String(c.quotation_validity_days),
    invoice_due_days: String(c.invoice_due_days),
  };
}

const p = (s: string, fallback = 0) => {
  const n = Number(s);
  return Number.isFinite(n) ? n : fallback;
};

export default function CompanyProfile({ readOnly }: { readOnly: boolean }) {
  const [form, setForm] = useState<Form | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [pendingLogo, setPendingLogo] = useState<{
    filename: string; contentBase64: string; preview: string;
  } | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setForm(toForm(await billing.getCompany()));
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load the company profile."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const set = (patch: Partial<Form>) =>
    setForm((f) => (f ? { ...f, ...patch } : f));

  async function save() {
    if (!form) return;
    if (!form.name.trim()) { setNotice("Add your company name first."); return; }
    setBusy("save"); setNotice("");
    try {
      const saved = await billing.saveCompany({
        name: form.name.trim(),
        legal_name: form.legal_name.trim(),
        email: form.email.trim(),
        phone: form.phone.trim(),
        website: form.website.trim(),
        address: form.address.trim(),
        city: form.city.trim(),
        country: form.country.trim(),
        tax_id: form.tax_id.trim(),
        registration_no: form.registration_no.trim(),
        currency: form.currency.trim().toUpperCase(),
        bank_name: form.bank_name.trim(),
        bank_account_name: form.bank_account_name.trim(),
        bank_account_number: form.bank_account_number.trim(),
        bank_iban: form.bank_iban.trim(),
        bank_swift: form.bank_swift.trim(),
        bank_branch: form.bank_branch.trim(),
        default_tax_rate: p(form.default_tax_rate),
        default_discount_percent: p(form.default_discount_percent),
        default_terms: form.default_terms,
        default_notes: form.default_notes,
        quotation_prefix: form.quotation_prefix.trim(),
        invoice_prefix: form.invoice_prefix.trim(),
        quotation_validity_days: p(form.quotation_validity_days, 30),
        invoice_due_days: p(form.invoice_due_days, 30),
      });
      // Keep what the user typed if the sidecar echoes a partial record.
      if (saved.name) setForm(toForm({ ...saved, logo_url: saved.logo_url || form.logo_url }));
      setNotice("Company profile saved. New quotations and invoices will use these details.");
    } catch (e) {
      setNotice(errText(e, "Could not save the company profile."));
    } finally { setBusy(""); }
  }

  function pickLogo(file: File | undefined) {
    if (!file) return;
    if (!file.type.startsWith("image/")) {
      setNotice("Please choose an image file for the logo (PNG or JPG).");
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      setNotice("That logo is larger than 2 MB. Please choose a smaller image.");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || "");
      const base64 = dataUrl.split(",")[1] || "";
      if (!base64) { setNotice("Could not read that logo file."); return; }
      setPendingLogo({ filename: file.name, contentBase64: base64, preview: dataUrl });
      setNotice("Logo ready — press “Upload logo” to use it on your documents.");
    };
    reader.onerror = () => setNotice("Could not read that logo file.");
    reader.readAsDataURL(file);
  }

  async function uploadLogo() {
    if (!pendingLogo) return;
    setBusy("logo"); setNotice("");
    try {
      const company = await billing.uploadLogo(
        pendingLogo.filename, pendingLogo.contentBase64);
      setForm((f) => (f ? {
        ...f,
        logo_url: company.logo_url || pendingLogo.preview,
        logo_filename: company.logo_filename || pendingLogo.filename,
      } : f));
      setPendingLogo(null);
      setNotice("Logo uploaded. It will appear on your quotations and invoices.");
    } catch (e) {
      setNotice(errText(e, "Could not upload the logo."));
    } finally { setBusy(""); }
  }

  const logoPreview = pendingLogo?.preview || form?.logo_url || "";

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Company profile"
        sub="Your company details, logo, bank account and defaults for quotations and invoices."
        action={form && (
          <button className="btn-primary" disabled={readOnly || busy === "save"}
            onClick={() => void save()}>
            {busy === "save" ? "Saving…" : "Save profile"}
          </button>
        )}
      />
      <Notice text={notice} />
      <State loading={loading} error={error} empty={!form && !loading && !error}
        emptyText="No company profile yet."
        onRetry={() => void refresh()} />

      {form && (
        <>
          {readOnly && (
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              Read-only mode: you can view these details, but not change them.
            </p>
          )}

          <section className="card space-y-3">
            <h2 className="section-title">Logo</h2>
            <div className="flex flex-wrap items-center gap-4">
              {logoPreview ? (
                <img src={logoPreview} alt="Company logo preview"
                  className="max-h-24 max-w-56 rounded-lg border object-contain p-2"
                  style={{ borderColor: "var(--border)", background: "var(--surface)" }} />
              ) : (
                <p className="text-sm" style={{ color: "var(--muted)" }}>
                  No logo yet. Add one and it will appear at the top of
                  your quotations and invoices.
                </p>
              )}
              <div className="space-y-2">
                <input type="file" accept="image/*" disabled={readOnly}
                  aria-label="Choose a logo image"
                  onChange={(e) => pickLogo(e.target.files?.[0])} />
                {pendingLogo && (
                  <div className="flex gap-2">
                    <button className="btn-primary !py-1.5 text-sm"
                      disabled={readOnly || busy === "logo"}
                      onClick={() => void uploadLogo()}>
                      {busy === "logo" ? "Uploading…" : "Upload logo"}
                    </button>
                    <button className="btn-ghost !py-1.5 text-sm"
                      onClick={() => setPendingLogo(null)}>
                      Cancel
                    </button>
                  </div>
                )}
                {(pendingLogo?.filename || form.logo_filename) && (
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    {pendingLogo?.filename || form.logo_filename}
                  </p>
                )}
              </div>
            </div>
          </section>

          <section className="card space-y-3">
            <h2 className="section-title">Company details</h2>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Company name">
                <input className="input" value={form.name} disabled={readOnly}
                  placeholder="e.g. Webginet Enterprise Private Limited"
                  onChange={(e) => set({ name: e.target.value })} />
              </Field>
              <Field label="Legal / registered name (optional)">
                <input className="input" value={form.legal_name} disabled={readOnly}
                  onChange={(e) => set({ legal_name: e.target.value })} />
              </Field>
              <Field label="Email">
                <input className="input" type="email" value={form.email} disabled={readOnly}
                  onChange={(e) => set({ email: e.target.value })} />
              </Field>
              <Field label="Phone">
                <input className="input" value={form.phone} disabled={readOnly}
                  onChange={(e) => set({ phone: e.target.value })} />
              </Field>
              <Field label="Website">
                <input className="input" value={form.website} disabled={readOnly}
                  placeholder="e.g. www.webginet.com"
                  onChange={(e) => set({ website: e.target.value })} />
              </Field>
              <Field label="Default currency">
                <input className="input" value={form.currency} disabled={readOnly}
                  placeholder="e.g. QAR" list="company-currencies" maxLength={3}
                  onChange={(e) => set({ currency: e.target.value.toUpperCase() })} />
                <datalist id="company-currencies">
                  {COMMON_CURRENCIES.map((c) => <option key={c} value={c} />)}
                </datalist>
              </Field>
            </div>
            <Field label="Address">
              <textarea className="input" rows={2} value={form.address} disabled={readOnly}
                onChange={(e) => set({ address: e.target.value })} />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="City">
                <input className="input" value={form.city} disabled={readOnly}
                  onChange={(e) => set({ city: e.target.value })} />
              </Field>
              <Field label="Country">
                <input className="input" value={form.country} disabled={readOnly}
                  onChange={(e) => set({ country: e.target.value })} />
              </Field>
              <Field label="Tax / VAT number">
                <input className="input" value={form.tax_id} disabled={readOnly}
                  onChange={(e) => set({ tax_id: e.target.value })} />
              </Field>
              <Field label="Registration / CR number">
                <input className="input" value={form.registration_no} disabled={readOnly}
                  onChange={(e) => set({ registration_no: e.target.value })} />
              </Field>
            </div>
          </section>

          <section className="card space-y-3">
            <h2 className="section-title">Bank details for payment</h2>
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              Shown on invoices so clients know where to pay.
            </p>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <Field label="Bank name">
                <input className="input" value={form.bank_name} disabled={readOnly}
                  onChange={(e) => set({ bank_name: e.target.value })} />
              </Field>
              <Field label="Account name">
                <input className="input" value={form.bank_account_name} disabled={readOnly}
                  onChange={(e) => set({ bank_account_name: e.target.value })} />
              </Field>
              <Field label="Account number">
                <input className="input" value={form.bank_account_number} disabled={readOnly}
                  onChange={(e) => set({ bank_account_number: e.target.value })} />
              </Field>
              <Field label="IBAN">
                <input className="input" value={form.bank_iban} disabled={readOnly}
                  onChange={(e) => set({ bank_iban: e.target.value })} />
              </Field>
              <Field label="SWIFT / BIC">
                <input className="input" value={form.bank_swift} disabled={readOnly}
                  onChange={(e) => set({ bank_swift: e.target.value })} />
              </Field>
              <Field label="Branch">
                <input className="input" value={form.bank_branch} disabled={readOnly}
                  onChange={(e) => set({ bank_branch: e.target.value })} />
              </Field>
            </div>
          </section>

          <section className="card space-y-3">
            <h2 className="section-title">Defaults for new documents</h2>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label="Default tax %">
                <input className="input" type="number" min="0" step="any"
                  value={form.default_tax_rate} disabled={readOnly}
                  onChange={(e) => set({ default_tax_rate: e.target.value })} />
              </Field>
              <Field label="Default discount %">
                <input className="input" type="number" min="0" max="100" step="any"
                  value={form.default_discount_percent} disabled={readOnly}
                  onChange={(e) => set({ default_discount_percent: e.target.value })} />
              </Field>
              <Field label="Quotation valid for (days)">
                <input className="input" type="number" min="1" step="1"
                  value={form.quotation_validity_days} disabled={readOnly}
                  onChange={(e) => set({ quotation_validity_days: e.target.value })} />
              </Field>
              <Field label="Invoice due in (days)">
                <input className="input" type="number" min="1" step="1"
                  value={form.invoice_due_days} disabled={readOnly}
                  onChange={(e) => set({ invoice_due_days: e.target.value })} />
              </Field>
              <Field label="Quotation number prefix">
                <input className="input" value={form.quotation_prefix} disabled={readOnly}
                  placeholder="e.g. QT-"
                  onChange={(e) => set({ quotation_prefix: e.target.value })} />
              </Field>
              <Field label="Invoice number prefix">
                <input className="input" value={form.invoice_prefix} disabled={readOnly}
                  placeholder="e.g. INV-"
                  onChange={(e) => set({ invoice_prefix: e.target.value })} />
              </Field>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Default terms & conditions">
                <textarea className="input" rows={4} value={form.default_terms}
                  disabled={readOnly}
                  placeholder="Payment terms, delivery, warranty…"
                  onChange={(e) => set({ default_terms: e.target.value })} />
              </Field>
              <Field label="Default notes">
                <textarea className="input" rows={4} value={form.default_notes}
                  disabled={readOnly}
                  placeholder="Notes added to every new document"
                  onChange={(e) => set({ default_notes: e.target.value })} />
              </Field>
            </div>
            <button className="btn-primary" disabled={readOnly || busy === "save"}
              onClick={() => void save()}>
              {busy === "save" ? "Saving…" : "Save profile"}
            </button>
          </section>
        </>
      )}
    </div>
  );
}
