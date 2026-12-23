/**
 * Create Agent dialog logic: avatar choices, random names, handle
 * derivation, device options and honest plan gating.
 * Pure functions only (no imports) so scripts/test-create-agent.mjs
 * can unit-test them under Node type stripping.
 * Original Webginet Team implementation.
 */

export interface AgentAvatarChoice {
  emoji: string;
  color: string;
  label: string;
}

export const AGENT_AVATARS: AgentAvatarChoice[] = [
  { emoji: "🦉", color: "#166534", label: "Owl" },
  { emoji: "🦊", color: "#c2410c", label: "Fox" },
  { emoji: "🐙", color: "#7c3aed", label: "Octopus" },
  { emoji: "🤖", color: "#0e7490", label: "Robot" },
  { emoji: "🦁", color: "#b45309", label: "Lion" },
  { emoji: "🐼", color: "#334155", label: "Panda" },
  { emoji: "🦄", color: "#be185d", label: "Unicorn" },
  { emoji: "🐢", color: "#15803d", label: "Turtle" },
  { emoji: "🦅", color: "#1d4ed8", label: "Eagle" },
  { emoji: "🐝", color: "#ca8a04", label: "Bee" },
  { emoji: "🦋", color: "#9333ea", label: "Butterfly" },
  { emoji: "🐬", color: "#0284c7", label: "Dolphin" },
];

export const RANDOM_AGENT_NAMES = [
  "Margot", "Felix", "Priya", "Omar", "Lena", "Kofi", "Aisha",
  "Bruno", "Mei", "Tariq", "Ines", "Rohan", "Clara", "Dante",
  "Sofia", "Yusuf", "Nora", "Elif", "Mateo", "Anika", "Jonas",
  "Lila", "Karim", "Tessa", "Vikram", "Amara", "Hugo", "Zainab",
];

/** Random name, avoiding the current one when possible.
 * `rand` is injectable for tests. */
export function randomAgentName(
  current = "",
  rand: () => number = Math.random,
): string {
  const pool = RANDOM_AGENT_NAMES.filter(
    (n) => n.toLowerCase() !== current.trim().toLowerCase(),
  );
  const list = pool.length ? pool : RANDOM_AGENT_NAMES;
  const idx = Math.min(
    list.length - 1,
    Math.max(0, Math.floor(rand() * list.length)),
  );
  return list[idx];
}

/** Name -> employee handle: lowercase letters/numbers/-, starts
 * with a letter, 2-32 chars (matches the sidecar handle rule). */
export function handleFromName(name: string): string {
  let handle = (name ?? "")
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32)
    .replace(/-+$/g, "");
  if (!/^[a-z]/.test(handle)) handle = `agent-${handle}`.slice(0, 32);
  if (handle.length < 2) handle = `${handle}-1`.slice(0, 32);
  return handle;
}

// -- device selection ---------------------------------------------------

export type AgentDeviceKind =
  | "auto"
  | "cloud-sandbox"
  | "cloud-host"
  | "cli";

export interface AgentDeviceSelection {
  kind: AgentDeviceKind;
  /** Fleet SSH host id (cloud-host). */
  hostId?: string;
  /** Installed CLI agent id, e.g. "claude-code" (cli). */
  cliAgent?: string;
}

export interface DeviceOption {
  kind: AgentDeviceKind;
  icon: string;
  title: string;
  description: string;
  badge?: string;
}

export const DEVICE_OPTIONS: DeviceOption[] = [
  {
    kind: "auto",
    icon: "🔀",
    title: "Auto",
    description:
      "Uses your online device, or the cloud sandbox when none is.",
  },
  {
    kind: "cloud-sandbox",
    icon: "📦",
    title: "Cloud sandbox",
    description:
      "A temporary environment; its files are discarded when the session ends.",
    badge: "Free for now",
  },
  {
    kind: "cloud-host",
    icon: "🖥️",
    title: "Cloud host",
    description:
      "Keeps its files, keeps running while you are away, sleeps when idle.",
    badge: "Pro and up",
  },
];

/** Plans that may use a persistent cloud host. Free/trial may not —
 * the dialog says so plainly instead of pretending. */
export function planAllowsCloudHost(
  plan?: string | null,
  status?: string | null,
): boolean {
  const p = (plan ?? "free").trim().toLowerCase();
  if (p === "free" || p === "" || p === "trial") return false;
  if (status && status !== "active" && status !== "trial") {
    return false;
  }
  return true;
}

export interface DeviceCheck {
  ok: boolean;
  /** Plain-language reason when not ok (shown in the dialog). */
  reason: string;
}

/** Validate a device selection against what is really configured:
 * plan, sandbox URL, SSH hosts, installed CLI agents. */
export function checkDeviceSelection(
  sel: AgentDeviceSelection,
  ctx: {
    plan?: string | null;
    licenseStatus?: string | null;
    cloudSandboxUrl?: string | null;
    hostIds: string[];
    installedCliIds: string[];
  },
): DeviceCheck {
  if (sel.kind === "cloud-host") {
    if (!planAllowsCloudHost(ctx.plan, ctx.licenseStatus)) {
      return {
        ok: false,
        reason:
          "Cloud host needs the Pro or Team plan — your current plan can use Auto or the cloud sandbox.",
      };
    }
    if (!sel.hostId || !ctx.hostIds.includes(sel.hostId)) {
      return {
        ok: false,
        reason:
          "Pick one of your Fleet SSH hosts (your VPS) for the cloud host, or add one in Fleet → Run anywhere first.",
      };
    }
  }
  if (sel.kind === "cloud-sandbox"
      && !(ctx.cloudSandboxUrl ?? "").trim()) {
    return {
      ok: false,
      reason:
        "Cloud sandbox is not set up yet — add your sandbox (VPS) URL in Settings → Environment. Nothing runs in the cloud until then.",
    };
  }
  if (sel.kind === "cli") {
    if (!sel.cliAgent
        || !ctx.installedCliIds.includes(sel.cliAgent)) {
      return {
        ok: false,
        reason:
          "Pick a CLI agent that is installed on this computer (Claude Code, Codex, OpenCode…).",
      };
    }
  }
  return { ok: true, reason: "" };
}

/** Where a task for this device actually runs (mirrors the sidecar
 * routing in employees.py). */
export function deviceRouteLabel(sel: AgentDeviceSelection): string {
  switch (sel.kind) {
    case "cloud-sandbox":
      return "Cloud sandbox (temporary — files discarded)";
    case "cloud-host":
      return "Cloud host (persistent workspace, sleeps when idle)";
    case "cli":
      return "Installed CLI agent on this computer";
    default:
      return "Auto (this computer while it is online)";
  }
}

/** Payload for POST /employees/create from the dialog state. */
export function buildCreatePayload(input: {
  name: string;
  avatar: AgentAvatarChoice;
  device: AgentDeviceSelection;
  plan?: string | null;
}): Record<string, unknown> {
  const name = input.name.trim();
  return {
    handle: handleFromName(name),
    name,
    role: "Assistant",
    department: "Ops",
    model: "hub-fast",
    avatar: { emoji: input.avatar.emoji, color: input.avatar.color },
    device: {
      kind: input.device.kind,
      host_id: input.device.hostId ?? "",
      cli_agent: input.device.cliAgent ?? "",
    },
    plan: (input.plan ?? "free").trim().toLowerCase() || "free",
  };
}
