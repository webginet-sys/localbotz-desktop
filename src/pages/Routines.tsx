import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { sidecar, type Routine, type RoutineRun, type Bot, type ChatSession } from "../lib/sidecar";

const TEMPLATES: {
  name: string;
  desc: string;
  trigger: "daily" | "interval" | "webhook";
  time: string;
  intervalMinutes: number;
}[] = [
  { name: "Morning brief", desc: "Reads your calendar and inbox and gives you the day in one short brief.", trigger: "daily", time: "08:00", intervalMinutes: 60 },
  { name: "Inbox triage", desc: "Sorts the inbox every morning: what needs you, what can wait, what is noise.", trigger: "daily", time: "08:00", intervalMinutes: 60 },
  { name: "Pull request digest", desc: "A daily summary of pull requests waiting for review.", trigger: "daily", time: "09:00", intervalMinutes: 60 },
  { name: "Test watch", desc: "Watches the test suite and tells you the moment something breaks.", trigger: "interval", time: "08:00", intervalMinutes: 60 },
  { name: "Dependency watch", desc: "Watches dependencies for new versions and security fixes.", trigger: "daily", time: "09:00", intervalMinutes: 60 },
  { name: "Week in review", desc: "Every Friday: what got done, what is stuck, what is next.", trigger: "daily", time: "17:00", intervalMinutes: 60 },
];

const INTERVALS = [
  { minutes: 30, label: "Every 30 minutes" },
  { minutes: 60, label: "Every 1 hour" },
  { minutes: 180, label: "Every 3 hours" },
  { minutes: 360, label: "Every 6 hours" },
  { minutes: 720, label: "Every 12 hours" },
  { minutes: 1440, label: "Every 24 hours" },
];

function triggerSummary(r: Routine): string {
  if (r.trigger_type === "daily") return `Daily at ${r.time ?? ""}`.trim();
  if (r.trigger_type === "interval") {
    const m = r.interval_minutes ?? 0;
    if (m < 60) return `Every ${m} minutes`;
    const h = m / 60;
    return `Every ${h} hour${h === 1 ? "" : "s"}`;
  }
  return "Webhook";
}

/** Timestamps come back as ISO strings or epoch numbers (seconds or
 * milliseconds). Returns a Date or null when it cannot be parsed. */
function toDate(v: string | number | null | undefined): Date | null {
  if (v === null || v === undefined || v === "") return null;
  if (typeof v === "number") {
    const ms = v > 1e12 ? v : v * 1000;
    const d = new Date(ms);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}

function fmtTime(v: string | number | null | undefined): string {
  const d = toDate(v);
  return d ? d.toLocaleString() : "—";
}

function truncate(s: string | null | undefined, n = 120): string {
  if (!s) return "—";
  return s.length > n ? `${s.slice(0, n)}…` : s;
}

export default function Routines({ readOnly }: { readOnly: boolean }) {
  const [routines, setRoutines] = useState<Routine[]>([]);
  const [runs, setRuns] = useState<RoutineRun[]>([]);
  const [bots, setBots] = useState<Bot[]>([]);
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [loadError, setLoadError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [copiedId, setCopiedId] = useState("");
  const promptRef = useRef<HTMLTextAreaElement | null>(null);

  const [prompt, setPrompt] = useState("");
  const [trigger, setTrigger] = useState<"daily" | "interval" | "webhook">("daily");
  const [time, setTime] = useState("08:00");
  const [intervalMinutes, setIntervalMinutes] = useState(60);
  const [target, setTarget] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [r, runsRes, b, s] = await Promise.all([
        sidecar.listRoutines(),
        sidecar.listRoutineRuns(50),
        sidecar.listBots(),
        sidecar.listSessions(),
      ]);
      setRoutines(r.routines);
      setRuns(runsRes.runs);
      setBots(b.bots);
      setSessions(s.sessions);
      setLoadError("");
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : "Could not load routines.");
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // Default the target to the first bot (or session) once they load.
  useEffect(() => {
    if (target) return;
    if (bots.length > 0) setTarget(`bot:${bots[0].id}`);
    else if (sessions.length > 0) setTarget(`session:${sessions[0].id}`);
  }, [bots, sessions, target]);

  const counts = useMemo(() => {
    const active = routines.filter((r) => !r.paused).length;
    const paused = routines.length - active;
    const today = new Date().toDateString();
    const todayRuns = runs.filter((run) => {
      const d = toDate(run.started_at);
      return d !== null && d.toDateString() === today;
    }).length;
    return { active, paused, todayRuns };
  }, [routines, runs]);

  function targetName(r: Routine): string {
    if (r.target_type === "bot") {
      return bots.find((b) => b.id === r.target_id)?.name ?? r.target_id;
    }
    return sessions.find((s) => s.id === r.target_id)?.title ?? r.target_id;
  }

  async function create() {
    if (!prompt.trim()) {
      setNotice("Write what the routine should do first.");
      return;
    }
    const [targetType, ...rest] = target.split(":");
    const targetId = rest.join(":");
    if (!targetId) {
      setNotice("Pick a bot or a session for the routine to run in.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await sidecar.createRoutine({
        prompt: prompt.trim(),
        trigger_type: trigger,
        time: trigger === "daily" ? time : undefined,
        interval_minutes: trigger === "interval" ? intervalMinutes : undefined,
        target_type: targetType as "bot" | "session",
        target_id: targetId,
      });
      setPrompt("");
      await refresh();
    } catch (e) {
      // A 403 here is the plan limit — the sidecar's message says so
      // plainly, so show it as-is.
      setNotice(e instanceof Error ? e.message : "Could not create the routine.");
    } finally {
      setBusy(false);
    }
  }

  async function setPaused(r: Routine, paused: boolean) {
    try {
      await sidecar.updateRoutine(r.id, { paused });
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not update the routine.");
    }
  }

  async function runNow(r: Routine) {
    try {
      await sidecar.runRoutineNow(r.id);
      setNotice(`"${truncate(r.prompt, 40)}" is running now.`);
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not run the routine.");
    }
  }

  async function remove(r: Routine) {
    if (!window.confirm(`Delete the routine "${truncate(r.prompt, 60)}"?`)) return;
    try {
      await sidecar.deleteRoutine(r.id);
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not delete the routine.");
    }
  }

  function copyWebhook(r: Routine) {
    const url = `http://127.0.0.1:18721/webhooks/routines/${r.id}?token=${r.webhook_secret ?? ""}`;
    const done = () => {
      setCopiedId(r.id);
      window.setTimeout(() => setCopiedId(""), 2000);
    };
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(url).then(done).catch(() => setNotice("Could not copy the link."));
    } else {
      setNotice("Copy the link from the box below.");
    }
  }

  return (
    <div className="mx-auto max-w-3xl px-6 py-8">
      <h1 className="page-title">Routines</h1>
      <p className="page-sub">
        Put your bots on a schedule. Routines run on this computer while
        LocalBotz is open.
      </p>

      {loadError && (
        <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
          Could not load routines: {loadError}
        </p>
      )}

      <div className="card mt-6">
        <h2 className="section-title">New routine</h2>
        <label className="label" htmlFor="rt-prompt">Prompt</label>
        <textarea
          id="rt-prompt"
          ref={promptRef}
          className="input min-h-20"
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="What should the routine do?"
          disabled={readOnly}
        />
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <div>
            <label className="label" htmlFor="rt-trigger">Trigger</label>
            <select
              id="rt-trigger"
              className="input"
              value={trigger}
              onChange={(e) => setTrigger(e.target.value as "daily" | "interval" | "webhook")}
              disabled={readOnly}
            >
              <option value="daily">Daily at a time</option>
              <option value="interval">Every few hours</option>
              <option value="webhook">When a webhook calls it</option>
            </select>
          </div>
          {trigger === "daily" && (
            <div>
              <label className="label" htmlFor="rt-time">Time</label>
              <input
                id="rt-time"
                type="time"
                className="input"
                value={time}
                onChange={(e) => setTime(e.target.value)}
                disabled={readOnly}
              />
            </div>
          )}
          {trigger === "interval" && (
            <div>
              <label className="label" htmlFor="rt-interval">Every</label>
              <select
                id="rt-interval"
                className="input"
                value={intervalMinutes}
                onChange={(e) => setIntervalMinutes(Number(e.target.value))}
                disabled={readOnly}
              >
                {INTERVALS.map((i) => (
                  <option key={i.minutes} value={i.minutes}>{i.label}</option>
                ))}
              </select>
            </div>
          )}
          <div>
            <label className="label" htmlFor="rt-target">Run in</label>
            <select
              id="rt-target"
              className="input"
              value={target}
              onChange={(e) => setTarget(e.target.value)}
              disabled={readOnly || (bots.length === 0 && sessions.length === 0)}
            >
              {bots.length === 0 && sessions.length === 0 && (
                <option value="">No bots or sessions yet</option>
              )}
              {bots.length > 0 && (
                <optgroup label="Bots">
                  {bots.map((b) => (
                    <option key={b.id} value={`bot:${b.id}`}>{b.name}</option>
                  ))}
                </optgroup>
              )}
              {sessions.length > 0 && (
                <optgroup label="Sessions">
                  {sessions.map((s) => (
                    <option key={s.id} value={`session:${s.id}`}>{s.title}</option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>
        </div>
        <button className="btn-primary mt-4" disabled={readOnly || busy} onClick={create}>
          Create routine
        </button>
        {notice && <p className="mt-2 text-sm text-amber-700">{notice}</p>}
      </div>

      <h2 className="section-title mt-8">Your routines</h2>
      {!loaded ? (
        <p className="text-sm text-gray-500">Loading routines…</p>
      ) : routines.length === 0 ? (
        <div className="card">
          <p className="font-medium">No routines yet</p>
          <p className="mt-1 text-sm text-gray-500">
            Put a bot on a schedule — write what it should do above, pick
            when, and it will run while LocalBotz is open.
          </p>
          <button
            className="btn-primary mt-3"
            onClick={() => promptRef.current?.focus()}
            disabled={readOnly}
          >
            Create your first routine
          </button>
        </div>
      ) : (
        <div className="space-y-3">
          {routines.map((r) => (
            <div key={r.id} className="card">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <div className="font-medium">{truncate(r.prompt, 120)}</div>
                  <p className="mt-1 text-sm text-gray-500">
                    {triggerSummary(r)} · {r.target_type === "bot" ? "Bot" : "Session"}: {targetName(r)}
                    {r.next_run_at ? ` · Next run ${fmtTime(r.next_run_at)}` : ""}
                  </p>
                </div>
                <span className="pill">{r.paused ? "Paused" : "Active"}</span>
              </div>
              {r.trigger_type === "webhook" && (
                <div className="mt-3">
                  <label className="label" htmlFor={`wh-${r.id}`}>Webhook URL</label>
                  <div className="flex gap-2">
                    <input
                      id={`wh-${r.id}`}
                      className="input"
                      readOnly
                      value={`http://127.0.0.1:18721/webhooks/routines/${r.id}?token=${r.webhook_secret ?? ""}`}
                      onFocus={(e) => e.target.select()}
                    />
                    <button
                      className="btn-primary shrink-0"
                      onClick={() => copyWebhook(r)}
                      disabled={readOnly}
                    >
                      {copiedId === r.id ? "Copied" : "Copy"}
                    </button>
                  </div>
                  <p className="mt-1 text-xs text-gray-500">
                    Anyone with this link can trigger this routine on this computer.
                  </p>
                </div>
              )}
              <div className="mt-3 flex gap-2">
                <button
                  className="btn-primary"
                  onClick={() => setPaused(r, !r.paused)}
                  disabled={readOnly}
                >
                  {r.paused ? "Resume" : "Pause"}
                </button>
                <button
                  className="btn-primary"
                  onClick={() => runNow(r)}
                  disabled={readOnly || r.paused}
                >
                  Run now
                </button>
                <button
                  className="rounded-md border border-gray-300 px-3 py-2 text-sm text-red-700 hover:border-red-400"
                  onClick={() => remove(r)}
                  disabled={readOnly}
                >
                  Delete
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      <h2 className="section-title mt-8">Templates</h2>
      <div className="grid gap-3 md:grid-cols-2">
        {TEMPLATES.map((t) => (
          <button
            key={t.name}
            className="card text-left hover:border-teal-600"
            onClick={() => {
              setPrompt(t.desc);
              setTrigger(t.trigger);
              setTime(t.time);
              setIntervalMinutes(t.intervalMinutes);
            }}
            disabled={readOnly}
          >
            <div className="font-medium">{t.name}</div>
            <p className="mt-1 text-sm text-gray-500">{t.desc}</p>
          </button>
        ))}
      </div>

      <div className="mt-8">
        <h2 className="section-title">Run log</h2>
        <p className="text-sm text-gray-500">
          {counts.active} active · {counts.todayRuns} today · {counts.paused} paused.
        </p>
        {runs.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500">No runs yet — runs will appear here once a routine runs.</p>
        ) : (
          <div className="card mt-3 overflow-x-auto !p-0">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-gray-200 text-xs uppercase text-gray-500">
                  <th className="px-3 py-2 font-medium">Start</th>
                  <th className="px-3 py-2 font-medium">End</th>
                  <th className="px-3 py-2 font-medium">Status</th>
                  <th className="px-3 py-2 font-medium">Result</th>
                  <th className="px-3 py-2 font-medium">Tokens</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.id} className="border-b border-gray-100 last:border-0">
                    <td className="px-3 py-2 whitespace-nowrap">{fmtTime(run.started_at)}</td>
                    <td className="px-3 py-2 whitespace-nowrap">{fmtTime(run.ended_at)}</td>
                    <td className="px-3 py-2">{run.status}</td>
                    <td className="px-3 py-2">{truncate(run.result, 80)}</td>
                    <td className="px-3 py-2">{run.tokens}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
