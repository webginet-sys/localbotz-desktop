import { useCallback, useEffect, useMemo, useState } from "react";
import {
  downloadText, fileToBase64Raw, track,
  type AskResult, type BreakdownSlice, type Proposal,
  type SeriesPoint, type TrackAnalytics, type TrackDashboard,
  type TrackEntry, type Tracker, type TrackerField,
} from "../lib/track";

type Tab = "today" | "trackers" | "analytics" | "ask";
const TABS: { id: Tab; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "trackers", label: "Trackers" },
  { id: "analytics", label: "Analytics" },
  { id: "ask", label: "Ask AI" },
];
type Act = (fn: () => Promise<string>) => Promise<void>;

const todayStr = () => {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
};
const fmt = (n: number | null | undefined) =>
  n === null || n === undefined || Number.isNaN(n)
    ? "—"
    : Number.isInteger(n) ? String(n) : n.toFixed(1);
const errMsg = (e: unknown) =>
  e instanceof Error ? e.message : String(e);
const PIE_COLORS = ["#0ea5e9", "#22c55e", "#f59e0b", "#ef4444",
  "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#64748b", "#84cc16"];

export default function Track({ readOnly }: { readOnly?: boolean }) {
  const [tab, setTab] = useState<Tab>("today");
  const [date, setDate] = useState(todayStr());
  const [dash, setDash] = useState<TrackDashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async (d = date) => {
    setLoading(true);
    try {
      setDash(await track.dashboard(d));
      setError("");
    } catch (e) {
      setError(errMsg(e));
    } finally { setLoading(false); }
  }, [date]);
  useEffect(() => { void refresh(); }, [refresh]);

  const act: Act = async (fn) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      await refresh();
    } catch (e) {
      setError(errMsg(e));
    } finally { setBusy(false); }
  };

  const trackers = dash?.trackers ?? [];
  const active = trackers.filter((t) => t.active !== false);

  return (
    <div>
      <h1 className="page-title">Life Tracking &amp; Analytics</h1>
      <p className="page-sub">
        Log habits, health, money, work and anything else — by typing,
        by photo, or by hand — then see trends and ask questions about
        your own data. Everything stays on this computer.
      </p>

      <div className="mt-4 flex flex-wrap items-center gap-1">
        {TABS.map((t) => (
          <button key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
        <input type="date" className="input ml-2" style={{ width: "auto" }}
          value={date} max={todayStr()}
          onChange={(e) => setDate(e.target.value || todayStr())} />
        <button className="btn-ghost" disabled={loading}
          onClick={() => void refresh()}>
          {loading ? "Loading…" : "Refresh"}
        </button>
      </div>

      {notice && <div className="card mt-4 border-emerald-300">{notice}</div>}
      {error && (
        <div className="card mt-4 border-red-300 text-red-700">
          {error}
          <div className="mt-1 text-sm">
            If the sidecar was just updated, restart LocalBotz so the
            tracking service is running, then Refresh.
          </div>
        </div>
      )}
      {readOnly && (
        <div className="card mt-4 border-amber-300 text-sm">
          Read-only mode: you can browse and analyse, but logging and
          editing are disabled until your licence is active again.
        </div>
      )}

      {dash?.feed_card && dash.feed_card.lines.length > 0 && (
        <section className="card mt-4">
          <h2 className="section-title" style={{ margin: 0 }}>
            {dash.feed_card.title}
          </h2>
          <ul className="mt-1 list-disc pl-5 text-sm">
            {dash.feed_card.lines.map((l, i) => <li key={i}>{l}</li>)}
          </ul>
        </section>
      )}

      <div className="mt-4">
        {loading && !dash ? (
          <div className="card text-sm text-gray-500">
            Loading your trackers…
          </div>
        ) : tab === "today" ? (
          <TodayTab dash={dash} trackers={active} date={date}
            busy={busy} readOnly={readOnly} act={act} />
        ) : tab === "trackers" ? (
          <TrackersTab trackers={trackers} busy={busy}
            readOnly={readOnly} act={act} setError={setError}
            setNotice={setNotice} />
        ) : tab === "analytics" ? (
          <AnalyticsTab trackers={trackers} readOnly={readOnly} />
        ) : (
          <AskTab />
        )}
      </div>

      <p className="mt-6 text-xs text-gray-500">
        🔒 Privacy: your tracking data is stored locally by the
        LocalBotz sidecar on this computer — it is not uploaded or
        shared. Photo estimates are sent only to the AI provider you
        configured (if any) and are never saved without your
        confirmation.{" "}
        {dash?.disclaimer ||
          "This is personal tracking for your own awareness, not " +
          "medical advice. For health concerns, talk to a qualified " +
          "professional."}
      </p>
    </div>
  );
}

/* ---------------- Today ---------------- */

function TodayTab({ dash, trackers, date, busy, readOnly, act }: {
  dash: TrackDashboard | null; trackers: Tracker[]; date: string;
  busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [quick, setQuick] = useState("");
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [hint, setHint] = useState("");
  const [preview, setPreview] = useState("");
  const [parsing, setParsing] = useState(false);
  const [localError, setLocalError] = useState("");

  const parse = async () => {
    if (!quick.trim()) return;
    setParsing(true); setLocalError("");
    try {
      const r = await track.quickParse(quick.trim());
      setProposal(r.proposal);
    } catch (e) { setLocalError(errMsg(e)); }
    finally { setParsing(false); }
  };

  const onPhoto = async (file: File | undefined) => {
    if (!file) return;
    setParsing(true); setLocalError("");
    try {
      const { base64, preview: url, mime } = await fileToBase64Raw(file);
      setPreview(url);
      const r = await track.vision(base64, mime, hint.trim());
      setProposal(r.proposal);
    } catch (e) { setLocalError(errMsg(e)); }
    finally { setParsing(false); }
  };

  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Quick log</h2>
        <p className="text-sm text-gray-500">
          Type it like you'd say it — “drank 500ml water”, “ran 5 km”,
          “spent 40 on groceries”, “slept 7.5 hours”. You'll confirm
          before anything is saved.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="input" style={{ flex: "1 1 320px" }}
            placeholder="What did you do?"
            value={quick} onChange={(e) => setQuick(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") void parse(); }} />
          <button className="btn-primary" disabled={parsing || !quick.trim()}
            onClick={() => void parse()}>
            {parsing ? "Understanding…" : "Parse"}
          </button>
        </div>
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label>
            <span className="label">…or log from a photo (meal, receipt…)</span>
            <input type="file" accept="image/*" className="input"
              disabled={parsing}
              onChange={(e) => void onPhoto(e.target.files?.[0])} />
          </label>
          <input className="input" style={{ width: 240 }}
            placeholder="Hint (optional) e.g. chicken rice lunch"
            value={hint} onChange={(e) => setHint(e.target.value)} />
          {preview && (
            <img src={preview} alt="Uploaded"
              className="h-16 rounded object-cover" />
          )}
        </div>
        <p className="mt-1 text-xs text-gray-500">
          Photo numbers are labelled estimates only — check and edit
          them before confirming.
        </p>
        {localError && (
          <div className="mt-2 text-sm text-red-700">{localError}</div>
        )}
        {proposal && (
          <ProposalCard proposal={proposal} trackers={trackers}
            busy={busy} readOnly={readOnly}
            onCancel={() => setProposal(null)}
            onConfirm={(p) => act(async () => {
              const r = await track.quickConfirm(p);
              setProposal(null); setQuick(""); setPreview("");
              return `Logged ${fmt(r.entry.value)} to ` +
                `${p.tracker_name || p.tracker_id}.`;
            })} />
        )}
      </section>

      {trackers.length === 0 ? (
        <div className="card text-sm text-gray-500">
          No active trackers yet — create one in the Trackers tab.
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {trackers.map((t) => (
            <TrackerCard key={t.id} tracker={t} date={date}
              stat={dash?.today?.[t.id]} busy={busy}
              readOnly={readOnly} act={act} />
          ))}
        </div>
      )}

      <EntriesList entries={dash?.entries ?? []} trackers={trackers}
        busy={busy} readOnly={readOnly} act={act} />
    </div>
  );
}

function ProposalCard({ proposal, trackers, busy, readOnly,
                        onConfirm, onCancel }: {
  proposal: Proposal; trackers: Tracker[]; busy: boolean;
  readOnly?: boolean;
  onConfirm: (p: Proposal) => Promise<void>; onCancel: () => void;
}) {
  const [p, setP] = useState<Proposal>(proposal);
  useEffect(() => setP(proposal), [proposal]);
  const est = p.estimates;
  const tracker = trackers.find((t) => t.id === p.tracker_id);
  return (
    <div className="mt-3 rounded border border-sky-300 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <strong>Confirm before saving</strong>
        {p.labelled_estimate && (
          <span className="pill warn">labelled estimate — not measured</span>
        )}
        {p.confidence !== null && p.confidence !== undefined && (
          <span className="text-xs text-gray-500">
            confidence {Math.round(
              p.confidence <= 1 ? p.confidence * 100 : p.confidence)}%
          </span>
        )}
        <span className="text-xs text-gray-500">source: {p.source}</span>
      </div>
      {p.raw_text && (
        <div className="mt-1 text-sm text-gray-500">“{p.raw_text}”</div>
      )}
      {est && (
        <div className="mt-2 grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
          {([["calories", "Calories"], ["protein_g", "Protein (g)"],
             ["carbs_g", "Carbs (g)"], ["fat_g", "Fat (g)"]] as const)
            .filter(([k]) => est[k] !== undefined)
            .map(([k, label]) => (
              <div key={k} className="rounded bg-gray-50 p-2 dark:bg-slate-800">
                <div className="text-xs text-gray-500">{label} (est.)</div>
                <div className="text-lg font-semibold">{fmt(est[k])}</div>
              </div>
            ))}
        </div>
      )}
      <div className="mt-3 grid gap-3 md:grid-cols-4">
        <label>
          <span className="label">Tracker</span>
          <select className="input" value={p.tracker_id}
            onChange={(e) => {
              const t = trackers.find((x) => x.id === e.target.value);
              setP({ ...p, tracker_id: e.target.value,
                     tracker_name: t?.name ?? e.target.value });
            }}>
            {!tracker && (
              <option value={p.tracker_id}>
                {p.tracker_name || p.tracker_id}
              </option>
            )}
            {trackers.map((t) => (
              <option key={t.id} value={t.id}>{t.icon} {t.name}</option>
            ))}
          </select>
        </label>
        <label>
          <span className="label">
            Value{tracker?.unit ? ` (${tracker.unit})` : ""}
          </span>
          <input type="number" step="any" className="input"
            value={p.value}
            onChange={(e) => setP({ ...p, value: Number(e.target.value) })} />
        </label>
        <label>
          <span className="label">Date</span>
          <input type="date" className="input" value={p.date}
            onChange={(e) => setP({ ...p, date: e.target.value })} />
        </label>
        <label>
          <span className="label">Note</span>
          <input className="input" value={p.note ?? ""}
            onChange={(e) => setP({ ...p, note: e.target.value })} />
        </label>
      </div>
      {Object.keys(p.fields ?? {}).length > 0 && (
        <div className="mt-2 text-sm text-gray-500">
          {Object.entries(p.fields).map(([k, v]) => (
            <span key={k} className="mr-3">{k}: {String(v)}</span>
          ))}
        </div>
      )}
      <div className="mt-3 flex gap-2">
        <button className="btn-primary" disabled={readOnly || busy}
          onClick={() => void onConfirm(p)}>✓ Confirm &amp; log</button>
        <button className="btn-ghost" disabled={busy} onClick={onCancel}>
          Discard
        </button>
      </div>
    </div>
  );
}

function TrackerCard({ tracker: t, stat, date, busy, readOnly, act }: {
  tracker: Tracker; date: string; busy: boolean; readOnly?: boolean;
  stat?: { total: number; count: number; goal: number | null;
           goal_pct: number | null; met: boolean; streak: number };
  act: Act;
}) {
  const [value, setValue] = useState("");
  const [note, setNote] = useState("");
  const [fields, setFields] = useState<Record<string, string>>({});
  const total = stat?.total ?? t.today_total ?? 0;
  const goal = stat?.goal ?? t.goal_daily;
  const pct = stat?.goal_pct ??
    (goal ? Math.min(100, (total / goal) * 100) : null);
  const streak = stat?.streak ?? t.streak ?? 0;

  const log = () => act(async () => {
    const v = Number(value);
    if (!value || Number.isNaN(v)) throw new Error("Enter a value first.");
    const parsed: Record<string, unknown> = {};
    for (const f of t.fields ?? []) {
      const raw = fields[f.key]?.trim();
      if (!raw) continue;
      parsed[f.key] = f.type === "number" && !Number.isNaN(Number(raw))
        ? Number(raw) : raw;
    }
    await track.log({ tracker_id: t.id, value: v, fields: parsed,
                      note, date });
    setValue(""); setNote(""); setFields({});
    return `Logged ${fmt(v)} ${t.unit} to ${t.name}.`;
  });

  return (
    <section className="card"
      style={{ borderTop: `4px solid ${t.color || "#0ea5e9"}` }}>
      <div className="flex items-start justify-between gap-2">
        <h3 className="font-semibold">{t.icon} {t.name}</h3>
        {streak > 0 && (
          <span className="pill" title="Day streak">🔥 {streak}d</span>
        )}
      </div>
      <div className="text-xs text-gray-500">
        {t.category}{t.builtin ? " · built-in" : " · custom"}
      </div>
      <div className="mt-2 text-2xl font-bold">
        {fmt(total)} <span className="text-sm font-normal">{t.unit}</span>
        {goal !== null && goal !== undefined && (
          <span className="text-sm font-normal text-gray-500">
            {" "}/ {fmt(goal)} {t.unit}
            {t.goal_direction === "at_most" ? " max" : ""} today
          </span>
        )}
      </div>
      {pct !== null && pct !== undefined && (
        <>
          <div className="mt-1 h-2 overflow-hidden rounded-full bg-gray-100">
            <div className="h-full"
              style={{ width: `${Math.max(0, Math.min(100, pct))}%`,
                       background: stat?.met ? "#22c55e"
                         : (t.color || "#0ea5e9") }} />
          </div>
          <div className="mt-1 text-xs text-gray-500">
            {fmt(pct)}% of goal{stat?.met ? " · goal met ✓" : ""}
            {stat ? ` · ${stat.count} entr${stat.count === 1 ? "y" : "ies"}` : ""}
          </div>
        </>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <input type="number" step="any" className="input"
          style={{ width: 110 }} placeholder={t.unit || "value"}
          value={value} onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") void log(); }} />
        {(t.fields ?? []).map((f) => (
          f.options && f.options.length > 0 ? (
            <select key={f.key} className="input" style={{ width: "auto" }}
              value={fields[f.key] ?? ""}
              onChange={(e) => setFields({ ...fields, [f.key]: e.target.value })}>
              <option value="">{f.label}</option>
              {f.options.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          ) : (
            <input key={f.key} className="input" style={{ width: 110 }}
              type={f.type === "number" ? "number" : "text"}
              step="any"
              placeholder={`${f.label}${f.unit ? ` (${f.unit})` : ""}`}
              value={fields[f.key] ?? ""}
              onChange={(e) => setFields({ ...fields, [f.key]: e.target.value })} />
          )
        ))}
        <input className="input" style={{ flex: "1 1 120px" }}
          placeholder="Note (optional)" value={note}
          onChange={(e) => setNote(e.target.value)} />
        <button className="btn-primary" disabled={readOnly || busy}
          onClick={() => void log()}>Log</button>
      </div>
    </section>
  );
}

function EntriesList({ entries, trackers, busy, readOnly, act }: {
  entries: TrackEntry[]; trackers: Tracker[]; busy: boolean;
  readOnly?: boolean; act: Act;
}) {
  const [editing, setEditing] = useState<string>("");
  const [editValue, setEditValue] = useState("");
  const [editNote, setEditNote] = useState("");
  const nameOf = (id: string) =>
    trackers.find((t) => t.id === id);
  return (
    <section className="card">
      <h2 className="section-title">Entries for this day</h2>
      {entries.length === 0 ? (
        <p className="text-sm text-gray-500">
          Nothing logged yet. Quick-log above, or use a tracker card.
        </p>
      ) : (
        <ul className="divide-y">
          {entries.map((e) => {
            const t = nameOf(e.tracker_id);
            return (
              <li key={e.id} className="flex flex-wrap items-center gap-2 py-2">
                <span>{t?.icon ?? "•"}</span>
                <strong>{t?.name ?? e.tracker_id}</strong>
                {editing === e.id ? (
                  <>
                    <input type="number" step="any" className="input"
                      style={{ width: 100 }} value={editValue}
                      onChange={(ev) => setEditValue(ev.target.value)} />
                    <input className="input" style={{ width: 180 }}
                      value={editNote}
                      onChange={(ev) => setEditNote(ev.target.value)} />
                    <button className="btn-primary" disabled={busy}
                      onClick={() => act(async () => {
                        await track.updateEntry(e.id, {
                          value: Number(editValue), note: editNote });
                        setEditing("");
                        return "Entry updated.";
                      })}>Save</button>
                    <button className="btn-ghost"
                      onClick={() => setEditing("")}>Cancel</button>
                  </>
                ) : (
                  <>
                    <span>{fmt(e.value)} {t?.unit ?? ""}</span>
                    {e.note && (
                      <span className="text-sm text-gray-500">{e.note}</span>
                    )}
                    {Object.entries(e.fields ?? {}).map(([k, v]) => (
                      <span key={k} className="text-xs text-gray-500">
                        {k}: {String(v)}
                      </span>
                    ))}
                    <span className="text-xs text-gray-400">
                      {e.time ?? ""} · {e.source}
                    </span>
                    <span className="ml-auto flex gap-1">
                      <button className="btn-ghost"
                        disabled={readOnly || busy}
                        onClick={() => {
                          setEditing(e.id);
                          setEditValue(String(e.value));
                          setEditNote(e.note ?? "");
                        }}>Edit</button>
                      <button className="btn-ghost"
                        disabled={readOnly || busy}
                        onClick={() => act(async () => {
                          await track.deleteEntry(e.id);
                          return "Entry deleted.";
                        })}>Delete</button>
                    </span>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/* ---------------- Trackers ---------------- */

function parseFields(spec: string): TrackerField[] {
  return spec.split(",").map((s) => s.trim()).filter(Boolean)
    .map((part) => {
      // "label", "label:number", "label:number:unit",
      // "label:select:opt1|opt2"
      const [label, type = "text", extra = ""] =
        part.split(":").map((x) => x.trim());
      const key = label.toLowerCase().replace(/[^a-z0-9]+/g, "_")
        .replace(/^_|_$/g, "") || "field";
      const field: TrackerField = { key, label, type };
      if (type === "select" && extra) field.options = extra.split("|");
      else if (extra) field.unit = extra;
      return field;
    });
}

function TrackersTab({ trackers, busy, readOnly, act,
                       setError, setNotice }: {
  trackers: Tracker[]; busy: boolean; readOnly?: boolean; act: Act;
  setError: (s: string) => void; setNotice: (s: string) => void;
}) {
  const [form, setForm] = useState({
    name: "", category: "custom", icon: "📌", color: "#0ea5e9",
    unit: "", goal_daily: "", goal_direction: "at_least", fields: "",
  });
  const set = (k: string, v: string) => setForm({ ...form, [k]: v });

  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Create a custom tracker</h2>
        <p className="text-sm text-gray-500">
          Track anything: pages read, sales calls, mood, cigarettes
          avoided… Extra fields are a comma list — e.g.
          “duration:number:min, place” or “mood:select:low|ok|great”.
        </p>
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          <label><span className="label">Name *</span>
            <input className="input" value={form.name}
              placeholder="e.g. Pages read"
              onChange={(e) => set("name", e.target.value)} /></label>
          <label><span className="label">Category</span>
            <input className="input" value={form.category}
              placeholder="health, money, work, custom…"
              onChange={(e) => set("category", e.target.value)} /></label>
          <label><span className="label">Unit</span>
            <input className="input" value={form.unit}
              placeholder="pages, km, ml, $, min…"
              onChange={(e) => set("unit", e.target.value)} /></label>
          <label><span className="label">Daily goal (optional)</span>
            <input type="number" step="any" className="input"
              value={form.goal_daily}
              onChange={(e) => set("goal_daily", e.target.value)} /></label>
          <label><span className="label">Goal direction</span>
            <select className="input" value={form.goal_direction}
              onChange={(e) => set("goal_direction", e.target.value)}>
              <option value="at_least">At least (reach it)</option>
              <option value="at_most">At most (stay under)</option>
            </select></label>
          <div className="flex gap-3">
            <label><span className="label">Icon</span>
              <input className="input" style={{ width: 70 }}
                value={form.icon}
                onChange={(e) => set("icon", e.target.value)} /></label>
            <label><span className="label">Color</span>
              <input type="color" className="input"
                style={{ width: 70, height: 38 }} value={form.color}
                onChange={(e) => set("color", e.target.value)} /></label>
          </div>
          <label className="md:col-span-3">
            <span className="label">Extra fields (comma list, optional)</span>
            <input className="input" value={form.fields}
              placeholder="duration:number:min, place, mood:select:low|ok|great"
              onChange={(e) => set("fields", e.target.value)} /></label>
        </div>
        <button className="btn-primary mt-3"
          disabled={readOnly || busy || !form.name.trim()}
          onClick={() => act(async () => {
            const r = await track.createTracker({
              name: form.name.trim(),
              category: form.category.trim() || "custom",
              icon: form.icon || "📌", color: form.color,
              unit: form.unit.trim(),
              goal_daily: form.goal_daily
                ? Number(form.goal_daily) : null,
              goal_direction: form.goal_direction,
              fields: parseFields(form.fields),
            });
            setForm({ ...form, name: "", unit: "", goal_daily: "",
                      fields: "" });
            return `Tracker “${r.tracker.name}” created.`;
          })}>Create tracker</button>
      </section>

      <section className="card">
        <h2 className="section-title">Your trackers</h2>
        {trackers.length === 0 ? (
          <p className="text-sm text-gray-500">No trackers yet.</p>
        ) : (
          <ul className="divide-y">
            {trackers.map((t) => (
              <TrackerRow key={t.id} tracker={t} busy={busy}
                readOnly={readOnly} act={act} />
            ))}
          </ul>
        )}
      </section>

      <DataCard busy={busy} readOnly={readOnly} act={act}
        setError={setError} setNotice={setNotice} />
    </div>
  );
}

function TrackerRow({ tracker: t, busy, readOnly, act }: {
  tracker: Tracker; busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [goal, setGoal] = useState(
    t.goal_daily === null || t.goal_daily === undefined
      ? "" : String(t.goal_daily));
  const [remindTime, setRemindTime] = useState("09:00");
  const [goalTitle, setGoalTitle] = useState("");
  const [goalTarget, setGoalTarget] = useState("");
  const [goalDate, setGoalDate] = useState("");
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="inline-block h-4 w-4 rounded"
          style={{ background: t.color || "#0ea5e9" }} />
        <strong>{t.icon} {t.name}</strong>
        <span className="text-xs text-gray-500">
          {t.category} · {t.unit || "no unit"} ·{" "}
          {t.builtin ? "built-in" : "custom"}
          {t.active === false ? " · inactive" : ""}
          {t.streak ? ` · 🔥 ${t.streak}d streak` : ""}
        </span>
        {(t.fields ?? []).length > 0 && (
          <span className="text-xs text-gray-500">
            fields: {t.fields.map((f) => f.label).join(", ")}
          </span>
        )}
        <span className="ml-auto flex flex-wrap items-center gap-1">
          <input type="number" step="any" className="input"
            style={{ width: 90 }} placeholder="goal/day" value={goal}
            onChange={(e) => setGoal(e.target.value)} />
          <button className="btn-ghost" disabled={readOnly || busy}
            onClick={() => act(async () => {
              await track.updateTracker(t.id, {
                goal_daily: goal ? Number(goal) : null });
              return `Goal updated for ${t.name}.`;
            })}>Save goal</button>
          <button className="btn-ghost" disabled={readOnly || busy}
            onClick={() => act(async () => {
              await track.updateTracker(t.id,
                { active: t.active === false });
              return t.active === false
                ? `${t.name} re-activated.` : `${t.name} hidden.`;
            })}>{t.active === false ? "Activate" : "Hide"}</button>
          {!t.builtin && (
            <button className="btn-ghost" disabled={readOnly || busy}
              onClick={() => {
                if (!window.confirm(
                  `Delete tracker “${t.name}” and its entries?`)) return;
                void act(async () => {
                  await track.deleteTracker(t.id);
                  return `Tracker “${t.name}” deleted.`;
                });
              }}>Delete</button>
          )}
        </span>
      </div>
      <details className="mt-2">
        <summary className="cursor-pointer text-sm text-gray-500">
          Reminder &amp; goal link
        </summary>
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <label><span className="label">Daily reminder</span>
            <input type="time" className="input" style={{ width: "auto" }}
              value={remindTime}
              onChange={(e) => setRemindTime(e.target.value)} /></label>
          <button className="btn-ghost" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await track.reminder(t.id, remindTime,
                `Log ${t.name}`);
              return r.note || `Reminder set for ${t.name}.`;
            })}>Set reminder</button>
          <label><span className="label">Link a goal</span>
            <input className="input" style={{ width: 200 }}
              placeholder={`e.g. Reach 100 ${t.unit || ""} total`}
              value={goalTitle}
              onChange={(e) => setGoalTitle(e.target.value)} /></label>
          <input type="number" step="any" className="input"
            style={{ width: 100 }} placeholder="target"
            value={goalTarget}
            onChange={(e) => setGoalTarget(e.target.value)} />
          <input type="date" className="input" style={{ width: "auto" }}
            value={goalDate}
            onChange={(e) => setGoalDate(e.target.value)} />
          <button className="btn-ghost"
            disabled={readOnly || busy || !goalTitle.trim()}
            onClick={() => act(async () => {
              const r = await track.goalLink(t.id, goalTitle.trim(),
                goalTarget ? Number(goalTarget) : null, goalDate);
              setGoalTitle("");
              return r.note || `Goal linked to ${t.name}.`;
            })}>Link goal</button>
        </div>
      </details>
    </li>
  );
}

function DataCard({ busy, readOnly, act, setError, setNotice }: {
  busy: boolean; readOnly?: boolean; act: Act;
  setError: (s: string) => void; setNotice: (s: string) => void;
}) {
  const [csv, setCsv] = useState("");
  const [confirmText, setConfirmText] = useState("");
  const [working, setWorking] = useState(false);

  const doExport = async () => {
    setWorking(true); setError("");
    try {
      const r = await track.exportCsv();
      downloadText(r.filename || "localbotz-track-export.csv", r.csv);
      setNotice("CSV exported — check your downloads.");
    } catch (e) { setError(errMsg(e)); }
    finally { setWorking(false); }
  };
  const doImport = (text: string) => act(async () => {
    if (!text.trim()) throw new Error("Paste or choose a CSV first.");
    const r = await track.importCsv(text);
    setCsv("");
    return `Imported ${r.imported}, skipped ${r.skipped}` +
      (r.errors.length ? `. Errors: ${r.errors.slice(0, 3).join("; ")}`
                       : ".");
  });

  return (
    <section className="card">
      <h2 className="section-title">Your data &amp; privacy</h2>
      <p className="text-sm text-gray-500">
        Tracking data lives only in the local sidecar store on this
        computer. Export it any time, import a CSV from another app,
        or delete everything. This tool is for personal awareness —
        not medical advice.
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <button className="btn-primary" disabled={working}
          onClick={() => void doExport()}>
          {working ? "Exporting…" : "⬇ Export CSV"}
        </button>
        <label className="btn-ghost" style={{ cursor: "pointer" }}>
          Import CSV file…
          <input type="file" accept=".csv,text/csv" className="hidden"
            disabled={readOnly || busy}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void f.text().then((text) => doImport(text));
            }} />
        </label>
      </div>
      <label className="mt-3 block">
        <span className="label">…or paste CSV to import</span>
        <textarea className="input" rows={4} value={csv}
          placeholder="tracker,date,value,note&#10;water,2026-01-01,500,morning"
          onChange={(e) => setCsv(e.target.value)} />
      </label>
      <button className="btn-ghost mt-2"
        disabled={readOnly || busy || !csv.trim()}
        onClick={() => void doImport(csv)}>Import pasted CSV</button>

      <div className="mt-5 rounded border border-red-300 p-3">
        <strong className="text-red-700">Delete all tracking data</strong>
        <p className="text-sm text-gray-500">
          Permanently removes every tracker entry on this computer.
          Export first if you might want it back. Type DELETE to confirm.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="input" style={{ width: 160 }}
            placeholder="DELETE" value={confirmText}
            onChange={(e) => setConfirmText(e.target.value)} />
          <button className="btn-ghost"
            disabled={readOnly || busy || confirmText !== "DELETE"}
            onClick={() => act(async () => {
              await track.deleteAll();
              setConfirmText("");
              return "All tracking data deleted.";
            })}>Delete everything</button>
        </div>
      </div>
    </section>
  );
}

/* ---------------- Analytics ---------------- */

type ChartKind = "line" | "bar" | "area";

function AnalyticsTab({ trackers, readOnly }: {
  trackers: Tracker[]; readOnly?: boolean;
}) {
  const [days, setDays] = useState(30);
  const [data, setData] = useState<TrackAnalytics | null>(null);
  const [selected, setSelected] = useState("");
  const [kind, setKind] = useState<ChartKind>("line");
  const [insights, setInsights] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async (d: number) => {
    setLoading(true); setError("");
    try {
      const r = await track.analytics(d);
      setData(r);
      setInsights(r.insights ?? []);
      setSelected((prev) => prev && r.series[prev]
        ? prev : (Object.keys(r.series)[0] ?? ""));
    } catch (e) { setError(errMsg(e)); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void load(days); }, [load, days]);

  const tracker = trackers.find((t) => t.id === selected);
  const series = data?.series[selected] ?? [];
  const breakdown = data?.breakdowns[selected] ?? [];

  return (
    <div className="space-y-4">
      <section className="card">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="section-title" style={{ margin: 0 }}>Trends</h2>
          {[7, 30, 90].map((d) => (
            <button key={d}
              className={days === d ? "btn-primary" : "btn-ghost"}
              onClick={() => setDays(d)}>{d} days</button>
          ))}
          <select className="input ml-2" style={{ width: "auto" }}
            value={selected}
            onChange={(e) => setSelected(e.target.value)}>
            {trackers.map((t) => (
              <option key={t.id} value={t.id}>{t.icon} {t.name}</option>
            ))}
          </select>
          {(["line", "bar", "area"] as ChartKind[]).map((k) => (
            <button key={k}
              className={kind === k ? "btn-primary" : "btn-ghost"}
              onClick={() => setKind(k)}>{k}</button>
          ))}
          <button className="btn-ghost" disabled={loading}
            onClick={() => void load(days)}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        </div>
        {error && <div className="mt-2 text-sm text-red-700">{error}</div>}
        {loading && !data ? (
          <p className="mt-3 text-sm text-gray-500">Crunching your data…</p>
        ) : series.length === 0 ? (
          <p className="mt-3 text-sm text-gray-500">
            No data for this tracker in the last {days} days yet —
            log a few entries and the trend will appear here.
          </p>
        ) : (
          <SeriesChart points={series} kind={kind}
            color={tracker?.color || "#0ea5e9"}
            unit={tracker?.unit ?? ""} />
        )}
      </section>

      {data && Object.keys(data.totals).length > 0 && (
        <section className="card">
          <h2 className="section-title">Totals — last {days} days</h2>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="text-gray-500">
                  <th className="py-1 pr-3">Tracker</th>
                  <th className="pr-3">Total</th><th className="pr-3">Avg/day</th>
                  <th className="pr-3">Min</th><th className="pr-3">Max</th>
                  <th className="pr-3">Entries</th>
                  <th className="pr-3">Days logged</th>
                  <th className="pr-3">Streak</th><th>Best day</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.totals).map(([id, tot]) => {
                  const t = trackers.find((x) => x.id === id);
                  const best = typeof tot.best_day === "string"
                    ? tot.best_day
                    : tot.best_day
                      ? `${tot.best_day.date} (${fmt(tot.best_day.total)})`
                      : "—";
                  return (
                    <tr key={id} className="border-t">
                      <td className="py-1 pr-3">
                        <button className="underline"
                          onClick={() => setSelected(id)}>
                          {t?.icon} {t?.name ?? id}
                        </button>
                      </td>
                      <td className="pr-3">{fmt(tot.sum)} {t?.unit}</td>
                      <td className="pr-3">{fmt(tot.avg)}</td>
                      <td className="pr-3">{fmt(tot.min)}</td>
                      <td className="pr-3">{fmt(tot.max)}</td>
                      <td className="pr-3">{tot.count}</td>
                      <td className="pr-3">{tot.days_logged}</td>
                      <td className="pr-3">
                        {tot.streak ? `🔥 ${tot.streak}d` : "—"}
                      </td>
                      <td>{best}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <section className="card">
          <h2 className="section-title">
            Breakdown{tracker ? ` — ${tracker.name}` : ""}
          </h2>
          {breakdown.length === 0 ? (
            <p className="text-sm text-gray-500">
              No breakdown for this tracker (breakdowns come from
              field values like category or place).
            </p>
          ) : (
            <div className="flex flex-wrap items-center gap-4">
              <PieChart slices={breakdown} />
              <ul className="text-sm">
                {breakdown.map((s, i) => (
                  <li key={s.label} className="flex items-center gap-2">
                    <span className="inline-block h-3 w-3 rounded"
                      style={{ background:
                        PIE_COLORS[i % PIE_COLORS.length] }} />
                    {s.label}: {fmt(s.total)} {tracker?.unit}
                    <span className="text-gray-400">({s.count})</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </section>

        <section className="card">
          <h2 className="section-title">Correlations</h2>
          <p className="text-xs text-gray-500">
            How two trackers move together day by day. Correlation is
            not causation — treat these as prompts to look closer.
          </p>
          {!data || data.correlations.length === 0 ? (
            <p className="mt-2 text-sm text-gray-500">
              Not enough overlapping days yet.
            </p>
          ) : (
            <ul className="mt-2 space-y-2 text-sm">
              {data.correlations.map((c, i) => (
                <li key={i}>
                  <strong>{c.a_name}</strong> ↔{" "}
                  <strong>{c.b_name}</strong>: r = {c.r.toFixed(2)}
                  <span className="text-gray-500">
                    {" "}({Math.abs(c.r) >= 0.7 ? "strong"
                      : Math.abs(c.r) >= 0.4 ? "moderate" : "weak"}
                    {c.r >= 0 ? ", together" : ", opposite"},
                    {" "}n={c.n} days)
                  </span>
                  {c.note && (
                    <div className="text-gray-500">{c.note}</div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      <section className="card">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="section-title" style={{ margin: 0 }}>Insights</h2>
          <button className="btn-ghost" disabled={readOnly || loading}
            onClick={async () => {
              setLoading(true); setError("");
              try {
                const r = await track.insights(days);
                setInsights(r.insights);
              } catch (e) { setError(errMsg(e)); }
              finally { setLoading(false); }
            }}>✨ Generate insights</button>
        </div>
        {insights.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500">
            No insights yet — log for a few days, then generate.
          </p>
        ) : (
          <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
            {insights.map((s, i) => <li key={i}>{s}</li>)}
          </ul>
        )}
      </section>
    </div>
  );
}

function SeriesChart({ points, kind, color, unit }: {
  points: SeriesPoint[]; kind: ChartKind; color: string; unit: string;
}) {
  const W = 720, H = 220, PAD = 36;
  const max = Math.max(...points.map((p) => p.total), 0);
  const yMax = max > 0 ? max * 1.1 : 1;
  const x = (i: number) => PAD + (points.length <= 1
    ? (W - PAD * 2) / 2
    : (i / (points.length - 1)) * (W - PAD * 2));
  const y = (v: number) => H - PAD - (v / yMax) * (H - PAD * 2);
  const line = points.map((p, i) => `${x(i)},${y(p.total)}`).join(" ");
  const barW = Math.max(2, (W - PAD * 2) / Math.max(points.length, 1) - 2);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="mt-3 w-full"
      role="img" aria-label={`Daily totals in ${unit}`}>
      {[0, 0.5, 1].map((f) => (
        <g key={f}>
          <line x1={PAD} x2={W - PAD} y1={y(yMax * f)} y2={y(yMax * f)}
            stroke="#94a3b8" strokeOpacity="0.3" />
          <text x={4} y={y(yMax * f) + 4} fontSize="11" fill="#64748b">
            {fmt(yMax * f)}
          </text>
        </g>
      ))}
      {kind === "bar" ? points.map((p, i) => (
        <rect key={p.date} x={x(i) - barW / 2} y={y(p.total)}
          width={barW} height={Math.max(0, H - PAD - y(p.total))}
          fill={color} rx="2">
          <title>{p.date}: {fmt(p.total)} {unit} ({p.count})</title>
        </rect>
      )) : (
        <>
          {kind === "area" && (
            <polygon fill={color} fillOpacity="0.25"
              points={`${PAD},${H - PAD} ${line} ${W - PAD},${H - PAD}`} />
          )}
          <polyline fill="none" stroke={color} strokeWidth="2.5"
            points={line} />
          {points.map((p, i) => (
            <circle key={p.date} cx={x(i)} cy={y(p.total)} r="3"
              fill={color}>
              <title>{p.date}: {fmt(p.total)} {unit} ({p.count})</title>
            </circle>
          ))}
        </>
      )}
      <text x={PAD} y={H - 8} fontSize="11" fill="#64748b">
        {points[0]?.date}
      </text>
      <text x={W - PAD} y={H - 8} fontSize="11" fill="#64748b"
        textAnchor="end">
        {points[points.length - 1]?.date}
      </text>
    </svg>
  );
}

function PieChart({ slices }: { slices: BreakdownSlice[] }) {
  const total = slices.reduce((s, x) => s + Math.max(0, x.total), 0);
  if (total <= 0) {
    return <p className="text-sm text-gray-500">Nothing to chart.</p>;
  }
  const R = 70, C = 80;
  let angle = -Math.PI / 2;
  const paths = slices.map((s, i) => {
    const frac = Math.max(0, s.total) / total;
    const start = angle;
    angle += frac * Math.PI * 2;
    if (frac >= 0.999) {
      return <circle key={s.label} cx={C} cy={C} r={R}
        fill={PIE_COLORS[i % PIE_COLORS.length]}>
        <title>{s.label}: {fmt(s.total)}</title></circle>;
    }
    const x1 = C + R * Math.cos(start), y1 = C + R * Math.sin(start);
    const x2 = C + R * Math.cos(angle), y2 = C + R * Math.sin(angle);
    return (
      <path key={s.label}
        d={`M ${C} ${C} L ${x1} ${y1} A ${R} ${R} 0 ` +
           `${frac > 0.5 ? 1 : 0} 1 ${x2} ${y2} Z`}
        fill={PIE_COLORS[i % PIE_COLORS.length]}
        stroke="#fff" strokeWidth="1.5">
        <title>{s.label}: {fmt(s.total)} ({Math.round(frac * 100)}%)</title>
      </path>
    );
  });
  return (
    <svg viewBox="0 0 160 160" style={{ width: 160, height: 160 }}
      role="img" aria-label="Breakdown pie chart">{paths}</svg>
  );
}

/* ---------------- Ask AI ---------------- */

const ASK_EXAMPLES = [
  "How much water did I drink this week?",
  "Average sleep per day last 30 days",
  "Total spent by category this month",
  "Which day did I walk the most?",
];

function AskTab() {
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<AskResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const maxRow = useMemo(
    () => Math.max(...(result?.rows.map((r) => r.value) ?? [0]), 0),
    [result]);

  const ask = async (q: string) => {
    if (!q.trim()) return;
    setLoading(true); setError("");
    try { setResult(await track.ask(q.trim())); }
    catch (e) { setError(errMsg(e)); }
    finally { setLoading(false); }
  };

  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Ask about your data</h2>
        <p className="text-sm text-gray-500">
          Plain-English questions over your own tracking history. The
          answer is computed from your entries — check the rows below
          it to see exactly what it used.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="input" style={{ flex: "1 1 360px" }}
            placeholder="e.g. How much did I spend on food last month?"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") void ask(question); }} />
          <button className="btn-primary"
            disabled={loading || !question.trim()}
            onClick={() => void ask(question)}>
            {loading ? "Thinking…" : "Ask"}
          </button>
        </div>
        <div className="mt-2 flex flex-wrap gap-1">
          {ASK_EXAMPLES.map((ex) => (
            <button key={ex} className="btn-ghost" disabled={loading}
              onClick={() => { setQuestion(ex); void ask(ex); }}>
              {ex}
            </button>
          ))}
        </div>
        {error && <div className="mt-2 text-sm text-red-700">{error}</div>}
      </section>

      {result && (
        <section className="card">
          <p className="text-base">{result.answer}</p>
          <p className="mt-1 text-xs text-gray-500">
            {result.query.metric} · grouped by {result.query.group_by}
            {" "}· {result.query.from} → {result.query.to}
            {result.ai_used ? " · AI-assisted" : " · computed locally"}
          </p>
          {result.rows.length > 0 && (
            <table className="mt-3 w-full text-left text-sm">
              <thead>
                <tr className="text-gray-500">
                  <th className="py-1 pr-3">Label</th>
                  <th className="pr-3">Value</th>
                  <th className="pr-3">Entries</th><th></th>
                </tr>
              </thead>
              <tbody>
                {result.rows.map((r, i) => (
                  <tr key={`${r.label}-${i}`} className="border-t">
                    <td className="py-1 pr-3">{r.label}</td>
                    <td className="pr-3">{fmt(r.value)}</td>
                    <td className="pr-3">{r.count}</td>
                    <td style={{ width: "40%" }}>
                      <div className="h-2 rounded-full bg-gray-100">
                        <div className="h-full rounded-full bg-sky-500"
                          style={{ width: maxRow > 0
                            ? `${(r.value / maxRow) * 100}%` : "0%" }} />
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      )}
    </div>
  );
}
