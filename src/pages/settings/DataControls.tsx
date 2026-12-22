import { useCallback, useEffect, useRef, useState } from "react";
import { CardRow, Page, Toggle } from "./common";
import {
  DEFAULT_DATA_CONTROL_SETTINGS,
  RESET_SCOPES,
  dataControls,
  formatBytes,
  openGuide,
  type DataControlSettings,
  type DataControlStatus,
  type ResetScope,
  type RetentionDays,
  type StorageSummary,
} from "../../lib/dataControls";
import { base64ToBlob, downloadBlob, downloadText } from "../../lib/multiagent";

/**
 * Settings > Data Controls — privacy, import/export, storage,
 * how long things are kept, and reset.
 *
 * Screenshot pattern: a "Your privacy is important" card with a
 * Learn more link (opens the Guide), a share-anonymous-usage
 * toggle that is off by default, import memory from a file,
 * export your information (with an encrypted, password option),
 * storage bars, retention choices, and a red Reset LocalBotz
 * section where you pick what to delete and type RESET.
 *
 * Honest note kept on the page: LocalBotz sends no usage data
 * today, so the toggle only saves the user's choice on this
 * computer. Nothing is sent.
 */

const RETENTION_OPTIONS: { value: string; label: string }[] = [
  { value: "", label: "Keep forever" },
  { value: "30", label: "Delete after 30 days" },
  { value: "90", label: "Delete after 90 days" },
  { value: "180", label: "Delete after 180 days" },
  { value: "365", label: "Delete after 1 year" },
  { value: "730", label: "Delete after 2 years" },
];

const BAR_COLORS = [
  "bg-teal-600",
  "bg-sky-600",
  "bg-amber-500",
  "bg-violet-500",
  "bg-rose-500",
  "bg-slate-400",
];

const MAX_IMPORT_BYTES = 10 * 1024 * 1024;

function retentionValue(days: RetentionDays): string {
  return days === null ? "" : String(days);
}

function parseRetention(value: string): RetentionDays {
  const n = Number(value);
  return value && Number.isFinite(n) && n > 0 ? n : null;
}

function formatWhen(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export default function DataControls({
  readOnly = false,
  onOpenGuide,
}: {
  readOnly?: boolean;
  /** Optional: open the Guide. Defaults to the app-wide
   * "localbotz-open-view" event with detail "guide". */
  onOpenGuide?: () => void;
}) {
  const [status, setStatus] = useState<DataControlStatus | null>(null);
  const [settings, setSettings] = useState<DataControlSettings>(
    DEFAULT_DATA_CONTROL_SETTINGS,
  );
  const [saved, setSaved] = useState<DataControlSettings>(
    DEFAULT_DATA_CONTROL_SETTINGS,
  );
  const [storage, setStorage] = useState<StorageSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [storageError, setStorageError] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Import memory
  const [importFile, setImportFile] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);

  // Export
  const [encrypted, setEncrypted] = useState(false);
  const [exportPw, setExportPw] = useState("");
  const [exportPw2, setExportPw2] = useState("");

  // Reset
  const [scope, setScope] = useState<ResetScope>("chats");
  const [backupFirst, setBackupFirst] = useState(true);
  const [confirmText, setConfirmText] = useState("");

  const applyStatus = useCallback((next: DataControlStatus) => {
    setStatus(next);
    setSettings(next.settings);
    setSaved(next.settings);
  }, []);

  const refreshStorage = useCallback(async () => {
    try {
      setStorage(await dataControls.getStorage());
      setStorageError("");
    } catch (e) {
      setStorageError((e as Error).message);
    }
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      applyStatus(await dataControls.getStatus());
      setLoadError("");
    } catch (e) {
      setLoadError((e as Error).message);
    } finally {
      setLoading(false);
    }
    void refreshStorage();
  }, [applyStatus, refreshStorage]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const fail = (e: unknown) => setError((e as Error).message);

  /** Save the whole settings object; roll back the form on failure. */
  const saveSettings = async (next: DataControlSettings, done: string) => {
    setBusy("settings");
    setError("");
    setNotice("");
    setSettings(next);
    try {
      const reported = await dataControls.saveSettings(next);
      // Trust what the sidecar reports back; if it echoed nothing
      // useful, the normaliser falls back to defaults, so only
      // adopt its settings when they match what we just sent or
      // the share choice came back as sent.
      if (
        reported.settings.shareAnonymousUsage === next.shareAnonymousUsage &&
        reported.settings.chatsRetentionDays === next.chatsRetentionDays &&
        reported.settings.memoryRetentionDays === next.memoryRetentionDays &&
        reported.settings.logsRetentionDays === next.logsRetentionDays
      ) {
        applyStatus(reported);
      } else {
        setSaved(next);
      }
      setNotice(done);
    } catch (e) {
      setSettings(saved);
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const retentionDirty =
    settings.chatsRetentionDays !== saved.chatsRetentionDays ||
    settings.memoryRetentionDays !== saved.memoryRetentionDays ||
    settings.logsRetentionDays !== saved.logsRetentionDays;

  const doImport = async () => {
    setError("");
    setNotice("");
    if (!importFile) {
      setError("Choose a memory file first.");
      return;
    }
    if (importFile.size > MAX_IMPORT_BYTES) {
      setError("That file is too big. Memory files can be up to 10 MB.");
      return;
    }
    setBusy("import");
    try {
      const content = await importFile.text();
      const r = await dataControls.importMemory(importFile.name, content);
      const parts: string[] = [];
      if (r.imported !== null) {
        parts.push(
          `Added ${r.imported} ${r.imported === 1 ? "memory" : "memories"}.`,
        );
      }
      if (r.skipped !== null && r.skipped > 0) {
        parts.push(`Skipped ${r.skipped} (already known or not readable).`);
      }
      setNotice(
        r.message || parts.join(" ") || "Memory imported from your file.",
      );
      setImportFile(null);
      if (fileInput.current) fileInput.current.value = "";
      void refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const doExport = async () => {
    setError("");
    setNotice("");
    if (encrypted && exportPw.length < 8) {
      setError("Use an export password of at least 8 characters.");
      return;
    }
    if (encrypted && exportPw !== exportPw2) {
      setError("The two passwords do not match.");
      return;
    }
    setBusy("export");
    try {
      const r = await dataControls.exportData(encrypted, exportPw);
      if (r.contentB64) {
        downloadBlob(r.filename, base64ToBlob(r.contentB64));
      } else if (r.content) {
        downloadText(r.filename, r.content, "application/json");
      }
      setExportPw("");
      setExportPw2("");
      const where = r.contentB64 || r.content
        ? `Downloaded “${r.filename}”.`
        : r.path
          ? `Saved to ${r.path}.`
          : "Export finished.";
      setNotice(
        [
          where,
          r.encrypted
            ? "It is locked with your password. Keep the password safe — without it, nobody can open the file."
            : "This file is not locked. Anyone who gets it can read it, so keep it somewhere safe.",
          r.warning,
          r.message,
        ]
          .filter(Boolean)
          .join(" "),
      );
      void refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const doReset = async () => {
    setError("");
    setNotice("");
    if (confirmText !== "RESET") {
      setError("Type RESET to confirm.");
      return;
    }
    setBusy("reset");
    try {
      const r = await dataControls.reset(scope, confirmText, backupFirst);
      if (r.backupContentB64) {
        downloadBlob(
          r.backup || "localbotz-backup-before-reset.json",
          base64ToBlob(r.backupContentB64),
        );
      } else if (r.backupContent) {
        downloadText(
          r.backup || "localbotz-backup-before-reset.json",
          r.backupContent,
          "application/json",
        );
      }
      const label =
        RESET_SCOPES.find((s) => s.id === scope)?.label ?? "Reset";
      setNotice(
        [
          r.message || `Done: ${label.toLowerCase()} reset.`,
          backupFirst
            ? r.backup
              ? `A backup was saved first: ${r.backup}.`
              : "A backup was made first."
            : "",
        ]
          .filter(Boolean)
          .join(" "),
      );
      setConfirmText("");
      void refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy("");
    }
  };

  const retentionSelect = (
    label: string,
    hint: string,
    value: RetentionDays,
    onChange: (days: RetentionDays) => void,
  ) => {
    const current = retentionValue(value);
    const options = RETENTION_OPTIONS.some((o) => o.value === current)
      ? RETENTION_OPTIONS
      : [...RETENTION_OPTIONS, { value: current, label: `Delete after ${current} days` }];
    return (
      <CardRow
        label={label}
        hint={hint}
        control={
          <select
            className="input !w-auto text-sm"
            aria-label={label}
            value={current}
            disabled={readOnly || busy !== ""}
            onChange={(e) => onChange(parseRetention(e.target.value))}
          >
            {options.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        }
      />
    );
  };

  const storageTotal = storage
    ? Math.max(storage.totalBytes, ...storage.items.map((i) => i.bytes), 1)
    : 1;

  return (
    <Page
      title="Data Controls"
      sub="Your data stays on this computer. Here you can see it, take it with you, choose how long it is kept, or delete it."
    >
      {readOnly && (
        <p className="rounded-md bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Read-only mode — you can look, but changes need an active licence.
        </p>
      )}
      {error && (
        <p className="rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}
        </p>
      )}
      {notice && (
        <p className="rounded-md bg-teal-50 px-4 py-3 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}
      {loadError && (
        <p className="text-sm text-red-700 dark:text-red-300">
          Could not load your data settings: {loadError}{" "}
          <button className="underline" onClick={() => void refresh()}>
            Try again
          </button>
        </p>
      )}

      {/* Privacy */}
      <div className="card">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-52">
            <h2 className="section-title">🔒 Your privacy is important</h2>
            <p className="text-sm text-gray-500">
              LocalBotz keeps your chats, memory and files on this
              computer. They are not uploaded, sold, or used to train
              models. You choose what to keep, export, or delete.
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost !py-1 text-sm"
            onClick={() => (onOpenGuide ? onOpenGuide() : openGuide())}
          >
            Learn more
          </button>
        </div>
        <div className="mt-3 border-t border-gray-100 pt-3 dark:border-slate-800">
          <CardRow
            label="Share anonymous usage"
            hint={
              settings.shareAnonymousUsage
                ? "On. Your choice is saved on this computer."
                : "Off. This is the default."
            }
            control={
              <Toggle
                label="Share anonymous usage"
                checked={settings.shareAnonymousUsage}
                disabled={readOnly || busy !== "" || loading}
                onChange={(v) =>
                  void saveSettings(
                    { ...settings, shareAnonymousUsage: v },
                    v
                      ? "Saved. Nothing is sent today — see the note below."
                      : "Saved. Anonymous usage sharing is off.",
                  )
                }
              />
            }
          />
          <p className="mt-2 text-xs text-gray-500">
            Honest note: LocalBotz does not send usage data today, even
            with this on. Turning it on only saves your choice on this
            computer. If a future version ever sends anonymous usage
            numbers, it will say so here first — never your chats,
            memory, or files.
          </p>
        </div>
      </div>

      {/* Import memory */}
      <div className="card">
        <h2 className="section-title">Import memory</h2>
        <p className="text-sm text-gray-500">
          Bring memory in from a file — for example a memory export from
          another app, or your own notes. Plain text, Markdown and JSON
          files work (.txt, .md, .json), up to 10 MB.
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <input
            ref={fileInput}
            type="file"
            accept=".txt,.md,.markdown,.json,text/plain,text/markdown,application/json"
            aria-label="Memory file"
            className="input !w-auto max-w-full text-sm"
            disabled={readOnly || busy !== ""}
            onChange={(e) => setImportFile(e.target.files?.[0] ?? null)}
          />
          <button
            type="button"
            className="btn-primary text-sm"
            disabled={readOnly || busy !== "" || !importFile}
            onClick={() => void doImport()}
          >
            {busy === "import" ? "Importing…" : "Import memory"}
          </button>
        </div>
        {status?.lastImportAt && (
          <p className="mt-2 text-xs text-gray-500">
            Last import: {formatWhen(status.lastImportAt)}
          </p>
        )}
      </div>

      {/* Export */}
      <div className="card">
        <h2 className="section-title">Export your information</h2>
        <p className="text-sm text-gray-500">
          Download a copy of your LocalBotz information — chats, memory,
          settings and files list — in one file you can keep or move to
          another computer.
        </p>
        <label className="mt-3 flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={encrypted}
            disabled={readOnly || busy !== ""}
            onChange={(e) => setEncrypted(e.target.checked)}
          />
          <span>
            Lock the export with a password (encrypted)
            <span className="block text-xs text-gray-500">
              Safer if you will store or send the file anywhere. Without
              the password, the file cannot be opened — by anyone,
              including us.
            </span>
          </span>
        </label>
        {encrypted && (
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <label className="text-sm">
              <span className="label">Export password</span>
              <input
                type="password"
                className="input"
                autoComplete="new-password"
                value={exportPw}
                disabled={readOnly || busy !== ""}
                onChange={(e) => setExportPw(e.target.value)}
              />
            </label>
            <label className="text-sm">
              <span className="label">Type the password again</span>
              <input
                type="password"
                className="input"
                autoComplete="new-password"
                value={exportPw2}
                disabled={readOnly || busy !== ""}
                onChange={(e) => setExportPw2(e.target.value)}
              />
            </label>
          </div>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            className="btn-primary text-sm"
            disabled={readOnly || busy !== ""}
            onClick={() => void doExport()}
          >
            {busy === "export"
              ? "Preparing your export…"
              : encrypted
                ? "Export locked file"
                : "Export your information"}
          </button>
          {status?.lastExportAt && (
            <span className="text-xs text-gray-500">
              Last export: {formatWhen(status.lastExportAt)}
            </span>
          )}
        </div>
      </div>

      {/* Storage */}
      <div className="card">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="section-title">Storage on this computer</h2>
            <p className="text-sm text-gray-500">
              {storage
                ? `LocalBotz data uses ${formatBytes(storage.totalBytes)} in total.`
                : "How much space your LocalBotz data uses."}
              {storage?.diskFreeBytes !== null &&
                storage?.diskFreeBytes !== undefined &&
                ` ${formatBytes(storage.diskFreeBytes)} of disk space is free.`}
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost !py-1 text-sm"
            onClick={() => void refreshStorage()}
          >
            Refresh
          </button>
        </div>
        {storageError && (
          <p className="mt-2 text-sm text-red-700 dark:text-red-300">
            Could not measure storage: {storageError}
          </p>
        )}
        {!storage && !storageError && (
          <p className="mt-2 text-sm text-gray-500">Measuring…</p>
        )}
        {storage && storage.items.length === 0 && (
          <p className="mt-2 text-sm text-gray-500">
            Nothing stored yet, or the sizes could not be read.
          </p>
        )}
        {storage && storage.items.length > 0 && (
          <div className="mt-3 space-y-3">
            {storage.items.map((item, i) => {
              const pct = Math.min(100, (item.bytes / storageTotal) * 100);
              return (
                <div key={item.id}>
                  <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm">
                    <span className="font-medium">
                      {item.label}
                      {item.count !== null && (
                        <span className="ml-2 text-xs font-normal text-gray-500">
                          {item.count} {item.count === 1 ? "item" : "items"}
                        </span>
                      )}
                    </span>
                    <span className="text-gray-500">
                      {formatBytes(item.bytes)}
                      <span className="ml-2 text-xs">
                        {pct < 1 && item.bytes > 0 ? "<1" : Math.round(pct)}%
                      </span>
                    </span>
                  </div>
                  <div
                    className="mt-1 h-2 w-full overflow-hidden rounded bg-gray-100 dark:bg-slate-800"
                    role="img"
                    aria-label={`${item.label}: ${formatBytes(item.bytes)}`}
                  >
                    <div
                      className={`h-full ${BAR_COLORS[i % BAR_COLORS.length]}`}
                      style={{ width: `${Math.max(pct, item.bytes > 0 ? 1 : 0)}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
        {storage?.dataDir && (
          <p className="mt-3 break-all text-xs text-gray-500">
            Data folder: {storage.dataDir}
          </p>
        )}
      </div>

      {/* Retention */}
      <div className="card">
        <h2 className="section-title">How long to keep things</h2>
        <p className="text-sm text-gray-500">
          Choose when old things are deleted on their own. “Keep
          forever” means nothing is deleted until you delete it.
        </p>
        <div className="mt-2 divide-y divide-gray-100 dark:divide-slate-800">
          {retentionSelect(
            "Chats",
            "Old chat history.",
            settings.chatsRetentionDays,
            (days) => setSettings({ ...settings, chatsRetentionDays: days }),
          )}
          {retentionSelect(
            "Memory",
            "What LocalBotz remembers about you.",
            settings.memoryRetentionDays,
            (days) => setSettings({ ...settings, memoryRetentionDays: days }),
          )}
          {retentionSelect(
            "Logs",
            "Records of what the app did, for fixing problems.",
            settings.logsRetentionDays,
            (days) => setSettings({ ...settings, logsRetentionDays: days }),
          )}
        </div>
        <button
          type="button"
          className="btn-primary mt-3 text-sm"
          disabled={readOnly || busy !== "" || !retentionDirty}
          onClick={() =>
            void saveSettings(settings, "Saved. Old things will be kept as you chose.")
          }
        >
          {busy === "settings" ? "Saving…" : "Save"}
        </button>
        {retentionDirty && (
          <span className="ml-3 text-xs text-gray-500">Not saved yet.</span>
        )}
      </div>

      {/* Reset */}
      <div className="card ring-1 ring-red-300 dark:ring-red-800">
        <h2 className="section-title text-red-700 dark:text-red-300">
          Reset LocalBotz
        </h2>
        <p className="text-sm text-gray-500">
          Delete some or all of your LocalBotz data from this computer.
          Deleted data cannot be brought back, so choose carefully.
          Export your information first if you might want it later.
        </p>
        <div className="mt-3 space-y-2" role="radiogroup" aria-label="What to reset">
          {RESET_SCOPES.map((option) => {
            const selected = scope === option.id;
            return (
              <button
                key={option.id}
                type="button"
                role="radio"
                aria-checked={selected}
                disabled={readOnly || busy !== ""}
                onClick={() => setScope(option.id)}
                className={`block w-full rounded-lg border p-3 text-left disabled:opacity-50 ${
                  selected
                    ? "border-red-500 bg-red-50 dark:border-red-400 dark:bg-red-950"
                    : "border-gray-200 hover:border-gray-300 dark:border-slate-700 dark:hover:border-slate-600"
                }`}
              >
                <span className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold">{option.label}</span>
                  <span
                    aria-hidden
                    className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                      selected
                        ? "bg-red-600 text-white"
                        : "border border-gray-300 text-transparent dark:border-slate-600"
                    }`}
                  >
                    ✓
                  </span>
                </span>
                <span className="mt-0.5 block text-xs text-gray-500">
                  {option.hint}
                </span>
              </button>
            );
          })}
        </div>

        <label className="mt-3 flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={backupFirst}
            disabled={readOnly || busy !== ""}
            onChange={(e) => setBackupFirst(e.target.checked)}
          />
          <span>
            Make a backup first
            <span className="block text-xs text-gray-500">
              Recommended. A copy is saved before anything is deleted,
              so you can change your mind.
            </span>
          </span>
        </label>

        <label className="mt-3 block text-sm">
          <span className="label">
            Type RESET to confirm you want to delete:{" "}
            {RESET_SCOPES.find((s) => s.id === scope)?.label}
          </span>
          <input
            className="input max-w-xs"
            value={confirmText}
            autoComplete="off"
            placeholder="RESET"
            disabled={readOnly || busy !== ""}
            onChange={(e) => setConfirmText(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="mt-3 rounded-md bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
          disabled={readOnly || busy !== "" || confirmText !== "RESET"}
          onClick={() => void doReset()}
        >
          {busy === "reset"
            ? backupFirst
              ? "Backing up, then resetting…"
              : "Resetting…"
            : "Reset now"}
        </button>
        {confirmText !== "" && confirmText !== "RESET" && (
          <span className="ml-3 text-xs text-gray-500">
            Type RESET in capital letters to turn the button on.
          </span>
        )}
      </div>
    </Page>
  );
}
