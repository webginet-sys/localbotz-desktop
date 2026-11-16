import { Page, Row, Section, Toggle } from "./common";
import { useSettings } from "../../lib/settings";
import { playTone } from "../../lib/notifications";

const SOUND_ROWS: { key: string; label: string; hint: string }[] = [
  { key: "sent", label: "Sent", hint: "A short sound when you send a message." },
  { key: "replyArrived", label: "Reply arrived", hint: "When a bot replies." },
  { key: "needsYou", label: "Needs you", hint: "When the agent is waiting for your approval." },
  { key: "done", label: "Done", hint: "When a run finishes." },
  { key: "failed", label: "Failed", hint: "When a run fails." },
  { key: "routineFired", label: "Routine fired", hint: "When a scheduled routine starts." },
];

export default function Notifications() {
  const { settings, update } = useSettings();
  const setSound = (key: string, value: boolean) =>
    update({ notifications: { ...settings.notifications, [key]: value } });
  return (
    <Page title="Notifications" sub="Sounds and quiet hours.">
      <Section title="Sounds">
        {SOUND_ROWS.map((row) => (
          <Row
            key={row.key}
            label={row.label}
            hint={row.hint}
            control={
              <Toggle
                checked={!!settings.notifications[row.key]}
                onChange={(v) => setSound(row.key, v)}
                label={row.label}
              />
            }
          />
        ))}
      </Section>
      <Section title="Notification centre">
        <p className="text-sm text-gray-600 dark:text-gray-400">
          New notifications appear under the bell in the title bar —
          routine results, update notices, license reminders and run
          errors. Sounds above only play for new notifications, and
          never during quiet hours.
        </p>
        <Row
          label="Test sound"
          hint="Plays the “done” tone so you can hear the volume."
          control={
            <button
              className="rounded-md border border-gray-300 px-3 py-1.5 text-sm hover:bg-gray-100 dark:border-slate-600 dark:hover:bg-slate-800"
              onClick={() => playTone("routine_done")}
            >
              Play test sound
            </button>
          }
        />
      </Section>
      <Section title="Quiet hours">
        <Row
          label="Quiet hours"
          hint="No sounds or spoken replies during these hours."
          control={
            <Toggle
              checked={settings.quietHoursEnabled}
              onChange={(v) => update({ quietHoursEnabled: v })}
              label="Quiet hours"
            />
          }
        />
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="label" htmlFor="qh-from">From</label>
            <input
              id="qh-from"
              type="time"
              className="input"
              value={settings.quietHoursFrom}
              onChange={(e) => update({ quietHoursFrom: e.target.value })}
              disabled={!settings.quietHoursEnabled}
            />
          </div>
          <div>
            <label className="label" htmlFor="qh-to">To</label>
            <input
              id="qh-to"
              type="time"
              className="input"
              value={settings.quietHoursTo}
              onChange={(e) => update({ quietHoursTo: e.target.value })}
              disabled={!settings.quietHoursEnabled}
            />
          </div>
        </div>
      </Section>
    </Page>
  );
}
