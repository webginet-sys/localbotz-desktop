import { NAV_SECTIONS, type ViewId } from "../lib/nav";
import type { LicenseState } from "../lib/types";
import { useSettings } from "../lib/settings";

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
  const { settings } = useSettings();
  const iconsOnly = settings.railIconsOnly;
  const plan = license.claims?.plan ?? "free";
  const isPaid = plan !== "free" && license.status === "active";
  const limits = license.claims?.limits;
  const devicesUsed = license.claims ? 1 : 0;

  return (
    <aside
      className={`flex h-full flex-col border-r border-gray-200 bg-white dark:border-slate-700 dark:bg-slate-900 ${
        iconsOnly ? "w-16" : "w-56"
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
      </nav>

      {!isPaid && (
        <div className="px-2 pb-2">
          <div className="card !p-3">
            {!iconsOnly ? (
              <>
                <div className="text-sm font-bold">
                  {license.status === "active" ? "Free plan" : "Not activated"}
                </div>
                {license.status === "active" && limits ? (
                  <div className="mt-1 text-xs text-gray-500">
                    {devicesUsed} of {limits.devices ?? 1} device
                    {limits.devices === 1 ? "" : "s"} · {limits.bots ?? "∞"} bots ·{" "}
                    {limits.routines ?? "∞"} routines
                  </div>
                ) : (
                  <div className="mt-1 text-xs text-gray-500">
                    Activate to unlock your plan.
                  </div>
                )}
                <button className="btn-primary mt-2 w-full text-sm" onClick={onUpgrade}>
                  Upgrade
                </button>
              </>
            ) : (
              <button
                className="btn-primary w-full px-0 text-center text-sm"
                onClick={onUpgrade}
                title="Upgrade"
              >
                ↑
              </button>
            )}
          </div>
        </div>
      )}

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
        <button
          className={`rail-btn mt-0.5 ${iconsOnly ? "justify-center" : ""}`}
          onClick={() => onOpenSettings("account")}
          title="Account"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-full bg-teal-700 text-xs font-bold text-white">
            {license.claims?.sub?.slice(0, 2).toUpperCase() || "?"}
          </span>
          {!iconsOnly && (
            <span className="truncate text-sm">
              {license.claims?.sub || "Sign in"}
            </span>
          )}
        </button>
      </div>
    </aside>
  );
}
