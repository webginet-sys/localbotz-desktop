import { SETTINGS_PAGES } from "../../lib/nav";
import type { LicenseState } from "../../lib/types";
import General from "./General";
import Appearance from "./Appearance";
import Notifications from "./Notifications";
import Memory from "./Memory";
import Usage from "./Usage";
import Account from "./Account";
import Models from "./Models";
import Environment from "./Environment";
import Browser from "./Browser";
import Devices from "./Devices";
import Keyboard from "./Keyboard";
import About from "./About";

export default function Settings({
  page,
  onNavigate,
  license,
  onLicenseChange,
}: {
  page: string;
  onNavigate: (page: string) => void;
  license: LicenseState;
  onLicenseChange: (s: LicenseState) => void;
}) {
  return (
    <div className="flex h-full">
      <aside className="w-52 shrink-0 border-r border-gray-200 bg-white px-2 py-4 dark:border-slate-700 dark:bg-slate-900">
        <div className="px-2 pb-2 text-xs font-bold uppercase tracking-wide text-gray-400">
          Settings
        </div>
        {SETTINGS_PAGES.map((p) => (
          <button
            key={p.id}
            className={`rail-btn ${page === p.id ? "active" : ""}`}
            onClick={() => onNavigate(p.id)}
          >
            {p.label}
          </button>
        ))}
      </aside>
      <div className="flex-1 overflow-y-auto">
        {page === "general" && <General />}
        {page === "appearance" && <Appearance />}
        {page === "notifications" && <Notifications />}
        {page === "memory" && <Memory />}
        {page === "usage" && <Usage />}
        {page === "account" && <Account license={license} onLicenseChange={onLicenseChange} />}
        {page === "models" && <Models />}
        {page === "environment" && <Environment />}
        {page === "browser" && <Browser />}
        {page === "devices" && <Devices />}
        {page === "keyboard" && <Keyboard />}
        {page === "about" && <About />}
      </div>
    </div>
  );
}
