export type ViewId =
  | "home"
  | "sessions"
  | "bots"
  | "routines"
  | "artifacts"
  | "library"
  | "hub"
  | "models"
  | "connections"
  | "settings";

export interface Tab {
  id: string;
  title: string;
  view: ViewId;
  settingsPage?: string;
  /** Sessions tab opened for one bot's session (milestone 5). */
  sessionId?: string;
}

export const NAV_ITEMS: { id: ViewId; label: string; icon: string }[] = [
  { id: "home", label: "Home", icon: "🏠" },
  { id: "bots", label: "Bots", icon: "🤖" },
  { id: "sessions", label: "Sessions", icon: "💬" },
  { id: "routines", label: "Routines", icon: "⏰" },
  { id: "artifacts", label: "Artifacts", icon: "📄" },
  { id: "library", label: "Library", icon: "📚" },
  { id: "hub", label: "Hub", icon: "🛰️" },
  { id: "models", label: "Models", icon: "🧠" },
  { id: "connections", label: "Connections", icon: "🔌" },
];

export const SETTINGS_PAGES: { id: string; label: string }[] = [
  { id: "general", label: "General" },
  { id: "appearance", label: "Appearance" },
  { id: "notifications", label: "Notifications" },
  { id: "memory", label: "Memory" },
  { id: "usage", label: "Usage" },
  { id: "account", label: "Account" },
  { id: "models", label: "Models" },
  { id: "environment", label: "Environment" },
  { id: "browser", label: "Browser" },
  { id: "devices", label: "Devices" },
  { id: "keyboard", label: "Keyboard shortcuts" },
  { id: "about", label: "About" },
];
