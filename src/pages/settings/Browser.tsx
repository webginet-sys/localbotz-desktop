import { Page, Row, Section, Toggle } from "./common";
import { useSettings } from "../../lib/settings";

export default function Browser() {
  const { settings, update } = useSettings();
  return (
    <Page title="Browser" sub="Let the agent control the built-in browser.">
      <Section title="Built-in browser">
        <Row
          label="Let the agent control the built-in browser"
          control={
            <Toggle
              checked={settings.browserEnabled}
              onChange={(v) => update({ browserEnabled: v })}
              label="Let the agent control the built-in browser"
            />
          }
        />
        <Row
          label="Which browser"
          control={
            <select
              className="input !w-auto"
              value={settings.browserChoice}
              onChange={(e) =>
                update({ browserChoice: e.target.value as "builtin" | "chrome" })
              }
              disabled={!settings.browserEnabled}
            >
              <option value="builtin">Built-in</option>
              <option value="chrome">Chrome</option>
            </select>
          }
        />
        <div>
          <label className="label" htmlFor="browser-home">Home page</label>
          <input
            id="browser-home"
            className="input"
            value={settings.browserHomePage}
            onChange={(e) => update({ browserHomePage: e.target.value })}
            placeholder="https://…"
            disabled={!settings.browserEnabled}
          />
        </div>
        <Row
          label="Approval"
          hint="Whether browser actions ask first."
          control={
            <select
              className="input !w-auto"
              value={settings.browserApproval}
              onChange={(e) =>
                update({ browserApproval: e.target.value as "ask" | "always" })
              }
              disabled={!settings.browserEnabled}
            >
              <option value="ask">Ask</option>
              <option value="always">Always allow</option>
            </select>
          }
        />
      </Section>
      <Section title="Browsing data">
        <p className="text-sm text-gray-500">
          Nothing to clear yet — the built-in browser has not stored any data
          in this milestone.
        </p>
      </Section>
    </Page>
  );
}
