import { useEffect, useState } from "react";
import { Page, Row, Section, Toggle } from "./common";
import { useSettings } from "../../lib/settings";
import { sidecar } from "../../lib/sidecar";

const LANGUAGES = [
  { code: "en", name: "English" },
  { code: "ar", name: "العربية (Arabic)" },
  { code: "de", name: "Deutsch" },
  { code: "es", name: "Español" },
  { code: "fr", name: "Français" },
  { code: "zh", name: "中文 (Chinese)" },
];

export default function General() {
  const { settings, update } = useSettings();
  const [launchDetail, setLaunchDetail] = useState("");

  // Show what the OS entry actually did (or why it could not).
  useEffect(() => {
    let cancelled = false;
    sidecar
      .getLaunchAtLogin()
      .then((s) => {
        if (!cancelled) setLaunchDetail(s.detail);
      })
      .catch(() => {
        /* the sidecar does not have the endpoint yet — stay quiet */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function setLaunchAtLogin(v: boolean) {
    await update({ launchAtLogin: v });
    try {
      const s = await sidecar.setLaunchAtLogin(v);
      setLaunchDetail(s.detail);
    } catch (e) {
      setLaunchDetail(
        `Could not apply the system setting: ${e instanceof Error ? e.message : "unknown error"}`,
      );
    }
  }

  return (
    <Page title="General" sub="How LocalBotz behaves day to day.">
      <Section title="Startup and folders">
        <Row
          label="Launch at login"
          hint="Start LocalBotz when Windows starts, so routines run."
          control={
            <Toggle
              checked={settings.launchAtLogin}
              onChange={setLaunchAtLogin}
              label="Launch at login"
            />
          }
        />
        {launchDetail && (
          <p className="text-xs text-gray-500">{launchDetail}</p>
        )}
        <Row
          label="Language"
          hint="Replies and the interface follow this language."
          control={
            <select
              className="input !w-auto"
              value={settings.language}
              onChange={(e) => update({ language: e.target.value })}
            >
              {LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.name}
                </option>
              ))}
            </select>
          }
        />
        <div>
          <label className="label" htmlFor="last-folder">Last used folder</label>
          <input
            id="last-folder"
            className="input"
            value={settings.lastUsedFolder}
            onChange={(e) => update({ lastUsedFolder: e.target.value })}
            placeholder="/path/to/workspace"
          />
        </div>
      </Section>
      <Section title="Sessions">
        <Row
          label="Default permission mode"
          hint="What agents may do without asking first."
          control={
            <select
              className="input !w-auto"
              value={settings.defaultPermission}
              onChange={(e) =>
                update({
                  defaultPermission: e.target.value as "ask" | "edit" | "full",
                })
              }
            >
              <option value="ask">Ask each time</option>
              <option value="edit">Edit files</option>
              <option value="full">Full access</option>
            </select>
          }
        />
        <Row
          label="Link previews"
          hint="Show a preview card for links in chats."
          control={
            <Toggle
              checked={settings.linkPreviews}
              onChange={(v) => update({ linkPreviews: v })}
              label="Link previews"
            />
          }
        />
        <Row
          label="Notch companion"
          hint="A small capsule by the clock with live status, replies and approvals. Arrives in a later milestone."
          control={
            <Toggle
              checked={settings.notchCompanion}
              onChange={(v) => update({ notchCompanion: v })}
              label="Notch companion"
            />
          }
        />
      </Section>
    </Page>
  );
}
