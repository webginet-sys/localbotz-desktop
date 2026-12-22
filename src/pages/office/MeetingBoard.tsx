import { useCallback, useEffect, useState } from "react";
import {
  office, TASK_COLUMNS, type Task, type TaskStatus,
} from "../../lib/office";
import {
  OfficeHeader, State, Notice, Field, fmtDate, errText, isOverdue,
  PRIORITIES, PriorityPill,
} from "./shared";

/** Meeting board — a simple kanban for team work. Drag a card to a new
 * column, or use the move buttons. Webginet Team original. */

const EMPTY = {
  title: "", type: "Task", assignee: "", due_date: "",
  priority: "normal", client: "", goal_id: "", status: "todo" as TaskStatus,
};

export default function MeetingBoard({ readOnly }: { readOnly: boolean }) {
  const [columns, setColumns] = useState<Record<TaskStatus, Task[]>>({
    todo: [], in_progress: [], review: [], done: [],
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState(EMPTY);
  const [dragId, setDragId] = useState("");
  const [dropCol, setDropCol] = useState<TaskStatus | "">("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setColumns(await office.board());
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load the board."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const total = TASK_COLUMNS.reduce((n, c) => n + columns[c.status].length, 0);

  async function move(task: Task, status: TaskStatus) {
    if (task.status === status) return;
    // Move on screen first, then save; put it back if saving fails.
    const before = columns;
    setColumns((prev) => {
      const next = { ...prev };
      for (const c of TASK_COLUMNS) next[c.status] = prev[c.status].filter((t) => t.id !== task.id);
      next[status] = [...next[status], { ...task, status }];
      return next;
    });
    setBusy(task.id); setNotice("");
    try {
      await office.moveTask(task.id, status);
    } catch (e) {
      setColumns(before);
      setNotice(errText(e, "Could not move that card."));
    } finally { setBusy(""); }
  }

  async function addCard() {
    if (!form.title.trim()) { setNotice("Give the card a title first."); return; }
    setBusy("add"); setNotice("");
    try {
      await office.createTask({
        ...form, title: form.title.trim(),
        due_date: form.due_date || null, goal_id: form.goal_id || null,
      });
      setForm(EMPTY); setShowForm(false);
      setNotice("Card added.");
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not add the card."));
    } finally { setBusy(""); }
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Meeting Board"
        sub="Team work at a glance. Drag a card to move it, or use its move buttons."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => setShowForm((s) => !s)}>
            {showForm ? "Close" : "Add a card"}
          </button>
        }
      />
      <Notice text={notice} />

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">Add a card</h2>
          <Field label="Title">
            <input className="input" value={form.title} disabled={readOnly}
              placeholder="e.g. Send quotation to the client"
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="Type">
              <select className="input" value={form.type} disabled={readOnly}
                onChange={(e) => setForm({ ...form, type: e.target.value })}>
                {["Task", "Meeting action", "Sales", "Support", "Project", "Other"].map((t) =>
                  <option key={t}>{t}</option>)}
              </select>
            </Field>
            <Field label="Column">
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
            <Field label="Assignee">
              <input className="input" value={form.assignee} disabled={readOnly}
                onChange={(e) => setForm({ ...form, assignee: e.target.value })} />
            </Field>
            <Field label="Due date">
              <input className="input" type="date" value={form.due_date} disabled={readOnly}
                onChange={(e) => setForm({ ...form, due_date: e.target.value })} />
            </Field>
            <Field label="Client">
              <input className="input" value={form.client} disabled={readOnly}
                onChange={(e) => setForm({ ...form, client: e.target.value })} />
            </Field>
            <Field label="Goal ID (optional)">
              <input className="input" value={form.goal_id} disabled={readOnly}
                placeholder="Link this card to a goal"
                onChange={(e) => setForm({ ...form, goal_id: e.target.value })} />
            </Field>
          </div>
          <button className="btn-primary" disabled={readOnly || busy === "add"}
            onClick={() => void addCard()}>
            {busy === "add" ? "Adding…" : "Add card"}
          </button>
        </section>
      )}

      <State loading={loading} error={error} empty={total === 0}
        emptyText="The board is empty. Add your first card above."
        onRetry={() => void refresh()} />

      {!loading && !error && total > 0 && (
        <div className="grid items-start gap-3 md:grid-cols-2 xl:grid-cols-4">
          {TASK_COLUMNS.map((col, colIndex) => (
            <section key={col.status} className="card space-y-2"
              style={dropCol === col.status ? { outline: "2px dashed var(--accent)" } : undefined}
              onDragOver={(e) => { if (!readOnly) { e.preventDefault(); setDropCol(col.status); } }}
              onDragLeave={() => setDropCol("")}
              onDrop={(e) => {
                e.preventDefault(); setDropCol("");
                const id = e.dataTransfer.getData("text/plain") || dragId;
                const task = TASK_COLUMNS.flatMap((c) => columns[c.status]).find((t) => t.id === id);
                if (task && !readOnly) void move(task, col.status);
              }}>
              <h2 className="section-title">
                {col.label} <span className="pill">{columns[col.status].length}</span>
              </h2>
              {columns[col.status].length === 0 && (
                <p className="text-sm" style={{ color: "var(--muted)" }}>Nothing here.</p>
              )}
              {columns[col.status].map((t) => (
                <article key={t.id} className="space-y-1 rounded-lg border p-3"
                  style={{ borderColor: "var(--border)", background: "var(--bg)" }}
                  draggable={!readOnly}
                  onDragStart={(e) => {
                    setDragId(t.id);
                    e.dataTransfer.setData("text/plain", t.id);
                  }}
                  onDragEnd={() => { setDragId(""); setDropCol(""); }}>
                  <p className="font-semibold">{t.title}</p>
                  <div className="flex flex-wrap gap-1">
                    <span className="pill">{t.type}</span>
                    <PriorityPill priority={t.priority} />
                    {isOverdue(t.due_date, t.status === "done") && <span className="pill bad">overdue</span>}
                  </div>
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    {t.assignee ? `${t.assignee} · ` : ""}
                    {t.due_date ? `Due ${fmtDate(t.due_date)}` : "No due date"}
                    {t.client ? ` · ${t.client}` : ""}
                    {t.goal_id ? ` · Goal ${t.goal_id}` : ""}
                  </p>
                  <div className="flex gap-1 pt-1">
                    <button className="btn-ghost !px-2 !py-1 text-xs"
                      disabled={readOnly || colIndex === 0 || busy === t.id}
                      aria-label={`Move “${t.title}” back`}
                      onClick={() => void move(t, TASK_COLUMNS[colIndex - 1].status)}>
                      ← Move
                    </button>
                    <button className="btn-ghost !px-2 !py-1 text-xs"
                      disabled={readOnly || colIndex === TASK_COLUMNS.length - 1 || busy === t.id}
                      aria-label={`Move “${t.title}” forward`}
                      onClick={() => void move(t, TASK_COLUMNS[colIndex + 1].status)}>
                      Move →
                    </button>
                  </div>
                </article>
              ))}
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
