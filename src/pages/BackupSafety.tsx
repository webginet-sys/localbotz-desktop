import { useCallback, useEffect, useState } from "react";
import {
  base64ToBlob,
  downloadBlob,
  fileToBase64,
  multiagent,
  type SafetyStatus,
} from "../lib/multiagent";

/** Backup & Safety — encrypted .lbbackup export/import (move your
 * setup between your own machines over your LAN or a USB stick; no
 * cloud relay), plus the emergency-stop switch for agent/tool
 * activity. The provider-key vault is excluded unless you explicitly
 * tick the box — a backup that contains keys must be guarded like
 * the keys themselves. */

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

export default function BackupSafety({ readOnly }: { readOnly: boolean }) {
  // Export
  const [exportPw, setExportPw] = useState("");
  const [exportPw2, setExportPw2] = useState("");
  const [includeVault, setIncludeVault] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportInfo, setExportInfo] = useState<{
    filename: string; includesVault: boolean; warning: string; checksum: string;
  } | null>(null);

  // Import
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importPw, setImportPw] = useState("");
  const [importing, setImporting] = useState(false);
  const [importResult, setImportResult] = useState<string>("");

  // Safety
  const [safety, setSafety] = useState<SafetyStatus | null>(null);
  const [stopReason, setStopReason] = useState("");
  const [confirmStop, setConfirmStop] = useState(false);
  const [safetyBusy, setSafetyBusy] = useState(false);

  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refreshSafety = useCallback(async () => {
    try {
      setSafety(await multiagent.safetyStatus());
    } catch {
      /* endpoint may not be live yet */
    }
  }, []);

  useEffect(() => { void refreshSafety(); }, [refreshSafety]);

  const doExport = async () => {
    setError("");
    setNotice("");
    if (exportPw.length < 8) {
      setError("Use a backup password of at least 8 characters.");
      return;
    }
    if (exportPw !== exportPw2) {
      setError("The two passwords do not match.");
      return;
    }
    setExporting(true);
    try {
      const r = await multiagent.backupExport(exportPw, includeVault);
      const filename = r.filename || "localbotz-backup.lbbackup";
      downloadBlob(filename, base64ToBlob(r.content_b64));
      setExportInfo({
        filename,
        includesVault: Boolean(r.includes_vault),
        warning: r.warning ?? "",
        checksum: r.checksum ?? "",
      });
      setExportPw("");
      setExportPw2("");
      setNotice(`Encrypted backup “${filename}” downloaded. Keep the password safe — without it the backup cannot be opened, by anyone.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setExporting(false);
    }
  };

  const doImport = async () => {
    setError("");
    setNotice("");
    setImportResult("");
    if (!importFile) { setError("Choose a .lbbackup file first."); return; }
    if (!importPw) { setError("Enter the backup password."); return; }
    setImporting(true);
    try {
      const b64 = await fileToBase64(importFile);
      const r = await multiagent.backupImport(importPw, b64);
      const imported = Array.isArray(r.imported)
        ? r.imported.join(", ")
        : typeof r.imported === "object" && r.imported
          ? Object.entries(r.imported)
              .map(([k, v]) => `${k}: ${String(v)}`)
              .join(", ")
          : "done";
      setImportResult(
        `Imported: ${imported || "done"}.${r.warning ? ` ${r.warning}` : ""}`,
      );
      setImportPw("");
      setImportFile(null);
      void refreshSafety();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setImporting(false);
    }
  };

  const doStop = async () => {
    setSafetyBusy(true);
    setError("");
    try {
      const s = await multiagent.emergencyStop(
        stopReason.trim() || "Stopped from Backup & Safety page",
      );
      setSafety(s);
      setConfirmStop(false);
      setNotice("Emergency stop is ON. Agent and tool activity is halted until you resume.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSafetyBusy(false);
    }
  };

  const doResume = async () => {
    setSafetyBusy(true);
    setError("");
    try {
      setSafety(await multiagent.safetyResume());
      setNotice("Resumed. Agents and tools can run again (high-risk tools still need your approval).");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSafetyBusy(false);
    }
  };

  const fmtTs = (ts: SafetyStatus["ts"]) => {
    if (ts === null || ts === undefined || ts === "") return "";
    const d = new Date(typeof ts === "number" && ts < 1e12 ? ts * 1000 : ts);
    return Number.isNaN(d.getTime()) ? String(ts) : d.toLocaleString();
  };

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <h1 className="page-title">Backup &amp; Safety</h1>
      <p className="page-sub">
        Encrypted backups you move yourself between your own machines, and
        an emergency stop for agent activity. Nothing here goes through a
        cloud relay.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="card mt-4">
        <h2 className="section-title">Export encrypted backup</h2>
        <p className="mt-1 text-sm text-gray-500">
          Saves your LocalBotz setup (settings, workflows, notes,
          transcripts) into one password-encrypted{" "}
          <code className="text-xs">.lbbackup</code> file.
        </p>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="text-sm">
            <span className="mb-1 block text-xs text-gray-500">Backup password</span>
            <input type="password" className={inputCls} value={exportPw}
              autoComplete="new-password" disabled={readOnly}
              onChange={(e) => setExportPw(e.target.value)} />
          </label>
          <label className="text-sm">
            <span className="mb-1 block text-xs text-gray-500">Confirm password</span>
            <input type="password" className={inputCls} value={exportPw2}
              autoComplete="new-password" disabled={readOnly}
              onChange={(e) => setExportPw2(e.target.value)} />
          </label>
        </div>
        <label className="mt-3 flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-0.5" checked={includeVault}
            disabled={readOnly}
            onChange={(e) => setIncludeVault(e.target.checked)} />
          <span>
            Also include my provider API-key vault
            <span className="block text-xs text-amber-700 dark:text-amber-300">
              ⚠ Off by default, and safer that way. If you tick this, the
              backup file contains your official provider API keys
              (encrypted with the backup password). Anyone who gets both
              the file and the password gets your keys — guard it like
              the keys themselves, and never send it over chat or email.
            </span>
          </span>
        </label>
        <button className="btn-primary mt-3" disabled={readOnly || exporting}
          onClick={() => void doExport()}>
          {exporting ? "Encrypting…" : "Export .lbbackup"}
        </button>
        {exportInfo && (
          <div className="mt-3 rounded-md bg-gray-50 p-3 text-sm dark:bg-slate-900">
            <div>
              <strong>{exportInfo.filename}</strong>{" "}
              {exportInfo.includesVault
                ? "— includes the API-key vault ⚠"
                : "— vault not included"}
            </div>
            {exportInfo.checksum && (
              <div className="mt-1 break-all text-xs text-gray-500">
                Checksum (verify it matches on the other machine):{" "}
                <code>{exportInfo.checksum}</code>
              </div>
            )}
            {exportInfo.warning && (
              <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">
                {exportInfo.warning}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="card mt-4">
        <h2 className="section-title">Import backup</h2>
        <p className="mt-1 text-sm text-gray-500">
          Restore a <code className="text-xs">.lbbackup</code> file exported
          from LocalBotz. Importing may overwrite current settings — export
          a fresh backup first if unsure.
        </p>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="text-sm">
            <span className="mb-1 block text-xs text-gray-500">Backup file</span>
            <input type="file" accept=".lbbackup" className={inputCls}
              disabled={readOnly}
              onChange={(e) => setImportFile(e.target.files?.[0] ?? null)} />
          </label>
          <label className="text-sm">
            <span className="mb-1 block text-xs text-gray-500">Backup password</span>
            <input type="password" className={inputCls} value={importPw}
              autoComplete="current-password" disabled={readOnly}
              onChange={(e) => setImportPw(e.target.value)} />
          </label>
        </div>
        <button className="btn-primary mt-3"
          disabled={readOnly || importing || !importFile}
          onClick={() => void doImport()}>
          {importing ? "Importing…" : "Import backup"}
        </button>
        {importResult && (
          <p className="mt-3 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
            {importResult}
          </p>
        )}
      </div>

      <div className="card mt-4">
        <h2 className="section-title">Moving to another machine (LAN sync)</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-gray-600 dark:text-gray-300">
          <li>
            Export the <code className="text-xs">.lbbackup</code> file here,
            then copy it to your other machine yourself — over your local
            network (shared folder / AirDrop-style transfer) or a USB stick.
            LocalBotz never uploads it to a cloud relay.
          </li>
          <li>
            On the other machine, open this page, choose the file, and enter
            the same password. Compare the checksum shown after export (or
            scan/share it via QR from your phone) to be sure the file
            arrived unchanged.
          </li>
          <li>
            Share the password separately from the file — in person or via
            your password manager, never in the same message as the file.
          </li>
        </ul>
      </div>

      <div className="card mt-4">
        <h2 className="section-title">Agent &amp; tool safety</h2>
        <p className="mt-1 text-sm text-gray-500">
          High-risk tools — anything that touches files, runs shell
          commands, sends messages, or spends money — always need your
          explicit approval before they run, including when another app
          (MCP / desktop clients) asks LocalBotz to run them. The emergency
          stop below halts agent and tool activity immediately, everywhere,
          until you resume.
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
          <span
            className={`inline-block h-3 w-3 rounded-full ${
              safety?.stopped ? "bg-red-500" : "bg-teal-500"
            }`} />
          <span className="font-semibold">
            {safety === null
              ? "Safety status unavailable"
              : safety.stopped
                ? "STOPPED — agents and tools are halted"
                : "Running normally"}
          </span>
          {safety?.stopped && safety.reason && (
            <span className="text-gray-500">Reason: {safety.reason}</span>
          )}
          {safety?.stopped && fmtTs(safety.ts) && (
            <span className="text-gray-500">Since {fmtTs(safety.ts)}</span>
          )}
          <button className="btn-ghost" onClick={() => void refreshSafety()}>
            Refresh status
          </button>
        </div>

        {safety?.stopped ? (
          <button className="btn-primary mt-3" disabled={readOnly || safetyBusy}
            onClick={() => void doResume()}>
            {safetyBusy ? "Resuming…" : "Resume agents & tools"}
          </button>
        ) : confirmStop ? (
          <div className="mt-3 rounded-md border border-red-300 p-3 dark:border-red-800">
            <p className="text-sm font-semibold text-red-700 dark:text-red-300">
              Stop all agent and tool activity now?
            </p>
            <p className="mt-1 text-sm text-gray-500">
              Running jobs will be halted and new ones blocked — including
              requests from connected MCP / desktop clients — until you press
              Resume on this page.
            </p>
            <input className={`${inputCls} mt-2`} value={stopReason}
              placeholder="Reason (optional, shown in the status)"
              onChange={(e) => setStopReason(e.target.value)} />
            <div className="mt-3 flex gap-2">
              <button
                className="rounded-md bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                disabled={readOnly || safetyBusy}
                onClick={() => void doStop()}>
                {safetyBusy ? "Stopping…" : "Yes, emergency stop"}
              </button>
              <button className="btn-ghost" onClick={() => setConfirmStop(false)}>
                Cancel
              </button>
            </div>
          </div>
        ) : (
          <button
            className="mt-3 rounded-md border border-red-400 px-4 py-2 text-sm font-semibold text-red-700 hover:bg-red-50 disabled:opacity-50 dark:text-red-300 dark:hover:bg-red-950"
            disabled={readOnly}
            onClick={() => setConfirmStop(true)}>
            ⛔ Emergency stop
          </button>
        )}
        {readOnly && (
          <p className="mt-2 text-xs text-gray-500">
            Read-only mode — backup import/export and the safety switch need
            an active licence.
          </p>
        )}
      </div>
    </div>
  );
}
