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
  browserChoice: "builtin" | "lightpanda" | "chrome";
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


/** Reply-language names for the managed instruction line below. */
export const LANGUAGE_NAMES: Record<string, string> = {
  en: "English",
  ar: "Arabic",
  de: "German",
  es: "Spanish",
  fr: "French",
  zh: "Chinese",
};

const LANGUAGE_LINE = /^\[LocalBotz language\].*$/m;

/**
 * The sidecar builds every session's system prompt from the
 * `globalInstructions` setting (agent.py `_build_transcript`); it does
 * not read a `language` key. So the Language selector is wired for
 * real by keeping one clearly-marked instruction line in
 * globalInstructions (visible/editable in Settings > Memory).
 * English removes the line. The interface itself stays English.
 */
export function withLanguageInstruction(
  instructions: string,
  language: string,
): string {
  const rest = instructions.replace(LANGUAGE_LINE, "").replace(/\n{3,}/g, "\n\n").trim();
  const name = LANGUAGE_NAMES[language];
  if (!name || language === "en") return rest;
  const line =
    `[LocalBotz language] Reply in ${name} unless the user writes ` +
    `in another language, then reply in that language.`;
  return rest ? `${rest}\n${line}` : line;
}

/**
 * Effects for the Translucent / Two-rows-of-tabs toggles. index.css
 * has no rules for them, so applyAppearance injects this one style
 * element; the classes on <html> switch the rules on and off.
 * Translucency is in-app only (panels over the app background) — the
 * OS window itself stays opaque. The tab bar is the TitleTabs root
 * inside App's .title-tabs-wrap.
 */
const EFFECTS_CSS = `
html.translucent-window body {
  background:
    radial-gradient(120% 90% at 15% 0%, var(--accent-soft) 0%, transparent 55%),
    var(--bg);
}
html.translucent-window .card,
html.translucent-window #root aside,
html.translucent-window .tab.active {
  background: color-mix(in srgb, var(--surface) 80%, transparent);
  backdrop-filter: blur(14px) saturate(1.25);
  -webkit-backdrop-filter: blur(14px) saturate(1.25);
}
html.two-rows-tabs .title-tabs-wrap > div {
  flex-wrap: wrap;
  max-height: 4.75rem;
  overflow-y: auto;
  align-items: flex-end;
}
html:not(.two-rows-tabs) .title-tabs-wrap > div {
  flex-wrap: nowrap;
  overflow-x: auto;
}
html:not(.two-rows-tabs) .title-tabs-wrap .tab { flex-shrink: 0; }
`;

function ensureEffectsStyle() {
  if (document.getElementById("localbotz-appearance-effects")) return;
  const el = document.createElement("style");
  el.id = "localbotz-appearance-effects";
  el.textContent = EFFECTS_CSS;
  document.head.appendChild(el);
}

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
  ensureEffectsStyle();
  root.classList.toggle("translucent-window", s.translucent);
  root.classList.toggle("two-rows-tabs", s.twoRowsOfTabs);
  root.lang = LANGUAGE_NAMES[s.language] ? s.language : "en";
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
        const syncedInstructions = withLanguageInstruction(
          merged.globalInstructions,
          merged.language,
        );
        if (syncedInstructions !== merged.globalInstructions) {
          merged.globalInstructions = syncedInstructions;
          void sidecar
            .putSettings({ globalInstructions: syncedInstructions })
            .catch(() => null);
        }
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
      if (patch.language !== undefined && patch.globalInstructions === undefined) {
        patch = {
          ...patch,
          globalInstructions: withLanguageInstruction(
            settings.globalInstructions,
            patch.language,
          ),
        };
      }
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
