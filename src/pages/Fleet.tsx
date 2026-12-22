import {
  useCallback, useEffect, useRef, useState,
} from "react";
import {
  fleetApi, statusLabel, triggerLabel, WEEKDAYS,
  type DesignCapture, type FleetLayout, type FleetOverview,
  type FleetPane, type FleetReview, type Orchestration,
  type PaneKind, type SearchItem, type TerminalSnapshot,
} from "../lib/fleet";
import { employeesApi } from "../lib/employees";
import { getSidecarInfo } from "../lib/sidecar";
import { LabelBar, LabelChips, useLabels }
  from "../components/Labels";
import { labelsApi, type LabelEntityType } from "../lib/labels";
import CreateAgentDialog from "../components/CreateAgentDialog";
import type { LicenseState } from "../lib/types";

type Tab = "fleet" | "automations" | "ide" | "orchestrate"
  | "review" | "anywhere";
const TABS: { id: Tab; label: string }[] = [
  { id: "fleet", label: "Fleet" },
  { id: "automations", label: "Automations" },
  { id: "ide", label: "Agent IDE" },
  { id: "orchestrate", label: "Orchestrate" },
  { id: "review", label: "Review" },
  { id: "anywhere", label: "Run anywhere" },
];
const STATUS_CLASS: Record<string, string> = {
  idle: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200",
  running: "bg-teal-100 text-teal-800 dark:bg-teal-900 dark:text-teal-200",
  needs_approval:
    "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200",
  needs_review:
    "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200",
  error: "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200",
  done: "bg-teal-100 text-teal-800 dark:bg-teal-900 dark:text-teal-200",
};

function Badge({ status }: { status: string }) {
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs font-semibold ${
      STATUS_CLASS[status] ?? STATUS_CLASS.idle}`}>
      {statusLabel(status)}
    </span>
  );
}

interface SpeechRecognitionLike {
  lang: string; continuous: boolean; interimResults: boolean;
  onresult: ((e: { results: { transcript: string }[][] }) => void)
    | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void; stop: () => void;
}

function DictateButton(
  { onText }: { onText: (text: string) => void }) {
  const [listening, setListening] = useState(false);
  const [note, setNote] = useState("");
  const start = () => {
    const w = window as unknown as {
      SpeechRecognition?: new () => SpeechRecognitionLike;
      webkitSpeechRecognition?: new () => SpeechRecognitionLike;
    };
    const Ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
    if (!Ctor) {
      setNote("Dictation is not available in this webview. "
        + "Configure a speech-to-text provider in the Hub as the "
        + "fallback — Fleet never sends audio anywhere by itself.");
      return;
    }
    const recognition = new Ctor();
    recognition.lang = navigator.language || "en-US";
    recognition.continuous = false;
    recognition.interimResults = false;
    recognition.onresult = (event) => {
      const text = event.results?.[0]?.[0]?.transcript ?? "";
      if (text) onText(text);
    };
    recognition.onerror = (event) =>
      setNote(`Dictation stopped: ${event.error}`);
    recognition.onend = () => setListening(false);
    setListening(true);
    recognition.start();
  };
  return (
    <span className="inline-flex items-center gap-2">
      <button className="btn-ghost" onClick={start}
        disabled={listening} title="Dictate (browser speech-to-text)">
        {listening ? "Listening…" : "Dictate"}
      </button>
      {note && <span className="text-xs opacity-70">{note}</span>}
    </span>
  );
}

export default function Fleet(
  { readOnly, license }:
  { readOnly?: boolean; license?: LicenseState }) {
  const [tab, setTab] = useState<Tab>("fleet");
  const [createOpen, setCreateOpen] = useState(false);
  const [data, setData] = useState<FleetOverview | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // Ctrl+K jump-anywhere
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteQuery, setPaletteQuery] = useState("");
  const [paletteItems, setPaletteItems] = useState<SearchItem[]>([]);

  // Automations form
  const [sched, setSched] = useState({
    name: "", agent: "", prompt: "", kind: "time", time: "09:00",
    weekdays: [0, 1, 2, 3, 4], event: "pull_request.opened",
    repo: "", branch: "", poll: 15, webhookEvent: "",
    requireApproval: false,
  });
  const [webhookSecret, setWebhookSecret] = useState("");
  const [githubPayload, setGithubPayload] = useState("");

  // IDE panes
  const [panes, setPanes] = useState<FleetPane[]>([
    { id: "pane-agent", kind: "agent", title: "Agent chat", ref: "" },
    { id: "pane-term", kind: "terminal", title: "Terminal", ref: "" },
    { id: "pane-diff", kind: "diff", title: "Diff", ref: "" },
  ]);
  const [ratios, setRatios] = useState([0.4, 0.35, 0.25]);
  const [layoutName, setLayoutName] = useState("My IDE");
  const panesRef = useRef<HTMLDivElement | null>(null);

  // Chat / conversation
  const [chatAgent, setChatAgent] = useState("");
  const [chatInput, setChatInput] = useState("");
  const [chatLog, setChatLog] = useState<
    { role: string; content: string }[]>([]);
  const [conversationId, setConversationId] = useState("");

  // Terminal
  const [terminal, setTerminal] = useState<TerminalSnapshot | null>(
    null);
  const [termCommand, setTermCommand] = useState("");
  const [termCwd, setTermCwd] = useState("");
  const [termInput, setTermInput] = useState("");

  // Browser / design mode
  const [previewUrl, setPreviewUrl] = useState("");
  const [previewHtml, setPreviewHtml] = useState(
    "<div class='card' style='padding:16px'>"
    + "<button id='buy' style='background:teal;color:white'>"
    + "Buy now</button></div>");
  const [designMode, setDesignMode] = useState(false);
  const [pickerScript, setPickerScript] = useState("");
  const [capture, setCapture] = useState<DesignCapture | null>(null);

  // Diff pane / review
  const [diffText, setDiffText] = useState("");
  const [draft, setDraft] = useState(
    { commit_message: "", pr_body: "" });
  const [reviewTitle, setReviewTitle] = useState("");
  const [openReview, setOpenReview] = useState<FleetReview | null>(
    null);
  const [commentDraft, setCommentDraft] = useState(
    { file: "", line: 1, body: "" });
  const [checkPayload, setCheckPayload] = useState("");

  // Issues
  const [issueForm, setIssueForm] = useState({
    provider: "github", repo: "", team: "", token: "",
    project: "", agent: "",
  });
  const [issues, setIssues] = useState<
    { id: string; number: string | number; title: string;
      body: string; url: string; labels: string[] }[]>([]);
  const [issueNote, setIssueNote] = useState("");

  // Orchestrate
  const [orchForm, setOrchForm] = useState({
    title: "", task: "", workers: "", project: "",
    useWorktrees: false,
  });
  const [decisions, setDecisions] = useState<
    Record<string, string>>({});
  const [mergeApproved, setMergeApproved] = useState(false);

  // Run anywhere
  const [hostForm, setHostForm] = useState({
    name: "", host: "", user: "", port: 22, key_path: "",
    remote_dir: "",
  });
  const [remoteCommand, setRemoteCommand] = useState(
    "claude -p 'run the tests and fix failures'");
  const [remoteApproved, setRemoteApproved] = useState(false);
  const [hostOutput, setHostOutput] = useState("");
  const [pairing, setPairing] = useState<{
    code: string; url: string; qr_data_url: string;
    expires_at: string; note: string; kind: string;
  } | null>(null);
  const [lanBase, setLanBase] = useState("");

  const refresh = useCallback(async () => {
    try {
      const overview = await fleetApi.overview();
      setData(overview);
      setChatAgent((prev) => prev
        || overview.agents.find((a) => a.kind === "employee")?.id
        || overview.agents[0]?.id || "");
      setSched((prev) => ({ ...prev,
        agent: prev.agent || overview.agents[0]?.id || "" }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    void getSidecarInfo().then((info) => setLanBase(info.url));
    void fleetApi.designPicker()
      .then((r) => setPickerScript(r.picker_script))
      .catch(() => undefined);
  }, []);

  // Ctrl+K / Cmd+K palette
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey)
          && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
      if (event.key === "Escape") setPaletteOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    if (!paletteOpen) return;
    void fleetApi.search(paletteQuery)
      .then((r) => setPaletteItems(r.items))
      .catch(() => setPaletteItems([]));
  }, [paletteOpen, paletteQuery]);

  // Design Mode picks from the preview iframe (srcdoc/same-origin).
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      const msg = event.data as {
        type?: string; selector?: string; html?: string;
        text?: string; tag?: string;
        styles?: Record<string, string>;
      };
      if (msg?.type !== "localbotz-design-pick") return;
      const picked: DesignCapture = {
        tag: msg.tag ?? "", selector: msg.selector ?? "",
        html: msg.html ?? "", text: msg.text ?? "",
        attributes: {}, styles: msg.styles ?? {},
        source: "iframe-picker",
      };
      setCapture(picked);
      setNotice(`Picked ${picked.selector} — copy it into the `
        + "agent chat from the Design Mode panel.");
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  // Terminal polling while a session is open.
  useEffect(() => {
    if (!terminal?.running) return;
    const timer = window.setInterval(() => {
      void fleetApi.pollTerminal(terminal.id)
        .then((r) => setTerminal(r.terminal))
        .catch(() => undefined);
    }, 1200);
    return () => window.clearInterval(timer);
  }, [terminal?.id, terminal?.running]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };

  const jumpTo = (item: SearchItem) => {
    setPaletteOpen(false);
    if (item.kind === "agent" || item.kind === "cli-agent") {
      setTab("ide");
      if (item.kind === "agent") setChatAgent(item.id);
    } else if (item.kind === "automation") setTab("automations");
    else if (item.kind === "layout") {
      const layout = data?.layouts.find((l) => l.id === item.id);
      if (layout) restoreLayout(layout);
      setTab("ide");
    } else if (item.kind === "host") setTab("anywhere");
    else if (item.kind === "workspace" || item.kind === "repo") {
      setTab("orchestrate");
      setOrchForm((f) => ({ ...f, project: item.subtitle || f.project }));
    } else setTab("fleet");
  };

  const restoreLayout = (layout: FleetLayout) => {
    setPanes(layout.panes);
    setRatios(layout.ratios);
    setLayoutName(layout.name);
  };

  const dragDivider = (index: number) =>
    (event: React.PointerEvent) => {
      const container = panesRef.current;
      if (!container) return;
      const rect = container.getBoundingClientRect();
      const move = (ev: PointerEvent) => {
        const fraction = (ev.clientX - rect.left) / rect.width;
        setRatios((prev) => {
          const next = [...prev];
          const before = next.slice(0, index)
            .reduce((a, b) => a + b, 0);
          const pair = next[index] + next[index + 1];
          const left = Math.min(Math.max(fraction - before, 0.08),
            pair - 0.08);
          next[index] = left;
          next[index + 1] = pair - left;
          return next;
        });
      };
      const up = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", up);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
      event.preventDefault();
    };

  const sendChat = () => act(async () => {
    const prompt = chatInput.trim();
    if (!prompt) return "Write a message first.";
    setChatInput("");
    setChatLog((log) => [...log, { role: "user", content: prompt }]);
    let convId = conversationId;
    if (!convId) {
      const created = await fleetApi.createConversation({
        title: "Fleet chat", agent: chatAgent, mode: "chat",
        messages: chatLog,
      });
      convId = created.conversation.id;
      setConversationId(convId);
    }
    await fleetApi.messageConversation(convId, "user", prompt);
    const task = await employeesApi.createTask(
      chatAgent, prompt, "general");
    const answer = task.task.answer
      || `Task ${task.task.code} is ${task.task.status}.`;
    setChatLog((log) => [...log,
      { role: "assistant", content: answer }]);
    await fleetApi.messageConversation(convId, "assistant", answer);
    return `Agent replied (task ${task.task.code}).`;
  });

  const moveConversation = (toMode: "chat" | "terminal") =>
    act(async () => {
      let convId = conversationId;
      if (!convId) {
        const created = await fleetApi.createConversation({
          title: "Fleet chat", agent: chatAgent, mode: "chat",
          messages: chatLog,
        });
        convId = created.conversation.id;
        setConversationId(convId);
      }
      const moved = await fleetApi.convertConversation(
        convId, toMode,
        toMode === "terminal" ? termCommand : "", termCwd);
      if (moved.conversation.terminal) {
        setTerminal(moved.conversation.terminal);
      }
      if (toMode === "chat") {
        setChatLog(moved.conversation.messages);
      }
      return toMode === "terminal"
        ? "Conversation moved to the terminal — the transcript was "
          + "sent as context. Type the CLI agent command first if "
          + "no session started."
        : "Conversation moved back to chat, terminal output "
          + "included in the transcript.";
    });

  const employeeLabels = useLabels("agent", "employee");
  const botLabels = useLabels("agent", "bot");
  const [checkedFleet, setCheckedFleet] = useState<string[]>([]);
  const fleetLabelId = employeeLabels.filterId;
  const setFleetLabelId = (id: string) => {
    employeeLabels.setFilterId(id);
    botLabels.setFilterId(id);
  };
  const fleetAssignments = (agent: { kind: string; id: string }) =>
    (agent.kind === "employee"
      ? employeeLabels.assignments[agent.id]
      : botLabels.assignments[agent.id]) ?? [];
  const fleetMatches = (agent: { kind: string; id: string }) =>
    !fleetLabelId
    || fleetAssignments(agent).some((l) => l.id === fleetLabelId);
  const bulkFleetLabels = async (labelId: string,
    keys: string[], remove: boolean) => {
    let changed = 0;
    for (const kind of ["employee", "bot"] as LabelEntityType[]) {
      const ids = keys.filter((k) => k.startsWith(`${kind}:`))
        .map((k) => k.slice(kind.length + 1));
      if (!ids.length) continue;
      if (remove) {
        changed += (await labelsApi.bulkUnassign(
          labelId, kind, ids)).removed;
      } else {
        changed += (await labelsApi.bulkAssign(
          labelId, kind, ids)).added;
      }
    }
    await Promise.all([employeeLabels.reloadLabels(),
      botLabels.reloadLabels()]);
    return remove
      ? `Removed the label from ${changed} agents.`
      : `Labelled ${changed} agents.`;
  };
  const allAgents = data?.agents ?? [];
  const agents = allAgents.filter(fleetMatches);
  const agentOptions = allAgents.map((a) => a.id);

  return (
    <div>
      <h1 className="page-title">Fleet &amp; Agent IDE</h1>
      <p className="page-sub">
        Every bot and AI employee in one place — schedules, triggers
        and automations, chat or terminal panes side by side,
        orchestrated workers in git worktrees, diff review, and
        running agents on other machines. Press Ctrl+K to jump
        anywhere.
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
        <button className="btn-ghost"
          onClick={() => setPaletteOpen(true)}>
          Jump anywhere (Ctrl+K)
        </button>
        <button className="btn-ghost" disabled={busy}
          onClick={() => void refresh()}>Refresh</button>
        <button className="btn-primary" disabled={readOnly}
          onClick={() => setCreateOpen(true)}>
          + Add agent
        </button>
      </div>
      {createOpen && (
        <CreateAgentDialog
          plan={license?.claims?.plan ?? "free"}
          licenseStatus={license?.status}
          readOnly={readOnly}
          onClose={() => setCreateOpen(false)}
          onCreated={(employee) => {
            setNotice(
              `Created ${employee.name} (@${employee.handle}) — ` +
              `device: ${employee.device?.kind ?? "auto"}.`);
            void refresh();
          }}
          onOpenFleet={() => {
            setCreateOpen(false);
            setTab("anywhere");
          }}
        />
      )}
      {readOnly && (
        <div className="card mt-4 border-amber-300">
          Read-only mode: you can look, but runs and changes are
          paused until the licence is active again.
        </div>
      )}
      {notice && <div className="card mt-4 border-emerald-300">
        {notice}</div>}
      {error && <div className="card mt-4 border-red-300">{error}</div>}
      {data?.note && tab === "fleet" && (
        <div className="card mt-4">{data.note}</div>)}

      {paletteOpen && (
        <div className="fixed inset-0 z-50 flex items-start
          justify-center bg-black/50 p-4"
          onClick={() => setPaletteOpen(false)}>
          <div className="card mt-16 w-full max-w-xl"
            onClick={(e) => e.stopPropagation()}>
            <input className="input" autoFocus
              placeholder="Search workspaces, tabs, repos, agents…"
              value={paletteQuery}
              onChange={(e) => setPaletteQuery(e.target.value)} />
            <div className="mt-2 grid max-h-80 gap-1 overflow-auto">
              {paletteItems.map((item) => (
                <button key={`${item.kind}-${item.id}`}
                  className="btn-ghost text-left"
                  onClick={() => jumpTo(item)}>
                  <span className="font-semibold">{item.title}</span>
                  <span className="opacity-70">
                    {" "}· {item.kind} · {item.subtitle}</span>
                </button>
              ))}
              {paletteItems.length === 0 && (
                <p className="opacity-70">Nothing matches yet.</p>)}
            </div>
          </div>
        </div>
      )}

      {tab === "fleet" && data && (
        <div>
          <div className="mt-4 grid gap-3 sm:grid-cols-4">
            {(["idle", "running", "needs_approval", "error"] as const)
              .map((status) => (
                <div key={status} className="card">
                  <div className="text-2xl font-bold">
                    {data.counts[status]}</div>
                  <Badge status={status} />
                </div>
              ))}
          </div>

          {data.approvals.length > 0 && (
            <div className="card mt-4 border-amber-300">
              <h2 className="font-semibold">Waiting for your approval</h2>
              {data.approvals.map((approval) => (
                <div key={approval.id}
                  className="mt-3 border-t pt-3">
                  <div className="font-semibold">{approval.title}</div>
                  <div className="text-sm opacity-80">
                    {approval.agent} · {approval.created_at}</div>
                  <pre className="mt-1 whitespace-pre-wrap text-sm">
                    {approval.detail}</pre>
                  <div className="mt-2 flex gap-2">
                    <button className="btn-primary" disabled={busy}
                      onClick={() => void act(async () => {
                        await fleetApi.decideApproval(
                          approval.id, "approve");
                        return "Approved and run.";
                      })}>Approve</button>
                    <button className="btn-ghost" disabled={busy}
                      onClick={() => void act(async () => {
                        await fleetApi.decideApproval(
                          approval.id, "reject");
                        return "Rejected — nothing ran.";
                      })}>Reject</button>
                  </div>
                </div>
              ))}
              <p className="mt-2 text-sm opacity-70">
                You can also approve from your phone — see
                Run anywhere &gt; Mobile companion.</p>
            </div>
          )}

          <h2 className="mt-5 font-semibold">Bots &amp; employees</h2>
          <div className="mt-2">
            <LabelBar kind="agent" entityType="employee"
              labels={employeeLabels.labels}
              filterId={fleetLabelId} onFilter={setFleetLabelId}
              selectedIds={checkedFleet} readOnly={readOnly}
              noun="agents" onBulk={bulkFleetLabels}
              onChanged={setNotice} />
          </div>
          <div className="mt-3 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {agents.map((agent) => (
              <div key={`${agent.kind}-${agent.id}`} className="card">
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-2">
                    <input type="checkbox"
                      checked={checkedFleet.includes(
                        `${agent.kind}:${agent.id}`)}
                      aria-label={`Select ${agent.name} for bulk labelling`}
                      onChange={(ev) => setCheckedFleet((prev) =>
                        ev.target.checked
                          ? [...new Set([...prev,
                            `${agent.kind}:${agent.id}`])]
                          : prev.filter((k) =>
                            k !== `${agent.kind}:${agent.id}`))} />
                    <span className="font-semibold">{agent.name}</span>
                  </span>
                  <Badge status={agent.status} />
                </div>
                <div className="mt-1">
                  <LabelChips labels={fleetAssignments(agent)} />
                </div>
                <div className="mt-1 text-sm opacity-80">
                  {agent.kind} · {agent.role}
                  {agent.department ? ` · ${agent.department}` : ""}
                </div>
                <div className="mt-2 grid gap-1 text-sm">
                  <span>Model: {agent.model || "app default"}</span>
                  <span>Last run: {agent.last_run_at || "never"}
                    {agent.last_task ? ` (${agent.last_task})` : ""}
                  </span>
                  <span>Open tasks: {agent.tasks_open}</span>
                </div>
                <button className="btn-ghost mt-3"
                  onClick={() => {
                    setChatAgent(agent.id); setTab("ide");
                  }}>Open in Agent IDE</button>
              </div>
            ))}
            {agents.length === 0 && (
              <div className="card opacity-80">
                {fleetLabelId
                  ? "No agents carry this label yet."
                  : "No agents yet. Create an AI employee or a bot "
                    + "and it will show up here with its status "
                    + "and model."}</div>
            )}
          </div>

          <h2 className="mt-5 font-semibold">Installed CLI agents</h2>
          <div className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {data.cli_agents.map((agent) => (
              <div key={agent.id} className="card">
                <div className="flex items-center justify-between">
                  <span className="font-semibold">{agent.name}</span>
                  <span className="text-sm opacity-80">
                    {agent.installed
                      ? `installed${agent.command
                        ? ` · ${agent.command}` : ""}`
                      : "not installed"}
                  </span>
                </div>
                <p className="mt-1 text-sm opacity-80">{agent.note}</p>
                {agent.installed && agent.command && (
                  <button className="btn-ghost mt-2" disabled={busy}
                    onClick={() => void act(async () => {
                      const started = await fleetApi.startTerminal({
                        agent_id: agent.id, cwd: termCwd });
                      setTerminal(started.terminal);
                      setTab("ide");
                      return `${agent.name} started in the `
                        + "terminal pane.";
                    })}>Open in terminal</button>
                )}
              </div>
            ))}
          </div>

          <h2 className="mt-5 font-semibold">Recent runs</h2>
          <div className="card mt-3 grid gap-2">
            {data.runs.slice(0, 15).map((run) => (
              <div key={run.id} className="flex flex-wrap items-center
                gap-2 text-sm">
                <Badge status={run.status} />
                <span className="font-semibold">{run.title}</span>
                <span className="opacity-70">
                  {run.agent} · {run.source} · {run.started_at}</span>
                {(run.result || run.error) && (
                  <span className="w-full whitespace-pre-wrap
                    opacity-80">{run.error || run.result}</span>)}
              </div>
            ))}
            {data.runs.length === 0 && (
              <span className="opacity-70">
                No automation runs yet.</span>)}
          </div>
        </div>
      )}

      {tab === "automations" && data && (
        <div>
          <h2 className="mt-5 font-semibold">Automation templates</h2>
          <div className="mt-3 grid gap-4 md:grid-cols-2">
            {data.templates.map((template) => (
              <div key={template.id} className="card">
                <div className="font-semibold">{template.name}</div>
                <p className="mt-1 text-sm opacity-80">
                  {template.description}</p>
                <p className="mt-1 text-sm opacity-70">
                  {triggerLabel(template.trigger)}</p>
                <div className="mt-2 flex items-center gap-2">
                  <select className="input" value={sched.agent}
                    onChange={(e) => setSched(
                      { ...sched, agent: e.target.value })}>
                    {agentOptions.map((id) => (
                      <option key={id} value={id}>{id}</option>))}
                  </select>
                  <button className="btn-primary" disabled={busy}
                    onClick={() => void act(async () => {
                      await fleetApi.createSchedule({
                        template_id: template.id,
                        agent: sched.agent });
                      return `Template "${template.name}" added.`;
                    })}>Add automation</button>
                </div>
              </div>
            ))}
          </div>

          <div className="card mt-4">
            <h2 className="font-semibold">New schedule / trigger</h2>
            <div className="mt-3 grid gap-2 md:grid-cols-2">
              <input className="input" placeholder="Name"
                value={sched.name}
                onChange={(e) => setSched(
                  { ...sched, name: e.target.value })} />
              <select className="input" value={sched.agent}
                onChange={(e) => setSched(
                  { ...sched, agent: e.target.value })}>
                <option value="">Pick an agent…</option>
                {agentOptions.map((id) => (
                  <option key={id} value={id}>{id}</option>))}
              </select>
              <select className="input" value={sched.kind}
                onChange={(e) => setSched(
                  { ...sched, kind: e.target.value })}>
                <option value="time">On a schedule (weekday + time)</option>
                <option value="github">GitHub event (PR / checks)</option>
                <option value="webhook">Inbound webhook</option>
              </select>
              {sched.kind === "time" && (
                <span className="flex items-center gap-2">
                  <input className="input" type="time"
                    value={sched.time}
                    onChange={(e) => setSched(
                      { ...sched, time: e.target.value })} />
                  <span className="text-sm opacity-70">UTC</span>
                </span>
              )}
              {sched.kind === "github" && (
                <>
                  <select className="input" value={sched.event}
                    onChange={(e) => setSched(
                      { ...sched, event: e.target.value })}>
                    <option value="pull_request.opened">
                      Pull request opened</option>
                    <option value="pull_request.synchronize">
                      Pull request updated</option>
                    <option value="check_run.failed">
                      Check run failed</option>
                    <option value="check_suite.failed">
                      Check suite failed</option>
                    <option value="workflow_run.failed">
                      Workflow run failed</option>
                    <option value="issues.opened">Issue opened</option>
                    <option value="push">Push</option>
                  </select>
                  <input className="input"
                    placeholder="owner/repo (optional)"
                    value={sched.repo}
                    onChange={(e) => setSched(
                      { ...sched, repo: e.target.value })} />
                  <input className="input"
                    placeholder="Branch filter (optional)"
                    value={sched.branch}
                    onChange={(e) => setSched(
                      { ...sched, branch: e.target.value })} />
                  <label className="text-sm">Poll GitHub every
                    <input className="input ml-2 w-24" type="number"
                      value={sched.poll}
                      onChange={(e) => setSched({ ...sched,
                        poll: Number(e.target.value) })} />
                    minutes (when no webhook endpoint is public)
                  </label>
                </>
              )}
              {sched.kind === "webhook" && (
                <input className="input"
                  placeholder="Event name filter (optional)"
                  value={sched.webhookEvent}
                  onChange={(e) => setSched(
                    { ...sched, webhookEvent: e.target.value })} />
              )}
            </div>
            {sched.kind === "time" && (
              <div className="mt-2 flex flex-wrap gap-2">
                {WEEKDAYS.map((day, index) => (
                  <button key={day}
                    className={sched.weekdays.includes(index)
                      ? "btn-primary" : "btn-ghost"}
                    onClick={() => setSched({ ...sched,
                      weekdays: sched.weekdays.includes(index)
                        ? sched.weekdays.filter((d) => d !== index)
                        : [...sched.weekdays, index].sort() })}>
                    {day}</button>
                ))}
              </div>
            )}
            <textarea className="input mt-3" rows={3}
              placeholder="What should the agent do?"
              value={sched.prompt}
              onChange={(e) => setSched(
                { ...sched, prompt: e.target.value })} />
            <div className="mt-2 flex flex-wrap items-center gap-3">
              <DictateButton onText={(text) => setSched(
                (f) => ({ ...f, prompt: `${f.prompt} ${text}`.trim() }))} />
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={sched.requireApproval}
                  onChange={(e) => setSched({ ...sched,
                    requireApproval: e.target.checked })} />
                Ask me before each run (desktop + phone)
              </label>
              <button className="btn-primary" disabled={busy}
                onClick={() => void act(async () => {
                  const trigger = sched.kind === "time"
                    ? { kind: "time", time: sched.time,
                        weekdays: sched.weekdays }
                    : sched.kind === "github"
                    ? { kind: "github", event: sched.event,
                        repo: sched.repo, branch: sched.branch,
                        poll_minutes: sched.poll }
                    : { kind: "webhook",
                        event: sched.webhookEvent };
                  const created = await fleetApi.createSchedule({
                    name: sched.name || "Automation",
                    agent: sched.agent, prompt: sched.prompt,
                    trigger,
                    require_approval: sched.requireApproval,
                  });
                  if (created.schedule.webhook_secret) {
                    setWebhookSecret(
                      `${created.schedule.webhook_path} · `
                      + `X-Fleet-Token: `
                      + created.schedule.webhook_secret);
                  }
                  return "Automation saved.";
                })}>Save automation</button>
              <button className="btn-ghost" disabled={busy}
                onClick={() => void act(async () => {
                  const due = await fleetApi.runDue();
                  return due.runs.length
                    ? `${due.runs.length} due automation(s) ran.`
                    : "Nothing is due right now.";
                })}>Run due now</button>
            </div>
            {webhookSecret && (
              <p className="mt-2 break-all text-sm">
                Webhook (secret shown once): {webhookSecret}</p>)}
          </div>

          <h2 className="mt-5 font-semibold">Your automations</h2>
          <div className="mt-3 grid gap-3">
            {data.schedules.map((schedule) => (
              <div key={schedule.id} className="card">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold">{schedule.name}</span>
                  <span className="text-sm opacity-70">
                    {triggerLabel(schedule.trigger)} ·{" "}
                    {schedule.agent}</span>
                  {schedule.last_status
                    && <Badge status={schedule.last_status} />}
                </div>
                <p className="mt-1 whitespace-pre-wrap text-sm
                  opacity-80">{schedule.prompt}</p>
                <p className="mt-1 text-sm opacity-70">
                  {schedule.next_run_at
                    ? `Next run ${schedule.next_run_at}`
                    : schedule.webhook_path
                    ? `POST ${schedule.webhook_path} with the `
                      + "X-Fleet-Token header"
                    : "Event-triggered"}
                  {schedule.last_run_at
                    ? ` · last run ${schedule.last_run_at}` : ""}
                </p>
                <div className="mt-2 flex flex-wrap gap-2">
                  <button className="btn-primary" disabled={busy}
                    onClick={() => void act(async () => {
                      const run = await fleetApi.runSchedule(
                        schedule.id, true);
                      return `Run ${run.run.status}: `
                        + (run.run.result || run.run.error);
                    })}>Run now</button>
                  <button className="btn-ghost" disabled={busy}
                    onClick={() => void act(async () => {
                      await fleetApi.updateSchedule(schedule.id,
                        { enabled: !schedule.enabled });
                      return schedule.enabled
                        ? "Automation switched off."
                        : "Automation switched on.";
                    })}>{schedule.enabled ? "Switch off"
                      : "Switch on"}</button>
                  <button className="btn-ghost" disabled={busy}
                    onClick={() => void act(async () => {
                      await fleetApi.deleteSchedule(schedule.id);
                      return "Automation deleted.";
                    })}>Delete</button>
                </div>
              </div>
            ))}
            {data.schedules.length === 0 && (
              <div className="card opacity-80">
                No automations yet — add a template above, e.g.
                nightly dependency updates or weekly triage.</div>)}
          </div>

          <div className="card mt-4">
            <h2 className="font-semibold">
              Test a GitHub event payload</h2>
            <p className="text-sm opacity-80">
              Paste a GitHub webhook payload (PR opened, check
              failed…) and Fleet runs every matching automation —
              the same path polling uses.</p>
            <textarea className="input mt-2" rows={4}
              placeholder='{"action":"opened","pull_request":{...}}'
              value={githubPayload}
              onChange={(e) => setGithubPayload(e.target.value)} />
            <button className="btn-ghost mt-2" disabled={busy}
              onClick={() => void act(async () => {
                const result = await fleetApi.githubEvent(
                  JSON.parse(githubPayload || "{}"));
                return `${result.summary}: ${result.matched} `
                  + "automation(s) matched and ran.";
              })}>Send event</button>
          </div>

          <h2 className="mt-5 font-semibold">Run history</h2>
          <div className="card mt-3 grid gap-2">
            {data.runs.map((run) => (
              <div key={run.id} className="text-sm">
                <Badge status={run.status} />{" "}
                <span className="font-semibold">{run.title}</span>{" "}
                <span className="opacity-70">
                  {run.agent} · {run.source} · {run.started_at}
                  {run.finished_at ? ` → ${run.finished_at}` : ""}
                </span>
                {(run.result || run.error) && (
                  <div className="whitespace-pre-wrap opacity-80">
                    {run.error || run.result}</div>)}
              </div>
            ))}
            {data.runs.length === 0 && (
              <span className="opacity-70">No runs yet.</span>)}
          </div>
        </div>
      )}

      {tab === "ide" && data && (
        <div>
          <div className="card mt-4">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">Split panes</span>
              {(["agent", "terminal", "browser", "diff"] as PaneKind[])
                .map((kind) => (
                  <button key={kind} className="btn-ghost"
                    disabled={panes.length >= 8}
                    onClick={() => {
                      setPanes([...panes, {
                        id: `pane-${Date.now()}`, kind,
                        title: kind, ref: "" }]);
                      setRatios([...ratios.map(
                        (r) => r * (panes.length
                          / (panes.length + 1))),
                        1 / (panes.length + 1)]);
                    }}>+ {kind}</button>
                ))}
              <input className="input w-44" value={layoutName}
                onChange={(e) => setLayoutName(e.target.value)}
                placeholder="Layout name" />
              <button className="btn-primary" disabled={busy}
                onClick={() => void act(async () => {
                  await fleetApi.saveLayout({
                    name: layoutName, panes, ratios,
                    direction: "row" });
                  return `Layout "${layoutName}" saved — restore `
                    + "it any time below.";
                })}>Save layout</button>
            </div>
            {data.layouts.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-2">
                {data.layouts.map((layout) => (
                  <span key={layout.id}
                    className="inline-flex items-center gap-1">
                    <button className="btn-ghost"
                      onClick={() => restoreLayout(layout)}>
                      {layout.name} ({layout.panes.length} panes)
                    </button>
                    <button className="btn-ghost" disabled={busy}
                      title="Delete layout"
                      onClick={() => void act(async () => {
                        await fleetApi.deleteLayout(layout.id);
                        return "Layout deleted.";
                      })}>×</button>
                  </span>
                ))}
              </div>
            )}
            <p className="mt-2 text-sm opacity-70">
              Drag the dividers between panes to resize. Layouts are
              validated and restored exactly as saved.</p>
          </div>

          <div ref={panesRef}
            className="mt-4 flex min-h-[480px] items-stretch">
            {panes.map((pane, index) => (
              <div key={pane.id} className="flex items-stretch"
                style={{ width: `${(ratios[index] ?? 0.25) * 100}%` }}>
                <div className="card min-w-0 flex-1 overflow-auto">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold capitalize">
                      {pane.title || pane.kind}</span>
                    <button className="btn-ghost"
                      disabled={panes.length <= 1}
                      onClick={() => {
                        const next = panes.filter(
                          (_, i) => i !== index);
                        setPanes(next);
                        setRatios(next.map(() => 1 / next.length));
                      }}>×</button>
                  </div>
                  {pane.kind === "agent" || pane.kind === "chat" ? (
                    <div className="mt-2 grid gap-2">
                      <select className="input" value={chatAgent}
                        onChange={(e) => setChatAgent(e.target.value)}>
                        <option value="">Pick an employee…</option>
                        {allAgents.filter((a) => a.kind === "employee")
                          .map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.name} ({a.model})</option>))}
                      </select>
                      <div className="grid max-h-72 gap-2 overflow-auto">
                        {chatLog.map((msg, i) => (
                          <div key={i} className="rounded border p-2
                            text-sm">
                            <span className="font-semibold">
                              {msg.role}: </span>
                            <span className="whitespace-pre-wrap">
                              {msg.content}</span>
                          </div>
                        ))}
                        {chatLog.length === 0 && (
                          <p className="text-sm opacity-70">
                            Chat with the selected employee here, or
                            move the conversation into a terminal.</p>)}
                      </div>
                      <textarea className="input" rows={3}
                        placeholder="Message the agent…"
                        value={chatInput}
                        onChange={(e) => setChatInput(e.target.value)} />
                      <div className="flex flex-wrap gap-2">
                        <button className="btn-primary" disabled={busy}
                          onClick={() => void sendChat()}>Send</button>
                        <DictateButton onText={(text) => setChatInput(
                          (v) => `${v} ${text}`.trim())} />
                        <button className="btn-ghost" disabled={busy}
                          onClick={() => void moveConversation(
                            "terminal")}>
                          Move to terminal</button>
                      </div>
                    </div>
                  ) : pane.kind === "terminal" ? (
                    <div className="mt-2 grid gap-2">
                      <div className="flex flex-wrap gap-2">
                        {data.cli_agents.filter(
                          (a) => a.installed && a.command)
                          .map((a) => (
                            <button key={a.id} className="btn-ghost"
                              disabled={busy}
                              onClick={() => void act(async () => {
                                const started =
                                  await fleetApi.startTerminal({
                                    agent_id: a.id, cwd: termCwd });
                                setTerminal(started.terminal);
                                return `${a.name} running `
                                  + `(${started.terminal.mode} mode).`;
                              })}>{a.name}</button>
                          ))}
                      </div>
                      <input className="input"
                        placeholder="Command, e.g. claude or codex"
                        value={termCommand}
                        onChange={(e) => setTermCommand(
                          e.target.value)} />
                      <input className="input"
                        placeholder="Working folder (optional)"
                        value={termCwd}
                        onChange={(e) => setTermCwd(e.target.value)} />
                      <div className="flex flex-wrap gap-2">
                        <button className="btn-primary" disabled={busy}
                          onClick={() => void act(async () => {
                            const started =
                              await fleetApi.startTerminal({
                                command: termCommand, cwd: termCwd });
                            setTerminal(started.terminal);
                            return `Terminal started `
                              + `(${started.terminal.mode} mode).`
                              + (started.terminal.note
                                ? ` ${started.terminal.note}` : "");
                          })}>Start terminal</button>
                        {terminal && (
                          <button className="btn-ghost" disabled={busy}
                            onClick={() => void act(async () => {
                              await fleetApi.closeTerminal(terminal.id);
                              setTerminal(null);
                              return "Terminal closed.";
                            })}>Close</button>
                        )}
                        <button className="btn-ghost" disabled={busy}
                          onClick={() => void moveConversation("chat")}>
                          Move to chat</button>
                      </div>
                      <pre className="max-h-80 overflow-auto rounded
                        bg-slate-900 p-3 text-xs text-slate-100">
                        {terminal
                          ? terminal.full_output || "(waiting for output…)"
                          : "No terminal session yet. Pick an "
                            + "installed CLI agent above — Claude "
                            + "Code, Codex, OpenCode, Pi, Cline…"}</pre>
                      {terminal?.note && (
                        <p className="text-xs opacity-70">
                          {terminal.note}</p>)}
                      <div className="flex gap-2">
                        <input className="input"
                          placeholder="Type into the terminal…"
                          value={termInput}
                          onChange={(e) => setTermInput(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && terminal) {
                              void fleetApi.sendTerminal(
                                terminal.id, `${termInput}\n`)
                                .then((r) => setTerminal(r.terminal));
                              setTermInput("");
                            }
                          }} />
                        <button className="btn-ghost"
                          disabled={!terminal}
                          onClick={() => {
                            if (!terminal) return;
                            void fleetApi.sendTerminal(
                              terminal.id, `${termInput}\n`)
                              .then((r) => setTerminal(r.terminal));
                            setTermInput("");
                          }}>Send</button>
                      </div>
                    </div>
                  ) : pane.kind === "browser" ? (
                    <div className="mt-2 grid gap-2">
                      <input className="input"
                        placeholder="Preview URL, e.g. http://localhost:3000"
                        value={previewUrl}
                        onChange={(e) => setPreviewUrl(e.target.value)} />
                      <label className="flex items-center gap-2 text-sm">
                        <input type="checkbox" checked={designMode}
                          onChange={(e) => setDesignMode(
                            e.target.checked)} />
                        Design Mode — click an element in the preview
                        to capture its HTML, styles and selector
                      </label>
                      {previewUrl ? (
                        <iframe title="Browser preview"
                          className="h-80 w-full rounded border"
                          src={previewUrl} />
                      ) : (
                        <iframe title="Browser preview (pasted HTML)"
                          className="h-80 w-full rounded border"
                          sandbox="allow-scripts"
                          srcDoc={previewHtml + (designMode
                            ? `<script>${pickerScript}<\/script>`
                            : "")} />
                      )}
                      {previewUrl && designMode && (
                        <p className="text-sm opacity-80">
                          Cross-origin pages cannot be inspected by
                          the picker — paste the page HTML below
                          instead, or preview via pasted HTML
                          (same-origin/srcdoc) where clicking works.
                        </p>
                      )}
                      <textarea className="input" rows={4}
                        placeholder="Paste HTML for the preview / Design Mode fallback…"
                        value={previewHtml}
                        onChange={(e) => setPreviewHtml(
                          e.target.value)} />
                      <button className="btn-ghost" disabled={busy}
                        onClick={() => void act(async () => {
                          const result = await fleetApi.designExtract(
                            previewHtml);
                          setCapture(result.capture);
                          return `Captured ${result.capture.selector}`
                            + " from the pasted HTML.";
                        })}>Extract element from pasted HTML</button>
                      {capture && (
                        <div className="rounded border p-2 text-sm">
                          <div className="font-semibold">
                            {capture.selector}</div>
                          <pre className="mt-1 max-h-40 overflow-auto
                            whitespace-pre-wrap">{capture.html}</pre>
                          <pre className="mt-1 whitespace-pre-wrap">
                            {Object.entries(capture.styles)
                              .map(([k, v]) => `${k}: ${v};`)
                              .join("\n")}</pre>
                          <button className="btn-primary mt-2"
                            onClick={() => {
                              const prompt = capture.prompt
                                ?? `I picked this element in Design `
                                  + `Mode.\nSelector: `
                                  + `\`${capture.selector}\`\n`
                                  + `\`\`\`html\n${capture.html}\n`
                                  + "```";
                              setChatInput((v) =>
                                `${v}\n${prompt}`.trim());
                              setNotice("Design capture copied into "
                                + "the agent chat — add what to "
                                + "change and send.");
                            }}>Copy into agent chat</button>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="mt-2 grid gap-2">
                      <textarea className="input" rows={8}
                        placeholder="Paste a unified diff…"
                        value={diffText}
                        onChange={(e) => setDiffText(e.target.value)} />
                      <div className="flex flex-wrap gap-2">
                        <button className="btn-ghost" disabled={busy}
                          onClick={() => void act(async () => {
                            const result = await fleetApi.draftFromDiff(
                              diffText, reviewTitle);
                            setDraft(result);
                            return "Draft commit message and PR "
                              + "body ready below.";
                          })}>Draft commit + PR</button>
                        <button className="btn-primary" disabled={busy}
                          onClick={() => void act(async () => {
                            const result = await fleetApi.createReview({
                              title: reviewTitle || "Review AI output",
                              agent: chatAgent, diff: diffText });
                            setOpenReview(result.review);
                            setTab("review");
                            return "Review opened — click a line to "
                              + "comment, then send feedback.";
                          })}>Open in Review</button>
                      </div>
                      <input className="input"
                        placeholder="Review / PR title"
                        value={reviewTitle}
                        onChange={(e) => setReviewTitle(e.target.value)} />
                      {draft.commit_message && (
                        <>
                          <label className="text-sm font-semibold">
                            Commit message</label>
                          <textarea className="input" rows={4}
                            value={draft.commit_message}
                            onChange={(e) => setDraft({ ...draft,
                              commit_message: e.target.value })} />
                          <label className="text-sm font-semibold">
                            PR body</label>
                          <textarea className="input" rows={8}
                            value={draft.pr_body}
                            onChange={(e) => setDraft({ ...draft,
                              pr_body: e.target.value })} />
                        </>
                      )}
                    </div>
                  )}
                </div>
                {index < panes.length - 1 && (
                  <div role="separator" aria-label="Resize panes"
                    className="w-2 shrink-0 cursor-col-resize"
                    onPointerDown={dragDivider(index)} />
                )}
              </div>
            ))}
          </div>
          <p className="mt-3 text-sm opacity-70">
            Dictation uses the browser speech-to-text when available
            ({data.dictation.browser}). {data.dictation.fallback}
          </p>
        </div>
      )}

      {tab === "orchestrate" && data && (
        <div>
          <div className="card mt-4">
            <h2 className="font-semibold">Orchestrate a big task</h2>
            <p className="mt-1 text-sm opacity-80">
              A coordinator splits the task (hub model when connected,
              otherwise a rule-based split), each worker agent runs
              its subtask — in its own git worktree when you give a
              project — and you review every worker diff before
              anything merges.</p>
            <div className="mt-3 grid gap-2 md:grid-cols-2">
              <input className="input" placeholder="Title"
                value={orchForm.title}
                onChange={(e) => setOrchForm(
                  { ...orchForm, title: e.target.value })} />
              <input className="input"
                placeholder="Workers, comma separated (employee handles)"
                value={orchForm.workers}
                onChange={(e) => setOrchForm(
                  { ...orchForm, workers: e.target.value })} />
              <input className="input"
                placeholder="Project folder (for git worktrees)"
                value={orchForm.project}
                onChange={(e) => setOrchForm(
                  { ...orchForm, project: e.target.value })} />
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={orchForm.useWorktrees}
                  onChange={(e) => setOrchForm({ ...orchForm,
                    useWorktrees: e.target.checked })} />
                One git worktree per worker (reuses Coding worktrees)
              </label>
            </div>
            <textarea className="input mt-3" rows={5}
              placeholder={"The big task. Bullet lines become subtasks:\n- Backend\n- Frontend\n- Tests"}
              value={orchForm.task}
              onChange={(e) => setOrchForm(
                { ...orchForm, task: e.target.value })} />
            <div className="mt-2 flex flex-wrap gap-2">
              <DictateButton onText={(text) => setOrchForm(
                (f) => ({ ...f, task: `${f.task} ${text}`.trim() }))} />
              <button className="btn-primary" disabled={busy}
                onClick={() => void act(async () => {
                  const workers = orchForm.workers.split(",")
                    .map((w) => w.trim()).filter(Boolean);
                  const result = await fleetApi.orchestrate({
                    title: orchForm.title, task: orchForm.task,
                    workers: workers.length ? workers : agentOptions,
                    project: orchForm.project,
                    use_worktrees: orchForm.useWorktrees,
                  });
                  return `Split into `
                    + `${result.orchestration.subtasks.length} `
                    + "subtask(s) — review each worker below.";
                })}>Split &amp; run workers</button>
            </div>
          </div>

          {data.orchestrations.map((orch: Orchestration) => (
            <div key={orch.id} className="card mt-4">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{orch.title}</span>
                <Badge status={orch.status} />
                <span className="text-sm opacity-70">
                  {orch.project} · {orch.created_at}</span>
              </div>
              <div className="mt-3 grid gap-3">
                {orch.subtasks.map((subtask) => (
                  <div key={subtask.id} className="rounded border p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">
                        {subtask.worker}</span>
                      <Badge status={subtask.status} />
                      <span className="text-sm">{subtask.title}</span>
                    </div>
                    {subtask.branch && (
                      <div className="text-sm opacity-70">
                        {subtask.branch} · {subtask.worktree}</div>)}
                    {subtask.result && (
                      <pre className="mt-2 max-h-48 overflow-auto
                        whitespace-pre-wrap text-sm">
                        {subtask.result}</pre>)}
                    {subtask.diff && (
                      <pre className="mt-2 max-h-64 overflow-auto
                        whitespace-pre-wrap rounded bg-slate-900 p-2
                        text-xs text-slate-100">{subtask.diff}</pre>)}
                    {subtask.error && (
                      <p className="mt-1 text-sm text-red-600">
                        {subtask.error}</p>)}
                    <div className="mt-2 flex gap-2">
                      <button className={
                        decisions[subtask.id] === "accept"
                          ? "btn-primary" : "btn-ghost"}
                        onClick={() => setDecisions(
                          { ...decisions, [subtask.id]: "accept" })}>
                        Accept</button>
                      <button className={
                        decisions[subtask.id] === "reject"
                          ? "btn-primary" : "btn-ghost"}
                        onClick={() => setDecisions(
                          { ...decisions, [subtask.id]: "reject" })}>
                        Reject</button>
                    </div>
                  </div>
                ))}
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={mergeApproved}
                    onChange={(e) => setMergeApproved(e.target.checked)} />
                  I reviewed the diffs — merge accepted worktrees
                </label>
                <button className="btn-primary" disabled={busy}
                  onClick={() => void act(async () => {
                    const result = await fleetApi.reviewOrchestration(
                      orch.id, decisions, mergeApproved);
                    return `Orchestration ${result.orchestration.status}`
                      + " — accepted workers merged only where you "
                      + "approved.";
                  })}>Apply decisions</button>
              </div>
            </div>
          ))}
          {data.orchestrations.length === 0 && (
            <div className="card mt-4 opacity-80">
              No orchestrations yet.</div>)}
        </div>
      )}

      {tab === "review" && data && (
        <div>
          <div className="card mt-4">
            <h2 className="font-semibold">Review AI output</h2>
            <p className="mt-1 text-sm opacity-80">
              Paste a diff in the Agent IDE diff pane and open it
              here, or pick a saved review. Click a line to comment;
              comments go back to the agent as one feedback message.
              Commit message and PR body are drafted from the diff.
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              {data.reviews.map((review) => (
                <button key={review.id} className="btn-ghost"
                  onClick={() => setOpenReview(review)}>
                  {review.title} · {review.status} ·{" "}
                  {review.parsed.changed_files} files
                </button>
              ))}
              {data.reviews.length === 0 && (
                <span className="opacity-70">No reviews yet.</span>)}
            </div>
          </div>

          {openReview && (
            <div className="card mt-4">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{openReview.title}</span>
                <Badge status={openReview.status} />
                <span className="text-sm opacity-70">
                  {openReview.agent} · +{openReview.parsed.additions}
                  {" "}-{openReview.parsed.deletions}</span>
              </div>
              {openReview.parsed.files.map((file) => (
                <div key={file.path} className="mt-3">
                  <div className="font-semibold text-sm">
                    {file.path} (+{file.additions} -{file.deletions})
                  </div>
                  {file.hunks.map((hunk, hunkIndex) => (
                    <div key={hunkIndex}
                      className="mt-1 overflow-auto rounded
                        bg-slate-900 p-2 font-mono text-xs
                        text-slate-100">
                      <div className="opacity-60">{hunk.header}</div>
                      {hunk.lines.map((line, lineIndex) => (
                        <div key={lineIndex}
                          className={`cursor-pointer whitespace-pre ${
                            line.kind === "add"
                              ? "bg-teal-900/60"
                              : line.kind === "del"
                              ? "bg-red-900/60" : ""}`}
                          title="Click to comment on this line"
                          onClick={() => setCommentDraft({
                            file: file.path,
                            line: line.new_line ?? 1, body: "" })}>
                          {line.new_line ?? " "} {line.text}
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              ))}
              <div className="mt-3 grid gap-2 md:grid-cols-3">
                <input className="input" placeholder="File"
                  value={commentDraft.file}
                  onChange={(e) => setCommentDraft(
                    { ...commentDraft, file: e.target.value })} />
                <input className="input" type="number"
                  value={commentDraft.line}
                  onChange={(e) => setCommentDraft({ ...commentDraft,
                    line: Number(e.target.value) })} />
                <input className="input" placeholder="Line comment…"
                  value={commentDraft.body}
                  onChange={(e) => setCommentDraft(
                    { ...commentDraft, body: e.target.value })} />
              </div>
              <div className="mt-2 flex flex-wrap gap-2">
                <button className="btn-ghost" disabled={busy}
                  onClick={() => void act(async () => {
                    const result = await fleetApi.commentReview(
                      openReview.id, commentDraft.file,
                      commentDraft.line, commentDraft.body);
                    setOpenReview(result.review);
                    return "Comment added.";
                  })}>Add comment</button>
                <button className="btn-primary" disabled={busy}
                  onClick={() => void act(async () => {
                    const result = await fleetApi.feedbackReview(
                      openReview.id);
                    setOpenReview(result.review);
                    return "Feedback sent to the agent.";
                  })}>Send feedback to agent</button>
              </div>
              {openReview.comments.map((comment) => (
                <p key={comment.id} className="mt-1 text-sm">
                  {comment.file}:{comment.line} — {comment.body}
                  {comment.sent ? " (sent)" : ""}</p>
              ))}
              <label className="mt-3 block text-sm font-semibold">
                Draft commit message</label>
              <textarea className="input" rows={3}
                value={openReview.commit_message} readOnly />
              <label className="mt-2 block text-sm font-semibold">
                Draft PR body</label>
              <textarea className="input" rows={8}
                value={openReview.pr_body} readOnly />
            </div>
          )}

          <div className="card mt-4">
            <h2 className="font-semibold">GitHub / Linear tasks</h2>
            <p className="mt-1 text-sm opacity-80">
              Your token stays in the secret store and is passed per
              request — Fleet never saves it. Start a workspace
              (worktree + branch) per issue.</p>
            <div className="mt-3 grid gap-2 md:grid-cols-2">
              <select className="input" value={issueForm.provider}
                onChange={(e) => setIssueForm(
                  { ...issueForm, provider: e.target.value })}>
                <option value="github">GitHub</option>
                <option value="linear">Linear</option>
              </select>
              {issueForm.provider === "github" ? (
                <input className="input" placeholder="owner/repo"
                  value={issueForm.repo}
                  onChange={(e) => setIssueForm(
                    { ...issueForm, repo: e.target.value })} />
              ) : (
                <input className="input" placeholder="Team name"
                  value={issueForm.team}
                  onChange={(e) => setIssueForm(
                    { ...issueForm, team: e.target.value })} />
              )}
              <input className="input" type="password"
                placeholder="Token (from your secret store)"
                value={issueForm.token}
                onChange={(e) => setIssueForm(
                  { ...issueForm, token: e.target.value })} />
              <input className="input"
                placeholder="Project folder for worktrees"
                value={issueForm.project}
                onChange={(e) => setIssueForm(
                  { ...issueForm, project: e.target.value })} />
              <select className="input" value={issueForm.agent}
                onChange={(e) => setIssueForm(
                  { ...issueForm, agent: e.target.value })}>
                <option value="">Agent (optional)…</option>
                {agentOptions.map((id) => (
                  <option key={id} value={id}>{id}</option>))}
              </select>
            </div>
            <button className="btn-primary mt-2" disabled={busy}
              onClick={() => void act(async () => {
                const result = await fleetApi.listIssues(issueForm);
                setIssues(result.issues);
                setIssueNote(result.note);
                return result.note
                  || `${result.issues.length} open task(s).`;
              })}>List tasks</button>
            {issueNote && <p className="mt-2 text-sm opacity-80">
              {issueNote}</p>}
            <div className="mt-3 grid gap-2">
              {issues.map((issue) => (
                <div key={String(issue.id)}
                  className="flex flex-wrap items-center gap-2
                    rounded border p-2 text-sm">
                  <span className="font-semibold">
                    #{issue.number} {issue.title}</span>
                  <span className="opacity-70">
                    {issue.labels.join(", ")}</span>
                  <button className="btn-ghost" disabled={busy}
                    onClick={() => void act(async () => {
                      const result = await fleetApi.issueWorkspace({
                        issue, project: issueForm.project,
                        agent: issueForm.agent,
                        run_agent: Boolean(issueForm.agent) });
                      return `Workspace ready: `
                        + `${result.workspace.worktree.branch} `
                        + `(${result.workspace.status}).`;
                    })}>Start workspace</button>
                </div>
              ))}
            </div>
          </div>

          <div className="card mt-4">
            <h2 className="font-semibold">
              Send failing checks back to an agent</h2>
            <textarea className="input mt-2" rows={4}
              placeholder='Paste a check_run / workflow_run payload…'
              value={checkPayload}
              onChange={(e) => setCheckPayload(e.target.value)} />
            <button className="btn-ghost mt-2" disabled={busy}
              onClick={() => void act(async () => {
                const run = await fleetApi.failingChecks(
                  JSON.parse(checkPayload || "{}"),
                  chatAgent || agentOptions[0] || "");
                return `Agent task ${run.run.status}: `
                  + (run.run.result || run.run.error);
              })}>Send to agent</button>
          </div>
        </div>
      )}

      {tab === "anywhere" && data && (
        <div>
          <div className="card mt-4">
            <h2 className="font-semibold">SSH hosts</h2>
            <p className="mt-1 text-sm opacity-80">
              Pair a machine by hostname and SSH key <em>path</em>
              only — key material and passwords are never stored.
              Remote agent commands run only after your approval.</p>
            <div className="mt-3 grid gap-2 md:grid-cols-2">
              <input className="input" placeholder="Name"
                value={hostForm.name}
                onChange={(e) => setHostForm(
                  { ...hostForm, name: e.target.value })} />
              <input className="input" placeholder="Hostname or IP"
                value={hostForm.host}
                onChange={(e) => setHostForm(
                  { ...hostForm, host: e.target.value })} />
              <input className="input" placeholder="SSH user"
                value={hostForm.user}
                onChange={(e) => setHostForm(
                  { ...hostForm, user: e.target.value })} />
              <input className="input" type="number" placeholder="Port"
                value={hostForm.port}
                onChange={(e) => setHostForm({ ...hostForm,
                  port: Number(e.target.value) })} />
              <input className="input"
                placeholder="Key path, e.g. ~/.ssh/id_ed25519"
                value={hostForm.key_path}
                onChange={(e) => setHostForm(
                  { ...hostForm, key_path: e.target.value })} />
              <input className="input"
                placeholder="Remote folder (optional)"
                value={hostForm.remote_dir}
                onChange={(e) => setHostForm(
                  { ...hostForm, remote_dir: e.target.value })} />
            </div>
            <button className="btn-primary mt-2" disabled={busy}
              onClick={() => void act(async () => {
                const host = await fleetApi.createHost(hostForm);
                return host.host.key_exists || !hostForm.key_path
                  ? "Host saved. Test the connection below."
                  : "Host saved, but that key path does not exist "
                    + "on this computer yet.";
              })}>Save host</button>
            <div className="mt-3 grid gap-2">
              <input className="input" value={remoteCommand}
                onChange={(e) => setRemoteCommand(e.target.value)}
                placeholder="Remote agent command" />
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={remoteApproved}
                  onChange={(e) => setRemoteApproved(e.target.checked)} />
                I approve running this command on the remote host
                (otherwise it becomes an approval ping)
              </label>
            </div>
            <div className="mt-3 grid gap-3">
              {data.hosts.map((host) => (
                <div key={host.id} className="rounded border p-3">
                  <div className="font-semibold">{host.name}</div>
                  <div className="text-sm opacity-80">
                    {host.user ? `${host.user}@` : ""}{host.host}:
                    {host.port}
                    {host.key_path
                      ? ` · key ${host.key_path}`
                        + (host.key_exists ? "" : " (missing)")
                      : ""}
                    {host.last_test
                      ? ` · last test ${host.last_test} `
                        + (host.last_test_ok ? "ok" : "failed")
                      : ""}
                  </div>
                  <div className="mt-2 flex flex-wrap gap-2">
                    <button className="btn-ghost" disabled={busy}
                      onClick={() => void act(async () => {
                        const result = await fleetApi.testHost(host.id);
                        setHostOutput(result.output);
                        return result.ok
                          ? "SSH connection works."
                          : "SSH test failed — see output below.";
                      })}>Test connection</button>
                    <button className="btn-primary" disabled={busy}
                      onClick={() => void act(async () => {
                        const result = await fleetApi.runRemote(
                          host.id, remoteCommand, remoteApproved);
                        setHostOutput(result.output ?? "");
                        return result.note
                          || (result.ok
                            ? "Remote command finished."
                            : "Remote command needs approval or "
                              + "failed — see run history.");
                      })}>Run agent remotely</button>
                    <button className="btn-ghost" disabled={busy}
                      onClick={() => void act(async () => {
                        await fleetApi.deleteHost(host.id);
                        return "Host removed.";
                      })}>Delete</button>
                  </div>
                </div>
              ))}
              {data.hosts.length === 0 && (
                <p className="opacity-70">No SSH hosts yet.</p>)}
            </div>
            {hostOutput && (
              <pre className="mt-3 max-h-48 overflow-auto
                whitespace-pre-wrap rounded bg-slate-900 p-3 text-xs
                text-slate-100">{hostOutput}</pre>)}
          </div>

          <div className="card mt-4">
            <h2 className="font-semibold">
              Mobile companion &amp; remote LocalBotz server</h2>
            <p className="mt-1 text-sm opacity-80">
              Create a 6-digit pairing code (expires in 10 minutes,
              stored only as a hash). Scan the QR with your phone on
              the same LAN to open the companion page, approve agent
              work and reply from anywhere in the house. The same
              code flow pairs a remote LocalBotz server.</p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <input className="input w-80"
                placeholder="LAN base URL, e.g. http://192.168.1.5:18721"
                value={lanBase}
                onChange={(e) => setLanBase(e.target.value)} />
              <button className="btn-primary" disabled={busy}
                onClick={() => void act(async () => {
                  const result = await fleetApi.createPairing(
                    "mobile", lanBase);
                  setPairing({ ...result, kind: "mobile" });
                  return "Scan the QR or open the link on your "
                    + "phone within 10 minutes.";
                })}>Pair phone</button>
              <button className="btn-ghost" disabled={busy}
                onClick={() => void act(async () => {
                  const result = await fleetApi.createPairing(
                    "server", lanBase);
                  setPairing({ ...result, kind: "server" });
                  return "Enter this code on the remote LocalBotz "
                    + "server within 10 minutes.";
                })}>Pair remote server</button>
            </div>
            {pairing && (
              <div className="mt-3 flex flex-wrap items-center gap-4">
                {pairing.qr_data_url && (
                  <img alt="Pairing QR code" width={180} height={180}
                    src={pairing.qr_data_url} />)}
                <div>
                  <div className="text-3xl font-bold tracking-widest">
                    {pairing.code}</div>
                  <div className="break-all text-sm">{pairing.url}</div>
                  <div className="text-sm opacity-70">
                    {pairing.kind} · expires {pairing.expires_at}
                  </div>
                  <p className="text-sm opacity-80">{pairing.note}</p>
                </div>
              </div>
            )}
            <h3 className="mt-4 font-semibold">Paired devices</h3>
            <div className="mt-2 grid gap-2">
              {data.devices.map((device) => (
                <div key={device.id}
                  className="flex items-center gap-2 text-sm">
                  <span className="font-semibold">{device.name}</span>
                  <span className="opacity-70">
                    {device.kind} · paired {device.paired_at}</span>
                  <button className="btn-ghost" disabled={busy}
                    onClick={() => void act(async () => {
                      await fleetApi.revokeDevice(device.id);
                      return "Device unpaired — its token no "
                        + "longer works.";
                    })}>Unpair</button>
                </div>
              ))}
              {data.devices.length === 0 && (
                <p className="opacity-70">Nothing paired yet.</p>)}
            </div>
            <p className="mt-3 text-sm opacity-70">
              Approval pings appear on the phone companion
              (/fleet/mobile) and in the Fleet tab. Replies from the
              phone go straight back to the agent.</p>
          </div>
        </div>
      )}
    </div>
  );
}
