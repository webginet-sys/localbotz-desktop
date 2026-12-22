import { useState } from "react";
import { permissions, type ApprovalChoice } from "../lib/permissions";

export interface ApprovalCardProps {
  /** Short question, e.g. "Send this email?" */
  title: string;
  /** Plain words about what will happen if the user allows it. */
  detail: string;
  /** Permission category id, e.g. "connectors" or "websites". */
  category: string;
  /** Stable item id the rule is saved for, e.g. a domain. */
  item: string;
  /** "low" | "medium" | "high" | "critical" (anything else shows plain). */
  risk?: string;
  /**
   * Called after the choice was saved with POST /permissions/decision.
   * The card posts the decision itself — the parent must NOT post it
   * again; use this only to continue or stop the waiting action.
   */
  onDecision: (choice: ApprovalChoice) => void;
  /** Read-only mode: show the card, but no choice can be made. */
  readOnly?: boolean;
}

function riskStyle(risk: string): string {
  switch (risk.trim().toLowerCase()) {
    case "low":
      return "bg-teal-50 text-teal-800 dark:bg-teal-950 dark:text-teal-200";
    case "medium":
    case "med":
      return "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-100";
    case "high":
    case "critical":
      return "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200";
    default:
      return "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300";
  }
}

/**
 * One approval question: Allow once / Always allow this / Deny.
 * Nothing runs until the user picks. "Always allow this" saves a rule
 * for this item only, so LocalBotz will not ask about it again; the
 * user can take it back any time in Settings > Permissions.
 */
export default function ApprovalCard({
  title,
  detail,
  category,
  item,
  risk = "",
  onDecision,
  readOnly = false,
}: ApprovalCardProps) {
  const [busy, setBusy] = useState<ApprovalChoice | "">("");
  const [error, setError] = useState("");

  const choose = async (choice: ApprovalChoice) => {
    if (readOnly || busy) return;
    setBusy(choice);
    setError("");
    try {
      await permissions.decide(category, item, choice, risk);
      onDecision(choice);
    } catch (e) {
      setError(
        `Your choice was not saved: ${(e as Error).message} Nothing was allowed. Please try again.`,
      );
      setBusy("");
    }
  };

  const disabled = readOnly || busy !== "";

  return (
    <div
      className="card max-w-xl"
      role="alertdialog"
      aria-label={title}
      aria-describedby="approval-card-detail"
    >
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-base font-semibold">🛡️ {title}</h3>
        {risk && (
          <span
            className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${riskStyle(risk)}`}
          >
            {risk.trim().toLowerCase()} risk
          </span>
        )}
      </div>

      <p id="approval-card-detail" className="mt-1 text-sm text-gray-600 dark:text-gray-300">
        {detail}
      </p>
      <p className="mt-1 text-xs text-gray-500">
        {category} · {item}
      </p>
      <p className="mt-2 text-xs text-gray-500">
        “Always allow this” saves a rule for this one item, so LocalBotz will
        not ask again. You can take it back any time in Settings &gt;
        Permissions.
      </p>

      {readOnly && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          LocalBotz is read-only right now, so this cannot be allowed.
        </p>
      )}
      {error && <p className="mt-3 text-sm text-red-700 dark:text-red-300">{error}</p>}

      <div className="mt-4 flex flex-wrap gap-2">
        <button
          type="button"
          className="btn-primary"
          disabled={disabled}
          onClick={() => void choose("allow_once")}
        >
          {busy === "allow_once" ? "Saving…" : "Allow once"}
        </button>
        <button
          type="button"
          className="btn-ghost"
          disabled={disabled}
          onClick={() => void choose("always")}
        >
          {busy === "always" ? "Saving…" : "Always allow this"}
        </button>
        <button
          type="button"
          className="btn-ghost hover:text-red-600"
          disabled={disabled}
          onClick={() => void choose("deny")}
        >
          {busy === "deny" ? "Saving…" : "Deny"}
        </button>
      </div>
    </div>
  );
}
