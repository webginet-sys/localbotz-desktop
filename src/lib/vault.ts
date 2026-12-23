/**
 * Client for the Secure Credentials Store (sidecar, localhost only).
 *
 * The store keeps website passwords and API keys encrypted on this
 * computer so the agent can use them with the owner's permission.
 *
 * Contract with the sidecar (all under /vault):
 *   GET  /vault/status            -> { locked, configured, count }
 *   GET  /vault/list              -> { entries: [...] }  (metadata only)
 *   POST /vault/create            { kind, site, provider, username,
 *                                   password, notes, permission,
 *                                   expires_at }
 *   POST /vault/update            same + { id }; a blank password or
 *                                   username means "keep the old one"
 *   POST /vault/delete            { id }
 *   POST /vault/unlock            { passphrase }
 *   POST /vault/lock              {}
 *   POST /vault/reveal            { id } -> { password }
 *                                   (only while unlocked)
 *   POST /vault/generate          { length, symbols } -> { password }
 *   POST /vault/import-csv        { content } -> { imported, skipped }
 *   GET  /vault/export-encrypted  -> { filename, content }
 *   POST /vault/import-encrypted  { content, passphrase? }
 *   GET  /vault/audit             -> { entries: [...] }
 *
 * Safety rules for this client:
 * - The list response is metadata only. If a secret field ever shows
 *   up in it, it is dropped here and never reaches the UI.
 * - A secret is returned only by reveal (and by generate, for a new
 *   password the user asked for). The UI shows it briefly, then
 *   clears it from memory.
 * - Passphrases are sent to the sidecar and never stored here.
 *
 * Responses are normalised defensively (snake_case / camelCase,
 * wrapped / bare arrays) so small backend naming differences do not
 * break the page.
 */
import { request } from "./sidecar";

/** A saved website password, or a saved API key. */
export type VaultKind = "password" | "api_key";

/** What the agent may do with this credential:
 * - allow: the agent may use it without asking
 * - ask:   ask the owner every time (the safe default)
 * - never: the agent must never use it (owner-only) */
export type VaultPermission = "allow" | "ask" | "never";

export const VAULT_PERMISSIONS: {
  value: VaultPermission;
  label: string;
  hint: string;
}[] = [
  { value: "allow", label: "Allow agent", hint: "The agent can use it without asking." },
  { value: "ask", label: "Ask every time", hint: "The agent must ask you first, every time." },
  { value: "never", label: "Never", hint: "The agent must never use it. Only you can." },
];

export function permissionLabel(p: VaultPermission): string {
  return VAULT_PERMISSIONS.find((x) => x.value === p)?.label ?? "Ask every time";
}

/** One saved credential, metadata only — never the secret itself. */
export interface VaultEntry {
  id: string;
  kind: VaultKind;
  /** Website domain or address (password entries). */
  site: string;
  /** Provider name, e.g. "OpenAI" (API key entries). */
  provider: string;
  /** Full username, only if the sidecar sent it; may be "". */
  username: string;
  /** Username safe to show on a card, e.g. "da•••@example.com". */
  usernameMasked: string;
  /** Last 4 characters of an API key, e.g. "a1b2". May be "". */
  last4: string;
  notes: string;
  permission: VaultPermission;
  /** ISO date/datetime the credential stops being usable, or null. */
  expiresAt: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

/** What the Add / Edit form sends. Blank password/username on update
 * means "keep the saved one". */
export interface VaultEntryInput {
  kind: VaultKind;
  site: string;
  provider: string;
  username: string;
  password: string;
  notes: string;
  permission: VaultPermission;
  expiresAt: string | null;
}

export interface VaultStatus {
  /** True when the store is locked and secrets cannot be revealed. */
  locked: boolean;
  /** False on first use, before a passphrase has been set. */
  configured: boolean;
  /** Number of saved credentials, if the sidecar reports it. */
  count: number | null;
  /** Minutes of no use before the store locks itself, if reported. */
  autoLockMinutes: number | null;
}

export interface VaultAuditEntry {
  id: string;
  /** ISO timestamp, or "" if unknown. */
  time: string;
  /** e.g. "created", "revealed", "used by agent", "unlocked". */
  action: string;
  /** Site / provider the action was about, if any. */
  label: string;
  /** Who did it: "you", "agent", a bot name… */
  actor: string;
  detail: string;
  ok: boolean | null;
}

export interface VaultImportResult {
  imported: number | null;
  skipped: number | null;
  message: string;
  errors: string[];
}

export interface VaultExport {
  filename: string;
  /** The encrypted backup file contents, ready to save to disk. */
  content: string;
}

/* ------------------------------------------------------------------ */
/* Display helpers (also used by the settings page)                    */
/* ------------------------------------------------------------------ */

/** "david@example.com" -> "da•••@example.com"; "david" -> "da•••". */
export function maskUsername(username: string): string {
  const u = username.trim();
  if (!u) return "";
  const at = u.indexOf("@");
  const head = at > 0 ? u.slice(0, at) : u;
  const tail = at > 0 ? u.slice(at) : "";
  const shown = head.slice(0, Math.min(2, head.length));
  return `${shown}•••${tail}`;
}

/** "a1b2" -> "•••• a1b2". */
export function maskLast4(last4: string): string {
  return last4 ? `•••• ${last4}` : "••••";
}

/** "https://www.example.com/login" -> "example.com". Plain text is
 * returned trimmed and unchanged. */
export function domainOf(site: string): string {
  const s = site.trim();
  if (!s) return "";
  try {
    const url = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(s) ? s : `https://${s}`);
    return url.hostname.replace(/^www\./i, "") || s;
  } catch {
    return s;
  }
}

/** "expired", "soon" (within 30 days), or null. */
export function expiryState(
  expiresAt: string | null,
  now: number = Date.now(),
): "expired" | "soon" | null {
  if (!expiresAt) return null;
  const t = Date.parse(expiresAt);
  if (Number.isNaN(t)) return null;
  if (t <= now) return "expired";
  if (t - now <= 30 * 24 * 60 * 60 * 1000) return "soon";
  return null;
}

/* ------------------------------------------------------------------ */
/* Defensive normalisation                                             */
/* ------------------------------------------------------------------ */

type Rec = Record<string, unknown>;

function asRec(v: unknown): Rec {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Rec) : {};
}

function pick(r: Rec, ...keys: string[]): unknown {
  for (const k of keys) {
    if (r[k] !== undefined && r[k] !== null && r[k] !== "") return r[k];
  }
  return undefined;
}

function str(v: unknown): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return "";
}

function num(v: unknown): number | null {
  const n = typeof v === "number" ? v : Number(str(v));
  return Number.isFinite(n) && str(v) !== "" ? n : null;
}

function bool(v: unknown): boolean | null {
  if (typeof v === "boolean") return v;
  if (v === "true" || v === 1) return true;
  if (v === "false" || v === 0) return false;
  return null;
}

function asArray(v: unknown, ...keys: string[]): unknown[] {
  if (Array.isArray(v)) return v;
  const r = asRec(v);
  for (const k of keys) {
    if (Array.isArray(r[k])) return r[k] as unknown[];
  }
  return [];
}

function normKind(v: unknown, fallback: VaultKind): VaultKind {
  const s = str(v).toLowerCase().replace(/[-\s]/g, "_");
  if (["api_key", "apikey", "key", "api", "token"].includes(s)) return "api_key";
  if (["password", "login", "site", "website", "credential"].includes(s)) {
    return "password";
  }
  return fallback;
}

function normPermission(v: unknown): VaultPermission {
  const s = str(v).toLowerCase().replace(/[-\s]/g, "_");
  if (["allow", "always", "allow_agent", "agent", "auto"].includes(s)) return "allow";
  if (["never", "deny", "denied", "blocked", "none", "owner_only"].includes(s)) {
    return "never";
  }
  return "ask"; // ask / ask_every_time / prompt / anything unknown
}

function normEntry(raw: unknown, fallbackKind: VaultKind): VaultEntry | null {
  const r = asRec(raw);
  const id = str(pick(r, "id", "entry_id", "uuid"));
  if (!id) return null;
  const provider = str(pick(r, "provider", "service"));
  const site = str(pick(r, "site", "domain", "url", "host", "website"));
  const kind = normKind(
    pick(r, "kind", "type", "category"),
    provider && !site ? "api_key" : fallbackKind,
  );
  const username = str(pick(r, "username", "user", "login", "email", "account"));
  const usernameMasked =
    str(pick(r, "username_masked", "masked_username", "usernameMasked")) ||
    maskUsername(username);
  // Last 4 only. A full secret in a list response is dropped on
  // purpose: note that password / secret / api_key are never read.
  let last4 = str(pick(r, "last4", "last_4", "key_last4", "lastFour")).slice(-4);
  if (!last4) {
    const masked = str(pick(r, "masked_key", "key_masked", "masked"));
    const tail = masked.replace(/[•*·.\s]/g, "").slice(-4);
    if (tail && tail.length === 4) last4 = tail;
  }
  const expires = str(
    pick(r, "expires_at", "expiresAt", "expiry", "expiry_date", "expires"),
  );
  return {
    id,
    kind,
    site,
    provider: provider || (kind === "api_key" ? site : ""),
    username,
    usernameMasked,
    last4,
    notes: str(pick(r, "notes", "note", "description")),
    permission: normPermission(pick(r, "permission", "agent_permission", "access")),
    expiresAt: expires || null,
    createdAt: str(pick(r, "created_at", "createdAt")) || null,
    updatedAt: str(pick(r, "updated_at", "updatedAt")) || null,
  };
}

function normStatus(raw: unknown): VaultStatus {
  const r = asRec(raw);
  const inner = asRec(pick(r, "status", "vault"));
  const s = Object.keys(inner).length ? { ...r, ...inner } : r;
  const unlocked = bool(pick(s, "unlocked", "is_unlocked"));
  const lockedFlag = bool(pick(s, "locked", "is_locked"));
  const setupRequired = bool(pick(s, "setup_required", "setupRequired"));
  const configuredFlag = bool(
    pick(s, "configured", "has_passphrase", "hasPassphrase", "initialized"),
  );
  return {
    locked: lockedFlag ?? (unlocked !== null ? !unlocked : true),
    configured: configuredFlag ?? (setupRequired !== null ? !setupRequired : true),
    count: num(pick(s, "count", "total", "entries_count", "entry_count")),
    autoLockMinutes: num(
      pick(s, "auto_lock_minutes", "autoLockMinutes", "autolock_minutes"),
    ),
  };
}

function normAudit(raw: unknown): VaultAuditEntry[] {
  return asArray(raw, "entries", "audit", "log", "items", "events").map(
    (item, i) => {
      const r = asRec(item);
      return {
        id: str(pick(r, "id", "entry_id")) || `audit-${i}`,
        time: str(pick(r, "time", "ts", "timestamp", "created_at", "createdAt", "at")),
        action: str(pick(r, "action", "event", "type")) || "activity",
        label: str(pick(r, "label", "site", "provider", "domain", "name")),
        actor: str(pick(r, "actor", "by", "who", "source")),
        detail: str(pick(r, "detail", "message", "note", "reason")),
        ok: bool(pick(r, "ok", "success", "allowed")),
      };
    },
  );
}

function normImport(raw: unknown): VaultImportResult {
  const r = asRec(raw);
  const errors = asArray(r, "errors", "warnings").map((e) =>
    typeof e === "string" ? e : str(pick(asRec(e), "message", "error", "detail")),
  ).filter(Boolean);
  return {
    imported: num(pick(r, "imported", "added", "created", "count")),
    skipped: num(pick(r, "skipped", "ignored", "duplicates")),
    message: str(pick(r, "message", "detail")),
    errors,
  };
}

function entryPayload(input: VaultEntryInput): Rec {
  return {
    kind: input.kind,
    site: input.site.trim(),
    provider: input.provider.trim(),
    username: input.username.trim(),
    password: input.password,
    notes: input.notes.trim(),
    permission: input.permission,
    expires_at: input.expiresAt || null,
  };
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

export const vault = {
  status: async (): Promise<VaultStatus> =>
    normStatus(await request<unknown>("GET", "/vault/status")),

  /** Metadata only — secrets are never part of this response. */
  list: async (): Promise<VaultEntry[]> => {
    const raw = await request<unknown>("GET", "/vault/list");
    const r = asRec(raw);
    const split =
      Array.isArray(r.passwords) || Array.isArray(r.api_keys) || Array.isArray(r.apiKeys);
    const rows: { row: unknown; kind: VaultKind }[] = split
      ? [
          ...asArray(r, "passwords").map((row) => ({ row, kind: "password" as const })),
          ...asArray(r, "api_keys", "apiKeys").map((row) => ({
            row,
            kind: "api_key" as const,
          })),
        ]
      : asArray(raw, "entries", "items", "credentials", "list").map((row) => ({
          row,
          kind: "password" as const,
        }));
    return rows
      .map(({ row, kind }) => normEntry(row, kind))
      .filter((e): e is VaultEntry => e !== null);
  },

  create: (input: VaultEntryInput) =>
    request<unknown>("POST", "/vault/create", entryPayload(input)),

  /** Blank password / username keeps the saved value. */
  update: (id: string, input: VaultEntryInput) =>
    request<unknown>("POST", "/vault/update", { id, ...entryPayload(input) }),

  delete: (id: string) => request<unknown>("POST", "/vault/delete", { id }),

  /** Unlock with the owner's passphrase. On first use this also sets
   * the passphrase (the sidecar decides from its own state). */
  unlock: async (passphrase: string): Promise<VaultStatus> =>
    normStatus(await request<unknown>("POST", "/vault/unlock", { passphrase })),

  lock: async (): Promise<VaultStatus> =>
    normStatus(await request<unknown>("POST", "/vault/lock", {})),

  /** The one call that returns a saved secret. The sidecar must
   * refuse it while the store is locked. */
  reveal: async (id: string): Promise<string> => {
    const raw = await request<unknown>("POST", "/vault/reveal", { id });
    if (typeof raw === "string") return raw;
    const r = asRec(raw);
    const secret = str(pick(r, "password", "secret", "value", "key", "api_key"));
    if (!secret) throw new Error("The store did not return the secret.");
    return secret;
  },

  /** Ask the sidecar for a new strong password. */
  generate: async (length = 20, symbols = true): Promise<string> => {
    const raw = await request<unknown>("POST", "/vault/generate", { length, symbols });
    if (typeof raw === "string") return raw;
    const r = asRec(raw);
    const secret = str(pick(r, "password", "secret", "value", "generated"));
    if (!secret) throw new Error("The store did not return a password.");
    return secret;
  },

  /** Import passwords from CSV text (e.g. exported from a browser).
   * The CSV itself is NOT encrypted — the UI warns about this. */
  importCsv: async (content: string): Promise<VaultImportResult> =>
    normImport(await request<unknown>("POST", "/vault/import-csv", { content })),

  /** Download-ready encrypted backup. */
  exportEncrypted: async (): Promise<VaultExport> => {
    const raw = await request<unknown>("GET", "/vault/export-encrypted");
    if (typeof raw === "string") {
      return { filename: "localbotz-credentials-backup.json", content: raw };
    }
    const r = asRec(raw);
    const body = pick(r, "content", "data", "backup", "envelope");
    return {
      filename:
        str(pick(r, "filename", "file_name", "name")) ||
        "localbotz-credentials-backup.json",
      content:
        typeof body === "string" ? body : JSON.stringify(body ?? raw, null, 2),
    };
  },

  /** Restore an encrypted backup made by exportEncrypted. The
   * passphrase is only sent when the user typed one (a backup made
   * under a different passphrase needs it). */
  importEncrypted: async (
    content: string,
    passphrase?: string,
  ): Promise<VaultImportResult> =>
    normImport(
      await request<unknown>("POST", "/vault/import-encrypted", {
        content,
        ...(passphrase ? { passphrase } : {}),
      }),
    ),

  audit: async (): Promise<VaultAuditEntry[]> =>
    normAudit(await request<unknown>("GET", "/vault/audit")),
};
