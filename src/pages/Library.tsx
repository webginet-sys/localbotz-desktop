import { useState } from "react";
import type { LicenseState } from "../lib/types";
import ConnectorsTab from "./library/ConnectorsTab";
import MessagingTab from "./library/MessagingTab";
import McpTab from "./library/McpTab";
import SkillsTab from "./library/SkillsTab";
import ToolsTab from "./library/ToolsTab";

const TABS = ["Connectors", "Messaging", "MCP servers", "Skills", "Tools"] as const;

/** Library shell — the five tabs live in ./library/ (milestone 6).
 * Each tab gets the license state (for plan gating) and the read-only
 * flag (set while the license is expired or the offline grace is over).
 */
export default function Library({
  license,
  readOnly,
}: {
  license: LicenseState;
  readOnly: boolean;
}) {
  const [tab, setTab] = useState<(typeof TABS)[number]>("Connectors");
  const plan = license.claims?.plan ?? "free";

  return (
    <div className="mx-auto max-w-4xl px-6 py-8">
      <h1 className="page-title">Library</h1>
      <p className="page-sub">
        Connectors, messaging, MCP servers, skills and tools.
        <span className="pill ml-2 capitalize">{plan} plan</span>
      </p>
      <div className="mt-4 flex gap-2 border-b border-gray-200 dark:border-slate-700">
        {TABS.map((t) => (
          <button
            key={t}
            className={`px-3 py-2 text-sm font-medium ${
              tab === t
                ? "border-b-2 border-teal-700 text-teal-700 dark:text-teal-300"
                : "text-gray-500"
            }`}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </div>

      <div className="mt-6">
        {tab === "Connectors" && <ConnectorsTab license={license} readOnly={readOnly} />}
        {tab === "Messaging" && <MessagingTab license={license} readOnly={readOnly} />}
        {tab === "MCP servers" && <McpTab license={license} readOnly={readOnly} />}
        {tab === "Skills" && <SkillsTab license={license} readOnly={readOnly} />}
        {tab === "Tools" && <ToolsTab license={license} readOnly={readOnly} />}
      </div>
    </div>
  );
}
