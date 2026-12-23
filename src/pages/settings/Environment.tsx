import { useState } from "react";
import { Page, Row, Section } from "./common";
import { useSettings } from "../../lib/settings";

export default function Environment() {
  const { settings, update } = useSettings();
  const [draft, setDraft] = useState(settings.cloudSandboxUrl);
  const [saved, setSaved] = useState(false);
  const configured = settings.cloudSandboxUrl.trim() !== "";

  return (
    <Page title="Environment" sub="Where agents run — picked from the Home ask box.">
      <Section title="Execution environments">
        <Row
          label="This computer"
          hint="Agents run locally, in the workspace folder, with your local models and provider keys."
          control={<span className="pill">In use</span>}
        />
        <Row
          label="Cloud machines (SSH)"
          hint="Add SSH hosts in Fleet / Agent IDE. Remote runs ask for your approval there first."
          control={<span className="pill">Via Fleet</span>}
        />
        <Row
          label="Cloud sandbox (your VPS)"
          hint={
            configured
              ? `Configured: ${settings.cloudSandboxUrl.trim()} — Home tasks POST to its /v1/tasks API.`
              : "Not set up. Point this at your own VPS running the LocalBotz task API (POST /v1/tasks)."
          }
          control={
            <span className={`pill ${configured ? "" : "warn"}`}>
              {configured ? "Configured" : "Not set up"}
            </span>
          }
        />
        <div className="flex gap-2 py-2">
          <input
            className="input flex-1"
            placeholder="https://sandbox.your-company.com"
            value={draft}
            onChange={(e) => { setDraft(e.target.value); setSaved(false); }}
            aria-label="Cloud sandbox URL"
          />
          <button
            className="btn-primary"
            disabled={draft.trim() !== "" && !/^https?:\/\/.+/.test(draft.trim())}
            onClick={async () => {
              await update({ cloudSandboxUrl: draft.trim() });
              setSaved(true);
            }}
          >
            Save
          </button>
        </div>
        {saved && (
          <p className="pb-2 text-xs text-gray-500">
            Saved. Clear the field and save to disconnect the sandbox.
          </p>
        )}
        <Row
          label="Docker"
          hint="Shown as unavailable until built."
          control={<span className="pill warn">Unavailable</span>}
        />
        <Row
          label="Terminal shell"
          control={
            <select className="input !w-auto" defaultValue="default" aria-label="Terminal shell">
              <option value="default">System default</option>
              <option value="powershell">PowerShell</option>
              <option value="cmd">Command Prompt</option>
              <option value="bash">Bash</option>
              <option value="zsh">Zsh</option>
            </select>
          }
        />
        <Row
          label="Sandbox"
          hint="Agents work in the workspace folder only. A full sandbox is a later milestone."
          control={<span className="pill warn">Workspace folder only</span>}
        />
      </Section>
      <Section title="GitHub">
        <Row
          label="GitHub integration (gh CLI)"
          hint="Not configured yet. Install the gh CLI and sign in to connect it."
          control={<span className="pill">Not connected</span>}
        />
      </Section>
    </Page>
  );
}
