/**
 * Shared label UI: chips on cards, a filter + bulk-assign bar for
 * list pages (Fleet, AI Employees, Tasks), and a hook that loads
 * labels + assignments for one entity type.
 * Original Webginet Team implementation.
 */
import { useCallback, useEffect, useState } from "react";
import {
  hasLabel, labelsApi,
  type Label, type LabelEntityType, type LabelKind,
} from "../lib/labels";

export function useLabels(kind: LabelKind,
  entityType: LabelEntityType) {
  const [labels, setLabels] = useState<Label[]>([]);
  const [assignments, setAssignments] =
    useState<Record<string, Label[]>>({});
  const [filterId, setFilterId] = useState("");
  const [labelError, setLabelError] = useState("");

  const reloadLabels = useCallback(async () => {
    try {
      const [list, assigned] = await Promise.all([
        labelsApi.list(kind), labelsApi.assignments(entityType)]);
      setLabels(list.labels);
      setAssignments(assigned.assignments);
      setLabelError("");
    } catch (err) {
      // Labels are an organiser, never a blocker for the page.
      setLabelError(err instanceof Error ? err.message : String(err));
    }
  }, [kind, entityType]);

  useEffect(() => { void reloadLabels(); }, [reloadLabels]);

  const matches = useCallback(
    (entityId: string) => hasLabel(assignments, entityId, filterId),
    [assignments, filterId]);

  return { labels, assignments, filterId, setFilterId, matches,
    reloadLabels, labelError };
}

export function LabelChips({ labels, onRemove }: {
  labels: Label[];
  onRemove?: (label: Label) => void;
}) {
  if (!labels.length) return null;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {labels.map((label) => (
        <span key={label.id}
          className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold text-white"
          style={{ background: label.color }}
          title={label.description || label.name}>
          <span aria-hidden>{label.icon}</span>{label.name}
          {onRemove && (
            <button type="button" aria-label={`Remove ${label.name}`}
              className="opacity-80 hover:opacity-100"
              onClick={() => onRemove(label)}>×</button>
          )}
        </span>
      ))}
    </span>
  );
}

/** Filter-by-label select plus bulk assign for the checked items. */
export function LabelBar({ kind, entityType, labels, filterId,
  onFilter, selectedIds, readOnly, onChanged, noun, onBulk }: {
  kind: LabelKind;
  entityType: LabelEntityType;
  labels: Label[];
  filterId: string;
  onFilter: (id: string) => void;
  selectedIds: string[];
  readOnly?: boolean;
  onChanged: (message: string) => void;
  noun: string;
  /** Override for pages mixing entity types (Fleet bots+employees).
   * selectedIds are then opaque keys the page understands. */
  onBulk?: (labelId: string, ids: string[],
    remove: boolean) => Promise<string>;
}) {
  const [bulkId, setBulkId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      onChanged(await fn());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };

  if (!labels.length) {
    return (
      <p className="text-sm opacity-70">
        No {kind} labels yet — create them in
        Settings → Labels to organise your {noun}.
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label className="flex items-center gap-2 text-sm">
        <span aria-hidden>🏷️</span> Label
        <select className="input !w-48 !py-1.5 text-sm"
          value={filterId} aria-label={`Filter ${noun} by label`}
          onChange={(e) => onFilter(e.target.value)}>
          <option value="">All {noun}</option>
          {labels.map((label) => (
            <option key={label.id} value={label.id}>
              {label.icon} {label.name} ({label.scope},
              {" "}{label.usage_count})
            </option>
          ))}
        </select>
      </label>
      <span className="flex items-center gap-2 text-sm">
        <select className="input !w-44 !py-1.5 text-sm"
          value={bulkId} aria-label="Bulk assign label"
          onChange={(e) => setBulkId(e.target.value)}>
          <option value="">Bulk label…</option>
          {labels.map((label) => (
            <option key={label.id} value={label.id}>
              {label.icon} {label.name}
            </option>
          ))}
        </select>
        <button className="btn-ghost !py-1.5 text-sm"
          disabled={busy || readOnly || !bulkId
            || !selectedIds.length}
          onClick={() => void run(async () => {
            if (onBulk) return onBulk(bulkId, selectedIds, false);
            const r = await labelsApi.bulkAssign(
              bulkId, entityType, selectedIds);
            return `Labelled ${r.added} ${noun} as ` +
              `“${r.label.name}”` +
              (r.already_labelled
                ? ` (${r.already_labelled} already had it)` : "")
              + ".";
          })}>
          Apply to {selectedIds.length} selected
        </button>
        <button className="btn-ghost !py-1.5 text-sm"
          disabled={busy || readOnly || !bulkId
            || !selectedIds.length}
          onClick={() => void run(async () => {
            if (onBulk) return onBulk(bulkId, selectedIds, true);
            const r = await labelsApi.bulkUnassign(
              bulkId, entityType, selectedIds);
            return `Removed the label from ${r.removed} ${noun}.`;
          })}>
          Remove
        </button>
      </span>
      {error && <span className="text-sm text-red-600">{error}</span>}
    </div>
  );
}
