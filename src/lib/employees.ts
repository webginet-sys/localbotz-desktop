/**
 * Client for LocalBotz AI Employees. Employees run on the hub's
 * official provider APIs / local models. Each employee owns a
 * folder (IDENTITY.md, SOUL.md, MEMORY.md, memory/, skills/) and
 * answers tasks with codes like V-0012.
 */
import { request } from "./sidecar";

export interface EmployeeAvatar { emoji: string; color: string }
export interface EmployeeDevice {
  kind: "auto" | "local" | "cloud-sandbox" | "cloud-host" | "cli";
  host_id?: string; cli_agent?: string; workspace?: string;
  status?: string; last_wake_at?: string;
}

export interface Employee {
  handle: string; name: string; role: string; department: string;
  model: string; status: string; created_at: string;
  avatar?: EmployeeAvatar; device?: EmployeeDevice;
  tasks_total?: number; tasks_open?: number;
  model_history?: { model: string; at: string; from?: string }[];
  files?: { path: string; size: number }[];
}

export interface EmployeeTask {
  code: string; employee: string; type: string; title: string;
  prompt: string; status: string; model: string; answer: string;
  device?: EmployeeDevice; device_route?: string;
  device_note?: string;
  error: string; created_at: string; updated_at: string;
  messages: { role: string; content: string; at: string }[];
  files: { name: string; path: string; size: number }[];
  usage?: { model?: string; provider?: string;
    input_tokens?: number; output_tokens?: number;
    cost_usd?: number };
}

export interface AgentKey {
  id: string; name: string; scopes: string[]; prefix: string;
  created_at: string; last_used_at: string | null;
  enabled: boolean; key?: string; note?: string;
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

export const employeesApi = {
  list: () => get<{ employees: Employee[];
    settings: { paused: boolean; coding_guidelines: boolean } }>(
    "/employees/list"),
  create: (data: Record<string, unknown>) =>
    post<{ employee: Employee }>("/employees/create", data),
  update: (handle: string, data: Record<string, unknown>) =>
    post<{ employee: Employee }>("/employees/update",
      { handle, ...data }),
  remove: (handle: string) =>
    post<{ ok: boolean }>("/employees/delete", { handle }),
  setModel: (handle: string, model: string) =>
    post<{ employee: Employee }>("/employees/set-model",
      { handle, model }),
  deviceStatus: (handle: string) =>
    get<{ handle: string; device: EmployeeDevice; route: string }>(
      `/employees/device-status?handle=${encodeURIComponent(handle)}`),
  team: (department: string) =>
    post<{ department: string; created: Employee[];
      skipped_existing: string[] }>("/employees/team",
      { department }),
  files: (handle: string) =>
    get<{ employee: Employee }>(
      `/employees/files?handle=${encodeURIComponent(handle)}`),
  readFile: (handle: string, path: string) =>
    post<{ path: string; content: string }>(
      "/employees/file/read", { handle, path }),
  writeFile: (handle: string, path: string, content: string) =>
    post<{ path: string; size: number }>(
      "/employees/file/write", { handle, path, content }),
  backup: (handle: string) =>
    post<{ snapshot: string; snapshots: string[] }>(
      "/employees/backup", { handle }),
  backups: (handle: string) =>
    get<{ backups: { name: string; size: number }[] }>(
      `/employees/backups?handle=${encodeURIComponent(handle)}`),
  restore: (handle: string, snapshot: string) =>
    post<{ ok: boolean }>("/employees/restore",
      { handle, snapshot }),
  exportZip: (handle: string) =>
    post<{ filename: string; zip_base64: string }>(
      "/employees/export", { handle }),

  tasks: (employee = "") =>
    get<{ tasks: EmployeeTask[] }>(
      `/employees/tasks?employee=${encodeURIComponent(employee)}`),
  createTask: (employee: string, prompt: string, type: string) =>
    post<{ task: EmployeeTask }>("/employees/task/create",
      { employee, prompt, type }),
  reply: (code: string, message: string) =>
    post<{ task: EmployeeTask }>("/employees/task/reply",
      { code, message }),
  batch: (employee: string, prompts: string, type: string) =>
    post<{ count: number; tasks: EmployeeTask[] }>(
      "/employees/task/batch", { employee, prompts, type }),
  runQueue: () => post<{ ran: number; codes: string[] }>(
    "/employees/queue/run"),
  studio: (employee: string, kind: string, prompt: string) =>
    post<{ task: string; kind: string; status: string;
      message?: string; note?: string;
      variations?: { data_url: string }[] }>(
      "/employees/studio", { employee, kind, prompt }),

  settings: () => get<{
    settings: { paused: boolean; coding_guidelines: boolean };
    keys: AgentKey[];
    audit: { id: string; actor: string; action: string;
      detail: string; at: string }[];
  }>("/employees/settings"),
  pause: (paused: boolean) =>
    post<{ settings: { paused: boolean } }>("/employees/pause",
      { paused }),
  guidelines: (enabled: boolean) =>
    post<{ settings: { coding_guidelines: boolean } }>(
      "/employees/guidelines", { enabled }),
  createKey: (name: string, scopes: string[]) =>
    post<AgentKey>("/employees/keys/create", { name, scopes }),
  revokeKey: (id: string) =>
    post<{ ok: boolean }>("/employees/keys/revoke", { id }),
};

export function downloadBase64(filename: string, base64: string) {
  const bytes = Uint8Array.from(atob(base64),
    (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes]));
  const link = document.createElement("a");
  link.href = url; link.download = filename; link.click();
  URL.revokeObjectURL(url);
}
