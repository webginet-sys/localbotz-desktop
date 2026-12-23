import { useCallback, useEffect, useMemo, useState } from "react";
import {
  reminders, SNOOZE_PRESETS, REPEAT_OPTIONS, LINKED_TYPES,
  type Reminder, type ReminderSettings, type SnoozePreset,
} from "../../lib/reminders";
import {
  OfficeHeader, State, Notice, Field, fmtDateTime, errText, dayKey,
  todayKey, PRIORITIES, PriorityPill,
} from "./shared";

/**
 * Reminders — quick-add in plain words, or the full form. Lists are
 * split into Overdue / Today / Upcoming / Done. Auto reminders come
 * from tasks, meetings and goals (switches below + "Sync now").
 * Webginet Team original.
 */

const EMPTY = {
  title: "", note: "", when: "", repeat: "none", priority: "normal",
  linked_type: "", linked_id: "", client: "",
};

/** Friendly labels for the settings switches we know about. Any extra
 * boolean switch the sidecar sends still gets a toggle (humanised). */
const SETTING_LABELS: Record<string, string> = {
  auto_tasks: "Remind me about tasks that are due",
  auto_meetings: "Remind me before meetings",
  auto_goals: "Remind me about goal due dates",
  auto_sales: "Remind me about sales follow-ups",
  auto_followups: "Remind me about client follow-ups",
  auto_invoices: "Remind me about unpaid invoices",
};
const KNOWN_AUTO = ["auto_tasks", "auto_meetings", "auto_goals"];
const SOUND_KEYS = ["sound_enabled", "sound", "play_sound"];

function humanise(key: string): string {
  const words = key.replace(/^auto_/, "").replace(/_/g, " ");
  return `Auto reminders: ${words}`;
}

/** ISO -> value for <input type="datetime-local"> (local time). */
function toLocalInput(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}` +
    `T${p(d.getHours())}:${p(d.getMinutes())}`;
}

type Section = { id: string; label: string; empty: string; items: Reminder[] };

export default function Reminders({ readOnly }: { readOnly: boolean }) {
  const [items, setItems] = useState<Reminder[]>([]);
  const [settings, setSettings] = useState<ReminderSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [quick, setQuick] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      // "all" should include done ones; merge "done" too, just in
      // case the sidecar keeps them out of "all". De-dupe by id.
      const [all, done] = await Promise.all([
        reminders.list("all"),
        reminders.list("done").catch(() => [] as Reminder[]),
      ]);
      const byId = new Map<string, Reminder>();
      for (const r of [...all, ...done]) if (r.id) byId.set(r.id, r);
      setItems([...byId.values()]);
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load reminders."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    reminders.settings()
      .then(setSettings)
      .catch(() => setSettings(null)); // switches just stay hidden
  }, []);

  const sections = useMemo<Section[]>(() => {
    const today = todayKey();
    const byTime = (a: Reminder, b: Reminder) =>
      (a.remind_at ?? "9999").localeCompare(b.remind_at ?? "9999");
    const open = items.filter((r) => !r.done);
    return [
      {
        id: "overdue", label: "Overdue",
        empty: "Nothing overdue. Good.",
        items: open.filter((r) => dayKey(r.remind_at) && dayKey(r.remind_at) < today).sort(byTime),
      },
      {
        id: "today", label: "Today",
        empty: "Nothing due today.",
        items: open.filter((r) => dayKey(r.remind_at) === today).sort(byTime),
      },
      {
        id: "upcoming", label: "Upcoming",
        empty: "Nothing coming up yet.",
        items: open.filter((r) => !dayKey(r.remind_at) || dayKey(r.remind_at) > today).sort(byTime),
      },
      {
        id: "done", label: "Done",
        empty: "Nothing finished yet.",
        items: items.filter((r) => r.done).sort(byTime).reverse(),
      },
    ];
  }, [items]);

  async function act(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key); setNotice("");
    try { await fn(); setNotice(ok); await refresh(); }
    catch (e) { setNotice(errText(e, "Something went wrong.")); }
    finally { setBusy(""); }
  }

  async function quickAdd() {
    const text = quick.trim();
    if (!text) { setNotice("Type your reminder first, in plain words."); return; }
    setBusy("quick"); setNotice("");
    try {
      const made = await reminders.quickAdd(text);
      setQuick("");
      setNotice(made.remind_at
        ? `Reminder set: “${made.title}” — ${fmtDateTime(made.remind_at)}.`
        : `Reminder set: “${made.title}”.`);
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not understand that. Try the form below."));
    } finally { setBusy(""); }
  }

  function startEdit(r: Reminder) {
    setEditingId(r.id); setShowForm(true);
    setForm({
      title: r.title, note: r.note, when: toLocalInput(r.remind_at),
      repeat: r.repeat || "none", priority: r.priority || "normal",
      linked_type: r.linked_type, linked_id: r.linked_id, client: r.client,
    });
  }

  async function save() {
    if (!form.title.trim()) { setNotice("Give the reminder a title first."); return; }
    if (!form.when) { setNotice("Pick a date and time for the reminder."); return; }
    const when = new Date(form.when);
    if (Number.isNaN(when.getTime())) { setNotice("That date and time does not look right."); return; }
    setBusy("save"); setNotice("");
    const input = {
      title: form.title, note: form.note, remind_at: when.toISOString(),
      repeat: form.repeat, priority: form.priority,
      linked_type: form.linked_type, linked_id: form.linked_id.trim(),
      client: form.client.trim(),
    };
    try {
      if (editingId) await reminders.update(editingId, input);
      else await reminders.create(input);
      setForm(EMPTY); setEditingId(null); setShowForm(false);
      setNotice(editingId ? "Reminder saved." : "Reminder added.");
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not save the reminder."));
    } finally { setBusy(""); }
  }

  async function toggleSetting(key: string, value: boolean) {
    if (!settings) return;
    const next = { ...settings, [key]: value };
    setSettings(next); // show the switch move straight away
    try {
      setSettings(await reminders.saveSettings(next));
    } catch (e) {
      setSettings(settings); // put it back — it did not save
      setNotice(errText(e, "Could not save that setting."));
    }
  }

  const autoKeys = useMemo(() => {
    if (!settings) return [];
    const extra = Object.keys(settings).filter(
      (k) => typeof settings[k] === "boolean" &&
        !KNOWN_AUTO.includes(k) && !SOUND_KEYS.includes(k),
    );
    return [...KNOWN_AUTO, ...extra];
  }, [settings]);

  const inDesktopApp =
    typeof window !== "undefined" && Boolean(window.__TAURI__);

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Reminders"
        sub="LocalBotz will nudge you at the right time — nothing leaves this computer."
        action={
          <button className="btn-primary" disabled={readOnly}
            onClick={() => { setShowForm((s) => !s); setEditingId(null); setForm(EMPTY); }}>
            {showForm ? "Close" : "Add a reminder"}
          </button>
        }
      />
      {readOnly && (
        <p className="card !py-2 text-sm" role="status">
          Your licence is in read-only mode, so reminders can be seen but not changed.
        </p>
      )}
      <Notice text={notice} />

      {/* Quick add, in plain words */}
      <section className="card space-y-2">
        <h2 className="section-title">Quick add</h2>
        <p className="text-sm" style={{ color: "var(--muted)" }}>
          Type it like you would say it. For example: “remind me tomorrow
          10am to call client”, or “in 2 hours send the quotation”.
        </p>
        <div className="flex flex-wrap gap-2">
          <input className="input min-w-64 flex-1" value={quick} disabled={readOnly}
            placeholder="Remind me tomorrow 10am to call client"
            aria-label="Quick reminder, in plain words"
            onChange={(e) => setQuick(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") void quickAdd(); }} />
          <button className="btn-primary" disabled={readOnly || busy === "quick"}
            onClick={() => void quickAdd()}>
            {busy === "quick" ? "Adding…" : "Add"}
          </button>
        </div>
      </section>

      {/* Full form */}
      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">{editingId ? "Edit reminder" : "Add a reminder"}</h2>
          <Field label="Title">
            <input className="input" value={form.title} disabled={readOnly}
              placeholder="e.g. Call the client about the quotation"
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </Field>
          <Field label="Note (optional)">
            <textarea className="input" rows={2} value={form.note} disabled={readOnly}
              onChange={(e) => setForm({ ...form, note: e.target.value })} />
          </Field>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <Field label="Date and time">
              <input className="input" type="datetime-local" value={form.when}
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, when: e.target.value })} />
            </Field>
            <Field label="Repeat">
              <select className="input" value={form.repeat} disabled={readOnly}
                onChange={(e) => setForm({ ...form, repeat: e.target.value })}>
                {REPEAT_OPTIONS.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                {!REPEAT_OPTIONS.some((o) => o.id === form.repeat) && (
                  <option value={form.repeat}>{form.repeat}</option>
                )}
              </select>
            </Field>
            <Field label="Priority">
              <select className="input" value={form.priority} disabled={readOnly}
                onChange={(e) => setForm({ ...form, priority: e.target.value })}>
                {PRIORITIES.map((p) => <option key={p}>{p}</option>)}
              </select>
            </Field>
            <Field label="Client (optional)">
              <input className="input" value={form.client} disabled={readOnly}
                onChange={(e) => setForm({ ...form, client: e.target.value })} />
            </Field>
            <Field label="Linked to (optional)">
              <select className="input" value={form.linked_type} disabled={readOnly}
                onChange={(e) => setForm({ ...form, linked_type: e.target.value })}>
                {LINKED_TYPES.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
                {form.linked_type && !LINKED_TYPES.some((o) => o.id === form.linked_type) && (
                  <option value={form.linked_type}>{form.linked_type}</option>
                )}
              </select>
            </Field>
            <Field label="Linked ID (optional)">
              <input className="input" value={form.linked_id} disabled={readOnly}
                placeholder="ID of that task / meeting / goal"
                onChange={(e) => setForm({ ...form, linked_id: e.target.value })} />
            </Field>
          </div>
          <div className="flex gap-2">
            <button className="btn-primary" disabled={readOnly || busy === "save"}
              onClick={() => void save()}>
              {busy === "save" ? "Saving…" : editingId ? "Save reminder" : "Add reminder"}
            </button>
            <button className="btn-ghost" onClick={() => {
              setShowForm(false); setEditingId(null); setForm(EMPTY);
            }}>Cancel</button>
          </div>
        </section>
      )}

      <State loading={loading} error={error} empty={!loading && !error && items.length === 0}
        emptyText="No reminders yet. Add your first one above — quick add is the easy way."
        onRetry={() => void refresh()} />

      {/* Overdue / Today / Upcoming / Done */}
      {!loading && !error && items.length > 0 && sections.map((s) => (
        <section key={s.id} className="space-y-2">
          <h2 className="section-title">{s.label} ({s.items.length})</h2>
          {s.items.length === 0 ? (
            <p className="card !py-2 text-sm" style={{ color: "var(--muted)" }}>{s.empty}</p>
          ) : s.items.map((r) => {
            const dueNow = !r.done && r.remind_at &&
              new Date(r.remind_at).getTime() <= Date.now();
            return (
              <article key={r.id} className="card flex flex-wrap items-start gap-3 !py-3">
                <input type="checkbox" className="mt-1" checked={r.done}
                  disabled={readOnly || busy === r.id}
                  aria-label={`Mark “${r.title}” done`}
                  onChange={(e) => void act(r.id,
                    () => reminders.setDone(r.id, e.target.checked),
                    e.target.checked ? "Done. Nice work!" : "Reminder re-opened.")} />
                <div className="min-w-48 flex-1">
                  <p className="font-semibold"
                    style={r.done ? { textDecoration: "line-through" } : undefined}>
                    {r.title}
                  </p>
                  {r.note && <p className="text-sm" style={{ color: "var(--muted)" }}>{r.note}</p>}
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    {r.remind_at ? fmtDateTime(r.remind_at) : "No time set"}
                    {r.client ? ` · Client: ${r.client}` : ""}
                    {r.linked_type ? ` · Linked: ${r.linked_type}${r.linked_id ? ` ${r.linked_id}` : ""}` : ""}
                    {r.snoozed_until && !r.done ? ` · Snoozed until ${fmtDateTime(r.snoozed_until)}` : ""}
                  </p>
                </div>
                {dueNow && <span className="pill bad">due now</span>}
                {r.source === "auto" && <span className="pill">auto</span>}
                {r.repeat && r.repeat !== "none" && <span className="pill">↻ {r.repeat}</span>}
                <PriorityPill priority={r.priority} />
                {!r.done && (
                  <span className="flex gap-1" aria-label={`Snooze “${r.title}”`}>
                    {SNOOZE_PRESETS.map((p) => (
                      <button key={p.id} className="btn-ghost !px-2 !py-1 text-xs"
                        disabled={readOnly || busy === r.id}
                        title={`Snooze for ${p.label.toLowerCase()}`}
                        onClick={() => void act(r.id,
                          () => reminders.snooze(r.id, p.id as SnoozePreset),
                          `Snoozed — ${p.label.toLowerCase()}.`)}>
                        {p.label}
                      </button>
                    ))}
                  </span>
                )}
                <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                  onClick={() => startEdit(r)}>Edit</button>
                <button className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                  disabled={readOnly || busy === r.id}
                  onClick={() => {
                    if (window.confirm(`Delete the reminder “${r.title}”?`))
                      void act(r.id, () => reminders.delete(r.id), "Reminder deleted.");
                  }}>
                  Delete
                </button>
              </article>
            );
          })}
        </section>
      ))}

      {/* Auto reminders + sound */}
      <section className="card space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="section-title">Auto reminders &amp; sound</h2>
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              LocalBotz can make reminders for you from your office work.
            </p>
          </div>
          <button className="btn-ghost" disabled={readOnly || busy === "sync"}
            onClick={() => {
              setBusy("sync"); setNotice("");
              reminders.syncAuto()
                .then(async (msg) => { setNotice(msg); await refresh(); })
                .catch((e: unknown) =>
                  setNotice(errText(e, "Could not sync auto reminders.")))
                .finally(() => setBusy(""));
            }}>
            {busy === "sync" ? "Syncing…" : "Sync auto reminders now"}
          </button>
        </div>
        {settings === null ? (
          <p className="text-sm" style={{ color: "var(--muted)" }}>
            Settings could not be loaded. Check the LocalBotz engine is running,
            then reload this page.
          </p>
        ) : (
          <div className="space-y-2">
            {autoKeys.map((key) => (
              <label key={key} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={Boolean(settings[key])}
                  disabled={readOnly}
                  onChange={(e) => void toggleSetting(key, e.target.checked)} />
                {SETTING_LABELS[key] ?? humanise(key)}
              </label>
            ))}
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={settings.sound_enabled}
                disabled={readOnly}
                onChange={(e) => void toggleSetting("sound_enabled", e.target.checked)} />
              Play a short sound when a reminder is due
            </label>
          </div>
        )}
        <p className="text-xs" style={{ color: "var(--muted)" }}>
          {inDesktopApp
            ? "Reminders pop up inside LocalBotz, and as a Windows notification " +
              "when Windows allows it. If you said no to Windows notifications, " +
              "you will only see them inside LocalBotz."
            : "You are using LocalBotz in a browser, so reminders only pop up " +
              "inside this page. Windows notifications need the LocalBotz desktop app."}
        </p>
      </section>
    </div>
  );
}
