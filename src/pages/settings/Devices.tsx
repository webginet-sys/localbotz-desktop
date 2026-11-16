import { useState } from "react";
import { Page, Row, Section, Toggle } from "./common";

export default function Devices() {
  const [ios, setIos] = useState(false);
  const [adb, setAdb] = useState(false);
  const [maestro, setMaestro] = useState(false);
  return (
    <Page title="Devices" sub="Device tools for mobile simulators and phones.">
      <Section title="Device tools">
        <Row
          label="iOS simulator"
          hint="Not available in this milestone."
          control={<Toggle checked={ios} onChange={setIos} label="iOS simulator" />}
        />
        <Row
          label="Android adb"
          hint="Not available in this milestone."
          control={<Toggle checked={adb} onChange={setAdb} label="Android adb" />}
        />
        <Row
          label="Maestro"
          hint="Not available in this milestone."
          control={<Toggle checked={maestro} onChange={setMaestro} label="Maestro" />}
        />
        <Row
          label="Tool approval"
          hint="Device tools always ask first when they arrive."
          control={<span className="pill">Always ask</span>}
        />
      </Section>
    </Page>
  );
}
