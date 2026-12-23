import { useCallback, useEffect, useState } from "react";
import { office, GOAL_CATEGORIES, type Goal } from "../../lib/office";
import Markdown from "../../components/Markdown";
import {
  OfficeHeader, State, Notice, Field, ProgressBar, fmtDate, errText, isOverdue,
} from "./shared";
import { LabelBar, LabelChips, useLabels }
  from "../../components/Labels";

/** Goals — track what the team is working towards. The checkbox marks
 * a goal as tracked on the Office dashboard. Webginet Team original. */

const EMPTY = {
  title: "", description: "", category: "Sales", owner: "",
  space: "", project: "", due_date: "", status_note: "",
};

export default function Goals({ readOnly }: { readOnly: boolean }) {
  const [goals, setGoals] = useState<Goal[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState(EMPTY);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [showArchived, setShowArchived] = useState(false);
  const [milestoneTitle, setMilestoneTitle] = useState("");
  const [plan, setPlan] = useState("");
  const [planMilestones, setPlanMilestones] = useState<string[]>([]);
  const goalLabels = useLabels("task", "goal");
  const [checkedGoals, setCheckedGoals] = useState<string[]>([]);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setGoals(await office.listGoals());
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load goals."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const visible = goals.filter((g) =>
    (showArchived || g.status !== "archived")
    && goalLabels.matches(g.id));
  const selected = goals.find((g) => g.id === selectedId) ?? null;

  async function run(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key); setNotice("");
    try {
      await fn();
      setNotice(ok);
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Something went wrong. Please try again."));
    } finally { setBusy(""); }
  }

  async function create() {
    if (!form.title.trim()) { setNotice("Give the goal a title first."); return; }
    await run("create", async () => {
      const g = await office.createGoal({
        ...form, title: form.title.trim(), due_date: form.due_date || null, tracking: true,
      });
      setForm(EMPTY); setShowForm(false);
      if (g.id) setSelectedId(g.id);
    }, "Goal created.");
  }

  async function draftPlan(goal: Goal) {
    setBusy("plan"); setNotice(""); setPlan(""); setPlanMilestones([]);
    try {
      const r = await office.planGoal(goal.id);
      setPlan(r.plan || "The agent did not return a plan. Try again in a moment.");
      setPlanMilestones(r.milestones);
    } catch (e) {
      setNotice(errText(e, "Could not draft a plan. Is a model loaded?"));
    } finally { setBusy(""); }
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Goals"
        sub="What your team is working towards. Tick a goal to track it on the Office dashboard."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => setShowForm((s) => !s)}>
            {showForm ? "Close" : "Create a goal"}
          </button>
        }
      />
      <Notice text={notice} />

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">Create a goal</h2>
          <div>
            <span className="label">What kind of goal is this?</span>
            <div className="flex flex-wrap gap-2">
              {GOAL_CATEGORIES.map((c) => (
                <button key={c} type="button" disabled={readOnly}
                  className={form.category === c ? "btn-primary !py-1.5 text-sm" : "btn-ghost !py-1.5 text-sm"}
                  onClick={() => setForm({ ...form, category: c })}>
                  {c}
                </button>
              ))}
            </div>
          </div>
          <Field label="Goal title">
            <input className="input" value={form.title} disabled={readOnly}
              placeholder="e.g. Reach 50 new clients this quarter"
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </Field>
          <Field label="Details (optional)">
            <textarea className="input" rows={2} value={form.description} disabled={readOnly}
              onChange={(e) => setForm({ ...form, description: e.target.value })} />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Field label="Owner">
              <input className="input" value={form.owner} disabled={readOnly}
                onChange={(e) => setForm({ ...form, owner: e.target.value })} />
            </Field>
            <Field label="Due date">
              <input className="input" type="date" value={form.due_date} disabled={readOnly}
                onChange={(e) => setForm({ ...form, due_date: e.target.value })} />
            </Field>
            <Field label="Space">
              <input className="input" value={form.space} disabled={readOnly}
                placeholder="Optional"
                onChange={(e) => setForm({ ...form, space: e.target.value })} />
            </Field>
            <Field label="Project">
              <input className="input" value={form.project} disabled={readOnly}
                placeholder="Optional"
                onChange={(e) => setForm({ ...form, project: e.target.value })} />
            </Field>
          </div>
          <Field label="Status note (optional)">
            <input className="input" value={form.status_note} disabled={readOnly}
              placeholder="e.g. On track — 12 clients signed so far"
              onChange={(e) => setForm({ ...form, status_note: e.target.value })} />
          </Field>
          <button className="btn-primary" disabled={readOnly || busy === "create"}
            onClick={() => void create()}>
            {busy === "create" ? "Creating…" : "Create goal"}
          </button>
        </section>
      )}

      <LabelBar kind="task" entityType="goal"
        labels={goalLabels.labels}
        filterId={goalLabels.filterId}
        onFilter={goalLabels.setFilterId}
        selectedIds={checkedGoals} readOnly={readOnly}
        noun="goals"
        onChanged={(msg) => {
          setNotice(msg);
          void goalLabels.reloadLabels();
        }} />
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={showArchived}
          onChange={(e) => setShowArchived(e.target.checked)} />
        Show archived goals
      </label>

      <State loading={loading} error={error} empty={!visible.length}
        emptyText="No goals yet. Create your first goal above."
        onRetry={() => void refresh()} />

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <section className="space-y-3">
          {visible.map((g) => (
            <article key={g.id} className="card space-y-2"
              style={selectedId === g.id ? { outline: "2px solid var(--accent)" } : undefined}>
              <div className="flex items-start gap-3">
                <input type="checkbox" className="mt-1"
                  checked={checkedGoals.includes(g.id)}
                  aria-label={`Select “${g.title}” for bulk labelling`}
                  onChange={(e) => setCheckedGoals((prev) =>
                    e.target.checked
                      ? [...new Set([...prev, g.id])]
                      : prev.filter((id) => id !== g.id))} />
                <input type="checkbox" className="mt-1" checked={g.tracking}
                  disabled={readOnly || busy === `track-${g.id}`}
                  aria-label={`Track “${g.title}” on the dashboard`}
                  onChange={(e) => void run(`track-${g.id}`,
                    () => office.updateGoal(g.id, { tracking: e.target.checked }),
                    e.target.checked ? "Goal is being tracked." : "Goal is no longer tracked.")} />
                <button className="flex-1 text-left" onClick={() => {
                  setSelectedId(g.id); setPlan(""); setPlanMilestones([]);
                }}>
                  <span className="font-semibold">{g.title}</span>
                  {g.status_note && (
                    <span className="block text-sm" style={{ color: "var(--muted)" }}>
                      {g.status_note}
                    </span>
                  )}
                </button>
                <span className={g.status === "completed" ? "pill" : g.status === "archived" ? "pill warn" : "pill"}>
                  {g.status}
                </span>
              </div>
              <LabelChips labels={
                goalLabels.assignments[g.id] ?? []} />
              <ProgressBar value={g.progress} />
              <p className="text-xs" style={{ color: "var(--muted)" }}>
                {g.category}
                {g.owner ? ` · Owner: ${g.owner}` : ""}
                {g.due_date ? ` · Due ${fmtDate(g.due_date)}` : ""}
                {isOverdue(g.due_date, g.status === "completed") ? " · Overdue" : ""}
                {g.space ? ` · Space: ${g.space}` : ""}
                {g.project ? ` · Project: ${g.project}` : ""}
              </p>
            </article>
          ))}
        </section>

        {selected && (
          <section className="card space-y-4">
            <div>
              <h2 className="section-title">{selected.title}</h2>
              {selected.description && <p className="text-sm">{selected.description}</p>}
              <div className="mt-2"><ProgressBar value={selected.progress} /></div>
              <p className="mt-1 text-xs" style={{ color: "var(--muted)" }}>
                {selected.category}
                {selected.owner ? ` · Owner: ${selected.owner}` : ""}
                {selected.due_date ? ` · Due ${fmtDate(selected.due_date)}` : ""}
                {selected.space ? ` · Space: ${selected.space}` : ""}
                {selected.project ? ` · Project: ${selected.project}` : ""}
              </p>
            </div>

            <div className="flex flex-wrap gap-2">
              <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || busy === "plan"}
                onClick={() => void draftPlan(selected)}>
                {busy === "plan" ? "Drafting…" : "Agent help: draft a plan"}
              </button>
              {selected.status !== "completed" && (
                <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || !!busy}
                  onClick={() => void run("complete", () => office.completeGoal(selected.id),
                    "Goal marked complete. Well done!")}>
                  Mark complete
                </button>
              )}
              {selected.status !== "archived" && (
                <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || !!busy}
                  onClick={() => void run("archive", () => office.archiveGoal(selected.id),
                    "Goal archived.")}>
                  Archive
                </button>
              )}
              <button className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                disabled={readOnly || !!busy}
                onClick={() => void run("delete", async () => {
                  await office.deleteGoal(selected.id); setSelectedId(null);
                }, "Goal deleted.")}>
                Delete
              </button>
            </div>

            {plan && (
              <div className="space-y-2 rounded-lg p-3" style={{ background: "var(--accent-soft)" }}>
                <h3 className="section-title">Draft plan</h3>
                <div className="text-sm"><Markdown text={plan} /></div>
                {planMilestones.length > 0 && (
                  <>
                    <p className="text-sm font-semibold">Suggested milestones</p>
                    <ul className="list-disc space-y-1 pl-5 text-sm">
                      {planMilestones.map((m) => <li key={m}>{m}</li>)}
                    </ul>
                    <button className="btn-primary !py-1.5 text-sm" disabled={readOnly || !!busy}
                      onClick={() => void run("plan-ms", async () => {
                        for (const m of planMilestones) await office.addMilestone(selected.id, m);
                        setPlanMilestones([]);
                      }, "Milestones added to the goal.")}>
                      Add these as milestones
                    </button>
                  </>
                )}
              </div>
            )}

            <div>
              <h3 className="section-title">Milestones</h3>
              {selected.milestones.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>No milestones yet.</p>
                : (
                  <ul className="space-y-1">
                    {selected.milestones.map((m) => (
                      <li key={m.id} className="flex items-center gap-2 text-sm">
                        <input type="checkbox" checked={m.done} disabled={readOnly || !!busy}
                          aria-label={`Mark milestone “${m.title}” done`}
                          onChange={(e) => void run(`ms-${m.id}`,
                            () => office.toggleMilestone(selected.id, m.id, e.target.checked),
                            "Milestone updated.")} />
                        <span style={m.done ? { textDecoration: "line-through" } : undefined}>
                          {m.title}
                        </span>
                        {m.due_date && (
                          <span className="text-xs" style={{ color: "var(--muted)" }}>
                            due {fmtDate(m.due_date)}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              <div className="mt-2 flex gap-2">
                <input className="input" value={milestoneTitle} disabled={readOnly}
                  placeholder="New milestone"
                  onChange={(e) => setMilestoneTitle(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && milestoneTitle.trim()) {
                      void run("ms-add", async () => {
                        await office.addMilestone(selected.id, milestoneTitle.trim());
                        setMilestoneTitle("");
                      }, "Milestone added.");
                    }
                  }} />
                <button className="btn-ghost shrink-0 !py-1.5 text-sm"
                  disabled={readOnly || !!busy || !milestoneTitle.trim()}
                  onClick={() => void run("ms-add", async () => {
                    await office.addMilestone(selected.id, milestoneTitle.trim());
                    setMilestoneTitle("");
                  }, "Milestone added.")}>
                  Add
                </button>
              </div>
            </div>

            <div>
              <h3 className="section-title">Linked tasks</h3>
              {selected.tasks.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>
                    No tasks linked yet. Link a task to this goal from the Tasks page.
                  </p>
                : (
                  <ul className="space-y-1 text-sm">
                    {selected.tasks.map((t) => (
                      <li key={t.id} className="flex flex-wrap gap-2">
                        <span>{t.title}</span>
                        <span className="pill">{t.status.replace("_", " ")}</span>
                        {t.due_date && <span style={{ color: "var(--muted)" }}>due {fmtDate(t.due_date)}</span>}
                      </li>
                    ))}
                  </ul>
                )}
            </div>

            <div>
              <h3 className="section-title">Activity</h3>
              {selected.activity.length === 0
                ? <p className="text-sm" style={{ color: "var(--muted)" }}>Nothing yet.</p>
                : (
                  <ul className="space-y-1 text-sm">
                    {selected.activity.map((a, i) => (
                      <li key={a.id ?? i}>
                        {a.text}
                        {a.created_at && (
                          <span style={{ color: "var(--muted)" }}> · {fmtDate(a.created_at)}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
