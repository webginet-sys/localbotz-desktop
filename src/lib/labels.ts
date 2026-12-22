/**
 * Client for LocalBotz Labels (Settings > Labels).
 * Agent labels organise agents/employees/bots; task labels
 * organise tasks and goals. Each label is personal or team scoped.
 * Original Webginet Team implementation.
 */
import { request } from "./sidecar";

export type LabelKind = "agent" | "task";
export type LabelScope = "personal" | "team";
export type LabelEntityType =
  | "agent" | "employee" | "bot" | "task" | "goal";

export interface Label {
  id: string;
  kind: LabelKind;
  scope: LabelScope;
  name: string;
  color: string;
  icon: string;
  description: string;
  usage_count: number;
  created_at: string;
  updated_at: string;
}

export interface LabelsOverview {
  counts: Record<string, number>;
  total_labels: number;
  total_assignments: number;
  colors: string[];
  icons: string[];
}

export interface LabelDraft {
  kind?: LabelKind;
  scope?: LabelScope;
  name?: string;
  color?: string;
  icon?: string;
  description?: string;
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

export const labelsApi = {
  list: (kind: LabelKind | "" = "", scope: LabelScope | "" = "",
    q = "") => {
    const params = new URLSearchParams();
    if (kind) params.set("kind", kind);
    if (scope) params.set("scope", scope);
    if (q) params.set("q", q);
    const suffix = params.toString() ? `?${params}` : "";
    return get<{ labels: Label[]; overview: LabelsOverview }>(
      `/labels/list${suffix}`);
  },
  create: (draft: LabelDraft) =>
    post<{ label: Label }>("/labels/create", draft),
  update: (id: string, patch: LabelDraft) =>
    post<{ label: Label }>("/labels/update", { id, ...patch }),
  remove: (id: string) =>
    post<{ deleted: string; name: string;
      assignments_removed: number }>("/labels/delete", { id }),
  assign: (labelId: string, entityType: LabelEntityType,
    entityId: string) =>
    post<{ label: Label; added: number }>("/labels/assign", {
      label_id: labelId, entity_type: entityType,
      entity_id: entityId,
    }),
  bulkAssign: (labelId: string, entityType: LabelEntityType,
    entityIds: string[]) =>
    post<{ label: Label; requested: number; added: number;
      already_labelled: number }>("/labels/bulk-assign", {
      label_id: labelId, entity_type: entityType,
      entity_ids: entityIds,
    }),
  unassign: (labelId: string, entityType: LabelEntityType,
    entityId: string) =>
    post<{ label: Label; removed: number }>("/labels/unassign", {
      label_id: labelId, entity_type: entityType,
      entity_id: entityId,
    }),
  bulkUnassign: (labelId: string, entityType: LabelEntityType,
    entityIds: string[]) =>
    post<{ removed: number }>("/labels/bulk-unassign", {
      label_id: labelId, entity_type: entityType,
      entity_ids: entityIds,
    }),
  assignments: (entityType: LabelEntityType) =>
    get<{ assignments: Record<string, Label[]> }>(
      `/labels/assignments?entity_type=${entityType}`),
  filter: (entityType: LabelEntityType, labelIds: string[]) =>
    post<{ entity_ids: string[] | null }>("/labels/filter", {
      entity_type: entityType, label_ids: labelIds,
    }),
};

/** True when an entity carries the selected label ("" = all). */
export function hasLabel(
  assignments: Record<string, Label[]>,
  entityId: string,
  labelId: string,
): boolean {
  if (!labelId) return true;
  return (assignments[entityId] ?? []).some((l) => l.id === labelId);
}
