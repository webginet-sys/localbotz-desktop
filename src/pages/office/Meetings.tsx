import { useCallback, useEffect, useMemo, useState } from "react";
import { office, type Meeting } from "../../lib/office";
import {
  OfficeHeader, State, Notice, Field, fmtDateTime, errText, downloadText,
} from "./shared";

/** Meetings — plan, take notes, turn action items into tasks and
 * download minutes. Webginet Team original. */

const EMPTY = {
  title: "", starts_at: "", ends_at: "", location: "", attendees: "",
  agenda: "", notes: "", reminder_minutes: "15", client: "", goal_id: "",
  action_items: "",
};

function localInput(v: string | null): string {
  if (!v) return "";
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return v.slice(0, 16);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

export default function Meetings({ readOnly }: { readOnly: boolean }) {
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY);
  const [openId, setOpenId] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setMeetings(await office.listMeetings());
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load meetings."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const sorted = useMemo(
    () => [...meetings].sort((a, b) =>
      (a.starts_at ?? "9999").localeCompare(b.starts_at ?? "9999")),
    [meetings],
  );

  function startEdit(m: Meeting) {
    setEditingId(m.id); setShowForm(true);
    setForm({
      title: m.title, starts_at: localInput(m.starts_at), ends_at: localInput(m.ends_at),
      location: m.location, attendees: m.attendees.join(", "), agenda: m.agenda,
      notes: m.notes,
      reminder_minutes: m.reminder_minutes === null ? "" : String(m.reminder_minutes),
      client: m.client, goal_id: m.goal_id ?? "",
      action_items: m.action_items.map((a) => a.text).join("\n"),
    });
  }

  async function save() {
    if (!form.title.trim()) { setNotice("Give the meeting a title first."); return; }
    setBusy("save"); setNotice("");
    const body = {
      title: form.title.trim(),
      starts_at: form.starts_at || null,
      ends_at: form.ends_at || null,
      location: form.location,
      attendees: form.attendees.split(/[,;\n]/).map((s) => s.trim()).filter(Boolean),
      agenda: form.agenda, notes: form.notes,
      reminder_minutes: form.reminder_minutes === "" ? null : Number(form.reminder_minutes),
      client: form.client, goal_id: form.goal_id || null,
      action_items: form.action_items.split("\n").map((s) => s.trim()).filter(Boolean)
        .map((text) => ({ text })),
    };
    try {
      if (editingId) await office.updateMeeting(editingId, body);
      else await office.createMeeting(body);
      setForm(EMPTY); setEditingId(null); setShowForm(false);
      setNotice(editingId ? "Meeting saved." : "Meeting added.");
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not save the meeting."));
    } finally { setBusy(""); }
  }

  async function act(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key); setNotice("");
    try { await fn(); setNotice(ok); await refresh(); }
    catch (e) { setNotice(errText(e, "Something went wrong.")); }
    finally { setBusy(""); }
  }

  async function exportMinutes(m: Meeting) {
    setBusy(`minutes-${m.id}`); setNotice("");
    try {
      const r = await office.minutes(m.id);
      const fallback = [
        `# ${m.title}`, "",
        m.starts_at ? `When: ${fmtDateTime(m.starts_at)}` : "",
        m.attendees.length ? `Attendees: ${m.attendees.join(", ")}` : "",
        "", "## Agenda", m.agenda || "—", "", "## Notes", m.notes || "—", "",
        "## Action items",
        ...(m.action_items.length ? m.action_items.map((a) => `- [ ] ${a.text}`) : ["—"]),
      ].join("\n");
      downloadText(r.filename || "meeting-minutes.md", r.markdown || fallback, "text/markdown");
      setNotice("Minutes downloaded.");
    } catch (e) {
      setNotice(errText(e, "Could not export the minutes."));
    } finally { setBusy(""); }
  }

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Meetings"
        sub="Plan meetings, keep notes and turn action items into tasks."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => { setShowForm((s) => !s); setEditingId(null); setForm(EMPTY); }}>
            {showForm ? "Close" : "Add a meeting"}
          </button>
        }
      />
      <Notice text={notice} />

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">{editingId ? "Edit meeting" : "Add a meeting"}</h2>
          <Field label="Title">
            <input className="input" value={form.title} disabled={readOnly}
              placeholder="e.g. Weekly sales review"
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="Starts">
              <input className="input" type="datetime-local" value={form.starts_at}
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, starts_at: e.target.value })} />
            </Field>
            <Field label="Ends">
              <input className="input" type="datetime-local" value={form.ends_at}
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, ends_at: e.target.value })} />
            </Field>
            <Field label="Remind me (minutes before)">
              <input className="input" type="number" min="0" value={form.reminder_minutes}
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, reminder_minutes: e.target.value })} />
            </Field>
            <Field label="Location">
              <input className="input" value={form.location} disabled={readOnly}
                placeholder="Office, or a meeting link"
                onChange={(e) => setForm({ ...form, location: e.target.value })} />
            </Field>
            <Field label="Client">
              <input className="input" value={form.client} disabled={readOnly}
                onChange={(e) => setForm({ ...form, client: e.target.value })} />
            </Field>
            <Field label="Linked goal ID (optional)">
              <input className="input" value={form.goal_id} disabled={readOnly}
                onChange={(e) => setForm({ ...form, goal_id: e.target.value })} />
            </Field>
          </div>
          <Field label="Attendees (separate names with commas)">
            <input className="input" value={form.attendees} disabled={readOnly}
              placeholder="David, Sara, Ahmed"
              onChange={(e) => setForm({ ...form, attendees: e.target.value })} />
          </Field>
          <Field label="Agenda">
            <textarea className="input" rows={3} value={form.agenda} disabled={readOnly}
              placeholder="What will you talk about?"
              onChange={(e) => setForm({ ...form, agenda: e.target.value })} />
          </Field>
          <Field label="Notes">
            <textarea className="input" rows={3} value={form.notes} disabled={readOnly}
              placeholder="Notes from the meeting"
              onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </Field>
          <Field label="Action items (one per line)">
            <textarea className="input" rows={3} value={form.action_items} disabled={readOnly}
              placeholder={"Send the quotation\nCall the client on Monday"}
              onChange={(e) => setForm({ ...form, action_items: e.target.value })} />
          </Field>
          <div className="flex gap-2">
            <button className="btn-primary" disabled={readOnly || busy === "save"}
              onClick={() => void save()}>
              {busy === "save" ? "Saving…" : editingId ? "Save meeting" : "Add meeting"}
            </button>
            <button className="btn-ghost" onClick={() => {
              setShowForm(false); setEditingId(null); setForm(EMPTY);
            }}>Cancel</button>
          </div>
        </section>
      )}

      <State loading={loading} error={error} empty={!sorted.length}
        emptyText="No meetings yet. Add your first meeting above."
        onRetry={() => void refresh()} />

      <section className="space-y-3">
        {sorted.map((m) => {
          const open = openId === m.id;
          return (
            <article key={m.id} className="card space-y-2">
              <div className="flex flex-wrap items-start gap-3">
                <button className="min-w-48 flex-1 text-left"
                  onClick={() => setOpenId(open ? null : m.id)}>
                  <span className="font-semibold">{m.title}</span>
                  <span className="block text-sm" style={{ color: "var(--muted)" }}>
                    {m.starts_at ? fmtDateTime(m.starts_at) : "No date set"}
                    {m.location ? ` · ${m.location}` : ""}
                    {m.attendees.length ? ` · ${m.attendees.join(", ")}` : ""}
                  </span>
                </button>
                {m.reminder_minutes !== null && (
                  <span className="pill">reminder {m.reminder_minutes} min before</span>
                )}
                <button className="btn-ghost !py-1.5 text-sm"
                  onClick={() => setOpenId(open ? null : m.id)}>
                  {open ? "Hide" : "Open"}
                </button>
              </div>

              {open && (
                <div className="space-y-3">
                  {m.agenda && (
                    <div><h3 className="section-title">Agenda</h3>
                      <p className="whitespace-pre-wrap text-sm">{m.agenda}</p></div>
                  )}
                  {m.notes && (
                    <div><h3 className="section-title">Notes</h3>
                      <p className="whitespace-pre-wrap text-sm">{m.notes}</p></div>
                  )}
                  <div>
                    <h3 className="section-title">Action items</h3>
                    {m.action_items.length === 0
                      ? <p className="text-sm" style={{ color: "var(--muted)" }}>
                          No action items. Edit the meeting to add some.
                        </p>
                      : (
                        <ul className="space-y-1">
                          {m.action_items.map((a, i) => (
                            <li key={a.id ?? i} className="flex flex-wrap items-center gap-2 text-sm">
                              <span className="flex-1">{a.text}
                                {a.assignee ? ` — ${a.assignee}` : ""}
                              </span>
                              {a.task_id
                                ? <span className="pill">task created</span>
                                : (
                                  <button className="btn-ghost !py-1 text-xs"
                                    disabled={readOnly || busy === `action-${m.id}-${i}`}
                                    onClick={() => void act(`action-${m.id}-${i}`,
                                      () => office.actionToTask(m.id, a),
                                      "Task created from the action item.")}>
                                    Create task
                                  </button>
                                )}
                            </li>
                          ))}
                        </ul>
                      )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                      onClick={() => startEdit(m)}>Edit</button>
                    <button className="btn-ghost !py-1.5 text-sm"
                      disabled={busy === `minutes-${m.id}`}
                      onClick={() => void exportMinutes(m)}>
                      {busy === `minutes-${m.id}` ? "Preparing…" : "Download minutes (.md)"}
                    </button>
                    <button className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                      disabled={readOnly || busy === m.id}
                      onClick={() => void act(m.id, () => office.deleteMeeting(m.id),
                        "Meeting deleted.")}>
                      Delete
                    </button>
                  </div>
                </div>
              )}
            </article>
          );
        })}
      </section>
    </div>
  );
}
