export type ViewId =
  | "home"
  | "sessions"
  | "bots"
  | "routines"
  | "artifacts"
  | "library"
  | "spaces"
  | "documents"
  | "images"
  | "videos"
  | "podcasts"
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
  | "office"
  | "office3d"
  | "goals"
  | "board"
  | "meetings"
  | "tasks"
  | "sales"
  | "outreach"
  | "marketing"
  | "employees"
  | "track"
  | "fleet"
  | "superagents"
  | "marketplace"
  | "agentscatalog"
  | "planner"
  | "designintelligence"
  | "multiagentrag"
  | "workspaces"
  | "quotations"
  | "invoices"
  | "email"
  | "reminders"
  | "officefiles"
  | "company"
  | "drawings"
  | "excel"
  | "word"
  | "feed"
  | "ideas"
  | "integrations"
  | "connectors"
  | "browseragent"
  | "coding"
  | "appbuilder"
  | "quota"
  | "plugins"
  | "builtintools"
  | "annotate"
  | "settings";

export interface Tab {
  id: string;
  title: string;
  view: ViewId;
  settingsPage?: string;
  /** Sessions tab opened for one bot's session (milestone 5). */
  sessionId?: string;
}

export interface NavItem {
  id: ViewId;
  label: string;
  icon: string;
}

export interface NavSection {
  /** Section heading in the rail; null for the unlabelled groups. */
  label: string | null;
  items: NavItem[];
}

/** Rail layout: the main screens, then Office (dashboard, goals,
 * board, meetings, tasks, sales, quotations, invoices, email,
 * reminders, office files, company), Create (drawings, Excel, Word,
 * canvas, video), Files, Media, Discover (Feed, Ideas), Connect
 * (hub, models, connections, integrations, connectors, browser
 * agent, team chat), then the rest. The existing Library screen
 * (connectors, skills and tools) keeps its name. */
export const NAV_SECTIONS: NavSection[] = [
  {
    label: null,
    items: [
      { id: "home", label: "Home", icon: "🏠" },
      { id: "bots", label: "Bots", icon: "🤖" },
      { id: "sessions", label: "Sessions", icon: "💬" },
      { id: "routines", label: "Routines", icon: "⏰" },
      { id: "artifacts", label: "Artifacts", icon: "📄" },
      { id: "library", label: "Library", icon: "📚" },
    ],
  },
  {
    label: "Office",
    items: [
      { id: "office3d", label: "3D Office", icon: "🏢" },
      { id: "office", label: "Dashboard", icon: "📋" },
      { id: "goals", label: "Goals", icon: "🎯" },
      { id: "board", label: "Board", icon: "📋" },
      { id: "meetings", label: "Meetings", icon: "🤝" },
      { id: "tasks", label: "Tasks", icon: "✅" },
      { id: "sales", label: "Sales", icon: "📈" },
      { id: "outreach", label: "Outreach", icon: "📣" },
      { id: "marketing", label: "Marketing Studio", icon: "🎨" },
      { id: "employees", label: "AI Employees", icon: "👥" },
      { id: "track", label: "Life Tracking", icon: "❤️" },
      { id: "fleet", label: "Fleet / Agent IDE", icon: "🚀" },
      { id: "superagents", label: "Super-Agents", icon: "🦸" },
      { id: "agentscatalog", label: "Agents", icon: "🧑‍🚀" },
      { id: "planner", label: "Planner", icon: "📒" },
      { id: "designintelligence", label: "Design Intelligence", icon: "🎨" },
      { id: "multiagentrag", label: "Multi-Agent RAG", icon: "🕸️" },
      { id: "marketplace", label: "Marketplace", icon: "🛍️" },
      { id: "workspaces", label: "Workspaces", icon: "🗂️" },
      { id: "quotations", label: "Quotations", icon: "🧾" },
      { id: "invoices", label: "Invoices", icon: "💵" },
      { id: "email", label: "Email", icon: "✉️" },
      { id: "reminders", label: "Reminders", icon: "🔔" },
      { id: "officefiles", label: "Office Files", icon: "🗂️" },
      { id: "company", label: "Company", icon: "🏢" },
    ],
  },
  {
    label: "Create",
    items: [
      { id: "drawings", label: "Drawings", icon: "📐" },
      { id: "excel", label: "Excel", icon: "📊" },
      { id: "word", label: "Word", icon: "📝" },
      { id: "canvas", label: "Canvas", icon: "🧩" },
      { id: "coding", label: "Coding Agent", icon: "💻" },
      { id: "appbuilder", label: "App Builder", icon: "🛠️" },
      { id: "annotate", label: "Annotate", icon: "🖍️" },
      { id: "videokit", label: "Video Kit", icon: "🎬" },
      { id: "youtube", label: "YouTube", icon: "▶️" },
    ],
  },
  {
    label: "Files",
    items: [
      { id: "spaces", label: "Spaces", icon: "🌐" },
      { id: "documents", label: "Documents", icon: "📄" },
    ],
  },
  {
    label: "Media",
    items: [
      { id: "images", label: "Images", icon: "🖼" },
      { id: "videos", label: "Videos", icon: "🎬" },
      { id: "podcasts", label: "Podcasts", icon: "🎙" },
    ],
  },
  {
    label: "Discover",
    items: [
      { id: "feed", label: "Feed", icon: "📰" },
      { id: "ideas", label: "Ideas", icon: "💡" },
    ],
  },
  {
    label: "Connect",
    items: [
      { id: "hub", label: "Hub", icon: "🛰️" },
      { id: "models", label: "Models", icon: "🧠" },
      { id: "connections", label: "Connections", icon: "🔌" },
      { id: "integrations", label: "Integrations", icon: "🔗" },
      { id: "connectors", label: "Connectors", icon: "🧰" },
      { id: "browseragent", label: "Browser Agent", icon: "🧭" },
      { id: "teamchat", label: "Team Chat", icon: "👥" },
      { id: "quota", label: "Quota", icon: "📊" },
      { id: "plugins", label: "Plugins", icon: "🧩" },
      { id: "builtintools", label: "Built-in Tools", icon: "🧰" },
    ],
  },
  {
    label: null,
    items: [
      { id: "notebook", label: "Notebook", icon: "📓" },
      { id: "memory", label: "Memory", icon: "🧠" },
      { id: "skills", label: "Skills", icon: "🧩" },
      { id: "addlink", label: "Add from link", icon: "🔗" },
      { id: "backup", label: "Backup & Safety", icon: "🛡️" },
      { id: "gitaccounts", label: "Git Accounts", icon: "🔀" },
      { id: "guide", label: "Guide", icon: "📖" },
    ],
  },
];

/** Flat list of every rail item, for lookups that do not care about
 * sections. */
export const NAV_ITEMS: NavItem[] = NAV_SECTIONS.flatMap(
  (section) => section.items,
);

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
  { id: "profile", label: "Profile", icon: "🪪" },
  { id: "account", label: "Account", icon: "👤" },
  { id: "models", label: "Models & providers", icon: "🧠" },
  { id: "service-model", label: "Service model", icon: "🎛️" },
  { id: "notifications", label: "Notifications", icon: "🔔" },
  { id: "memory", label: "Memory", icon: "📝" },
  { id: "environment", label: "Environment", icon: "🧪" },
  { id: "browser", label: "Browser", icon: "🧭" },
  { id: "browser-permissions", label: "Browser permissions", icon: "🌐" },
  { id: "credentials", label: "Secure credentials", icon: "🔐" },
  { id: "privacy-masking", label: "Privacy masking", icon: "🎭" },
  { id: "permissions", label: "Permissions", icon: "🛡️" },
  { id: "data-controls", label: "Data controls", icon: "🔒" },
  { id: "devices", label: "Devices", icon: "💻" },
  { id: "labels", label: "Labels", icon: "🏷️" },
  { id: "workspaces", label: "Workspaces", icon: "🗂️" },
  { id: "keyboard", label: "Keyboard shortcuts", icon: "⌨️" },
];
