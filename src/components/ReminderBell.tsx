/**
 * Reminder bell: badge with the number of reminders due now, a
 * dropdown to snooze/finish them, and a toast stack when a reminder
 * newly becomes due. Polls GET /office/reminders/due every 60s.
 * Webginet Team original.
 *
 * Honest limits: toasts + the optional beep are in-app. A Windows
 * notification is attempted through the Tauri notification plugin
 * only when running in the desktop shell and permission is granted;
 * in a browser (or if permission is refused) it is in-app only, and
 * the dropdown footer says so. Reminders that were already due on
 * first load get a badge but no toast/beep — no spam on start-up.
 *
 * Mount next to NotificationBell in the title bar, e.g.
 *   <ReminderBell readOnly={readOnly} onOpenReminders={openReminders} />
 * For a badge elsewhere (rail/nav), use useReminderBadge() — note it
 * polls on its own, so prefer the bell's badge when both would show.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  reminders, SNOOZE_PRESETS, type Reminder, type SnoozePreset,
} from "../lib/reminders";
import { playTone } from "../lib/notifications";

const POLL_MS = 60_000;

function fmtWhen(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? ""
    : d.toLocaleString(undefined, {
        day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
      });
}

/** Best-effort Windows notification via the Tauri plugin. Returns
 * true only if it was actually sent. Never throws. */
async function tryOsNotification(r: Reminder): Promise<boolean> {
  if (typeof window === "undefined" || !window.__TAURI__) return false;
  try {
    const mod = await import("@tauri-apps/plugin-notification");
    if (!(await mod.isPermissionGranted())) {
      if ((await mod.requestPermission()) !== "granted") return false;
    }
    await mod.sendNotification({
      title: "Reminder",
      body: r.note ? `${r.title} — ${r.note}` : r.title,
    });
    return true;
  } catch {
    return false; // plugin/permission missing — in-app toast is it
  }
}

/**
 * Badge count of reminders due now, polled every 60s.
 * Usage: const { count } = useReminderBadge();
 */
export function useReminderBadge(pollMs = POLL_MS): {
  count: number;
  due: Reminder[];
  refresh: () => Promise<void>;
} {
  const [due, setDue] = useState<Reminder[]>([]);
  const refresh = useCallback(async () => {
    try {
      setDue(await reminders.due());
    } catch {
      /* sidecar down — keep the last count; the app shows its own
         sidecar-down banner */
    }
  }, []);
  useEffect(() => {
    void refresh();
    const t = setInterval(() => void refresh(), pollMs);
    return () => clearInterval(t);
  }, [refresh, pollMs]);
  return { count: due.length, due, refresh };
}

export default function ReminderBell({
  readOnly = false,
  onOpenReminders,
}: {
  readOnly?: boolean;
  /** Optional: open the Reminders page (wired by the coordinator). */
  onOpenReminders?: () => void;
}) {
  const [due, setDue] = useState<Reminder[]>([]);
  const [toasts, setToasts] = useState<Reminder[]>([]);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  /** null = not tried yet; true/false = last Windows-notification try. */
  const [osOk, setOsOk] = useState<boolean | null>(null);
  const seen = useRef<Set<string> | null>(null); // null until first poll
  const soundOn = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const [rows, settings] = await Promise.all([
        reminders.due(),
        reminders.settings().catch(() => null),
      ]);
      if (settings) soundOn.current = settings.sound_enabled;
      setError("");
      if (seen.current === null) {
        seen.current = new Set(rows.map((r) => r.id)); // no toast on start-up
      } else {
        const fresh = rows.filter((r) => !seen.current!.has(r.id));
        for (const r of rows) seen.current.add(r.id);
        if (fresh.length) {
          setToasts((prev) => {
            const ids = new Set(prev.map((t) => t.id));
            return [...prev, ...fresh.filter((r) => !ids.has(r.id))];
          });
          if (soundOn.current) playTone("reminder"); // WebAudio beep
          for (const r of fresh)
            void tryOsNotification(r).then(setOsOk);
        }
      }
      setDue(rows);
    } catch {
      setError("Could not check reminders. Is the LocalBotz engine running?");
    }
  }, []);

  useEffect(() => {
    void refresh();
    const t = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(t);
  }, [refresh]);

  async function act(id: string, fn: () => Promise<unknown>) {
    setBusy(id);
    try {
      await fn();
      setToasts((prev) => prev.filter((t) => t.id !== id));
      seen.current?.delete(id); // if it comes due again, toast again
      await refresh();
    } catch {
      setError("That did not work. Please try again.");
    } finally { setBusy(""); }
  }

  const count = due.length;
  const inDesktopApp =
    typeof window !== "undefined" && Boolean(window.__TAURI__);

  const row = (r: Reminder, inToast: boolean) => (
    <li key={r.id} className={inToast ? "" : "px-3 py-2"}>
      <p className="text-sm font-medium">{r.title}</p>
      {(r.note || r.remind_at) && (
        <p className="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
          {r.remind_at ? fmtWhen(r.remind_at) : ""}
          {r.note ? `${r.remind_at ? " · " : ""}${r.note}` : ""}
        </p>
      )}
      <span className="mt-1.5 flex flex-wrap gap-1">
        <button
          className="rounded-md bg-teal-600 px-2 py-1 text-xs font-semibold text-white disabled:opacity-45"
          disabled={readOnly || busy === r.id}
          onClick={() => void act(r.id, () => reminders.setDone(r.id, true))}>
          Done
        </button>
        {SNOOZE_PRESETS.map((p) => (
          <button key={p.id}
            className="rounded-md border border-gray-300 px-2 py-1 text-xs disabled:opacity-45 dark:border-slate-600"
            disabled={readOnly || busy === r.id}
            title={`Snooze for ${p.label.toLowerCase()}`}
            onClick={() => void act(r.id,
              () => reminders.snooze(r.id, p.id as SnoozePreset))}>
            {p.label}
          </button>
        ))}
        {inToast && (
          <button
            className="rounded-md px-2 py-1 text-xs text-gray-500 hover:underline dark:text-gray-400"
            onClick={() => setToasts((prev) => prev.filter((t) => t.id !== r.id))}>
            Dismiss
          </button>
        )}
      </span>
    </li>
  );

  return (
    <>
      <div className="relative z-50">
        <button
          className="relative z-50 rounded-md px-2 py-1 text-lg text-gray-500 hover:bg-gray-200 dark:text-gray-300 dark:hover:bg-slate-700"
          onClick={() => { setOpen((v) => !v); void refresh(); }}
          title={count ? `${count} reminder${count === 1 ? "" : "s"} due` : "Reminders"}
          aria-label={count ? `Reminders, ${count} due` : "Reminders"}
        >
          ⏰
          {count > 0 && (
            <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-red-600 px-1 text-[10px] font-semibold text-white">
              {count > 99 ? "99+" : count}
            </span>
          )}
        </button>
        {open && (
          <>
            <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
            <div className="absolute right-0 z-50 mt-1 w-80 overflow-hidden rounded-lg border border-gray-200 bg-white shadow-lg dark:border-slate-700 dark:bg-slate-900">
              <div className="flex items-center justify-between border-b border-gray-200 px-3 py-2 dark:border-slate-700">
                <span className="text-sm font-semibold">
                  Reminders due{count ? ` (${count})` : ""}
                </span>
                {onOpenReminders && (
                  <button
                    className="text-xs text-teal-700 hover:underline dark:text-teal-300"
                    onClick={() => { setOpen(false); onOpenReminders(); }}>
                    Open reminders
                  </button>
                )}
              </div>
              {error ? (
                <p className="px-3 py-4 text-sm text-gray-500 dark:text-gray-400">{error}</p>
              ) : due.length === 0 ? (
                <p className="px-3 py-6 text-center text-sm text-gray-500 dark:text-gray-400">
                  Nothing due now. All clear.
                </p>
              ) : (
                <ul className="max-h-96 divide-y divide-gray-100 overflow-y-auto dark:divide-slate-800">
                  {due.map((r) => row(r, false))}
                </ul>
              )}
              <p className="border-t border-gray-200 px-3 py-2 text-[11px] text-gray-400 dark:border-slate-700">
                {!inDesktopApp
                  ? "Browser mode: reminders pop up inside LocalBotz only. Windows notifications need the desktop app."
                  : osOk === false
                    ? "Windows notifications are off or not allowed, so reminders pop up inside LocalBotz only."
                    : "Reminders pop up inside LocalBotz, and as a Windows notification when Windows allows it."}
              </p>
            </div>
          </>
        )}
      </div>

      {/* Toast stack for newly-due reminders */}
      {toasts.length > 0 && (
        <div className="fixed bottom-4 right-4 z-[60] flex w-80 flex-col gap-2"
          role="alert" aria-live="polite">
          {toasts.map((r) => (
            <div key={r.id}
              className="rounded-lg border border-gray-200 bg-white p-3 shadow-lg dark:border-slate-700 dark:bg-slate-900">
              <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-teal-700 dark:text-teal-300">
                ⏰ Reminder
              </p>
              <ul>{row(r, true)}</ul>
            </div>
          ))}
        </div>
      )}
    </>
  );
}
