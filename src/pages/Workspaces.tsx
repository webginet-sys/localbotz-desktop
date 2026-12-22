import { useCallback, useEffect, useState } from "react";
import {
  workspacesApi,
  type Workspace,
  type WorkspaceEntityType,
  type WorkspaceRole,
} from "../lib/workspaces";
import { employeesApi } from "../lib/employees";

/**
 * Workspaces: Personal + team workspaces with isolated agents,
 * tasks, library items, memories and topics. Create / rename /
 * delete, switch instantly, invite members with
 * owner/admin/member/viewer roles, move content between
 * workspaces and see usage per workspace.
 * Original Webginet Team implementation.
 */

const ENTITY_LABELS: Record<WorkspaceEntityType, string> = {
  agent: "Agent",
  task: "Task",
  library: "Library item",
  memory: "Memory",
  topic: "Topic (session)",
};

export default function Workspaces({
  readOnly = false,
}: {
  readOnly?: boolean;
}) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeId, setActiveId] = useState("personal");
  const [colors, setColors] = useState<string[]>([]);
  const [icons, setIcons] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState<"team" | "personal">("team");
  const [renames, setRenames] = useState<Record<string, string>>({});
  const [inviteEmail, setInviteEmail] = useState<
    Record<string, string>>({});
  const [inviteRole, setInviteRole] = useState<
    Record<string, WorkspaceRole>>({});
  const [inviteText, setInviteText] = useState("");
  const [moveType, setMoveType] =
    useState<WorkspaceEntityType>("agent");
  const [moveId, setMoveId] = useState("");
  const [moveTarget, setMoveTarget] = useState("");
  const [agentHandles, setAgentHandles] = useState<string[]>([]);
  const [contents, setContents] = useState<
    Record<string, Record<string, string[]>>>({});

  const refresh = useCallback(async () => {
    try {
      const overview = await workspacesApi.overview();
      setWorkspaces(overview.workspaces);
      setActiveId(overview.active_id);
      setColors(overview.colors);
      setIcons(overview.icons);
      setError("");
      const all: Record<string, Record<string, string[]>> = {};
      for (const w of overview.workspaces) {
        try {
          const data = await workspacesApi.contents(w.id);
          all[w.id] = data.contents;
        } catch {
          all[w.id] = {};
        }
      }
      setContents(all);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void refresh();
    employeesApi
      .list()
      .then((d) =>
        setAgentHandles((d.employees ?? []).map((e) => e.handle)))
      .catch(() => {});
  }, [refresh]);

  async function run(action: () => Promise<string>) {
    setError("");
    setNotice("");
    try {
      setNotice(await action());
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <div className="mx-auto w-full max-w-5xl px-6 py-6">
      <h1 className="text-2xl font-bold">Workspaces</h1>
      <p className="mt-1 text-sm text-gray-500">
        Each workspace keeps its own agents, tasks, library,
        memories and topics. Anything you have not moved lives in
        Personal. Switching is instant — the account menu and
        scoped pages follow the active workspace.
      </p>
      {error && <p className="mt-3 text-sm text-red-600">{error}</p>}
      {notice && (
        <p className="mt-3 text-sm text-teal-700 dark:text-teal-300">
          {notice}
        </p>
      )}

      <div className="card mt-4">
        <h2 className="font-bold">New workspace</h2>
        <div className="mt-2 flex flex-wrap gap-2">
          <input
            className="input min-w-52 flex-1"
            placeholder="Workspace name, e.g. Webginet Team"
            value={newName}
            disabled={readOnly}
            onChange={(e) => setNewName(e.target.value)}
          />
          <select
            className="input"
            value={newKind}
            disabled={readOnly}
            onChange={(e) =>
              setNewKind(e.target.value as "team" | "personal")}
            aria-label="Workspace kind"
          >
            <option value="team">Team</option>
            <option value="personal">Personal</option>
          </select>
          <button
            className="btn-primary"
            disabled={readOnly || !newName.trim()}
            onClick={() =>
              void run(async () => {
                const data = await workspacesApi.create({
                  name: newName.trim(),
                  kind: newKind,
                  color: colors[workspaces.length % colors.length],
                  icon: icons[workspaces.length % icons.length],
                });
                setNewName("");
                return `Created and switched to ${data.workspace.name}.`;
              })}
          >
            Create workspace
          </button>
        </div>
      </div>

      <div className="card mt-4">
        <h2 className="font-bold">Move content</h2>
        <p className="mt-1 text-sm text-gray-500">
          Moved content is only visible in its new workspace.
          Moving it back to Personal makes it part of your own
          workspace again.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <select
            className="input"
            value={moveType}
            disabled={readOnly}
            onChange={(e) =>
              setMoveType(e.target.value as WorkspaceEntityType)}
            aria-label="Content type"
          >
            {Object.entries(ENTITY_LABELS).map(([value, label]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>
          <input
            className="input min-w-44 flex-1"
            placeholder={
              moveType === "agent"
                ? "Agent handle, e.g. maya"
                : `${ENTITY_LABELS[moveType]} id`}
            value={moveId}
            disabled={readOnly}
            list={moveType === "agent" ? "workspace-agents" : undefined}
            onChange={(e) => setMoveId(e.target.value)}
          />
          <datalist id="workspace-agents">
            {agentHandles.map((h) => <option key={h} value={h} />)}
          </datalist>
          <select
            className="input"
            value={moveTarget}
            disabled={readOnly}
            onChange={(e) => setMoveTarget(e.target.value)}
            aria-label="Move to workspace"
          >
            <option value="">Move to…</option>
            {workspaces.map((w) => (
              <option key={w.id} value={w.id}>{w.name}</option>
            ))}
          </select>
          <button
            className="btn-primary"
            disabled={readOnly || !moveId.trim() || !moveTarget}
            onClick={() =>
              void run(async () => {
                await workspacesApi.assign(
                  moveTarget, moveType, [moveId.trim()]);
                const target = workspaces.find(
                  (w) => w.id === moveTarget);
                return `Moved ${ENTITY_LABELS[moveType].toLowerCase()} ${moveId.trim()} to ${target?.name ?? "workspace"}.`;
              })}
          >
            Move
          </button>
        </div>
      </div>

      {inviteText && (
        <div className="card mt-4">
          <h2 className="font-bold">Invite ready to share</h2>
          <p className="mt-1 text-sm text-gray-500">
            LocalBotz does not email invites — share this text with
            your teammate. They accept with the code in their
            Workspaces page.
          </p>
          <textarea
            className="input mt-2 w-full"
            readOnly
            rows={3}
            value={inviteText}
            onFocus={(e) => e.target.select()}
          />
        </div>
      )}

      <div className="mt-4 space-y-4">
        {workspaces.map((w) => (
          <section key={w.id} className="card" aria-label={w.name}>
            <div className="flex flex-wrap items-center gap-3">
              <span
                className="flex h-11 w-11 items-center justify-center rounded-xl text-xl text-white"
                style={{ background: w.color }}
                aria-hidden
              >
                {w.icon}
              </span>
              <div className="min-w-0 flex-1">
                <h2 className="font-bold">
                  {w.name}{" "}
                  <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs font-medium text-gray-500 dark:bg-slate-800">
                    {w.kind === "personal" ? "Personal" : "Team"}
                  </span>
                  {w.id === activeId && (
                    <span className="ml-1 text-sm text-teal-700 dark:text-teal-300">
                      ✓ Active
                    </span>
                  )}
                </h2>
                <p className="text-sm text-gray-500">
                  {w.member_count} member
                  {w.member_count === 1 ? "" : "s"} ·{" "}
                  {w.stats.agents} agents · {w.stats.topics} topics
                  · {w.stats.messages} messages · {w.stats.tasks}{" "}
                  tasks · {w.stats.library} library ·{" "}
                  {w.stats.memories} memories
                </p>
              </div>
              {w.id !== activeId && (
                <button
                  className="btn-primary"
                  disabled={readOnly}
                  onClick={() =>
                    void run(async () => {
                      await workspacesApi.switchTo(w.id);
                      return `Switched to ${w.name}.`;
                    })}
                >
                  Switch
                </button>
              )}
            </div>

            <div className="mt-3">
              <div className="flex justify-between text-sm">
                <span className="text-gray-500">
                  Trial credits · {w.stats.tokens} tokens
                </span>
                <span>
                  {w.stats.trial_credits_used} /{" "}
                  {w.stats.trial_credits_total} (
                  {w.stats.trial_credits_percent}%)
                </span>
              </div>
              <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-gray-100 dark:bg-slate-800">
                <div
                  className="h-full rounded-full"
                  style={{
                    width: `${w.stats.trial_credits_percent}%`,
                    background: w.color,
                  }}
                />
              </div>
            </div>

            <div className="mt-3 flex flex-wrap gap-2">
              <input
                className="input min-w-44"
                placeholder={`Rename ${w.name}`}
                value={renames[w.id] ?? ""}
                disabled={readOnly}
                onChange={(e) =>
                  setRenames((prev) => ({
                    ...prev, [w.id]: e.target.value,
                  }))}
              />
              <button
                className="btn-ghost"
                disabled={readOnly || !renames[w.id]?.trim()}
                onClick={() =>
                  void run(async () => {
                    await workspacesApi.update(w.id, {
                      name: renames[w.id].trim(),
                    });
                    setRenames((prev) => ({ ...prev, [w.id]: "" }));
                    return "Workspace renamed.";
                  })}
              >
                Rename
              </button>
              {w.id !== "personal" && (
                <button
                  className="btn-ghost text-red-600"
                  disabled={readOnly}
                  onClick={() =>
                    void run(async () => {
                      const data = await workspacesApi.remove(w.id);
                      return `Deleted ${data.name}; ${data.released_to_personal} item(s) returned to Personal.`;
                    })}
                >
                  Delete workspace
                </button>
              )}
            </div>

            <h3 className="mt-4 font-semibold">Members</h3>
            <ul className="mt-1 space-y-1 text-sm">
              {w.members.map((m) => (
                <li
                  key={m.id}
                  className="flex flex-wrap items-center gap-2"
                >
                  <span className="font-medium">{m.name}</span>
                  {m.email && (
                    <span className="text-gray-500">{m.email}</span>
                  )}
                  {m.status === "invited" && (
                    <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs text-amber-800">
                      Invited
                    </span>
                  )}
                  <select
                    className="input !py-1"
                    value={m.role}
                    disabled={readOnly || w.kind === "personal"}
                    aria-label={`Role for ${m.name}`}
                    onChange={(e) =>
                      void run(async () => {
                        await workspacesApi.updateMember(
                          w.id, m.id, {
                            role: e.target.value as WorkspaceRole,
                          });
                        return `${m.name} is now ${e.target.value}.`;
                      })}
                  >
                    <option value="owner">Owner</option>
                    <option value="admin">Admin</option>
                    <option value="member">Member</option>
                    <option value="viewer">Viewer</option>
                  </select>
                  {w.kind === "team" && (
                    <button
                      className="text-red-600"
                      disabled={readOnly}
                      onClick={() =>
                        void run(async () => {
                          await workspacesApi.removeMember(w.id, m.id);
                          return `Removed ${m.name}.`;
                        })}
                    >
                      Remove
                    </button>
                  )}
                </li>
              ))}
            </ul>

            {w.kind === "team" && (
              <div className="mt-2 flex flex-wrap gap-2">
                <input
                  className="input min-w-52 flex-1"
                  placeholder="Teammate email"
                  value={inviteEmail[w.id] ?? ""}
                  disabled={readOnly}
                  onChange={(e) =>
                    setInviteEmail((prev) => ({
                      ...prev, [w.id]: e.target.value,
                    }))}
                />
                <select
                  className="input"
                  value={inviteRole[w.id] ?? "member"}
                  disabled={readOnly}
                  aria-label="Invite role"
                  onChange={(e) =>
                    setInviteRole((prev) => ({
                      ...prev,
                      [w.id]: e.target.value as WorkspaceRole,
                    }))}
                >
                  <option value="admin">Admin</option>
                  <option value="member">Member</option>
                  <option value="viewer">Viewer</option>
                </select>
                <button
                  className="btn-primary"
                  disabled={readOnly || !inviteEmail[w.id]?.trim()}
                  onClick={() =>
                    void run(async () => {
                      const data = await workspacesApi.invite(
                        w.id,
                        inviteEmail[w.id].trim(),
                        inviteRole[w.id] ?? "member",
                      );
                      setInviteText(data.invite_text);
                      setInviteEmail((prev) => ({
                        ...prev, [w.id]: "",
                      }));
                      return "Invite created — share the text below.";
                    })}
                >
                  Invite member
                </button>
              </div>
            )}

            <h3 className="mt-4 font-semibold">Content here</h3>
            <p className="mt-1 text-sm text-gray-500">
              {Object.entries(contents[w.id] ?? {})
                .filter(([, ids]) => ids.length > 0)
                .map(([type, ids]) =>
                  `${ENTITY_LABELS[type as WorkspaceEntityType]}: ${ids.join(", ")}`)
                .join(" · ") ||
                (w.id === "personal"
                  ? "Everything not moved elsewhere."
                  : "Nothing moved here yet.")}
            </p>
          </section>
        ))}
      </div>
    </div>
  );
}
