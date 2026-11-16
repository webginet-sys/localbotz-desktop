/**
 * Notification bell in the title bar: unread badge + panel listing
 * notifications newest-first, mark-read, clear, honest empty state.
 *
 * Polls the sidecar every 15s. A row that appears after the first
 * load plays its kind's tone — but only when that kind's sound
 * toggle is on and quiet hours are off (see lib/notifications).
 * Rows that were already there on first load never play a sound.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { sidecar, type NotificationItem } from "../lib/sidecar";
import {
  notificationsApi,
  playNotificationSound,
  sendOsNotification,
} from "../lib/notifications";
import { useSettings } from "../lib/settings";

const POLL_MS = 15_000;

function timeAgo(ts: number): string {
  const s = Math.max(0, Math.floor(Date.now() / 1000) - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export default function NotificationBell() {
  const { settings } = useSettings();
  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  const [items, setItems] = useState<NotificationItem[]>([]);
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(false);
  const seenMaxId = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    try {
      const data = await notificationsApi.list();
      const rows = data.notifications;
      const maxId = rows.reduce((m, r) => Math.max(m, r.id), 0);
      if (seenMaxId.current !== null) {
        // New rows since the last poll: sound for each (toggle +
        // quiet hours decide inside), newest first; plus a
        // best-effort OS banner under Tauri.
        for (const row of rows) {
          if (row.id > seenMaxId.current) {
            playNotificationSound(row.kind, settingsRef.current);
            void sendOsNotification(
              row.title,
              row.body,
              settingsRef.current,
            );
          }
        }
      }
      seenMaxId.current = Math.max(seenMaxId.current ?? 0, maxId);
      setItems(rows);
      setUnread(data.unread);
    } catch {
      /* sidecar down — the bell just stays empty; the app already
         shows its own sidecar-down banner */
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  const toggleOpen = () => {
    setOpen((v) => !v);
    void refresh();
  };

  const markRead = async (id: number) => {
    try {
      const data = await sidecar.markNotificationRead(id);
      setUnread(data.unread);
      setItems((prev) =>
        prev.map((it) => (it.id === id ? { ...it, read: 1 } : it)),
      );
    } catch {
      /* keep the row; the next poll repairs the count */
    }
  };

  const markAllRead = async () => {
    try {
      const data = await sidecar.markAllNotificationsRead();
      setUnread(data.unread);
      setItems((prev) => prev.map((it) => ({ ...it, read: 1 })));
    } catch {
      /* ignore */
    }
  };

  const clearAll = async () => {
    try {
      await sidecar.clearNotifications();
      setItems([]);
      setUnread(0);
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="relative z-50">
      <button
        className="relative z-50 rounded-md px-2 py-1 text-lg text-gray-500 hover:bg-gray-200 dark:text-gray-300 dark:hover:bg-slate-700"
        onClick={toggleOpen}
        title="Notifications"
        aria-label="Notifications"
      >
        🔔
        {unread > 0 && (
          <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-teal-600 px-1 text-[10px] font-semibold text-white">
            {unread > 99 ? "99+" : unread}
          </span>
        )}
      </button>
      {open && (
        <>
          <div
            className="fixed inset-0 z-40"
            onClick={() => setOpen(false)}
          />
          <div className="absolute right-0 z-50 mt-1 w-80 overflow-hidden rounded-lg border border-gray-200 bg-white shadow-lg dark:border-slate-700 dark:bg-slate-900">
            <div className="flex items-center justify-between border-b border-gray-200 px-3 py-2 dark:border-slate-700">
              <span className="text-sm font-semibold">Notifications</span>
              <span className="flex gap-2">
                <button
                  className="text-xs text-teal-700 hover:underline dark:text-teal-300"
                  onClick={markAllRead}
                >
                  Mark all read
                </button>
                <button
                  className="text-xs text-teal-700 hover:underline dark:text-teal-300"
                  onClick={clearAll}
                >
                  Clear
                </button>
              </span>
            </div>
            {items.length === 0 ? (
              <p className="px-3 py-6 text-center text-sm text-gray-500 dark:text-gray-400">
                No notifications yet.
              </p>
            ) : (
              <ul className="max-h-96 overflow-y-auto">
                {items.map((it) => (
                  <li key={it.id}>
                    <button
                      className={`block w-full px-3 py-2 text-left hover:bg-gray-50 dark:hover:bg-slate-800 ${
                        it.read ? "opacity-60" : ""
                      }`}
                      onClick={() => void markRead(it.id)}
                      title="Mark read"
                    >
                      <span className="flex items-baseline justify-between gap-2">
                        <span className="text-sm font-medium">{it.title}</span>
                        <span className="shrink-0 text-xs text-gray-400">
                          {timeAgo(it.created_at)}
                        </span>
                      </span>
                      {it.body && (
                        <span className="mt-0.5 block text-xs text-gray-500 dark:text-gray-400">
                          {it.body}
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </div>
  );
}
