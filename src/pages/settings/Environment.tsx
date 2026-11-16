import { Page, Row, Section } from "./common";

export default function Environment() {
  return (
    <Page title="Environment" sub="Where commands run.">
      <Section title="Runtime">
        <Row
          label="Local"
          hint="Commands run on this computer, in the workspace folder."
          control={<span className="pill">In use</span>}
        />
        <Row
          label="Docker"
          hint="Shown as unavailable until built."
          control={<span className="pill warn">Unavailable</span>}
        />
        <Row
          label="SSH"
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
