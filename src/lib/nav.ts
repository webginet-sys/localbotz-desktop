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
  | "teamchat"
  | "canvas"
  | "notebook"
  | "memory"
  | "skills"
  | "addlink"
  | "backup"
  | "gitaccounts"
  | "videokit"
  | "youtube"
  | "guide"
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
  { id: "teamchat", label: "Team Chat", icon: "👥" },
  { id: "canvas", label: "Canvas", icon: "🧩" },
  { id: "notebook", label: "Notebook", icon: "📓" },
  { id: "memory", label: "Memory", icon: "🧠" },
  { id: "skills", label: "Skills", icon: "🧩" },
  { id: "addlink", label: "Add from link", icon: "🔗" },
  { id: "backup", label: "Backup & Safety", icon: "🛡️" },
  { id: "gitaccounts", label: "Git Accounts", icon: "🔀" },
  { id: "videokit", label: "Video Kit", icon: "🎬" },
  { id: "youtube", label: "YouTube", icon: "▶️" },
  { id: "guide", label: "Guide", icon: "📖" },
];

export const SETTINGS_PAGES: { id: string; label: string; icon: string }[] = [
  { id: "general", label: "General", icon: "⚙️" },
  { id: "chat", label: "Chat", icon: "💬" },
  { id: "storage", label: "Storage", icon: "🗄️" },
  { id: "network", label: "Network", icon: "🌐" },
  { id: "usage", label: "Usage", icon: "📊" },
  { id: "about", label: "About", icon: "ℹ️" },
];

/** Extra LocalBotz settings kept below the main six. */
export const SETTINGS_PAGES_MORE: { id: string; label: string; icon: string }[] = [
  { id: "appearance", label: "Appearance", icon: "🎨" },
  { id: "account", label: "Account", icon: "👤" },
  { id: "models", label: "Models & providers", icon: "🧠" },
  { id: "notifications", label: "Notifications", icon: "🔔" },
  { id: "memory", label: "Memory", icon: "📝" },
  { id: "environment", label: "Environment", icon: "🧪" },
  { id: "browser", label: "Browser", icon: "🧭" },
  { id: "devices", label: "Devices", icon: "💻" },
  { id: "keyboard", label: "Keyboard shortcuts", icon: "⌨️" },
];
