import { useCallback, useEffect, useState } from "react";
import {
  downloadBase64, employeesApi,
  type AgentKey, type Employee, type EmployeeTask,
} from "../lib/employees";
import { LabelBar, LabelChips, useLabels }
  from "../components/Labels";
import CreateAgentDialog from "../components/CreateAgentDialog";
import ImportSkillDialog from "../components/ImportSkillDialog";
import { deviceRouteLabel } from "../lib/createAgent";
import type { LicenseState } from "../lib/types";

type Tab = "team" | "tasks" | "studio" | "setup";
const TABS: { id: Tab; label: string }[] = [
  { id: "team", label: "Employees" },
  { id: "tasks", label: "Tasks" },
  { id: "studio", label: "Studio" },
  { id: "setup", label: "Set up & access" },
];
const DEPARTMENTS = ["Marketing", "Sales", "Engineering",
  "Creative", "Research", "Ops"];
const TASK_TYPES = ["general", "video", "image", "writing",
  "code", "research", "marketing", "sales", "design", "ops"];

export default function Employees(
  { readOnly, license }:
  { readOnly?: boolean; license?: LicenseState }) {
  const [tab, setTab] = useState<Tab>("team");
  const [createOpen, setCreateOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [team, setTeam] = useState<Employee[]>([]);
  const [tasks, setTasks] = useState<EmployeeTask[]>([]);
  const [paused, setPaused] = useState(false);
  const [guidelines, setGuidelines] = useState(true);
  const [keys, setKeys] = useState<AgentKey[]>([]);
  const [audit, setAudit] = useState<{ id: string; actor: string;
    action: string; detail: string; at: string }[]>([]);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [form, setForm] = useState({ handle: "", name: "",
    role: "", department: "Marketing", model: "hub-fast" });
  const [selected, setSelected] = useState("");
  const [files, setFiles] = useState<{ path: string;
    size: number }[]>([]);
  const [filePath, setFilePath] = useState("IDENTITY.md");
  const [fileText, setFileText] = useState("");
  const [newModel, setNewModel] = useState("");
  const [backups, setBackups] = useState<{ name: string;
    size: number }[]>([]);

  const [assignTo, setAssignTo] = useState("");
  const [prompt, setPrompt] = useState("");
  const [taskType, setTaskType] = useState("general");
  const [batchText, setBatchText] = useState("");
  const [openTask, setOpenTask] = useState<EmployeeTask | null>(
    null);
  const [reply, setReply] = useState("");

  const [studioKind, setStudioKind] = useState("image");
  const [studioPrompt, setStudioPrompt] = useState("");
  const [studioResult, setStudioResult] = useState("");

  const [keyName, setKeyName] = useState("");
  const [keyScopes, setKeyScopes] = useState<string[]>(["read",
    "generate"]);
  const [newKey, setNewKey] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [list, taskList, settings] = await Promise.all([
        employeesApi.list(), employeesApi.tasks(),
        employeesApi.settings()]);
      setTeam(list.employees);
      setPaused(list.settings.paused);
      setGuidelines(settings.settings.coding_guidelines);
      setTasks(taskList.tasks);
      setKeys(settings.keys);
      setAudit(settings.audit);
      setAssignTo((prev) => prev || list.employees[0]?.handle
        || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };

  const openEmployee = async (handle: string) => {
    setSelected(handle);
    try {
      const [detail, snaps] = await Promise.all([
        employeesApi.files(handle), employeesApi.backups(handle)]);
      setFiles(detail.employee.files ?? []);
      setBackups(snaps.backups);
      const file = await employeesApi.readFile(handle,
        "IDENTITY.md");
      setFilePath("IDENTITY.md");
      setFileText(file.content);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const employee = team.find((e) => e.handle === selected);
  const agentLabels = useLabels("agent", "employee");
  const [checkedAgents, setCheckedAgents] = useState<string[]>([]);
  const visibleTeam = team.filter(
    (e) => agentLabels.matches(e.handle));
  const toggleChecked = (handle: string, on: boolean) =>
    setCheckedAgents((prev) => on
      ? [...new Set([...prev, handle])]
      : prev.filter((h) => h !== handle));

  return (
    <div>
      <h1 className="page-title">AI Employees</h1>
      <p className="page-sub">
        Your team, on your hub models. Each employee keeps their
        own identity, soul, memory and skills — change the model
        any time and the employee stays.
      </p>
      {paused && (
        <div className="card mt-4 border-red-300">
          ⏸ Kill switch is ON — no new tasks run until you resume
          in Set up &amp; access.
        </div>
      )}
      <div className="mt-4 flex flex-wrap gap-1">
        {TABS.map((t) => (
          <button key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
      </div>
      {notice && <div className="card mt-4 border-emerald-300">
        {notice}</div>}
      {error && <div className="card mt-4 border-red-300">
        {error}</div>}

      {tab === "team" && (
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <div className="card">
            <div className="flex items-center justify-between gap-2">
              <h2 className="font-semibold">Create employee</h2>
              <span className="flex flex-wrap gap-1">
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => setImportOpen(true)}>
                  ⬇ Import skill
                </button>
                <button className="btn-primary" disabled={readOnly}
                  onClick={() => setCreateOpen(true)}>
                  + Add agent
                </button>
              </span>
            </div>
            {importOpen && (
              <ImportSkillDialog readOnly={readOnly}
                onClose={() => setImportOpen(false)}
                onInstalled={(names) => setNotice(
                  `Imported skill(s) ${names.join(", ")} — ` +
                  "enable them for employees on the Skills page.")} />
            )}
            {createOpen && (
              <CreateAgentDialog
                plan={license?.claims?.plan ?? "free"}
                licenseStatus={license?.status}
                readOnly={readOnly}
                onClose={() => setCreateOpen(false)}
                onCreated={(employee) => {
                  setNotice(
                    `Created ${employee.avatar?.emoji ?? ""} ` +
                    `${employee.name} (@${employee.handle}) on ` +
                    `${deviceRouteLabel({
                      kind: employee.device?.kind === "local"
                        ? "auto"
                        : employee.device?.kind ?? "auto",
                    })}.`);
                  void refresh();
                }}
              />
            )}
            <div className="mt-3 grid gap-2">
              <input className="input" placeholder="@handle (e.g. maya)"
                value={form.handle}
                onChange={(e) => setForm({ ...form,
                  handle: e.target.value })} />
              <input className="input" placeholder="Name"
                value={form.name}
                onChange={(e) => setForm({ ...form,
                  name: e.target.value })} />
              <input className="input" placeholder="Role (e.g. Marketing Lead)"
                value={form.role}
                onChange={(e) => setForm({ ...form,
                  role: e.target.value })} />
              <div className="flex gap-2">
                <select className="input" value={form.department}
                  onChange={(e) => setForm({ ...form,
                    department: e.target.value })}>
                  {DEPARTMENTS.map((d) => (
                    <option key={d}>{d}</option>))}
                </select>
                <input className="input" placeholder="custom dept"
                  onChange={(e) => e.target.value && setForm({
                    ...form, department: e.target.value })} />
              </div>
              <input className="input"
                placeholder="Model / hub alias (hub-fast, hub-quality…)"
                value={form.model}
                onChange={(e) => setForm({ ...form,
                  model: e.target.value })} />
              <button className="btn-primary" disabled={busy
                || readOnly}
                onClick={() => act(async () => {
                  const r = await employeesApi.create(form);
                  return `Created @${r.employee.handle} — ${r.employee.role}.`;
                })}>Create employee</button>
            </div>
            <h3 className="mt-5 font-semibold">
              One-click team templates</h3>
            <div className="mt-2 flex flex-wrap gap-2">
              {["marketing", "sales", "engineering", "creative",
                "research"].map((dept) => (
                <button key={dept} className="btn-ghost"
                  disabled={busy || readOnly}
                  onClick={() => act(async () => {
                    const r = await employeesApi.team(dept);
                    return `${r.department} team: ${r.created.length} created` +
                      (r.skipped_existing.length
                        ? `, skipped existing ${r.skipped_existing.join(", ")}`
                        : "") + ".";
                  })}>{dept}</button>
              ))}
            </div>
            <h3 className="mt-5 font-semibold">Your team
              ({visibleTeam.length} of {team.length})</h3>
            <div className="mt-2">
              <LabelBar kind="agent" entityType="employee"
                labels={agentLabels.labels}
                filterId={agentLabels.filterId}
                onFilter={agentLabels.setFilterId}
                selectedIds={checkedAgents} readOnly={readOnly}
                noun="employees"
                onChanged={(msg) => {
                  setNotice(msg);
                  void agentLabels.reloadLabels();
                }} />
            </div>
            <div className="mt-2 grid gap-2">
              {visibleTeam.map((e) => (
                <div key={e.handle}
                  className="flex items-start gap-2">
                  <input type="checkbox" className="mt-3"
                    checked={checkedAgents.includes(e.handle)}
                    aria-label={`Select @${e.handle} for bulk labelling`}
                    onChange={(ev) =>
                      toggleChecked(e.handle, ev.target.checked)} />
                  <button className="btn-ghost flex-1 text-left"
                    onClick={() => void openEmployee(e.handle)}>
                    <b>{e.avatar?.emoji ?? ""} @{e.handle}</b>{" "}
                    {e.name} — {e.role}
                    <span className="opacity-70">
                      {" "}· {e.department} · {e.model} ·{" "}
                      {e.tasks_open ?? 0} open /{" "}
                      {e.tasks_total ?? 0} tasks</span>
                    <span className="block text-xs opacity-70">
                      Device: {deviceRouteLabel({
                        kind: e.device?.kind === "local"
                          ? "auto" : e.device?.kind ?? "auto",
                      })}
                      {e.device?.status
                        ? ` · ${e.device.status}` : ""}
                      {e.device?.workspace
                        ? ` · ${e.device.workspace}` : ""}
                    </span>
                    <span className="mt-1 block">
                      <LabelChips labels={
                        agentLabels.assignments[e.handle] ?? []} />
                    </span>
                  </button>
                </div>
              ))}
              {team.length === 0 && <p className="opacity-70">
                No employees yet — create one or use a template.
              </p>}
              {team.length > 0 && visibleTeam.length === 0 && (
                <p className="opacity-70">
                  No employees carry this label yet.
                </p>
              )}
            </div>
          </div>

          <div className="card">
            {!employee && <p className="opacity-70">
              Pick an employee to edit their files, change their
              model, or back them up.</p>}
            {employee && (
              <div>
                <h2 className="font-semibold">
                  @{employee.handle} — {employee.role}</h2>
                <p className="opacity-70">
                  {employee.department} · runs on{" "}
                  {employee.model}</p>
                <div className="mt-3 flex flex-wrap gap-2">
                  {files.map((f) => (
                    <button key={f.path}
                      className={filePath === f.path
                        ? "btn-primary" : "btn-ghost"}
                      onClick={async () => {
                        const r = await employeesApi.readFile(
                          employee.handle, f.path);
                        setFilePath(f.path);
                        setFileText(r.content);
                      }}>{f.path}</button>
                  ))}
                </div>
                <textarea className="input mt-3" rows={14}
                  value={fileText}
                  onChange={(e) => setFileText(e.target.value)} />
                <div className="mt-2 flex flex-wrap gap-2">
                  <button className="btn-primary"
                    disabled={busy || readOnly}
                    onClick={() => act(async () => {
                      await employeesApi.writeFile(
                        employee.handle, filePath, fileText);
                      return `Saved ${filePath} for @${employee.handle}.`;
                    })}>Save {filePath}</button>
                  <button className="btn-ghost"
                    onClick={() => act(async () => {
                      const path = window.prompt(
                        "New file, e.g. skills/seo.md or memory/2026-12-22.md");
                      if (!path) return "Cancelled.";
                      await employeesApi.writeFile(
                        employee.handle, path, "# New note\n");
                      await openEmployee(employee.handle);
                      return `Created ${path}.`;
                    })}>+ memory/skill file</button>
                </div>
                <h3 className="mt-5 font-semibold">
                  Change model / provider</h3>
                <p className="opacity-70">
                  Identity, memory, skills and history move with
                  the employee; a summary carry-over is written to
                  MEMORY.md.</p>
                <div className="mt-2 flex gap-2">
                  <input className="input"
                    placeholder="hub-quality / local model…"
                    value={newModel}
                    onChange={(e) => setNewModel(e.target.value)} />
                  <button className="btn-primary"
                    disabled={busy || readOnly || !newModel}
                    onClick={() => act(async () => {
                      const r = await employeesApi.setModel(
                        employee.handle, newModel);
                      return `@${r.employee.handle} now runs on ${r.employee.model}.`;
                    })}>Switch</button>
                </div>
                <h3 className="mt-5 font-semibold">
                  Backups (last 30 kept)</h3>
                <div className="mt-2 flex flex-wrap gap-2">
                  <button className="btn-ghost" disabled={busy}
                    onClick={() => act(async () => {
                      const r = await employeesApi.backup(
                        employee.handle);
                      await openEmployee(employee.handle);
                      return `Snapshot ${r.snapshot} saved.`;
                    })}>Snapshot now</button>
                  <button className="btn-ghost" disabled={busy}
                    onClick={() => act(async () => {
                      const r = await employeesApi.exportZip(
                        employee.handle);
                      downloadBase64(r.filename, r.zip_base64);
                      return `Exported ${r.filename}.`;
                    })}>Export zip</button>
                  <button className="btn-ghost" disabled={busy
                    || readOnly}
                    onClick={() => act(async () => {
                      if (!window.confirm(
                        `Remove @${employee.handle}? Their folder is kept on disk.`))
                        return "Cancelled.";
                      await employeesApi.remove(employee.handle);
                      setSelected("");
                      return `Removed @${employee.handle} (files kept).`;
                    })}>Remove</button>
                </div>
                <div className="mt-2 grid gap-1">
                  {backups.map((b) => (
                    <div key={b.name}
                      className="flex items-center gap-2">
                      <span className="opacity-70">{b.name}</span>
                      <button className="btn-ghost"
                        disabled={busy || readOnly}
                        onClick={() => act(async () => {
                          await employeesApi.restore(
                            employee.handle, b.name);
                          await openEmployee(employee.handle);
                          return `Restored ${b.name}.`;
                        })}>Restore</button>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {tab === "tasks" && (
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <div className="card">
            <h2 className="font-semibold">Assign a task</h2>
            <p className="opacity-70">
              Plain words, by name — e.g. “@maya write a launch
              post”. Task codes carry the type: V video, M
              marketing, C code…</p>
            <div className="mt-3 grid gap-2">
              <div className="flex gap-2">
                <select className="input" value={assignTo}
                  onChange={(e) => setAssignTo(e.target.value)}>
                  {team.map((e) => (
                    <option key={e.handle} value={e.handle}>
                      @{e.handle} — {e.role}</option>
                  ))}
                </select>
                <select className="input" style={{ width: "auto" }}
                  value={taskType}
                  onChange={(e) => setTaskType(e.target.value)}>
                  {TASK_TYPES.map((t) => (
                    <option key={t}>{t}</option>))}
                </select>
              </div>
              <textarea className="input" rows={4}
                placeholder="What should they do?"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)} />
              <button className="btn-primary"
                disabled={busy || readOnly || !assignTo || !prompt}
                onClick={() => act(async () => {
                  const r = await employeesApi.createTask(
                    assignTo, prompt, taskType);
                  setOpenTask(r.task);
                  setPrompt("");
                  return `${r.task.code} ${r.task.status} — @${r.task.employee}.`;
                })}>Assign to @{assignTo || "…"}</button>
            </div>
            <h3 className="mt-5 font-semibold">
              Queue / batch (one prompt per line)</h3>
            <textarea className="input mt-2" rows={4}
              placeholder={"Write 3 headline options\nDraft the FAQ\nSummarize the brief"}
              value={batchText}
              onChange={(e) => setBatchText(e.target.value)} />
            <div className="mt-2 flex gap-2">
              <button className="btn-ghost"
                disabled={busy || readOnly || !assignTo
                  || !batchText}
                onClick={() => act(async () => {
                  const r = await employeesApi.batch(assignTo,
                    batchText, taskType);
                  setBatchText("");
                  return `Batch done: ${r.count} tasks for @${assignTo}.`;
                })}>Run batch</button>
              <button className="btn-ghost" disabled={busy}
                onClick={() => act(async () => {
                  const r = await employeesApi.runQueue();
                  return `Queue: ran ${r.ran} waiting task(s).`;
                })}>Run queue</button>
            </div>
            <h3 className="mt-5 font-semibold">All tasks</h3>
            <div className="mt-2 grid gap-2">
              {tasks.map((t) => (
                <button key={t.code} className="btn-ghost text-left"
                  onClick={() => setOpenTask(t)}>
                  <b>{t.code}</b> @{t.employee} [{t.status}]{" "}
                  {t.title}
                </button>
              ))}
              {tasks.length === 0 && <p className="opacity-70">
                No tasks yet.</p>}
            </div>
          </div>
          <div className="card">
            {!openTask && <p className="opacity-70">
              Pick a task to read the answer and reply.</p>}
            {openTask && (
              <div>
                <h2 className="font-semibold">
                  {openTask.code} — {openTask.title}</h2>
                <p className="opacity-70">
                  @{openTask.employee} · {openTask.status} ·{" "}
                  {openTask.model}
                  {openTask.usage?.output_tokens
                    ? ` · ${openTask.usage.output_tokens} output tokens`
                    : ""}</p>
                <div className="mt-3 grid gap-3">
                  {openTask.messages.map((m, i) => (
                    <div key={i} className="card">
                      <b>{m.role === "user" ? "You"
                        : `@${openTask.employee}`}</b>
                      <pre className="mt-1 whitespace-pre-wrap">
                        {m.content}</pre>
                    </div>
                  ))}
                </div>
                {openTask.error && <p className="mt-2">
                  Error: {openTask.error}</p>}
                {openTask.files.length > 0 && (
                  <p className="mt-2 opacity-70">
                    Files saved with task:{" "}
                    {openTask.files.map((f) => f.path)
                      .join(", ")}</p>
                )}
                <textarea className="input mt-3" rows={3}
                  placeholder="Follow-up reply…"
                  value={reply}
                  onChange={(e) => setReply(e.target.value)} />
                <button className="btn-primary mt-2"
                  disabled={busy || readOnly || !reply}
                  onClick={() => act(async () => {
                    const r = await employeesApi.reply(
                      openTask.code, reply);
                    setOpenTask(r.task);
                    setReply("");
                    return `${r.task.code} updated (${r.task.status}).`;
                  })}>Send follow-up</button>
              </div>
            )}
          </div>
        </div>
      )}

      {tab === "studio" && (
        <div className="card mt-4">
          <h2 className="font-semibold">Studio</h2>
          <p className="opacity-70">
            Generate an image or video brief for an employee via
            your configured providers (Marketing Studio image keys
            / Video Kit). No provider key = a plain message, never
            a fake asset.</p>
          <div className="mt-3 grid gap-2">
            <div className="flex gap-2">
              <select className="input" value={assignTo}
                onChange={(e) => setAssignTo(e.target.value)}>
                {team.map((e) => (
                  <option key={e.handle} value={e.handle}>
                    @{e.handle} — {e.role}</option>
                ))}
              </select>
              <select className="input" style={{ width: "auto" }}
                value={studioKind}
                onChange={(e) => setStudioKind(e.target.value)}>
                <option value="image">image</option>
                <option value="video">video</option>
              </select>
            </div>
            <textarea className="input" rows={3}
              placeholder="Describe the image / video…"
              value={studioPrompt}
              onChange={(e) => setStudioPrompt(e.target.value)} />
            <button className="btn-primary"
              disabled={busy || readOnly || !assignTo
                || !studioPrompt}
              onClick={() => act(async () => {
                const r = await employeesApi.studio(assignTo,
                  studioKind, studioPrompt);
                setStudioResult(
                  `${r.task} [${r.status}] ${r.message ?? r.note ?? ""}`);
                return `Studio task ${r.task} created.`;
              })}>Generate</button>
            {studioResult && <p>{studioResult}</p>}
          </div>
        </div>
      )}

      {tab === "setup" && (
        <div className="mt-4 grid gap-4 lg:grid-cols-2">
          <div className="card">
            <h2 className="font-semibold">Kill switch &amp; rules</h2>
            <div className="mt-3 grid gap-2">
              <button className={paused ? "btn-primary"
                : "btn-ghost"} disabled={busy || readOnly}
                onClick={() => act(async () => {
                  const r = await employeesApi.pause(!paused);
                  return r.settings.paused
                    ? "Paused — no new employee tasks run."
                    : "Resumed — employees can take tasks again.";
                })}>
                {paused ? "▶ Resume employees"
                  : "⏸ Pause all employees (kill switch)"}
              </button>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={guidelines}
                  disabled={readOnly}
                  onChange={(e) => act(async () => {
                    await employeesApi.guidelines(
                      e.target.checked);
                    return e.target.checked
                      ? "Coding guidelines ON for Engineering employees."
                      : "Coding guidelines OFF.";
                  })} />
                Coding guidelines for Engineering employees
                (think first · simplicity · surgical · goal-driven)
              </label>
            </div>
            <h3 className="mt-5 font-semibold">
              Agent access</h3>
            <p className="opacity-70">
              Other agents and tools can assign work with a
              per-agent key. Scopes: <b>read</b> (list/wait),{" "}
              <b>generate</b> (+ assign/reply), <b>staff</b>{" "}
              (+ create employees, change models).</p>
            <pre className="mt-2 whitespace-pre-wrap text-sm">
{`REST   GET  /v1/employees
       POST /v1/tasks            {employee, prompt, type}
       GET  /v1/tasks/V-0012?wait=120
       POST /v1/tasks/V-0012/reply
       GET  /v1/openapi.json
Header X-LocalBotz-Agent-Key: <your key>

MCP    employee_list · task_create · task_wait
       task_reply · employee_set_model

CLI    localbotz assign @maya "Write a launch post"
       localbotz wait V-0012
       localbotz employees
       (env LOCALBOTZ_AGENT_KEY)`}</pre>
            <h3 className="mt-5 font-semibold">Audit log</h3>
            <div className="mt-2 grid gap-1 text-sm">
              {audit.slice(0, 20).map((a) => (
                <div key={a.id} className="opacity-80">
                  {a.at} · {a.actor} · {a.action} {a.detail}
                </div>
              ))}
              {audit.length === 0 && <p className="opacity-70">
                Nothing yet.</p>}
            </div>
          </div>
          <div className="card">
            <h2 className="font-semibold">Per-agent keys</h2>
            <div className="mt-3 grid gap-2">
              <input className="input"
                placeholder="Key name (e.g. office-agent)"
                value={keyName}
                onChange={(e) => setKeyName(e.target.value)} />
              <div className="flex gap-3">
                {["read", "generate", "staff"].map((scope) => (
                  <label key={scope}
                    className="flex items-center gap-1">
                    <input type="checkbox"
                      checked={keyScopes.includes(scope)}
                      onChange={(e) => setKeyScopes(
                        e.target.checked
                          ? [...keyScopes, scope]
                          : keyScopes.filter(
                            (s) => s !== scope))} />
                    {scope}
                  </label>
                ))}
              </div>
              <button className="btn-primary"
                disabled={busy || readOnly || !keyName
                  || keyScopes.length === 0}
                onClick={() => act(async () => {
                  const r = await employeesApi.createKey(keyName,
                    keyScopes);
                  setNewKey(r.key ?? "");
                  setKeyName("");
                  return "Key created — copy it now, it is shown once.";
                })}>Create key</button>
              {newKey && (
                <div className="card border-amber-300">
                  <b>Copy now (shown once):</b>
                  <pre className="whitespace-pre-wrap break-all">
                    {newKey}</pre>
                </div>
              )}
            </div>
            <div className="mt-4 grid gap-2">
              {keys.map((k) => (
                <div key={k.id}
                  className="flex items-center gap-2">
                  <span>
                    <b>{k.name}</b> {k.prefix} ·{" "}
                    {k.scopes.join("+")} ·{" "}
                    {k.enabled ? "active" : "revoked"}
                  </span>
                  {k.enabled && (
                    <button className="btn-ghost"
                      disabled={busy || readOnly}
                      onClick={() => act(async () => {
                        await employeesApi.revokeKey(k.id);
                        return `Revoked ${k.name}.`;
                      })}>Revoke</button>
                  )}
                </div>
              ))}
              {keys.length === 0 && <p className="opacity-70">
                No agent keys yet.</p>}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
