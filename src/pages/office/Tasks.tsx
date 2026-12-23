import { useCallback, useEffect, useMemo, useState } from "react";
import { office, TASK_COLUMNS, type Task, type TaskStatus } from "../../lib/office";
import {
  OfficeHeader, State, Notice, Field, fmtDate, errText, dayKey, todayKey,
  isOverdue, PRIORITIES, PriorityPill,
} from "./shared";
import { LabelBar, LabelChips, useLabels }
  from "../../components/Labels";

/** Tasks — everything to do, with quick filters. "Mine" matches the
 * name you type once (kept on this PC). Webginet Team original. */

type Filter = "today" | "overdue" | "mine" | "all";
const FILTERS: { id: Filter; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "overdue", label: "Overdue" },
  { id: "mine", label: "Mine" },
  { id: "all", label: "All" },
];
const MY_NAME_KEY = "localbotz-office-my-name";

const EMPTY = {
  title: "", description: "", status: "todo" as TaskStatus, priority: "normal",
  type: "Task", assignee: "", due_date: "", client: "", goal_id: "", meeting_id: "",
};

export default function Tasks({ readOnly }: { readOnly: boolean }) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [myName, setMyName] = useState(() => {
    try { return localStorage.getItem(MY_NAME_KEY) ?? ""; } catch { return ""; }
  });
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY);
  const taskLabels = useLabels("task", "task");
  const [checkedTasks, setCheckedTasks] = useState<string[]>([]);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setTasks(await office.listTasks());
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load tasks."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const visible = useMemo(() => {
    const today = todayKey();
    return tasks
      .filter((t) => {
        if (filter === "today") return dayKey(t.due_date) === today && t.status !== "done";
        if (filter === "overdue") return isOverdue(t.due_date, t.status === "done");
        if (filter === "mine") {
          return myName.trim() !== "" &&
            t.assignee.trim().toLowerCase() === myName.trim().toLowerCase();
        }
        return true;
      })
      .filter((t) => taskLabels.matches(t.id))
      .sort((a, b) => (dayKey(a.due_date) || "9999").localeCompare(dayKey(b.due_date) || "9999"));
  }, [tasks, filter, myName, taskLabels]);

  function startEdit(t: Task) {
    setEditingId(t.id); setShowForm(true);
    setForm({
      title: t.title, description: t.description, status: t.status,
      priority: t.priority, type: t.type, assignee: t.assignee,
      due_date: dayKey(t.due_date), client: t.client,
      goal_id: t.goal_id ?? "", meeting_id: t.meeting_id ?? "",
    });
  }

  async function save() {
    if (!form.title.trim()) { setNotice("Give the task a title first."); return; }
    setBusy("save"); setNotice("");
    const body = {
      ...form, title: form.title.trim(), due_date: form.due_date || null,
      goal_id: form.goal_id || null, meeting_id: form.meeting_id || null,
    };
    try {
      if (editingId) await office.updateTask(editingId, body);
      else await office.createTask(body);
      setForm(EMPTY); setEditingId(null); setShowForm(false);
      setNotice(editingId ? "Task saved." : "Task added.");
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not save the task."));
    } finally { setBusy(""); }
  }

  async function act(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key); setNotice("");
    try { await fn(); setNotice(ok); await refresh(); }
    catch (e) { setNotice(errText(e, "Something went wrong.")); }
    finally { setBusy(""); }
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Tasks"
        sub="Everything that needs doing, in one list."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => { setShowForm((s) => !s); setEditingId(null); setForm(EMPTY); }}>
            {showForm ? "Close" : "Add a task"}
          </button>
        }
      />
      <Notice text={notice} />

      <div className="flex flex-wrap items-end gap-3">
        <div className="flex gap-2" role="tablist" aria-label="Task filter">
          {FILTERS.map((f) => (
            <button key={f.id} role="tab" aria-selected={filter === f.id}
              className={filter === f.id ? "btn-primary !py-1.5 text-sm" : "btn-ghost !py-1.5 text-sm"}
              onClick={() => setFilter(f.id)}>
              {f.label}
            </button>
          ))}
        </div>
        <label className="block">
          <span className="label">My name (for “Mine”)</span>
          <input className="input !w-44" value={myName} placeholder="e.g. David"
            onChange={(e) => {
              setMyName(e.target.value);
              try { localStorage.setItem(MY_NAME_KEY, e.target.value); } catch { /* ignore */ }
            }} />
        </label>
      </div>
      <LabelBar kind="task" entityType="task"
        labels={taskLabels.labels}
        filterId={taskLabels.filterId}
        onFilter={taskLabels.setFilterId}
        selectedIds={checkedTasks} readOnly={readOnly}
        noun="tasks"
        onChanged={(msg) => {
          setNotice(msg);
          void taskLabels.reloadLabels();
        }} />
      {filter === "mine" && !myName.trim() && (
        <p className="text-sm" style={{ color: "var(--muted)" }}>
          Type your name above so LocalBotz knows which tasks are yours.
        </p>
      )}

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">{editingId ? "Edit task" : "Add a task"}</h2>
          <Field label="Title">
            <input className="input" value={form.title} disabled={readOnly}
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </Field>
          <Field label="Details (optional)">
            <textarea className="input" rows={2} value={form.description} disabled={readOnly}
              onChange={(e) => setForm({ ...form, description: e.target.value })} />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="Status">
              <select className="input" value={form.status} disabled={readOnly}
                onChange={(e) => setForm({ ...form, status: e.target.value as TaskStatus })}>
                {TASK_COLUMNS.map((c) => <option key={c.status} value={c.status}>{c.label}</option>)}
              </select>
            </Field>
            <Field label="Priority">
              <select className="input" value={form.priority} disabled={readOnly}
                onChange={(e) => setForm({ ...form, priority: e.target.value })}>
                {PRIORITIES.map((p) => <option key={p}>{p}</option>)}
              </select>
            </Field>
            <Field label="Due date">
              <input className="input" type="date" value={form.due_date} disabled={readOnly}
                onChange={(e) => setForm({ ...form, due_date: e.target.value })} />
            </Field>
            <Field label="Assignee">
              <input className="input" value={form.assignee} disabled={readOnly}
                onChange={(e) => setForm({ ...form, assignee: e.target.value })} />
            </Field>
            <Field label="Client">
              <input className="input" value={form.client} disabled={readOnly}
                onChange={(e) => setForm({ ...form, client: e.target.value })} />
            </Field>
            <Field label="Type">
              <input className="input" value={form.type} disabled={readOnly}
                onChange={(e) => setForm({ ...form, type: e.target.value })} />
            </Field>
            <Field label="Linked goal ID (optional)">
              <input className="input" value={form.goal_id} disabled={readOnly}
                onChange={(e) => setForm({ ...form, goal_id: e.target.value })} />
            </Field>
            <Field label="Linked meeting ID (optional)">
              <input className="input" value={form.meeting_id} disabled={readOnly}
                onChange={(e) => setForm({ ...form, meeting_id: e.target.value })} />
            </Field>
          </div>
          <div className="flex gap-2">
            <button className="btn-primary" disabled={readOnly || busy === "save"}
              onClick={() => void save()}>
              {busy === "save" ? "Saving…" : editingId ? "Save task" : "Add task"}
            </button>
            <button className="btn-ghost" onClick={() => {
              setShowForm(false); setEditingId(null); setForm(EMPTY);
            }}>Cancel</button>
          </div>
        </section>
      )}

      <State loading={loading} error={error} empty={!visible.length}
        emptyText={tasks.length ? "No tasks match this filter." : "No tasks yet. Add your first task above."}
        onRetry={() => void refresh()} />

      <section className="space-y-2">
        {visible.map((t) => (
          <article key={t.id} className="card flex flex-wrap items-start gap-3 !py-3">
            <input type="checkbox" className="mt-1"
              checked={checkedTasks.includes(t.id)}
              aria-label={`Select “${t.title}” for bulk labelling`}
              onChange={(e) => setCheckedTasks((prev) =>
                e.target.checked
                  ? [...new Set([...prev, t.id])]
                  : prev.filter((id) => id !== t.id))} />
            <input type="checkbox" className="mt-1" checked={t.status === "done"}
              disabled={readOnly || busy === t.id}
              aria-label={`Mark “${t.title}” done`}
              onChange={(e) => void act(t.id,
                () => office.moveTask(t.id, e.target.checked ? "done" : "todo"),
                e.target.checked ? "Task done. Nice work!" : "Task reopened.")} />
            <div className="min-w-48 flex-1">
              <p className="font-semibold"
                style={t.status === "done" ? { textDecoration: "line-through" } : undefined}>
                {t.title}
              </p>
              {t.description && <p className="text-sm" style={{ color: "var(--muted)" }}>{t.description}</p>}
              <LabelChips labels={
                taskLabels.assignments[t.id] ?? []} />
              <p className="text-xs" style={{ color: "var(--muted)" }}>
                {t.assignee ? `${t.assignee} · ` : ""}
                {t.due_date ? `Due ${fmtDate(t.due_date)}` : "No due date"}
                {t.client ? ` · Client: ${t.client}` : ""}
                {t.goal_id ? ` · Goal ${t.goal_id}` : ""}
                {t.meeting_id ? ` · Meeting ${t.meeting_id}` : ""}
              </p>
            </div>
            <PriorityPill priority={t.priority} />
            {isOverdue(t.due_date, t.status === "done") && <span className="pill bad">overdue</span>}
            <select className="input !w-36 !py-1.5 text-sm" value={t.status}
              disabled={readOnly || busy === t.id} aria-label={`Status of “${t.title}”`}
              onChange={(e) => void act(t.id,
                () => office.moveTask(t.id, e.target.value as TaskStatus), "Status updated.")}>
              {TASK_COLUMNS.map((c) => <option key={c.status} value={c.status}>{c.label}</option>)}
            </select>
            <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
              onClick={() => startEdit(t)}>Edit</button>
            <button className="btn-ghost !py-1.5 text-sm hover:text-red-600"
              disabled={readOnly || busy === t.id}
              onClick={() => void act(t.id, () => office.deleteTask(t.id), "Task deleted.")}>
              Delete
            </button>
          </article>
        ))}
      </section>
    </div>
  );
}
