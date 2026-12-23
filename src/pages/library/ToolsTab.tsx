import { useEffect, useState } from "react";
import { listToolGroups, setToolGroup } from "../../lib/libraryTools";
import type { ToolGroup } from "../../lib/libraryTools";
import { sidecar } from "../../lib/sidecar";
import type { ToolLogEntry } from "../../lib/sidecar";
import type { LicenseState } from "../../lib/types";
import { Toggle } from "../settings/common";

/** Backend also reports honest build status per group. */
type ToolGroupWithStatus = ToolGroup & {
  status?: "agent" | "built" | "planned";
  page?: string | null;
  note?: string;
};

const STATUS_BADGE: Record<string, { label: string; cls: string }> = {
  agent: {
    label: "Agent tools",
    cls: "bg-emerald-100 text-emerald-700 dark:bg-emerald-900 dark:text-emerald-200",
  },
  built: {
    label: "Built — own page",
    cls: "bg-sky-100 text-sky-700 dark:bg-sky-900 dark:text-sky-200",
  },
  planned: {
    label: "Not built yet",
    cls: "bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200",
  },
};

function openView(view: string) {
  window.dispatchEvent(
    new CustomEvent("localbotz-open-view", { detail: view }),
  );
}

function fmtTs(epochSeconds: number): string {
  if (!epochSeconds) return "—";
  return new Date(epochSeconds * 1000).toLocaleString();
}

/** Tools tab — one on/off switch per tool group (design §5.6, §6),
 * each with a Details link, plus the tool call log. Nothing here is
 * plan-gated: every plan gets the same tools. */
export default function ToolsTab({
  readOnly,
}: {
  license: LicenseState;
  readOnly: boolean;
}) {
  const [groups, setGroups] = useState<ToolGroupWithStatus[]>([]);
  const [log, setLog] = useState<ToolLogEntry[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const load = () => {
    listToolGroups()
      .then((r) => {
        setGroups(r.groups);
        setLoaded(true);
      })
      .catch((e) => setError(`Could not load tool groups: ${(e as Error).message}`));
    sidecar
      .toolLog(100)
      .then((r) => setLog(r.log))
      .catch(() => setLog([]));
  };

  useEffect(load, []);

  const toggle = (group: ToolGroup, enabled: boolean) => {
    setError("");
    setToolGroup(group.name, enabled)
      .then((updated) =>
        setGroups((gs) => gs.map((g) => (g.name === updated.name ? updated : g))),
      )
      .catch((e) => {
        setError(`Could not change ${group.name}: ${(e as Error).message}`);
        load();
      });
  };

  if (!loaded && !error) {
    return <p className="text-sm text-gray-500">Loading tools…</p>;
  }

  return (
    <div>
      {error && (
        <div className="mb-4 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">{error}</div>
      )}
      <p className="mb-4 text-sm text-gray-600 dark:text-gray-300">
        Switch an agent-tool group off and the agent can no longer use
        those tools — they disappear from what the model is offered, and
        a direct call is refused. Groups marked “Built — own page” are
        real features with their own page and permissions; they are not
        chat-agent tools, so they have no switch here. Nothing here
        depends on your plan.
      </p>

      <div className="space-y-3">
        {groups.map((g) => (
          <div
            key={g.name}
            className="rounded-lg border border-gray-200 bg-white px-4 py-3 dark:border-slate-700 dark:bg-slate-900"
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium">
                  {g.name}
                  {(() => {
                    const badge =
                      STATUS_BADGE[g.status ?? (g.available ? "agent" : "planned")];
                    return (
                      <span
                        className={`ml-2 rounded-full px-2 py-0.5 text-xs font-medium ${badge.cls}`}
                      >
                        {badge.label}
                      </span>
                    );
                  })()}
                </p>
                <p className="text-xs text-gray-500">
                  {g.tools.join(", ")} · {g.permission}
                </p>
                {g.note && (
                  <p className="mt-1 text-xs text-gray-500">{g.note}</p>
                )}
                {!g.available && !g.note && (
                  <p className="mt-1 text-xs text-gray-500">
                    Not available yet — these tools are not built, so there is
                    nothing to switch on.
                  </p>
                )}
                {g.page && (
                  <button
                    className="mt-1 text-xs font-medium text-teal-700 dark:text-teal-300"
                    onClick={() => openView(g.page as string)}
                  >
                    Open page →
                  </button>
                )}
              </div>
              {g.available ? (
                <Toggle
                  checked={g.enabled}
                  onChange={(v) => toggle(g, v)}
                  label={`${g.name} on or off`}
                  disabled={readOnly}
                />
              ) : (
                <span className="text-xs text-gray-400">
                  {g.status === "built" ? "No switch" : "—"}
                </span>
              )}
            </div>
            <button
              className="mt-2 text-xs font-medium text-teal-700 dark:text-teal-300"
              onClick={() => setOpen(open === g.name ? null : g.name)}
            >
              {open === g.name ? "Hide details" : "Details"}
            </button>
            {open === g.name && (
              <ul className="mt-2 space-y-1 border-t border-gray-100 pt-2 dark:border-slate-800">
                {g.tools.map((t) => (
                  <li key={t} className="text-xs text-gray-600 dark:text-gray-300">
                    <span className="font-mono font-medium text-gray-800 dark:text-gray-100">
                      {t}
                    </span>
                    {" — "}
                    {g.descriptions[t] ?? ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>

      <h2 className="section-title mt-8">Tool call log</h2>
      {log.length === 0 ? (
        <p className="text-sm text-gray-500">No tool calls yet.</p>
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-gray-500">
              <th className="py-1">Allowed</th>
              <th className="py-1">Tool</th>
              <th className="py-1">Target</th>
              <th className="py-1">Reason</th>
              <th className="py-1">Time</th>
              <th className="py-1">Duration</th>
            </tr>
          </thead>
          <tbody>
            {log.map((e) => (
              <tr key={e.id} className="border-t border-gray-100 dark:border-slate-800">
                <td className="py-1">{e.allowed ? "Allowed" : "Denied"}</td>
                <td className="py-1 font-mono text-xs">{e.tool}</td>
                <td className="py-1">{e.target || "—"}</td>
                <td className="py-1">{e.reason || "—"}</td>
                <td className="py-1">{fmtTs(e.ts)}</td>
                <td className="py-1">{e.duration_ms} ms</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
