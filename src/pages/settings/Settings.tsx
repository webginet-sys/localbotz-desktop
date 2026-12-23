import { SETTINGS_PAGES, SETTINGS_PAGES_MORE } from "../../lib/nav";
import type { LicenseState } from "../../lib/types";
import General from "./General";
import Chat from "./Chat";
import Storage from "./Storage";
import Network from "./Network";
import Appearance from "./Appearance";
import Notifications from "./Notifications";
import Memory from "./Memory";
import Usage from "./Usage";
import Account from "./Account";
import Profile from "./Profile";
import Models from "./Models";
import ServiceModel from "./ServiceModel";
import Environment from "./Environment";
import Browser from "./Browser";
import Devices from "./Devices";
import Keyboard from "./Keyboard";
import About from "./About";
import SecureCredentials from "./SecureCredentials";
import Permissions from "./Permissions";
import DataControls from "./DataControls";
import BrowserPermissions from "./BrowserPermissions";
import PrivacyMasking from "./PrivacyMasking";
import Labels from "./Labels";
import Workspaces from "../Workspaces";

const KNOWN_PAGES = new Set(
  [...SETTINGS_PAGES, ...SETTINGS_PAGES_MORE].map((p) => p.id),
);

/** Settings shell: left nav (General / Chat / Storage / Network /
 * Usage / About first, then the rest of LocalBotz settings),
 * content cards on the right. */
export default function Settings({
  page,
  onNavigate,
  license,
  onLicenseChange,
  readOnly = false,
}: {
  page: string;
  onNavigate: (page: string) => void;
  license: LicenseState;
  onLicenseChange: (s: LicenseState) => void;
  readOnly?: boolean;
}) {
  const navButton = (p: { id: string; label: string; icon: string }) => (
    <button
      key={p.id}
      className={`rail-btn ${page === p.id ? "active" : ""}`}
      onClick={() => onNavigate(p.id)}
    >
      <span aria-hidden>{p.icon}</span>
      {p.label}
    </button>
  );
  return (
    <div className="flex h-full">
      <aside className="w-52 shrink-0 overflow-y-auto border-r border-gray-200 bg-white px-2 py-4 dark:border-slate-700 dark:bg-slate-900">
        <div className="px-2 pb-2 text-lg font-bold">Settings</div>
        {SETTINGS_PAGES.map(navButton)}
        <div className="px-2 pt-4 pb-1 text-xs font-bold uppercase tracking-wide text-gray-400">
          More
        </div>
        {SETTINGS_PAGES_MORE.map(navButton)}
      </aside>
      <div className="flex-1 overflow-y-auto">
        {page === "general" && <General />}
        {page === "chat" && <Chat />}
        {page === "storage" && <Storage />}
        {page === "network" && <Network />}
        {page === "appearance" && <Appearance />}
        {page === "notifications" && <Notifications />}
        {page === "memory" && <Memory />}
        {page === "usage" && <Usage />}
        {page === "profile" && <Profile readOnly={readOnly} />}
        {page === "labels" && <Labels readOnly={readOnly} />}
        {page === "workspaces" && <Workspaces readOnly={readOnly} />}
        {page === "account" && <Account license={license} onLicenseChange={onLicenseChange} />}
        {page === "models" && <Models />}
        {page === "service-model" && <ServiceModel />}
        {page === "environment" && <Environment />}
        {page === "browser" && <Browser />}
        {page === "browser-permissions" && (
          <BrowserPermissions readOnly={readOnly} />
        )}
        {page === "credentials" && <SecureCredentials readOnly={readOnly} />}
        {page === "privacy-masking" && <PrivacyMasking readOnly={readOnly} />}
        {page === "permissions" && <Permissions readOnly={readOnly} />}
        {page === "data-controls" && <DataControls readOnly={readOnly} />}
        {page === "devices" && <Devices />}
        {page === "keyboard" && <Keyboard />}
        {page === "about" && <About />}
        {!KNOWN_PAGES.has(page) && (
          <div className="mx-auto max-w-3xl px-6 py-8">
            <div className="card">
              <h1 className="page-title">Unknown settings page</h1>
              <p className="page-sub">
                There is no settings page called “{page}”. It may have been
                renamed or removed.
              </p>
              <button
                className="btn-primary mt-4"
                onClick={() => onNavigate("general")}
              >
                Go to General settings
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
