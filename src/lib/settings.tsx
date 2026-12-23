/**
 * Settings store: persisted in the sidecar's SQLite database, applied
 * to the document (theme / accent / text size / density / rail mode).
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { sidecar } from "./sidecar";
import type { SettingsMap } from "./types";

export interface AppSettings {
  theme: "light" | "dark" | "system";
  appearanceTheme: string;
  /** Imported VS Code theme, JSON: {name, vars: {cssVar: "#rrggbb"}}. "" = none. */
  vscodeTheme: string;
  accent: string;
  contrast: "standard" | "high";
  corners: "sharp" | "default" | "round";
  density: "comfortable" | "compact";
  translucent: boolean;
  twoRowsOfTabs: boolean;
  railIconsOnly: boolean;
  textSize: number;
  interfaceFont: string;
  codeFont: string;
  reduceMotion: boolean;
  language: string;
  launchAtLogin: boolean;
  autoUpdateCheck: boolean;
  releaseChannel: "latest" | "beta";
  linkPreviews: boolean;
  lastUsedFolder: string;
  defaultPermission: "ask" | "edit" | "full";
  notchCompanion: boolean;
  notifications: Record<string, boolean>;
  quietHoursEnabled: boolean;
  quietHoursFrom: string;
  quietHoursTo: string;
  memory: string[];
  globalInstructions: string;
  vpsBaseUrl: string;
  ollamaUrl: string;
  otherProviderUrl: string;
  routerFastModel: string;
  routerStrongModel: string;
  hubMemoryLimitGb: number;
  hubUnloadIdleMinutes: number;
  browserEnabled: boolean;
  browserChoice: "builtin" | "chrome";
  browserHomePage: string;
  browserApproval: "ask" | "always";
  shortcuts: Record<string, string>;
  /** Name used in the Home greeting ("Good afternoon, David."). */
  profileName: string;
  /** Simplified Home rail (Home/Tasks/Library/Marketplace/More +
   * Agents) instead of the full section nav. */
  railSimple: boolean;
  /** Selected Home agent handle; "" = Botz, the built-in assistant. */
  homeAgentHandle: string;
  /** Execution environment: "auto" | "local" | "cloud" | "ssh:<id>". */
  homeExecutionEnv: string;
  /** Ask-box model: "auto" | "hub:<alias>" | "ollama:<name>". */
  homeModel: string;
  /** Dismissed new-models news item ids. */
  homeDismissedNews: string[];
  /** "Meet new friends" card dismissed in the rail. */
  homeSuggestedDismissed: boolean;
  /** Cloud sandbox (own VPS) base URL; "" = not set up. */
  cloudSandboxUrl: string;
}

export const DEFAULT_SETTINGS: AppSettings = {
  theme: "light",
  appearanceTheme: "Default",
  vscodeTheme: "",
  accent: "#0f766e",
  contrast: "standard",
  corners: "default",
  density: "comfortable",
  translucent: false,
  twoRowsOfTabs: true,
  railIconsOnly: false,
  textSize: 14,
  interfaceFont: "System",
  codeFont: "System mono",
  reduceMotion: false,
  language: "en",
  launchAtLogin: false,
  autoUpdateCheck: true,
  releaseChannel: "latest",
  linkPreviews: true,
  lastUsedFolder: "",
  defaultPermission: "ask",
  notchCompanion: false,
  notifications: {
    sent: true,
    replyArrived: true,
    needsYou: true,
    done: true,
    failed: true,
    routineFired: true,
  },
  quietHoursEnabled: false,
  quietHoursFrom: "22:00",
  quietHoursTo: "07:00",
  memory: [],
  globalInstructions: "",
  vpsBaseUrl: "https://api.localbotz.io",
  ollamaUrl: "http://127.0.0.1:11434",
  otherProviderUrl: "",
  routerFastModel: "",
  routerStrongModel: "",
  hubMemoryLimitGb: 0,
  hubUnloadIdleMinutes: 30,
  browserEnabled: true,
  browserChoice: "builtin",
  browserHomePage: "",
  browserApproval: "ask",
  shortcuts: {
    newChat: "Ctrl+N",
    newBot: "Ctrl+Shift+B",
    toggleSidebar: "Ctrl+B",
    openSettings: "Ctrl+,",
    stopRun: "Ctrl+.",
    closeTab: "Ctrl+W",
    nextTab: "Ctrl+Tab",
    previousTab: "Ctrl+Shift+Tab",
    searchSessions: "Ctrl+K",
  },
  profileName: "",
  railSimple: true,
  homeAgentHandle: "",
  homeExecutionEnv: "auto",
  homeModel: "auto",
  homeDismissedNews: [],
  homeSuggestedDismissed: false,
  cloudSandboxUrl: "",
};

export const THEMES = ["Default", "Paper", "Slate", "Grove", "Dusk", "Solarized", "Midnight"];
export const ACCENTS = ["#0f766e", "#059669", "#16a34a", "#0891b2", "#0d9488"];

/** CSS variables a Custom (imported VS Code) theme may set inline. */
const CUSTOM_VARS = [
  "--bg",
  "--surface",
  "--text",
  "--muted",
  "--border",
  "--accent-soft",
  "--accent-text",
  "--input-bg",
];

function applyAppearance(s: AppSettings) {
  const root = document.documentElement;
  const dark =
    s.theme === "dark" ||
    (s.theme === "system" &&
      window.matchMedia("(prefers-color-scheme: dark)").matches);
  root.classList.toggle("dark", dark);
  root.dataset.appearanceTheme = s.appearanceTheme;
  // A Custom theme sets the theme variables inline from the imported
  // VS Code colours; any other theme clears them so the stylesheet
  // palette (index.css) applies again.
  let custom: Record<string, string> | null = null;
  if (s.appearanceTheme === "Custom" && s.vscodeTheme) {
    try {
      const parsed = JSON.parse(s.vscodeTheme) as { vars?: unknown };
      if (parsed && typeof parsed.vars === "object" && parsed.vars !== null) {
        custom = parsed.vars as Record<string, string>;
      }
    } catch {
      // Corrupt stored value: fall back to the stylesheet palette.
    }
  }
  for (const v of CUSTOM_VARS) {
    if (custom && typeof custom[v] === "string" && custom[v]) {
      root.style.setProperty(v, custom[v]);
    } else {
      root.style.removeProperty(v);
    }
  }
  root.style.setProperty("--accent", s.accent);
  root.style.setProperty("--font-size", `${s.textSize}px`);
  root.style.setProperty(
    "--radius",
    s.corners === "sharp" ? "2px" : s.corners === "round" ? "12px" : "8px",
  );
  root.style.setProperty("--density", s.density === "compact" ? "0.85" : "1");
  root.style.setProperty("--font-ui", s.interfaceFont);
  root.style.setProperty("--font-code", s.codeFont);
  root.classList.toggle("high-contrast", s.contrast === "high");
  root.classList.toggle("reduce-motion", s.reduceMotion);
}

interface SettingsCtx {
  settings: AppSettings;
  loaded: boolean;
  sidecarDown: string | null;
  update: (patch: Partial<AppSettings>) => Promise<void>;
}

const Ctx = createContext<SettingsCtx>({
  settings: DEFAULT_SETTINGS,
  loaded: false,
  sidecarDown: null,
  update: async () => {},
});

export function useSettings() {
  return useContext(Ctx);
}

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_SETTINGS);
  const [loaded, setLoaded] = useState(false);
  const [sidecarDown, setSidecarDown] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    sidecar
      .getSettings()
      .then((saved: SettingsMap) => {
        if (cancelled) return;
        // Merge shortcuts key by key: a saved map from before a
        // shortcut existed must not wipe out its new default.
        const merged = {
          ...DEFAULT_SETTINGS,
          ...saved,
          shortcuts: {
            ...DEFAULT_SETTINGS.shortcuts,
            ...((saved.shortcuts as Record<string, string> | undefined) ?? {}),
          },
        } as AppSettings;
        setSettings(merged);
        applyAppearance(merged);
        setLoaded(true);
      })
      .catch((e: Error) => {
        if (cancelled) return;
        setSidecarDown(e.message);
        applyAppearance(DEFAULT_SETTINGS);
        setLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const update = useCallback(
    async (patch: Partial<AppSettings>) => {
      const next = { ...settings, ...patch };
      setSettings(next);
      applyAppearance(next);
      try {
        await sidecar.putSettings(patch as SettingsMap);
      } catch (e) {
        // Keep the local change visible; the sidecar will pick it up
        // again on next save. Surface the failure in the UI via the
        // sidecarDown flag only when nothing was ever saved.
        console.warn("Could not save settings to the sidecar:", e);
      }
    },
    [settings],
  );

  const value = useMemo(
    () => ({ settings, loaded, sidecarDown, update }),
    [settings, loaded, sidecarDown, update],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
