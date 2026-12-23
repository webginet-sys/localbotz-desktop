import { useCallback, useEffect, useRef, useState } from "react";
import ModelPicker from "../components/ModelPicker";
import FolderBrowser from "../components/FolderBrowser";
import ArtifactView from "../components/ArtifactView";
import { sidecar } from "../lib/sidecar";
import type {
  Artifact,
  ChatMessage,
  ChatSession,
  RunState,
  RunStep,
} from "../lib/sidecar";
import { parseToolMessage } from "../lib/sidecar";
import { useSettings } from "../lib/settings";
import { playNotificationSound } from "../lib/notifications";
import { detectAddFromLink, openAddFromLink } from "../lib/addFromLink";
import type { StarterCard } from "../lib/types";

const FALLBACK_STARTERS: StarterCard[] = [
  { id: "pr-review", title: "Review my pull requests", prompt: "Review my open pull requests and summarise what needs attention." },
  { id: "repo-infographic", title: "Turn a repo into an infographic", prompt: "Turn this repository into a one-page infographic summary." },
  { id: "online-store", title: "Build an online store", prompt: "Plan and scaffold a small online store for my products." },
  { id: "spreadsheet", title: "Clean up a spreadsheet", prompt: "Clean up this spreadsheet: fix headers, remove duplicates, tidy the formatting." },
  { id: "restyle-app", title: "Restyle this app", prompt: "Restyle this app with a cleaner, more modern look." },
  { id: "flights", title: "Find me flights", prompt: "Find me flights for my next trip and compare the options." },
];

interface SpeechRecognitionLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((e: { results: { transcript: string }[][] }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

function speechRecognition(): (new () => SpeechRecognitionLike) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

const OUTCOME_LABEL: Record<RunStep["outcome"], string> = {
  ok: "Done",
  denied: "Denied",
  error: "Failed",
  refused: "Refused",
};

const OUTCOME_CLASS: Record<RunStep["outcome"], string> = {
  ok: "bg-teal-100 text-teal-800 dark:bg-teal-900 dark:text-teal-200",
  denied: "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200",
  error: "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200",
  refused: "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200",
};

/** One tool step, collapsed by default; expands to show the arguments,
 * the result, and the artifact it made (if any). */
function ToolStepCard({ step }: { step: RunStep }) {
  const [open, setOpen] = useState(false);
  const [artifact, setArtifact] = useState<Artifact | null>(null);
  const [artifactError, setArtifactError] = useState("");
  useEffect(() => {
    if (!open || !step.artifact_id || artifact) return;
    let cancelled = false;
    sidecar
      .getArtifact(step.artifact_id)
      .then((a) => {
        if (!cancelled) setArtifact(a);
      })
      .catch((e) => {
        if (!cancelled) setArtifactError((e as Error).message);
      });
    return () => {
      cancelled = true;
    };
  }, [open, step.artifact_id, artifact]);
  return (
    <div className="rounded-md border border-gray-200 dark:border-slate-700">
      <button
        className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
      >
        <span className="text-gray-400">{open ? "▾" : "▸"}</span>
        <span className="min-w-0 flex-1 truncate">
          <span className="font-mono text-xs text-gray-500">{step.tool}</span>{" "}
          {step.summary}
        </span>
        <span
          className={`shrink-0 rounded px-1.5 py-0.5 text-xs font-medium ${OUTCOME_CLASS[step.outcome]}`}
        >
          {OUTCOME_LABEL[step.outcome]}
        </span>
      </button>
      {open && (
        <div className="border-t border-gray-200 px-3 py-2 text-sm dark:border-slate-700">
          <div className="text-xs text-gray-500">
            Arguments:{" "}
            <code className="font-mono">
              {JSON.stringify(step.args) || "{}"}
            </code>
            {step.duration_ms > 0 && ` · ${step.duration_ms} ms`}
          </div>
          {step.result && (
            <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-gray-50 p-2 font-mono text-xs dark:bg-slate-800">
              {step.result}
            </pre>
          )}
          {step.artifact_id && (
            <div className="mt-2">
              {artifact ? (
                <ArtifactView
                  artifact={artifact}
                  onDownload={() =>
                    void sidecar
                      .downloadArtifact(artifact.id, artifact.filename)
                      .catch(() => {})
                  }
                />
              ) : artifactError ? (
                <p className="text-xs text-red-700">
                  Could not load the artifact: {artifactError}
                </p>
              ) : (
                <p className="text-xs text-gray-500">Loading artifact…</p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default function Sessions({
  readOnly,
  onOpenSettings,
  openSessionId,
}: {
  readOnly: boolean;
  onOpenSettings: (page: string) => void;
  /** A session to open (a bot's Open button) once the list has loaded. */
  openSessionId?: string | null;
}) {
  const { settings, update } = useSettings();
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [sessionsLoaded, setSessionsLoaded] = useState(false);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [starters, setStarters] = useState<StarterCard[]>(FALLBACK_STARTERS);
  const [startersFrom, setStartersFrom] = useState<"vps" | "built-in">("built-in");
  const [model, setModel] = useState("app-default");
  const [permission, setPermission] = useState<"ask" | "edit" | "full">(
    settings.defaultPermission,
  );
  const [prompt, setPrompt] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [streamError, setStreamError] = useState("");
  const [notice, setNotice] = useState("");
  const [folderBrowserOpen, setFolderBrowserOpen] = useState(false);
  const [listening, setListening] = useState(false);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [continuing, setContinuing] = useState(false);
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement | null>(null);
  // The live run: polled every 500 ms while it is going. Steps land
  // in the chat as tool messages as they finish; the live panel shows
  // the run's own step list so nothing is shown twice.
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [runState, setRunState] = useState<RunState | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const lastStepCountRef = useRef(0);
  // Fresh settings for the run-poll effect (its deps don't include
  // settings, so the effect would otherwise read stale toggles).
  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  // Previous run status, so the "needs you" tone plays once per
  // transition into waiting_approval, not on every poll tick.
  const prevRunStatusRef = useRef("");
  const threadEndRef = useRef<HTMLDivElement | null>(null);

  const active = sessions.find((s) => s.id === activeId) ?? null;

  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);

  const refreshSessions = useCallback(async () => {
    try {
      const data = await sidecar.listSessions();
      setSessions(data.sessions);
    } catch {
      /* sidecar down — the banner in App.tsx already says so */
    } finally {
      setSessionsLoaded(true);
    }
  }, []);

  const openSession = useCallback(
    async (id: string) => {
      try {
        const s = await sidecar.getSession(id);
        setActiveId(s.id);
        setMessages(s.messages ?? []);
        setModel(s.model || "app-default");
        setPermission(s.permission_mode || settings.defaultPermission);
        setStreamError("");
        setNotice("");
      } catch (e) {
        setNotice(`Could not open that session: ${(e as Error).message}`);
      }
    },
    [settings.defaultPermission],
  );

  useEffect(() => {
    void refreshSessions();
    let cancelled = false;
    sidecar
      .starters()
      .then((data) => {
        if (!cancelled && data.starters?.length) {
          setStarters(data.starters);
          setStartersFrom(data.source === "vps" ? "vps" : "built-in");
        }
      })
      .catch(() => {
        /* offline — built-in starters stay */
      });
    return () => {
      cancelled = true;
    };
  }, [refreshSessions]);

  // A bot's Open button lands here with a session id: open it once
  // the session list has loaded. Re-opens on remount because the tab
  // itself is that bot's session.
  useEffect(() => {
    if (!openSessionId) return;
    if (openSessionId === activeId) return;
    if (!sessions.some((s) => s.id === openSessionId)) return;
    void openSession(openSessionId);
  }, [openSessionId, sessions, activeId, openSession]);

  // Poll the live run. When it ends, reload the thread (the steps and
  // the final reply are persisted as messages) and clear the panel —
  // except for a capped run, whose notice + Continue button stay.
  useEffect(() => {
    if (!activeRunId) return;
    let cancelled = false;
    const tick = async () => {
      try {
        const state = await sidecar.getRun(activeRunId);
        if (cancelled) return;
        setRunState(state);
        if (
          state.status === "waiting_approval" &&
          prevRunStatusRef.current !== "waiting_approval"
        ) {
          playNotificationSound("needsYou", settingsRef.current);
        }
        prevRunStatusRef.current = state.status;
        const terminal =
          state.status === "done" ||
          state.status === "stopped" ||
          state.status === "capped" ||
          state.status === "error";
        if (state.step_count !== lastStepCountRef.current) {
          lastStepCountRef.current = state.step_count;
          if (activeIdRef.current === state.session_id) {
            const s = await sidecar.getSession(state.session_id);
            if (!cancelled) setMessages(s.messages ?? []);
          }
        }
        if (terminal) {
          if (activeIdRef.current === state.session_id) {
            const s = await sidecar.getSession(state.session_id);
            if (!cancelled) setMessages(s.messages ?? []);
          }
          await refreshSessions();
          if (cancelled) return;
          setActiveRunId(null);
          setStreaming(false);
          if (state.status === "error") {
            setStreamError(state.error || "The run failed.");
            setRunState(null);
          } else if (state.status === "stopped") {
            setNotice("Run stopped.");
            setRunState(null);
          } else if (state.status === "done") {
            playNotificationSound("replyArrived", settingsRef.current);
            setRunState(null);
          }
          // "capped": keep runState so the notice + Continue stay.
        }
      } catch {
        /* sidecar hiccup — keep polling; the run is server-side */
      }
    };
    void tick();
    const timer = setInterval(() => void tick(), 500);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [activeRunId, refreshSessions]);

  // Stop run: Ctrl+. (App.tsx) and the Stop button both stop the live
  // run between steps. AirLLM's generation is one atomic call, so
  // Stop takes effect after the current generation finishes — the
  // reply is then kept and marked stopped.
  const stop = useCallback(() => {
    if (activeRunId) {
      void sidecar.stopRun(activeRunId).catch(() => {});
    }
  }, [activeRunId]);

  useEffect(() => {
    const handler = () => stop();
    window.addEventListener("localbotz-stop-run", handler);
    return () => window.removeEventListener("localbotz-stop-run", handler);
  }, [stop]);

  useEffect(() => {
    const handler = () => searchRef.current?.focus();
    window.addEventListener("localbotz-focus-session-search", handler);
    return () =>
      window.removeEventListener("localbotz-focus-session-search", handler);
  }, []);

  useEffect(() => {
    threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, streaming, runState?.current_text, runState?.steps.length]);

  const changeModel = (next: string) => {
    setModel(next);
    if (activeId) {
      void sidecar.updateSession(activeId, { model: next }).catch(() => {});
    }
  };

  const changePermission = (next: "ask" | "edit" | "full") => {
    setPermission(next);
    if (activeId) {
      void sidecar.updateSession(activeId, { permission_mode: next }).catch(() => {});
    }
  };

  const send = async () => {
    const text = prompt.trim();
    if (!text || streaming || readOnly) return;
    setPrompt("");
    setStreamError("");
    setNotice("");
    setRunState(null);
    // Optimistic user message; the sidecar persists it too.
    const userMsg: ChatMessage = {
      id: -Date.now(),
      role: "user",
      content: text,
      model: "",
      tokens: 0,
      stopped: 0,
      created_at: Date.now() / 1000,
    };
    setMessages((m) => [...m, userMsg]);
    setStreaming(true);
    lastStepCountRef.current = 0;
    prevRunStatusRef.current = "";
    playNotificationSound("sent", settings);
    try {
      const run = await sidecar.startRun({
        session_id: activeId ?? undefined,
        message: text,
        model,
        permission_mode: permission,
      });
      if (!activeId) setActiveId(run.session_id);
      setActiveRunId(run.run_id);
      setRunState(run);
      await refreshSessions();
    } catch (e) {
      setStreamError((e as Error).message);
      setMessages((m) => m.filter((msg) => msg.id !== userMsg.id));
      setStreaming(false);
    }
  };

  const answerApproval = async (decision: "once" | "always" | "deny") => {
    if (!activeRunId) return;
    try {
      const state = await sidecar.approveRun(activeRunId, decision);
      setRunState(state);
      if (decision === "deny") setNotice("You denied that step — the agent will work around it or stop.");
    } catch (e) {
      setNotice(`Could not answer the approval: ${(e as Error).message}`);
    }
  };

  const continueRun = async () => {
    if (!runState) return;
    setNotice("");
    try {
      const state = await sidecar.continueRun(runState.run_id);
      setRunState(state);
      setActiveRunId(state.run_id);
      setStreaming(true);
    } catch (e) {
      setNotice(`Could not continue the run: ${(e as Error).message}`);
    }
  };

  const startMic = () => {
    const Ctor = speechRecognition();
    if (!Ctor) {
      setNotice(
        "Voice input needs a browser with speech recognition — this one does not offer it. Type your prompt instead.",
      );
      return;
    }
    try {
      const rec = new Ctor();
      rec.lang = "en-US";
      rec.continuous = false;
      rec.interimResults = false;
      rec.onresult = (e) => {
        const text = e.results[0]?.[0]?.transcript ?? "";
        if (text) setPrompt((p) => (p ? `${p} ${text}` : text));
      };
      rec.onerror = (e) => setNotice(`Microphone error: ${e.error}`);
      rec.onend = () => setListening(false);
      rec.start();
      setListening(true);
      setNotice("");
    } catch (e) {
      setNotice(`Could not start the microphone: ${(e as Error).message}`);
    }
  };

  const newSession = () => {
    setActiveId(null);
    setMessages([]);
    setModel("app-default");
    setPermission(settings.defaultPermission);
    setPrompt("");
    setStreamError("");
    setNotice("");
    setRunState(null);
  };

  const deleteSession = async (id: string) => {
    if (!window.confirm("Delete this session and its messages?")) return;
    await sidecar.deleteSession(id);
    if (id === activeId) newSession();
    await refreshSessions();
  };

  const renameSession = async (id: string) => {
    if (!renameValue.trim()) {
      setRenamingId(null);
      return;
    }
    await sidecar.updateSession(id, { title: renameValue.trim() });
    setRenamingId(null);
    await refreshSessions();
  };

  const continueFromSummary = async () => {
    if (!activeId || continuing) return;
    setContinuing(true);
    setNotice("");
    try {
      const { session, summary } = await sidecar.continueSession(activeId);
      await refreshSessions();
      await openSession(session.id);
      setNotice(
        summary.startsWith("Previous session")
          ? "Started from the factual outline — no model was available to summarise."
          : "Started from a summary of the previous session.",
      );
    } catch (e) {
      setNotice(`Could not continue from a summary: ${(e as Error).message}`);
    } finally {
      setContinuing(false);
    }
  };

  const q = query.trim().toLowerCase();
  const matches = (s: ChatSession) => !q || s.title.toLowerCase().includes(q);
  const drafts = sessions.filter((s) => s.message_count === 0).filter(matches);
  const grouped = new Map<string, ChatSession[]>();
  for (const s of sessions.filter((s) => s.message_count > 0).filter(matches)) {
    const folder = s.folder || "No folder";
    if (!grouped.has(folder)) grouped.set(folder, []);
    grouped.get(folder)!.push(s);
  }

  // While a run is live for this session, its steps come from the run
  // state (persisted tool messages would show them twice).
  const liveRun =
    runState && runState.session_id === activeId ? runState : null;
  const visibleMessages = liveRun
    ? messages.filter((m) => m.role !== "tool")
    : messages;

  const runStatusLine = liveRun
    ? liveRun.status === "waiting_approval"
      ? "Waiting for your approval…"
      : liveRun.status === "running"
        ? `Running — step ${liveRun.step_count} of ${liveRun.max_steps}…`
        : liveRun.status === "capped"
          ? `Stopped after ${liveRun.max_steps} steps.`
          : "Running…"
    : streaming
      ? "Starting the run…"
      : "Stop run: Ctrl+.";

  const composer = (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <select
          className="input !w-auto"
          value={permission}
          onChange={(e) => changePermission(e.target.value as "ask" | "edit" | "full")}
          aria-label="Permission mode"
          disabled={readOnly || streaming}
          title="Ask each time: the agent asks before writing files or running commands. Edit files: file writes are allowed, commands still ask. Full access: no asking."
        >
          <option value="ask">Ask each time</option>
          <option value="edit">Edit files</option>
          <option value="full">Full access</option>
        </select>
        <ModelPicker
          value={model}
          onChange={changeModel}
          onConfigureProviders={() => onOpenSettings("models")}
        />
        <input
          className="input !w-56"
          placeholder="Workspace folder…"
          value={settings.lastUsedFolder}
          onChange={(e) => update({ lastUsedFolder: e.target.value })}
          disabled={readOnly}
          aria-label="Workspace folder"
        />
        <button
          className="btn-ghost !py-1.5"
          onClick={() => setFolderBrowserOpen(true)}
          disabled={readOnly}
          title="Browse for a workspace folder"
        >
          📁 Browse
        </button>
        <button
          className="btn-ghost !py-1.5"
          onClick={startMic}
          disabled={readOnly || streaming}
          title={listening ? "Listening…" : "Voice input"}
          aria-label="Voice input"
        >
          {listening ? "🔴 Listening…" : "🎙️"}
        </button>
      </div>
      <textarea
        className="input mt-3 min-h-24"
        placeholder="Describe what you want to build…"
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            void send();
          }
        }}
        disabled={readOnly || streaming}
        aria-label="Prompt"
      />
      {detectAddFromLink(prompt) && (
        <p className="mt-3 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          🔗 Looks like you want to add a skill or tool from that
          link.{" "}
          <button className="font-semibold underline"
            onClick={() => openAddFromLink(detectAddFromLink(prompt)!)}>
            Open the Add-from-link wizard →
          </button>
        </p>
      )}
      <div className="mt-3 flex items-center justify-between">
        <span className="text-xs text-gray-500">
          {readOnly
            ? "Read-only mode — reconnect your license to run sessions."
            : runStatusLine}
        </span>
        {streaming ? (
          <button className="btn-primary" onClick={stop}>
            ⏹ Stop
          </button>
        ) : (
          <button
            className="btn-primary"
            onClick={() => void send()}
            disabled={readOnly || !prompt.trim()}
          >
            Send
          </button>
        )}
      </div>
      {(model.startsWith("hub:") || model.startsWith("cloud:")) && (
        <p className="mt-2 text-xs text-gray-500">
          Routed through Creator Hub — load balancing and failover apply.
          Manage providers and routes on the Hub page.
        </p>
      )}
      {streamError && (
        <p className="mt-2 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
          {streamError}{" "}
          <button
            className="underline"
            onClick={() => onOpenSettings("models")}
          >
            Open Settings → Models
          </button>
        </p>
      )}
      {notice && <p className="mt-2 text-sm text-amber-700">{notice}</p>}
    </>
  );

  const sessionList = (
    <div className="w-64 shrink-0 overflow-y-auto border-r border-gray-200 pr-3 dark:border-slate-800">
      <button className="btn-primary w-full" onClick={newSession} disabled={readOnly}>
        + New session
      </button>
      <input
        ref={searchRef}
        className="input mt-2 !py-1.5 text-sm"
        placeholder="Search sessions…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        aria-label="Search sessions"
      />
      <div className="mt-4">
        <h2 className="section-title">Drafts</h2>
        {sessionsLoaded && drafts.length === 0 && !q ? (
          <p className="text-sm text-gray-500">No drafts.</p>
        ) : (
          <ul className="space-y-1">
            {drafts.map((s) => (
              <SessionRow
                key={s.id}
                session={s}
                active={s.id === activeId}
                renaming={renamingId === s.id}
                renameValue={renameValue}
                onRenameValue={setRenameValue}
                onRenameStart={() => {
                  setRenamingId(s.id);
                  setRenameValue(s.title);
                }}
                onRenameDone={() => void renameSession(s.id)}
                onOpen={() => void openSession(s.id)}
                onDelete={() => void deleteSession(s.id)}
              />
            ))}
          </ul>
        )}
      </div>
      {[...grouped.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([folder, list]) => (
        <div key={folder} className="mt-4">
          <h2 className="section-title">{folder}</h2>
          <ul className="space-y-1">
            {list.map((s) => (
              <SessionRow
                key={s.id}
                session={s}
                active={s.id === activeId}
                renaming={renamingId === s.id}
                renameValue={renameValue}
                onRenameValue={setRenameValue}
                onRenameStart={() => {
                  setRenamingId(s.id);
                  setRenameValue(s.title);
                }}
                onRenameDone={() => void renameSession(s.id)}
                onOpen={() => void openSession(s.id)}
                onDelete={() => void deleteSession(s.id)}
              />
            ))}
          </ul>
        </div>
      ))}
      {q && drafts.length === 0 && grouped.size === 0 && (
        <p className="mt-4 text-sm text-gray-500">
          No sessions match “{query.trim()}”.
        </p>
      )}
      {sessions.length === 0 && sessionsLoaded && (
        <p className="mt-4 text-sm text-gray-500">
          No sessions yet. Your first prompt starts one.
        </p>
      )}
      {sessions.length === 0 && !sessionsLoaded && (
        <p className="mt-4 text-sm text-gray-500">Loading sessions…</p>
      )}
    </div>
  );

  return (
    <div className="flex h-full">
      {sessionList}
      <div className="min-w-0 flex-1 overflow-y-auto px-6 py-8">
        {folderBrowserOpen && (
          <FolderBrowser
            initialPath={settings.lastUsedFolder}
            onPick={(path) => {
              void update({ lastUsedFolder: path });
              setFolderBrowserOpen(false);
            }}
            onClose={() => setFolderBrowserOpen(false)}
          />
        )}
        {!active || messages.length === 0 ? (
          <div className="mx-auto max-w-3xl">
            <h1 className="page-title">What should we build?</h1>
            <p className="page-sub">
              Sessions are grouped by folder. Starter cards{" "}
              {startersFrom === "vps" ? "come from your VPS" : "are built in (offline)"}{" "}
              — the owner can change them without an app update.
            </p>
            <div className="card mt-6">{composer}</div>
            <div className="mt-8 grid grid-cols-2 gap-3 md:grid-cols-3">
              {starters.map((s) => (
                <button
                  key={s.id}
                  className="card text-left hover:border-teal-600"
                  onClick={() => setPrompt(s.prompt)}
                  disabled={readOnly}
                >
                  <div className="font-medium">{s.title}</div>
                  <div className="mt-1 line-clamp-2 text-xs text-gray-500">{s.prompt}</div>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="mx-auto max-w-3xl">
            <div className="flex items-center justify-between">
              <h1 className="page-title !text-xl">{active.title}</h1>
              <button
                className="btn-ghost !py-1.5 text-sm"
                onClick={() => void continueFromSummary()}
                disabled={readOnly || continuing || streaming}
                title="Start a new session from a summary of this one"
              >
                {continuing ? "Summarising…" : "↩ Continue from a summary"}
              </button>
            </div>
            <p className="page-sub">
              {active.model === "app-default"
                ? "Model: App default"
                : `Model: ${active.model}`} · Permission:{" "}
              {active.permission_mode === "ask"
                ? "Ask each time"
                : active.permission_mode === "edit"
                  ? "Edit files"
                  : "Full access"}{" "}
              · Folder: {active.folder || "No folder"}
            </p>
            <div className="mt-6 space-y-4">
              {visibleMessages.map((m) => (
                <div key={m.id}>
                  {m.role === "system" ? (
                    <div className="rounded-md bg-gray-100 px-4 py-3 text-sm text-gray-700 dark:bg-slate-800 dark:text-gray-300">
                      <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-gray-500">
                        Summary of the previous session
                      </div>
                      <div className="whitespace-pre-wrap">{m.content}</div>
                    </div>
                  ) : m.role === "tool" ? (
                    (() => {
                      const step = parseToolMessage(m);
                      return step ? (
                        <ToolStepCard step={step} />
                      ) : (
                        <div className="rounded-md bg-gray-100 px-4 py-3 text-sm text-gray-500 dark:bg-slate-800">
                          {m.content}
                        </div>
                      );
                    })()
                  ) : m.role === "user" ? (
                    <div className="flex justify-end">
                      <div className="max-w-[85%] whitespace-pre-wrap rounded-lg bg-teal-700 px-4 py-2 text-sm text-white">
                        {m.content}
                      </div>
                    </div>
                  ) : (
                    <div className="card !p-4">
                      <div className="whitespace-pre-wrap text-sm">
                        {m.content}
                      </div>
                      <div className="mt-2 text-xs text-gray-500">
                        {m.model && `Model: ${m.model}`}
                        {m.tokens > 0 && ` · ${m.tokens} tokens`}
                        {m.stopped === 1 && (
                          <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-amber-800">
                            Stopped — partial reply
                          </span>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              ))}
              {liveRun &&
                (liveRun.status === "running" ||
                  liveRun.status === "waiting_approval") && (
                  <div className="space-y-2">
                    {liveRun.current_plan && (
                      <p className="text-sm italic text-gray-600 dark:text-gray-300">
                        Plan: {liveRun.current_plan}
                      </p>
                    )}
                    {liveRun.steps.map((step) => (
                      <ToolStepCard key={step.n} step={step} />
                    ))}
                    {liveRun.current_text && (
                      <div className="card !p-4">
                        <div className="whitespace-pre-wrap text-sm">
                          {liveRun.current_text}
                          <span className="ml-1 inline-block h-4 w-2 animate-pulse bg-teal-600" />
                        </div>
                      </div>
                    )}
                    {liveRun.status === "waiting_approval" &&
                      liveRun.pending_approval && (
                        <div
                          className="rounded-lg border-2 border-amber-500 bg-amber-50 p-4 dark:bg-amber-950"
                          role="alert"
                        >
                          <div className="font-medium text-amber-900 dark:text-amber-100">
                            ⏸ Waiting for your approval
                          </div>
                          <p className="mt-1 text-sm text-amber-800 dark:text-amber-200">
                            The agent wants to:{" "}
                            <strong>{liveRun.pending_approval.summary}</strong>
                          </p>
                          <p className="mt-1 font-mono text-xs text-amber-700 dark:text-amber-300">
                            {liveRun.pending_approval.tool}{" "}
                            {JSON.stringify(liveRun.pending_approval.args)}
                          </p>
                          <div className="mt-3 flex flex-wrap gap-2">
                            <button
                              className="btn-primary !py-1.5 text-sm"
                              onClick={() => void answerApproval("once")}
                            >
                              Allow once
                            </button>
                            <button
                              className="btn-ghost !py-1.5 text-sm"
                              onClick={() => void answerApproval("always")}
                            >
                              Allow always for this session
                            </button>
                            <button
                              className="btn-ghost !py-1.5 text-sm"
                              onClick={() => void answerApproval("deny")}
                            >
                              Deny
                            </button>
                          </div>
                        </div>
                      )}
                  </div>
                )}
              {liveRun && liveRun.status === "capped" && (
                <div className="rounded-lg border border-amber-500 bg-amber-50 p-4 dark:bg-amber-950">
                  <p className="text-sm text-amber-900 dark:text-amber-100">
                    I stopped after {liveRun.max_steps} steps — ask me to
                    continue.
                  </p>
                  <button
                    className="btn-primary mt-3 !py-1.5 text-sm"
                    onClick={() => void continueRun()}
                  >
                    ▶ Continue the run
                  </button>
                </div>
              )}
              <div ref={threadEndRef} />
            </div>
            <div className="card mt-6">{composer}</div>
          </div>
        )}
      </div>
    </div>
  );
}

function SessionRow({
  session,
  active,
  renaming,
  renameValue,
  onRenameValue,
  onRenameStart,
  onRenameDone,
  onOpen,
  onDelete,
}: {
  session: ChatSession;
  active: boolean;
  renaming: boolean;
  renameValue: string;
  onRenameValue: (v: string) => void;
  onRenameStart: () => void;
  onRenameDone: () => void;
  onOpen: () => void;
  onDelete: () => void;
}) {
  return (
    <li
      className={`group flex items-center gap-1 rounded-md px-2 py-1.5 text-sm ${
        active ? "bg-teal-50 font-medium dark:bg-teal-950" : "hover:bg-gray-100 dark:hover:bg-slate-800"
      }`}
    >
      {renaming ? (
        <input
          className="input !py-1 text-sm"
          value={renameValue}
          autoFocus
          onChange={(e) => onRenameValue(e.target.value)}
          onBlur={onRenameDone}
          onKeyDown={(e) => {
            if (e.key === "Enter") onRenameDone();
            if (e.key === "Escape") onRenameDone();
          }}
          aria-label="Session title"
        />
      ) : (
        <button className="min-w-0 flex-1 truncate text-left" onClick={onOpen} title={session.title}>
          {session.title}
        </button>
      )}
      <span className="shrink-0 text-xs text-gray-400">{session.message_count}</span>
      <button
        className="shrink-0 px-1 text-xs text-gray-400 hover:text-gray-700"
        onClick={onRenameStart}
        title="Rename"
      >
        ✎
      </button>
      <button
        className="shrink-0 px-1 text-xs text-gray-400 hover:text-red-600"
        onClick={onDelete}
        title="Delete session"
      >
        ✕
      </button>
    </li>
  );
}
