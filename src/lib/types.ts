export type Plan = "free" | "pro" | "team";

export interface LicenseLimits {
  devices: number | null;
  bots: number | null;
  routines: number | null;
}

export interface LicenseClaims {
  sub: string;
  license_id: string;
  plan: Plan;
  features: string[];
  limits: LicenseLimits;
  device: string;
  iat: number;
  exp: number;
  offline_until: number;
}

export interface LicenseState {
  /** No token stored at all. */
  status: "unactivated" | "active" | "read-only" | "revoked";
  claims: LicenseClaims | null;
  /** Raw token, only kept in memory while the app runs. */
  token: string | null;
  /** Human reason for the current status. */
  reason: string;
  /** Where the token is stored. */
  keychain: "os" | "file" | null;
  /** Last successful heartbeat, epoch seconds. */
  lastHeartbeat: number | null;
}

export interface DeviceInfo {
  install_id: string;
  device_hash: string;
  os: string;
  app_version: string;
}

export interface StarterCard {
  id: string;
  title: string;
  prompt: string;
}

export interface UsageSummary {
  runs_this_month: number;
  tokens_this_month: number;
  by_model: { model: string; runs: number; tokens: number }[];
  daily: { date: string; runs: number; tokens: number }[];
  daily_by_model: { date: string; model: string; runs: number; tokens: number }[];
}

/** Home dashboard aggregates (GET /dashboard/stats). Every number comes
 * from the local SQLite database; empty ranges report zeros. */
export interface DashboardStats {
  range_days: number;
  start_date: string;
  end_date: string;
  totals: {
    sessions: number;
    messages: number;
    tokens: number;
    tool_calls: number;
    tool_calls_allowed: number;
    tool_calls_denied: number;
    artifacts: number;
    runs: number;
  };
  daily: { date: string; messages: number; tokens: number; tool_calls: number }[];
  by_model: { model: string; messages: number; tokens: number }[];
  recent: {
    sessions: { id: string; title: string; updated_at: number; messages: number }[];
    artifacts: { id: string; title: string; kind: string; created_at: number }[];
    tool_calls: { tool: string; target: string; allowed: boolean; ts: number }[];
  };
}

export type SettingsMap = Record<string, unknown>;

export interface LicenseStatusResponse {
  license_id: string;
  plan: Plan;
  features: string[];
  limits: LicenseLimits;
  devices_used: number;
  max_devices: number;
  expires_at: string;
  expired: boolean;
  revoked: boolean;
  valid: boolean;
  server_time: number;
}
