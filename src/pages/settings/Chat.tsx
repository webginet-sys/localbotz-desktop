import { Page } from "./common";
import ModelSettingsCard from "../../components/ModelSettingsCard";

/** Settings > Chat: per-model chat settings. */
export default function Chat() {
  return (
    <Page title="Chat">
      <ModelSettingsCard />
    </Page>
  );
}
