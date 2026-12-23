import { useCallback, useEffect, useMemo, useState } from "react";
import {
  integrations, CATEGORIES, DEFAULT_EVENTS, MAPPING_TARGETS,
  eventLabel, fmtWhen, looksSecretKey,
  type CatalogField, type CatalogItem, type Connection,
  type CustomRestAuthType, type CustomRestResult, type Health,
  type SyncLogEntry, type TestResult, type WebhookIn, type WebhookOut,
} from "../lib/integrations";

/**
 * Integrations — connect LocalBotz to other apps (CRM, tools,
 * messaging), send/receive webhooks, and try a custom REST call.
 * Webginet Team original.
 *
 * Secrets are write-only here: password fields start blank, a saved
 * key is only ever shown as "key saved", and blank on edit means
 * "keep the saved key". The one exception is a new incoming
 * webhook's secret, shown once so it can be copied into the other
 * app, then discarded.
 */

type Tab = "catalog" | "out" | "in" | "rest";

const TABS: { id: Tab; label: string }[] = [
  { id: "catalog", label: "Catalog & connections" },
  { id: "out", label: "Webhooks out" },
  { id: "in", label: "Webhooks in" },
  { id: "rest", label: "Custom REST" },
];

function errText(e: unknown, fallback: string): string {
  const msg = e instanceof Error ? e.message : "";
  return msg || fallback;
}

function HealthPill({ health, status }: { health: Health; status: string }) {
  if (health === "ok") return <span className="pill">connected</span>;
  if (health === "error")
    return <span className="pill bad">{status || "problem"}</span>;
  if (health === "disabled") return <span className="pill warn">off</span>;
  return <span className="pill warn">{status || "not tested yet"}</span>;
}

function OkPill({ ok, label }: { ok: boolean | null; label?: string }) {
  if (ok === true) return <span className="pill">{label || "ok"}</span>;
  if (ok === false) return <span className="pill bad">{label || "failed"}</span>;
  return <span className="pill warn">{label || "unknown"}</span>;
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      className="btn-ghost !px-2 !py-1 text-xs"
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          window.setTimeout(() => setDone(false), 2000);
        }).catch(() => setDone(false));
      }}
    >
      {done ? "Copied" : label}
    </button>
  );
}

function StateBox({
  loading, error, empty, emptyText, onRetry,
}: {
  loading: boolean; error: string; empty: boolean;
  emptyText: string; onRetry: () => void;
}) {
  if (loading)
    return <p className="card text-sm" role="status">Loading…</p>;
  if (error)
    return (
      <div className="card space-y-2" role="alert">
        <p className="text-sm">{error}</p>
        <p className="text-xs" style={{ color: "var(--muted)" }}>
          Check the LocalBotz engine is running, then try again.
        </p>
        <button className="btn-ghost" onClick={onRetry}>Try again</button>
      </div>
    );
  if (empty)
    return (
      <p className="card text-sm" style={{ color: "var(--muted)" }}>{emptyText}</p>
    );
  return null;
}

function ResultBox({ result }: { result: TestResult }) {
  return (
    <div className="card space-y-1 !py-3" role="status">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <OkPill ok={result.ok} label={result.ok ? "worked" : "did not work"} />
        <span>{result.message}</span>
      </p>
      <p className="text-xs" style={{ color: "var(--muted)" }}>
        {result.statusCode !== null && <>HTTP {result.statusCode} · </>}
        {result.durationMs !== null && <>took {Math.round(result.durationMs)} ms</>}
      </p>
      {result.preview && (
        <pre className="overflow-x-auto whitespace-pre-wrap break-words text-xs">
          {result.preview}
        </pre>
      )}
    </div>
  );
}

/** Editable name/value rows (headers, query, field mapping). */
interface Row { name: string; value: string }
function RowsEditor({
  label, rows, onChange, readOnly, namePlaceholder, valuePlaceholder,
  secretValues, hint,
}: {
  label: string; rows: Row[]; onChange: (rows: Row[]) => void;
  readOnly: boolean; namePlaceholder: string; valuePlaceholder: string;
  secretValues?: boolean; hint?: string;
}) {
  const set = (i: number, patch: Partial<Row>) =>
    onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <div className="space-y-2">
      <span className="label">{label}</span>
      {rows.map((row, i) => (
        <div key={i} className="flex gap-2">
          <input
            className="input" value={row.name} disabled={readOnly}
            placeholder={namePlaceholder} aria-label={`${label} name ${i + 1}`}
            onChange={(e) => set(i, { name: e.target.value })}
          />
          <input
            className="input" value={row.value} disabled={readOnly}
            type={secretValues && looksSecretKey(row.name) ? "password" : "text"}
            autoComplete="off"
            placeholder={valuePlaceholder} aria-label={`${label} value ${i + 1}`}
            onChange={(e) => set(i, { value: e.target.value })}
          />
          <button
            className="btn-ghost shrink-0 !px-2" disabled={readOnly}
            aria-label={`Remove row ${i + 1}`}
            onClick={() => onChange(rows.filter((_, j) => j !== i))}
          >
            ✕
          </button>
        </div>
      ))}
      <button
        className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
        onClick={() => onChange([...rows, { name: "", value: "" }])}
      >
        Add a row
      </button>
      {hint && <p className="text-xs" style={{ color: "var(--muted)" }}>{hint}</p>}
    </div>
  );
}

function rowsToRecord(rows: Row[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const r of rows) if (r.name.trim()) out[r.name.trim()] = r.value;
  return out;
}

/** Fallback fields when the catalog sends none for an integration. */
const GENERIC_FIELDS: CatalogField[] = [
  {
    key: "base_url", label: "Address (base URL)", type: "url", secret: false,
    required: false, placeholder: "https://…", help: "", options: [],
    defaultValue: "",
  },
  {
    key: "api_key", label: "API key", type: "password", secret: true,
    required: false, placeholder: "", help: "", options: [], defaultValue: "",
  },
];

export default function Integrations({ readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<Tab>("catalog");
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [syncLog, setSyncLog] = useState<SyncLogEntry[]>([]);
  const [webhooksOut, setWebhooksOut] = useState<WebhookOut[]>([]);
  const [webhooksIn, setWebhooksIn] = useState<WebhookIn[]>([]);
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<Partial<Record<string, string>>>({});
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    // Load each part on its own: one failing endpoint should not
    // blank the whole page.
    const [cat, con, log, wOut, wIn] = await Promise.allSettled([
      integrations.catalog(),
      integrations.connections(),
      integrations.syncLog(),
      integrations.webhooksOut(),
      integrations.webhooksIn(),
    ]);
    const nextErrors: Partial<Record<string, string>> = {};
    if (cat.status === "fulfilled") setCatalog(cat.value);
    else nextErrors.catalog = errText(cat.reason, "Could not load the catalog.");
    if (con.status === "fulfilled") setConnections(con.value);
    else nextErrors.connections = errText(con.reason, "Could not load your connections.");
    if (log.status === "fulfilled") setSyncLog(log.value);
    else nextErrors.syncLog = errText(log.reason, "Could not load the sync log.");
    if (wOut.status === "fulfilled") setWebhooksOut(wOut.value);
    else nextErrors.out = errText(wOut.reason, "Could not load outgoing webhooks.");
    if (wIn.status === "fulfilled") setWebhooksIn(wIn.value);
    else nextErrors.in = errText(wIn.reason, "Could not load incoming webhooks.");
    setErrors(nextErrors);
    setLoading(false);
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  async function act(
    key: string,
    fn: () => Promise<string>,
    after?: () => void,
  ) {
    setBusy(key); setNotice("");
    try {
      setNotice(await fn());
      after?.();
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Something went wrong. Please try again."));
    } finally {
      setBusy("");
    }
  }

  const availableEvents = useMemo(() => {
    const ids = new Set(DEFAULT_EVENTS.map((e) => e.id));
    for (const c of catalog) for (const e of c.events) ids.add(e);
    for (const w of webhooksOut) for (const e of w.events) ids.add(e);
    return [...ids];
  }, [catalog, webhooksOut]);

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Integrations</h1>
          <p className="page-sub">
            Connect LocalBotz to your other apps. Keys you paste here are
            saved on this computer and are never shown back.
          </p>
        </div>
        <button className="btn-ghost" disabled={loading} onClick={() => void refresh()}>
          {loading ? "Loading…" : "Refresh"}
        </button>
      </header>

      {readOnly && (
        <p className="card !py-2 text-sm" role="status">
          Your licence is in read-only mode, so integrations can be seen
          but not changed, tested or synced.
        </p>
      )}
      {notice && (
        <p className="card !py-2 text-sm" role="status">{notice}</p>
      )}

      <nav className="flex flex-wrap gap-2" aria-label="Integration sections">
        {TABS.map((t) => (
          <button
            key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            aria-pressed={tab === t.id}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {tab === "catalog" && (
        <CatalogTab
          catalog={catalog} connections={connections} syncLog={syncLog}
          loading={loading} errors={errors} readOnly={readOnly}
          busy={busy} act={act} refresh={refresh} setNotice={setNotice}
        />
      )}
      {tab === "out" && (
        <WebhooksOutTab
          webhooks={webhooksOut} events={availableEvents}
          loading={loading} error={errors.out ?? ""} readOnly={readOnly}
          busy={busy} act={act} refresh={refresh} setNotice={setNotice}
        />
      )}
      {tab === "in" && (
        <WebhooksInTab
          webhooks={webhooksIn} loading={loading} error={errors.in ?? ""}
          readOnly={readOnly} busy={busy} act={act} refresh={refresh}
          setNotice={setNotice}
        />
      )}
      {tab === "rest" && (
        <CustomRestTab
          catalog={catalog} readOnly={readOnly} busy={busy}
          setBusy={setBusy} setNotice={setNotice} refresh={refresh}
        />
      )}
    </div>
  );
}

type Act = (
  key: string,
  fn: () => Promise<string>,
  after?: () => void,
) => Promise<void>;

// -- Catalog & connections ----------------------------------------------

function CatalogTab({
  catalog, connections, syncLog, loading, errors, readOnly, busy, act,
  refresh, setNotice,
}: {
  catalog: CatalogItem[]; connections: Connection[];
  syncLog: SyncLogEntry[]; loading: boolean;
  errors: Partial<Record<string, string>>; readOnly: boolean;
  busy: string; act: Act; refresh: () => Promise<void>;
  setNotice: (s: string) => void;
}) {
  const [category, setCategory] = useState("All");
  const [search, setSearch] = useState("");
  const [logFilter, setLogFilter] = useState("");
  const [testResults, setTestResults] = useState<Record<string, TestResult>>({});
  // Connect / edit form
  const [formItem, setFormItem] = useState<CatalogItem | null>(null);
  const [editing, setEditing] = useState<Connection | null>(null);
  const [formName, setFormName] = useState("");
  const [formEnabled, setFormEnabled] = useState(true);
  const [values, setValues] = useState<Record<string, string>>({});

  const categories = useMemo(() => {
    const present = new Set(catalog.map((c) => c.category));
    const ordered = CATEGORIES.filter((c) => present.has(c));
    const extra = [...present].filter(
      (c) => !(CATEGORIES as readonly string[]).includes(c),
    );
    return ["All", ...ordered, ...extra];
  }, [catalog]);

  const shown = catalog.filter(
    (c) =>
      (category === "All" || c.category === category) &&
      (c.name + " " + c.description).toLowerCase()
        .includes(search.trim().toLowerCase()),
  );

  const countFor = (item: CatalogItem) =>
    connections.filter((c) => c.providerId === item.id).length;

  function openConnect(item: CatalogItem, conn?: Connection) {
    setFormItem(item);
    setEditing(conn ?? null);
    setFormName(conn?.name ?? item.name);
    setFormEnabled(conn?.enabled ?? true);
    const start: Record<string, string> = {};
    for (const f of item.fields.length ? item.fields : GENERIC_FIELDS) {
      // Non-secret settings come back for editing; secrets never do.
      start[f.key] = f.secret
        ? ""
        : conn?.config[f.key] ?? f.defaultValue;
    }
    setValues(start);
    setNotice("");
  }

  function closeForm() {
    setFormItem(null); setEditing(null); setValues({}); // drop typed secrets
  }

  async function saveConnection() {
    if (!formItem) return;
    const fields = formItem.fields.length ? formItem.fields : GENERIC_FIELDS;
    if (!formName.trim()) { setNotice("Give this connection a name first."); return; }
    for (const f of fields) {
      const v = (values[f.key] ?? "").trim();
      // A required secret is only required when connecting; on edit,
      // blank means "keep the saved key".
      if (f.required && !v && !(editing && f.secret)) {
        setNotice(`Please fill in “${f.label}”.`);
        return;
      }
      if (f.type === "url" && v && !/^https?:\/\//i.test(v)) {
        setNotice(`“${f.label}” should start with https:// (or http://).`);
        return;
      }
    }
    const config: Record<string, string> = {};
    const secrets: Record<string, string> = {};
    for (const f of fields) {
      const v = values[f.key] ?? "";
      if (f.secret) { if (v.trim()) secrets[f.key] = v; }
      else config[f.key] = v.trim();
    }
    const input = {
      providerId: formItem.id, name: formName,
      config, secrets, enabled: formEnabled,
    };
    await act(
      "save-connection",
      async () => {
        if (editing) {
          await integrations.updateConnection(editing.id, input);
          return `“${formName.trim()}” saved.`;
        }
        await integrations.createConnection(input);
        return `Connected to ${formItem.name}. Use “Test” to check it works.`;
      },
      closeForm,
    );
  }

  async function runCheck(conn: Connection, kind: "test" | "sync") {
    setNotice("");
    try {
      const result = kind === "test"
        ? await integrations.testConnection(conn.id)
        : await integrations.syncConnection(conn.id);
      setTestResults((prev) => ({ ...prev, [conn.id]: result }));
      await refresh();
    } catch (e) {
      setTestResults((prev) => ({
        ...prev,
        [conn.id]: {
          ok: false, statusCode: null, durationMs: null, preview: "",
          message: errText(e, kind === "test" ? "Test failed." : "Sync failed."),
        },
      }));
    }
  }

  const shownLog = syncLog.filter(
    (e) => !logFilter || e.connectionId === logFilter,
  );

  return (
    <div className="space-y-4">
      {/* Your connections */}
      <section className="space-y-2">
        <h2 className="section-title">Your connections ({connections.length})</h2>
        <StateBox
          loading={loading} error={errors.connections ?? ""}
          empty={!loading && !errors.connections && connections.length === 0}
          emptyText="Nothing connected yet. Pick an app from the catalog below and press Connect."
          onRetry={() => void refresh()}
        />
        {connections.map((conn) => {
          const item = catalog.find((c) => c.id === conn.providerId);
          return (
            <article key={conn.id} className="card space-y-2 !py-3">
              <div className="flex flex-wrap items-start gap-3">
                <div className="min-w-48 flex-1">
                  <p className="font-semibold">
                    {conn.name}{" "}
                    <span className="pill">{item?.name ?? conn.providerId}</span>{" "}
                    <HealthPill health={conn.health} status={conn.status} />
                  </p>
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    Last sync: {fmtWhen(conn.lastSyncAt)} · Last test:{" "}
                    {fmtWhen(conn.lastTestAt)}
                    {conn.secretsPresent.length > 0
                      ? " · key saved"
                      : " · no key saved"}
                  </p>
                  {conn.lastError && (
                    <p className="text-sm text-red-600">{conn.lastError}</p>
                  )}
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    className="btn-ghost !py-1.5 text-sm"
                    disabled={readOnly || busy === conn.id}
                    onClick={() => void runCheck(conn, "test")}
                  >
                    Test
                  </button>
                  <button
                    className="btn-ghost !py-1.5 text-sm"
                    disabled={readOnly || busy === conn.id}
                    onClick={() => void runCheck(conn, "sync")}
                  >
                    Sync now
                  </button>
                  <button
                    className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                    onClick={() =>
                      openConnect(
                        item ?? {
                          id: conn.providerId, name: conn.name,
                          category: conn.category, description: "",
                          docsUrl: "", authType: "", fields: [],
                          events: [], connectedCount: null,
                        },
                        conn,
                      )}
                  >
                    Edit
                  </button>
                  <button
                    className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                    disabled={readOnly || busy === conn.id}
                    onClick={() => {
                      if (window.confirm(
                        `Disconnect “${conn.name}”? Its saved key will be removed from this computer.`,
                      ))
                        void act(conn.id, async () => {
                          await integrations.deleteConnection(conn.id);
                          return `Disconnected “${conn.name}”.`;
                        });
                    }}
                  >
                    Disconnect
                  </button>
                </div>
              </div>
              {testResults[conn.id] && <ResultBox result={testResults[conn.id]} />}
            </article>
          );
        })}
      </section>

      {/* Connect / edit form */}
      {formItem && (
        <section className="card space-y-3">
          <h2 className="section-title">
            {editing ? `Edit “${editing.name}”` : `Connect ${formItem.name}`}
          </h2>
          {formItem.description && (
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              {formItem.description}
            </p>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="conn-name">Name for this connection</label>
              <input
                id="conn-name" className="input" value={formName}
                disabled={readOnly}
                onChange={(e) => setFormName(e.target.value)}
              />
            </div>
            {(formItem.fields.length ? formItem.fields : GENERIC_FIELDS)
              .map((f) => (
                <div key={f.key}>
                  <label className="label" htmlFor={`conn-${f.key}`}>
                    {f.label}
                    {f.required && !editing ? " *" : ""}
                    {f.secret && editing &&
                      editing.secretsPresent.length > 0 && (
                        <> <span className="pill">key saved</span></>
                      )}
                  </label>
                  {f.type === "select" ? (
                    <select
                      id={`conn-${f.key}`} className="input"
                      value={values[f.key] ?? ""} disabled={readOnly}
                      onChange={(e) =>
                        setValues({ ...values, [f.key]: e.target.value })}
                    >
                      <option value="">Choose…</option>
                      {f.options.map((o) => (
                        <option key={o.value} value={o.value}>{o.label}</option>
                      ))}
                    </select>
                  ) : f.type === "boolean" ? (
                    <label className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox" disabled={readOnly}
                        checked={values[f.key] === "true"}
                        onChange={(e) => setValues({
                          ...values, [f.key]: e.target.checked ? "true" : "false",
                        })}
                      />
                      Yes
                    </label>
                  ) : f.type === "textarea" ? (
                    <textarea
                      id={`conn-${f.key}`} className="input" rows={3}
                      value={values[f.key] ?? ""} disabled={readOnly}
                      placeholder={f.placeholder}
                      onChange={(e) =>
                        setValues({ ...values, [f.key]: e.target.value })}
                    />
                  ) : (
                    <input
                      id={`conn-${f.key}`} className="input"
                      type={f.secret ? "password" : f.type === "number" ? "number" : "text"}
                      autoComplete="off"
                      value={values[f.key] ?? ""} disabled={readOnly}
                      placeholder={
                        f.secret && editing
                          ? "Leave blank to keep the saved key"
                          : f.placeholder
                      }
                      onChange={(e) =>
                        setValues({ ...values, [f.key]: e.target.value })}
                    />
                  )}
                  <p className="mt-1 text-xs" style={{ color: "var(--muted)" }}>
                    {f.secret
                      ? "Saved on this computer only, and never shown back."
                      : f.help}
                  </p>
                </div>
              ))}
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox" checked={formEnabled} disabled={readOnly}
              onChange={(e) => setFormEnabled(e.target.checked)}
            />
            Connection is on
          </label>
          <div className="flex gap-2">
            <button
              className="btn-primary"
              disabled={readOnly || busy === "save-connection"}
              onClick={() => void saveConnection()}
            >
              {busy === "save-connection"
                ? "Saving…"
                : editing ? "Save connection" : "Connect"}
            </button>
            <button className="btn-ghost" onClick={closeForm}>Cancel</button>
          </div>
        </section>
      )}

      {/* Catalog */}
      <section className="space-y-3">
        <h2 className="section-title">Catalog</h2>
        <div className="flex flex-wrap items-center gap-2">
          {categories.map((c) => (
            <button
              key={c}
              className={category === c ? "btn-primary !py-1.5 text-sm" : "btn-ghost !py-1.5 text-sm"}
              aria-pressed={category === c}
              onClick={() => setCategory(c)}
            >
              {c}
            </button>
          ))}
          <input
            className="input min-w-48 flex-1" value={search}
            placeholder="Search integrations…" aria-label="Search integrations"
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <StateBox
          loading={loading} error={errors.catalog ?? ""}
          empty={!loading && !errors.catalog && shown.length === 0}
          emptyText={
            catalog.length === 0
              ? "The catalog is empty right now. You can still use webhooks and Custom REST."
              : "No integrations match that search."
          }
          onRetry={() => void refresh()}
        />
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {shown.map((item) => {
            const count = countFor(item) || item.connectedCount || 0;
            return (
              <article key={item.id} className="card flex flex-col gap-2">
                <p className="font-semibold">
                  {item.name} <span className="pill">{item.category}</span>
                  {count > 0 && (
                    <> <span className="pill">{count} connected</span></>
                  )}
                </p>
                <p className="flex-1 text-sm" style={{ color: "var(--muted)" }}>
                  {item.description || "Connect this app to LocalBotz."}
                </p>
                {item.authType && (
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    Sign-in: {item.authType}
                  </p>
                )}
                <div className="flex flex-wrap gap-2">
                  <button
                    className="btn-primary !py-1.5 text-sm" disabled={readOnly}
                    onClick={() => openConnect(item)}
                  >
                    {count > 0 ? "Connect another" : "Connect"}
                  </button>
                  {item.docsUrl && (
                    <a
                      className="btn-ghost !py-1.5 text-sm"
                      href={item.docsUrl} target="_blank" rel="noreferrer"
                    >
                      Help / docs
                    </a>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </section>

      {/* Sync log */}
      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="section-title">Sync log</h2>
          {connections.length > 0 && (
            <select
              className="input !w-auto" value={logFilter}
              aria-label="Show sync log for"
              onChange={(e) => setLogFilter(e.target.value)}
            >
              <option value="">All connections</option>
              {connections.map((c) => (
                <option key={c.id} value={c.id}>{c.name}</option>
              ))}
            </select>
          )}
        </div>
        <StateBox
          loading={loading} error={errors.syncLog ?? ""}
          empty={!loading && !errors.syncLog && shownLog.length === 0}
          emptyText="No syncs yet. When a connection syncs, it will show here."
          onRetry={() => void refresh()}
        />
        {shownLog.slice(0, 50).map((entry, i) => (
          <article
            key={entry.id || i}
            className="card flex flex-wrap items-start gap-3 !py-2"
          >
            <OkPill ok={entry.ok} label={entry.status || undefined} />
            <div className="min-w-48 flex-1">
              <p className="text-sm">
                <strong>{entry.connectionName || "Connection"}</strong>
                {" · "}{eventLabel(entry.action)}
                {entry.count !== null && <> · {entry.count} item(s)</>}
              </p>
              {entry.message && (
                <p className="text-sm" style={{ color: "var(--muted)" }}>
                  {entry.message}
                </p>
              )}
            </div>
            <span className="text-xs" style={{ color: "var(--muted)" }}>
              {fmtWhen(entry.at)}
            </span>
          </article>
        ))}
      </section>
    </div>
  );
}

// -- Webhooks out ---------------------------------------------------------

function WebhooksOutTab({
  webhooks, events, loading, error, readOnly, busy, act, refresh, setNotice,
}: {
  webhooks: WebhookOut[]; events: string[]; loading: boolean;
  error: string; readOnly: boolean; busy: string; act: Act;
  refresh: () => Promise<void>; setNotice: (s: string) => void;
}) {
  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState<WebhookOut | null>(null);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [secret, setSecret] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [pingResults, setPingResults] = useState<Record<string, TestResult>>({});

  function openForm(w?: WebhookOut) {
    setEditing(w ?? null);
    setName(w?.name ?? "");
    setUrl(w?.url ?? "");
    setEnabled(w?.enabled ?? true);
    setSecret("");
    setPicked(w?.events ?? []);
    setShowForm(true);
    setNotice("");
  }
  function closeForm() {
    setShowForm(false); setEditing(null); setSecret("");
  }

  async function save() {
    if (!name.trim()) { setNotice("Give the webhook a name first."); return; }
    if (!/^https?:\/\//i.test(url.trim())) {
      setNotice("The address should start with https:// (or http://).");
      return;
    }
    if (picked.length === 0) {
      setNotice("Tick at least one event to send.");
      return;
    }
    const input = { name, url, events: picked, enabled, secret };
    await act(
      "save-webhook-out",
      async () => {
        if (editing) {
          await integrations.updateWebhookOut(editing.id, input);
          return `Webhook “${name.trim()}” saved.`;
        }
        await integrations.createWebhookOut(input);
        return `Webhook “${name.trim()}” added. Use “Send test ping” to check it.`;
      },
      closeForm,
    );
  }

  async function ping(w: WebhookOut) {
    setNotice("");
    try {
      const result = await integrations.testWebhookOut(w.id);
      setPingResults((prev) => ({ ...prev, [w.id]: result }));
      await refresh();
    } catch (e) {
      setPingResults((prev) => ({
        ...prev,
        [w.id]: {
          ok: false, statusCode: null, durationMs: null, preview: "",
          message: errText(e, "Test ping failed."),
        },
      }));
    }
  }

  return (
    <div className="space-y-4">
      <section className="card space-y-2">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="section-title">Webhooks out</h2>
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              When something happens in LocalBotz, we send a small message
              to another app's address. Good for tools like Zapier, Make
              or your own server.
            </p>
          </div>
          <button
            className="btn-primary" disabled={readOnly}
            onClick={() => (showForm ? closeForm() : openForm())}
          >
            {showForm ? "Close" : "Add a webhook"}
          </button>
        </div>
      </section>

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">
            {editing ? `Edit “${editing.name}”` : "Add a webhook"}
          </h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="wo-name">Name</label>
              <input
                id="wo-name" className="input" value={name} disabled={readOnly}
                placeholder="e.g. Send paid invoices to accounts"
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="wo-url">Address to send to (URL)</label>
              <input
                id="wo-url" className="input" value={url} disabled={readOnly}
                placeholder="https://…"
                onChange={(e) => setUrl(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="wo-secret">
                Signing secret (optional)
                {editing?.secretPresent && <> <span className="pill">saved</span></>}
              </label>
              <input
                id="wo-secret" className="input" type="password"
                autoComplete="off" value={secret} disabled={readOnly}
                placeholder={
                  editing?.secretPresent
                    ? "Leave blank to keep the saved secret"
                    : "The other app uses this to check messages are really from you"
                }
                onChange={(e) => setSecret(e.target.value)}
              />
            </div>
          </div>
          <div>
            <span className="label">Send these events</span>
            <div className="grid gap-1 sm:grid-cols-2 lg:grid-cols-3">
              {events.map((id) => (
                <label key={id} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox" disabled={readOnly}
                    checked={picked.includes(id)}
                    onChange={(e) =>
                      setPicked(e.target.checked
                        ? [...picked, id]
                        : picked.filter((x) => x !== id))}
                  />
                  {eventLabel(id)}
                </label>
              ))}
            </div>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox" checked={enabled} disabled={readOnly}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            Webhook is on
          </label>
          <div className="flex gap-2">
            <button
              className="btn-primary"
              disabled={readOnly || busy === "save-webhook-out"}
              onClick={() => void save()}
            >
              {busy === "save-webhook-out" ? "Saving…" : editing ? "Save webhook" : "Add webhook"}
            </button>
            <button className="btn-ghost" onClick={closeForm}>Cancel</button>
          </div>
        </section>
      )}

      <StateBox
        loading={loading} error={error}
        empty={!loading && !error && webhooks.length === 0}
        emptyText="No outgoing webhooks yet. Add one above to send events to another app."
        onRetry={() => void refresh()}
      />
      {webhooks.map((w) => (
        <article key={w.id} className="card space-y-2 !py-3">
          <div className="flex flex-wrap items-start gap-3">
            <div className="min-w-48 flex-1">
              <p className="font-semibold">
                {w.name}{" "}
                {w.enabled
                  ? <span className="pill">on</span>
                  : <span className="pill warn">off</span>}{" "}
                {w.secretPresent && <span className="pill">signed</span>}
              </p>
              <p className="break-all text-xs" style={{ color: "var(--muted)" }}>
                {w.url}
              </p>
              <p className="text-xs" style={{ color: "var(--muted)" }}>
                Events: {w.events.map(eventLabel).join(", ") || "none"} ·
                Last sent: {fmtWhen(w.lastDeliveryAt)}
                {w.lastStatus ? ` · ${w.lastStatus}` : ""}
              </p>
              {w.lastError && <p className="text-sm text-red-600">{w.lastError}</p>}
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                onClick={() => void ping(w)}
              >
                Send test ping
              </button>
              <button
                className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                onClick={() => openForm(w)}
              >
                Edit
              </button>
              <button
                className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                disabled={readOnly || busy === w.id}
                onClick={() => {
                  if (window.confirm(`Delete the webhook “${w.name}”?`))
                    void act(w.id, async () => {
                      await integrations.deleteWebhookOut(w.id);
                      return `Webhook “${w.name}” deleted.`;
                    });
                }}
              >
                Delete
              </button>
            </div>
          </div>
          {pingResults[w.id] && <ResultBox result={pingResults[w.id]} />}
          <div>
            <h3 className="text-sm font-semibold">Delivery log</h3>
            {w.deliveries.length === 0 ? (
              <p className="text-sm" style={{ color: "var(--muted)" }}>
                Nothing sent yet. A test ping will show here.
              </p>
            ) : (
              w.deliveries.slice(0, 20).map((d, i) => (
                <p
                  key={d.id || i}
                  className="flex flex-wrap items-center gap-2 py-1 text-sm"
                >
                  <OkPill ok={d.ok} label={d.status || undefined} />
                  <span>{eventLabel(d.event)}</span>
                  {d.statusCode !== null && <span>HTTP {d.statusCode}</span>}
                  {d.message && (
                    <span style={{ color: "var(--muted)" }}>{d.message}</span>
                  )}
                  <span className="text-xs" style={{ color: "var(--muted)" }}>
                    {fmtWhen(d.at)}
                  </span>
                </p>
              ))
            )}
          </div>
        </article>
      ))}
    </div>
  );
}

// -- Webhooks in ----------------------------------------------------------

function WebhooksInTab({
  webhooks, loading, error, readOnly, busy, act, refresh, setNotice,
}: {
  webhooks: WebhookIn[]; loading: boolean; error: string;
  readOnly: boolean; busy: string; act: Act;
  refresh: () => Promise<void>; setNotice: (s: string) => void;
}) {
  const [showForm, setShowForm] = useState(false);
  const [editing, setEditing] = useState<WebhookIn | null>(null);
  const [name, setName] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [target, setTarget] = useState(MAPPING_TARGETS[0].id);
  const [rows, setRows] = useState<Row[]>([{ name: "", value: "" }]);
  // Shown once after create, then thrown away. Never loaded from a list.
  const [created, setCreated] = useState<
    { name: string; secret: string; url: string } | null
  >(null);

  function openForm(w?: WebhookIn) {
    setEditing(w ?? null);
    setName(w?.name ?? "");
    setEnabled(w?.enabled ?? true);
    setTarget(w?.mapping.target ?? MAPPING_TARGETS[0].id);
    const fields = Object.entries(w?.mapping.fields ?? {})
      .map(([from, to]) => ({ name: from, value: to }));
    setRows(fields.length ? fields : [{ name: "", value: "" }]);
    setShowForm(true);
    setNotice("");
  }
  function closeForm() {
    setShowForm(false); setEditing(null);
  }

  async function save() {
    if (!name.trim()) { setNotice("Give the webhook a name first."); return; }
    const input = {
      name, enabled,
      mapping: { target, fields: rowsToRecord(rows) },
    };
    if (editing) {
      await act(
        "save-webhook-in",
        async () => {
          await integrations.updateWebhookIn(editing.id, input);
          return `Webhook “${name.trim()}” saved. Its secret stays the same.`;
        },
        closeForm,
      );
      return;
    }
    // Create is handled here (not via act) so the one-time secret can
    // be shown before the list refreshes without it.
    setNotice("");
    try {
      const made = await integrations.createWebhookIn(input);
      closeForm();
      setCreated({
        name: made.webhook.name || name.trim(),
        secret: made.secret,
        url: made.webhook.url,
      });
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not create the webhook."));
    }
  }

  const targetHint = MAPPING_TARGETS.find((t) => t.id === target)?.hint;

  return (
    <div className="space-y-4">
      <section className="card space-y-2">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="section-title">Webhooks in</h2>
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              Other apps can send messages <em>into</em> LocalBotz — for
              example a website form creating a task or a lead here.
            </p>
          </div>
          <button
            className="btn-primary" disabled={readOnly}
            onClick={() => (showForm ? closeForm() : openForm())}
          >
            {showForm ? "Close" : "Add a webhook"}
          </button>
        </div>
        <p className="text-sm" role="note">
          <span className="pill warn">Please read</span>{" "}
          LocalBotz runs on this computer, so an incoming webhook can
          normally only be reached by apps on your own network (LAN) —
          not from the public internet. Do not open this computer's
          ports to the internet to “fix” that: anyone who finds the
          address and secret could create tasks or leads in your
          LocalBotz. Keep the secret private, like a password.
        </p>
      </section>

      {created && (
        <section className="card space-y-2" role="alert">
          <h2 className="section-title">
            “{created.name}” is ready — copy its secret now
          </h2>
          <p className="text-sm">
            This secret is shown <strong>only once</strong>. Paste it into
            the app that will send messages. If you lose it, delete this
            webhook and make a new one.
          </p>
          {created.url && (
            <p className="flex flex-wrap items-center gap-2 text-sm">
              <span>Address to call:</span>
              <code className="break-all">{created.url}</code>
              <CopyButton text={created.url} label="Copy address" />
            </p>
          )}
          {created.secret ? (
            <p className="flex flex-wrap items-center gap-2 text-sm">
              <span>Secret:</span>
              <code className="break-all">{created.secret}</code>
              <CopyButton text={created.secret} label="Copy secret" />
            </p>
          ) : (
            <p className="text-sm">
              The engine did not return a secret. Check the webhook in the
              list below before using it.
            </p>
          )}
          <button className="btn-primary" onClick={() => setCreated(null)}>
            I have copied it — hide the secret
          </button>
        </section>
      )}

      {showForm && (
        <section className="card space-y-3">
          <h2 className="section-title">
            {editing ? `Edit “${editing.name}”` : "Add an incoming webhook"}
          </h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="wi-name">Name</label>
              <input
                id="wi-name" className="input" value={name} disabled={readOnly}
                placeholder="e.g. Website enquiry form"
                onChange={(e) => setName(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="wi-target">
                When a message arrives…
              </label>
              <select
                id="wi-target" className="input" value={target}
                disabled={readOnly}
                onChange={(e) => setTarget(e.target.value)}
              >
                {MAPPING_TARGETS.map((t) => (
                  <option key={t.id} value={t.id}>{t.label}</option>
                ))}
                {!MAPPING_TARGETS.some((t) => t.id === target) && (
                  <option value={target}>{eventLabel(target)}</option>
                )}
              </select>
              {targetHint && (
                <p className="mt-1 text-xs" style={{ color: "var(--muted)" }}>
                  {targetHint}
                </p>
              )}
            </div>
          </div>
          <RowsEditor
            label="Field mapping — incoming field → LocalBotz field"
            rows={rows} onChange={setRows} readOnly={readOnly}
            namePlaceholder="Incoming, e.g. customer_name"
            valuePlaceholder="LocalBotz, e.g. client"
            hint="Example: the form sends “customer_name” and LocalBotz saves it as “client”. Leave rows empty to keep field names as they are."
          />
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox" checked={enabled} disabled={readOnly}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            Webhook is on
          </label>
          {editing && (
            <p className="text-xs" style={{ color: "var(--muted)" }}>
              Editing does not change the secret, and the secret cannot be
              shown again. To get a new secret, delete this webhook and
              make a new one.
            </p>
          )}
          <div className="flex gap-2">
            <button
              className="btn-primary"
              disabled={readOnly || busy === "save-webhook-in"}
              onClick={() => void save()}
            >
              {busy === "save-webhook-in"
                ? "Saving…"
                : editing ? "Save webhook" : "Create webhook"}
            </button>
            <button className="btn-ghost" onClick={closeForm}>Cancel</button>
          </div>
        </section>
      )}

      <StateBox
        loading={loading} error={error}
        empty={!loading && !error && webhooks.length === 0}
        emptyText="No incoming webhooks yet. Add one above so another app on your network can send messages in."
        onRetry={() => void refresh()}
      />
      {webhooks.map((w) => (
        <article key={w.id} className="card space-y-2 !py-3">
          <div className="flex flex-wrap items-start gap-3">
            <div className="min-w-48 flex-1">
              <p className="font-semibold">
                {w.name}{" "}
                {w.enabled
                  ? <span className="pill">on</span>
                  : <span className="pill warn">off</span>}
              </p>
              <p className="text-xs" style={{ color: "var(--muted)" }}>
                {MAPPING_TARGETS.find((t) => t.id === w.mapping.target)?.label
                  ?? eventLabel(w.mapping.target)}
                {" · "}Last received: {fmtWhen(w.lastReceivedAt)}
                {w.receivedCount !== null && <> · {w.receivedCount} received</>}
                {w.lastStatus ? ` · ${w.lastStatus}` : ""}
              </p>
              {w.url && (
                <p className="flex flex-wrap items-center gap-2 text-xs">
                  <code className="break-all">{w.url}</code>
                  <CopyButton text={w.url} label="Copy address" />
                </p>
              )}
              {Object.keys(w.mapping.fields).length > 0 && (
                <p className="text-xs" style={{ color: "var(--muted)" }}>
                  Mapping:{" "}
                  {Object.entries(w.mapping.fields)
                    .map(([from, to]) => `${from} → ${to}`)
                    .join(", ")}
                </p>
              )}
              {w.lastError && <p className="text-sm text-red-600">{w.lastError}</p>}
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                onClick={() => openForm(w)}
              >
                Edit
              </button>
              <button
                className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                disabled={readOnly || busy === w.id}
                onClick={() => {
                  if (window.confirm(
                    `Delete the webhook “${w.name}”? Apps using its secret will stop working.`,
                  ))
                    void act(w.id, async () => {
                      await integrations.deleteWebhookIn(w.id);
                      return `Webhook “${w.name}” deleted.`;
                    });
                }}
              >
                Delete
              </button>
            </div>
          </div>
        </article>
      ))}
    </div>
  );
}

// -- Custom REST ----------------------------------------------------------

const METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"];

function CustomRestTab({
  catalog, readOnly, busy, setBusy, setNotice, refresh,
}: {
  catalog: CatalogItem[]; readOnly: boolean; busy: string;
  setBusy: (s: string) => void; setNotice: (s: string) => void;
  refresh: () => Promise<void>;
}) {
  const [name, setName] = useState("");
  const [method, setMethod] = useState("GET");
  const [url, setUrl] = useState("");
  const [headers, setHeaders] = useState<Row[]>([]);
  const [query, setQuery] = useState<Row[]>([]);
  const [bodyText, setBodyText] = useState("");
  const [authType, setAuthType] = useState<CustomRestAuthType>("none");
  const [authToken, setAuthToken] = useState("");
  const [authUsername, setAuthUsername] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authHeaderName, setAuthHeaderName] = useState("X-API-Key");
  const [result, setResult] = useState<CustomRestResult | null>(null);

  // Offer "save as a connection" only when the catalog has a custom
  // REST entry to save it under.
  const customItem = catalog.find((c) => /custom/.test(c.id.toLowerCase()));

  function validate(): string {
    if (!/^https?:\/\//i.test(url.trim()))
      return "The address should start with https:// (or http://).";
    if (bodyText.trim()) {
      try { JSON.parse(bodyText); }
      catch {
        if (bodyText.trim().startsWith("{") || bodyText.trim().startsWith("["))
          return "The body looks like JSON but is not valid JSON. Check commas and quotes.";
      }
    }
    return "";
  }

  async function test() {
    const problem = validate();
    if (problem) { setNotice(problem); return; }
    setBusy("custom-rest"); setNotice(""); setResult(null);
    try {
      setResult(await integrations.testCustomRest({
        name, method, url,
        headers: rowsToRecord(headers), query: rowsToRecord(query),
        bodyText, authType, authToken, authUsername, authPassword,
        authHeaderName,
      }));
    } catch (e) {
      setResult({
        ok: false, statusCode: null, durationMs: null, preview: "",
        headers: {}, bodyPreview: "",
        message: errText(e, "The request could not be sent."),
      });
    } finally {
      setBusy("");
    }
  }

  async function saveAsConnection() {
    if (!customItem) return;
    const problem = validate();
    if (problem) { setNotice(problem); return; }
    if (!name.trim()) { setNotice("Give it a name first, then save."); return; }
    setBusy("custom-rest-save"); setNotice("");
    try {
      // Headers may hold keys, so they go in the secret store as one
      // value; only the plain settings land in config.
      const secrets: Record<string, string> = {};
      const headerRecord = rowsToRecord(headers);
      if (Object.keys(headerRecord).length)
        secrets.headers = JSON.stringify(headerRecord);
      if (authToken) secrets.auth_token = authToken;
      if (authPassword) secrets.auth_password = authPassword;
      await integrations.createConnection({
        providerId: customItem.id, name, enabled: true,
        config: {
          method, url: url.trim(),
          query: JSON.stringify(rowsToRecord(query)),
          body: bodyText, auth_type: authType,
          auth_username: authUsername, auth_header_name: authHeaderName,
        },
        secrets,
      });
      setAuthToken(""); setAuthPassword("");
      setNotice(`Saved as connection “${name.trim()}”. Find it under Catalog & connections.`);
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not save the connection."));
    } finally {
      setBusy("");
    }
  }

  return (
    <div className="space-y-4">
      <section className="card space-y-3">
        <div>
          <h2 className="section-title">Custom REST</h2>
          <p className="text-sm" style={{ color: "var(--muted)" }}>
            Build a request to any app's API and try it. “Send test”
            sends a <strong>real</strong> request, so use a test address
            first if the other app has one. Keys typed here are used for
            the test only and are not saved — unless you save it as a
            connection below.
          </p>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="rest-name">Name (optional)</label>
            <input
              id="rest-name" className="input" value={name} disabled={readOnly}
              placeholder="e.g. My shop — list orders"
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="flex gap-2">
            <div className="w-32 shrink-0">
              <label className="label" htmlFor="rest-method">Method</label>
              <select
                id="rest-method" className="input" value={method}
                disabled={readOnly}
                onChange={(e) => setMethod(e.target.value)}
              >
                {METHODS.map((m) => <option key={m}>{m}</option>)}
              </select>
            </div>
            <div className="flex-1">
              <label className="label" htmlFor="rest-url">Address (URL)</label>
              <input
                id="rest-url" className="input" value={url} disabled={readOnly}
                placeholder="https://api.example.com/orders"
                onChange={(e) => setUrl(e.target.value)}
              />
            </div>
          </div>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label className="label" htmlFor="rest-auth">Sign-in (auth)</label>
            <select
              id="rest-auth" className="input" value={authType}
              disabled={readOnly}
              onChange={(e) => setAuthType(e.target.value as CustomRestAuthType)}
            >
              <option value="none">None</option>
              <option value="bearer">Bearer token</option>
              <option value="api_key">API key in a header</option>
              <option value="basic">Username and password</option>
            </select>
          </div>
          {(authType === "bearer" || authType === "api_key") && (
            <div>
              <label className="label" htmlFor="rest-token">
                {authType === "bearer" ? "Token" : "API key"}
              </label>
              <input
                id="rest-token" className="input" type="password"
                autoComplete="off" value={authToken} disabled={readOnly}
                placeholder="Paste it here — it is not shown back or saved"
                onChange={(e) => setAuthToken(e.target.value)}
              />
            </div>
          )}
          {authType === "api_key" && (
            <div>
              <label className="label" htmlFor="rest-auth-header">Header name</label>
              <input
                id="rest-auth-header" className="input" value={authHeaderName}
                disabled={readOnly}
                onChange={(e) => setAuthHeaderName(e.target.value)}
              />
            </div>
          )}
          {authType === "basic" && (
            <>
              <div>
                <label className="label" htmlFor="rest-user">Username</label>
                <input
                  id="rest-user" className="input" value={authUsername}
                  disabled={readOnly} autoComplete="off"
                  onChange={(e) => setAuthUsername(e.target.value)}
                />
              </div>
              <div>
                <label className="label" htmlFor="rest-pass">Password</label>
                <input
                  id="rest-pass" className="input" type="password"
                  autoComplete="off" value={authPassword} disabled={readOnly}
                  onChange={(e) => setAuthPassword(e.target.value)}
                />
              </div>
            </>
          )}
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <RowsEditor
            label="Headers" rows={headers} onChange={setHeaders}
            readOnly={readOnly} secretValues
            namePlaceholder="e.g. Accept"
            valuePlaceholder="e.g. application/json"
            hint="Values for headers like Authorization are hidden as you type."
          />
          <RowsEditor
            label="Query parameters (added to the address)"
            rows={query} onChange={setQuery} readOnly={readOnly}
            namePlaceholder="e.g. limit" valuePlaceholder="e.g. 20"
          />
        </div>

        <div>
          <label className="label" htmlFor="rest-body">
            Body (JSON or plain text, optional)
          </label>
          <textarea
            id="rest-body" className="input" rows={5} value={bodyText}
            disabled={readOnly} spellCheck={false}
            placeholder={'{\n  "title": "Hello"\n}'}
            style={{ fontFamily: "var(--font-code)" }}
            onChange={(e) => setBodyText(e.target.value)}
          />
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            className="btn-primary"
            disabled={readOnly || busy === "custom-rest"}
            onClick={() => void test()}
          >
            {busy === "custom-rest" ? "Sending…" : "Send test request"}
          </button>
          {customItem && (
            <button
              className="btn-ghost"
              disabled={readOnly || busy === "custom-rest-save"}
              onClick={() => void saveAsConnection()}
            >
              {busy === "custom-rest-save"
                ? "Saving…"
                : `Save as a connection (${customItem.name})`}
            </button>
          )}
        </div>
      </section>

      {result && (
        <section className="space-y-2">
          <h2 className="section-title">Result</h2>
          <ResultBox result={result} />
          {Object.keys(result.headers).length > 0 && (
            <div className="card !py-3">
              <h3 className="text-sm font-semibold">Response headers</h3>
              {Object.entries(result.headers).map(([k, v]) => (
                <p key={k} className="break-all text-xs">
                  <strong>{k}:</strong> {v}
                </p>
              ))}
            </div>
          )}
          {result.bodyPreview && (
            <div className="card !py-3">
              <h3 className="text-sm font-semibold">Response body (preview)</h3>
              <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words text-xs">
                {result.bodyPreview}
              </pre>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
