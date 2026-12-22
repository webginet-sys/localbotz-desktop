import { useCallback, useEffect, useRef, useState } from "react";
import { Segmented } from "./common";
import {
  VAULT_PERMISSIONS,
  domainOf,
  expiryState,
  maskLast4,
  permissionLabel,
  vault,
  type VaultAuditEntry,
  type VaultEntry,
  type VaultKind,
  type VaultPermission,
  type VaultStatus,
} from "../../lib/vault";

/**
 * Secure credentials store — Settings page.
 *
 * Screenshot pattern: title + "Securely store passwords for your
 * agent to use.", an Add button, a Passwords section (domain +
 * masked username, chevron to expand) and an API keys section
 * (provider + masked last 4).
 *
 * Safety rules on this page:
 * - A saved password / key is never shown in a list or a form.
 * - Showing one always asks for the passphrase again (re-auth),
 *   then hides it by itself after 15 seconds.
 * - Copying warns that the clipboard is cleared after 30 seconds.
 * - Locking the store clears anything secret from this page.
 * - In read-only mode (no active license) nothing can be changed,
 *   but the owner can still unlock, look, and lock again.
 *
 * Integration: render from Settings.tsx, e.g.
 *   {page === "credentials" && <SecureCredentials readOnly={readOnly} />}
 * with a matching entry in SETTINGS_PAGES_MORE (lib/nav.ts).
 */

const REVEAL_SECONDS = 15;
const CLIPBOARD_CLEAR_SECONDS = 30;

interface FormState {
  editingId: string | null;
  kind: VaultKind;
  site: string;
  provider: string;
  username: string;
  /** False when we only know the masked username (edit keeps it). */
  usernameKnown: boolean;
  password: string;
  showPassword: boolean;
  notes: string;
  permission: VaultPermission;
  /** yyyy-mm-dd, or "" for no expiry. */
  expires: string;
}

const EMPTY_FORM: FormState = {
  editingId: null,
  kind: "password",
  site: "",
  provider: "",
  username: "",
  usernameKnown: true,
  password: "",
  showPassword: false,
  notes: "",
  permission: "ask",
  expires: "",
};

function fmtDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString();
}

function fmtTime(iso: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function humanAction(action: string): string {
  const s = action.replace(/[_-]+/g, " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : "Activity";
}

export default function SecureCredentials({
  readOnly = false,
}: {
  readOnly?: boolean;
}) {
  const [status, setStatus] = useState<VaultStatus | null>(null);
  const [entries, setEntries] = useState<VaultEntry[]>([]);
  const [audit, setAudit] = useState<VaultAuditEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [form, setForm] = useState<FormState | null>(null);

  // Unlock / re-auth modal. purpose "reveal" unlocks, then reveals.
  const [authFor, setAuthFor] = useState<
    { purpose: "unlock" } | { purpose: "reveal"; entry: VaultEntry } | null
  >(null);
  const [passphrase, setPassphrase] = useState("");

  // The one secret on screen, with its auto-hide countdown.
  const [revealed, setRevealed] = useState<{
    entry: VaultEntry;
    secret: string;
    secondsLeft: number;
  } | null>(null);
  const [copied, setCopied] = useState(false);
  const clipboardTimer = useRef<number | null>(null);

  // Import / backup panels.
  const [csv, setCsv] = useState({ content: "", filename: "", confirmed: false });
  const [backup, setBackup] = useState({ content: "", filename: "", passphrase: "" });

  const locked = status?.locked ?? true;
  const canWrite = !readOnly && !locked;

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const s = await vault.status();
      setStatus(s);
      setError("");
      const [list, log] = await Promise.allSettled([vault.list(), vault.audit()]);
      if (list.status === "fulfilled") setEntries(list.value);
      else if (!s.locked) setError((list.reason as Error).message);
      else setEntries([]);
      if (log.status === "fulfilled") setAudit(log.value);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const hideRevealed = useCallback(() => {
    setRevealed(null);
    setCopied(false);
  }, []);

  // Auto-hide the revealed secret after 15 seconds.
  useEffect(() => {
    if (!revealed) return;
    if (revealed.secondsLeft <= 0) {
      hideRevealed();
      return;
    }
    const t = window.setTimeout(
      () =>
        setRevealed((r) => (r ? { ...r, secondsLeft: r.secondsLeft - 1 } : r)),
      1000,
    );
    return () => window.clearTimeout(t);
  }, [revealed, hideRevealed]);

  // Clear timers / secrets when the page goes away.
  useEffect(
    () => () => {
      if (clipboardTimer.current) window.clearTimeout(clipboardTimer.current);
    },
    [],
  );

  const fail = (e: unknown) => setError((e as Error).message);

  /* ---------------- lock / unlock / reveal ---------------- */

  const openUnlock = () => {
    setPassphrase("");
    setAuthFor({ purpose: "unlock" });
  };

  const openReveal = (entry: VaultEntry) => {
    hideRevealed();
    setPassphrase("");
    setAuthFor({ purpose: "reveal", entry });
  };

  const submitAuth = async () => {
    if (!authFor || !passphrase) return;
    setBusy("auth");
    setError("");
    setNotice("");
    try {
      const s = await vault.unlock(passphrase);
      setStatus({ ...s, locked: false });
      if (authFor.purpose === "reveal") {
        const secret = await vault.reveal(authFor.entry.id);
        setRevealed({ entry: authFor.entry, secret, secondsLeft: REVEAL_SECONDS });
      } else {
        setNotice(
          status && !status.configured
            ? "Passphrase saved. The store is unlocked."
            : "Store unlocked.",
        );
      }
      setAuthFor(null);
      void refresh();
    } catch (e) {
      fail(e);
    } finally {
      setPassphrase("");
      setBusy("");
    }
  };

  const lockNow = async () => {
    setBusy("lock");
    setError("");
    hideRevealed();
    setForm(null); // the form may hold a typed password
    try {
      const s = await vault.lock();
      setStatus({ ...s, locked: true });
      setNotice("Store locked. The agent cannot use your credentials now.");
      void refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const copySecret = async () => {
    if (!revealed) return;
    const secret = revealed.secret;
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
      if (clipboardTimer.current) window.clearTimeout(clipboardTimer.current);
      // Clear the clipboard after 30s, but only if it still holds
      // this secret (never wipe something copied afterwards).
      clipboardTimer.current = window.setTimeout(() => {
        void (async () => {
          try {
            if ((await navigator.clipboard.readText()) === secret) {
              await navigator.clipboard.writeText("");
            }
          } catch {
            /* clipboard read not allowed here; leave it to the user */
          }
        })();
      }, CLIPBOARD_CLEAR_SECONDS * 1000);
    } catch {
      setError("Copy did not work. You can select the text and copy it yourself.");
    }
  };

  /* ---------------- add / edit / delete ---------------- */

  const openAdd = () => {
    if (locked) {
      openUnlock();
      return;
    }
    setNotice("");
    setForm({ ...EMPTY_FORM });
  };

  const openEdit = (entry: VaultEntry) => {
    setNotice("");
    setForm({
      editingId: entry.id,
      kind: entry.kind,
      site: entry.site,
      provider: entry.provider,
      username: entry.username,
      usernameKnown: entry.username !== "",
      password: "",
      showPassword: false,
      notes: entry.notes,
      permission: entry.permission,
      expires: entry.expiresAt ? entry.expiresAt.slice(0, 10) : "",
    });
  };

  const generatePassword = async () => {
    setBusy("generate");
    setError("");
    try {
      const password = await vault.generate();
      setForm((f) => (f ? { ...f, password, showPassword: true } : f));
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const saveForm = async () => {
    if (!form) return;
    const isKey = form.kind === "api_key";
    if (isKey && !form.provider.trim()) {
      setError("Please type the provider name, for example OpenAI.");
      return;
    }
    if (!isKey && !form.site.trim()) {
      setError("Please type the website, for example example.com.");
      return;
    }
    if (!form.editingId && !form.password) {
      setError(isKey ? "Please paste the API key." : "Please type a password.");
      return;
    }
    if (!form.editingId && !isKey && !form.username.trim()) {
      setError("Please type the username for this website.");
      return;
    }
    setBusy("save");
    setError("");
    try {
      const input = {
        kind: form.kind,
        site: form.site,
        provider: form.provider,
        username: form.username,
        password: form.password,
        notes: form.notes,
        permission: form.permission,
        expiresAt: form.expires || null,
      };
      if (form.editingId) {
        await vault.update(form.editingId, input);
        setNotice("Saved. Your changes are in the store.");
      } else {
        await vault.create(input);
        setNotice(isKey ? "API key saved." : "Password saved.");
      }
      setForm(null); // also drops the typed password from memory
      await refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const deleteEntry = async (entry: VaultEntry) => {
    setBusy(entry.id);
    setError("");
    try {
      await vault.delete(entry.id);
      setConfirmDeleteId(null);
      if (expandedId === entry.id) setExpandedId(null);
      setNotice("Deleted from the store.");
      await refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  /* ---------------- import / export ---------------- */

  const readFile = async (
    file: File | undefined,
    apply: (content: string, filename: string) => void,
  ) => {
    if (!file) return;
    try {
      apply(await file.text(), file.name);
    } catch {
      setError("That file could not be read.");
    }
  };

  const importCsv = async () => {
    setBusy("import-csv");
    setError("");
    try {
      const r = await vault.importCsv(csv.content);
      setCsv({ content: "", filename: "", confirmed: false });
      setNotice(
        r.message ||
          `Import done.${r.imported !== null ? ` ${r.imported} saved.` : ""}` +
            `${r.skipped !== null ? ` ${r.skipped} skipped.` : ""}` +
            " Now delete the CSV file — it is not encrypted.",
      );
      if (r.errors.length) setError(r.errors.join(" "));
      await refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const exportBackup = async () => {
    setBusy("export");
    setError("");
    try {
      const { filename, content } = await vault.exportEncrypted();
      const url = URL.createObjectURL(
        new Blob([content], { type: "application/json" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      setNotice(
        "Encrypted backup downloaded. Keep it safe — you need your passphrase to open it.",
      );
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const importBackup = async () => {
    setBusy("import-backup");
    setError("");
    try {
      const r = await vault.importEncrypted(
        backup.content,
        backup.passphrase || undefined,
      );
      setBackup({ content: "", filename: "", passphrase: "" });
      setNotice(
        r.message ||
          `Backup imported.${r.imported !== null ? ` ${r.imported} saved.` : ""}`,
      );
      if (r.errors.length) setError(r.errors.join(" "));
      await refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  /* ---------------- rendering ---------------- */

  const passwords = entries.filter((e) => e.kind === "password");
  const apiKeys = entries.filter((e) => e.kind === "api_key");

  const entryCard = (entry: VaultEntry) => {
    const expanded = expandedId === entry.id;
    const expiry = expiryState(entry.expiresAt);
    const title =
      entry.kind === "api_key"
        ? entry.provider || domainOf(entry.site) || "API key"
        : domainOf(entry.site) || entry.provider || "Website";
    const sub =
      entry.kind === "api_key"
        ? maskLast4(entry.last4)
        : entry.usernameMasked || "username hidden";
    return (
      <div key={entry.id} className="card !p-0 overflow-hidden">
        <button
          type="button"
          className="flex w-full items-center gap-3 px-4 py-3 text-left"
          aria-expanded={expanded}
          onClick={() => {
            setExpandedId(expanded ? null : entry.id);
            setConfirmDeleteId(null);
          }}
        >
          <span aria-hidden>{entry.kind === "api_key" ? "🔑" : "🌐"}</span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-semibold">{title}</span>
            <span className="block truncate text-xs text-gray-500">{sub}</span>
          </span>
          {expiry === "expired" && <span className="pill bad">Expired</span>}
          {expiry === "soon" && <span className="pill warn">Expires soon</span>}
          <span className="pill">{permissionLabel(entry.permission)}</span>
          <span
            aria-hidden
            className={`text-gray-400 transition-transform ${expanded ? "rotate-90" : ""}`}
          >
            ›
          </span>
        </button>
        {expanded && (
          <div className="space-y-2 border-t border-gray-200 px-4 py-3 text-sm dark:border-slate-700">
            {entry.kind === "password" && entry.site && (
              <div>
                <span className="text-gray-500">Website: </span>
                {entry.site}
              </div>
            )}
            <div>
              <span className="text-gray-500">
                {entry.kind === "api_key" ? "Key: " : "Username: "}
              </span>
              {sub}
              <span className="text-gray-500">
                {" "}
                — the {entry.kind === "api_key" ? "key" : "password"} itself is
                never shown here.
              </span>
            </div>
            <div>
              <span className="text-gray-500">Agent permission: </span>
              {permissionLabel(entry.permission)}
            </div>
            {entry.expiresAt && (
              <div>
                <span className="text-gray-500">Expires: </span>
                {fmtDate(entry.expiresAt)}
                {expiry === "expired" && " (already expired)"}
              </div>
            )}
            {entry.notes && (
              <div>
                <span className="text-gray-500">Notes: </span>
                {entry.notes}
              </div>
            )}
            {(entry.createdAt || entry.updatedAt) && (
              <div className="text-xs text-gray-500">
                {entry.createdAt && `Saved ${fmtDate(entry.createdAt)}`}
                {entry.updatedAt && ` · Changed ${fmtDate(entry.updatedAt)}`}
              </div>
            )}
            <div className="flex flex-wrap gap-2 pt-1">
              <button
                type="button"
                className="btn-ghost !py-1 text-sm"
                onClick={() => openReveal(entry)}
              >
                {entry.kind === "api_key" ? "Show key" : "Show password"}
              </button>
              <button
                type="button"
                className="btn-ghost !py-1 text-sm"
                disabled={!canWrite}
                title={
                  readOnly
                    ? "Read-only mode"
                    : locked
                      ? "Unlock the store first"
                      : undefined
                }
                onClick={() => openEdit(entry)}
              >
                Edit
              </button>
              {confirmDeleteId === entry.id ? (
                <>
                  <button
                    type="button"
                    className="btn-primary !py-1 text-sm"
                    disabled={!canWrite || busy === entry.id}
                    onClick={() => void deleteEntry(entry)}
                  >
                    {busy === entry.id ? "Deleting…" : "Yes, delete it"}
                  </button>
                  <button
                    type="button"
                    className="btn-ghost !py-1 text-sm"
                    onClick={() => setConfirmDeleteId(null)}
                  >
                    Keep it
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="btn-ghost !py-1 text-sm"
                  disabled={!canWrite}
                  onClick={() => setConfirmDeleteId(entry.id)}
                >
                  Delete
                </button>
              )}
            </div>
          </div>
        )}
      </div>
    );
  };

  const sectionList = (
    title: string,
    list: VaultEntry[],
    emptyText: string,
  ) => (
    <section>
      <h2 className="section-title">
        {title}
        {list.length > 0 && (
          <span className="ml-2 font-normal text-gray-500">({list.length})</span>
        )}
      </h2>
      {list.length === 0 ? (
        <div className="card text-sm text-gray-500">{emptyText}</div>
      ) : (
        <div className="space-y-2">{list.map(entryCard)}</div>
      )}
    </section>
  );

  return (
    <div className="mx-auto max-w-3xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Secure credentials store</h1>
          <p className="page-sub">
            Securely store passwords for your agent to use.
          </p>
        </div>
        <button
          type="button"
          className="btn-primary"
          disabled={readOnly}
          title={readOnly ? "Read-only mode" : undefined}
          onClick={openAdd}
        >
          + Add
        </button>
      </div>

      <div className="mt-6 space-y-4">
        {readOnly && (
          <div className="card text-sm">
            Read-only mode: you can unlock and look at your credentials, but
            you cannot add or change anything.
          </div>
        )}
        {error && (
          <div className="card text-sm" role="alert">
            <span className="pill bad mr-2">Problem</span>
            {error}
          </div>
        )}
        {notice && (
          <div className="card text-sm" role="status">
            {notice}
          </div>
        )}

        {/* Lock state */}
        <div className="card flex flex-wrap items-center justify-between gap-3">
          <div className="text-sm">
            <div className="font-semibold">
              {loading && !status
                ? "Checking the store…"
                : locked
                  ? "🔒 Store is locked"
                  : "🔓 Store is unlocked"}
            </div>
            <div className="text-gray-500">
              {status && !status.configured
                ? "First time here: set a passphrase to protect your passwords. Do not forget it — nobody can recover it for you."
                : locked
                  ? "Your passwords stay encrypted. The agent cannot use them while the store is locked."
                  : "The agent can use credentials you allowed. Lock the store when you finish."}
              {status?.autoLockMinutes
                ? ` It locks itself after ${status.autoLockMinutes} minutes of no use.`
                : ""}
            </div>
          </div>
          {locked ? (
            <button
              type="button"
              className="btn-primary shrink-0"
              disabled={busy === "auth"}
              onClick={openUnlock}
            >
              {status && !status.configured ? "Set passphrase" : "Unlock"}
            </button>
          ) : (
            <button
              type="button"
              className="btn-ghost shrink-0"
              disabled={busy === "lock"}
              onClick={() => void lockNow()}
            >
              {busy === "lock" ? "Locking…" : "Lock now"}
            </button>
          )}
        </div>

        {/* Add / Edit form */}
        {form && (
          <div className="card space-y-3">
            <h2 className="section-title !mb-0">
              {form.editingId
                ? form.kind === "api_key"
                  ? "Edit API key"
                  : "Edit password"
                : "Add to the store"}
            </h2>
            {!form.editingId && (
              <Segmented
                label="What are you saving?"
                value={form.kind}
                options={[
                  { value: "password", label: "Website password" },
                  { value: "api_key", label: "API key" },
                ]}
                onChange={(kind) => setForm({ ...form, kind })}
              />
            )}
            {form.kind === "password" ? (
              <div>
                <label className="label" htmlFor="vault-site">
                  Website
                </label>
                <input
                  id="vault-site"
                  className="input"
                  value={form.site}
                  onChange={(e) => setForm({ ...form, site: e.target.value })}
                  placeholder="example.com"
                  autoComplete="off"
                />
              </div>
            ) : (
              <div>
                <label className="label" htmlFor="vault-provider">
                  Provider
                </label>
                <input
                  id="vault-provider"
                  className="input"
                  value={form.provider}
                  onChange={(e) => setForm({ ...form, provider: e.target.value })}
                  placeholder="For example: OpenAI"
                  autoComplete="off"
                />
              </div>
            )}
            <div>
              <label className="label" htmlFor="vault-username">
                Username{form.kind === "api_key" ? " (optional)" : ""}
              </label>
              <input
                id="vault-username"
                className="input"
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.target.value })}
                placeholder={
                  form.editingId && !form.usernameKnown
                    ? "Leave empty to keep the saved username"
                    : "Your username or email for this site"
                }
                autoComplete="off"
              />
            </div>
            <div>
              <label className="label" htmlFor="vault-password">
                {form.kind === "api_key" ? "API key" : "Password"}
              </label>
              <div className="flex gap-2">
                <input
                  id="vault-password"
                  className="input"
                  type={form.showPassword ? "text" : "password"}
                  value={form.password}
                  onChange={(e) => setForm({ ...form, password: e.target.value })}
                  placeholder={
                    form.editingId
                      ? "Leave empty to keep the saved one"
                      : form.kind === "api_key"
                        ? "Paste the key here"
                        : "Type the password"
                  }
                  autoComplete="new-password"
                />
                <button
                  type="button"
                  className="btn-ghost shrink-0 text-sm"
                  aria-label={form.showPassword ? "Hide password" : "Show password"}
                  onClick={() =>
                    setForm({ ...form, showPassword: !form.showPassword })
                  }
                >
                  {form.showPassword ? "Hide" : "Show"}
                </button>
                {form.kind === "password" && (
                  <button
                    type="button"
                    className="btn-ghost shrink-0 text-sm"
                    disabled={busy === "generate"}
                    onClick={() => void generatePassword()}
                  >
                    {busy === "generate" ? "Making…" : "Generate"}
                  </button>
                )}
              </div>
              <p className="mt-1 text-xs text-gray-500">
                It is encrypted before it is saved, and it is never shown
                again in a list.
              </p>
            </div>
            <div>
              <label className="label" htmlFor="vault-notes">
                Notes (optional)
              </label>
              <textarea
                id="vault-notes"
                className="input"
                rows={2}
                value={form.notes}
                onChange={(e) => setForm({ ...form, notes: e.target.value })}
                placeholder="Anything you want to remember. Do not write the password here."
              />
            </div>
            <div>
              <span className="label">Can the agent use it?</span>
              <Segmented
                label="Agent permission"
                value={form.permission}
                options={VAULT_PERMISSIONS.map((p) => ({
                  value: p.value,
                  label: p.label,
                }))}
                onChange={(permission) => setForm({ ...form, permission })}
              />
              <p className="mt-1 text-xs text-gray-500">
                {VAULT_PERMISSIONS.find((p) => p.value === form.permission)?.hint}
              </p>
            </div>
            <div>
              <label className="label" htmlFor="vault-expires">
                Expiry date (optional)
              </label>
              <input
                id="vault-expires"
                className="input !w-auto"
                type="date"
                value={form.expires}
                onChange={(e) => setForm({ ...form, expires: e.target.value })}
              />
              <p className="mt-1 text-xs text-gray-500">
                After this date the agent must not use it, and we remind you
                to change it.
              </p>
            </div>
            <div className="flex gap-2 pt-1">
              <button
                type="button"
                className="btn-primary text-sm"
                disabled={!canWrite || busy === "save"}
                onClick={() => void saveForm()}
              >
                {busy === "save" ? "Saving…" : "Save"}
              </button>
              <button
                type="button"
                className="btn-ghost text-sm"
                onClick={() => setForm(null)}
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {loading && entries.length === 0 ? (
          <div className="card text-sm text-gray-500">Loading your credentials…</div>
        ) : (
          <>
            {sectionList(
              "Passwords",
              passwords,
              locked
                ? "Unlock the store to see your saved passwords."
                : "No passwords saved yet. Press Add to save your first one.",
            )}
            {sectionList(
              "API keys",
              apiKeys,
              locked
                ? "Unlock the store to see your saved API keys."
                : "No API keys saved yet. Press Add, then choose API key.",
            )}
          </>
        )}

        {/* Import CSV */}
        <section className="card space-y-3">
          <h2 className="section-title !mb-0">Import from CSV</h2>
          <div className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">
            ⚠ A CSV file is <strong>not encrypted</strong>. Anyone who gets
            the file can read every password in it. Import it here, then
            delete the CSV file from your computer.
          </div>
          <div>
            <label className="label" htmlFor="vault-csv-file">
              Choose a CSV file (for example, exported from your browser)
            </label>
            <input
              id="vault-csv-file"
              type="file"
              accept=".csv,text/csv,text/plain"
              disabled={!canWrite}
              onChange={(e) =>
                void readFile(e.target.files?.[0], (content, filename) =>
                  setCsv({ content, filename, confirmed: false }),
                )
              }
            />
            {csv.filename && (
              <p className="mt-1 text-xs text-gray-500">
                Ready: {csv.filename}. The file contents are not shown here.
              </p>
            )}
          </div>
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={csv.confirmed}
              disabled={!canWrite || !csv.content}
              onChange={(e) => setCsv({ ...csv, confirmed: e.target.checked })}
            />
            <span>
              I understand the CSV file is not encrypted, and I will delete
              it after importing.
            </span>
          </label>
          <button
            type="button"
            className="btn-primary text-sm"
            disabled={!canWrite || !csv.content || !csv.confirmed || busy === "import-csv"}
            onClick={() => void importCsv()}
          >
            {busy === "import-csv" ? "Importing…" : "Import passwords"}
          </button>
          {locked && (
            <p className="text-xs text-gray-500">Unlock the store first.</p>
          )}
        </section>

        {/* Encrypted backup */}
        <section className="card space-y-3">
          <h2 className="section-title !mb-0">Encrypted backup</h2>
          <p className="text-sm text-gray-500">
            Save a backup file that only your passphrase can open. Use it to
            move your credentials to another computer, or keep it somewhere
            safe in case this computer breaks.
          </p>
          <button
            type="button"
            className="btn-ghost text-sm"
            disabled={locked || busy === "export"}
            title={locked ? "Unlock the store first" : undefined}
            onClick={() => void exportBackup()}
          >
            {busy === "export" ? "Making backup…" : "Export encrypted backup"}
          </button>
          <div className="space-y-2 border-t border-gray-200 pt-3 dark:border-slate-700">
            <label className="label" htmlFor="vault-backup-file">
              Import an encrypted backup
            </label>
            <input
              id="vault-backup-file"
              type="file"
              accept=".json,application/json,text/plain"
              disabled={!canWrite}
              onChange={(e) =>
                void readFile(e.target.files?.[0], (content, filename) =>
                  setBackup((b) => ({ ...b, content, filename })),
                )
              }
            />
            {backup.filename && (
              <p className="text-xs text-gray-500">Ready: {backup.filename}</p>
            )}
            <div>
              <label className="label" htmlFor="vault-backup-pass">
                Backup passphrase (only if it is different from this store)
              </label>
              <input
                id="vault-backup-pass"
                className="input"
                type="password"
                value={backup.passphrase}
                onChange={(e) =>
                  setBackup({ ...backup, passphrase: e.target.value })
                }
                autoComplete="current-password"
              />
            </div>
            <button
              type="button"
              className="btn-primary text-sm"
              disabled={!canWrite || !backup.content || busy === "import-backup"}
              onClick={() => void importBackup()}
            >
              {busy === "import-backup" ? "Importing…" : "Import backup"}
            </button>
          </div>
        </section>

        {/* Audit log */}
        <section className="card">
          <div className="flex items-center justify-between gap-3">
            <h2 className="section-title !mb-0">Activity log</h2>
            <button
              type="button"
              className="btn-ghost !py-1 text-sm"
              onClick={() => void refresh()}
            >
              Refresh
            </button>
          </div>
          <p className="mt-1 text-xs text-gray-500">
            Every unlock, view, and agent use is written here, so you can
            check what happened.
          </p>
          {audit.length === 0 ? (
            <p className="mt-3 text-sm text-gray-500">
              Nothing yet. Activity will appear here.
            </p>
          ) : (
            <ul className="mt-3 max-h-72 space-y-2 overflow-y-auto text-sm">
              {audit.map((a) => (
                <li
                  key={a.id}
                  className="flex flex-wrap items-baseline gap-x-2 border-b border-gray-100 pb-2 last:border-0 dark:border-slate-800"
                >
                  <span className="font-medium">{humanAction(a.action)}</span>
                  {a.label && <span>{a.label}</span>}
                  {a.actor && <span className="text-gray-500">by {a.actor}</span>}
                  {a.ok === false && <span className="pill bad">Refused</span>}
                  {a.detail && <span className="text-gray-500">{a.detail}</span>}
                  {a.time && (
                    <span className="ml-auto text-xs text-gray-400">
                      {fmtTime(a.time)}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* Unlock / re-auth modal */}
      {authFor && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          role="dialog"
          aria-modal="true"
          aria-label={
            authFor.purpose === "reveal" ? "Confirm it is you" : "Unlock the store"
          }
        >
          <div className="card w-full max-w-md space-y-3">
            <h2 className="section-title !mb-0">
              {authFor.purpose === "reveal"
                ? "Confirm it is you"
                : status && !status.configured
                  ? "Set your passphrase"
                  : "Unlock the store"}
            </h2>
            <p className="text-sm text-gray-500">
              {authFor.purpose === "reveal"
                ? `Type your passphrase to see the ${
                    authFor.entry.kind === "api_key" ? "key" : "password"
                  } for ${
                    authFor.entry.kind === "api_key"
                      ? authFor.entry.provider || "this provider"
                      : domainOf(authFor.entry.site) || "this website"
                  }. It hides again after ${REVEAL_SECONDS} seconds.`
                : status && !status.configured
                  ? "Choose a long passphrase you will remember. It protects every password in the store, and nobody can recover it if you forget it."
                  : "Type your passphrase to unlock your credentials."}
            </p>
            {error && (
              <p className="text-sm" role="alert">
                <span className="pill bad mr-2">Problem</span>
                {error}
              </p>
            )}
            <div>
              <label className="label" htmlFor="vault-passphrase">
                Passphrase
              </label>
              <input
                id="vault-passphrase"
                className="input"
                type="password"
                value={passphrase}
                autoFocus
                autoComplete={
                  status && !status.configured ? "new-password" : "current-password"
                }
                onChange={(e) => setPassphrase(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void submitAuth();
                  if (e.key === "Escape") {
                    setAuthFor(null);
                    setPassphrase("");
                  }
                }}
              />
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                className="btn-primary text-sm"
                disabled={!passphrase || busy === "auth"}
                onClick={() => void submitAuth()}
              >
                {busy === "auth"
                  ? "Checking…"
                  : authFor.purpose === "reveal"
                    ? "Show it"
                    : status && !status.configured
                      ? "Save passphrase and unlock"
                      : "Unlock"}
              </button>
              <button
                type="button"
                className="btn-ghost text-sm"
                onClick={() => {
                  setAuthFor(null);
                  setPassphrase("");
                }}
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Revealed secret modal — auto-hides after 15 seconds */}
      {revealed && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          role="dialog"
          aria-modal="true"
          aria-label={
            revealed.entry.kind === "api_key" ? "Your API key" : "Your password"
          }
        >
          <div className="card w-full max-w-md space-y-3">
            <h2 className="section-title !mb-0">
              {revealed.entry.kind === "api_key"
                ? `Key for ${revealed.entry.provider || "provider"}`
                : `Password for ${domainOf(revealed.entry.site) || "website"}`}
            </h2>
            <div className="break-all rounded-lg bg-gray-50 p-3 font-mono text-sm dark:bg-slate-800">
              {revealed.secret}
            </div>
            <div>
              <div
                className="h-1.5 overflow-hidden rounded-full bg-gray-200 dark:bg-slate-700"
                aria-hidden
              >
                <div
                  className="h-full bg-amber-500 transition-all duration-1000 ease-linear"
                  style={{
                    width: `${(revealed.secondsLeft / REVEAL_SECONDS) * 100}%`,
                  }}
                />
              </div>
              <p className="mt-1 text-xs text-gray-500" role="timer">
                Hiding in {revealed.secondsLeft}{" "}
                {revealed.secondsLeft === 1 ? "second" : "seconds"}.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-primary text-sm"
                onClick={() => void copySecret()}
              >
                {copied ? "Copied ✓" : "Copy"}
              </button>
              <button
                type="button"
                className="btn-ghost text-sm"
                onClick={hideRevealed}
              >
                Hide now
              </button>
            </div>
            <p className="text-xs text-gray-500">
              Copy puts it on your clipboard. We clear the clipboard after{" "}
              {CLIPBOARD_CLEAR_SECONDS} seconds if it still holds this{" "}
              {revealed.entry.kind === "api_key" ? "key" : "password"} — still,
              only paste it where you trust.
            </p>
          </div>
        </div>
      )}
    </div>
  );
}
