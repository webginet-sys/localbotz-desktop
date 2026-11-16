/** MCP servers API (Library tab) — thin wrappers over the sidecar. */
import { request } from "./sidecar";

export interface McpServer {
  id: string;
  name: string;
  command: string;
  args: string[];
  /** Env keys mapped to their keychain secret names — never values. */
  env: Record<string, string>;
  enabled: boolean;
  status: "stopped" | "running" | "error";
  tools: string[];
  error: string;
  signed_in: boolean;
  created_at: number;
  updated_at: number;
}

export interface McpLog {
  ts: number;
  line: string;
}

export const mcpApi = {
  list: () =>
    request<{ servers: McpServer[] }>("GET", "/library/mcp").then(
      (r) => r.servers,
    ),
  create: (body: {
    name: string;
    command: string;
    args: string[];
    env: Record<string, string>;
  }) => request<McpServer>("POST", "/library/mcp", body),
  import: (body: { source: string; data: string }) =>
    request<{ servers: McpServer[] }>("POST", "/library/mcp/import", body).then(
      (r) => r.servers,
    ),
  update: (id: string, patch: Partial<McpServer>) =>
    request<McpServer>("PATCH", `/library/mcp/${encodeURIComponent(id)}`, patch),
  remove: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/library/mcp/${encodeURIComponent(id)}`),
  restart: (id: string) =>
    request<McpServer>("POST", `/library/mcp/${encodeURIComponent(id)}/restart`),
  logs: (id: string) =>
    request<{ logs: McpLog[] }>(
      "GET",
      `/library/mcp/${encodeURIComponent(id)}/logs`,
    ).then((r) => r.logs),
  signIn: (id: string, token: string) =>
    request<McpServer>(
      "POST",
      `/library/mcp/${encodeURIComponent(id)}/signin`,
      { token },
    ),
};
