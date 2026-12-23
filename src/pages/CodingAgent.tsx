import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  CODING_MODELS,
  PIPELINE_STAGES,
  TOKEN_CLASS,
  coding,
  diffLineClass,
  tokenizeCode,
  type CodingProject,
  type CodingTurn,
  type CustomAgent,
  type GitStatus,
  type TreeNode,
  type Worktree,
} from "../lib/coding";
import CodingGuidelinesPanel from "./CodingGuidelinesPanel";

/** Coding Agent — open a project folder on your own computer, edit
 * files, and ask an agent to do a coding task. The agent works in
 * stages (Context finder → Planner → Implementer → Reviewer →
 * Tester) and every file change comes back as a diff you accept or
 * reject yourself. Commands, commits and worktree merges only run
 * after you tick an explicit approval box. Models are your own
 * official provider API keys (Hub aliases) or your loaded local
 * model — no pooled consumer logins, cookies or proxies. */

export const codingInputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

export function ModelSelect({
  value,
  onChange,
  disabled,
  label = "Model",
}: {
  value: string;
  onChange: (model: string) => void;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block text-xs text-gray-500">{label}</span>
      <select
        className={codingInputCls}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
      >
        {CODING_MODELS.map((m) => (
          <option key={m.id} value={m.id}>
            {m.label}
          </option>
        ))}
        {!CODING_MODELS.some((m) => m.id === value) && (
          <option value={value}>{value}</option>
        )}
      </select>
    </label>
  );
}

/** Code editor: a textarea over a syntax-highlighted preview, with
 * line numbers. The highlight layer is a simple tokenizer
 * (keywords / strings / comments / numbers), not a full parser. */
export function CodeEditor({
  value,
  onChange,
  readOnly,
  placeholder,
  heightCls = "h-96",
}: {
  value: string;
  onChange: (next: string) => void;
  readOnly?: boolean;
  placeholder?: string;
  heightCls?: string;
}) {
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const preInnerRef = useRef<HTMLDivElement | null>(null);
  const gutterInnerRef = useRef<HTMLDivElement | null>(null);
  const tokens = useMemo(() => tokenizeCode(value), [value]);
  const lineCount = useMemo(
    () => Math.max(1, value.split("\n").length),
    [value],
  );

  const syncScroll = () => {
    const area = areaRef.current;
    if (!area) return;
    if (preInnerRef.current) {
      preInnerRef.current.style.transform =
        `translate(${-area.scrollLeft}px, ${-area.scrollTop}px)`;
    }
    if (gutterInnerRef.current) {
      gutterInnerRef.current.style.transform =
        `translateY(${-area.scrollTop}px)`;
    }
  };

  const codeCls =
    "font-mono text-[13px] leading-5 whitespace-pre";
  return (
    <div
      className={`relative ${heightCls} overflow-hidden rounded-md border border-gray-300 dark:border-slate-600`}
    >
      <div className="absolute inset-y-0 left-0 w-12 overflow-hidden border-r border-gray-200 bg-gray-50 dark:border-slate-700 dark:bg-slate-900">
        <div ref={gutterInnerRef} className="py-3">
          {Array.from({ length: lineCount }, (_, i) => (
            <div
              key={i}
              className="h-5 pr-2 text-right font-mono text-[13px] leading-5 text-gray-400 dark:text-slate-500"
            >
              {i + 1}
            </div>
          ))}
        </div>
      </div>
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-0 right-0 left-12 overflow-hidden"
      >
        <div ref={preInnerRef} className="min-w-max p-3">
          <pre className={codeCls}>
            {tokens.map((t, i) => (
              <span key={i} className={TOKEN_CLASS[t.kind]}>
                {t.text}
              </span>
            ))}
            {"\n "}
          </pre>
        </div>
      </div>
      <textarea
        ref={areaRef}
        className={`${codeCls} absolute inset-y-0 right-0 left-12 resize-none overflow-auto bg-transparent p-3 text-transparent caret-teal-600 outline-none selection:bg-teal-200/60 dark:caret-teal-300 dark:selection:bg-teal-700/60`}
        value={value}
        readOnly={readOnly}
        placeholder={placeholder}
        spellCheck={false}
        wrap="off"
        onScroll={syncScroll}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Tab" || readOnly) return;
          e.preventDefault();
          const area = e.currentTarget;
          const { selectionStart: s, selectionEnd: end } = area;
          onChange(`${value.slice(0, s)}  ${value.slice(end)}`);
          requestAnimationFrame(() => {
            area.selectionStart = area.selectionEnd = s + 2;
          });
        }}
      />
      {!value && placeholder && (
        <p className="pointer-events-none absolute top-3 left-15 text-sm text-gray-400 dark:text-slate-500">
          {placeholder}
        </p>
      )}
    </div>
  );
}

/** One unified diff, coloured line by line. */
export function DiffView({ diff }: { diff: string }) {
  if (!diff.trim()) {
    return <p className="text-sm text-gray-500">No diff to show.</p>;
  }
  return (
    <pre className="max-h-80 overflow-auto rounded-md border border-gray-200 font-mono text-xs leading-5 dark:border-slate-700">
      {diff.split("\n").map((line, i) => (
        <div key={i} className={`px-2 whitespace-pre ${diffLineClass(line)}`}>
          {line || " "}
        </div>
      ))}
    </pre>
  );
}

function stageIcon(status: string): string {
  const s = status.toLowerCase();
  if (s === "done" || s === "ok" || s === "completed") return "✓";
  if (s === "running" || s === "in_progress")
    return "●";
  if (s === "error" || s === "failed") return "✕";
  if (s === "skipped") return "–";
  return "○";
}

/** Pipeline stages + summary + per-file diffs with accept/reject.
 * Shared by the Coding Agent page and the App Builder edit chat. */
export function TurnView({
  turn,
  readOnly,
  busy,
  onAccept,
  onReject,
  onUndo,
}: {
  turn: CodingTurn;
  readOnly: boolean;
  busy: string;
  /** No path = accept/reject every pending change. */
  onAccept: (path?: string) => void;
  onReject: (path?: string) => void;
  onUndo?: () => void;
}) {
  const pending = turn.changes.filter(
    (c) => !["accepted", "rejected"].includes(c.status.toLowerCase()),
  );
  return (
    <div className="mt-4">
      <h3 className="section-title">Pipeline</h3>
      <ol className="mt-2 space-y-2">
        {(turn.stages.length
          ? turn.stages
          : PIPELINE_STAGES.map((name) => ({
              name,
              status: "pending",
              output: "",
            }))
        ).map((stage, i) => (
          <li
            key={`${stage.name}-${i}`}
            className="rounded-md border border-gray-200 p-3 dark:border-slate-700"
          >
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span
                className={
                  stage.status.toLowerCase() === "running"
                    ? "animate-pulse text-teal-600 dark:text-teal-300"
                    : "text-teal-700 dark:text-teal-300"
                }
              >
                {stageIcon(stage.status)}
              </span>
              <span className="font-semibold">{stage.name}</span>
              <span className="pill">{stage.status}</span>
            </div>
            {stage.output && (
              <pre className="mt-2 max-h-48 overflow-auto text-xs whitespace-pre-wrap text-gray-600 dark:text-slate-300">
                {stage.output}
              </pre>
            )}
          </li>
        ))}
      </ol>

      {turn.summary && (
        <p className="mt-3 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {turn.summary}
        </p>
      )}
      {(turn.diff_warnings ?? []).length > 0 && (
        <div className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          <b>Diff checker:</b>
          <ul className="list-disc pl-5">
            {(turn.diff_warnings ?? []).map((w, i) => (
              <li key={i}>{w.message}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
        <h3 className="section-title">
          Changes ({turn.changes.length})
          {pending.length > 0 && (
            <span className="ml-2 text-sm font-normal text-gray-500">
              {pending.length} waiting for your decision
            </span>
          )}
        </h3>
        <div className="flex flex-wrap gap-2">
          <button
            className="btn-primary"
            disabled={readOnly || pending.length === 0 || busy !== ""}
            onClick={() => onAccept()}
          >
            Accept all
          </button>
          <button
            className="btn-ghost"
            disabled={readOnly || pending.length === 0 || busy !== ""}
            onClick={() => onReject()}
          >
            Reject all
          </button>
          {onUndo && (
            <button
              className="btn-ghost"
              disabled={readOnly || busy !== ""}
              onClick={onUndo}
              title="Undo this whole turn, including accepted changes"
            >
              Undo turn
            </button>
          )}
        </div>
      </div>

      {turn.changes.length === 0 ? (
        <p className="mt-2 text-sm text-gray-500">
          The agent proposed no file changes for this task.
        </p>
      ) : (
        <div className="mt-3 space-y-3">
          {turn.changes.map((change) => {
            const decided = ["accepted", "rejected"].includes(
              change.status.toLowerCase(),
            );
            return (
              <div
                key={change.path}
                className="rounded-md border border-gray-200 p-3 dark:border-slate-700"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="min-w-0 flex-1 truncate font-mono text-sm font-semibold" title={change.path}>
                    {change.path}
                  </span>
                  {change.is_new && <span className="pill">new file</span>}
                  <span className="pill">{change.status}</span>
                  <button
                    className="btn-primary"
                    disabled={readOnly || decided || busy !== ""}
                    onClick={() => onAccept(change.path)}
                  >
                    Accept
                  </button>
                  <button
                    className="btn-ghost"
                    disabled={readOnly || decided || busy !== ""}
                    onClick={() => onReject(change.path)}
                  >
                    Reject
                  </button>
                </div>
                <div className="mt-2">
                  <DiffView diff={change.diff} />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

const TOOL_SUGGESTIONS = "read_file, write_file, search, run_command";

export default function CodingAgent({ readOnly }: { readOnly: boolean }) {
  const [pathInput, setPathInput] = useState("");
  const [project, setProject] = useState<CodingProject | null>(null);
  const [tree, setTree] = useState<TreeNode[]>([]);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [openPath, setOpenPath] = useState("");
  const [fileContent, setFileContent] = useState("");
  const [savedContent, setSavedContent] = useState("");
  const [language, setLanguage] = useState("");

  const [task, setTask] = useState("");
  const [model, setModel] = useState<string>("hub-quality");
  const [turn, setTurn] = useState<CodingTurn | null>(null);
  const [taskRunning, setTaskRunning] = useState(false);

  const [command, setCommand] = useState("");
  const [commandApproved, setCommandApproved] = useState(false);
  const [commandOutput, setCommandOutput] = useState("");
  const [commandExit, setCommandExit] = useState<number | null>(null);

  const [git, setGit] = useState<GitStatus | null>(null);
  const [commitMessage, setCommitMessage] = useState("");
  const [commitApproved, setCommitApproved] = useState(false);
  const [commitOutput, setCommitOutput] = useState("");

  const [worktrees, setWorktrees] = useState<Worktree[]>([]);
  const [wtCount, setWtCount] = useState(2);
  const [wtPrefix, setWtPrefix] = useState("try");
  const [wtTask, setWtTask] = useState("");
  const [wtTasks, setWtTasks] = useState<Record<string, string>>({});
  const [wtTurns, setWtTurns] = useState<Record<string, CodingTurn>>({});
  const [wtMergeApproved, setWtMergeApproved] = useState<Record<string, boolean>>({});
  const [wtForce, setWtForce] = useState<Record<string, boolean>>({});

  const [agents, setAgents] = useState<CustomAgent[]>([]);
  const [agentForm, setAgentForm] = useState({
    name: "",
    model: "hub-fast",
    tools: TOOL_SUGGESTIONS,
    prompt: "",
  });
  const [agentInputs, setAgentInputs] = useState<Record<string, string>>({});
  const [agentOutput, setAgentOutput] = useState<{ name: string; text: string } | null>(null);

  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const dirty = openPath !== "" && fileContent !== savedContent;

  const refreshAgents = useCallback(async () => {
    try {
      const r = await coding.listAgents();
      setAgents(r.agents ?? []);
    } catch {
      /* endpoint may not be wired yet — the list just stays empty */
    }
  }, []);

  useEffect(() => {
    void refreshAgents();
  }, [refreshAgents]);

  const refreshGit = useCallback(async (projectPath: string) => {
    try {
      setGit(await coding.gitStatus(projectPath));
    } catch {
      setGit(null);
    }
  }, []);

  const refreshWorktrees = useCallback(async (projectPath: string) => {
    try {
      const r = await coding.listWorktrees(projectPath);
      setWorktrees(r.worktrees ?? []);
    } catch {
      setWorktrees([]);
    }
  }, []);

  const openFile = useCallback(
    async (projectPath: string, filePath: string) => {
      setBusy(`file:${filePath}`);
      setError("");
      try {
        const f = await coding.readFile(projectPath, filePath);
        setOpenPath(f.path || filePath);
        setFileContent(f.content ?? "");
        setSavedContent(f.content ?? "");
        setLanguage(f.language ?? "");
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setBusy("");
      }
    },
    [],
  );

  const refreshProject = useCallback(
    async (projectPath: string, reloadOpenFile: boolean) => {
      try {
        const r = await coding.openProject(projectPath);
        setProject(r.project);
        setTree(r.tree);
      } catch {
        /* keep the current tree if a refresh fails */
      }
      void refreshGit(projectPath);
      void refreshWorktrees(projectPath);
      if (reloadOpenFile && openPath) {
        try {
          const f = await coding.readFile(projectPath, openPath);
          setFileContent(f.content ?? "");
          setSavedContent(f.content ?? "");
          setLanguage(f.language ?? "");
        } catch {
          /* file may have been removed by a rejected/undone change */
        }
      }
    },
    [openPath, refreshGit, refreshWorktrees],
  );

  const openProject = async () => {
    const path = pathInput.trim();
    if (!path) {
      setError("Paste the full path of your project folder first.");
      return;
    }
    setBusy("open");
    setError("");
    setNotice("");
    try {
      const r = await coding.openProject(path);
      setProject(r.project);
      setTree(r.tree);
      setCollapsed(new Set());
      setOpenPath("");
      setFileContent("");
      setSavedContent("");
      setTurn(null);
      setGit(null);
      setWorktrees([]);
      setWtTurns({});
      setNotice(
        `Opened ${r.project.name}${r.project.is_git ? ` (git${r.project.branch ? `, branch ${r.project.branch}` : ""})` : " (not a git repository)"}.`,
      );
      if (r.project.is_git) void refreshGit(r.project.path);
      void refreshWorktrees(r.project.path);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveFile = async () => {
    if (!project || !openPath) return;
    setBusy("save-file");
    setError("");
    try {
      await coding.writeFile(project.path, openPath, fileContent);
      setSavedContent(fileContent);
      setNotice(`Saved ${openPath}.`);
      void refreshGit(project.path);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const runTask = async () => {
    if (!project) return;
    if (!task.trim()) {
      setError("Describe the coding task first.");
      return;
    }
    setTaskRunning(true);
    setError("");
    setNotice("");
    setTurn(null);
    try {
      const r = await coding.runTask(project.path, task.trim(), model);
      setTurn(r.turn);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setTaskRunning(false);
    }
  };

  const decideTurn = async (
    action: "accept" | "reject" | "undo",
    path?: string,
  ) => {
    if (!project || !turn) return;
    setBusy(`turn-${action}`);
    setError("");
    try {
      const r =
        action === "accept"
          ? await coding.acceptTurn(turn.id, path)
          : action === "reject"
            ? await coding.rejectTurn(turn.id, path)
            : await coding.undoTurn(turn.id);
      setTurn(r.turn);
      setNotice(
        action === "undo"
          ? "Turn undone."
          : `${action === "accept" ? "Accepted" : "Rejected"} ${path ?? "all changes"}.`,
      );
      await refreshProject(project.path, !dirty);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const runCommand = async () => {
    if (!project || !command.trim()) return;
    if (!commandApproved) {
      setError("Tick the approval box before running a command.");
      return;
    }
    setBusy("command");
    setError("");
    setCommandOutput("");
    setCommandExit(null);
    try {
      const r = await coding.runCommand(project.path, command.trim(), true);
      setCommandExit(r.exit_code);
      setCommandOutput(r.output ?? "");
      void refreshGit(project.path);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
      setCommandApproved(false);
    }
  };

  const commit = async () => {
    if (!project || !commitMessage.trim()) return;
    if (!commitApproved) {
      setError("Tick the approval box before committing.");
      return;
    }
    setBusy("commit");
    setError("");
    try {
      const r = await coding.gitCommit(
        project.path,
        commitMessage.trim(),
        true,
      );
      setCommitOutput(r.output ?? (r.ok ? "Committed." : ""));
      setCommitMessage("");
      setNotice("Commit done.");
      void refreshGit(project.path);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
      setCommitApproved(false);
    }
  };

  /* ---------------- parallel worktrees ---------------- */

  const createWorktrees = async () => {
    if (!project) return;
    const prefix =
      wtPrefix.trim().replace(/[^A-Za-z0-9_-]+/g, "-") || "try";
    setBusy("wt-create");
    setError("");
    const made: string[] = [];
    try {
      for (let i = 1; i <= wtCount; i++) {
        const name = `${prefix}-${i}`;
        const r = await coding.createWorktree(project.path, name);
        made.push(r.worktree?.name ?? name);
      }
      setNotice(`Created ${made.length} worktrees: ${made.join(", ")}.`);
    } catch (e) {
      setError(
        made.length
          ? `Created ${made.join(", ")}, then stopped: ${(e as Error).message}`
          : (e as Error).message,
      );
    } finally {
      setBusy("");
      void refreshWorktrees(project.path);
    }
  };

  const runWorktreeTask = async (wt: Worktree) => {
    const text = (wtTasks[wt.name] ?? wtTask).trim();
    if (!text) {
      setError(`Write a task for worktree ${wt.name} first.`);
      return;
    }
    const r = await coding.runTask(wt.path, text, model);
    setWtTurns((prev) => ({ ...prev, [wt.name]: r.turn }));
  };

  const runOneWorktree = async (wt: Worktree) => {
    setBusy(`wt-run:${wt.name}`);
    setError("");
    try {
      await runWorktreeTask(wt);
      if (project) void refreshWorktrees(project.path);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const runAllWorktrees = async () => {
    if (!project || worktrees.length === 0) return;
    setBusy("wt-run-all");
    setError("");
    const results = await Promise.allSettled(
      worktrees.map((wt) => runWorktreeTask(wt)),
    );
    const failed = results.filter(
      (r): r is PromiseRejectedResult => r.status === "rejected",
    );
    if (failed.length) {
      setError(
        `${failed.length} worktree task(s) failed. First error: ${
          (failed[0].reason as Error)?.message ?? "unknown error"
        }`,
      );
    } else {
      setNotice("All worktree tasks finished. Compare the diff stats below.");
    }
    setBusy("");
    void refreshWorktrees(project.path);
  };

  const mergeWorktree = async (wt: Worktree) => {
    if (!project) return;
    if (!wtMergeApproved[wt.name]) {
      setError(`Tick the approval box before merging ${wt.name}.`);
      return;
    }
    setBusy(`wt-merge:${wt.name}`);
    setError("");
    try {
      const r = await coding.mergeWorktree(project.path, wt.name, true);
      setNotice(
        `Merged ${wt.name}.${r.output ? ` ${r.output}` : ""}`,
      );
      setWtMergeApproved((prev) => ({ ...prev, [wt.name]: false }));
      await refreshProject(project.path, !dirty);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const removeWorktree = async (wt: Worktree) => {
    if (!project) return;
    if (
      !window.confirm(
        `Remove worktree ${wt.name}? Unmerged changes in it will be lost.`,
      )
    ) {
      return;
    }
    setBusy(`wt-remove:${wt.name}`);
    setError("");
    try {
      await coding.removeWorktree(
        project.path,
        wt.name,
        Boolean(wtForce[wt.name]),
      );
      setWtTurns((prev) => {
        const next = { ...prev };
        delete next[wt.name];
        return next;
      });
      setNotice(`Removed worktree ${wt.name}.`);
      void refreshWorktrees(project.path);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  /* ---------------- custom agents ---------------- */

  const saveAgent = async () => {
    const name = agentForm.name.trim();
    if (!name || !agentForm.prompt.trim()) {
      setError("A custom agent needs a name and a prompt.");
      return;
    }
    setBusy("agent-save");
    setError("");
    try {
      await coding.saveAgent({
        name,
        model: agentForm.model,
        tools: agentForm.tools
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        prompt: agentForm.prompt.trim(),
      });
      setNotice(`Saved custom agent “${name}”.`);
      void refreshAgents();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const runAgent = async (agent: CustomAgent) => {
    const input = (agentInputs[agent.name] ?? "").trim();
    if (!input) {
      setError(`Write an input for agent “${agent.name}” first.`);
      return;
    }
    setBusy(`agent-run:${agent.name}`);
    setError("");
    try {
      const r = await coding.runAgent(agent.name, input);
      setAgentOutput({ name: agent.name, text: r.output ?? "" });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  /* ---------------- tree rendering ---------------- */

  const visibleTree = useMemo(() => {
    const norm = (p: string) => p.replace(/\\/g, "/");
    const collapsedPaths = [...collapsed].map(norm);
    return tree.filter((node) => {
      const p = norm(node.path);
      return !collapsedPaths.some(
        (c) => p !== c && p.startsWith(`${c}/`),
      );
    });
  }, [tree, collapsed]);

  const toggleDir = (path: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">Coding Agent</h1>
      <p className="page-sub">
        Open a project folder, edit files, and give the agent a coding
        task. Nothing is applied until you accept the diff, and
        commands, commits and merges need your approval tick. Models
        run on your own official provider API keys or your loaded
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
      {readOnly && (
        <p className="mt-4 text-xs text-gray-500">
          Read-only mode — you can open and read projects, but editing,
          tasks, commands and commits need an active licence.
        </p>
      )}

      <CodingGuidelinesPanel projectPath={project?.path}
        readOnly={readOnly} />

      <div className="card mt-4">
        <h2 className="section-title">Project folder</h2>
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label className="min-w-64 flex-1 text-sm">
            <span className="mb-1 block text-xs text-gray-500">
              Full path on this computer
            </span>
            <input
              className={codingInputCls}
              value={pathInput}
              placeholder="e.g. C:\\Users\\you\\projects\\my-app or /home/you/my-app"
              onChange={(e) => setPathInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void openProject();
              }}
            />
          </label>
          <button
            className="btn-primary"
            disabled={busy === "open"}
            onClick={() => void openProject()}
          >
            {busy === "open" ? "Opening…" : "Open project"}
          </button>
        </div>
        {project && (
          <p className="mt-2 text-sm text-gray-500">
            <span className="font-semibold text-inherit">{project.name}</span>
            {" · "}
            <span className="font-mono text-xs">{project.path}</span>
            {project.is_git
              ? ` · git${project.branch ? ` · branch ${project.branch}` : ""}`
              : " · not a git repository"}
          </p>
        )}
      </div>

      {project && (
        <>
          <div className="mt-4 grid items-start gap-4 lg:grid-cols-[280px_1fr]">
            <div className="card">
              <h2 className="section-title">Files</h2>
              {tree.length === 0 ? (
                <p className="mt-2 text-sm text-gray-500">
                  This folder looks empty.
                </p>
              ) : (
                <ul className="mt-2 max-h-[32rem] overflow-auto text-sm">
                  {visibleTree.map((node: TreeNode) => (
                    <li key={`${node.path}-${node.depth}`}>
                      <button
                        className={`flex w-full items-center gap-1.5 rounded px-1.5 py-1 text-left hover:bg-gray-100 dark:hover:bg-slate-800 ${
                          node.type === "file" && node.path === openPath
                            ? "bg-teal-50 font-semibold dark:bg-teal-950"
                            : ""
                        }`}
                        style={{ paddingLeft: `${6 + node.depth * 14}px` }}
                        title={node.path}
                        disabled={busy === `file:${node.path}`}
                        onClick={() =>
                          node.type === "dir"
                            ? toggleDir(node.path)
                            : void openFile(project.path, node.path)
                        }
                      >
                        <span className="shrink-0 text-xs text-gray-400">
                          {node.type === "dir"
                            ? collapsed.has(node.path)
                              ? "▸ 📁"
                              : "▾ 📁"
                            : "📄"}
                        </span>
                        <span className="truncate">{node.name}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="card min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="section-title min-w-0 flex-1 truncate">
                  {openPath || "Editor"}
                  {dirty && (
                    <span className="ml-2 text-sm font-normal text-orange-600 dark:text-orange-300">
                      ● unsaved changes
                    </span>
                  )}
                </h2>
                {language && <span className="pill">{language}</span>}
                <button
                  className="btn-primary"
                  disabled={readOnly || !openPath || !dirty || busy !== ""}
                  onClick={() => void saveFile()}
                >
                  {busy === "save-file" ? "Saving…" : "Save file"}
                </button>
              </div>
              <div className="mt-3">
                <CodeEditor
                  value={fileContent}
                  onChange={setFileContent}
                  readOnly={readOnly || !openPath}
                  placeholder={
                    openPath
                      ? "Empty file — start typing."
                      : "Pick a file on the left to view and edit it here."
                  }
                />
              </div>
              <p className="mt-2 text-xs text-gray-500">
                Simple syntax colours (keywords, strings, comments,
                numbers) with line numbers. Tab inserts two spaces.
              </p>
            </div>
          </div>

          <div className="card mt-4">
            <h2 className="section-title">Ask the coding agent</h2>
            <p className="mt-1 text-sm text-gray-500">
              The agent finds context, plans, implements, reviews and
              tests — then shows you a diff for every file. Nothing
              changes on disk until you accept.
            </p>
            <textarea
              className={`${codingInputCls} mt-3 min-h-24`}
              value={task}
              disabled={readOnly || taskRunning}
              placeholder="e.g. Add a dark-mode toggle to the settings page and update the tests."
              onChange={(e) => setTask(e.target.value)}
            />
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <div className="w-64">
                <ModelSelect
                  value={model}
                  onChange={setModel}
                  disabled={readOnly || taskRunning}
                />
              </div>
              <button
                className="btn-primary"
                disabled={readOnly || taskRunning}
                onClick={() => void runTask()}
              >
                {taskRunning ? "Agent working…" : "Run task"}
              </button>
            </div>

            {taskRunning && (
              <ol className="mt-4 space-y-2">
                {PIPELINE_STAGES.map((name) => (
                  <li
                    key={name}
                    className="flex items-center gap-2 rounded-md border border-gray-200 p-3 text-sm dark:border-slate-700"
                  >
                    <span className="inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-teal-500" />
                    <span className="font-semibold">{name}</span>
                    <span className="text-xs text-gray-500">
                      waiting for the run to finish…
                    </span>
                  </li>
                ))}
              </ol>
            )}

            {turn && !taskRunning && (
              <TurnView
                turn={turn}
                readOnly={readOnly}
                busy={busy}
                onAccept={(path) => void decideTurn("accept", path)}
                onReject={(path) => void decideTurn("reject", path)}
                onUndo={() => void decideTurn("undo")}
              />
            )}
          </div>

          <div className="mt-4 grid items-start gap-4 lg:grid-cols-2">
            <div className="card">
              <h2 className="section-title">Run a command</h2>
              <p className="mt-1 text-sm text-gray-500">
                Runs inside the project folder on this computer. Only
                run commands you understand.
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                {["npm test", "npm run build", "git status"].map((c) => (
                  <button
                    key={c}
                    className="pill"
                    disabled={readOnly}
                    onClick={() => setCommand(c)}
                  >
                    {c}
                  </button>
                ))}
              </div>
              <input
                className={`${codingInputCls} mt-3 font-mono`}
                value={command}
                disabled={readOnly}
                placeholder="e.g. npm test"
                onChange={(e) => setCommand(e.target.value)}
              />
              <label className="mt-3 flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={commandApproved}
                  disabled={readOnly}
                  onChange={(e) => setCommandApproved(e.target.checked)}
                />
                <span>
                  I approve running this exact command in{" "}
                  <span className="font-mono text-xs">{project.path}</span>.
                </span>
              </label>
              <button
                className="btn-primary mt-3"
                disabled={
                  readOnly ||
                  !command.trim() ||
                  !commandApproved ||
                  busy !== ""
                }
                onClick={() => void runCommand()}
              >
                {busy === "command" ? "Running…" : "Run command"}
              </button>
              {commandExit !== null && (
                <div className="mt-3">
                  <span className={`pill ${commandExit === 0 ? "" : "bad"}`}>
                    exit code {commandExit}
                  </span>
                  <pre className="mt-2 max-h-64 overflow-auto rounded-md border border-gray-200 p-2 font-mono text-xs whitespace-pre-wrap dark:border-slate-700">
                    {commandOutput || "(no output)"}
                  </pre>
                </div>
              )}
            </div>

            <div className="card">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="section-title">Git</h2>
                <button
                  className="btn-ghost"
                  disabled={busy !== ""}
                  onClick={() => void refreshGit(project.path)}
                >
                  Refresh status
                </button>
              </div>
              {!project.is_git ? (
                <p className="mt-2 text-sm text-gray-500">
                  This folder is not a git repository, so status and
                  commits are unavailable. Worktrees below also need
                  git.
                </p>
              ) : git === null ? (
                <p className="mt-2 text-sm text-gray-500">
                  Loading git status…
                </p>
              ) : (
                <>
                  <p className="mt-2 text-sm text-gray-500">
                    Branch{" "}
                    <span className="font-semibold">
                      {git.branch ?? project.branch ?? "—"}
                    </span>
                    {" · "}
                    {git.files.length === 0
                      ? "working tree clean"
                      : `${git.files.length} changed file(s)`}
                  </p>
                  {git.files.length > 0 && (
                    <ul className="mt-2 max-h-40 overflow-auto text-sm">
                      {git.files.map((f) => (
                        <li key={f.path} className="flex gap-2 py-0.5">
                          <span className="pill shrink-0">{f.status}</span>
                          <span className="truncate font-mono text-xs" title={f.path}>
                            {f.path}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                  {git.diff && (
                    <details className="mt-3">
                      <summary className="cursor-pointer text-sm font-semibold">
                        Show full diff
                      </summary>
                      <div className="mt-2">
                        <DiffView diff={git.diff} />
                      </div>
                    </details>
                  )}
                  <label className="mt-4 block text-sm">
                    <span className="mb-1 block text-xs text-gray-500">
                      Commit message
                    </span>
                    <input
                      className={codingInputCls}
                      value={commitMessage}
                      disabled={readOnly}
                      placeholder="e.g. Add dark-mode toggle"
                      onChange={(e) => setCommitMessage(e.target.value)}
                    />
                  </label>
                  <label className="mt-3 flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={commitApproved}
                      disabled={readOnly}
                      onChange={(e) => setCommitApproved(e.target.checked)}
                    />
                    <span>
                      I approve committing the current changes with
                      this message.
                    </span>
                  </label>
                  <button
                    className="btn-primary mt-3"
                    disabled={
                      readOnly ||
                      !commitMessage.trim() ||
                      !commitApproved ||
                      busy !== ""
                    }
                    onClick={() => void commit()}
                  >
                    {busy === "commit" ? "Committing…" : "Commit"}
                  </button>
                  {commitOutput && (
                    <pre className="mt-3 max-h-40 overflow-auto rounded-md border border-gray-200 p-2 font-mono text-xs whitespace-pre-wrap dark:border-slate-700">
                      {commitOutput}
                    </pre>
                  )}
                </>
              )}
            </div>
          </div>

          <div className="card mt-4">
            <h2 className="section-title">Parallel agents (git worktrees)</h2>
            <p className="mt-1 text-sm text-gray-500">
              Create 2–4 separate copies (worktrees) of this repo, run
              a task in each one at the same time, compare the diff
              stats, then merge only the version you like. Needs a
              git repository.
            </p>
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <label className="text-sm">
                <span className="mb-1 block text-xs text-gray-500">
                  How many
                </span>
                <select
                  className={codingInputCls}
                  value={wtCount}
                  disabled={readOnly || !project.is_git}
                  onChange={(e) => setWtCount(Number(e.target.value))}
                >
                  {[2, 3, 4].map((n) => (
                    <option key={n} value={n}>
                      {n} worktrees
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-sm">
                <span className="mb-1 block text-xs text-gray-500">
                  Name prefix
                </span>
                <input
                  className={codingInputCls}
                  value={wtPrefix}
                  disabled={readOnly || !project.is_git}
                  placeholder="try"
                  onChange={(e) => setWtPrefix(e.target.value)}
                />
              </label>
              <button
                className="btn-primary"
                disabled={readOnly || !project.is_git || busy !== ""}
                onClick={() => void createWorktrees()}
              >
                {busy === "wt-create"
                  ? "Creating…"
                  : `Create ${wtCount} worktrees`}
              </button>
              <button
                className="btn-ghost"
                disabled={busy !== ""}
                onClick={() => void refreshWorktrees(project.path)}
              >
                Refresh list
              </button>
            </div>

            <label className="mt-4 block text-sm">
              <span className="mb-1 block text-xs text-gray-500">
                Shared task for every worktree (you can override it per
                worktree below)
              </span>
              <textarea
                className={`${codingInputCls} min-h-16`}
                value={wtTask}
                disabled={readOnly}
                placeholder="e.g. Make the home page load faster."
                onChange={(e) => setWtTask(e.target.value)}
              />
            </label>
            <div className="mt-2 flex flex-wrap items-center gap-3">
              <button
                className="btn-primary"
                disabled={readOnly || worktrees.length === 0 || busy !== ""}
                onClick={() => void runAllWorktrees()}
              >
                {busy === "wt-run-all"
                  ? "Agents working…"
                  : "Run task in all worktrees"}
              </button>
              <span className="text-xs text-gray-500">
                Uses the model selected above ({model}).
              </span>
            </div>

            {worktrees.length === 0 ? (
              <p className="mt-4 text-sm text-gray-500">
                No worktrees yet for this project.
              </p>
            ) : (
              <div className="mt-4 grid items-start gap-3 md:grid-cols-2">
                {worktrees.map((wt) => {
                  const wtTurn = wtTurns[wt.name];
                  return (
                    <div
                      key={wt.name}
                      className="rounded-md border border-gray-200 p-3 dark:border-slate-700"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{wt.name}</span>
                        <span className="pill">{wt.branch}</span>
                        <span className="pill">
                          {wt.changed_files ?? 0} changed file(s)
                        </span>
                      </div>
                      <p
                        className="mt-1 truncate font-mono text-xs text-gray-500"
                        title={wt.path}
                      >
                        {wt.path}
                      </p>
                      {wt.diff_stat && (
                        <pre className="mt-2 max-h-32 overflow-auto rounded-md bg-gray-50 p-2 font-mono text-xs whitespace-pre-wrap dark:bg-slate-900">
                          {wt.diff_stat}
                        </pre>
                      )}
                      {wtTurn && (
                        <p className="mt-2 text-sm text-gray-500">
                          Last task: {wtTurn.changes.length} proposed
                          change(s)
                          {wtTurn.summary ? ` — ${wtTurn.summary}` : ""}
                        </p>
                      )}
                      <textarea
                        className={`${codingInputCls} mt-3 min-h-14`}
                        value={wtTasks[wt.name] ?? ""}
                        disabled={readOnly}
                        placeholder={
                          wtTask
                            ? "Leave empty to use the shared task."
                            : "Task for this worktree…"
                        }
                        onChange={(e) =>
                          setWtTasks((prev) => ({
                            ...prev,
                            [wt.name]: e.target.value,
                          }))
                        }
                      />
                      <div className="mt-2 flex flex-wrap gap-2">
                        <button
                          className="btn-ghost"
                          disabled={readOnly || busy !== ""}
                          onClick={() => void runOneWorktree(wt)}
                        >
                          {busy === `wt-run:${wt.name}`
                            ? "Running…"
                            : "Run task here"}
                        </button>
                      </div>
                      <label className="mt-3 flex items-start gap-2 text-sm">
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={Boolean(wtMergeApproved[wt.name])}
                          disabled={readOnly}
                          onChange={(e) =>
                            setWtMergeApproved((prev) => ({
                              ...prev,
                              [wt.name]: e.target.checked,
                            }))
                          }
                        />
                        <span>
                          I approve merging <strong>{wt.name}</strong>{" "}
                          into the main project.
                        </span>
                      </label>
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        <button
                          className="btn-primary"
                          disabled={
                            readOnly ||
                            !wtMergeApproved[wt.name] ||
                            busy !== ""
                          }
                          onClick={() => void mergeWorktree(wt)}
                        >
                          {busy === `wt-merge:${wt.name}`
                            ? "Merging…"
                            : "Merge this one"}
                        </button>
                        <label className="flex items-center gap-1.5 text-xs text-gray-500">
                          <input
                            type="checkbox"
                            checked={Boolean(wtForce[wt.name])}
                            disabled={readOnly}
                            onChange={(e) =>
                              setWtForce((prev) => ({
                                ...prev,
                                [wt.name]: e.target.checked,
                              }))
                            }
                          />
                          force remove
                        </label>
                        <button
                          className="btn-ghost"
                          disabled={readOnly || busy !== ""}
                          onClick={() => void removeWorktree(wt)}
                        >
                          Remove
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}

      <div className="card mt-4">
        <h2 className="section-title">Custom agents</h2>
        <p className="mt-1 text-sm text-gray-500">
          Define your own small agent — a name, a model, the tools it
          may use, and its instructions — then run it on any input.
        </p>
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <label className="block text-sm">
            <span className="mb-1 block text-xs text-gray-500">Name</span>
            <input
              className={codingInputCls}
              value={agentForm.name}
              disabled={readOnly}
              placeholder="e.g. code-reviewer"
              onChange={(e) =>
                setAgentForm({ ...agentForm, name: e.target.value })
              }
            />
          </label>
          <ModelSelect
            value={agentForm.model}
            disabled={readOnly}
            onChange={(m) => setAgentForm({ ...agentForm, model: m })}
          />
          <label className="block text-sm md:col-span-2">
            <span className="mb-1 block text-xs text-gray-500">
              Tools (comma-separated)
            </span>
            <input
              className={`${codingInputCls} font-mono`}
              value={agentForm.tools}
              disabled={readOnly}
              placeholder={TOOL_SUGGESTIONS}
              onChange={(e) =>
                setAgentForm({ ...agentForm, tools: e.target.value })
              }
            />
          </label>
          <label className="block text-sm md:col-span-2">
            <span className="mb-1 block text-xs text-gray-500">
              Prompt / instructions
            </span>
            <textarea
              className={`${codingInputCls} min-h-20`}
              value={agentForm.prompt}
              disabled={readOnly}
              placeholder="e.g. You review code for bugs and security issues. Be brief and specific."
              onChange={(e) =>
                setAgentForm({ ...agentForm, prompt: e.target.value })
              }
            />
          </label>
        </div>
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-semibold">
            Preview as JSON
          </summary>
          <pre className="mt-2 overflow-auto rounded-md bg-gray-50 p-3 font-mono text-xs dark:bg-slate-900">
            {JSON.stringify(
              {
                name: agentForm.name.trim(),
                model: agentForm.model,
                tools: agentForm.tools
                  .split(",")
                  .map((t) => t.trim())
                  .filter(Boolean),
                prompt: agentForm.prompt.trim(),
              },
              null,
              2,
            )}
          </pre>
        </details>
        <button
          className="btn-primary mt-3"
          disabled={readOnly || busy !== ""}
          onClick={() => void saveAgent()}
        >
          {busy === "agent-save" ? "Saving…" : "Save agent"}
        </button>

        {agents.length === 0 ? (
          <p className="mt-4 text-sm text-gray-500">
            No custom agents saved yet.
          </p>
        ) : (
          <ul className="mt-4 space-y-3">
            {agents.map((agent) => (
              <li
                key={agent.name}
                className="rounded-md border border-gray-200 p-3 dark:border-slate-700"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold">{agent.name}</span>
                  <span className="pill">{agent.model}</span>
                  {(agent.tools ?? []).map((t) => (
                    <span key={t} className="pill">
                      {t}
                    </span>
                  ))}
                  <button
                    className="btn-ghost ml-auto"
                    disabled={readOnly}
                    onClick={() =>
                      setAgentForm({
                        name: agent.name,
                        model: agent.model,
                        tools: (agent.tools ?? []).join(", "),
                        prompt: agent.prompt ?? "",
                      })
                    }
                  >
                    Edit in form
                  </button>
                </div>
                {agent.prompt && (
                  <p className="mt-1 line-clamp-2 text-sm text-gray-500">
                    {agent.prompt}
                  </p>
                )}
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  <label className="min-w-64 flex-1 text-sm">
                    <span className="mb-1 block text-xs text-gray-500">
                      Input for {agent.name}
                    </span>
                    <input
                      className={codingInputCls}
                      value={agentInputs[agent.name] ?? ""}
                      disabled={readOnly}
                      placeholder="What should this agent work on?"
                      onChange={(e) =>
                        setAgentInputs((prev) => ({
                          ...prev,
                          [agent.name]: e.target.value,
                        }))
                      }
                    />
                  </label>
                  <button
                    className="btn-primary"
                    disabled={readOnly || busy !== ""}
                    onClick={() => void runAgent(agent)}
                  >
                    {busy === `agent-run:${agent.name}`
                      ? "Running…"
                      : "Run agent"}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}

        {agentOutput && (
          <div className="mt-4">
            <h3 className="section-title">Output — {agentOutput.name}</h3>
            <pre className="mt-2 max-h-80 overflow-auto rounded-md border border-gray-200 p-3 text-sm whitespace-pre-wrap dark:border-slate-700">
              {agentOutput.text || "(empty output)"}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}
