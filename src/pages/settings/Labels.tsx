/**
 * Settings > Labels. Agent labels organise agents/employees;
 * task labels organise tasks and goals. Personal labels are just
 * for you, team labels are shared with your office team.
 * Original Webginet Team implementation.
 */
import { useCallback, useEffect, useState } from "react";
import {
  labelsApi,
  type Label, type LabelKind, type LabelScope,
  type LabelsOverview,
} from "../../lib/labels";
import { LabelChips } from "../../components/Labels";
import { Page } from "./common";

const TABS: { id: LabelKind; label: string; noun: string }[] = [
  { id: "agent", label: "Agent labels", noun: "agents" },
  { id: "task", label: "Task labels", noun: "tasks" },
];
const SCOPES: { id: LabelScope | ""; label: string }[] = [
  { id: "personal", label: "Personal" },
  { id: "team", label: "Team" },
  { id: "", label: "All scopes" },
];

export default function Labels({ readOnly }: { readOnly?: boolean }) {
  const [kind, setKind] = useState<LabelKind>("agent");
  const [scope, setScope] = useState<LabelScope | "">("personal");
  const [query, setQuery] = useState("");
  const [labels, setLabels] = useState<Label[]>([]);
  const [overview, setOverview] = useState<LabelsOverview | null>(
    null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<Label | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({
    name: "", color: "#65a30d", icon: "🏷️", description: "",
    scope: "personal" as LabelScope,
  });

  const refresh = useCallback(async () => {
    try {
      const result = await labelsApi.list(kind, scope, query);
      setLabels(result.labels);
      setOverview(result.overview);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [kind, scope, query]);
  useEffect(() => { void refresh(); }, [refresh]);

  const noun = TABS.find((t) => t.id === kind)?.noun ?? "items";

  const openNew = () => {
    setEditing(null);
    setForm({ name: "", color: overview?.colors[0] ?? "#65a30d",
      icon: overview?.icons[0] ?? "🏷️", description: "",
      scope: scope || "personal" });
    setShowForm(true);
  };
  const openEdit = (label: Label) => {
    setEditing(label);
    setForm({ name: label.name, color: label.color,
      icon: label.icon, description: label.description,
      scope: label.scope });
    setShowForm(true);
  };

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      setShowForm(false);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };

  const save = () => void act(async () => {
    if (editing) {
      const r = await labelsApi.update(editing.id, form);
      return `Label renamed to “${r.label.name}” — ` +
        `${r.label.usage_count} assignment(s) kept.`;
    }
    const r = await labelsApi.create({ kind, ...form });
    return `Created ${r.label.scope} ${kind} label ` +
      `“${r.label.name}”. Assign it from the ` +
      `${kind === "agent" ? "Fleet / AI Employees" : "Tasks"} page.`;
  });

  return (
    <Page title="Labels"
      sub="Organise your agents and tasks with colour labels.">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex rounded-full bg-gray-100 p-1 dark:bg-slate-800"
          role="tablist" aria-label="Label kind">
          {TABS.map((tab) => (
            <button key={tab.id} role="tab"
              aria-selected={kind === tab.id}
              className={kind === tab.id
                ? "rounded-full bg-white px-4 py-1.5 text-sm font-semibold shadow dark:bg-slate-900"
                : "rounded-full px-4 py-1.5 text-sm opacity-70"}
              onClick={() => setKind(tab.id)}>
              {tab.label}
            </button>
          ))}
        </div>
        <span className="flex-1" />
        <button className="btn-primary" disabled={readOnly}
          onClick={openNew}>+ New label</button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <input className="input !w-64" placeholder="Filter by name…"
          value={query} aria-label="Filter labels by name"
          onChange={(e) => setQuery(e.target.value)} />
        <select className="input !w-40" value={scope}
          aria-label="Label scope"
          onChange={(e) =>
            setScope(e.target.value as LabelScope | "")}>
          {SCOPES.map((s) => (
            <option key={s.label} value={s.id}>
              {s.id === "personal" ? "≡ " : ""}{s.label}
            </option>
          ))}
        </select>
        {overview && (
          <span className="text-sm opacity-70">
            {overview.total_labels} labels ·{" "}
            {overview.total_assignments} assignments
          </span>
        )}
      </div>

      {notice && <div className="card border-emerald-300">
        {notice}</div>}
      {error && <div className="card border-red-300">{error}</div>}

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">
            {editing ? `Edit label “${editing.name}”`
              : `New ${kind} label`}
          </h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="label">Name</span>
              <input className="input" value={form.name}
                placeholder={kind === "agent"
                  ? "e.g. Sales team" : "e.g. Urgent"}
                onChange={(e) =>
                  setForm({ ...form, name: e.target.value })} />
            </label>
            <label className="block">
              <span className="label">Scope</span>
              <select className="input" value={form.scope}
                onChange={(e) => setForm({ ...form,
                  scope: e.target.value as LabelScope })}>
                <option value="personal">Personal — just for me</option>
                <option value="team">Team — shared with my team</option>
              </select>
            </label>
          </div>
          <label className="block">
            <span className="label">Description (optional)</span>
            <input className="input" value={form.description}
              placeholder="What belongs under this label?"
              onChange={(e) =>
                setForm({ ...form, description: e.target.value })} />
          </label>
          <div>
            <span className="label">Colour</span>
            <div className="mt-1 flex flex-wrap gap-2">
              {(overview?.colors ?? [form.color]).map((color) => (
                <button key={color} type="button"
                  aria-label={`Colour ${color}`}
                  className="h-8 w-8 rounded-full border-2"
                  style={{ background: color,
                    borderColor: form.color === color
                      ? "#111827" : "transparent" }}
                  onClick={() => setForm({ ...form, color })} />
              ))}
              <input type="color" className="h-8 w-10"
                value={form.color} aria-label="Custom colour"
                onChange={(e) =>
                  setForm({ ...form, color: e.target.value })} />
            </div>
          </div>
          <div>
            <span className="label">Icon</span>
            <div className="mt-1 flex flex-wrap gap-1">
              {(overview?.icons ?? [form.icon]).map((icon) => (
                <button key={icon} type="button"
                  aria-label={`Icon ${icon}`}
                  className={form.icon === icon
                    ? "btn-primary !px-2 !py-1"
                    : "btn-ghost !px-2 !py-1"}
                  onClick={() => setForm({ ...form, icon })}>
                  {icon}
                </button>
              ))}
            </div>
          </div>
          <div className="flex items-center gap-3">
            <span className="text-sm opacity-70">Preview</span>
            <LabelChips labels={[{
              id: "preview", kind, scope: form.scope,
              name: form.name || "Label name", color: form.color,
              icon: form.icon, description: form.description,
              usage_count: 0, created_at: "", updated_at: "",
            }]} />
          </div>
          <div className="flex gap-2">
            <button className="btn-primary"
              disabled={busy || readOnly || !form.name.trim()}
              onClick={save}>
              {editing ? "Save label" : "Create label"}
            </button>
            <button className="btn-ghost"
              onClick={() => setShowForm(false)}>Cancel</button>
          </div>
        </section>
      )}

      {labels.length === 0 && !showForm ? (
        <div className="py-16 text-center opacity-70">
          <p>No labels yet. Create one to organize
            your {noun}.</p>
          {(query || scope) && (
            <p className="mt-1 text-sm">
              Nothing matches this filter — try another name
              or scope.
            </p>
          )}
        </div>
      ) : (
        <section className="space-y-2">
          {labels.map((label) => (
            <article key={label.id}
              className="card flex flex-wrap items-center gap-3 !py-3">
              <LabelChips labels={[label]} />
              <div className="min-w-48 flex-1">
                <p className="font-semibold">{label.name}
                  <span className="ml-2 text-xs font-normal opacity-70">
                    {label.scope} · used on {label.usage_count}{" "}
                    {label.usage_count === 1 ? "item" : "items"}
                  </span>
                </p>
                {label.description && (
                  <p className="text-sm opacity-70">
                    {label.description}</p>
                )}
              </div>
              <button className="btn-ghost !py-1.5 text-sm"
                disabled={readOnly}
                onClick={() => openEdit(label)}>
                Rename / edit
              </button>
              <button
                className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                disabled={busy || readOnly}
                onClick={() => {
                  if (!window.confirm(
                    `Delete label “${label.name}”? It is used on ` +
                    `${label.usage_count} item(s); those items ` +
                    "stay, only the label is removed.")) return;
                  void act(async () => {
                    const r = await labelsApi.remove(label.id);
                    return `Deleted “${r.name}” ` +
                      `(${r.assignments_removed} assignment(s) ` +
                      "removed).";
                  });
                }}>
                Delete
              </button>
            </article>
          ))}
        </section>
      )}
    </Page>
  );
}
