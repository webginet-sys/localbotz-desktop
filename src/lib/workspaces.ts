/**
 * Client for LocalBotz Workspaces + the account menu.
 * Personal is the built-in workspace holding everything not moved
 * elsewhere; team workspaces isolate their agents, tasks, library
 * items, memories and topics, with owner/admin/member/viewer
 * roles and per-workspace usage / trial credits.
 * Original Webginet Team implementation.
 */
import { request } from "./sidecar";

export type WorkspaceKind = "personal" | "team";
export type WorkspaceRole = "owner" | "admin" | "member" | "viewer";
export type WorkspaceEntityType =
  | "agent" | "task" | "library" | "memory" | "topic";

export interface WorkspaceMember {
  id: string;
  name: string;
  email: string;
  role: WorkspaceRole;
  status: "active" | "invited";
  invited_at: string;
  joined_at: string;
  invite_pending: boolean;
}

export interface WorkspaceStats {
  agents: number;
  topics: number;
  messages: number;
  tasks: number;
  library: number;
  memories: number;
  tokens: number;
  trial_credits_used: number;
  trial_credits_total: number;
  trial_credits_percent: number;
  usage_events: number;
}

export interface Workspace {
  id: string;
  name: string;
  kind: WorkspaceKind;
  color: string;
  icon: string;
  description: string;
  created_at: string;
  updated_at: string;
  trial_credits_total: number;
  members: WorkspaceMember[];
  member_count: number;
  active: boolean;
  stats: WorkspaceStats;
}

export interface WorkspacesOverview {
  active: Workspace;
  active_id: string;
  workspaces: Workspace[];
  colors: string[];
  icons: string[];
  roles: WorkspaceRole[];
  entity_types: WorkspaceEntityType[];
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

/** Tell the rest of the app the active workspace changed, so
 * pages can refresh their scoped data instantly. */
export function announceWorkspaceChanged(workspace: Workspace) {
  window.dispatchEvent(
    new CustomEvent("localbotz-workspace-changed", {
      detail: workspace,
    }),
  );
}

export const workspacesApi = {
  overview: () => get<WorkspacesOverview>("/workspaces/overview"),
  create: (draft: {
    name: string;
    kind?: WorkspaceKind;
    color?: string;
    icon?: string;
    description?: string;
  }) => post<{ workspace: Workspace }>("/workspaces/create", draft),
  update: (id: string, patch: Partial<{
    name: string;
    color: string;
    icon: string;
    description: string;
    trial_credits_total: number;
  }>) => post<{ workspace: Workspace }>("/workspaces/update",
    { id, ...patch }),
  remove: (id: string) =>
    post<{ deleted: string; name: string;
      released_to_personal: number; active_id: string }>(
      "/workspaces/delete", { id }),
  switchTo: async (id: string) => {
    const data = await post<{ workspace: Workspace }>(
      "/workspaces/switch", { id });
    announceWorkspaceChanged(data.workspace);
    return data;
  },
  invite: (workspaceId: string, email: string,
    role: WorkspaceRole, name = "") =>
    post<{ workspace: Workspace; invite_code: string;
      invite_text: string }>("/workspaces/invite", {
      workspace_id: workspaceId, email, role, name,
    }),
  acceptInvite: (workspaceId: string, code: string) =>
    post<{ workspace: Workspace }>("/workspaces/accept-invite", {
      workspace_id: workspaceId, code,
    }),
  updateMember: (workspaceId: string, memberId: string,
    patch: { role?: WorkspaceRole; name?: string }) =>
    post<{ workspace: Workspace }>("/workspaces/members/update", {
      workspace_id: workspaceId, member_id: memberId, ...patch,
    }),
  removeMember: (workspaceId: string, memberId: string) =>
    post<{ workspace: Workspace }>("/workspaces/members/remove", {
      workspace_id: workspaceId, member_id: memberId,
    }),
  assign: (workspaceId: string, entityType: WorkspaceEntityType,
    entityIds: string[]) =>
    post<{ workspace: Workspace; moved: string[] }>(
      "/workspaces/assign", {
        workspace_id: workspaceId, entity_type: entityType,
        entity_ids: entityIds,
      }),
  contents: (workspaceId: string) =>
    get<{ workspace_id: string;
      contents: Record<WorkspaceEntityType, string[]>;
      note: string }>(
      `/workspaces/contents?workspace_id=${encodeURIComponent(workspaceId)}`),
  recordUsage: (messages: number, tokens: number, kind = "run") =>
    post<{ workspace: Workspace }>("/workspaces/usage", {
      messages, tokens, kind,
    }),
};

/** App-lock check for Sign out (profile password, scrypt-hashed
 * in the sidecar; the password itself is never stored). */
export function checkAppLockPassword(password: string) {
  return post<{ ok: boolean }>("/profile/password/check", { password });
}
