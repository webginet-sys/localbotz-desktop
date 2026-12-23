import { useCallback, useEffect, useRef, useState } from "react";
import {
  browserAgent,
  domainOf,
  isActiveTask,
  type BrowserApproval,
  type BrowserDownload,
  type BrowserHistoryEntry,
  type BrowserStatus,
  type BrowserTask,
} from "../lib/browserAgent";
import BrowserEnginePanel from "./BrowserEnginePanel";

const POLL_MS = 2000;

function formatTime(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatSize(bytes: number | null): string {
  if (bytes === null) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

/** Plain words for a task / step status. */
function statusLabel(status: string): string {
  switch (status) {
    case "queued":
    case "pending":
      return "Waiting to start";
    case "starting":
      return "Starting";
    case "running":
      return "Working";
    case "paused":
      return "Paused";
    case "waiting_approval":
    case "needs_approval":
    case "approval":
      return "Waiting for you";
    case "completed":
      return "Done";
    case "failed":
      return "Failed";
    case "stopped":
      return "Stopped";
    case "done":
      return "Done";
    default:
      return status ? status.replace(/_/g, " ") : "—";
  }
}

function statusPill(status: string): string {
  if (status === "completed" || status === "done") return "pill";
  if (status === "failed") return "pill bad";
  if (
    ["paused", "waiting_approval", "needs_approval", "approval", "queued"].includes(status)
  )
    return "pill warn";
  return "pill";
}

function stepIcon(status: string, needsApproval: boolean): string {
  if (needsApproval) return "🛡️";
  switch (status) {
    case "completed":
    case "done":
      return "✅";
    case "running":
    case "starting":
      return "⏳";
    case "failed":
      return "❌";
    case "stopped":
      return "⏹️";
    case "paused":
      return "⏸️";
    default:
      return "•";
  }
}

/** Add https:// when the user typed a bare address like example.com. */
function tidyUrl(raw: string): string {
  const s = raw.trim();
  if (!s) return "";
  return /^https?:\/\//i.test(s) ? s : `https://${s}`;
}

function riskStyle(risk: string): string {
  switch (risk) {
    case "low":
      return "bg-teal-50 text-teal-800 dark:bg-teal-950 dark:text-teal-200";
    case "medium":
    case "med":
      return "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-100";
    case "high":
    case "critical":
      return "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200";
    default:
      return "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300";
  }
}

/**
 * Browser Agent — ask LocalBotz to do a job on a website and watch
 * it work: live page view (where the site allows it), a step-by-step
 * log, pause / take over / stop, approval cards before risky steps,
 * downloads, and past tasks. Nothing risky runs until the user
 * allows it on an approval card.
 */
export default function BrowserAgent({ readOnly }: { readOnly: boolean }) {
  const [status, setStatus] = useState<BrowserStatus | null>(null);
  const [task, setTask] = useState<BrowserTask | null>(null);
  const [history, setHistory] = useState<BrowserHistoryEntry[]>([]);
  const [prompt, setPrompt] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loadError, setLoadError] = useState("");
  /** User pressed "Take over": agent is paused, the page is theirs. */
  const [takeover, setTakeover] = useState(false);
  /** Embedded view looked blank / blocked — show the honest fallback. */
  const [embedBlank, setEmbedBlank] = useState(false);
  const [embedKey, setEmbedKey] = useState(0);
  const [showScreenshot, setShowScreenshot] = useState(true);
  const prevStatus = useRef("");

  const active = isActiveTask(task);
  const currentUrl = task?.currentUrl || "";
  const currentStep = task?.steps[task.steps.length - 1]?.id;

  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await browserAgent.history());
    } catch {
      /* history is a side list — the main error banner covers outages */
    }
  }, []);

  const load = useCallback(async () => {
    setLoadError("");
    try {
      const s = await browserAgent.status();
      setStatus(s);
      if (s.currentTaskId) {
        try {
          setTask(await browserAgent.getTask(s.currentTaskId));
        } catch {
          /* status still shows; the task may have just finished */
        }
      }
    } catch (e) {
      setLoadError(
        `Could not reach the browser service: ${(e as Error).message} ` +
          "Check that LocalBotz is fully started, then try again.",
      );
    }
    void refreshHistory();
  }, [refreshHistory]);

  useEffect(() => {
    void load();
  }, [load]);

  // A new page gets a fresh chance to show inside the app.
  useEffect(() => {
    setEmbedBlank(false);
  }, [currentUrl]);

  // Poll the running task so steps, approvals and downloads stay live.
  useEffect(() => {
    if (!task?.id || !active) return;
    const timer = setInterval(() => {
      void (async () => {
        try {
          const next = await browserAgent.getTask(task.id);
          setTask(next);
          if (!isActiveTask(next) && prevStatus.current !== next.status) {
            setTakeover(false);
            void refreshHistory();
            void browserAgent.status().then(setStatus).catch(() => undefined);
          }
          prevStatus.current = next.status;
        } catch {
          /* one missed poll is fine — the next one retries */
        }
      })();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [task?.id, active, refreshHistory]);

  const run = async (label: string, fn: () => Promise<void>) => {
    if (readOnly || busy) return;
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const refreshTask = async (id: string) => {
    try {
      setTask(await browserAgent.getTask(id));
    } catch {
      /* keep showing the last known state */
    }
  };

  const start = () =>
    run("start", async () => {
      if (!prompt.trim()) throw new Error("Write the task first — what should LocalBotz do?");
      const started = await browserAgent.startTask(prompt.trim(), tidyUrl(url));
      setTask(started.id ? started : { ...started, prompt: prompt.trim() });
      setTakeover(false);
      setNotice("Task started. Watch the steps on the right — LocalBotz will ask before anything risky.");
      if (started.id) void refreshTask(started.id);
    });

  const control = (action: "pause" | "resume" | "stop") =>
    run(action, async () => {
      if (!task?.id) return;
      await browserAgent[action](task.id, currentStep);
      if (action === "resume") setTakeover(false);
      if (action === "stop") setTakeover(false);
      setNotice(
        action === "pause"
          ? "Paused. LocalBotz is waiting — press Resume when you are ready."
          : action === "resume"
            ? "LocalBotz is working again."
            : "Task stopped. Nothing else will run.",
      );
      await refreshTask(task.id);
      void refreshHistory();
    });

  const takeOver = () =>
    run("takeover", async () => {
      if (!task?.id) return;
      if (task.status === "running") await browserAgent.pause(task.id, currentStep);
      setTakeover(true);
      setNotice(
        "You are in control now. Use the page below, or open it in your own browser. " +
          "LocalBotz will not touch anything until you press “Give control back”.",
      );
      await refreshTask(task.id);
    });

  const answerApproval = (approval: BrowserApproval, choice: "approve" | "deny" | "always") =>
    run(`approve-${approval.step}-${choice}`, async () => {
      if (!task?.id) return;
      if (choice === "always" && approval.domain) {
        await browserAgent.setWebsite(approval.domain, "allow");
      }
      await browserAgent.approve(
        task.id,
        approval.step,
        choice === "deny" ? "deny" : "approve",
      );
      setNotice(
        choice === "deny"
          ? "Denied. That step will not run."
          : choice === "always"
            ? `Allowed, and ${approval.domain} is saved as always allowed. You can change this in Settings > Browser permissions.`
            : "Allowed. LocalBotz is carrying on.",
      );
      await refreshTask(task.id);
    });

  const clearHistory = () =>
    run("clear-history", async () => {
      if (!window.confirm("Clear the browser task history? Past tasks are forgotten. Downloads already saved stay on this computer."))
        return;
      await browserAgent.clearHistory();
      setHistory([]);
      setNotice("History cleared.");
    });

  const openHistoryTask = async (entry: BrowserHistoryEntry) => {
    setError("");
    try {
      setTask(await browserAgent.getTask(entry.id));
      setTakeover(false);
    } catch (e) {
      setError(`Could not open that past task: ${(e as Error).message}`);
    }
  };

  // Downloads from the task and from status, without doubles.
  const downloads: BrowserDownload[] = [];
  for (const d of [...(task?.downloads ?? []), ...(status?.downloads ?? [])]) {
    const key = `${d.name}|${d.path}|${d.url}`;
    if (!downloads.some((x) => `${x.name}|${x.path}|${x.url}` === key)) downloads.push(d);
  }

  const embedBlocked = task?.embedAllowed === false || embedBlank;
  const showShot = !!task?.screenshot && showScreenshot;

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">🧭 Browser Agent</h1>
      <p className="page-sub">
        Ask LocalBotz to do a job on a website. You can watch every step, pause it,
        take over yourself, or stop it. It asks before anything risky.
      </p>
      <BrowserEnginePanel readOnly={readOnly} />

      {readOnly && (
        <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          LocalBotz is read-only right now. You can look at tasks and history, but you
          cannot start, pause, approve or clear anything until it is activated again.
        </p>
      )}
      {loadError && (
        <div className="mt-4 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">
          {loadError}{" "}
          <button type="button" className="font-semibold underline" onClick={() => void load()}>
            Try again
          </button>
        </div>
      )}
      {status && !status.available && (
        <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          The browser is not ready yet{status.message ? `: ${status.message}` : "."} Tasks
          cannot start until it is.
        </p>
      )}
      {error && <p className="mt-4 text-sm text-red-700 dark:text-red-300">{error}</p>}
      {notice && <p className="mt-4 text-sm text-teal-700 dark:text-teal-300">{notice}</p>}

      <div className="mt-6 grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-4">
          {/* Task input */}
          <div className="card">
            <h2 className="section-title">New task</h2>
            <label className="label" htmlFor="browser-task-prompt">
              What should LocalBotz do?
            </label>
            <textarea
              id="browser-task-prompt"
              className="input min-h-20"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="For example: Find the cheapest flight to Dubai next Friday and show me the details. Do not book anything."
              disabled={readOnly}
            />
            <label className="label mt-3" htmlFor="browser-task-url">
              Start on this website (optional)
            </label>
            <input
              id="browser-task-url"
              className="input"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="example.com"
              disabled={readOnly}
            />
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-primary"
                disabled={readOnly || busy !== "" || active || status?.available === false}
                onClick={() => void start()}
              >
                {busy === "start" ? "Starting…" : "Start task"}
              </button>
              {active && (
                <span className="text-sm text-gray-500">
                  A task is already running — stop it before starting another.
                </span>
              )}
              {status?.engine && (
                <span className="text-sm text-gray-500">Browser: {status.engine}</span>
              )}
            </div>
            <p className="mt-2 text-xs text-gray-500">
              Tip: say what must not happen, like “do not pay” or “do not send”. What
              LocalBotz may do without asking is set in Settings &gt; Browser permissions.
            </p>
          </div>

          {/* Current task + controls */}
          {task && (
            <div className="card">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="section-title !mb-0">
                    {task.title || "Current task"}{" "}
                    <span className={statusPill(task.status)}>{statusLabel(task.status)}</span>
                    {takeover && <span className="pill warn ml-1">You are in control</span>}
                  </h2>
                  {task.prompt && <p className="mt-1 text-sm">{task.prompt}</p>}
                  {currentUrl && (
                    <p className="mt-1 break-all text-xs text-gray-500">{currentUrl}</p>
                  )}
                </div>
              </div>

              {task.error && (
                <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">
                  {task.error}
                </p>
              )}
              {task.result && !active && (
                <div className="mt-3 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
                  <span className="font-semibold">Result: </span>
                  <span className="whitespace-pre-wrap">{task.result}</span>
                </div>
              )}

              {active && (
                <div className="mt-4 flex flex-wrap gap-2">
                  {task.status === "running" && !takeover && (
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={readOnly || busy !== ""}
                      onClick={() => void control("pause")}
                    >
                      {busy === "pause" ? "Pausing…" : "⏸️ Pause"}
                    </button>
                  )}
                  {!takeover && (
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={readOnly || busy !== ""}
                      onClick={() => void takeOver()}
                    >
                      {busy === "takeover" ? "Handing over…" : "✋ Take over"}
                    </button>
                  )}
                  {(task.status === "paused" || takeover) && (
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={readOnly || busy !== ""}
                      onClick={() => void control("resume")}
                    >
                      {busy === "resume"
                        ? "Resuming…"
                        : takeover
                          ? "Give control back"
                          : "▶️ Resume"}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-ghost hover:text-red-600"
                    disabled={readOnly || busy !== ""}
                    onClick={() => void control("stop")}
                  >
                    {busy === "stop" ? "Stopping…" : "⏹️ Stop task"}
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Approval cards */}
          {task?.approvals.map((approval) => (
            <div
              key={approval.step}
              className="card border-amber-300 dark:border-amber-700"
              role="alertdialog"
              aria-label={approval.title}
            >
              <div className="flex items-start justify-between gap-3">
                <h3 className="text-base font-semibold">🛡️ {approval.title}</h3>
                {approval.risk && (
                  <span
                    className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${riskStyle(approval.risk)}`}
                  >
                    {approval.risk} risk
                  </span>
                )}
              </div>
              {approval.detail && (
                <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
                  {approval.detail}
                </p>
              )}
              {(approval.domain || approval.url) && (
                <p className="mt-1 break-all text-xs text-gray-500">
                  {approval.domain || domainOf(approval.url)}
                  {approval.url && approval.url !== approval.domain ? ` · ${approval.url}` : ""}
                </p>
              )}
              <p className="mt-2 text-xs text-gray-500">
                Nothing happens until you choose. “Always allow this website” saves the
                choice for {approval.domain || "this website"} only — change it any time
                in Settings &gt; Browser permissions.
              </p>
              <div className="mt-4 flex flex-wrap gap-2">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={readOnly || busy !== ""}
                  onClick={() => void answerApproval(approval, "approve")}
                >
                  {busy === `approve-${approval.step}-approve` ? "Allowing…" : "Allow once"}
                </button>
                {approval.domain && (
                  <button
                    type="button"
                    className="btn-ghost"
                    disabled={readOnly || busy !== ""}
                    onClick={() => void answerApproval(approval, "always")}
                  >
                    {busy === `approve-${approval.step}-always`
                      ? "Saving…"
                      : "Always allow this website"}
                  </button>
                )}
                <button
                  type="button"
                  className="btn-ghost hover:text-red-600"
                  disabled={readOnly || busy !== ""}
                  onClick={() => void answerApproval(approval, "deny")}
                >
                  {busy === `approve-${approval.step}-deny` ? "Denying…" : "Deny"}
                </button>
              </div>
            </div>
          ))}

          {/* Browser view */}
          <div className="card">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="section-title !mb-0">Browser view</h2>
              <div className="flex flex-wrap gap-2">
                {task?.screenshot && (
                  <button
                    type="button"
                    className="btn-ghost !py-1 text-sm"
                    onClick={() => setShowScreenshot((v) => !v)}
                  >
                    {showScreenshot ? "Show live page" : "Show screenshot"}
                  </button>
                )}
                {currentUrl && !showShot && !embedBlocked && (
                  <button
                    type="button"
                    className="btn-ghost !py-1 text-sm"
                    onClick={() => setEmbedKey((k) => k + 1)}
                  >
                    Reload view
                  </button>
                )}
                {currentUrl && (
                  <a
                    className="btn-ghost !py-1 text-sm"
                    href={currentUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Open in my browser ↗
                  </a>
                )}
              </div>
            </div>

            {!currentUrl && !task?.screenshot ? (
              <p className="mt-3 text-sm text-gray-500">
                No page yet. Start a task and the page LocalBotz is looking at will show
                here, where the website allows it.
              </p>
            ) : showShot ? (
              <div className="mt-3">
                <img
                  src={task?.screenshot}
                  alt="Screenshot of the page LocalBotz is looking at"
                  className="w-full rounded-md border border-gray-200 dark:border-slate-700"
                />
                <p className="mt-2 text-xs text-gray-500">
                  This is a picture of the agent's browser, not a live page — you cannot
                  click it. Press “Show live page” or “Open in my browser” to use the
                  page yourself.
                </p>
              </div>
            ) : embedBlocked ? (
              <div className="mt-3 rounded-md border border-dashed border-gray-300 px-4 py-6 text-center dark:border-slate-600">
                <p className="text-sm font-medium">
                  {domainOf(currentUrl) || "This website"} cannot be shown inside LocalBotz.
                </p>
                <p className="mx-auto mt-1 max-w-md text-sm text-gray-500">
                  Many websites block being shown inside another app — that is the
                  website's choice, not an error. LocalBotz can still work on the task;
                  follow the steps on the right, or open the page in your own browser.
                </p>
                <div className="mt-4 flex flex-wrap justify-center gap-2">
                  <a
                    className="btn-primary"
                    href={currentUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    Open in my browser ↗
                  </a>
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => {
                      setEmbedBlank(false);
                      setEmbedKey((k) => k + 1);
                    }}
                  >
                    Try showing it here again
                  </button>
                </div>
              </div>
            ) : (
              <div className="mt-3">
                <iframe
                  key={`${currentUrl}-${embedKey}`}
                  src={currentUrl}
                  title={`Browser view: ${domainOf(currentUrl) || currentUrl}`}
                  className="h-[520px] w-full rounded-md border border-gray-200 bg-white dark:border-slate-700"
                  sandbox="allow-scripts allow-forms allow-popups allow-same-origin"
                  referrerPolicy="no-referrer"
                />
                <p className="mt-2 text-xs text-gray-500">
                  {takeover
                    ? "You are in control — you can click and type in this page. "
                    : "This is the page inside LocalBotz. "}
                  Some websites refuse to show inside another app and stay blank; that is
                  the website's choice. If this looks blank,{" "}
                  <button
                    type="button"
                    className="font-semibold underline"
                    onClick={() => setEmbedBlank(true)}
                  >
                    the page looks blank
                  </button>{" "}
                  — or use “Open in my browser” above. Signing in here may not sign the
                  agent in; use Take over and your own browser for passwords.
                </p>
              </div>
            )}
          </div>
        </div>

        {/* Right column: steps, downloads, history */}
        <div className="space-y-4">
          <div className="card">
            <h2 className="section-title">Steps</h2>
            {!task || task.steps.length === 0 ? (
              <p className="text-sm text-gray-500">
                {task
                  ? "No steps yet — they will appear here as LocalBotz works."
                  : "Steps will appear here once a task starts."}
              </p>
            ) : (
              <ol className="max-h-[480px] space-y-3 overflow-y-auto pr-1">
                {task.steps.map((step) => (
                  <li key={`${step.id}-${step.index}`} className="flex gap-2 text-sm">
                    <span aria-hidden className="shrink-0">
                      {stepIcon(step.status, step.needsApproval)}
                    </span>
                    <div className="min-w-0">
                      <div>
                        <span className="font-medium">{step.title}</span>{" "}
                        {step.status && (
                          <span className={statusPill(step.status)}>
                            {step.needsApproval ? "Waiting for you" : statusLabel(step.status)}
                          </span>
                        )}
                      </div>
                      {step.detail && <p className="text-gray-600 dark:text-gray-300">{step.detail}</p>}
                      {step.url && (
                        <a
                          className="break-all text-xs underline"
                          href={step.url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {step.url}
                        </a>
                      )}
                      {step.time && (
                        <p className="text-xs text-gray-500">{formatTime(step.time)}</p>
                      )}
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </div>

          <div className="card">
            <h2 className="section-title">Downloads</h2>
            {downloads.length === 0 ? (
              <p className="text-sm text-gray-500">
                Nothing downloaded yet. Files LocalBotz saves for you will be listed here.
              </p>
            ) : (
              <ul className="space-y-2 text-sm">
                {downloads.map((d) => (
                  <li key={d.id} className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="break-all font-medium">⬇️ {d.name}</div>
                      {d.path && <p className="break-all text-xs text-gray-500">{d.path}</p>}
                      {d.url && (
                        <a
                          className="break-all text-xs underline"
                          href={d.url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {d.url}
                        </a>
                      )}
                      {d.time && <p className="text-xs text-gray-500">{formatTime(d.time)}</p>}
                    </div>
                    <div className="shrink-0 text-right">
                      {d.size !== null && <div className="text-xs">{formatSize(d.size)}</div>}
                      {d.status && (
                        <span className={statusPill(d.status)}>{statusLabel(d.status)}</span>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="card">
            <div className="flex items-center justify-between gap-2">
              <h2 className="section-title !mb-0">History</h2>
              <div className="flex gap-2">
                <button
                  type="button"
                  className="btn-ghost !py-1 text-sm"
                  onClick={() => void refreshHistory()}
                >
                  Refresh
                </button>
                <button
                  type="button"
                  className="btn-ghost !py-1 text-sm hover:text-red-600"
                  disabled={readOnly || busy !== "" || history.length === 0}
                  onClick={() => void clearHistory()}
                >
                  {busy === "clear-history" ? "Clearing…" : "Clear"}
                </button>
              </div>
            </div>
            {history.length === 0 ? (
              <p className="mt-2 text-sm text-gray-500">No past browser tasks yet.</p>
            ) : (
              <ul className="mt-2 max-h-80 space-y-2 overflow-y-auto pr-1 text-sm">
                {history.map((entry) => (
                  <li key={entry.id} className="border-b border-gray-100 pb-2 last:border-0 dark:border-slate-800">
                    <button
                      type="button"
                      className="w-full text-left"
                      onClick={() => void openHistoryTask(entry)}
                      title="Open this task"
                    >
                      <span className="font-medium">{entry.prompt}</span>{" "}
                      {entry.status && (
                        <span className={statusPill(entry.status)}>
                          {statusLabel(entry.status)}
                        </span>
                      )}
                    </button>
                    {entry.url && (
                      <p className="break-all text-xs text-gray-500">{domainOf(entry.url)}</p>
                    )}
                    {entry.time && (
                      <p className="text-xs text-gray-500">{formatTime(entry.time)}</p>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
