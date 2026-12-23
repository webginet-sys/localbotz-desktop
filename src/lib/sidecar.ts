/**
 * Client for the LocalBotz sidecar (localhost only).
 *
 * In the Tauri app the Rust shell spawns the sidecar and hands the
 * frontend its URL + per-launch token via the `get_sidecar_info`
 * command. In a plain browser (vite dev / preview) the sidecar is
 * started by hand and its URL/token come from env:
 *   VITE_SIDECAR_URL   (default http://127.0.0.1:18721)
 *   VITE_SIDECAR_TOKEN (printed by the sidecar on start)
 */
import type { DashboardStats, DeviceInfo, SettingsMap, UsageSummary } from "./types";

export interface SidecarInfo {
  url: string;
  token: string;
  available: boolean;
  log_path?: string;
  error?: string;
}

let cached: SidecarInfo | null = null;

declare global {
  interface Window {
    __TAURI__?: { core?: { invoke?: (cmd: string) => Promise<unknown> } };
  }
}

async function tauriInvoke<T>(cmd: string): Promise<T | null> {
  // Prefer the official API package; the __TAURI__ global only
  // exists when app.withGlobalTauri is set, and relying on it alone
  // left the frontend with no sidecar token (every call 401 /
  // "Failed to fetch") in the packaged Windows build.
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return (await invoke(cmd)) as T;
  } catch {
    /* not running inside Tauri (vite dev) or command missing */
  }
  const invoke = window.__TAURI__?.core?.invoke;
  if (!invoke) return null;
  try {
    return (await invoke(cmd)) as T;
  } catch {
    return null;
  }
}

export async function getSidecarInfo(): Promise<SidecarInfo> {
  if (cached) return cached;
  const fromTauri = await tauriInvoke<SidecarInfo>("get_sidecar_info");
  if (fromTauri) {
    cached = fromTauri;
    return cached;
  }
  cached = {
    url:
      (import.meta.env.VITE_SIDECAR_URL as string | undefined) ||
      "http://127.0.0.1:18721",
    token: (import.meta.env.VITE_SIDECAR_TOKEN as string | undefined) || "",
    available: true,
  };
  return cached;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function request<T>(
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  // The packaged sidecar is a PyInstaller one-file binary: first
  // launch unpacks it and antivirus scans it, so it can take a
  // while to answer. Retry safe (GET) requests for ~20s instead of
  // failing the whole UI with "Failed to fetch", refreshing the
  // sidecar info each time in case the shell picked a fallback port.
  const attempts = method === "GET" ? 10 : 1;
  let res: Response | null = null;
  let lastError: unknown = null;
  let lastLogPath = "";
  for (let attempt = 0; attempt < attempts; attempt++) {
    if (attempt > 0) {
      cached = null;
      await sleep(Math.min(500 * attempt, 3000));
    }
    const info = await getSidecarInfo();
    lastLogPath = info.log_path || lastLogPath;
    try {
      res = await fetch(info.url + path, {
        method,
        headers: {
          "Content-Type": "application/json",
          ...(info.token ? { Authorization: `Bearer ${info.token}` } : {}),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      break;
    } catch (e) {
      lastError = e;
    }
  }
  if (!res) {
    throw new Error(
      "Local services did not start. Close LocalBotz, wait a few " +
        "seconds and reopen it. If it keeps happening, send the log " +
        (lastLogPath ? `at ${lastLogPath} ` : "file (logs\\sidecar.log) ") +
        "to support. " +
        `(${(lastError as Error)?.message || "Failed to fetch"})`,
    );
  }
  const text = await res.text();
  let data: unknown = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { error: text || `Sidecar answered HTTP ${res.status}` };
  }
  if (!res.ok) {
    const msg =
      (data as { error?: string }).error || `Sidecar answered HTTP ${res.status}`;
    throw new Error(msg);
  }
  return data as T;
}

export interface OllamaModel {
  name: string;
  size: number;
  modified_at: string;
  details: Record<string, unknown>;
}

export interface OllamaStatus {
  running: boolean;
  url: string;
  version: string | null;
  models: OllamaModel[];
  models_count: number;
  resolved_default: string | null;
  error?: string;
}

export interface HardwareInfo {
  ram_total_gb: number;
  ram_free_gb: number;
  cpu_count: number;
  gpu: { name: string; vram_mib: number; vram_gb: number } | null;
  suggested_model: string;
  suggested_reason: string;
}

export interface MachineModelFit {
  id: string;
  name: string;
  weights_gb: number;
  needed_gb: number;
  ollama: string;
  note: string;
  rating: "runs_well" | "offload" | "too_big";
  speed: string;
  est_tok_per_sec: number | null;
  gpu_fit_fraction: number;
  fit_label: string;
}

export interface MachineInfo {
  machine_name: string;
  os: string;
  cpu: { name: string; cores: number };
  ram_total_gb: number;
  ram_free_gb: number;
  gpu: {
    name: string;
    vram_gb: number | null;
    vram_used_gb: number | null;
    shared: boolean;
    source: string;
  } | null;
  disk_free_gb: number;
  disk_total_gb: number;
  models: MachineModelFit[];
}

export interface LocalProviderStatus {
  label: string;
  reachable: boolean;
  url: string;
  models: string[];
  loaded?: { name: string; size_gb: number; vram_gb: number }[];
}

export interface EngineModelSettings {
  thinking: "off" | "high";
  system_prompt: string;
  temperature: number;
  max_output_tokens: number;
  top_p: number;
  context_length: number;
  gpu_layers: number | null; // null = auto
  seed: number | null; // null = random
}

export interface EngineModel extends MachineModelFit {
  quant: string;
  license: string;
  downloadable: boolean;
  installed: boolean;
  installed_gb: number;
  loaded: boolean;
  display_name: string;
  supports_thinking: boolean;
  settings: EngineModelSettings;
  recommended: EngineModelSettings;
  settings_customized: boolean;
  download: { status: string; downloaded_gb: number; total_gb: number; error: string | null } | null;
  custom?: boolean;
  gated?: boolean;
  source_url?: string | null;
  context_length?: number | null;
}

export interface EngineSettingsResult {
  id: string;
  settings: EngineModelSettings;
  recommended: EngineModelSettings;
  supports_thinking: boolean;
  customized: boolean;
  reload_required?: boolean;
}

export interface ConnectionTool {
  id: string;
  name: string;
  installed: boolean;
  status: "connected" | "not_connected" | "not_installed";
  command: string | null;
  config_path: string | null;
  config_exists: boolean;
  mcp: boolean;
  note: string;
  install_url: string;
}

export interface GitProfileInput {
  label: string;
  name: string;
  email: string;
  gh_username: string;
  ssh_key_path: string;
}

export interface GitProfile extends GitProfileInput {
  id: string;
  active?: boolean;
}

export interface GitAccountsStatus {
  git: { installed: boolean; version: string | null; path: string | null };
  global: {
    name: string | null;
    email: string | null;
    credential_helper: string | null;
    ssh_command: string | null;
  };
  repo: {
    path: string;
    name: string | null;
    email: string | null;
    ssh_command: string | null;
  } | null;
  gh: {
    installed: boolean;
    path: string | null;
    accounts: { host: string; username: string; active: boolean }[];
  };
  ssh_keys: {
    name: string;
    path: string;
    has_public: boolean;
    fingerprint: string | null;
    type: string | null;
    bits: number | null;
  }[];
  github_known_host: boolean;
  profiles: GitProfile[];
  backups: {
    id: string;
    ts: number;
    scope: string;
    repo_path: string | null;
    profile_label: string;
  }[];
}

export interface GitProfilePreview {
  profile: GitProfile;
  scope: string;
  repo_path: string | null;
  changes: string[];
  commands: string[];
  previous: {
    name: string | null;
    email: string | null;
    ssh_command: string | null;
    gh_active: string | null;
  };
}

export interface HfQuant {
  file: string;
  quant: string;
  size_gb: number;
  rating: "runs_well" | "offload" | "too_big";
  fit_label: string;
  est_tok_per_sec: number | null;
  gpu_fit_fraction: number;
  needed_gb: number;
  best: boolean;
}

export interface HfModel {
  repo: string;
  author: string;
  downloads: number;
  likes: number;
  gated: boolean;
  license: string | null;
  quant_count: number;
  quants: HfQuant[];
  best_quant: HfQuant | null;
  rating: string;
  fit_label: string;
  est_tok_per_sec: number | null;
  url: string;
}

export interface EngineStatus {
  backend: string;
  loaded: {
    id: string;
    display_name: string;
    backend: string;
    weights_gb_estimate: number;
    context_gb_estimate: number;
    license: string;
  } | null;
  idle_unload_minutes: number;
  ram_cap_gb: number;
}

export interface ChatSession {
  id: string;
  title: string;
  folder: string;
  model: string;
  permission_mode: "ask" | "edit" | "full";
  created_at: number;
  updated_at: number;
  message_count: number;
  messages?: ChatMessage[];
}

export interface ChatMessage {
  id: number;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  model: string;
  tokens: number;
  stopped: number;
  created_at: number;
}

export interface ChatStreamEvent {
  type: "token" | "done" | "error";
  text?: string;
  error?: string;
  session_id?: string;
  message_id?: number;
  model?: string;
  tokens?: number;
  stopped?: boolean;
  title?: string;
}

// -- AirLLM (local models for weak PCs) ------------------------------
export interface AirLLMStatus {
  installed: boolean;
  airllm_version: string | null;
  torch_version: string | null;
  cuda: boolean;
  models_dir: string;
  disk_free_bytes: number;
  disk_free_gb: number;
  loaded: string | null;
  busy: boolean;
  busy_what: string | null;
}

export interface AirLLMModel {
  repo_id: string;
  name: string;
  size: number;
  split: boolean;
  path: string;
}

export interface AirLLMRecommendation {
  repo_id: string;
  label: string;
  params_b: number;
  note: string;
  size_gb: number;
  disk_needed_gb: number;
  disk_free_gb: number;
  fits_disk: boolean;
  speed_class: "usable" | "slow" | "very_slow";
  speed_note: string;
  on_disk: boolean;
}

export interface AirLLMRecommendations {
  ram_gb: number;
  gpu_vram_gb: number;
  has_cuda: boolean;
  disk_free_gb: number;
  candidates: AirLLMRecommendation[];
  recommended: AirLLMRecommendation | null;
  recommendation_note: string;
}

export interface AirLLMProgressEvent {
  type: "progress" | "done" | "error";
  stage?: string;
  detail?: string;
  downloaded?: number;
  total?: number;
  error?: string;
  ok?: boolean;
  repo_id?: string;
  loaded?: string;
}

async function requestStream<T>(
  path: string,
  body: unknown,
  onEvent: (event: T) => void,
  signal?: AbortSignal,
): Promise<void> {
  const info = await getSidecarInfo();
  const res = await fetch(info.url + path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(info.token ? { Authorization: `Bearer ${info.token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const text = await res.text();
    let msg = `Sidecar answered HTTP ${res.status}`;
    try {
      const data = JSON.parse(text) as { error?: string };
      if (data.error) msg = data.error;
    } catch {
      /* keep the default */
    }
    throw new Error(msg);
  }
  if (!res.body) return;
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx = buf.indexOf("\n");
    while (idx >= 0) {
      const line = buf.slice(0, idx).trim();
      buf = buf.slice(idx + 1);
      if (line) {
        try {
          onEvent(JSON.parse(line) as T);
        } catch {
          /* a progress line that is not our event shape — ignore */
        }
      }
      idx = buf.indexOf("\n");
    }
  }
  if (buf.trim()) {
    try {
      onEvent(JSON.parse(buf.trim()) as T);
    } catch {
      /* trailing partial line — ignore */
    }
  }
}

// -- Video Kit -------------------------------------------------------
export type VoiceProvider = "elevenlabs" | "ai33" | "none";

export interface VideoKitScene {
  text: string;
  media: string | null;
  score: number | null;
}

export type VideoKitStep =
  | string
  | { name?: string; step?: string; status?: string; detail?: string; error?: string | null };

export interface VideoKitProject {
  id: string;
  title: string;
  script: string;
  voice_provider: VoiceProvider | string;
  voice_id: string;
  media: string[];
  scenes: VideoKitScene[];
  status: string;
  /** 0–100 (a 0–1 fraction is also tolerated by the UI). */
  progress: number;
  steps: VideoKitStep[];
  output: string | null;
  error: string | null;
  encoder: string | null;
  created_at: string | number;
  updated_at: string | number;
}

export interface VideoKitCreate {
  title: string;
  script: string;
  voice_provider: VoiceProvider;
  voice_id: string;
  media: string[];
}

/** Secret-store names for Video Kit / YouTube keys. Values are
 * entered in the app only and never displayed back. */
export const SECRET_ELEVENLABS = "elevenlabs-api-key";
export const SECRET_AI33 = "ai33-api-key";
export const SECRET_YOUTUBE = "youtube-api-key";

// -- YouTube research -------------------------------------------------
/** Research endpoints return JSON objects/arrays whose exact shape
 * varies per tab; the page renders known fields as tables and falls
 * back to a pretty-JSON summary. */
export type YouTubeResult = Record<string, unknown> | unknown[];

export const sidecar = {
  health: () => request<{ ok: boolean; version: string }>("GET", "/health"),
  device: () => request<DeviceInfo>("GET", "/device"),
  getSettings: () => request<SettingsMap>("GET", "/settings"),
  putSettings: (patch: SettingsMap) =>
    request<SettingsMap>("PUT", "/settings", patch),
  getUsage: () => request<UsageSummary>("GET", "/usage"),
  getDashboardStats: (range: "7d" | "30d") =>
    request<DashboardStats>("GET", `/dashboard/stats?range=${range}`),
  recordUsage: (model: string, tokens: number) =>
    request<{ ok: boolean }>("POST", "/usage/record", { model, tokens }),
  deleteAllData: () => request<{ ok: boolean }>("POST", "/data/delete-all"),

  licenseToken: () =>
    request<{ token: string | null; keychain: "os" | "file" }>(
      "GET",
      "/license/token",
    ),
  storeLicenseToken: (token: string) =>
    request<{ stored: boolean; keychain: "os" | "file"; verified?: boolean | null }>(
      "POST",
      "/license/store",
      { token },
    ),
  clearLicenseToken: () =>
    request<{ ok: boolean }>("POST", "/license/clear"),
  activate: (body: { code?: string; license_key?: string }) =>
    request<{
      license_token: string;
      license_id: string;
      plan: string;
      features: string[];
      limits: { devices: number | null; bots: number | null; routines: number | null };
      devices_used: number;
      max_devices: number;
      expires_at: string;
      offline_until: string;
      keychain?: string;
    }>("POST", "/license/activate", body),
  validate: () =>
    request<{
      license_token: string;
      revoked: boolean;
      limits: { devices: number | null; bots: number | null; routines: number | null };
      server_time: number;
    }>("POST", "/license/validate"),
  licenseStatus: () =>
    request<{
      license_id: string;
      plan: string;
      features: string[];
      limits: { devices: number | null; bots: number | null; routines: number | null };
      devices_used: number;
      max_devices: number;
      expires_at: string;
      expired: boolean;
      revoked: boolean;
      valid: boolean;
      server_time: number;
    }>("GET", "/license/status"),
  deactivate: () =>
    request<{ device_fingerprint_hash: string }>("POST", "/license/deactivate"),
  devices: () =>
    request<
      {
        id?: string;
        device?: string;
        device_hash?: string;
        os: string;
        app_version: string;
        last_seen: string;
        revoked?: boolean;
        status?: string;
      }[]
    >("GET", "/license/devices"),
  setSecret: (name: string, value: string) =>
    request<{ stored: boolean; keychain: "os" | "file" }>("POST", "/secrets/set", {
      name,
      value,
    }),
  secretPresent: (name: string) =>
    request<{ present: boolean }>(
      "GET",
      `/secrets/present?name=${encodeURIComponent(name)}`,
    ),
  getNetworkKey: () =>
    request<{ value: string | null }>("GET", "/secrets/get?name=network-api-key"),
  storage: () =>
    request<{
      data_dir: string; models_dir: string;
      data_bytes: number; models_bytes: number;
      disk_total_bytes: number; disk_free_bytes: number;
      folders: string[];
      downloaded: { id: string; name: string; quant: string | null;
        installed_gb: number | null; loaded: boolean }[];
    }>("GET", "/storage"),
  hfStatus: () =>
    request<{ signed_in: boolean; source: string | null }>("GET", "/hf/status"),
  deleteSecret: (name: string) =>
    request<{ ok: boolean }>("POST", "/secrets/delete", { name }),
  starters: () =>
    request<{
      starters: { id: string; title: string; prompt: string }[];
      source?: string;
    }>(
      "GET",
      "/vps/starters",
    ),
  connections: () =>
    request<{ tools: ConnectionTool[] }>("GET", "/connections"),
  connectionPreview: (tool: string, hubUrl: string, alias: string) =>
    request<{ tool: string; config_path: string | null; changes: string[] }>(
      "POST", "/connections/preview", { tool, hub_url: hubUrl, alias }),
  connectionConnect: (tool: string, hubUrl: string, hubKey: string, alias: string) =>
    request<{ ok: boolean; config_path: string | null; backup: string | null;
              base_url: string; model: string; note?: string }>(
      "POST", "/connections/connect",
      { tool, hub_url: hubUrl, hub_key: hubKey, alias }),
  connectionDisconnect: (tool: string) =>
    request<{ ok: boolean; removed?: boolean; note?: string }>(
      "POST", "/connections/disconnect", { tool }),
  gitAccountsStatus: (repo?: string) =>
    request<GitAccountsStatus>(
      "GET", `/git-accounts/status${repo ? `?repo=${encodeURIComponent(repo)}` : ""}`),
  gitProfileAdd: (p: GitProfileInput) =>
    request<{ profile: GitProfile }>("POST", "/git-accounts/profiles", p),
  gitProfileUpdate: (id: string, p: GitProfileInput) =>
    request<{ profile: GitProfile }>(
      "POST", "/git-accounts/profiles/update", { id, ...p }),
  gitProfileDelete: (id: string) =>
    request<{ deleted: string }>(
      "POST", "/git-accounts/profiles/delete", { id }),
  gitProfilePreview: (id: string, scope: string, repoPath?: string) =>
    request<GitProfilePreview>("POST", "/git-accounts/preview",
      { id, scope, repo_path: repoPath || null }),
  gitProfileApply: (id: string, scope: string, repoPath?: string) =>
    request<{ applied: string; backup_id: string }>(
      "POST", "/git-accounts/apply",
      { id, scope, repo_path: repoPath || null }),
  gitProfileRestore: (backupId: string) =>
    request<{ restored: string }>(
      "POST", "/git-accounts/restore", { backup_id: backupId }),
  engineHfSearch: (q: string, filter: string) =>
    request<{ ok: boolean; results: HfModel[]; error?: string }>(
      "GET", `/engine/hf/search?q=${encodeURIComponent(q)}&filter=${filter}`),
  engineHfResolve: (link: string) =>
    request<{ ok: boolean; result?: HfModel; error?: string }>(
      "POST", "/engine/hf/resolve", { link }),
  engineFamilies: () =>
    request<{ families: string[]; note: string }>("GET", "/engine/families"),
  engineRegisterCustom: (entry: Record<string, unknown>) =>
    request<{ id: string; already: boolean; gated?: boolean }>(
      "POST", "/engine/custom", entry),
  engineDelete: (id: string) =>
    request<{ id: string; file_removed: boolean }>("POST", "/engine/delete", { id }),
  engineFolders: () =>
    request<{ folders: string[]; models_dir: string }>("GET", "/engine/folders"),
  engineAddFolder: (folder: string) =>
    request<{ folder: string; imported: string[] }>(
      "POST", "/engine/folders", { folder }),
  githubUpdates: (channel: "latest" | "beta") =>
    request<{
      state: "up_to_date" | "update_available" | "no_releases" | "error";
      current: string;
      channel: string;
      latest_version: string | null;
      release_url: string | null;
      download_url: string | null;
      prerelease: boolean;
      update_available: boolean;
      note: string;
      error?: string;
    }>("GET", `/updates/github?channel=${channel}`),
  aboutInfo: () =>
    request<{
      app_version: string;
      data_dir: string;
      engine_backend: string;
      engine_loaded: string | null;
    }>("GET", "/about/info"),
  openDataDir: () =>
    request<{ ok: boolean; data_dir: string }>("POST", "/about/open-data-dir"),
  updatesLatest: (notify = false) =>
    request<{
      version?: string | null;
      download_url?: string | null;
      verified?: boolean;
      current?: string;
      update_available?: boolean;
      note?: string;
      error?: string;
      manifest?: { version?: string; download_url?: string };
    }>("GET", `/vps/updates${notify ? "?notify=1" : ""}`),

  // -- Ollama (local models) ---------------------------------------
  ollamaStatus: () => request<OllamaStatus>("GET", "/ollama/status"),
  ollamaModels: () =>
    request<{
      running: boolean;
      url: string;
      version: string | null;
      models: OllamaModel[];
      resolved_default: string | null;
      error?: string;
    }>("GET", "/ollama/models"),
  ollamaHardware: () => request<HardwareInfo>("GET", "/ollama/hardware"),
  machine: (refresh = false) =>
    request<MachineInfo>("GET", `/machine${refresh ? "?refresh=1" : ""}`),
  machineProviders: () =>
    request<Record<string, LocalProviderStatus>>("GET", "/machine/providers"),
  engineStatus: () => request<EngineStatus>("GET", "/engine/status"),
  engineCatalog: () =>
    request<{ models: EngineModel[] }>("GET", "/engine/catalog"),
  engineDownload: (id: string) =>
    request<{ status: string }>("POST", "/engine/download", { id }),
  engineLoad: (id: string) =>
    request<Record<string, unknown>>("POST", "/engine/load", { id }),
  engineUnload: () => request<{ unloaded: string | null }>("POST", "/engine/unload"),
  engineSaveSettings: (id: string, settings: EngineModelSettings) =>
    request<EngineSettingsResult>("POST", "/engine/settings", { id, settings }),
  engineResetSettings: (id: string) =>
    request<EngineSettingsResult>("POST", "/engine/settings/reset", { id }),
  ollamaDelete: (name: string) =>
    request<{ ok: boolean; deleted: string }>(
      "DELETE",
      `/ollama/models/${encodeURIComponent(name)}`,
    ),
  ollamaPull: (
    name: string,
    onEvent: (event: Record<string, unknown>) => void,
    signal?: AbortSignal,
  ) =>
    requestStream<Record<string, unknown>>(
      "/ollama/pull",
      { name },
      onEvent,
      signal,
    ),
  ollamaChat: (
    body: { session_id?: string; model: string; message: string; permission_mode?: string },
    onEvent: (event: ChatStreamEvent) => void,
    signal?: AbortSignal,
  ) => requestStream<ChatStreamEvent>("/ollama/chat", body, onEvent, signal),

  // -- AirLLM (local models for weak PCs) ---------------------------
  airllmStatus: () => request<AirLLMStatus>("GET", "/airllm/status"),
  airllmModels: () =>
    request<{ installed: boolean; models: AirLLMModel[]; loaded: string | null }>(
      "GET",
      "/airllm/models",
    ),
  airllmRecommendations: () =>
    request<AirLLMRecommendations>("GET", "/airllm/recommendations"),
  airllmInstall: (
    onEvent: (event: AirLLMProgressEvent) => void,
    signal?: AbortSignal,
  ) =>
    requestStream<AirLLMProgressEvent>("/airllm/install", {}, onEvent, signal),
  airllmDownload: (
    repoId: string,
    onEvent: (event: AirLLMProgressEvent) => void,
    signal?: AbortSignal,
  ) =>
    requestStream<AirLLMProgressEvent>(
      "/airllm/download",
      { repo_id: repoId },
      onEvent,
      signal,
    ),
  airllmLoad: (
    name: string,
    onEvent: (event: AirLLMProgressEvent) => void,
    signal?: AbortSignal,
  ) =>
    requestStream<AirLLMProgressEvent>("/airllm/load", { name }, onEvent, signal),
  airllmUnload: () => request<{ ok: boolean }>("POST", "/airllm/unload"),
  airllmStop: () => request<{ ok: boolean }>("POST", "/airllm/stop"),
  airllmDelete: (name: string) =>
    request<{ ok: boolean; deleted: string; freed_bytes: number }>(
      "DELETE",
      `/airllm/models/${encodeURIComponent(name)}`,
    ),
  airllmChat: (
    body: { session_id?: string; model: string; message: string; permission_mode?: string },
    onEvent: (event: ChatStreamEvent) => void,
    signal?: AbortSignal,
  ) => requestStream<ChatStreamEvent>("/airllm/chat", body, onEvent, signal),

  // -- sessions ------------------------------------------------------
  listSessions: () =>
    request<{ sessions: ChatSession[] }>("GET", "/sessions"),
  createSession: (body: {
    title?: string;
    folder?: string;
    model?: string;
    permission_mode?: string;
  }) => request<ChatSession>("POST", "/sessions", body),
  getSession: (id: string) => request<ChatSession>("GET", `/sessions/${id}`),
  updateSession: (id: string, patch: Partial<ChatSession>) =>
    request<ChatSession>("PATCH", `/sessions/${id}`, patch),
  deleteSession: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/sessions/${id}`),
  continueSession: (id: string) =>
    request<{ session: ChatSession; summary: string }>(
      "POST",
      `/sessions/${id}/continue`,
    ),

  // -- local folders --------------------------------------------------
  listDirs: (path?: string) =>
    request<{ path: string; parent: string; home: string; dirs: string[] }>(
      "GET",
      `/fs/dirs${path ? `?path=${encodeURIComponent(path)}` : ""}`,
    ),

  // -- agent runs (tools + artifacts) --------------------------------
  startRun: (body: {
    session_id?: string;
    message: string;
    model?: string;
    permission_mode?: string;
    max_steps?: number;
  }) => request<RunState>("POST", "/runs", body),
  getRun: (id: string) => request<RunState>("GET", `/runs/${id}`),
  approveRun: (id: string, decision: "once" | "always" | "deny") =>
    request<RunState>("POST", `/runs/${id}/approve`, { decision }),
  stopRun: (id: string) => request<RunState>("POST", `/runs/${id}/stop`),
  continueRun: (id: string) =>
    request<RunState>("POST", `/runs/${id}/continue`),

  // -- artifacts ------------------------------------------------------
  listArtifacts: (q?: string, sessionId?: string) =>
    request<{ artifacts: Artifact[] }>(
      "GET",
      `/artifacts${q || sessionId ? `?${[
        q ? `q=${encodeURIComponent(q)}` : "",
        sessionId ? `session_id=${encodeURIComponent(sessionId)}` : "",
      ]
        .filter(Boolean)
        .join("&")}` : ""}`,
    ),
  getArtifact: (id: string) => request<Artifact>("GET", `/artifacts/${id}`),
  renameArtifact: (id: string, title: string) =>
    request<Artifact>("PATCH", `/artifacts/${id}`, { title }),
  deleteArtifact: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/artifacts/${id}`),
  downloadArtifact: async (id: string, filename: string) => {
    const info = await getSidecarInfo();
    const res = await fetch(`${info.url}/artifacts/${id}/download`, {
      headers: info.token
        ? { Authorization: `Bearer ${info.token}` }
        : {},
    });
    if (!res.ok) throw new Error(`Could not download the artifact (HTTP ${res.status}).`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  },

  // -- bots (milestone 5) --------------------------------------------
  // listBots already exists in the routines block below (same endpoint);
  // the shared Bot shape is the interface at the bottom of this file.
  createBot: (body: {
    name: string;
    persona: string;
    instructions: string;
    avatar_shape: string;
    avatar_colour: string;
    avatar_accessory: string;
    description: string;
    check_in: string;
    model: string;
  }) => request<Bot>("POST", "/bots", body),
  updateBot: (
    id: string,
    body: {
      name: string;
      persona: string;
      instructions: string;
      avatar_shape: string;
      avatar_colour: string;
      avatar_accessory: string;
      description: string;
      check_in: string;
      model: string;
    },
  ) => request<Bot>("PATCH", `/bots/${encodeURIComponent(id)}`, body),
  deleteBot: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/bots/${encodeURIComponent(id)}`),
  getBotSession: (id: string) =>
    request<{ session_id: string }>(
      "GET",
      `/bots/${encodeURIComponent(id)}/session`,
    ),
  botTemplates: () =>
    request<{
      templates: {
        id: string;
        name: string;
        category: string;
        description: string;
        instructions: string;
        persona: string;
        avatar: {
          shape?: string;
          colour?: string;
          accessory?: string;
        } | string | null;
        model?: string | null;
      }[];
      source: "vps" | "built-in";
      note: string;
    }>("GET", "/vps/templates"),

  // -- tool call log ---------------------------------------------------
  toolLog: (limit = 100, sessionId?: string) =>
    request<{ log: ToolLogEntry[] }>(
      "GET",
      `/tools/log?limit=${limit}${sessionId ? `&session_id=${encodeURIComponent(sessionId)}` : ""}`,
    ),

  // -- routines ---------------------------------------------------------
  listRoutines: () => request<{ routines: Routine[] }>("GET", "/routines"),
  createRoutine: (body: {
    prompt: string;
    trigger_type: "daily" | "interval" | "webhook";
    time?: string;
    interval_minutes?: number;
    target_type: "bot" | "session";
    target_id: string;
  }) => request<Routine>("POST", "/routines", body),
  updateRoutine: (id: string, patch: Partial<Routine>) =>
    request<Routine>("PATCH", `/routines/${id}`, patch),
  deleteRoutine: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/routines/${id}`),
  runRoutineNow: (id: string) =>
    request<{ ok: boolean }>("POST", `/routines/${id}/run`),
  listRoutineRuns: (limit = 50) =>
    request<{ runs: RoutineRun[] }>("GET", `/routines/runs?limit=${limit}`),
  listBots: () => request<{ bots: Bot[] }>("GET", "/bots"),

  // -- notifications (milestone 7) ------------------------------------
  listNotifications: (limit = 100) =>
    request<{ notifications: NotificationItem[]; unread: number }>(
      "GET",
      `/notifications?limit=${limit}`,
    ),
  markNotificationRead: (id: number) =>
    request<{ ok: boolean; unread: number }>("POST", "/notifications/read", {
      id,
    }),
  markAllNotificationsRead: () =>
    request<{ ok: boolean; unread: number }>("POST", "/notifications/read", {
      all: true,
    }),
  clearNotifications: () =>
    request<{ ok: boolean }>("POST", "/notifications/clear"),

  // -- launch at login ---------------------------------------------------
  getLaunchAtLogin: () =>
    request<LaunchAtLoginStatus>("GET", "/launch-at-login"),
  setLaunchAtLogin: (enabled: boolean) =>
    request<LaunchAtLoginStatus>("POST", "/launch-at-login", { enabled }),

  // -- Video Kit ------------------------------------------------------
  videokitCreate: (body: VideoKitCreate) =>
    request<VideoKitProject | { project: VideoKitProject }>(
      "POST",
      "/videokit/projects",
      body,
    ),
  videokitList: () =>
    request<{ projects: VideoKitProject[] }>("GET", "/videokit/projects"),
  videokitGet: (id: string) =>
    request<VideoKitProject | { project: VideoKitProject }>(
      "GET",
      `/videokit/projects/${encodeURIComponent(id)}`,
    ),
  videokitRun: (id: string) =>
    request<VideoKitProject | { project: VideoKitProject }>(
      "POST",
      `/videokit/projects/${encodeURIComponent(id)}/run`,
      {},
    ),

  // -- YouTube research (official Data API, user's own key) ----------
  youtubeOutliers: (channel: string) =>
    request<YouTubeResult>("POST", "/youtube/outliers", { channel }),
  youtubeTitles: (channel: string) =>
    request<YouTubeResult>("POST", "/youtube/titles", { channel }),
  youtubeCompetitors: (channels: string[]) =>
    request<YouTubeResult>("POST", "/youtube/competitors", { channels }),
  youtubeTrends: (region: string, categoryId: string) =>
    request<YouTubeResult>("POST", "/youtube/trends", {
      region,
      category_id: categoryId,
    }),
  youtubeTranscript: (video: string) =>
    request<YouTubeResult>("POST", "/youtube/transcript", { video }),
};

export interface RunStep {
  n: number;
  tool: string;
  args: Record<string, unknown>;
  summary: string;
  outcome: "ok" | "denied" | "error" | "refused";
  result: string;
  artifact_id: string | null;
  duration_ms: number;
}

export interface RunState {
  run_id: string;
  session_id: string;
  model: string;
  status:
    | "running"
    | "waiting_approval"
    | "done"
    | "stopped"
    | "capped"
    | "error";
  steps: RunStep[];
  current_text: string;
  current_plan: string;
  pending_approval: {
    tool: string;
    args: Record<string, unknown>;
    summary: string;
    scope: string;
  } | null;
  final_reply: string;
  tokens: number;
  error: string;
  step_count: number;
  max_steps: number;
  stopped: boolean;
  capped: boolean;
}

export interface Artifact {
  id: string;
  session_id: string;
  title: string;
  kind: "code" | "document" | "table" | "chart";
  filename: string;
  path: string;
  created_at: number;
  updated_at: number;
  content?: string;
}

export interface ToolLogEntry {
  id: number;
  ts: number;
  session_id: string;
  run_id: string;
  tool: string;
  target: string;
  allowed: number;
  reason: string;
  duration_ms: number;
}

export interface Routine {
  id: string;
  prompt: string;
  trigger_type: "daily" | "interval" | "webhook";
  time: string | null;
  interval_minutes: number | null;
  target_type: "bot" | "session";
  target_id: string;
  paused: boolean;
  webhook_secret: string | null;
  last_run_at: string | null;
  next_run_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RoutineRun {
  id: string;
  routine_id: string;
  bot_id: string | null;
  kind: string;
  started_at: string | number;
  ended_at: string | number | null;
  status: string;
  result: string | null;
  tokens: number;
}

export interface Bot {
  id: string;
  name: string;
  persona: string;
  instructions: string;
  avatar_shape: string;
  avatar_colour: string;
  avatar_accessory: string;
  description: string;
  check_in: string;
  model: string;
  next_check_in_at: number | null;
  created_at: number;
  updated_at: number;
}

export interface NotificationItem {
  id: number;
  kind: string;
  title: string;
  body: string;
  created_at: number;
  read: number;
}

export interface LaunchAtLoginStatus {
  ok?: boolean;
  enabled: boolean;
  detail: string;
  path: string | null;
}

/** A persisted tool step: a message with role "tool" whose content is
 * the step JSON. Returns null when the message is not a step. */
export function parseToolMessage(msg: ChatMessage): RunStep | null {
  if (msg.role !== "tool") return null;
  try {
    const step = JSON.parse(msg.content) as RunStep;
    if (typeof step.tool === "string" && typeof step.summary === "string") {
      return step;
    }
  } catch {
    /* not a step — an old-format tool message */
  }
  return null;
}
