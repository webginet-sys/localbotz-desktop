/**
 * Client for LocalBotz Built-in Tools.
 * Seventeen built-in tools with per-agent enable/disable and
 * ask/allow/deny permission, usage counts, test probes and an
 * approval queue for mutating/external actions.
 * Original Webginet Team implementation.
 */
import { request } from "./sidecar";

export type ToolPermission = "ask" | "allow" | "deny";

export interface BuiltinToolAction {
  name: string;
  description: string;
  mutating: boolean;
  always_ask: boolean;
  args: Record<string, string>;
}

export interface BuiltinTool {
  id: string;
  name: string;
  icon: string;
  description: string;
  module: string;
  view: string;
  default_permission: ToolPermission;
  actions: BuiltinToolAction[];
  enabled: boolean;
  permission: ToolPermission;
  usage_count: number;
  error_count: number;
  last_used: string | null;
}

export interface ToolAgent {
  id: string;
  name: string;
  kind: string;
}

export interface ToolApproval {
  id: string;
  agent: string;
  tool: string;
  tool_name: string;
  action: string;
  args: Record<string, unknown>;
  status: string;
  created_at: string;
}

export interface RichCard {
  id: string;
  kind: "card";
  title: string;
  body: string;
  fields: Record<string, string>;
  rows: unknown[];
  actions: { label: string; value: string }[];
  created_at: string;
  agent?: string;
}

export interface ToolsList {
  agent: string;
  agents: ToolAgent[];
  tools: BuiltinTool[];
  count: number;
  approvals: ToolApproval[];
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

export const builtinToolsApi = {
  list: (agent = "") =>
    get<ToolsList>(
      `/builtin-tools/list${agent ? `?agent=${encodeURIComponent(agent)}` : ""}`),
  set: (agent: string, tool: string,
        patch: { enabled?: boolean; permission?: ToolPermission }) =>
    post<{ agent: string; tool: string; enabled: boolean;
           permission: ToolPermission }>(
      "/builtin-tools/set", { agent, tool, ...patch }),
  call: (agent: string, tool: string, action: string,
         args: Record<string, unknown> = {}) =>
    post<{ status: string; result?: unknown; message?: string;
           approval_id?: string; usage_count?: number }>(
      "/builtin-tools/call", { agent, tool, action, args }),
  test: (agent: string, tool: string) =>
    post<{ ok: boolean; tool: string; action?: string;
           message: string; result?: unknown }>(
      "/builtin-tools/test", { agent, tool }),
  approvals: () =>
    get<{ approvals: ToolApproval[] }>("/builtin-tools/approvals"),
  decide: (approvalId: string, decision: "approve" | "deny") =>
    post<{ status: string }>("/builtin-tools/decide",
      { approval_id: approvalId, decision }),
};
