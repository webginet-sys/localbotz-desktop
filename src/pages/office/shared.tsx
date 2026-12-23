import type { ReactNode } from "react";

/** Shared bits for the Office hub pages. Webginet Team original. */

export function OfficeHeader({
  title, sub, action,
}: { title: string; sub: string; action?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 className="page-title">{title}</h1>
        <p className="page-sub">{sub}</p>
      </div>
      {action}
    </div>
  );
}

export function State({
  loading, error, empty, emptyText, onRetry,
}: {
  loading: boolean; error: string; empty: boolean; emptyText: string;
  onRetry?: () => void;
}) {
  if (loading) return <p className="card text-sm" style={{ color: "var(--muted)" }}>Loading…</p>;
  if (error) {
    return (
      <div className="card text-sm">
        <p className="pill bad">Could not load</p>
        <p className="mt-2">{error}</p>
        <p className="mt-1" style={{ color: "var(--muted)" }}>
          Check the LocalBotz engine is running, then try again.
        </p>
        {onRetry && (
          <button className="btn-ghost mt-3 !py-1.5 text-sm" onClick={onRetry}>Try again</button>
        )}
      </div>
    );
  }
  if (empty) return <p className="card text-sm" style={{ color: "var(--muted)" }}>{emptyText}</p>;
  return null;
}

export function Notice({ text }: { text: string }) {
  if (!text) return null;
  return <p className="card !py-2 text-sm" role="status">{text}</p>;
}

export function Field({
  label, children,
}: { label: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="label">{label}</span>
      {children}
    </label>
  );
}

export function ProgressBar({ value }: { value: number }) {
  const pct = Math.max(0, Math.min(100, Math.round(value)));
  return (
    <div className="flex items-center gap-2" aria-label={`${pct}% done`}>
      <div className="h-2 flex-1 overflow-hidden rounded-full" style={{ background: "var(--accent-soft)" }}>
        <div className="h-full rounded-full" style={{ width: `${pct}%`, background: "var(--accent)" }} />
      </div>
      <span className="text-xs font-semibold">{pct}%</span>
    </div>
  );
}

export function toDate(v: string | number | null | undefined): Date | null {
  if (v === null || v === undefined || v === "") return null;
  const d = typeof v === "number" ? new Date(v < 1e12 ? v * 1000 : v) : new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtDate(v: string | number | null | undefined): string {
  const d = toDate(v);
  return d ? d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "—";
}

export function fmtDateTime(v: string | number | null | undefined): string {
  const d = toDate(v);
  return d
    ? d.toLocaleString(undefined, {
        day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
      })
    : "—";
}

/** Local YYYY-MM-DD for <input type="date"> and today/overdue checks. */
export function dayKey(v: string | number | null | undefined): string {
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}/.test(v)) return v.slice(0, 10);
  const d = toDate(v);
  if (!d) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

export function todayKey(): string {
  return dayKey(new Date().toISOString());
}

export function isOverdue(due: string | null | undefined, done = false): boolean {
  const k = dayKey(due);
  return !done && !!k && k < todayKey();
}

export function fmtMoney(amount: number, currency = ""): string {
  const n = amount.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return currency ? `${currency} ${n}` : n;
}

export function downloadText(filename: string, text: string, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename || "download.txt";
  a.click();
  URL.revokeObjectURL(url);
}

export function errText(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback;
}

export const PRIORITIES = ["low", "normal", "high", "urgent"] as const;

export function PriorityPill({ priority }: { priority: string }) {
  const p = priority.toLowerCase();
  const cls = p === "urgent" ? "pill bad" : p === "high" ? "pill warn" : "pill";
  return <span className={cls}>{p || "normal"}</span>;
}
