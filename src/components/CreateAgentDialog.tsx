/**
 * Create Agent dialog (screenshot pattern, original LocalBotz
 * implementation): avatar picker + name with a random-name button,
 * then where the agent runs — Auto, Cloud sandbox (temporary),
 * Cloud host (persistent, Pro and up), or an installed CLI agent
 * (Claude Code, Codex and more). Create makes a real AI Employee
 * with that avatar/name/device; task routing honors the device.
 */
import { useEffect, useState } from "react";
import {
  AGENT_AVATARS,
  buildCreatePayload,
  checkDeviceSelection,
  DEVICE_OPTIONS,
  deviceRouteLabel,
  handleFromName,
  planAllowsCloudHost,
  randomAgentName,
  type AgentAvatarChoice,
  type AgentDeviceKind,
  type AgentDeviceSelection,
} from "../lib/createAgent";
import { employeesApi, type Employee } from "../lib/employees";
import { fleetApi, type CliAgent, type FleetHost } from "../lib/fleet";
import { useSettings } from "../lib/settings";

export default function CreateAgentDialog({
  plan,
  licenseStatus,
  readOnly,
  onClose,
  onCreated,
  onUpgrade,
  onOpenFleet,
}: {
  plan?: string | null;
  licenseStatus?: string | null;
  readOnly?: boolean;
  onClose: () => void;
  onCreated?: (employee: Employee) => void;
  onUpgrade?: () => void;
  onOpenFleet?: () => void;
}) {
  const { settings } = useSettings();
  const [name, setName] = useState(() => randomAgentName());
  const [avatar, setAvatar] = useState<AgentAvatarChoice>(
    AGENT_AVATARS[0],
  );
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [kind, setKind] = useState<AgentDeviceKind>("auto");
  const [hostId, setHostId] = useState("");
  const [cliAgent, setCliAgent] = useState("");
  const [cliOpen, setCliOpen] = useState(false);
  const [hosts, setHosts] = useState<FleetHost[]>([]);
  const [cliAgents, setCliAgents] = useState<CliAgent[]>([]);
  const [loadNote, setLoadNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    fleetApi
      .overview()
      .then((data) => {
        if (!live) return;
        setHosts(data.hosts ?? []);
        setCliAgents(data.cli_agents ?? []);
        const firstHost = (data.hosts ?? [])[0];
        if (firstHost) setHostId((prev) => prev || firstHost.id);
        const firstCli = (data.cli_agents ?? []).find(
          (a) => a.installed && a.command,
        );
        if (firstCli) setCliAgent((prev) => prev || firstCli.id);
      })
      .catch(() => {
        if (live) {
          setLoadNote(
            "Could not load Fleet hosts / CLI agents — Auto and " +
              "cloud sandbox still work.",
          );
        }
      });
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const selection: AgentDeviceSelection = {
    kind,
    hostId: kind === "cloud-host" ? hostId : undefined,
    cliAgent: kind === "cli" ? cliAgent : undefined,
  };
  const check = checkDeviceSelection(selection, {
    plan,
    licenseStatus,
    cloudSandboxUrl: settings.cloudSandboxUrl,
    hostIds: hosts.map((h) => h.id),
    installedCliIds: cliAgents
      .filter((a) => a.installed && a.command)
      .map((a) => a.id),
  });
  const cloudHostLocked = !planAllowsCloudHost(plan, licenseStatus);
  const canCreate =
    !busy && !readOnly && name.trim().length > 0 && check.ok;

  async function create() {
    if (!canCreate) return;
    setBusy(true);
    setError("");
    try {
      const payload = buildCreatePayload({
        name,
        avatar,
        device: selection,
        plan,
      });
      let employee: Employee;
      try {
        employee = (await employeesApi.create(payload)).employee;
      } catch (e) {
        // Handle taken: retry once with a numbered handle.
        if (!/already exists/i.test((e as Error).message)) throw e;
        const retry = {
          ...payload,
          handle: `${handleFromName(name)}-${Math.floor(
            10 + Math.random() * 90,
          )}`.slice(0, 32),
        };
        employee = (await employeesApi.create(retry)).employee;
      }
      window.dispatchEvent(new Event("localbotz-agents-changed"));
      onCreated?.(employee);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const optionCard = (
    optionKind: AgentDeviceKind,
    icon: string,
    title: string,
    description: string,
    badge?: string,
    locked?: boolean,
  ) => {
    const selected = kind === optionKind;
    return (
      <button
        type="button"
        aria-pressed={selected}
        className={`flex w-full items-start gap-3 rounded-xl border p-3 text-left ${
          selected
            ? "border-teal-600 bg-teal-50 dark:bg-teal-950"
            : "border-gray-200 bg-white hover:border-gray-300 dark:border-slate-700 dark:bg-slate-900"
        } ${locked ? "opacity-70" : ""}`}
        onClick={() => {
          setKind(optionKind);
          setError("");
        }}
      >
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-gray-100 text-lg dark:bg-slate-800" aria-hidden>
          {icon}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2 font-semibold">
            {title}
            {badge && (
              <span className={`rounded px-1.5 py-0.5 text-xs font-semibold ${
                locked
                  ? "bg-gray-200 text-gray-700 dark:bg-slate-700 dark:text-gray-200"
                  : "bg-teal-100 text-teal-800 dark:bg-teal-900 dark:text-teal-100"
              }`}>
                {locked ? "🔒 " : ""}{badge}
              </span>
            )}
          </span>
          <span className="mt-0.5 block text-sm text-gray-500">
            {description}
          </span>
        </span>
        {selected && <span aria-label="Selected">✓</span>}
      </button>
    );
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Create agent"
      onClick={onClose}
    >
      <div
        className="card mt-10 w-full max-w-lg !rounded-2xl shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold">Create agent</h2>
          <button
            className="text-gray-400 hover:text-gray-700"
            aria-label="Close"
            onClick={onClose}
          >
            ✕
          </button>
        </div>

        {/* Avatar + name */}
        <div className="mt-4 flex items-end gap-3">
          <div className="relative">
            <button
              type="button"
              aria-label="Pick an avatar"
              aria-expanded={avatarOpen}
              className="flex h-14 w-14 items-center justify-center rounded-2xl text-3xl text-white"
              style={{ background: avatar.color }}
              onClick={() => setAvatarOpen((v) => !v)}
            >
              {avatar.emoji}
            </button>
            {avatarOpen && (
              <div className="absolute left-0 top-16 z-10 grid w-56 grid-cols-4 gap-1 rounded-xl border border-gray-200 bg-white p-2 shadow-lg dark:border-slate-700 dark:bg-slate-900">
                {AGENT_AVATARS.map((a) => (
                  <button
                    key={a.label}
                    type="button"
                    title={a.label}
                    aria-label={`Avatar ${a.label}`}
                    className={`flex h-11 items-center justify-center rounded-lg text-2xl ${
                      a.emoji === avatar.emoji
                        ? "ring-2 ring-teal-600"
                        : ""
                    }`}
                    style={{ background: a.color }}
                    onClick={() => {
                      setAvatar(a);
                      setAvatarOpen(false);
                    }}
                  >
                    {a.emoji}
                  </button>
                ))}
              </div>
            )}
          </div>
          <label className="min-w-0 flex-1">
            <span className="text-sm text-gray-500">Name</span>
            <span className="relative mt-1 block">
              <input
                className="input w-full !pr-10"
                value={name}
                autoFocus
                maxLength={80}
                placeholder="Agent name"
                aria-label="Agent name"
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void create();
                }}
              />
              <button
                type="button"
                className="absolute right-2 top-1/2 -translate-y-1/2 text-gray-400 hover:text-gray-700"
                title="Random name"
                aria-label="Random name"
                onClick={() => setName((prev) => randomAgentName(prev))}
              >
                🎲
              </button>
            </span>
          </label>
        </div>
        {name.trim() && (
          <p className="mt-1 text-xs text-gray-500">
            Handle: @{handleFromName(name)} · runs on{" "}
            {deviceRouteLabel(selection)}
          </p>
        )}

        {/* Device */}
        <h3 className="mt-5 text-sm font-medium text-gray-500">
          Device
        </h3>
        <div className="mt-2 grid gap-2">
          {DEVICE_OPTIONS.map((o) =>
            optionCard(
              o.kind,
              o.icon,
              o.title,
              o.description,
              o.badge,
              o.kind === "cloud-host" && cloudHostLocked,
            ),
          )}
        </div>

        {kind === "cloud-host" && (
          <div className="mt-2 rounded-xl border border-gray-200 p-3 dark:border-slate-700">
            {cloudHostLocked ? (
              <div className="text-sm">
                <p>
                  Cloud host keeps its files and runs while you are
                  away — it needs the Pro or Team plan.
                </p>
                {onUpgrade && (
                  <button
                    type="button"
                    className="btn-primary mt-2"
                    onClick={onUpgrade}
                  >
                    Upgrade plan
                  </button>
                )}
              </div>
            ) : hosts.length > 0 ? (
              <label className="block text-sm">
                <span className="text-gray-500">
                  Your VPS / SSH host (persistent workspace{" "}
                  <code>~/localbotz-agents/{handleFromName(name || "agent")}</code>,
                  sleeps when idle)
                </span>
                <select
                  className="input mt-1 w-full"
                  value={hostId}
                  aria-label="Cloud host"
                  onChange={(e) => setHostId(e.target.value)}
                >
                  {hosts.map((h) => (
                    <option key={h.id} value={h.id}>
                      {h.name} ({h.user ? `${h.user}@` : ""}{h.host})
                      {h.last_test_ok ? " · tested ✓" : ""}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <div className="text-sm">
                <p>
                  No SSH host yet. Add your VPS in Fleet → Run
                  anywhere, then pick it here.
                </p>
                {onOpenFleet && (
                  <button
                    type="button"
                    className="btn-ghost mt-2"
                    onClick={onOpenFleet}
                  >
                    Open Fleet
                  </button>
                )}
              </div>
            )}
          </div>
        )}

        {kind === "cloud-sandbox" && !settings.cloudSandboxUrl.trim() && (
          <p className="mt-2 rounded-xl border border-amber-300 p-3 text-sm">
            Cloud sandbox is not set up yet — add your sandbox (VPS)
            URL in Settings → Environment. Its files are discarded
            when the session ends.
          </p>
        )}

        <div className="my-4 flex items-center gap-3 text-sm text-gray-400">
          <span className="h-px flex-1 bg-gray-200 dark:bg-slate-700" />
          or
          <span className="h-px flex-1 bg-gray-200 dark:bg-slate-700" />
        </div>

        {/* Installed CLI agents */}
        <button
          type="button"
          aria-expanded={cliOpen || kind === "cli"}
          className={`flex w-full items-center gap-3 rounded-xl border p-3 text-left ${
            kind === "cli"
              ? "border-teal-600 bg-teal-50 dark:bg-teal-950"
              : "border-gray-200 bg-white hover:border-gray-300 dark:border-slate-700 dark:bg-slate-900"
          }`}
          onClick={() => {
            setCliOpen((v) => !v);
            setKind("cli");
          }}
        >
          <span className="text-xl" aria-hidden>⌨️</span>
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">
              Use Claude Code, Codex, and more
            </span>
            <span className="block text-sm text-gray-500">
              Runs with an agent already installed on your own device.
            </span>
          </span>
          <span aria-hidden>{cliOpen || kind === "cli" ? "▾" : "›"}</span>
        </button>
        {(cliOpen || kind === "cli") && (
          <div className="mt-2 grid gap-1">
            {cliAgents.length === 0 && (
              <p className="text-sm text-gray-500">
                No CLI agents detected yet.
              </p>
            )}
            {cliAgents.map((a) => {
              const installed = Boolean(a.installed && a.command);
              return (
                <button
                  key={a.id}
                  type="button"
                  disabled={!installed}
                  aria-pressed={kind === "cli" && cliAgent === a.id}
                  className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-left text-sm ${
                    kind === "cli" && cliAgent === a.id
                      ? "border-teal-600 bg-teal-50 dark:bg-teal-950"
                      : "border-gray-200 dark:border-slate-700"
                  } ${installed ? "" : "opacity-50"}`}
                  onClick={() => {
                    setKind("cli");
                    setCliAgent(a.id);
                  }}
                >
                  <span className="min-w-0 flex-1">
                    <span className="font-medium">{a.name}</span>
                    <span className="block truncate text-xs text-gray-500">
                      {installed
                        ? `installed · ${a.command}`
                        : "not installed on this computer"}
                    </span>
                  </span>
                  {kind === "cli" && cliAgent === a.id && (
                    <span aria-label="Selected">✓</span>
                  )}
                </button>
              );
            })}
          </div>
        )}

        {loadNote && (
          <p className="mt-3 text-sm text-gray-500">{loadNote}</p>
        )}
        {!check.ok && (
          <p className="mt-3 rounded-lg border border-amber-300 p-2 text-sm">
            {check.reason}
          </p>
        )}
        {error && (
          <p className="mt-3 rounded-lg border border-red-300 p-2 text-sm">
            {error}
          </p>
        )}
        {readOnly && (
          <p className="mt-3 text-sm text-gray-500">
            Read-only mode — activate or renew your plan to create
            agents.
          </p>
        )}

        <div className="mt-5 flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={!canCreate}
            onClick={() => void create()}
          >
            {busy ? "Creating…" : "Create"}
          </button>
        </div>
      </div>
    </div>
  );
}
