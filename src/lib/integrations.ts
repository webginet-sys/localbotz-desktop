/**
 * Client for LocalBotz Integrations (sidecar routes under
 * /integrations). Webginet Team original.
 *
 * Contract:
 *   GET  /integrations/catalog
 *   GET  /integrations/connections
 *   POST /integrations/connections              create
 *   POST /integrations/connections/update       { id, name, config, secrets, enabled }
 *   POST /integrations/connections/delete       { id }
 *   POST /integrations/connections/test         { id }
 *   POST /integrations/connections/sync         { id }
 *   GET  /integrations/sync-log[?connection_id=]
 *   GET  /integrations/webhooks-out
 *   POST /integrations/webhooks-out             create
 *   POST /integrations/webhooks-out/update      { id, name, url, events, enabled, secret? }
 *   POST /integrations/webhooks-out/delete      { id }
 *   POST /integrations/webhooks-out/test        { id }   (test ping)
 *   GET  /integrations/webhooks-in
 *   POST /integrations/webhooks-in              create (secret returned ONCE)
 *   POST /integrations/webhooks-in/update       { id, name, enabled, mapping }
 *   POST /integrations/webhooks-in/delete       { id }
 *   POST /integrations/custom-rest/test         { method, url, headers, query, body, auth }
 *
 * Secret rules (enforced here, not just in the page):
 *  - Secret values are WRITE-ONLY. They are sent on create/update and
 *    never kept in a normalised object: if a response accidentally
 *    contains a secret value, it is dropped and only its presence
 *    ("a key is saved") survives. The one exception is a newly
 *    created incoming webhook, whose secret the sidecar returns once
 *    so the user can copy it into the sending app.
 *  - On update, blank secret fields are omitted, so "leave blank to
 *    keep the saved key" can never wipe a stored secret.
 *
 * Responses are normalised (bare array or { connections: [...] },
 * provider/integration_id, status/health, …) so the page can rely on
 * one shape, the same approach as lib/reminders.ts.
 */
import { request } from "./sidecar";

// -- types -------------------------------------------------------------

export const CATEGORIES = ["CRM", "Tools", "Messaging", "Webhooks"] as const;

export type FieldType =
  | "text" | "url" | "email" | "number" | "textarea"
  | "select" | "boolean" | "password" | "secret" | string;

export interface CatalogField {
  key: string;
  label: string;
  type: FieldType;
  /** Write-only: sent to the sidecar, never shown back. */
  secret: boolean;
  required: boolean;
  placeholder: string;
  help: string;
  options: { value: string; label: string }[];
  defaultValue: string;
}

export interface CatalogItem {
  id: string;
  name: string;
  category: string;
  description: string;
  docsUrl: string;
  authType: string;
  fields: CatalogField[];
  /** Event ids this integration can send/receive, when known. */
  events: string[];
  connectedCount: number | null;
}

export type Health = "ok" | "error" | "disabled" | "unknown";

export interface Connection {
  id: string;
  providerId: string;
  name: string;
  category: string;
  status: string;
  health: Health;
  enabled: boolean;
  /** Non-secret settings only — secret-looking keys are stripped. */
  config: Record<string, string>;
  /** Names of secret fields that have a saved value (never values). */
  secretsPresent: string[];
  lastSyncAt: string | number | null;
  lastTestAt: string | number | null;
  lastError: string;
  createdAt: string | number | null;
  updatedAt: string | number | null;
}

export interface ConnectionInput {
  providerId: string;
  name: string;
  config: Record<string, string>;
  /** Only fields the user actually typed; blanks are omitted. */
  secrets: Record<string, string>;
  enabled: boolean;
}

export interface SyncLogEntry {
  id: string;
  connectionId: string;
  connectionName: string;
  action: string;
  status: string;
  ok: boolean | null;
  message: string;
  count: number | null;
  at: string | number | null;
}

export interface TestResult {
  ok: boolean;
  message: string;
  statusCode: number | null;
  durationMs: number | null;
  /** Short, safe preview (truncated); never a secret we sent. */
  preview: string;
}

export interface Delivery {
  id: string;
  event: string;
  status: string;
  ok: boolean | null;
  statusCode: number | null;
  message: string;
  at: string | number | null;
}

export interface WebhookOut {
  id: string;
  name: string;
  url: string;
  events: string[];
  enabled: boolean;
  secretPresent: boolean;
  lastStatus: string;
  lastDeliveryAt: string | number | null;
  lastError: string;
  deliveries: Delivery[];
}

export interface WebhookOutInput {
  name: string;
  url: string;
  events: string[];
  enabled: boolean;
  /** Optional signing secret; omitted when blank (keep saved one). */
  secret?: string;
}

export interface WebhookMapping {
  /** What LocalBotz does when a call arrives, e.g. "create_task". */
  target: string;
  /** Incoming field name -> LocalBotz field name. */
  fields: Record<string, string>;
}

export interface WebhookIn {
  id: string;
  name: string;
  enabled: boolean;
  /** URL/path other apps call. "" when the sidecar does not say. */
  url: string;
  mapping: WebhookMapping;
  lastReceivedAt: string | number | null;
  lastStatus: string;
  lastError: string;
  receivedCount: number | null;
}

export interface WebhookInInput {
  name: string;
  enabled: boolean;
  mapping: WebhookMapping;
}

/** Create result: the secret exists here and nowhere else. Show it
 * once, let the user copy it, then throw it away. */
export interface WebhookInCreated {
  webhook: WebhookIn;
  secret: string;
}

export type CustomRestAuthType = "none" | "bearer" | "basic" | "api_key";

export interface CustomRestInput {
  name: string;
  method: string;
  url: string;
  headers: Record<string, string>;
  query: Record<string, string>;
  /** Raw body text as typed (JSON or plain). */
  bodyText: string;
  authType: CustomRestAuthType;
  /** Write-only, used for this test only; not saved by the test call. */
  authToken: string;
  authUsername: string;
  authPassword: string;
  authHeaderName: string;
}

export interface CustomRestResult extends TestResult {
  headers: Record<string, string>;
  bodyPreview: string;
}

/** Events LocalBotz can send out. The sidecar may add more via the
 * catalog / webhook responses; the page merges both lists. */
export const DEFAULT_EVENTS: { id: string; label: string }[] = [
  { id: "task.created", label: "Task created" },
  { id: "task.updated", label: "Task updated" },
  { id: "task.completed", label: "Task completed" },
  { id: "quotation.created", label: "Quotation created" },
  { id: "quotation.accepted", label: "Quotation accepted" },
  { id: "invoice.created", label: "Invoice created" },
  { id: "invoice.paid", label: "Invoice paid" },
  { id: "meeting.created", label: "Meeting created" },
  { id: "reminder.due", label: "Reminder due" },
  { id: "lead.created", label: "Lead created" },
  { id: "routine.finished", label: "Routine finished" },
  { id: "bot.message", label: "Bot message" },
  { id: "ping", label: "Test ping" },
];

export function eventLabel(id: string): string {
  const known = DEFAULT_EVENTS.find((e) => e.id === id);
  if (known) return known.label;
  const words = id.replace(/[._-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : id;
}

/** Targets an incoming webhook can map to. Extra targets returned by
 * the sidecar are still shown (humanised) by the page. */
export const MAPPING_TARGETS: { id: string; label: string; hint: string }[] = [
  { id: "create_task", label: "Create a task", hint: "Map fields like title, due date, client." },
  { id: "create_lead", label: "Create a lead / client", hint: "Map fields like name, phone, email." },
  { id: "create_note", label: "Save a note", hint: "Map a title and the note text." },
  { id: "create_reminder", label: "Create a reminder", hint: "Map a title and a date/time." },
  { id: "run_routine", label: "Run a routine / bot", hint: "Map the message or prompt text." },
  { id: "notify", label: "Just notify me", hint: "Show a notification in LocalBotz." },
];

// -- normalisation helpers (mirrors lib/reminders.ts) ------------------

type Raw = Record<string, unknown>;

function asRaw(v: unknown): Raw {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Raw) : {};
}
function str(v: unknown, fallback = ""): string {
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return fallback;
}
function num(v: unknown): number | null {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v)))
    return Number(v);
  return null;
}
function bool(v: unknown, fallback = false): boolean {
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return v !== 0;
  if (typeof v === "string")
    return ["true", "yes", "1", "on", "enabled", "active"].includes(
      v.toLowerCase(),
    );
  return fallback;
}
function pick(r: Raw, ...keys: string[]): unknown {
  for (const k of keys)
    if (r[k] !== undefined && r[k] !== null && r[k] !== "") return r[k];
  return undefined;
}
function listOf(data: unknown, ...keys: string[]): Raw[] {
  if (Array.isArray(data)) return data.map(asRaw);
  const r = asRaw(data);
  for (const k of [...keys, "items", "results", "data"]) {
    if (Array.isArray(r[k])) return (r[k] as unknown[]).map(asRaw);
  }
  return [];
}
function oneOf(data: unknown, ...keys: string[]): Raw {
  const r = asRaw(data);
  for (const k of keys)
    if (r[k] && typeof r[k] === "object" && !Array.isArray(r[k]))
      return asRaw(r[k]);
  return r;
}
function strList(v: unknown): string[] {
  if (Array.isArray(v))
    return v
      .map((x) =>
        typeof x === "string" ? x : str(pick(asRaw(x), "id", "name", "value")),
      )
      .filter(Boolean);
  if (typeof v === "string")
    return v.split(",").map((s) => s.trim()).filter(Boolean);
  return [];
}
function when(r: Raw, ...keys: string[]): string | number | null {
  const v = pick(r, ...keys);
  return typeof v === "string" || typeof v === "number" ? v : null;
}

/** True for keys whose VALUE must never be displayed. `auth_type`,
 * `api_key_header` etc. describe a secret, they are not one. */
export function looksSecretKey(key: string): boolean {
  const k = key.toLowerCase();
  if (/(^|_)(type|name|header|label|present|saved)$/.test(k)) return false;
  return /(secret|token|password|passwd|api[_-]?key|private[_-]?key|credential|authorization)/.test(k);
}

function cleanConfig(v: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, val] of Object.entries(asRaw(v))) {
    if (looksSecretKey(k)) continue; // never carry a secret value
    if (val === null || val === undefined || typeof val === "object") continue;
    out[k] = str(val);
  }
  return out;
}

/** Which secret fields have a saved value — names only, never values. */
function secretsPresentOf(r: Raw): string[] {
  const named = strList(
    pick(r, "secrets_present", "secret_fields_present", "saved_secrets"),
  );
  if (named.length) return named;
  const secrets = asRaw(pick(r, "secrets", "secret_fields"));
  const keys = Object.keys(secrets).filter(
    (k) => secrets[k] !== null && secrets[k] !== undefined && secrets[k] !== "",
  );
  if (keys.length) return keys;
  if (bool(pick(r, "has_secret", "secret_present", "has_api_key")))
    return ["secret"];
  return [];
}

function categoryOf(v: unknown): string {
  const c = str(v).trim();
  const lower = c.toLowerCase();
  if (lower === "crm") return "CRM";
  if (lower === "tool" || lower === "tools") return "Tools";
  if (lower.startsWith("messag") || lower === "chat") return "Messaging";
  if (lower.startsWith("webhook")) return "Webhooks";
  if (!c) return "Tools";
  return c[0].toUpperCase() + c.slice(1);
}

function toField(raw: Raw, forceSecret = false): CatalogField {
  const key = str(pick(raw, "key", "name", "id", "field"));
  const type = str(pick(raw, "type", "input_type", "kind"), "text").toLowerCase();
  const secret =
    forceSecret ||
    bool(pick(raw, "secret", "is_secret", "write_only")) ||
    type === "password" ||
    type === "secret" ||
    looksSecretKey(key);
  const optionsRaw = pick(raw, "options", "choices", "values");
  const options = Array.isArray(optionsRaw)
    ? optionsRaw.map((o) =>
        typeof o === "string"
          ? { value: o, label: o }
          : {
              value: str(pick(asRaw(o), "value", "id", "name")),
              label: str(pick(asRaw(o), "label", "name", "value")),
            },
      ).filter((o) => o.value !== "")
    : [];
  return {
    key,
    label: str(pick(raw, "label", "title", "name"), key),
    type: secret && type === "text" ? "password" : type,
    secret,
    required: bool(pick(raw, "required", "is_required")),
    placeholder: str(pick(raw, "placeholder", "example")),
    help: str(pick(raw, "help", "hint", "description", "note")),
    options,
    // A default for a secret field would be a leaked value: drop it.
    defaultValue: secret ? "" : str(pick(raw, "default", "default_value")),
  };
}

export function toCatalogItem(r: Raw): CatalogItem {
  const fields: CatalogField[] = [];
  const seen = new Set<string>();
  const add = (list: unknown, forceSecret: boolean) => {
    if (!Array.isArray(list)) return;
    for (const f of list) {
      const field = toField(asRaw(f), forceSecret);
      if (!field.key || seen.has(field.key)) continue;
      seen.add(field.key);
      fields.push(field);
    }
  };
  add(pick(r, "fields", "config_fields", "inputs", "settings"), false);
  add(pick(r, "secret_fields", "secrets"), true);
  return {
    id: str(pick(r, "id", "provider_id", "provider", "key", "slug", "type")),
    name: str(pick(r, "name", "title", "label"), "Integration"),
    category: categoryOf(pick(r, "category", "group", "kind")),
    description: str(pick(r, "description", "summary", "about")),
    docsUrl: str(pick(r, "docs_url", "documentation_url", "help_url", "url")),
    authType: str(pick(r, "auth_type", "auth", "authentication")),
    fields,
    events: strList(pick(r, "events", "available_events", "supported_events")),
    connectedCount: num(pick(r, "connected_count", "connection_count", "connections")),
  };
}

function healthOf(status: string, enabled: boolean, lastError: string): Health {
  const s = status.toLowerCase();
  if (!enabled || ["disabled", "paused", "off", "disconnected"].includes(s))
    return "disabled";
  if (["error", "failed", "failing", "unhealthy", "broken"].includes(s) || lastError)
    return "error";
  if (["ok", "healthy", "connected", "active", "ready", "success"].includes(s))
    return "ok";
  return "unknown";
}

export function toConnection(r: Raw): Connection {
  const enabled = bool(pick(r, "enabled", "active"), true);
  const lastError = str(pick(r, "last_error", "error", "error_message"));
  const status = str(pick(r, "status", "health", "state"));
  return {
    id: str(pick(r, "id", "connection_id")),
    providerId: str(
      pick(r, "provider_id", "integration_id", "provider", "catalog_id", "type"),
    ),
    name: str(pick(r, "name", "label", "title"), "Connection"),
    category: categoryOf(pick(r, "category", "group")),
    status,
    health: healthOf(status, enabled, lastError),
    enabled,
    config: cleanConfig(pick(r, "config", "settings", "options")),
    secretsPresent: secretsPresentOf(r),
    lastSyncAt: when(r, "last_sync_at", "last_synced_at", "synced_at"),
    lastTestAt: when(r, "last_test_at", "last_tested_at", "tested_at"),
    lastError,
    createdAt: when(r, "created_at"),
    updatedAt: when(r, "updated_at"),
  };
}

function okOf(r: Raw, statusCode: number | null): boolean | null {
  const v = pick(r, "ok", "success", "succeeded");
  if (v !== undefined) return bool(v);
  const s = str(pick(r, "status", "state", "result")).toLowerCase();
  if (["ok", "success", "succeeded", "delivered", "healthy", "connected"].includes(s))
    return true;
  if (["error", "failed", "failure", "unhealthy"].includes(s)) return false;
  if (statusCode !== null) return statusCode >= 200 && statusCode < 300;
  return null;
}

export function toSyncLogEntry(r: Raw): SyncLogEntry {
  const statusCode = num(pick(r, "status_code", "http_status"));
  return {
    id: str(pick(r, "id")),
    connectionId: str(pick(r, "connection_id", "connectionId")),
    connectionName: str(
      pick(r, "connection_name", "provider_name", "provider", "name"),
    ),
    action: str(pick(r, "action", "event", "kind", "type"), "sync"),
    status: str(pick(r, "status", "state", "result")),
    ok: okOf(r, statusCode),
    message: str(pick(r, "message", "detail", "error", "summary", "note")),
    count: num(pick(r, "count", "items", "records", "synced", "imported")),
    at: when(r, "at", "created_at", "started_at", "finished_at", "time", "ts"),
  };
}

function previewOf(v: unknown, max = 600): string {
  if (v === undefined || v === null || v === "") return "";
  const text = typeof v === "string" ? v : JSON.stringify(v, null, 2);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function toTestResult(data: unknown, fallbackOk: string): TestResult {
  const r = oneOf(data, "result", "test", "delivery");
  const statusCode = num(
    pick(r, "status_code", "http_status", "response_status") ??
      (typeof r.status === "number" ? r.status : undefined),
  );
  const ok = okOf(r, statusCode) ?? true;
  const message =
    str(pick(r, "message", "detail", "error", "summary", "note")) ||
    (ok ? fallbackOk : "It did not work. Check the settings and try again.");
  return {
    ok,
    message,
    statusCode,
    durationMs: num(pick(r, "duration_ms", "elapsed_ms", "took_ms")),
    preview: previewOf(pick(r, "preview", "response_preview", "body_preview")),
  };
}

function toDelivery(r: Raw): Delivery {
  const statusCode = num(
    pick(r, "status_code", "http_status") ??
      (typeof r.status === "number" ? r.status : undefined),
  );
  return {
    id: str(pick(r, "id")),
    event: str(pick(r, "event", "event_type", "type"), "ping"),
    status: str(pick(r, "status", "state", "result")),
    ok: okOf(r, statusCode),
    statusCode,
    message: str(pick(r, "message", "detail", "error", "response_preview")),
    at: when(r, "at", "created_at", "sent_at", "delivered_at", "time", "ts"),
  };
}

export function toWebhookOut(r: Raw): WebhookOut {
  const deliveriesRaw = pick(r, "deliveries", "delivery_log", "log", "history");
  return {
    id: str(pick(r, "id", "webhook_id")),
    name: str(pick(r, "name", "label", "title"), "Webhook"),
    url: str(pick(r, "url", "target_url", "endpoint", "destination")),
    events: strList(pick(r, "events", "event_types", "subscriptions")),
    enabled: bool(pick(r, "enabled", "active"), true),
    secretPresent: secretsPresentOf(r).length > 0,
    lastStatus: str(pick(r, "last_status", "status", "state")),
    lastDeliveryAt: when(r, "last_delivery_at", "last_sent_at", "last_at"),
    lastError: str(pick(r, "last_error", "error")),
    deliveries: Array.isArray(deliveriesRaw)
      ? deliveriesRaw.map((d) => toDelivery(asRaw(d)))
      : [],
  };
}

function toMapping(r: Raw): WebhookMapping {
  const m = asRaw(pick(r, "mapping", "field_mapping"));
  const fieldsRaw = asRaw(
    pick(m, "fields", "field_map", "map") ?? pick(r, "field_map", "fields"),
  );
  const fields: Record<string, string> = {};
  for (const [k, v] of Object.entries(fieldsRaw)) {
    if (typeof v === "string" && k && v) fields[k] = v;
  }
  return {
    target: str(
      pick(m, "target", "action", "creates", "destination") ??
        pick(r, "target", "action"),
      "create_task",
    ),
    fields,
  };
}

/** NOTE: any secret in a list/update response is dropped here. Only
 * the create call returns one, via WebhookInCreated. */
export function toWebhookIn(r: Raw): WebhookIn {
  return {
    id: str(pick(r, "id", "webhook_id")),
    name: str(pick(r, "name", "label", "title"), "Incoming webhook"),
    enabled: bool(pick(r, "enabled", "active"), true),
    url: str(pick(r, "url", "endpoint", "path", "webhook_url", "receive_url")),
    mapping: toMapping(r),
    lastReceivedAt: when(r, "last_received_at", "last_at", "last_call_at"),
    lastStatus: str(pick(r, "last_status", "status", "state")),
    lastError: str(pick(r, "last_error", "error")),
    receivedCount: num(pick(r, "received_count", "calls", "count")),
  };
}

// -- request bodies ------------------------------------------------------
// Provider id is sent under its common names (the same belt-and-braces
// approach lib/office.ts uses); config and secrets stay separate so
// the sidecar can store secrets in its secret store, never in config.

function connectionBody(input: ConnectionInput): Record<string, unknown> {
  const secrets: Record<string, string> = {};
  for (const [k, v] of Object.entries(input.secrets))
    if (v.trim() !== "") secrets[k] = v; // blank = keep the saved one
  return {
    provider_id: input.providerId,
    integration_id: input.providerId,
    provider: input.providerId,
    name: input.name.trim(),
    config: input.config,
    secrets,
    enabled: input.enabled,
  };
}

function webhookOutBody(input: WebhookOutInput): Record<string, unknown> {
  return {
    name: input.name.trim(),
    url: input.url.trim(),
    events: input.events,
    enabled: input.enabled,
    ...(input.secret?.trim() ? { secret: input.secret } : {}),
  };
}

function webhookInBody(input: WebhookInInput): Record<string, unknown> {
  return {
    name: input.name.trim(),
    enabled: input.enabled,
    target: input.mapping.target,
    mapping: {
      target: input.mapping.target,
      fields: input.mapping.fields,
      field_map: input.mapping.fields,
    },
  };
}

// -- API -----------------------------------------------------------------

export const integrations = {
  catalog: async (): Promise<CatalogItem[]> =>
    listOf(
      await request("GET", "/integrations/catalog"),
      "catalog", "integrations", "providers",
    ).map(toCatalogItem).filter((c) => c.id),

  connections: async (): Promise<Connection[]> =>
    listOf(
      await request("GET", "/integrations/connections"),
      "connections",
    ).map(toConnection).filter((c) => c.id),

  createConnection: async (input: ConnectionInput): Promise<Connection> =>
    toConnection(
      oneOf(
        await request("POST", "/integrations/connections", connectionBody(input)),
        "connection",
      ),
    ),

  updateConnection: async (
    id: string,
    input: ConnectionInput,
  ): Promise<Connection> =>
    toConnection(
      oneOf(
        await request("POST", "/integrations/connections/update", {
          id,
          ...connectionBody(input),
        }),
        "connection",
      ),
    ),

  /** Disconnect: removes the connection and its saved secrets. */
  deleteConnection: (id: string) =>
    request("POST", "/integrations/connections/delete", { id }),

  testConnection: async (id: string): Promise<TestResult> =>
    toTestResult(
      await request("POST", "/integrations/connections/test", { id }),
      "Connection works.",
    ),

  syncConnection: async (id: string): Promise<TestResult> =>
    toTestResult(
      await request("POST", "/integrations/connections/sync", { id }),
      "Sync finished.",
    ),

  syncLog: async (connectionId?: string): Promise<SyncLogEntry[]> =>
    listOf(
      await request(
        "GET",
        `/integrations/sync-log${
          connectionId
            ? `?connection_id=${encodeURIComponent(connectionId)}`
            : ""
        }`,
      ),
      "log", "entries", "sync_log",
    ).map(toSyncLogEntry),

  webhooksOut: async (): Promise<WebhookOut[]> =>
    listOf(
      await request("GET", "/integrations/webhooks-out"),
      "webhooks", "webhooks_out", "outgoing",
    ).map(toWebhookOut).filter((w) => w.id),

  createWebhookOut: async (input: WebhookOutInput): Promise<WebhookOut> =>
    toWebhookOut(
      oneOf(
        await request("POST", "/integrations/webhooks-out", webhookOutBody(input)),
        "webhook",
      ),
    ),

  updateWebhookOut: async (
    id: string,
    input: WebhookOutInput,
  ): Promise<WebhookOut> =>
    toWebhookOut(
      oneOf(
        await request("POST", "/integrations/webhooks-out/update", {
          id,
          ...webhookOutBody(input),
        }),
        "webhook",
      ),
    ),

  deleteWebhookOut: (id: string) =>
    request("POST", "/integrations/webhooks-out/delete", { id }),

  /** Send a test ping now; the result doubles as a delivery-log row. */
  testWebhookOut: async (id: string): Promise<TestResult> =>
    toTestResult(
      await request("POST", "/integrations/webhooks-out/test", { id }),
      "Test ping sent.",
    ),

  webhooksIn: async (): Promise<WebhookIn[]> =>
    listOf(
      await request("GET", "/integrations/webhooks-in"),
      "webhooks", "webhooks_in", "incoming",
    ).map(toWebhookIn).filter((w) => w.id),

  /** The returned secret is shown ONCE by the page, then discarded. */
  createWebhookIn: async (input: WebhookInInput): Promise<WebhookInCreated> => {
    const data = await request<unknown>(
      "POST",
      "/integrations/webhooks-in",
      webhookInBody(input),
    );
    const outer = asRaw(data);
    const inner = oneOf(data, "webhook", "webhook_in");
    const secret = str(
      pick(outer, "secret", "one_time_secret", "signing_secret", "token") ??
        pick(inner, "secret", "one_time_secret", "signing_secret", "token"),
    );
    return { webhook: toWebhookIn(inner), secret };
  },

  updateWebhookIn: async (
    id: string,
    input: WebhookInInput,
  ): Promise<WebhookIn> =>
    toWebhookIn(
      oneOf(
        await request("POST", "/integrations/webhooks-in/update", {
          id,
          ...webhookInBody(input),
        }),
        "webhook",
      ),
    ),

  deleteWebhookIn: (id: string) =>
    request("POST", "/integrations/webhooks-in/delete", { id }),

  /**
   * Try a custom REST call. This sends a REAL request to the URL.
   * Auth values are used for this test only and are not saved.
   */
  testCustomRest: async (input: CustomRestInput): Promise<CustomRestResult> => {
    let body: unknown = undefined;
    const raw = input.bodyText.trim();
    if (raw) {
      try {
        body = JSON.parse(raw) as unknown;
      } catch {
        body = raw; // plain-text body, sent as typed
      }
    }
    const auth: Record<string, unknown> = { type: input.authType };
    if (input.authType === "bearer" && input.authToken)
      auth.token = input.authToken;
    if (input.authType === "api_key" && input.authToken) {
      auth.token = input.authToken;
      auth.header_name = input.authHeaderName.trim() || "X-API-Key";
    }
    if (input.authType === "basic") {
      auth.username = input.authUsername;
      if (input.authPassword) auth.password = input.authPassword;
    }
    const data = await request<unknown>("POST", "/integrations/custom-rest/test", {
      name: input.name.trim(),
      method: input.method.toUpperCase(),
      url: input.url.trim(),
      headers: input.headers,
      query: input.query,
      params: input.query,
      ...(body !== undefined ? { body, raw_body: raw } : {}),
      auth,
    });
    const r = oneOf(data, "result", "response");
    const base = toTestResult(data, "Request finished.");
    const headers: Record<string, string> = {};
    for (const [k, v] of Object.entries(asRaw(pick(r, "headers", "response_headers")))) {
      // Response headers can echo credentials back; never show those.
      if (looksSecretKey(k) || k.toLowerCase() === "set-cookie") continue;
      if (typeof v === "string" || typeof v === "number") headers[k] = str(v);
    }
    return {
      ...base,
      headers,
      bodyPreview:
        previewOf(pick(r, "body", "response_body", "data", "preview"), 4000) ||
        base.preview,
    };
  },
};

/** Format an ISO string / epoch seconds / epoch ms for display. */
export function fmtWhen(v: string | number | null): string {
  if (v === null || v === "") return "never";
  const d =
    typeof v === "number"
      ? new Date(v < 1e12 ? v * 1000 : v)
      : new Date(v);
  if (Number.isNaN(d.getTime())) return String(v);
  return d.toLocaleString(undefined, {
    day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
  });
}
