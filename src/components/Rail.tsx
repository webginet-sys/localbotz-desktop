import { useCallback, useEffect, useState } from "react";
import { NAV_SECTIONS, type ViewId } from "../lib/nav";
import type { LicenseState } from "../lib/types";
import { useSettings } from "../lib/settings";
import { employeesApi, type Employee } from "../lib/employees";
import AccountMenu from "./AccountMenu";
import CreateAgentDialog from "./CreateAgentDialog";
import {
  planSuggestedAdd,
  suggestedNotAdded,
  SUGGESTED_AGENTS,
} from "../lib/home";

/**
 * Left rail, two modes:
 * - Simple (default): Home, Tasks and goals, Library, Marketplace,
 *   More; then Agents (Botz + AI Employees, Add agent), a
 *   "Meet new friends" card with suggested teammates, and a
 *   plan-aware upgrade card.
 * - Full (More): every existing section/page, unchanged, with a
 *   "Simple menu" button back. No page becomes unreachable.
 */

const SIMPLE_ITEMS: { id: ViewId; label: string; icon: string }[] = [
  { id: "home", label: "Home", icon: "🏠" },
  { id: "tasks", label: "Tasks and goals", icon: "✅" },
  { id: "library", label: "Library", icon: "📚" },
  { id: "marketplace", label: "Marketplace", icon: "🛍️" },
];

const DEPT_EMOJI: Record<string, string> = {
  marketing: "📣",
  sales: "🤝",
  engineering: "🛠️",
  creative: "🎬",
  research: "🔎",
  ops: "🧭",
};

export function AgentAvatar({
  name,
  emoji,
  color,
  size = 28,
}: {
  name: string;
  emoji?: string;
  color?: string;
  size?: number;
}) {
  return (
    <span
      className="flex shrink-0 items-center justify-center rounded-full text-white"
      style={{
        width: size,
        height: size,
        background: color ?? "var(--accent)",
        fontSize: size * 0.52,
      }}
      aria-hidden
      title={name}
    >
      {emoji ?? name.slice(0, 1).toUpperCase()}
    </span>
  );
}

export default function Rail({
  view,
  onNavigate,
  license,
  onOpenSettings,
  onUpgrade,
}: {
  view: ViewId;
  onNavigate: (view: ViewId) => void;
  license: LicenseState;
  onOpenSettings: (page: string) => void;
  onUpgrade: () => void;
}) {
  const { settings, update } = useSettings();
  const iconsOnly = settings.railIconsOnly;
  const simple = settings.railSimple;
  const plan = license.claims?.plan ?? "free";
  const isPaid = plan !== "free" && license.status === "active";
  const limits = license.claims?.limits;
  const devicesUsed = license.claims ? 1 : 0;

  const [agents, setAgents] = useState<Employee[]>([]);
  const [agentsOpen, setAgentsOpen] = useState(true);
  const [checked, setChecked] = useState<string[]>(
    SUGGESTED_AGENTS.map((t) => t.handle),
  );
  const [adding, setAdding] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [addNote, setAddNote] = useState("");

  const refreshAgents = useCallback(async () => {
    try {
      const data = await employeesApi.list();
      setAgents(data.employees ?? []);
    } catch {
      /* sidecar down: keep the last list, Botz still shows */
    }
  }, []);

  useEffect(() => {
    void refreshAgents();
  }, [refreshAgents, view]);

  useEffect(() => {
    const handler = () => void refreshAgents();
    window.addEventListener("localbotz-agents-changed", handler);
    return () =>
      window.removeEventListener("localbotz-agents-changed", handler);
  }, [refreshAgents]);

  const suggestions = suggestedNotAdded(agents.map((a) => a.handle));
  const checkedSuggestions = suggestions.filter((t) =>
    checked.includes(t.handle),
  );

  async function addSuggested() {
    const { create, skipped } = planSuggestedAdd(
      checked,
      agents.map((a) => a.handle),
    );
    if (create.length === 0) return;
    setAdding(true);
    setAddNote("");
    const added: string[] = [];
    const failed: string[] = [];
    for (const t of create) {
      try {
        await employeesApi.create({
          handle: t.handle,
          name: t.name,
          role: t.role,
          department: t.department,
          model: t.model,
        });
        added.push(t.name);
      } catch (e) {
        failed.push(`${t.name}: ${(e as Error).message}`);
      }
    }
    await refreshAgents();
    window.dispatchEvent(new Event("localbotz-agents-changed"));
    setAdding(false);
    const parts: string[] = [];
    if (added.length) parts.push(`Added ${added.join(", ")}.`);
    if (skipped.length)
      parts.push(
        `${skipped.map((t) => t.name).join(", ")} already on your team.`,
      );
    if (failed.length) parts.push(failed.join(" "));
    setAddNote(parts.join(" "));
  }

  function pickAgent(handle: string) {
    void update({ homeAgentHandle: handle });
    onNavigate("home");
  }

  const upgradeCard = !iconsOnly && (
    <div className="px-2 pb-2">
      <div className="card !p-3">
        {plan === "team" && license.status === "active" ? (
          <>
            <div className="text-sm font-bold">Team plan</div>
            <div className="mt-1 text-xs text-gray-500">
              Every LocalBotz feature is unlocked for your team.
            </div>
            <button
              className="btn-ghost mt-2 w-full text-sm"
              onClick={() => onOpenSettings("account")}
            >
              Manage plan
            </button>
          </>
        ) : (
          <>
            <div className="text-sm font-bold">
              {license.status !== "active"
                ? "Not activated"
                : plan === "pro"
                  ? "Upgrade to Team"
                  : "Upgrade to unlock extended capabilities"}
            </div>
            <div className="mt-1 text-xs text-gray-500">
              {license.status === "active" && limits
                ? `${devicesUsed} of ${limits.devices ?? 1} device${limits.devices === 1 ? "" : "s"} · ${limits.bots ?? "∞"} bots · ${limits.routines ?? "∞"} routines`
                : license.status === "active"
                  ? "More agents, cloud models and team seats."
                  : "Activate to unlock your plan."}
            </div>
            <button
              className="btn-primary mt-2 w-full text-sm"
              onClick={onUpgrade}
            >
              Upgrade
            </button>
          </>
        )}
      </div>
    </div>
  );

  return (
    <aside
      className={`flex h-full flex-col border-r border-gray-200 bg-white dark:border-slate-700 dark:bg-slate-900 ${
        iconsOnly ? "w-16" : "w-60"
      }`}
    >
      <div className="flex items-center gap-2 px-3 pt-4 pb-2">
        <span
          className="flex h-9 w-9 items-center justify-center rounded-lg text-lg font-bold text-white"
          style={{ background: "var(--accent)" }}
        >
          L
        </span>
        {!iconsOnly && (
          <div className="leading-tight">
            <div className="font-bold text-gray-900 dark:text-white">LocalBotz</div>
            <div className="text-xs text-gray-500">Local-first agents</div>
          </div>
        )}
      </div>

      <nav className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
        {simple ? (
          <>
            <div className="space-y-0.5">
              {SIMPLE_ITEMS.map((item) => (
                <button
                  key={item.id}
                  className={`rail-btn ${view === item.id ? "active" : ""} ${
                    iconsOnly ? "justify-center" : ""
                  }`}
                  onClick={() => onNavigate(item.id)}
                  title={item.label}
                >
                  <span className="text-lg">{item.icon}</span>
                  {!iconsOnly && item.label}
                </button>
              ))}
              <button
                className={`rail-btn ${iconsOnly ? "justify-center" : ""}`}
                onClick={() => void update({ railSimple: false })}
                title="More — show every page"
              >
                <span className="text-lg">•••</span>
                {!iconsOnly && "More"}
              </button>
            </div>

            {!iconsOnly && (
              <>
                <button
                  className="flex w-full items-center gap-1 px-2 pt-4 pb-1 text-left text-xs font-semibold text-gray-500"
                  onClick={() => setAgentsOpen((v) => !v)}
                  aria-expanded={agentsOpen}
                >
                  Agents <span aria-hidden>{agentsOpen ? "▾" : "▸"}</span>
                </button>
                {agentsOpen && (
                  <div className="space-y-0.5">
                    <button
                      className={`rail-btn ${view === "home" && !settings.homeAgentHandle ? "active" : ""}`}
                      onClick={() => pickAgent("")}
                      title="Botz — your LocalBotz assistant"
                    >
                      <AgentAvatar name="Botz" emoji="🤖" />
                      <span className="truncate">Botz</span>
                    </button>
                    {agents.map((a) => (
                      <button
                        key={a.handle}
                        className={`rail-btn ${view === "home" && settings.homeAgentHandle === a.handle ? "active" : ""}`}
                        onClick={() => pickAgent(a.handle)}
                        title={`${a.name} — ${a.role}`}
                      >
                        <AgentAvatar
                          name={a.name}
                          emoji={
                            a.avatar?.emoji ??
                            DEPT_EMOJI[a.department.toLowerCase()] ??
                            "🧑‍💼"
                          }
                          color={a.avatar?.color}
                        />
                        <span className="truncate">{a.name}</span>
                      </button>
                    ))}
                    <button
                      className="rail-btn"
                      onClick={() => setCreateOpen(true)}
                      title="Add agent"
                    >
                      <span className="flex h-7 w-7 items-center justify-center text-lg">
                        +
                      </span>
                      Add agent
                    </button>
                  </div>
                )}

                {!settings.homeSuggestedDismissed &&
                  suggestions.length > 0 && (
                    <div className="card mt-4 !p-3" aria-label="Meet new friends">
                      <div className="flex items-start justify-between gap-2">
                        <div className="text-sm font-bold">Meet new friends</div>
                        <button
                          className="text-gray-400 hover:text-gray-700"
                          aria-label="Dismiss suggested agents"
                          onClick={() =>
                            void update({ homeSuggestedDismissed: true })
                          }
                        >
                          ✕
                        </button>
                      </div>
                      <div className="mt-2 space-y-2">
                        {suggestions.map((t) => (
                          <label
                            key={t.handle}
                            className="flex cursor-pointer items-center gap-2 text-sm"
                          >
                            <input
                              type="checkbox"
                              checked={checked.includes(t.handle)}
                              onChange={(e) =>
                                setChecked((prev) =>
                                  e.target.checked
                                    ? [...prev, t.handle]
                                    : prev.filter((h) => h !== t.handle),
                                )
                              }
                            />
                            <AgentAvatar
                              name={t.name}
                              emoji={t.emoji}
                              color={t.color}
                            />
                            <span className="min-w-0">
                              <span className="block font-medium">{t.name}</span>
                              <span className="block truncate text-xs text-gray-500">
                                {t.blurb}
                              </span>
                            </span>
                          </label>
                        ))}
                      </div>
                      <button
                        className="btn-primary mt-3 w-full text-sm"
                        disabled={adding || checkedSuggestions.length === 0}
                        onClick={() => void addSuggested()}
                      >
                        {adding
                          ? "Adding…"
                          : `Add ${checkedSuggestions.length}`}
                      </button>
                      {addNote && (
                        <p className="mt-2 text-xs text-gray-500">{addNote}</p>
                      )}
                    </div>
                  )}
                {addNote && suggestions.length === 0 && (
                  <p className="px-2 pt-2 text-xs text-gray-500">{addNote}</p>
                )}
              </>
            )}
          </>
        ) : (
          <>
            <button
              className={`rail-btn mb-1 ${iconsOnly ? "justify-center" : ""}`}
              onClick={() => void update({ railSimple: true })}
              title="Simple menu"
            >
              <span className="text-lg">🏠</span>
              {!iconsOnly && "Simple menu"}
            </button>
            {NAV_SECTIONS.map((section, sectionIndex) => (
              <div key={section.label ?? `section-${sectionIndex}`}>
                {section.label &&
                  (iconsOnly ? (
                    <div
                      className="mx-2 my-2 border-t border-gray-200 dark:border-slate-700"
                      title={section.label}
                      aria-label={section.label}
                    />
                  ) : (
                    <div className="px-2 pt-3 pb-1 text-[11px] font-bold tracking-wider text-gray-400 uppercase dark:text-slate-500">
                      {section.label}
                    </div>
                  ))}
                <div className="space-y-0.5">
                  {section.items.map((item) => (
                    <button
                      key={item.id}
                      className={`rail-btn ${view === item.id ? "active" : ""} ${
                        iconsOnly ? "justify-center" : ""
                      }`}
                      onClick={() => onNavigate(item.id)}
                      title={item.label}
                    >
                      <span className="text-lg">{item.icon}</span>
                      {!iconsOnly && item.label}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </>
        )}
      </nav>

      {iconsOnly
        ? !isPaid && (
            <div className="px-2 pb-2">
              <button
                className="btn-primary w-full px-0 text-center text-sm"
                onClick={onUpgrade}
                title="Upgrade"
              >
                ↑
              </button>
            </div>
          )
        : upgradeCard}

      <div className="border-t border-gray-200 px-2 py-2 dark:border-slate-700">
        <button
          className={`rail-btn ${view === "settings" ? "active" : ""} ${
            iconsOnly ? "justify-center" : ""
          }`}
          onClick={() => onOpenSettings("general")}
          title="Settings"
        >
          <span className="text-lg">⚙️</span>
          {!iconsOnly && "Settings"}
        </button>
        <AccountMenu
          license={license}
          iconsOnly={iconsOnly}
          onNavigateWorkspaces={() => onNavigate("workspaces")}
          onOpenSettings={onOpenSettings}
          onUpgrade={onUpgrade}
        />
      </div>
      {createOpen && (
        <CreateAgentDialog
          plan={plan}
          licenseStatus={license.status}
          onClose={() => setCreateOpen(false)}
          onCreated={(employee) => {
            void refreshAgents();
            pickAgent(employee.handle);
          }}
          onUpgrade={onUpgrade}
          onOpenFleet={() => {
            setCreateOpen(false);
            onNavigate("fleet");
          }}
        />
      )}
    </aside>
  );
}
