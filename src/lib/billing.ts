/**
 * Client for Quotations & Invoices (sidecar routes under
 * /office/billing/*). Webginet Team original.
 *
 * Like lib/office.ts, responses are normalised here so the pages can
 * rely on one shape even if the sidecar wraps lists
 * ({ quotations: [...] }) or returns a bare array, and field aliases
 * (qty/quantity, price/unit_price, client/client_name …) are accepted.
 *
 * Totals rule (shared by the editor's live preview): each line total
 * is qty × unit price less its own discount %. The subtotal is the
 * sum of line totals; the document discount % comes off the subtotal;
 * tax % is charged on the discounted amount.
 */
import { request } from "./sidecar";

// -- types -------------------------------------------------------------

export interface Company {
  id: string;
  name: string;
  legal_name: string;
  email: string;
  phone: string;
  website: string;
  address: string;
  city: string;
  country: string;
  tax_id: string;
  registration_no: string;
  currency: string;
  /** Data URL or URL returned by the sidecar, "" when no logo. */
  logo_url: string;
  logo_filename: string;
  bank_name: string;
  bank_account_name: string;
  bank_account_number: string;
  bank_iban: string;
  bank_swift: string;
  bank_branch: string;
  default_tax_rate: number;
  default_discount_percent: number;
  default_terms: string;
  default_notes: string;
  quotation_prefix: string;
  invoice_prefix: string;
  quotation_validity_days: number;
  invoice_due_days: number;
}

export interface LineItem {
  id: string;
  description: string;
  detail: string;
  quantity: number;
  unit: string;
  unit_price: number;
  discount_percent: number;
  /** qty × price less line discount, as reported/computed. */
  amount: number;
}

export interface Payment {
  id: string;
  date: string | null;
  amount: number;
  method: string;
  note: string;
}

export type QuoteStatus =
  | "draft" | "sent" | "accepted" | "rejected" | "expired" | "converted" | string;
export type InvoiceStatus =
  | "draft" | "sent" | "unpaid" | "partially_paid" | "paid" | "overdue"
  | "cancelled" | string;

interface BillingDocument {
  id: string;
  number: string;
  status: string;
  title: string;
  client_name: string;
  client_company: string;
  client_email: string;
  client_phone: string;
  client_address: string;
  project: string;
  currency: string;
  issue_date: string | null;
  items: LineItem[];
  discount_percent: number;
  tax_rate: number;
  subtotal: number;
  discount_amount: number;
  tax_amount: number;
  total: number;
  terms: string;
  notes: string;
  goal_id: string;
  sales_id: string;
  document_id: string;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface Quote extends BillingDocument {
  status: QuoteStatus;
  valid_until: string | null;
  /** Invoice created from this quotation, when converted. */
  invoice_id: string;
}

export interface Invoice extends BillingDocument {
  status: InvoiceStatus;
  due_date: string | null;
  /** Quotation this invoice came from, when converted. */
  quotation_id: string;
  payments: Payment[];
  amount_paid: number;
  balance: number;
}

export interface CatalogItem {
  id: string;
  name: string;
  description: string;
  category: string;
  sku: string;
  unit: string;
  unit_price: number;
  currency: string;
}

export interface QuoteTemplate {
  id: string;
  name: string;
  description: string;
  category: string;
}

export interface BillingDashboard {
  currency: string;
  quotes_sent_count: number;
  quotes_sent_value: number;
  quotes_accepted_count: number;
  quotes_accepted_value: number;
  quotes_draft_count: number;
  unpaid_count: number;
  unpaid_value: number;
  overdue_count: number;
  overdue_value: number;
  paid_value: number;
}

export interface ExportResult {
  filename: string;
  /** Text for html/csv; base64 for pdf. */
  content: string;
  content_type: string;
  /** Set when the sidecar could not produce the file (e.g. no PDF). */
  error: string;
}

export const QUOTE_STATUSES: { value: string; label: string }[] = [
  { value: "draft", label: "Draft" },
  { value: "sent", label: "Sent" },
  { value: "accepted", label: "Accepted" },
  { value: "rejected", label: "Rejected" },
  { value: "expired", label: "Expired" },
  { value: "converted", label: "Converted to invoice" },
];

export const INVOICE_STATUSES: { value: string; label: string }[] = [
  { value: "draft", label: "Draft" },
  { value: "sent", label: "Sent" },
  { value: "unpaid", label: "Unpaid" },
  { value: "partially_paid", label: "Partly paid" },
  { value: "paid", label: "Paid" },
  { value: "overdue", label: "Overdue" },
  { value: "cancelled", label: "Cancelled" },
];

export const PAYMENT_METHODS = [
  "Bank transfer", "Cash", "Cheque", "Card", "Online payment", "Other",
] as const;

export const COMMON_CURRENCIES = [
  "QAR", "USD", "EUR", "GBP", "AED", "SAR", "INR", "PKR", "KWD", "OMR", "BHD",
] as const;

// -- money + totals ------------------------------------------------------

/** Format money in its currency, e.g. "QAR 1,234.50" / "$1,234.50".
 * Unknown or blank codes fall back to "CODE 1,234.50" / plain number. */
export function formatMoney(amount: number, currency = ""): string {
  const code = (currency || "").trim().toUpperCase();
  const n = Number.isFinite(amount) ? amount : 0;
  if (/^[A-Z]{3}$/.test(code)) {
    try {
      return new Intl.NumberFormat(undefined, {
        style: "currency", currency: code,
        minimumFractionDigits: 2, maximumFractionDigits: 2,
      }).format(n);
    } catch {
      /* not a real ISO code — fall through */
    }
    return `${code} ${n.toLocaleString(undefined, {
      minimumFractionDigits: 2, maximumFractionDigits: 2,
    })}`;
  }
  return n.toLocaleString(undefined, {
    minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
}

export function lineTotal(item: {
  quantity: number; unit_price: number; discount_percent: number;
}): number {
  const gross = item.quantity * item.unit_price;
  return round2(gross * (1 - clampPct(item.discount_percent) / 100));
}

export interface Totals {
  subtotal: number;
  discount_amount: number;
  tax_amount: number;
  total: number;
}

export function computeTotals(
  items: { quantity: number; unit_price: number; discount_percent: number }[],
  discountPercent: number,
  taxRate: number,
): Totals {
  const subtotal = round2(items.reduce((s, i) => s + lineTotal(i), 0));
  const discount_amount = round2(subtotal * (clampPct(discountPercent) / 100));
  const taxable = round2(subtotal - discount_amount);
  const tax_amount = round2(taxable * (Math.max(0, taxRate || 0) / 100));
  return { subtotal, discount_amount, tax_amount, total: round2(taxable + tax_amount) };
}

export function round2(n: number): number {
  return Math.round((Number.isFinite(n) ? n : 0) * 100) / 100;
}

function clampPct(n: number): number {
  return Math.max(0, Math.min(100, Number.isFinite(n) ? n : 0));
}

// -- normalisation helpers ----------------------------------------------

type Raw = Record<string, unknown>;

function asRaw(v: unknown): Raw {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Raw) : {};
}
function str(v: unknown, fallback = ""): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return fallback;
}
function num(v: unknown, fallback = 0): number {
  const n = typeof v === "string" ? Number(v.replace(/,/g, "")) : (v as number);
  return typeof n === "number" && Number.isFinite(n) ? n : fallback;
}
function pick(r: Raw, ...keys: string[]): unknown {
  for (const k of keys) if (r[k] !== undefined && r[k] !== null && r[k] !== "") return r[k];
  return undefined;
}
function listOf(data: unknown, ...keys: string[]): Raw[] {
  if (Array.isArray(data)) return data.map(asRaw);
  const r = asRaw(data);
  for (const k of [...keys, "items", "results", "data"]) {
    if (Array.isArray(r[k])) return (r[k] as unknown[]).map(asRaw);
  }
  return [];
}
function oneOf(data: unknown, ...keys: string[]): Raw {
  const r = asRaw(data);
  for (const k of keys) if (r[k] && typeof r[k] === "object") return asRaw(r[k]);
  return r;
}
function statusOf(v: unknown, fallback: string): string {
  return str(v, fallback).toLowerCase().replace(/[\s-]+/g, "_") || fallback;
}

function toCompany(r: Raw): Company {
  const bank = asRaw(r.bank ?? {});
  const defaults = asRaw(r.defaults ?? {});
  const g = (...keys: string[]) => pick(r, ...keys);
  const logoB64 = str(g("logo_base64", "logo_data"));
  return {
    id: str(g("id")),
    name: str(g("name", "company_name", "display_name")),
    legal_name: str(g("legal_name", "registered_name")),
    email: str(g("email")),
    phone: str(g("phone", "telephone", "mobile")),
    website: str(g("website", "url")),
    address: str(g("address", "street")),
    city: str(g("city")),
    country: str(g("country")),
    tax_id: str(g("tax_id", "vat_number", "vat_no", "trn")),
    registration_no: str(g("registration_no", "registration_number", "cr_number", "license_no")),
    currency: str(g("currency", "default_currency") ?? defaults.currency).toUpperCase(),
    logo_url: str(g("logo_url", "logo", "logo_data_url"))
      || (logoB64 ? `data:image/png;base64,${logoB64}` : ""),
    logo_filename: str(g("logo_filename", "logo_name")),
    bank_name: str(g("bank_name") ?? bank.name),
    bank_account_name: str(g("bank_account_name", "account_name") ?? bank.account_name),
    bank_account_number: str(g("bank_account_number", "account_number") ?? bank.account_number),
    bank_iban: str(g("bank_iban", "iban") ?? bank.iban),
    bank_swift: str(g("bank_swift", "swift", "swift_code") ?? bank.swift),
    bank_branch: str(g("bank_branch", "branch") ?? bank.branch),
    default_tax_rate: num(g("default_tax_rate", "tax_rate") ?? defaults.tax_rate),
    default_discount_percent: num(
      g("default_discount_percent", "discount_percent") ?? defaults.discount_percent),
    default_terms: str(g("default_terms", "terms") ?? defaults.terms),
    default_notes: str(g("default_notes", "notes") ?? defaults.notes),
    quotation_prefix: str(g("quotation_prefix", "quote_prefix") ?? defaults.quotation_prefix),
    invoice_prefix: str(g("invoice_prefix") ?? defaults.invoice_prefix),
    quotation_validity_days: num(
      g("quotation_validity_days", "validity_days", "quote_validity_days")
        ?? defaults.quotation_validity_days, 30),
    invoice_due_days: num(
      g("invoice_due_days", "due_days", "payment_due_days") ?? defaults.invoice_due_days, 30),
  };
}

function toLineItem(r: Raw, i: number): LineItem {
  const item = {
    id: str(pick(r, "id"), String(i)),
    description: str(pick(r, "description", "name", "title", "item")),
    detail: str(pick(r, "detail", "details", "note", "notes")),
    quantity: num(pick(r, "quantity", "qty"), 1),
    unit: str(pick(r, "unit", "uom"), "pcs"),
    unit_price: num(pick(r, "unit_price", "price", "rate", "amount_each")),
    discount_percent: num(pick(r, "discount_percent", "discount", "discount_pct")),
  };
  const reported = pick(r, "amount", "line_total", "total");
  return { ...item, amount: reported === undefined ? lineTotal(item) : num(reported) };
}

function toPayment(r: Raw, i: number): Payment {
  return {
    id: str(pick(r, "id"), String(i)),
    date: str(pick(r, "date", "paid_at", "created_at")) || null,
    amount: num(pick(r, "amount", "value")),
    method: str(pick(r, "method", "payment_method")),
    note: str(pick(r, "note", "notes", "reference")),
  };
}

function toDocument(r: Raw): BillingDocument {
  const client = asRaw(r.client && typeof r.client === "object" ? r.client : {});
  const items = listOf(r.items ?? r.lines ?? r.line_items ?? [], "items").map(toLineItem);
  const discount_percent = num(pick(r, "discount_percent", "discount_pct"));
  const tax_rate = num(pick(r, "tax_rate", "vat_rate", "tax_percent"));
  const computed = computeTotals(items, discount_percent, tax_rate);
  const has = (...keys: string[]) => pick(r, ...keys) !== undefined;
  return {
    id: str(pick(r, "id")),
    number: str(pick(r, "number", "doc_number", "reference", "ref")),
    status: statusOf(pick(r, "status", "state"), "draft"),
    title: str(pick(r, "title", "subject")),
    client_name: str(pick(r, "client_name", "customer_name", "contact_name")
      ?? (typeof r.client === "string" ? r.client : undefined)
      ?? pick(client, "name", "contact_name")),
    client_company: str(pick(r, "client_company", "company", "customer_company")
      ?? pick(client, "company", "name_company")),
    client_email: str(pick(r, "client_email", "email") ?? client.email),
    client_phone: str(pick(r, "client_phone", "phone") ?? client.phone),
    client_address: str(pick(r, "client_address", "address") ?? client.address),
    project: str(pick(r, "project", "project_name")),
    currency: str(pick(r, "currency")).toUpperCase(),
    issue_date: str(pick(r, "issue_date", "date", "issued_at", "created_at")) || null,
    items,
    discount_percent,
    tax_rate,
    subtotal: has("subtotal") ? num(pick(r, "subtotal")) : computed.subtotal,
    discount_amount: has("discount_amount", "discount_total")
      ? num(pick(r, "discount_amount", "discount_total")) : computed.discount_amount,
    tax_amount: has("tax_amount", "tax_total", "vat_amount")
      ? num(pick(r, "tax_amount", "tax_total", "vat_amount")) : computed.tax_amount,
    total: has("total", "grand_total", "amount")
      ? num(pick(r, "total", "grand_total", "amount")) : computed.total,
    terms: str(pick(r, "terms", "terms_and_conditions")),
    notes: str(pick(r, "notes", "note")),
    goal_id: str(pick(r, "goal_id", "linked_goal_id")),
    sales_id: str(pick(r, "sales_id", "sale_id", "linked_sales_id", "sales_entry_id")),
    document_id: str(pick(r, "document_id", "file_id", "linked_document_id")),
    created_at: (pick(r, "created_at") as string | number) ?? null,
    updated_at: (pick(r, "updated_at") as string | number) ?? null,
  };
}

function toQuote(r: Raw): Quote {
  return {
    ...toDocument(r),
    valid_until: str(pick(r, "valid_until", "validity_date", "expiry_date", "expires_at")) || null,
    invoice_id: str(pick(r, "invoice_id", "converted_invoice_id")),
  };
}

function toInvoice(r: Raw): Invoice {
  const doc = toDocument(r);
  const payments = listOf(r.payments ?? [], "payments").map(toPayment);
  const paidSum = round2(payments.reduce((s, p) => s + p.amount, 0));
  const amount_paid = pick(r, "amount_paid", "paid", "paid_amount") === undefined
    ? paidSum : num(pick(r, "amount_paid", "paid", "paid_amount"));
  const balance = pick(r, "balance", "balance_due", "amount_due") === undefined
    ? round2(doc.total - amount_paid)
    : num(pick(r, "balance", "balance_due", "amount_due"));
  return {
    ...doc,
    due_date: str(pick(r, "due_date", "due", "payment_due_date")) || null,
    quotation_id: str(pick(r, "quotation_id", "quote_id", "source_quotation_id")),
    payments,
    amount_paid,
    balance,
  };
}

function toCatalogItem(r: Raw): CatalogItem {
  return {
    id: str(pick(r, "id")),
    name: str(pick(r, "name", "description", "title"), "Item"),
    description: str(pick(r, "description", "detail", "details")),
    category: str(pick(r, "category")),
    sku: str(pick(r, "sku", "code")),
    unit: str(pick(r, "unit", "uom"), "pcs"),
    unit_price: num(pick(r, "unit_price", "price", "rate")),
    currency: str(pick(r, "currency")).toUpperCase(),
  };
}

function toTemplate(r: Raw): QuoteTemplate {
  return {
    id: str(pick(r, "id")),
    name: str(pick(r, "name", "title"), "Template"),
    description: str(pick(r, "description", "detail")),
    category: str(pick(r, "category")),
  };
}

/** Read a {count, value}-style pair from flat keys or a nested object. */
function pair(r: Raw, flatCount: string[], flatValue: string[], nested: Raw): [number, number] {
  const count = pick(r, ...flatCount) ?? pick(nested, "count", "total_count", "n");
  const value = pick(r, ...flatValue)
    ?? pick(nested, "value", "total", "amount", "total_value");
  return [num(count), num(value)];
}

function toDashboard(data: unknown): BillingDashboard {
  const r = oneOf(data, "dashboard", "billing");
  const quotes = asRaw(r.quotations ?? r.quotes ?? {});
  const invoices = asRaw(r.invoices ?? {});
  const [sentC, sentV] = pair(r,
    ["quotes_sent_count", "quotations_sent_count", "sent_count", "sent_quotes_count"],
    ["quotes_sent_value", "quotations_sent_value", "sent_value", "sent_quotes_value"],
    asRaw(quotes.sent ?? {}));
  const [accC, accV] = pair(r,
    ["quotes_accepted_count", "quotations_accepted_count", "accepted_count"],
    ["quotes_accepted_value", "quotations_accepted_value", "accepted_value"],
    asRaw(quotes.accepted ?? {}));
  const [unpC, unpV] = pair(r,
    ["unpaid_count", "unpaid_invoices_count", "invoices_unpaid_count"],
    ["unpaid_value", "unpaid_total", "unpaid_amount", "outstanding_value", "outstanding"],
    asRaw(invoices.unpaid ?? {}));
  const [ovC, ovV] = pair(r,
    ["overdue_count", "overdue_invoices_count", "invoices_overdue_count"],
    ["overdue_value", "overdue_total", "overdue_amount"],
    asRaw(invoices.overdue ?? {}));
  return {
    currency: str(pick(r, "currency") ?? quotes.currency ?? invoices.currency).toUpperCase(),
    quotes_sent_count: sentC,
    quotes_sent_value: sentV,
    quotes_accepted_count: accC,
    quotes_accepted_value: accV,
    quotes_draft_count: num(pick(r, "quotes_draft_count", "draft_quotes_count")
      ?? asRaw(quotes.draft ?? {}).count),
    unpaid_count: unpC,
    unpaid_value: unpV,
    overdue_count: ovC,
    overdue_value: ovV,
    paid_value: num(pick(r, "paid_value", "paid_total", "collected_value")
      ?? asRaw(invoices.paid ?? {}).value ?? asRaw(invoices.paid ?? {}).total),
  };
}

function qs(params: Record<string, string>): string {
  const parts = Object.entries(params)
    .filter(([, v]) => v !== "")
    .map(([k, v]) => `${k}=${encodeURIComponent(v)}`);
  return parts.length ? `?${parts.join("&")}` : "";
}

// -- API -----------------------------------------------------------------

const BASE = "/office/billing";

export const billing = {
  // Company profile
  getCompany: async (): Promise<Company> =>
    toCompany(oneOf(await request("GET", `${BASE}/company`), "company", "profile")),
  saveCompany: async (body: Record<string, unknown>): Promise<Company> =>
    toCompany(oneOf(await request("POST", `${BASE}/company`, body), "company", "profile")),
  uploadLogo: async (filename: string, contentBase64: string): Promise<Company> =>
    toCompany(oneOf(
      await request("POST", `${BASE}/company/logo`,
        { filename, content_base64: contentBase64 }),
      "company", "profile")),

  // Quotations
  listQuotations: async (status = "", q = ""): Promise<Quote[]> =>
    listOf(await request("GET", `${BASE}/quotations${qs({ status, q })}`),
      "quotations", "quotes").map(toQuote),
  createQuotation: async (body: Record<string, unknown>): Promise<Quote> =>
    toQuote(oneOf(await request("POST", `${BASE}/quotations`, body), "quotation", "quote")),
  updateQuotation: async (id: string, patch: Record<string, unknown>): Promise<Quote> =>
    toQuote(oneOf(await request("POST", `${BASE}/quotations/update`, { id, ...patch }),
      "quotation", "quote")),
  duplicateQuotation: async (id: string): Promise<Quote> =>
    toQuote(oneOf(await request("POST", `${BASE}/quotations/duplicate`, { id }),
      "quotation", "quote")),
  deleteQuotation: (id: string) =>
    request("POST", `${BASE}/quotations/delete`, { id }),
  listTemplates: async (): Promise<QuoteTemplate[]> =>
    listOf(await request("GET", `${BASE}/quotations/templates`), "templates").map(toTemplate),
  fromTemplate: async (templateId: string): Promise<Quote> =>
    toQuote(oneOf(await request("POST", `${BASE}/quotations/from-template`,
      { template_id: templateId }), "quotation", "quote")),

  // Invoices
  listInvoices: async (status = "", q = ""): Promise<Invoice[]> =>
    listOf(await request("GET", `${BASE}/invoices${qs({ status, q })}`), "invoices")
      .map(toInvoice),
  createInvoice: async (body: Record<string, unknown>): Promise<Invoice> =>
    toInvoice(oneOf(await request("POST", `${BASE}/invoices`, body), "invoice")),
  updateInvoice: async (id: string, patch: Record<string, unknown>): Promise<Invoice> =>
    toInvoice(oneOf(await request("POST", `${BASE}/invoices/update`, { id, ...patch }),
      "invoice")),
  deleteInvoice: (id: string) =>
    request("POST", `${BASE}/invoices/delete`, { id }),
  convertQuotation: async (quotationId: string): Promise<Invoice> =>
    toInvoice(oneOf(await request("POST", `${BASE}/invoices/convert`,
      { quotation_id: quotationId }), "invoice")),
  addPayment: async (
    id: string,
    payment: { date: string; amount: number; method: string; note: string },
  ): Promise<Invoice> =>
    toInvoice(oneOf(await request("POST", `${BASE}/invoices/payment`, { id, ...payment }),
      "invoice")),

  // Item catalog
  listCatalog: async (): Promise<CatalogItem[]> =>
    listOf(await request("GET", `${BASE}/catalog`), "catalog", "items").map(toCatalogItem),
  createCatalogItem: async (body: Record<string, unknown>): Promise<CatalogItem> =>
    toCatalogItem(oneOf(await request("POST", `${BASE}/catalog`, body), "item", "catalog_item")),
  updateCatalogItem: async (id: string, patch: Record<string, unknown>): Promise<CatalogItem> =>
    toCatalogItem(oneOf(await request("POST", `${BASE}/catalog/update`, { id, ...patch }),
      "item", "catalog_item")),
  deleteCatalogItem: (id: string) =>
    request("POST", `${BASE}/catalog/delete`, { id }),

  // Export + save a copy into Documents
  exportDocument: async (
    id: string, kind: "quotation" | "invoice", format: "html" | "csv" | "pdf",
  ): Promise<ExportResult> => {
    const data = await request<unknown>(
      "GET", `${BASE}/export${qs({ id, kind, format })}`);
    if (typeof data === "string") {
      return { filename: `${kind}.${format}`, content: data, content_type: "", error: "" };
    }
    const r = asRaw(data);
    return {
      filename: str(pick(r, "filename", "name"), `${kind}.${format}`),
      content: str(pick(r, "content", "data", "body", "html", "csv", "pdf_base64")),
      content_type: str(pick(r, "content_type", "mime_type", "type")),
      error: str(pick(r, "error", "note", "message")),
    };
  },
  saveDocument: async (kind: "quotation" | "invoice", id: string): Promise<string> => {
    const data = await request<unknown>("POST", `${BASE}/save-document`, { kind, id });
    const r = asRaw(data);
    return str(pick(r, "message", "note", "filename", "path"),
      "Saved a copy to Documents.");
  },

  dashboard: async (): Promise<BillingDashboard> =>
    toDashboard(await request("GET", `${BASE}/dashboard`)),
};
