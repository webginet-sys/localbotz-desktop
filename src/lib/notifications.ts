/**
 * Notifications: the in-app centre (bell) + sounds.
 *
 * The sidecar records one row per real event (routine finished /
 * failed, update available, license expiring, run failed). This
 * module reads them, and plays a short WebAudio tone for new rows
 * whose kind has its sound toggle on — unless quiet hours are on.
 *
 * Kind -> Settings -> Notifications toggle key (mirrors the sidecar's
 * KIND_TOGGLE in sidecar/notifications.py):
 *   routine_fired    -> routineFired
 *   routine_done     -> done
 *   routine_failed   -> failed
 *   run_failed       -> failed
 *   update_available, license_expiring, license_expired
 *                    -> no toggle; listed silently, never a sound.
 * The chat-event toggles (sent, replyArrived, needsYou) are honoured
 * here too, but no chat path calls playNotificationSound yet — the
 * Sessions page will wire them when it owns the send/reply events.
 */
import { request } from "./sidecar";
import type { AppSettings } from "./settings";

export interface NotificationItem {
  id: number;
  kind: string;
  title: string;
  body: string;
  created_at: number;
  read: number;
}

export const KIND_TOGGLE: Record<string, string> = {
  routine_fired: "routineFired",
  routine_done: "done",
  routine_failed: "failed",
  run_failed: "failed",
};

/** Short tone per kind, so "done" and "failed" sound different. */
const KIND_TONE: Record<string, number> = {
  routine_fired: 660,
  routine_done: 880,
  routine_failed: 220,
  run_failed: 220,
};

export function isQuietHours(settings: AppSettings, now = new Date()): boolean {
  if (!settings.quietHoursEnabled) return false;
  const parse = (s: string) => {
    const [h, m] = (s || "00:00").split(":").map((x) => parseInt(x, 10) || 0);
    return h * 60 + m;
  };
  const from = parse(settings.quietHoursFrom);
  const to = parse(settings.quietHoursTo);
  const cur = now.getHours() * 60 + now.getMinutes();
  if (from === to) return false;
  return from < to ? cur >= from && cur < to : cur >= from || cur < to;
}

/** True when this kind is allowed to make a sound right now. */
export function soundAllowed(kind: string, settings: AppSettings): boolean {
  const toggle = KIND_TOGGLE[kind];
  if (!toggle) return false;
  if (!settings.notifications[toggle]) return false;
  if (isQuietHours(settings)) return false;
  return true;
}

let audioCtx: AudioContext | null = null;

/** One short WebAudio beep. Also logged to window.__lbToneLog (kind
 * strings) so the e2e test can tell a sound played without listening. */
export function playTone(kind: string): void {
  try {
    if (typeof window === "undefined") return;
    const AC =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext })
        .webkitAudioContext;
    if (!AC) return;
    audioCtx = audioCtx ?? new AC();
    if (audioCtx.state === "suspended") void audioCtx.resume();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "sine";
    osc.frequency.value = KIND_TONE[kind] ?? 660;
    gain.gain.setValueAtTime(0.12, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(
      0.001,
      audioCtx.currentTime + 0.25,
    );
    osc.connect(gain).connect(audioCtx.destination);
    osc.start();
    osc.stop(audioCtx.currentTime + 0.25);
    const log = (window as unknown as { __lbToneLog?: string[] });
    (log.__lbToneLog = log.__lbToneLog ?? []).push(kind);
  } catch {
    /* no audio device / headless — the list still records the event */
  }
}

/** Play the tone for a notification kind when its toggle allows it. */
export function playNotificationSound(
  kind: string,
  settings: AppSettings,
): void {
  if (soundAllowed(kind, settings)) playTone(kind);
}

/**
 * Best-effort OS notification (Tauri only). Never throws: outside
 * the Tauri shell, or when the plugin/permission is missing, the
 * in-app bell is the whole notification. Suppressed during quiet
 * hours, like sounds — the in-app list still records the event.
 */
export async function sendOsNotification(
  title: string,
  body: string,
  settings: AppSettings,
): Promise<void> {
  if (isQuietHours(settings)) return;
  if (typeof window === "undefined" || !window.__TAURI__) return;
  try {
    const mod = await import("@tauri-apps/plugin-notification");
    if (!(await mod.isPermissionGranted())) {
      if ((await mod.requestPermission()) !== "granted") return;
    }
    await mod.sendNotification({ title, body });
  } catch {
    /* OS notifications unavailable — in-app only */
  }
}

export const notificationsApi = {
  list: (limit = 100) =>
    request<{ notifications: NotificationItem[]; unread: number }>(
      "GET",
      `/notifications?limit=${limit}`,
    ),
  markRead: (id: number) =>
    request<{ ok: boolean; unread: number }>(
      "POST",
      "/notifications/read",
      { id },
    ),
  markAllRead: () =>
    request<{ ok: boolean; unread: number }>(
      "POST",
      "/notifications/read",
      { all: true },
    ),
  clear: () =>
    request<{ ok: boolean }>("POST", "/notifications/clear"),
};
