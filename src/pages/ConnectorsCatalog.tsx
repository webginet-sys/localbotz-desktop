import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  connectorsCatalog,
  PERMISSION_MODES,
  type CatalogConnector,
  type ConnectedConnector,
  type ConnectorPermission,
  type PermissionMode,
} from "../lib/connectorsCatalog";

/**
 * Connectors catalog — browse, search and connect services.
 *
 * Layout follows the catalog screenshot: search, Available | Connected,
 * featured cards (Gmail / Instagram / WhatsApp), then one section per
 * category with "See all". Connecting opens a modal that shows the
 * access being asked for (scopes), per-permission Ask / Allow / Deny,
 * and the sign-in step for that connector (open the OAuth page and
 * paste the code, or paste a token / API key).
 *
 * Honest states: a connector the sidecar marks `implemented: false`
 * gets a setup guide only — no Connect button, nothing is saved.
 * In read-only mode everything can be viewed, nothing can be changed.
 */

const PREVIEW_ROWS = 5;
const FEATURED_IDS = ["gmail", "instagram", "whatsapp"];
const TILE_COLORS = [
  "#0f766e", "#b45309", "#1d4ed8", "#be185d",
  "#6d28d9", "#15803d", "#c2410c", "#0369a1",
];

type Tab = "available" | "connected";

function tileColor(c: CatalogConnector): string {
  if (c.color) return c.color;
  let h = 0;
  for (const ch of c.id) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return TILE_COLORS[h % TILE_COLORS.length];
}

function IconTile({ c, size = "md" }: { c: CatalogConnector; size?: "md" | "lg" }) {
  const cls = size === "lg" ? "h-12 w-12 rounded-2xl text-lg" : "h-11 w-11 rounded-xl text-base";
  if (/^https?:\/\//i.test(c.icon)) {
    return (
      <img
        src={c.icon}
        alt=""
        className={`${cls} shrink-0 border border-gray-100 object-cover dark:border-slate-800`}
      />
    );
  }
  const glyph = c.icon && c.icon.length <= 2 ? c.icon : c.name.slice(0, 1).toUpperCase();
  return (
    <span
      aria-hidden
      className={`${cls} flex shrink-0 items-center justify-center font-bold text-white`}
      style={{ backgroundColor: tileColor(c) }}
    >
      {glyph}
    </span>
  );
}

function formatWhen(v: string | number | null): string {
  if (!v) return "";
  const d = new Date(typeof v === "number" && v < 1e12 ? v * 1000 : v);
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString();
}

/** Catalog permissions with the saved modes laid over them. */
function effectivePermissions(
  c: CatalogConnector,
  connected: ConnectedConnector | undefined,
): ConnectorPermission[] {
  const saved = new Map((connected?.permissions ?? []).map((p) => [p.id, p]));
  const base = c.permissions.length
    ? c.permissions
    : [{
        id: "use",
        label: "Let LocalBotz use this connector",
        description: "",
        mode: "ask" as PermissionMode,
      }];
  const merged = base.map((p) => ({ ...p, mode: saved.get(p.id)?.mode ?? p.mode }));
  for (const p of connected?.permissions ?? []) {
    if (!merged.some((m) => m.id === p.id)) merged.push(p);
  }
  return merged;
}

function PermissionControl({
  permission,
  disabled,
  onChange,
}: {
  permission: ConnectorPermission;
  disabled: boolean;
  onChange: (mode: PermissionMode) => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 py-2">
      <div className="min-w-0">
        <p className="text-sm font-medium">{permission.label}</p>
        {permission.description && (
          <p className="text-xs text-gray-500">{permission.description}</p>
        )}
      </div>
      <div
        role="group"
        aria-label={`Permission: ${permission.label}`}
        className="flex shrink-0 rounded-full border border-gray-200 p-0.5 dark:border-slate-700"
      >
        {PERMISSION_MODES.map((m) => (
          <button
            key={m.value}
            type="button"
            title={m.help}
            disabled={disabled}
            aria-pressed={permission.mode === m.value}
            onClick={() => onChange(m.value)}
            className={`rounded-full px-2.5 py-1 text-xs font-medium disabled:opacity-45 ${
              permission.mode === m.value
                ? "bg-teal-700 text-white"
                : "text-gray-500 hover:text-gray-800 dark:hover:text-gray-100"
            }`}
          >
            {m.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Modal({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-4 sm:items-center"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={onClose}
    >
      <div
        className="card my-6 w-full max-w-lg !p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="text-lg font-bold">{title}</h2>
          <button type="button" className="btn-ghost !px-2.5 !py-1" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

function setupSteps(c: CatalogConnector): string[] {
  if (c.setupSteps.length) return c.setupSteps;
  const steps: string[] = [];
  if (c.authType === "oauth") {
    steps.push(`Open the ${c.name} sign-in page from the Connect window.`);
    steps.push("Sign in with your own account and agree to the access shown.");
    steps.push("Copy the code the page gives you and paste it back into LocalBotz.");
  } else if (c.authType === "api_key") {
    steps.push(`In ${c.name}, open the API or developer settings for your account.`);
    steps.push("Create a new API key. Give it only the access you want LocalBotz to have.");
    steps.push("Paste the key into the Connect window. It is saved on this computer only.");
  } else if (c.authType === "token" || c.authType === "code") {
    steps.push(`In ${c.name}, create a token or code for LocalBotz.`);
    steps.push("Paste it into the Connect window. It is saved on this computer only.");
  } else {
    steps.push(`No sign-in is needed for ${c.name}. Press Connect and LocalBotz sets it up.`);
  }
  steps.push("Choose Ask me, Allow or Deny for each permission. You can change this later.");
  steps.push("Press Test connection to check it works.");
  return steps;
}

function SetupGuide({
  c,
  onClose,
  onConnect,
  readOnly,
}: {
  c: CatalogConnector;
  onClose: () => void;
  onConnect: () => void;
  readOnly: boolean;
}) {
  return (
    <Modal title={`${c.name} setup guide`} onClose={onClose}>
      <div className="mt-3 flex items-center gap-3">
        <IconTile c={c} size="lg" />
        <p className="text-sm text-gray-500">{c.description}</p>
      </div>
      {!c.implemented && (
        <p className="mt-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Not ready yet. You cannot connect {c.name} in LocalBotz today, so
          nothing will be connected and no key will be saved. This guide
          shows what will be needed when it is ready.
        </p>
      )}
      {c.note && <p className="mt-3 text-sm text-gray-500">{c.note}</p>}
      <ol className="mt-4 list-decimal space-y-2 pl-5 text-sm">
        {setupSteps(c).map((s, i) => (
          <li key={i}>{s}</li>
        ))}
      </ol>
      {c.scopes.length > 0 && (
        <>
          <h3 className="section-title mt-5">Access it will ask for</h3>
          <ul className="space-y-1 text-sm text-gray-600 dark:text-gray-300">
            {c.scopes.map((s) => (
              <li key={s.id}>
                • {s.label}
                {s.description ? ` — ${s.description}` : ""}
                {s.required ? " (needed)" : ""}
              </li>
            ))}
          </ul>
        </>
      )}
      <div className="mt-5 flex flex-wrap gap-2">
        {c.implemented && (
          <button type="button" className="btn-primary" disabled={readOnly} onClick={onConnect}>
            Connect {c.name}
          </button>
        )}
        {c.docsUrl && (
          <button
            type="button"
            className="btn-ghost"
            onClick={() => window.open(c.docsUrl, "_blank", "noopener")}
          >
            Open official help ↗
          </button>
        )}
        <button type="button" className="btn-ghost" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  );
}

function ConnectModal({
  c,
  connected,
  readOnly,
  onClose,
  onGuide,
  onChanged,
}: {
  c: CatalogConnector;
  connected: ConnectedConnector | undefined;
  readOnly: boolean;
  onClose: () => void;
  onGuide: () => void;
  onChanged: (notice: string) => Promise<void>;
}) {
  const isConnected = !!connected;
  const [code, setCode] = useState("");
  const [secret, setSecret] = useState("");
  const [fieldValues, setFieldValues] = useState<Record<string, string>>({});
  const [chosenScopes, setChosenScopes] = useState<Set<string>>(
    () =>
      new Set(
        c.scopes
          .filter((s) => s.required || !connected || connected.scopes.includes(s.id))
          .map((s) => s.id),
      ),
  );
  const [permissions, setPermissions] = useState<ConnectorPermission[]>(() =>
    effectivePermissions(c, connected),
  );
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);

  const secretLabel =
    c.authType === "api_key" ? "API key" : c.authType === "token" ? "Token" : "";
  const needsSecret = !!secretLabel;
  const needsCode = c.authType === "oauth" || c.authType === "code";

  const changePermission = async (p: ConnectorPermission, mode: PermissionMode) => {
    const before = permissions;
    setPermissions((prev) => prev.map((x) => (x.id === p.id ? { ...x, mode } : x)));
    if (!isConnected) return; // sent together with Connect
    setBusy(`permission:${p.id}`);
    setError("");
    try {
      const r = await connectorsCatalog.setPermission(c.id, p.id, mode);
      if (!r.ok) throw new Error(r.message || "Could not save that permission.");
      setNotice(r.message || `${p.label}: ${mode === "ask" ? "Ask me" : mode}.`);
      await onChanged("");
    } catch (e) {
      setPermissions(before);
      setError(e instanceof Error ? e.message : "Could not save that permission.");
    } finally {
      setBusy("");
    }
  };

  const connect = async () => {
    setError("");
    setNotice("");
    if (!isConnected && needsCode && !code.trim()) {
      setError("Paste the code from the sign-in page first.");
      return;
    }
    if (!isConnected && needsSecret && !secret.trim()) {
      setError(`Paste your ${secretLabel} first.`);
      return;
    }
    const missing = c.fields.find((f) => f.required && !fieldValues[f.key]?.trim());
    if (!isConnected && missing) {
      setError(`Please fill in: ${missing.label}.`);
      return;
    }
    setBusy("connect");
    try {
      const r = await connectorsCatalog.connect({
        connectorId: c.id,
        code: needsCode ? code : undefined,
        token: c.authType === "token" ? secret : undefined,
        apiKey: c.authType === "api_key" ? secret : undefined,
        fields: fieldValues,
        scopes: [...chosenScopes],
        permissions: Object.fromEntries(permissions.map((p) => [p.id, p.mode])),
      });
      // Never keep a typed secret around after sending it.
      setCode("");
      setSecret("");
      setFieldValues({});
      if (r.oauthUrl && !r.connected) {
        window.open(r.oauthUrl, "_blank", "noopener");
        setNotice(
          r.message ||
            "Finish sign-in on the page that just opened, then paste the code here and press Connect again.",
        );
        return;
      }
      if (!r.ok) throw new Error(r.message || `Could not connect ${c.name}.`);
      await onChanged(r.message || `${c.name} is connected.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : `Could not connect ${c.name}.`);
    } finally {
      setBusy("");
    }
  };

  const test = async () => {
    setBusy("test");
    setError("");
    setNotice("");
    try {
      const r = await connectorsCatalog.test(c.id);
      if (r.ok) setNotice(r.message || `${c.name} works.`);
      else setError(r.message || `${c.name} did not answer. Check the connection and try again.`);
      await onChanged("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not test the connection.");
    } finally {
      setBusy("");
    }
  };

  const disconnect = async () => {
    setBusy("disconnect");
    setError("");
    try {
      const r = await connectorsCatalog.disconnect(c.id);
      if (!r.ok) throw new Error(r.message || `Could not disconnect ${c.name}.`);
      await onChanged(r.message || `${c.name} is disconnected.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : `Could not disconnect ${c.name}.`);
    } finally {
      setBusy("");
    }
  };

  const disabled = readOnly || busy !== "";

  return (
    <Modal title={isConnected ? `Manage ${c.name}` : `Connect ${c.name}`} onClose={onClose}>
      <div className="mt-3 flex items-center gap-3">
        <IconTile c={c} size="lg" />
        <div className="min-w-0">
          <p className="text-sm text-gray-500">{c.description}</p>
          {isConnected && (
            <p className="mt-1 text-sm">
              <span className="pill">● Connected</span>{" "}
              {connected.accountLabel && (
                <span className="text-gray-500">{connected.accountLabel}</span>
              )}
            </p>
          )}
        </div>
      </div>

      {isConnected && (connected.connectedAt || connected.lastTestAt || connected.lastError) && (
        <div className="mt-3 space-y-0.5 text-xs text-gray-500">
          {connected.connectedAt && <p>Connected: {formatWhen(connected.connectedAt)}</p>}
          {connected.lastTestAt && <p>Last test: {formatWhen(connected.lastTestAt)}</p>}
          {connected.lastError && <p className="text-red-600">Last problem: {connected.lastError}</p>}
        </div>
      )}
      {readOnly && (
        <p className="mt-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Read-only mode: you can look, but you cannot connect or change anything.
        </p>
      )}
      {error && <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">{error}</p>}
      {notice && <p className="mt-3 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-800 dark:bg-teal-950 dark:text-teal-200">{notice}</p>}

      <h3 className="section-title mt-5">Access {c.name} will give LocalBotz</h3>
      {c.scopes.length === 0 ? (
        <p className="text-sm text-gray-500">This connector does not ask for extra access.</p>
      ) : (
        <div className="space-y-2">
          {c.scopes.map((s) => (
            <label key={s.id} className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={chosenScopes.has(s.id)}
                disabled={disabled || s.required}
                onChange={(e) =>
                  setChosenScopes((prev) => {
                    const next = new Set(prev);
                    if (e.target.checked) next.add(s.id);
                    else next.delete(s.id);
                    return next;
                  })
                }
              />
              <span>
                <span className="font-medium">{s.label}</span>
                {s.required && <span className="text-gray-400"> (needed)</span>}
                {s.description && <span className="block text-xs text-gray-500">{s.description}</span>}
              </span>
            </label>
          ))}
        </div>
      )}

      <h3 className="section-title mt-5">Permissions</h3>
      <p className="text-xs text-gray-500">
        Ask me = LocalBotz asks first. Allow = it can go ahead. Deny = it cannot.
        {isConnected ? " Changes save straight away." : ""}
      </p>
      <div className="divide-y divide-gray-100 dark:divide-slate-800">
        {permissions.map((p) => (
          <PermissionControl
            key={p.id}
            permission={p}
            disabled={disabled}
            onChange={(mode) => void changePermission(p, mode)}
          />
        ))}
      </div>

      <h3 className="section-title mt-5">{isConnected ? "Sign-in" : "Sign in"}</h3>
      {c.authType === "oauth" && (
        <div className="space-y-3">
          {c.oauthUrl ? (
            <button
              type="button"
              className="btn-ghost"
              disabled={readOnly}
              onClick={() => window.open(c.oauthUrl, "_blank", "noopener")}
            >
              Open {c.name} sign-in page ↗
            </button>
          ) : (
            <p className="text-sm text-gray-500">
              There is no sign-in link yet. Open the setup guide to see what
              will be needed, or paste a code below if you already have one.
            </p>
          )}
          <div>
            <label className="label" htmlFor={`conn-code-${c.id}`}>
              Paste the code from the sign-in page{isConnected ? " (only to sign in again)" : ""}
            </label>
            <input
              id={`conn-code-${c.id}`}
              className="input"
              type="password"
              autoComplete="off"
              value={code}
              disabled={disabled}
              placeholder="Paste code here"
              onChange={(e) => setCode(e.target.value)}
            />
          </div>
        </div>
      )}
      {c.authType === "code" && (
        <div>
          <label className="label" htmlFor={`conn-code-${c.id}`}>Paste your code</label>
          <input
            id={`conn-code-${c.id}`}
            className="input"
            type="password"
            autoComplete="off"
            value={code}
            disabled={disabled}
            placeholder="Paste code here"
            onChange={(e) => setCode(e.target.value)}
          />
        </div>
      )}
      {needsSecret && (
        <div>
          <label className="label" htmlFor={`conn-secret-${c.id}`}>
            Paste your {secretLabel}
            {isConnected ? " (leave empty to keep the saved one)" : ""}
          </label>
          <input
            id={`conn-secret-${c.id}`}
            className="input"
            type="password"
            autoComplete="off"
            value={secret}
            disabled={disabled}
            placeholder={isConnected ? "Saved — paste a new one to replace it" : `Paste ${secretLabel} here`}
            onChange={(e) => setSecret(e.target.value)}
          />
          <p className="mt-1 text-xs text-gray-500">
            Saved on this computer only. LocalBotz never shows it again.
          </p>
        </div>
      )}
      {c.authType !== "oauth" && c.authType !== "code" && !needsSecret && c.fields.length === 0 && (
        <p className="text-sm text-gray-500">No sign-in is needed for this connector.</p>
      )}
      {c.fields.length > 0 && (
        <div className="mt-3 space-y-3">
          {c.fields.map((f) => (
            <div key={f.key}>
              <label className="label" htmlFor={`conn-field-${c.id}-${f.key}`}>
                {f.label}
                {f.required ? "" : " (if you have one)"}
              </label>
              <input
                id={`conn-field-${c.id}-${f.key}`}
                className="input"
                type={f.secret ? "password" : f.type === "url" ? "url" : "text"}
                autoComplete="off"
                value={fieldValues[f.key] ?? ""}
                placeholder={f.placeholder}
                disabled={disabled}
                onChange={(e) =>
                  setFieldValues((v) => ({ ...v, [f.key]: e.target.value }))
                }
              />
              {f.help && <p className="mt-1 text-xs text-gray-500">{f.help}</p>}
            </div>
          ))}
        </div>
      )}

      <div className="mt-6 flex flex-wrap gap-2">
        <button type="button" className="btn-primary" disabled={disabled} onClick={() => void connect()}>
          {busy === "connect" ? "Working…" : isConnected ? "Save changes" : `Connect ${c.name}`}
        </button>
        {isConnected && (
          <button type="button" className="btn-ghost" disabled={disabled} onClick={() => void test()}>
            {busy === "test" ? "Testing…" : "Test connection"}
          </button>
        )}
        <button type="button" className="btn-ghost" disabled={busy !== ""} onClick={onGuide}>
          Setup guide
        </button>
        {isConnected &&
          (confirmDisconnect ? (
            <>
              <button
                type="button"
                className="btn-ghost !border-red-300 font-semibold text-red-600"
                disabled={disabled}
                onClick={() => void disconnect()}
              >
                {busy === "disconnect" ? "Disconnecting…" : `Yes, disconnect ${c.name}`}
              </button>
              <button type="button" className="btn-ghost" disabled={busy !== ""} onClick={() => setConfirmDisconnect(false)}>
                Keep it
              </button>
            </>
          ) : (
            <button
              type="button"
              className="btn-ghost hover:text-red-600"
              disabled={disabled}
              onClick={() => setConfirmDisconnect(true)}
            >
              Disconnect
            </button>
          ))}
      </div>
      {confirmDisconnect && (
        <p className="mt-2 text-xs text-gray-500">
          Disconnecting removes the saved sign-in from this computer. Your
          {` ${c.name} `}account itself is not changed.
        </p>
      )}
    </Modal>
  );
}

export default function ConnectorsCatalog({ readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<Tab>("available");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [category, setCategory] = useState("All");
  const [connectors, setConnectors] = useState<CatalogConnector[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [connectedList, setConnectedList] = useState<ConnectedConnector[]>([]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [guideId, setGuideId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const seq = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(t);
  }, [search]);

  const refresh = useCallback(async (q: string, cat: string) => {
    const mine = ++seq.current;
    setLoading(true);
    const [catalogRes, connectedRes] = await Promise.allSettled([
      connectorsCatalog.catalog({ q, category: cat }),
      connectorsCatalog.connected(),
    ]);
    if (mine !== seq.current) return;
    if (catalogRes.status === "fulfilled") {
      setConnectors(catalogRes.value.connectors);
      setCategories((prev) => [...new Set([...prev, ...catalogRes.value.categories])]);
      setError(
        connectedRes.status === "rejected"
          ? "We could not check which connectors are already connected."
          : "",
      );
    } else {
      setConnectors([]);
      setError(
        catalogRes.reason instanceof Error
          ? catalogRes.reason.message
          : "Could not load the connectors list.",
      );
    }
    if (connectedRes.status === "fulfilled") setConnectedList(connectedRes.value);
    setLoading(false);
  }, []);

  useEffect(() => {
    void refresh(debouncedSearch, category);
  }, [refresh, debouncedSearch, category]);

  const connectedById = useMemo(
    () => new Map(connectedList.map((c) => [c.connectorId, c])),
    [connectedList],
  );
  const isConnected = useCallback(
    (c: CatalogConnector) => connectedById.has(c.id) || c.connected,
    [connectedById],
  );

  // Connected entries the catalog search did not return still belong
  // on the Connected tab.
  const connectedRows = useMemo(() => {
    const rows = connectors.filter(isConnected);
    const known = new Set(rows.map((c) => c.id));
    for (const conn of connectedList) {
      if (known.has(conn.connectorId)) continue;
      const q = debouncedSearch.toLowerCase();
      if (q && !(conn.name || conn.connectorId).toLowerCase().includes(q)) continue;
      rows.push({
        id: conn.connectorId,
        name: conn.name || conn.connectorId,
        description: conn.accountLabel,
        category: "Connected",
        icon: "",
        color: "",
        featured: false,
        implemented: true,
        authType: "none",
        oauthUrl: "",
        docsUrl: "",
        scopes: [],
        permissions: conn.permissions,
        fields: [],
        setupSteps: [],
        note: "",
        connected: true,
        accountLabel: conn.accountLabel,
      });
    }
    return rows;
  }, [connectors, connectedList, isConnected, debouncedSearch]);

  const featured = useMemo(() => {
    const flagged = connectors.filter((c) => c.featured);
    const pool = flagged.length
      ? flagged
      : connectors.filter((c) =>
          FEATURED_IDS.some((id) => c.id.toLowerCase().includes(id)),
        );
    return [...pool].sort((a, b) => {
      const rank = (c: CatalogConnector) => {
        const i = FEATURED_IDS.findIndex((id) => c.id.toLowerCase().includes(id));
        return i === -1 ? FEATURED_IDS.length : i;
      };
      return rank(a) - rank(b);
    });
  }, [connectors]);

  const showFeatured = tab === "available" && !debouncedSearch && category === "All" && featured.length > 0;

  const sections = useMemo(() => {
    const groups = new Map<string, CatalogConnector[]>();
    for (const c of connectors) {
      if (showFeatured && c.category.toLowerCase() === "featured") continue;
      const list = groups.get(c.category) ?? [];
      list.push(c);
      groups.set(c.category, list);
    }
    const order = [...categories, ...groups.keys()];
    return [...new Set(order)]
      .filter((cat) => groups.has(cat))
      .map((cat) => ({ category: cat, items: groups.get(cat)! }));
  }, [connectors, categories, showFeatured]);

  const selected = connectors.find((c) => c.id === selectedId)
    ?? connectedRows.find((c) => c.id === selectedId)
    ?? null;
  const guide = connectors.find((c) => c.id === guideId)
    ?? connectedRows.find((c) => c.id === guideId)
    ?? null;

  const afterChange = useCallback(
    async (message: string) => {
      if (message) setNotice(message);
      await refresh(debouncedSearch, category);
    },
    [refresh, debouncedSearch, category],
  );

  const row = (c: CatalogConnector) => {
    const conn = connectedById.get(c.id);
    const on = isConnected(c);
    return (
      <div
        key={c.id}
        className="flex items-center gap-3 border-t border-gray-100 px-4 py-3 first:border-t-0 dark:border-slate-800"
      >
        <IconTile c={c} />
        <div className="min-w-0 flex-1">
          <p className="flex flex-wrap items-center gap-2 font-medium">
            {c.name}
            {on && <span className="pill">● Connected</span>}
            {!c.implemented && <span className="pill warn">Not ready yet</span>}
          </p>
          <p className="truncate text-sm text-gray-500">
            {c.description || c.category}
            {on && (conn?.accountLabel || c.accountLabel)
              ? ` · ${conn?.accountLabel || c.accountLabel}`
              : ""}
          </p>
        </div>
        {on ? (
          <button
            type="button"
            className="btn-ghost shrink-0 !py-1.5 text-sm"
            onClick={() => setSelectedId(c.id)}
          >
            Manage
          </button>
        ) : c.implemented ? (
          <button
            type="button"
            className="btn-primary shrink-0 !py-1.5 text-sm"
            disabled={readOnly}
            onClick={() => setSelectedId(c.id)}
          >
            Connect
          </button>
        ) : (
          <button
            type="button"
            className="btn-ghost shrink-0 !py-1.5 text-sm"
            onClick={() => setGuideId(c.id)}
          >
            Setup guide
          </button>
        )}
      </div>
    );
  };

  return (
    <div className="mx-auto w-full max-w-4xl">
      <h1 className="page-title">Connectors</h1>
      <p className="page-sub">
        Connect your apps once, then ask LocalBotz to use them. You choose
        what each one can do, and you can disconnect at any time.
      </p>
      {readOnly && (
        <p className="mt-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Read-only mode: you can look around, but connecting is turned off.
        </p>
      )}

      <div className="mt-5 flex flex-wrap items-center gap-3">
        <div className="relative min-w-56 flex-1">
          <span aria-hidden className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-gray-400">
            ⌕
          </span>
          <input
            className="input !pl-9"
            type="search"
            value={search}
            placeholder="Search connectors…"
            aria-label="Search connectors"
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div
          role="group"
          aria-label="Available or connected"
          className="flex rounded-full border border-gray-200 p-1 dark:border-slate-700"
        >
          {(
            [
              { value: "available", label: "Available" },
              { value: "connected", label: `Connected${connectedList.length ? ` (${connectedList.length})` : ""}` },
            ] as { value: Tab; label: string }[]
          ).map((t) => (
            <button
              key={t.value}
              type="button"
              aria-pressed={tab === t.value}
              onClick={() => setTab(t.value)}
              className={`rounded-full px-4 py-1.5 text-sm font-medium ${
                tab === t.value
                  ? "bg-teal-700 text-white"
                  : "text-gray-500 hover:text-gray-800 dark:hover:text-gray-100"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {tab === "available" && categories.length > 1 && (
        <div className="mt-4 flex flex-wrap gap-2">
          {["All", ...categories].map((cat) => (
            <button
              key={cat}
              type="button"
              aria-pressed={category === cat}
              onClick={() => setCategory(cat)}
              className={`rounded-full border px-3 py-1 text-sm ${
                category === cat
                  ? "border-teal-700 bg-teal-50 font-medium text-teal-700 dark:bg-teal-950 dark:text-teal-300"
                  : "border-gray-200 dark:border-slate-700"
              }`}
            >
              {cat}
            </button>
          ))}
        </div>
      )}

      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-800 dark:bg-teal-950 dark:text-teal-200">
          {notice}
        </p>
      )}
      {error && (
        <div className="mt-4 flex flex-wrap items-center gap-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">
          <span>{error}</span>
          <button
            type="button"
            className="btn-ghost !py-1 text-sm"
            onClick={() => void refresh(debouncedSearch, category)}
          >
            Try again
          </button>
        </div>
      )}

      {loading && connectors.length === 0 ? (
        <p className="page-sub mt-6">Loading connectors…</p>
      ) : tab === "connected" ? (
        connectedRows.length === 0 ? (
          <div className="card mt-6 text-center">
            <p className="font-medium">Nothing connected yet</p>
            <p className="mt-1 text-sm text-gray-500">
              {debouncedSearch
                ? "No connected connector matches your search."
                : "Connect an app from the Available tab and it will show up here."}
            </p>
            {!debouncedSearch && (
              <button type="button" className="btn-primary mt-4" onClick={() => setTab("available")}>
                See available connectors
              </button>
            )}
          </div>
        ) : (
          <div className="card mt-6 !p-0">{connectedRows.map(row)}</div>
        )
      ) : connectors.length === 0 && !error ? (
        <div className="card mt-6 text-center">
          <p className="font-medium">No connectors found</p>
          <p className="mt-1 text-sm text-gray-500">
            Try a different search{category !== "All" ? " or category" : ""}.
          </p>
        </div>
      ) : (
        <>
          {showFeatured && (
            <section className="mt-6" aria-label="Featured connectors">
              <h2 className="section-title">Featured</h2>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {featured.map((c) => {
                  const on = isConnected(c);
                  return (
                    <div key={c.id} className="card flex flex-col">
                      <div className="flex items-start justify-between gap-2">
                        <IconTile c={c} size="lg" />
                        {on && <span className="pill">● Connected</span>}
                        {!c.implemented && <span className="pill warn">Not ready yet</span>}
                      </div>
                      <h3 className="mt-3 font-semibold">{c.name}</h3>
                      <p className="mt-1 flex-1 text-sm text-gray-500">{c.description}</p>
                      {on ? (
                        <button
                          type="button"
                          className="btn-ghost mt-4 !py-1.5 text-sm"
                          onClick={() => setSelectedId(c.id)}
                        >
                          Manage
                        </button>
                      ) : c.implemented ? (
                        <button
                          type="button"
                          className="btn-primary mt-4 !py-1.5 text-sm"
                          disabled={readOnly}
                          onClick={() => setSelectedId(c.id)}
                        >
                          Connect
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn-ghost mt-4 !py-1.5 text-sm"
                          onClick={() => setGuideId(c.id)}
                        >
                          Setup guide
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {sections.map(({ category: cat, items }) => {
            const isOpen = expanded.has(cat) || !!debouncedSearch || category !== "All";
            const shown = isOpen ? items : items.slice(0, PREVIEW_ROWS);
            return (
              <section key={cat} className="mt-7" aria-label={`${cat} connectors`}>
                <div className="mb-2 flex items-center justify-between gap-3">
                  <h2 className="section-title !mb-0">
                    {cat} <span className="font-normal text-gray-400">({items.length})</span>
                  </h2>
                  {items.length > PREVIEW_ROWS && !debouncedSearch && category === "All" && (
                    <button
                      type="button"
                      className="text-sm font-medium text-teal-700 hover:underline dark:text-teal-300"
                      aria-expanded={expanded.has(cat)}
                      onClick={() =>
                        setExpanded((prev) => {
                          const next = new Set(prev);
                          if (next.has(cat)) next.delete(cat);
                          else next.add(cat);
                          return next;
                        })
                      }
                    >
                      {expanded.has(cat) ? "Show less" : "See all"}
                    </button>
                  )}
                </div>
                <div className="card !p-0">{shown.map(row)}</div>
              </section>
            );
          })}
        </>
      )}

      {selected && (
        <ConnectModal
          key={selected.id}
          c={selected}
          connected={connectedById.get(selected.id)}
          readOnly={readOnly}
          onClose={() => setSelectedId(null)}
          onGuide={() => setGuideId(selected.id)}
          onChanged={afterChange}
        />
      )}
      {guide && (
        <SetupGuide
          c={guide}
          readOnly={readOnly}
          onClose={() => setGuideId(null)}
          onConnect={() => {
            setGuideId(null);
            setSelectedId(guide.id);
          }}
        />
      )}
    </div>
  );
}
