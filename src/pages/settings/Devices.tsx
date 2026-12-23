import { Page, Row, Section, Toggle } from "./common";

/**
 * Settings > Devices — planned, not built. The toggles are disabled
 * and nothing is persisted; they must not look like working switches.
 */
export default function Devices() {
  const planned = (label: string) => (
    <Row
      label={label}
      hint="Planned — not available yet. This switch is disabled and saves nothing."
      control={
        <Toggle
          checked={false}
          onChange={() => {}}
          label={`${label} (planned, not available yet)`}
          disabled
        />
      }
    />
  );
  return (
    <Page title="Devices" sub="Device tools for mobile simulators and phones — planned, not available yet.">
      <Section title="Device tools (planned)">
        {planned("iOS simulator")}
        {planned("Android adb")}
        {planned("Maestro")}
        <Row
          label="Tool approval"
          hint="When device tools arrive they will ask first. Nothing to approve yet."
          control={<span className="pill warn">Planned</span>}
        />
      </Section>
    </Page>
  );
}
