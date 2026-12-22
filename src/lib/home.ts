/**
 * Home screen logic: greeting, execution-environment selection,
 * suggested agent templates and the new-models news bar.
 * Pure functions only (no imports) so scripts/test-home.mjs can
 * unit-test them under Node type stripping.
 * Original Webginet Team implementation.
 */

// -- greeting --------------------------------------------------------

/** Time-of-day greeting. Boundaries: morning before 12:00,
 * afternoon 12:00–17:59, evening from 18:00. */
export function greetingForHour(hour: number): string {
  const h = ((Math.floor(hour) % 24) + 24) % 24;
  if (h < 12) return "Good morning";
  if (h < 18) return "Good afternoon";
  return "Good evening";
}

/** First name from a profile name or an account subject (email).
 * Returns "" when nothing usable is known — the greeting then
 * stands alone instead of inventing a name. */
export function displayFirstName(
  profileName?: string | null,
  accountSubject?: string | null,
): string {
  const profile = (profileName ?? "").trim();
  if (profile) return profile.split(/\s+/)[0];
  const sub = (accountSubject ?? "").trim();
  if (!sub) return "";
  const local = sub.includes("@") ? sub.split("@")[0] : sub;
  // Subjects that are ids/hashes are not names.
  if (/^[0-9a-f-]{16,}$/i.test(local) || /^\d+$/.test(local)) return "";
  const first = local.split(/[._\-+ ]+/).filter(Boolean)[0] ?? "";
  if (!first) return "";
  return first.charAt(0).toUpperCase() + first.slice(1);
}

export function greetingLine(
  date: Date,
  profileName?: string | null,
  accountSubject?: string | null,
): string {
  const name = displayFirstName(profileName, accountSubject);
  const base = greetingForHour(date.getHours());
  return name ? `${base}, ${name}.` : `${base}.`;
}

// -- execution environment -------------------------------------------

export type EnvKind = "auto" | "local" | "cloud" | "ssh";

export interface EnvSelection {
  kind: EnvKind;
  /** Fleet SSH host id, only for kind "ssh". */
  hostId?: string;
}

/** Persisted form (settings.homeExecutionEnv): "auto" | "local" |
 * "cloud" | "ssh:<hostId>". Unknown values fall back to auto. */
export function parseEnvSelection(raw?: string | null): EnvSelection {
  const value = (raw ?? "").trim();
  if (value === "local") return { kind: "local" };
  if (value === "cloud") return { kind: "cloud" };
  if (value.startsWith("ssh:") && value.length > 4) {
    return { kind: "ssh", hostId: value.slice(4) };
  }
  return { kind: "auto" };
}

export function serializeEnvSelection(sel: EnvSelection): string {
  if (sel.kind === "ssh") {
    return sel.hostId ? `ssh:${sel.hostId}` : "auto";
  }
  return sel.kind;
}

export interface EnvHost {
  id: string;
  name: string;
  host: string;
}

export interface ResolvedEnv {
  /** Where the task will actually run. */
  effective: "local" | "cloud" | "ssh";
  label: string;
  /** Honest one-line status shown under the ask box / in results. */
  status: string;
  /** False when sending must wait for setup (never fake a run). */
  ready: boolean;
  host?: EnvHost;
}

/** Resolve a selection against what is really configured.
 * Auto picks this computer (the desktop app is already here);
 * cloud needs a sandbox URL; ssh needs the host to still exist. */
export function resolveEnv(
  sel: EnvSelection,
  hosts: EnvHost[],
  cloudSandboxUrl?: string | null,
): ResolvedEnv {
  if (sel.kind === "cloud") {
    const url = (cloudSandboxUrl ?? "").trim();
    if (!url) {
      return {
        effective: "cloud",
        label: "Cloud sandbox",
        status:
          "Cloud sandbox is not set up yet — add your sandbox (VPS) URL to run tasks there.",
        ready: false,
      };
    }
    return {
      effective: "cloud",
      label: "Cloud sandbox",
      status: `Runs on your cloud sandbox at ${url}.`,
      ready: true,
    };
  }
  if (sel.kind === "ssh") {
    const host = hosts.find((h) => h.id === sel.hostId);
    if (!host) {
      return {
        effective: "ssh",
        label: "Cloud machine",
        status:
          "That cloud machine is no longer in your Fleet hosts — pick another machine or add it in Fleet.",
        ready: false,
      };
    }
    return {
      effective: "ssh",
      label: host.name || host.host,
      status: `Runs on ${host.name || host.host} over SSH — remote runs ask for your approval in Fleet first.`,
      ready: true,
      host,
    };
  }
  if (sel.kind === "auto") {
    return {
      effective: "local",
      label: "Auto-select device",
      status: "Auto-select picked this computer.",
      ready: true,
    };
  }
  return {
    effective: "local",
    label: "This computer",
    status: "Runs on this computer.",
    ready: true,
  };
}

// -- suggested agent templates ("Meet new friends") -------------------

export interface SuggestedAgent {
  handle: string;
  name: string;
  role: string;
  department: string;
  model: string;
  blurb: string;
  emoji: string;
  color: string;
}

/** Original LocalBotz starter teammates. Adding one creates a real
 * AI Employee with this handle/role/model. */
export const SUGGESTED_AGENTS: SuggestedAgent[] = [
  {
    handle: "sana",
    name: "Sana",
    role: "Research Scout",
    department: "Research",
    model: "hub-fast",
    blurb: "Digs into topics and brings back sources",
    emoji: "🔎",
    color: "#0e7490",
  },
  {
    handle: "ravi",
    name: "Ravi",
    role: "Sales Helper",
    department: "Sales",
    model: "hub-fast",
    blurb: "Finds leads and drafts friendly outreach",
    emoji: "🤝",
    color: "#b45309",
  },
  {
    handle: "june",
    name: "June",
    role: "Content Maker",
    department: "Creative",
    model: "hub-quality",
    blurb: "Scripts, posts and thumbnails for your channels",
    emoji: "🎬",
    color: "#be185d",
  },
  {
    handle: "kian",
    name: "Kian",
    role: "Code Buddy",
    department: "Engineering",
    model: "hub-quality",
    blurb: "Reviews code and helps fix bugs",
    emoji: "🛠️",
    color: "#166534",
  },
];

/** Templates not yet on the team (by handle). */
export function suggestedNotAdded(
  existingHandles: string[],
  templates: SuggestedAgent[] = SUGGESTED_AGENTS,
): SuggestedAgent[] {
  const have = new Set(existingHandles.map((h) => h.toLowerCase()));
  return templates.filter((t) => !have.has(t.handle.toLowerCase()));
}

/** Plan an "Add N" click: which checked templates to create and
 * which to skip because that handle already exists. */
export function planSuggestedAdd(
  checkedHandles: string[],
  existingHandles: string[],
  templates: SuggestedAgent[] = SUGGESTED_AGENTS,
): { create: SuggestedAgent[]; skipped: SuggestedAgent[] } {
  const have = new Set(existingHandles.map((h) => h.toLowerCase()));
  const checked = new Set(checkedHandles.map((h) => h.toLowerCase()));
  const create: SuggestedAgent[] = [];
  const skipped: SuggestedAgent[] = [];
  for (const t of templates) {
    if (!checked.has(t.handle.toLowerCase())) continue;
    if (have.has(t.handle.toLowerCase())) skipped.push(t);
    else create.push(t);
  }
  return { create, skipped };
}

// -- new-models news bar ----------------------------------------------

export interface NewsItem {
  id: string;
  text: string;
  /** Model value for the ask-box selector ("hub:hub-fast",
   * "ollama:<name>"), or null for non-model news (app update). */
  model: string | null;
  actionLabel: string;
}

export interface AliasRoute {
  alias: string;
  providerId: string;
  model: string;
}

/** Build news from real provider model lists: models routed behind
 * hub aliases, local Ollama models, and an available app update.
 * Dismissed ids are filtered out; order is update, hub, local. */
export function buildNewsItems(input: {
  aliasRoutes: AliasRoute[];
  ollamaModels: string[];
  updateVersion?: string | null;
  dismissedIds: string[];
}): NewsItem[] {
  const dismissed = new Set(input.dismissedIds);
  const items: NewsItem[] = [];
  if (input.updateVersion) {
    items.push({
      id: `update:${input.updateVersion}`,
      text: `LocalBotz ${input.updateVersion} is available`,
      model: null,
      actionLabel: "View",
    });
  }
  const seenModels = new Set<string>();
  for (const route of input.aliasRoutes) {
    const model = (route.model ?? "").trim();
    if (!model || seenModels.has(model.toLowerCase())) continue;
    seenModels.add(model.toLowerCase());
    items.push({
      id: `hub-model:${model}`,
      text: `${model} is now available`,
      model: `hub:${route.alias}`,
      actionLabel: "Try now",
    });
  }
  for (const name of input.ollamaModels) {
    const model = (name ?? "").trim();
    if (!model || seenModels.has(model.toLowerCase())) continue;
    seenModels.add(model.toLowerCase());
    items.push({
      id: `ollama-model:${model}`,
      text: `${model} is ready on this computer`,
      model: `ollama:${model}`,
      actionLabel: "Try now",
    });
  }
  return items.filter((i) => !dismissed.has(i.id));
}

// -- ask-box model selector -------------------------------------------

export interface HomeModelOption {
  /** "auto" | "hub:<alias>" | "ollama:<name>" */
  value: string;
  label: string;
  note: string;
}

export function homeModelOptions(
  aliases: { id: string; label: string; hint: string }[],
  ollamaModels: string[],
): HomeModelOption[] {
  return [
    { value: "auto", label: "Auto", note: "Router picks the model" },
    ...aliases.map((a) => ({
      value: `hub:${a.id}`,
      label: a.label,
      note: `Creator Hub · ${a.hint}`,
    })),
    ...ollamaModels.map((m) => ({
      value: `ollama:${m}`,
      label: m,
      note: "Ollama · on this computer",
    })),
  ];
}

/** Selector value -> session/run model id used by the sidecar. */
export function sessionModelFor(value: string): string {
  return value === "auto" || !value ? "app-default" : value;
}

export function modelLabelFor(
  value: string,
  options: HomeModelOption[],
): string {
  return options.find((o) => o.value === value)?.label ?? value;
}
