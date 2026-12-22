import { useCallback, useEffect, useRef, useState } from "react";
import Rail from "./components/Rail";
import TitleTabs from "./components/TitleTabs";
import ReadOnlyBanner from "./components/ReadOnlyBanner";
import Sessions from "./pages/Sessions";
import Bots from "./pages/Bots";
import Routines from "./pages/Routines";
import Artifacts from "./pages/Artifacts";
import Library from "./pages/Library";
import Hub from "./pages/Hub";
import Models from "./pages/Models";
import Connections from "./pages/Connections";
import GitAccounts from "./pages/GitAccounts";
import TeamChat from "./pages/TeamChat";
import Canvas from "./pages/Canvas";
import Notebook from "./pages/Notebook";
import Memory from "./pages/Memory";
import Skills from "./pages/Skills";
import AddFromLink from "./pages/AddFromLink";
import BackupSafety from "./pages/BackupSafety";
import VideoKit from "./pages/VideoKit";
import YouTubeResearch from "./pages/YouTubeResearch";
import Guide from "./pages/Guide";
import { hub } from "./lib/hub";
import Settings from "./pages/settings/Settings";
import { SETTINGS_PAGES, type Tab, type ViewId } from "./lib/nav";
import { activate, heartbeat, loadLicenseState } from "./lib/license";
import { sidecar } from "./lib/sidecar";
import Home from "./pages/Home";
import { useSettings } from "./lib/settings";
import type { LicenseState } from "./lib/types";

const HEARTBEAT_INTERVAL_MS = 24 * 60 * 60 * 1000;

let tabCounter = 0;
function newTab(view: ViewId, settingsPage?: string, sessionId?: string): Tab {
  tabCounter += 1;
  const titles: Partial<Record<ViewId, string>> = {
    teamchat: "Team Chat",
    canvas: "Canvas",
    notebook: "Notebook",
    memory: "Memory",
    skills: "Skills",
    addlink: "Add from link",
    backup: "Backup & Safety",
    gitaccounts: "Git Accounts",
    videokit: "Video Kit",
    youtube: "YouTube",
  };
  const title =
    view === "settings"
      ? `Settings — ${SETTINGS_PAGES.find((p) => p.id === settingsPage)?.label ?? "General"}`
      : view === "sessions"
        ? `Session ${tabCounter}`
        : (titles[view] ?? view.charAt(0).toUpperCase() + view.slice(1));
  return { id: `tab-${tabCounter}`, title, view, settingsPage, sessionId };
}

export default function App() {
  const { settings } = useSettings();
  const [license, setLicense] = useState<LicenseState>({
    status: "unactivated",
    claims: null,
    token: null,
    reason: "Loading license…",
    keychain: null,
    lastHeartbeat: null,
  });
  const [tabs, setTabs] = useState<Tab[]>([newTab("home")]);
  const [activeTabId, setActiveTabId] = useState(tabs[0].id);
  const [sidebarHidden, setSidebarHidden] = useState(false);
  const [sidecarDown, setSidecarDown] = useState<string | null>(null);
  const [activationNotice, setActivationNotice] = useState("");
  const licenseRef = useRef(license);
  licenseRef.current = license;

  const activeTab = tabs.find((t) => t.id === activeTabId) ?? tabs[0];
  const readOnly = license.status !== "active";

  const openView = useCallback((view: ViewId, settingsPage?: string, sessionId?: string) => {
    setTabs((prev) => {
      const existing = prev.find(
        (t) => t.view === view && t.settingsPage === settingsPage && t.sessionId === sessionId,
      );
      if (existing) {
        setActiveTabId(existing.id);
        return prev;
      }
      const tab = newTab(view, settingsPage, sessionId);
      setActiveTabId(tab.id);
      return [...prev, tab];
    });
  }, []);

  // A bot's Open button: its session opens as its own tab.
  const openSession = useCallback(
    (sessionId: string) => openView("sessions", undefined, sessionId),
    [openView],
  );

  const openSettings = useCallback(
    (page: string) => openView("settings", page),
    [openView],
  );

  // Load the license state on start.
  useEffect(() => {
    const handler = (e: Event) => {
      const view = (e as CustomEvent).detail as ViewId;
      if (view) openView(view);
    };
    window.addEventListener("localbotz-open-view", handler);
    return () => window.removeEventListener("localbotz-open-view", handler);
  }, [openView]);

  useEffect(() => {
    let cancelled = false;
    loadLicenseState()
      .then((state) => {
        if (!cancelled) setLicense(state);
        // Update check on start (once, non-blocking, silent on
        // failure): the sidecar verifies the manifest and records an
        // "update available" notification when that module exists.
        // The state is also shown in Settings → About either way.
        sidecar.updatesLatest(true).catch(() => {});
      })
      .catch((e: Error) => {
        if (!cancelled) {
          setSidecarDown(e.message);
          setLicense((s) => ({ ...s, reason: `Sidecar unreachable: ${e.message}` }));
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Merged licensing: tell Creator Hub which LocalBotz plan is
  // active so hub limits follow the plan (no second hub license).
  useEffect(() => {
    if (license.claims?.plan) void hub.pushPlan(license.claims.plan);
  }, [license.claims?.plan]);

  // Heartbeat: once on start when activated, then every 24h.
  useEffect(() => {
    if (license.status !== "active") return;
    let timer: ReturnType<typeof setInterval> | undefined;
    heartbeat()
      .then(({ state }) => setLicense(state))
      .catch(() => {
        /* offline — the stored token still works until offline_until */
      });
    timer = setInterval(() => {
      heartbeat()
        .then(({ state }) => setLicense(state))
        .catch(() => {});
    }, HEARTBEAT_INTERVAL_MS);
    return () => {
      if (timer) clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [license.status === "active"]);

  // Deep link: localbotz://activate?code=...
  // In Tauri this comes from the deep-link plugin; in a browser (dev /
  // preview) the same handler runs for a custom window event, which is
  // also how the e2e test delivers the code.
  useEffect(() => {
    let unlisten: (() => void) | undefined;
    const handleCode = async (code: string) => {
      setActivationNotice("Activation code received — activating…");
      try {
        const state = await activate({ code });
        setActivationNotice(`Activated — ${state.claims?.plan ?? ""} plan.`);
        setLicense(state);
        openSettings("account");
      } catch (e) {
        setActivationNotice(`Activation failed: ${(e as Error).message}`);
      }
    };
    const onCustom = (e: Event) => {
      const code = (e as CustomEvent<string>).detail;
      if (code) void handleCode(code);
    };
    window.addEventListener("localbotz-activate", onCustom);
    // Tauri deep-link plugin, when present.
    import("@tauri-apps/plugin-deep-link")
      .then((mod) =>
        mod.onOpenUrl((urls: string[]) => {
          for (const raw of urls) {
            try {
              const url = new URL(raw);
              if (url.protocol === "localbotz:") {
                const code = url.searchParams.get("code");
                if (code) void handleCode(code);
              }
            } catch {
              /* ignore malformed deep links */
            }
          }
        }),
      )
      .then((fn) => {
        unlisten = fn;
      })
      .catch(() => {
        /* not running under Tauri — browser fallback above applies */
      });
    return () => {
      window.removeEventListener("localbotz-activate", onCustom);
      unlisten?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const closeTab = (id: string) => {
    setTabs((prev) => {
      if (prev.length <= 1) return prev;
      const next = prev.filter((t) => t.id !== id);
      if (id === activeTabId) setActiveTabId(next[next.length - 1].id);
      return next;
    });
  };

  // Keyboard shortcuts (from Settings → Keyboard shortcuts).
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      const combo = [
        e.ctrlKey || e.metaKey ? "Ctrl" : "",
        e.altKey ? "Alt" : "",
        e.shiftKey ? "Shift" : "",
        e.key.length === 1 ? e.key.toUpperCase() : e.key,
      ]
        .filter(Boolean)
        .join("+");
      const s = settings.shortcuts;
      if (combo === s.newChat) {
        e.preventDefault();
        openView("sessions");
      } else if (combo === s.newBot) {
        e.preventDefault();
        openView("bots");
      } else if (combo === s.toggleSidebar) {
        e.preventDefault();
        setSidebarHidden((v) => !v);
      } else if (combo === s.openSettings) {
        e.preventDefault();
        openSettings("general");
      } else if (combo === s.stopRun) {
        e.preventDefault();
        window.dispatchEvent(new Event("localbotz-stop-run"));
      } else if (combo === s.closeTab) {
        e.preventDefault();
        // Refuses the last tab: closeTab is a no-op at one tab.
        closeTab(activeTabId);
      } else if (combo === s.nextTab || combo === s.previousTab) {
        e.preventDefault();
        const idx = tabs.findIndex((t) => t.id === activeTabId);
        if (idx >= 0 && tabs.length > 1) {
          const dir = combo === s.nextTab ? 1 : -1;
          setActiveTabId(tabs[(idx + dir + tabs.length) % tabs.length].id);
        }
      } else if (combo === s.searchSessions) {
        e.preventDefault();
        openView("sessions");
        // Sessions remounts when its tab opens, so focus the search
        // after the render lands.
        setTimeout(
          () => window.dispatchEvent(new Event("localbotz-focus-session-search")),
          50,
        );
      }
      // Unbound ("") never matches a combo, so it means disabled.
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [settings.shortcuts, openView, openSettings, tabs, activeTabId, closeTab]);

  const reconnect = async () => {
    try {
      const { state } = await heartbeat();
      setLicense(state);
      setActivationNotice("License refreshed.");
    } catch (e) {
      setActivationNotice(`Could not reach the license server: ${(e as Error).message}`);
    }
  };

  return (
    <div className="flex h-screen overflow-hidden bg-[#f7fafa] text-gray-900 dark:bg-slate-950 dark:text-gray-100">
      {!sidebarHidden && (
        <Rail
          view={activeTab.view}
          onNavigate={openView}
          license={license}
          onOpenSettings={openSettings}
          onUpgrade={() =>
            window.open("https://localbotz.io/pricing.html", "_blank", "noopener")
          }
        />
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <TitleTabs
          tabs={tabs}
          activeId={activeTab.id}
          onSelect={setActiveTabId}
          onClose={closeTab}
          onNew={() => openView("sessions")}
        />
        <ReadOnlyBanner
          license={license}
          onReconnect={reconnect}
          onSignIn={() => openSettings("account")}
        />
        {sidecarDown && (
          <div className="bg-red-50 px-4 py-2 text-sm text-red-800">
            The local sidecar is not reachable ({sidecarDown}). Settings,
            license and usage are unavailable until it is running — start it
            with <code>npm run sidecar</code>.
          </div>
        )}
        {activationNotice && (
          <div className="bg-teal-50 px-4 py-1.5 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
            {activationNotice}
          </div>
        )}
        <main className="min-h-0 flex-1 overflow-y-auto bg-[#f7fafa] dark:bg-slate-950">
          {activeTab.view === "home" && (
            <Home onOpenSessions={() => openView("sessions")} />
          )}
          {activeTab.view === "sessions" && (
            <Sessions
              readOnly={readOnly}
              onOpenSettings={openSettings}
              openSessionId={activeTab.sessionId}
            />
          )}
          {activeTab.view === "bots" && (
            <Bots license={license} readOnly={readOnly} onOpenSession={openSession} />
          )}
          {activeTab.view === "routines" && <Routines readOnly={readOnly} />}
          {activeTab.view === "artifacts" && (
            <Artifacts onOpenSessions={() => openView("sessions")} />
          )}
          {activeTab.view === "library" && (
            <Library license={license} readOnly={readOnly} />
          )}
          {activeTab.view === "hub" && (
            <Hub
              license={license}
              readOnly={readOnly}
              onOpenSessions={() => openView("sessions")}
              onOpenSettings={openSettings}
            />
          )}
          {activeTab.view === "models" && (
            <Models
              readOnly={readOnly}
              onOpenHub={() => openView("hub")}
              onOpenSettings={openSettings}
            />
          )}
          {activeTab.view === "connections" && (
            <Connections readOnly={readOnly} />
          )}
          {activeTab.view === "teamchat" && (
            <TeamChat readOnly={readOnly} />
          )}
          {activeTab.view === "canvas" && <Canvas readOnly={readOnly} />}
          {activeTab.view === "notebook" && (
            <Notebook readOnly={readOnly} />
          )}
          {activeTab.view === "memory" && (
            <Memory readOnly={readOnly} />
          )}
          {activeTab.view === "skills" && (
            <Skills readOnly={readOnly} />
          )}
          {activeTab.view === "addlink" && (
            <AddFromLink readOnly={readOnly} />
          )}
          {activeTab.view === "backup" && (
            <BackupSafety readOnly={readOnly} />
          )}
          {activeTab.view === "gitaccounts" && (
            <GitAccounts readOnly={readOnly} />
          )}
          {activeTab.view === "videokit" && <VideoKit readOnly={readOnly} />}
          {activeTab.view === "youtube" && (
            <YouTubeResearch readOnly={readOnly} />
          )}
          {activeTab.view === "guide" && <Guide />}
          {activeTab.view === "settings" && (
            <Settings
              page={activeTab.settingsPage ?? "general"}
              onNavigate={(page) => openView("settings", page)}
              license={license}
              onLicenseChange={setLicense}
            />
          )}
        </main>
      </div>
    </div>
  );
}
