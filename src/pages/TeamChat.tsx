import { useCallback, useEffect, useRef, useState } from "react";
import Markdown from "../components/Markdown";
import {
  downloadText,
  multiagent,
  type TeamAgent,
  type TeamMessage,
  type TeamMode,
  type TeamTranscript,
  type TranscriptSummary,
} from "../lib/multiagent";
import { skillsManager, type InstalledSkill } from "../lib/skillsManager";
import { detectAddFromLink, openAddFromLink } from "../lib/addFromLink";

/** Team Chat — run 2–6 agents on one prompt and compare / chain /
 * review their answers. Agents run on your own official provider API
 * keys (Hub aliases) or a local model (engine:loaded) only — no
 * pooled consumer logins, cookies or proxies.
 *
 * Modes: Parallel (all answer independently), Review (each reviews
 * the previous answer), Relay (hand-off chain), Commander (first
 * agent plans, the rest execute), Broadcast (same prompt to every
 * agent, side-by-side compare). Results arrive together when the
 * run finishes — the running cards below are a status display, not
 * live streaming. */

const MODES: { id: TeamMode; label: string; hint: string }[] = [
  { id: "parallel", label: "Parallel", hint: "Every agent answers the prompt independently." },
  { id: "review", label: "Review", hint: "Each agent reviews and improves the previous answer." },
  { id: "relay", label: "Relay", hint: "Agents hand off in order, building on each other." },
  { id: "commander", label: "Commander", hint: "The first agent plans; the rest carry out the plan." },
  { id: "broadcast", label: "Broadcast", hint: "Same prompt to all agents — compare side by side." },
];

const ROLES = [
  "Researcher", "Writer", "Reviewer", "Planner", "Coder",
  "Critic", "Summariser", "Marketer", "Support", "Custom…",
];

const MODELS = [
  { id: "hub-cheap", label: "hub-cheap (lowest cost)" },
  { id: "hub-fast", label: "hub-fast (quickest)" },
  { id: "hub-quality", label: "hub-quality (best answer)" },
  { id: "engine:loaded", label: "engine:loaded (local model, free)" },
];

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

interface AgentDraft extends TeamAgent {
  customRole: boolean;
  customModel: boolean;
}

const draft = (name: string, role: string, model: string): AgentDraft => ({
  name, role, model, use_memory: true,
  customRole: !ROLES.includes(role),
  customModel: !MODELS.some((m) => m.id === model),
});

const DEFAULTS: AgentDraft[] = [
  draft("Aria", "Researcher", "hub-quality"),
  draft("Ben", "Writer", "hub-fast"),
  draft("Cleo", "Reviewer", "hub-cheap"),
];

function fmtCost(v: number | undefined): string {
  if (!v) return "$0.00";
  return v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;
}

function MessageCard({ m }: { m: TeamMessage }) {
  return (
    <div className="card flex min-w-0 flex-col">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="font-semibold">{m.agent}</span>
        <span className="text-xs text-gray-500">{m.role}</span>
        {m.kind && <span className="pill">{m.kind}</span>}
      </div>
      <div className="mt-1 text-xs text-gray-500">
        {m.model}
        {m.provider ? ` · via ${m.provider}` : ""}
        {` · ${(m.tokens ?? 0).toLocaleString()} tokens · ${fmtCost(m.cost_usd)}`}
      </div>
      {m.skills_used && m.skills_used.length > 0 && (
        <p className="mt-1 text-xs text-teal-700 dark:text-teal-300">
          🧩 Skills: {m.skills_used.join(", ")}
        </p>
      )}
      {m.memories_used && m.memories_used.length > 0 && (
        <p className="mt-1 text-xs text-teal-700 dark:text-teal-300">
          🧠 Recalled: {m.memories_used.map((x) => x.title).join(", ")}
        </p>
      )}
      {m.error ? (
        <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {m.error}
        </p>
      ) : (
        <div className="mt-3 min-w-0">
          <Markdown text={m.text || "_(empty reply)_"} />
        </div>
      )}
    </div>
  );
}

export default function TeamChat({ readOnly }: { readOnly: boolean }) {
  const [agents, setAgents] = useState<AgentDraft[]>(DEFAULTS);
  const [mode, setMode] = useState<TeamMode>("parallel");
  const [prompt, setPrompt] = useState("");
  const [running, setRunning] = useState(false);
  const [transcript, setTranscript] = useState<TeamTranscript | null>(null);
  const [markdown, setMarkdown] = useState("");
  const [saved, setSaved] = useState<TranscriptSummary[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busyId, setBusyId] = useState("");
  const [availableSkills, setAvailableSkills] = useState<InstalledSkill[]>([]);
  const [selectedSkills, setSelectedSkills] = useState<string[]>([]);
  const promptRef = useRef<HTMLTextAreaElement | null>(null);

  const refreshSaved = useCallback(async () => {
    try {
      const r = await multiagent.transcripts();
      setSaved(r.transcripts ?? []);
    } catch {
      /* sidecar may not have the endpoint yet — list stays empty */
    }
  }, []);

  useEffect(() => { void refreshSaved(); }, [refreshSaved]);

  useEffect(() => {
    void skillsManager.installed()
      .then((r) => setAvailableSkills(
        (r.skills ?? []).filter((sk) => sk.enabled)))
      .catch(() => setAvailableSkills([]));
  }, []);

  const patchAgent = (i: number, patch: Partial<AgentDraft>) =>
    setAgents((prev) => prev.map((a, j) => (j === i ? { ...a, ...patch } : a)));

  const addAgent = () => {
    if (agents.length >= 6) return;
    const names = ["Dana", "Eli", "Fay", "Gus", "Hana", "Ivy"];
    const used = new Set(agents.map((a) => a.name));
    const name = names.find((n) => !used.has(n)) ?? `Agent ${agents.length + 1}`;
    setAgents([...agents, draft(name, "Writer", "hub-fast")]);
  };

  const removeAgent = (i: number) => {
    if (agents.length <= 2) return;
    setAgents(agents.filter((_, j) => j !== i));
  };

  const insertMention = (name: string) => {
    const clean = name.trim().replace(/\s+/g, "");
    if (!clean) return;
    setPrompt((p) => (p.trim() ? `${p.trimEnd()} @${clean} ` : `@${clean} `));
    promptRef.current?.focus();
  };

  const run = async () => {
    const specs: TeamAgent[] = agents.map((a) => ({
      name: a.name.trim(),
      role: a.role.trim() || "Assistant",
      model: a.model.trim() || "hub-fast",
      use_memory: a.use_memory !== false,
      skills: selectedSkills,
    }));
    if (specs.some((a) => !a.name)) { setError("Every agent needs a name."); return; }
    if (new Set(specs.map((a) => a.name.toLowerCase())).size !== specs.length) {
      setError("Agent names must be unique — @mentions use them."); return;
    }
    if (!prompt.trim()) { setError("Write a prompt first."); return; }
    setRunning(true);
    setError("");
    setNotice("");
    setTranscript(null);
    setMarkdown("");
    try {
      const r = mode === "broadcast"
        ? await multiagent.teamBroadcast(prompt.trim(), specs)
        : await multiagent.teamRun(mode, prompt.trim(), specs);
      setTranscript(r.transcript);
      setMarkdown(r.markdown ?? "");
      void refreshSaved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRunning(false);
    }
  };

  const loadTranscript = async (id: string) => {
    setBusyId(id);
    setError("");
    try {
      const r = await multiagent.transcript(id);
      setTranscript(r.transcript);
      setMarkdown(r.markdown ?? "");
      setMode(
        (MODES.some((m) => m.id === r.transcript.mode)
          ? r.transcript.mode
          : "parallel") as TeamMode,
      );
      setPrompt(r.transcript.prompt ?? "");
      if (r.transcript.agents?.length) {
        setAgents(r.transcript.agents.slice(0, 6).map((a) =>
          draft(a.name, a.role, a.model)));
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  const deleteTranscript = async (id: string) => {
    setBusyId(id);
    try {
      await multiagent.deleteTranscript(id);
      if (transcript?.id === id) { setTranscript(null); setMarkdown(""); }
      setNotice("Transcript deleted.");
      void refreshSaved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  const exportMarkdown = () => {
    if (!transcript) return;
    const text = markdown || [
      `# Team run (${transcript.mode})`, "", transcript.prompt, "",
      ...transcript.messages.map((m) =>
        `## ${m.agent} — ${m.role} (${m.model})\n\n${m.error ?? m.text}`),
    ].join("\n");
    downloadText(`team-${transcript.mode}-${transcript.id}.md`, text, "text/markdown");
  };

  const isBroadcast = (transcript?.mode ?? mode) === "broadcast";

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">Team Chat</h1>
      <p className="page-sub">
        Put 2–6 agents on one job — in parallel, reviewing each other, in a
        relay, under a commander, or broadcast for a side-by-side compare.
        Agents run on your own official provider API keys or your loaded
        local model.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="card mt-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="section-title">Agents ({agents.length}/6)</h2>
          <button className="btn-ghost" onClick={addAgent}
            disabled={readOnly || agents.length >= 6}>
            + Add agent
          </button>
        </div>
        <div className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {agents.map((a, i) => (
            <div key={i} className="rounded-md border border-gray-200 p-3 dark:border-slate-700">
              <div className="flex items-center gap-2">
                <input className={inputCls} value={a.name} aria-label="Agent name"
                  placeholder="Name" disabled={readOnly}
                  onChange={(e) => patchAgent(i, { name: e.target.value })} />
                <button className="btn-ghost shrink-0" title="Remove agent"
                  disabled={readOnly || agents.length <= 2}
                  onClick={() => removeAgent(i)}>✕</button>
              </div>
              <label className="mt-2 block text-sm">
                <span className="mb-1 block text-xs text-gray-500">Role</span>
                <select className={inputCls} disabled={readOnly}
                  value={a.customRole ? "Custom…" : a.role}
                  onChange={(e) => {
                    const v = e.target.value;
                    patchAgent(i, v === "Custom…"
                      ? { customRole: true, role: "" }
                      : { customRole: false, role: v });
                  }}>
                  {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                </select>
              </label>
              {a.customRole && (
                <input className={`${inputCls} mt-2`} value={a.role}
                  placeholder="Custom role, e.g. SEO specialist" disabled={readOnly}
                  onChange={(e) => patchAgent(i, { role: e.target.value })} />
              )}
              <label className="mt-2 block text-sm">
                <span className="mb-1 block text-xs text-gray-500">Model</span>
                <select className={inputCls} disabled={readOnly}
                  value={a.customModel ? "__custom" : a.model}
                  onChange={(e) => {
                    const v = e.target.value;
                    patchAgent(i, v === "__custom"
                      ? { customModel: true, model: "" }
                      : { customModel: false, model: v });
                  }}>
                  {MODELS.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                  <option value="__custom">Custom model id…</option>
                </select>
              </label>
              {a.customModel && (
                <input className={`${inputCls} mt-2`} value={a.model}
                  placeholder="e.g. gpt-5-mini or engine:my-model" disabled={readOnly}
                  onChange={(e) => patchAgent(i, { model: e.target.value })} />
              )}
              <label className="mt-2 flex items-center gap-2 text-xs text-gray-500">
                <input type="checkbox" checked={a.use_memory !== false}
                  disabled={readOnly}
                  onChange={(e) => patchAgent(i, { use_memory: e.target.checked })} />
                Use Agent Memory recall
              </label>
            </div>
          ))}
        </div>

        {availableSkills.length > 0 && (
          <>
            <h2 className="section-title mt-5">Skills for this run</h2>
            <div className="mt-2 flex flex-wrap gap-3">
              {availableSkills.map((sk) => (
                <label key={sk.name}
                  className="flex items-center gap-1.5 text-sm">
                  <input type="checkbox" disabled={readOnly}
                    checked={selectedSkills.includes(sk.name)}
                    onChange={(e) => setSelectedSkills((prev) =>
                      e.target.checked
                        ? [...prev, sk.name]
                        : prev.filter((n) => n !== sk.name))} />
                  {sk.type === "design" ? "🎨" : "🧩"} {sk.name}
                </label>
              ))}
            </div>
            <p className="mt-1 text-xs text-gray-500">
              Selected skill instructions are added to every agent's
              system prompt for this run.
            </p>
          </>
        )}

        <h2 className="section-title mt-5">Mode</h2>
        <div className="mt-2 flex flex-wrap gap-2">
          {MODES.map((m) => (
            <button key={m.id} disabled={readOnly}
              className={mode === m.id ? "btn-primary" : "btn-ghost"}
              onClick={() => setMode(m.id)}>
              {m.label}
            </button>
          ))}
        </div>
        <p className="mt-2 text-xs text-gray-500">
          {MODES.find((m) => m.id === mode)?.hint}
        </p>

        <h2 className="section-title mt-5">Prompt</h2>
        {detectAddFromLink(prompt) && (
          <p className="mt-2 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
            🔗 Looks like you want to add a skill or tool from that
            link.{" "}
            <button className="font-semibold underline"
              onClick={() => openAddFromLink(detectAddFromLink(prompt)!)}>
              Open the Add-from-link wizard →
            </button>
          </p>
        )}
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <span className="text-xs text-gray-500">
            Tip: @mention an agent to address it directly —
          </span>
          {agents.map((a, i) => (
            <button key={i} className="pill" disabled={readOnly || !a.name.trim()}
              onClick={() => insertMention(a.name)}>
              @{a.name.trim().replace(/\s+/g, "") || "…"}
            </button>
          ))}
        </div>
        <textarea ref={promptRef} className={`${inputCls} mt-2 min-h-28`}
          value={prompt} disabled={readOnly}
          placeholder="e.g. @Aria research the topic, @Ben draft the post, @Cleo check the tone…"
          onChange={(e) => setPrompt(e.target.value)} />
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button className="btn-primary" onClick={() => void run()}
            disabled={readOnly || running}>
            {running ? "Running…" : `Run ${MODES.find((m) => m.id === mode)?.label}`}
          </button>
          {readOnly && (
            <span className="text-xs text-gray-500">
              Read-only mode — activate a licence to run agents.
            </span>
          )}
        </div>
      </div>

      {running && (
        <div className="mt-4">
          <p className="text-sm text-gray-500">
            Agents are working. Replies arrive together when the whole run
            finishes (this is not live streaming) — hang tight.
          </p>
          <div className={`mt-3 grid gap-3 ${isBroadcast ? "md:grid-cols-2 xl:grid-cols-3" : ""}`}>
            {agents.map((a, i) => (
              <div key={i} className="card">
                <div className="flex items-center gap-2">
                  <span className="inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-teal-500" />
                  <span className="font-semibold">{a.name || `Agent ${i + 1}`}</span>
                  <span className="text-xs text-gray-500">{a.role} · {a.model}</span>
                </div>
                <p className="mt-2 text-sm text-gray-500">Running…</p>
              </div>
            ))}
          </div>
        </div>
      )}

      {transcript && !running && (
        <div className="mt-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="section-title">
              Results — {transcript.mode}
              <span className="ml-2 text-sm font-normal text-gray-500">
                {(transcript.totals?.tokens ?? 0).toLocaleString()} tokens ·{" "}
                {fmtCost(transcript.totals?.cost_usd)} total
              </span>
            </h2>
            <button className="btn-ghost" onClick={exportMarkdown}>
              Export markdown
            </button>
          </div>
          {isBroadcast ? (
            <div className="mt-3 grid items-start gap-3 md:grid-cols-2 xl:grid-cols-3">
              {transcript.messages.map((m, i) => <MessageCard key={i} m={m} />)}
            </div>
          ) : (
            <div className="mt-3 space-y-3">
              {transcript.messages.map((m, i) => <MessageCard key={i} m={m} />)}
            </div>
          )}
        </div>
      )}

      <div className="card mt-6">
        <h2 className="section-title">Saved transcripts</h2>
        {saved.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500">
            No saved runs yet — finished team runs are stored here.
          </p>
        ) : (
          <ul className="mt-2 divide-y divide-gray-100 dark:divide-slate-800">
            {saved.map((t) => (
              <li key={t.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                <span className="pill">{t.mode}</span>
                <span className="min-w-0 flex-1 truncate" title={t.prompt}>
                  {t.prompt}
                </span>
                <span className="text-xs text-gray-500">
                  {t.agents?.map((a) => a.name).join(", ")}
                  {t.created_at ? ` · ${new Date(t.created_at).toLocaleString()}` : ""}
                  {` · ${(t.totals?.tokens ?? 0).toLocaleString()} tok · ${fmtCost(t.totals?.cost_usd)}`}
                </span>
                <button className="btn-ghost" disabled={busyId === t.id}
                  onClick={() => void loadTranscript(t.id)}>
                  Load
                </button>
                <button className="btn-ghost" disabled={readOnly || busyId === t.id}
                  onClick={() => void deleteTranscript(t.id)}>
                  Delete
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
