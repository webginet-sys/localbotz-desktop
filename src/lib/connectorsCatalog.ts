/**
 * Client for the Connectors catalog (sidecar routes under
 * /connectors-catalog). Webginet Team original.
 *
 * Contract the sidecar is expected to implement:
 *   GET  /connectors-catalog/catalog?q=<text>&category=<name>
 *        -> { connectors: CatalogConnector[], categories?: string[] }
 *   GET  /connectors-catalog/connected
 *        -> { connected: ConnectedConnector[] }
 *   POST /connectors-catalog/connect
 *        { connector_id, code?, token?, api_key?,
 *          fields: { [key]: string }, scopes: string[],
 *          permissions: { [permission_id]: "ask" | "allow" | "deny" } }
 *        -> { ok, message?, connected?: ConnectedConnector,
 *             oauth_url?: string }   // oauth_url = open this to sign in
 *   POST /connectors-catalog/test        { connector_id }
 *        -> { ok, message?, connected?: ConnectedConnector }
 *   POST /connectors-catalog/disconnect  { connector_id }
 *        -> { ok, message? }
 *   POST /connectors-catalog/permission
 *        { connector_id, permission_id, mode: "ask" | "allow" | "deny" }
 *        -> { ok, message?, connected?: ConnectedConnector }
 *
 * A catalog entry the sidecar cannot really connect yet must say so:
 * `implemented: false` (or status "coming_soon"). The page then shows
 * a setup guide only — it never pretends a connection was made.
 *
 * Responses are normalised (bare array or wrapped, snake_case or
 * camelCase, scopes/permissions as strings, objects or maps) so the
 * page can rely on one shape, the same approach as lib/integrations.ts.
 *
 * Secret rules: code / token / API-key values are WRITE-ONLY. They are
 * sent on connect and never kept in a normalised object; if a response
 * accidentally contains a secret value it is dropped here.
 */
import { request } from "./sidecar";

// -- types -------------------------------------------------------------

export type PermissionMode = "ask" | "allow" | "deny";

export const PERMISSION_MODES: { value: PermissionMode; label: string; help: string }[] = [
  { value: "ask", label: "Ask me", help: "LocalBotz asks before it uses this." },
  { value: "allow", label: "Allow", help: "LocalBotz can use this without asking." },
  { value: "deny", label: "Deny", help: "LocalBotz cannot use this." },
];

/** How the user proves who they are: oauth | api_key | token | code | none. */
export type AuthType = "oauth" | "api_key" | "token" | "code" | "none" | string;

export interface ConnectorScope {
  id: string;
  label: string;
  description: string;
  required: boolean;
}

export interface ConnectorPermission {
  id: string;
  label: string;
  description: string;
  mode: PermissionMode;
}

export interface ConnectorField {
  key: string;
  label: string;
  type: string;
  secret: boolean;
  required: boolean;
  placeholder: string;
  help: string;
}

export interface CatalogConnector {
  id: string;
  name: string;
  description: string;
  category: string;
  /** Short emoji/text for the icon tile, or an https image URL. */
  icon: string;
  /** Optional tile colour (CSS colour) supplied by the sidecar. */
  color: string;
  featured: boolean;
  /** False = listed for the guide only; connecting is not built yet. */
  implemented: boolean;
  authType: AuthType;
  /** Sign-in page to open for OAuth connectors ("" when not known). */
  oauthUrl: string;
  /** Official setup / docs page, when known. */
  docsUrl: string;
  scopes: ConnectorScope[];
  permissions: ConnectorPermission[];
  /** Extra fields beyond code/token/API key (e.g. a server URL). */
  fields: ConnectorField[];
  setupSteps: string[];
  note: string;
  /** Present when the catalog itself reports the connection state. */
  connected: boolean;
  accountLabel: string;
}

export interface ConnectedConnector {
  connectorId: string;
  name: string;
  accountLabel: string;
  status: string;
  connectedAt: string | number | null;
  lastTestAt: string | number | null;
  lastError: string;
  /** Scope ids the user agreed to. */
  scopes: string[];
  permissions: ConnectorPermission[];
}

export interface CatalogResult {
  connectors: CatalogConnector[];
  categories: string[];
}

export interface ConnectInput {
  connectorId: string;
  code?: string;
  token?: string;
  apiKey?: string;
  fields?: Record<string, string>;
  scopes?: string[];
  permissions?: Record<string, PermissionMode>;
}

export interface ActionResult {
  ok: boolean;
  message: string;
  connected: ConnectedConnector | null;
  /** Set when the sidecar wants the user to finish sign-in in a browser. */
  oauthUrl: string;
}

// -- small helpers -----------------------------------------------------

type Obj = Record<string, unknown>;

function asObj(v: unknown): Obj {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
}

function asArray(v: unknown): unknown[] {
  if (Array.isArray(v)) return v;
  const o = asObj(v);
  for (const key of ["connectors", "connected", "items", "results", "data"]) {
    if (Array.isArray(o[key])) return o[key] as unknown[];
  }
  return [];
}

function str(o: Obj, ...keys: string[]): string {
  for (const k of keys) {
    const v = o[k];
    if (typeof v === "string" && v.trim()) return v.trim();
    if (typeof v === "number") return String(v);
  }
  return "";
}

function bool(o: Obj, fallback: boolean, ...keys: string[]): boolean {
  for (const k of keys) {
    if (typeof o[k] === "boolean") return o[k] as boolean;
  }
  return fallback;
}

function when(o: Obj, ...keys: string[]): string | number | null {
  for (const k of keys) {
    const v = o[k];
    if (typeof v === "string" && v.trim()) return v.trim();
    if (typeof v === "number" && v > 0) return v;
  }
  return null;
}

function mode(v: unknown, fallback: PermissionMode = "ask"): PermissionMode {
  const s = typeof v === "string" ? v.toLowerCase() : "";
  return s === "allow" || s === "deny" || s === "ask" ? s : fallback;
}

const SECRET_KEY = /(token|secret|password|api[_-]?key|code|credential|auth)/i;

/** Non-secret string settings only — secret-looking keys are stripped. */
function safeConfig(v: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, val] of Object.entries(asObj(v))) {
    if (SECRET_KEY.test(k)) continue;
    if (typeof val === "string" || typeof val === "number") out[k] = String(val);
  }
  return out;
}

// -- normalisers -------------------------------------------------------

function normScope(v: unknown): ConnectorScope | null {
  if (typeof v === "string" && v.trim()) {
    return { id: v.trim(), label: v.trim(), description: "", required: false };
  }
  const o = asObj(v);
  const id = str(o, "id", "key", "name", "scope");
  if (!id) return null;
  return {
    id,
    label: str(o, "label", "title", "name") || id,
    description: str(o, "description", "help", "note"),
    required: bool(o, false, "required"),
  };
}

function normPermissions(v: unknown): ConnectorPermission[] {
  // Map form: { read: "ask", send: "deny" }
  if (v && typeof v === "object" && !Array.isArray(v)) {
    return Object.entries(v as Obj)
      .filter(([, val]) => typeof val === "string" || (val && typeof val === "object"))
      .map(([id, val]) => {
        const o = asObj(val);
        return {
          id,
          label: str(o, "label", "title", "name") || id,
          description: str(o, "description", "help", "note"),
          mode: mode(typeof val === "string" ? val : o.mode ?? o.value),
        };
      });
  }
  return asArray(v).flatMap((item) => {
    if (typeof item === "string" && item.trim()) {
      return [{ id: item.trim(), label: item.trim(), description: "", mode: "ask" as PermissionMode }];
    }
    const o = asObj(item);
    const id = str(o, "id", "key", "name", "permission_id");
    if (!id) return [];
    return [{
      id,
      label: str(o, "label", "title", "name") || id,
      description: str(o, "description", "help", "note"),
      mode: mode(o.mode ?? o.value ?? o.state),
    }];
  });
}

function normField(v: unknown): ConnectorField | null {
  const o = asObj(v);
  const key = str(o, "key", "id", "name");
  if (!key) return null;
  const type = (str(o, "type") || "text").toLowerCase();
  return {
    key,
    label: str(o, "label", "title") || key,
    type,
    secret: bool(o, type === "password" || type === "secret" || SECRET_KEY.test(key), "secret"),
    required: bool(o, false, "required"),
    placeholder: str(o, "placeholder"),
    help: str(o, "help", "description", "note"),
  };
}

function normConnector(v: unknown): CatalogConnector | null {
  const o = asObj(v);
  const id = str(o, "id", "connector_id", "provider_id", "slug", "name");
  if (!id) return null;
  const status = str(o, "status", "state").toLowerCase();
  const comingSoon = ["coming_soon", "coming soon", "planned", "unimplemented", "not_ready"]
    .includes(status);
  const authRaw = str(o, "auth_type", "authType", "auth", "auth_method").toLowerCase();
  const oauthUrl = str(o, "oauth_url", "oauthUrl", "auth_url", "authorize_url", "authorization_url", "sign_in_url");
  return {
    id,
    name: str(o, "name", "label", "title") || id,
    description: str(o, "description", "note", "summary", "about"),
    category: str(o, "category", "group") || "Other",
    icon: str(o, "icon", "emoji", "logo", "icon_url", "logo_url"),
    color: str(o, "color", "colour", "tile_color"),
    featured: bool(o, false, "featured", "is_featured") ||
      str(o, "category").toLowerCase() === "featured",
    implemented: !comingSoon &&
      bool(o, true, "implemented", "available", "supported", "ready", "connectable"),
    authType: authRaw || (oauthUrl ? "oauth" : "none"),
    oauthUrl,
    docsUrl: str(o, "docs_url", "docsUrl", "setup_url", "guide_url", "help_url", "url"),
    scopes: asArray(o.scopes ?? o.requested_scopes)
      .map(normScope)
      .filter((s): s is ConnectorScope => s !== null),
    permissions: normPermissions(o.permissions),
    fields: asArray(o.fields).map(normField).filter((f): f is ConnectorField => f !== null),
    setupSteps: asArray(o.setup_steps ?? o.setupSteps ?? o.steps)
      .filter((s): s is string => typeof s === "string" && !!s.trim())
      .map((s) => s.trim()),
    note: str(o, "note", "warning", "status_note"),
    connected: bool(o, status === "connected", "connected", "is_connected"),
    accountLabel: str(o, "account_label", "account", "account_name", "username", "email"),
  };
}

function normConnected(v: unknown): ConnectedConnector | null {
  const o = asObj(v);
  // A nested { connector: {...} } or { connection: {...} } wrapper.
  const inner = asObj(o.connector ?? o.connection);
  const src = Object.keys(inner).length && !str(o, "connector_id", "id") ? { ...inner, ...o } : o;
  const connectorId = str(src, "connector_id", "connectorId", "provider_id", "id", "name");
  if (!connectorId) return null;
  // Touch safeConfig so any secret values in the payload are dropped,
  // never carried into page state.
  void safeConfig(src.config ?? src.settings);
  return {
    connectorId,
    name: str(src, "name", "label", "title"),
    accountLabel: str(src, "account_label", "account", "account_name", "username", "email"),
    status: str(src, "status", "state") || "connected",
    connectedAt: when(src, "connected_at", "connectedAt", "created_at"),
    lastTestAt: when(src, "last_test_at", "lastTestAt", "checked_at", "last_checked_at"),
    lastError: str(src, "last_error", "lastError", "error"),
    scopes: asArray(src.scopes ?? src.granted_scopes)
      .map((s) => (typeof s === "string" ? s : str(asObj(s), "id", "key", "name")))
      .filter(Boolean),
    permissions: normPermissions(src.permissions),
  };
}

function normAction(v: unknown): ActionResult {
  const o = asObj(v);
  const connectedRaw = o.connected ?? o.connection ?? o.connector;
  return {
    ok: bool(o, !str(o, "error"), "ok", "success"),
    message: str(o, "message", "note", "detail", "error"),
    connected:
      connectedRaw && typeof connectedRaw === "object"
        ? normConnected(connectedRaw)
        : null,
    oauthUrl: str(o, "oauth_url", "oauthUrl", "auth_url", "authorize_url", "redirect_url"),
  };
}

// -- API ---------------------------------------------------------------

export const connectorsCatalog = {
  async catalog(opts: { q?: string; category?: string } = {}): Promise<CatalogResult> {
    const params = new URLSearchParams();
    if (opts.q?.trim()) params.set("q", opts.q.trim());
    if (opts.category?.trim() && opts.category !== "All") {
      params.set("category", opts.category.trim());
    }
    const qs = params.toString();
    const raw = await request<unknown>(
      "GET",
      `/connectors-catalog/catalog${qs ? `?${qs}` : ""}`,
    );
    const connectors = asArray(raw)
      .map(normConnector)
      .filter((c): c is CatalogConnector => c !== null);
    const listed = asArray(asObj(raw).categories)
      .filter((c): c is string => typeof c === "string" && !!c.trim())
      .map((c) => c.trim());
    const categories = listed.length
      ? listed
      : [...new Set(connectors.map((c) => c.category))];
    return { connectors, categories };
  },

  async connected(): Promise<ConnectedConnector[]> {
    const raw = await request<unknown>("GET", "/connectors-catalog/connected");
    return asArray(raw)
      .map(normConnected)
      .filter((c): c is ConnectedConnector => c !== null);
  },

  async connect(input: ConnectInput): Promise<ActionResult> {
    // Only send values the user actually typed, so re-connecting with a
    // blank key field can never wipe a saved secret.
    const body: Obj = { connector_id: input.connectorId };
    if (input.code?.trim()) body.code = input.code.trim();
    if (input.token?.trim()) body.token = input.token.trim();
    if (input.apiKey?.trim()) body.api_key = input.apiKey.trim();
    const fields = Object.fromEntries(
      Object.entries(input.fields ?? {}).filter(([, v]) => v.trim()),
    );
    if (Object.keys(fields).length) body.fields = fields;
    if (input.scopes) body.scopes = input.scopes;
    if (input.permissions) body.permissions = input.permissions;
    return normAction(await request<unknown>("POST", "/connectors-catalog/connect", body));
  },

  async test(connectorId: string): Promise<ActionResult> {
    return normAction(
      await request<unknown>("POST", "/connectors-catalog/test", {
        connector_id: connectorId,
      }),
    );
  },

  async disconnect(connectorId: string): Promise<ActionResult> {
    return normAction(
      await request<unknown>("POST", "/connectors-catalog/disconnect", {
        connector_id: connectorId,
      }),
    );
  },

  async setPermission(
    connectorId: string,
    permissionId: string,
    permissionMode: PermissionMode,
  ): Promise<ActionResult> {
    return normAction(
      await request<unknown>("POST", "/connectors-catalog/permission", {
        connector_id: connectorId,
        permission_id: permissionId,
        mode: permissionMode,
      }),
    );
  },
};
