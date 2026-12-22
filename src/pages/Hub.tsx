import { useCallback, useEffect, useState } from "react";
import {
  HUB_ALIASES,
  HUB_PLAN_LIMITS,
  getHubInfo,
  hub,
  type HubLive,
  type HubProvider,
  type HubStatus,
  type HubUsage,
} from "../lib/hub";
import type { LicenseState } from "../lib/types";
import LiveMap from "../components/LiveMap";
import AgentDashboard from "../components/AgentDashboard";
import MachineCard from "../components/MachineCard";
import UsageAnalytics from "../components/UsageAnalytics";
import { getSidecarInfo } from "../lib/sidecar";
import {
  ROUTING_STRATEGIES,
  gateway,
  type GatewayProfile,
  type ProviderPreset,
  type RoutingGroup,
} from "../lib/gateway";

/** Hub page — Creator Hub inside LocalBotz: providers, model aliases
 * (load balancing + failover), employee keys, usage and cost.
 * Native summary here; the full dashboard (provider keys, routes,
 * employee keys, jobs, doctor) opens from the button below. */
export default function Hub({
  license,
  readOnly,
  onOpenSessions,
  onOpenSettings,
}: {
  license: LicenseState;
  readOnly: boolean;
  onOpenSessions: () => void;
  onOpenSettings: (page: string) => void;
}) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<HubStatus | null>(null);
  const [providers, setProviders] = useState<HubProvider[]>([]);
  const [aliases, setAliases] = useState<Record<string, { providerId: string; model: string }[]>>({});
  const [usage, setUsage] = useState<HubUsage | null>(null);
  const [hubUrl, setHubUrl] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  // Live snapshot: one 5s poll feeds both the Live Map and the
  // Agents dashboard. Pausable; a failed poll keeps the last good
  // snapshot and only updates the error line.
  const [live, setLive] = useState<HubLive | null>(null);
  const [liveLoading, setLiveLoading] = useState(true);
  const [liveError, setLiveError] = useState("");
  const [livePaused, setLivePaused] = useState(false);
  const [liveUpdated, setLiveUpdated] = useState<Date | null>(null);
  // Phase 2C: provider presets, routing groups, profiles. Loaded
  // separately so the page still works if a hub build lacks them.
  const [presets, setPresets] = useState<ProviderPreset[]>([]);
  const [presetType, setPresetType] = useState("");
  const [newProvider, setNewProvider] = useState({ name: "", type: "custom", baseUrl: "", apiKey: "" });
  const [providerModels, setProviderModels] = useState<Record<string, string[]>>({});
  const [groups, setGroups] = useState<RoutingGroup[]>([]);
  const [aliasGroups, setAliasGroups] = useState<Record<string, string>>({});
  const [groupDraft, setGroupDraft] = useState<{
    id: string | null;
    name: string;
    strategy: string;
    members: { providerId: string; model: string }[];
  } | null>(null);
  const [profiles, setProfiles] = useState<GatewayProfile[]>([]);
  const [activeProfileId, setActiveProfileId] = useState<string | null>(null);
  const [profileDraft, setProfileDraft] = useState({ name: "", description: "" });
  const [gatewayError, setGatewayError] = useState("");

  const refreshLive = useCallback(async () => {
    try {
      const data = await hub.live();
      setLive(data);
      setLiveError("");
      setLiveUpdated(new Date());
    } catch (e) {
      setLiveError((e as Error).message);
    } finally {
      setLiveLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshLive();
    if (livePaused) return;
    const timer = setInterval(() => void refreshLive(), 5000);
    return () => clearInterval(timer);
  }, [refreshLive, livePaused]);

  const plan = license.claims?.plan ?? "free";
  const limits = HUB_PLAN_LIMITS[plan];

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const info = await getHubInfo();
      setHubUrl(info.url);
      const [st, prov, al, us] = await Promise.all([
        hub.status(),
        hub.providers().catch(() => ({ providers: [] as HubProvider[] })),
        hub.aliases().catch(() => ({ aliases: {} })),
        hub.usage().catch(() => null),
      ]);
      setStatus(st);
      setProviders(prov.providers);
      setAliases(al.aliases);
      setUsage(us);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    // LocalBotz Engine is the built-in provider: register it (and
    // refresh its per-launch token) so hub-cheap can route to it.
    getSidecarInfo()
      .then((info) => hub.ensureEngineProvider(info.token))
      .then(() => refresh())
      .catch(() => null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  const refreshGateway = useCallback(async () => {
    const [presetList, groupState, profileState] = await Promise.all([
      gateway.providerPresets().catch(() => [] as ProviderPreset[]),
      gateway.routingGroups().catch(() => null),
      gateway.profiles().catch(() => null),
    ]);
    setPresets(presetList);
    if (groupState) {
      setGroups(groupState.groups);
      setAliasGroups(groupState.aliasGroups ?? {});
    }
    if (profileState) {
      setProfiles(profileState.profiles);
      setActiveProfileId(profileState.activeProfileId);
    }
    setGatewayError(
      groupState === null && profileState === null
        ? "Routing groups and profiles are not available from this hub build yet."
        : "",
    );
  }, []);

  useEffect(() => {
    void refreshGateway();
  }, [refreshGateway]);

  const selectedPreset = presets.find((p) => p.type === presetType) ?? null;

  const applyPreset = (type: string) => {
    setPresetType(type);
    const preset = presets.find((p) => p.type === type);
    if (preset) {
      setNewProvider((v) => ({
        ...v,
        type: preset.type,
        baseUrl: preset.baseUrl,
        name: v.name || preset.label,
      }));
    }
  };

  const addProvider = async () => {
    setBusy("add-provider");
    setNotice("");
    try {
      await gateway.createProvider({
        name: newProvider.name.trim(),
        type: newProvider.type.trim() || "custom",
        baseUrl: newProvider.baseUrl.trim(),
        ...(newProvider.apiKey.trim() ? { apiKey: newProvider.apiKey.trim() } : {}),
      });
      setNewProvider({ name: "", type: "custom", baseUrl: "", apiKey: "" });
      setPresetType("");
      setNotice(
        "Provider added. Its official API key is stored encrypted in the hub and is never shown back. Use Fetch models, then route an alias or routing group to it.",
      );
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const fetchModels = async (p: HubProvider) => {
    setBusy(`models:${p.id}`);
    setNotice("");
    try {
      const models = await gateway.providerModels(p.id);
      setProviderModels((m) => ({ ...m, [p.id]: models }));
      if (models.length === 0)
        setNotice(`${p.name} returned no models. Check it is running and the key is right.`);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveGroup = async () => {
    if (!groupDraft) return;
    const members = groupDraft.members.filter((m) => m.providerId && m.model.trim());
    setBusy("group");
    setNotice("");
    try {
      const body = {
        name: groupDraft.name.trim(),
        strategy: groupDraft.strategy,
        members: members.map((m) => ({ providerId: m.providerId, model: m.model.trim() })),
      };
      if (groupDraft.id) await gateway.updateRoutingGroup(groupDraft.id, body);
      else await gateway.createRoutingGroup(body);
      setGroupDraft(null);
      setNotice(`Routing group “${body.name}” saved. Assign it to an alias below, or pick it by name in Connections.`);
      await refreshGateway();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const deleteGroup = async (group: RoutingGroup) => {
    if (!window.confirm(`Delete routing group “${group.name}”? Aliases using it will need a new route.`)) return;
    setBusy(`group:${group.id}`);
    try {
      await gateway.deleteRoutingGroup(group.id);
      setNotice(`Routing group “${group.name}” deleted.`);
      await refreshGateway();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveAliasGroups = async () => {
    setBusy("alias-groups");
    setNotice("");
    try {
      const clean = Object.fromEntries(
        Object.entries(aliasGroups).filter(([, groupId]) => groupId),
      );
      await gateway.setAliasGroups(clean);
      setNotice("Alias routing groups saved.");
      await refreshGateway();
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const applyProfile = async (profile: GatewayProfile) => {
    setBusy(`profile:${profile.id}`);
    setNotice("");
    try {
      await gateway.applyProfile(profile.id);
      setActiveProfileId(profile.id);
      setNotice(`Profile “${profile.name}” applied.`);
      await refreshGateway();
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveCurrentProfile = async () => {
    setBusy("profile-new");
    setNotice("");
    try {
      await gateway.createProfile({
        name: profileDraft.name.trim(),
        description: profileDraft.description.trim(),
        aliasGroups: Object.fromEntries(
          Object.entries(aliasGroups).filter(([, groupId]) => groupId),
        ),
        aliases,
      });
      setProfileDraft({ name: "", description: "" });
      setNotice("Current routing saved as a profile.");
      await refreshGateway();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const deleteProfile = async (profile: GatewayProfile) => {
    if (!window.confirm(`Delete profile “${profile.name}”?`)) return;
    setBusy(`profile:${profile.id}`);
    try {
      await gateway.deleteProfile(profile.id);
      setNotice(`Profile “${profile.name}” deleted.`);
      await refreshGateway();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const providerName = (id: string) =>
    providers.find((p) => p.id === id)?.name ?? "removed provider";

  const addMagnitude = async () => {
    setBusy("magnitude");
    setNotice("");
    try {
      await hub.addMagnitude();
      setNotice(
        "Magnitude added. Open the full dashboard → Load Balancer and route hub-cheap to your Magnitude model.",
      );
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const test = async (p: HubProvider) => {
    setBusy(p.id);
    setNotice("");
    try {
      const r = await hub.testProvider(p.id);
      setNotice(
        r.ok
          ? `${p.name} answered OK.`
          : `${p.name} did not answer (${r.error || `HTTP ${r.status}`}). Is it running / is the key right?`,
      );
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const stat = (label: string, value: string, hint: string) => (
    <div className="card">
      <div className="text-xs uppercase tracking-wide text-gray-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold">{value}</div>
      <div className="text-xs text-gray-500">{hint}</div>
    </div>
  );

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Creator Hub</h1>
          <p className="page-sub">
            All your AI providers behind one local API — load balancing,
            automatic failover, employee keys, budgets and cost tracking.
            Official provider APIs only; keys stay encrypted on this PC.
          </p>
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost" onClick={() => void refresh()} disabled={loading}>
            {loading ? "Checking…" : "Refresh"}
          </button>
          <button
            className="btn-primary"
            disabled={!hubUrl}
            onClick={() => window.open(hubUrl, "_blank", "noopener")}
          >
            Open full dashboard
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-6 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          <p className="font-medium">Creator Hub is not reachable.</p>
          <p className="mt-1">{error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh()}>
            Try again
          </button>
        </div>
      )}

      {loading && !status && !error && (
        <p className="mt-6 text-sm text-gray-500">Checking the hub…</p>
      )}

      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {status && (
        <>
          <div className="mt-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
            {stat(
              "Plan",
              plan.charAt(0).toUpperCase() + plan.slice(1),
              `${status.license.seatsUsed}/${limits.seats} hub keys used`,
            )}
            {stat(
              "Providers",
              `${usage?.totals.activeProviders ?? providers.filter((p) => p.enabled).length} active`,
              `${providers.length} configured`,
            )}
            {stat(
              "Requests this month",
              String(usage?.totals.requestsThisMonth ?? 0),
              `${usage?.totals.failoversThisMonth ?? 0} automatic failovers`,
            )}
            {stat(
              "Est. cost this month",
              `$${(usage?.totals.estimatedCostThisMonthUsd ?? 0).toFixed(2)}`,
              "from your entered prices; local models are $0",
            )}
          </div>

          <LiveMap
            live={live}
            loading={liveLoading}
            error={liveError}
            paused={livePaused}
            lastUpdated={liveUpdated}
            onTogglePause={() => setLivePaused((v) => !v)}
            onRefresh={() => void refreshLive()}
          />

          <AgentDashboard live={live} loading={liveLoading} error={liveError} />

          <div className="card mt-4">
            <h2 className="section-title">Model aliases — pick these in Sessions</h2>
            <div className="space-y-2">
              {HUB_ALIASES.map((a) => {
                const routes = aliases[a.id] ?? [];
                return (
                  <div
                    key={a.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                  >
                    <div>
                      <span className="font-medium">{a.label}</span>{" "}
                      <code className="text-xs text-gray-500">{a.id}</code>
                      <div className="text-xs text-gray-500">{a.hint}</div>
                    </div>
                    <div className="text-sm">
                      {routes.length === 0 ? (
                        <span className="text-amber-700 dark:text-amber-300">
                          No route yet — add one in the dashboard
                        </span>
                      ) : (
                        routes
                          .map((r) => `${providerName(r.providerId)} · ${r.model}`)
                          .join("  →  ")
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
            <p className="mt-2 text-xs text-gray-500">
              Two routes on one alias = automatic failover when a provider
              hits its limit or goes down.
            </p>
            <button className="btn-ghost mt-3" onClick={onOpenSessions} disabled={readOnly}>
              Chat with a hub alias →
            </button>
          </div>

          <div className="card mt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="section-title">Providers</h2>
              {!providers.some((p) => p.type === "magnitude") && (
                <button
                  className="btn-ghost"
                  onClick={() => void addMagnitude()}
                  disabled={busy === "magnitude" || readOnly}
                >
                  {busy === "magnitude" ? "Adding…" : "Add Magnitude (free local)"}
                </button>
              )}
            </div>
            {providers.length === 0 ? (
              <div className="text-sm text-gray-500">
                <p>
                  No providers yet. Start free: add <strong>Magnitude</strong>{" "}
                  or <strong>Ollama</strong> for local models at $0, or open
                  the full dashboard to add an official cloud API key
                  (Gemini has a free tier; Claude, OpenAI and OpenRouter
                  work too).
                </p>
                {!limits.cloudProviders && (
                  <p className="mt-2">
                    Your Free plan includes local providers. Cloud providers
                    unlock with Pro; employee keys with Team.
                  </p>
                )}
              </div>
            ) : (
              <div className="space-y-2">
                {providers.map((p) => (
                  <div
                    key={p.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                  >
                    <div>
                      <span className="font-medium">{p.name}</span>{" "}
                      <span className="text-xs text-gray-500">
                        {p.type} · {p.enabled ? "enabled" : "disabled"} ·{" "}
                        {p.health?.status ?? "unknown"}
                        {p.health?.cooldownUntil ? " · cooling down" : ""}
                      </span>
                      {p.health?.lastError && (
                        <div className="text-xs text-red-600">{p.health.lastError}</div>
                      )}
                    </div>
                    <div className="flex gap-2">
                      <button
                        className="btn-ghost !py-1 text-sm"
                        onClick={() => void fetchModels(p)}
                        disabled={busy === `models:${p.id}`}
                      >
                        {busy === `models:${p.id}` ? "Fetching…" : "Fetch models"}
                      </button>
                      <button
                        className="btn-ghost !py-1 text-sm"
                        onClick={() => void test(p)}
                        disabled={busy === p.id}
                      >
                        {busy === p.id ? "Testing…" : "Test"}
                      </button>
                    </div>
                    {(providerModels[p.id]?.length ?? 0) > 0 && (
                      <div className="w-full text-xs text-gray-500">
                        Models:{" "}
                        {providerModels[p.id].map((m) => (
                          <code key={m} className="mr-1 rounded bg-gray-100 px-1 py-0.5 dark:bg-slate-800">{m}</code>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}

            <div className="mt-4 border-t border-gray-100 pt-4 dark:border-slate-800">
              <h3 className="text-sm font-semibold">Add provider</h3>
              <p className="mt-1 text-xs text-gray-500">
                Pick a preset to fill in the address, then add your own
                official API key (local providers need no key). Keys are
                stored encrypted in the hub and never shown back. Consumer
                subscriptions cannot be pooled here.
              </p>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <label className="text-sm">
                  <span className="label">Preset</span>
                  <select
                    className="input"
                    value={presetType}
                    disabled={readOnly}
                    onChange={(e) => applyPreset(e.target.value)}
                  >
                    <option value="">Custom / type it myself</option>
                    {presets.map((preset) => (
                      <option key={preset.type} value={preset.type}>
                        {preset.label}{preset.local ? " (local)" : ""}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="text-sm">
                  <span className="label">Name</span>
                  <input className="input" disabled={readOnly} value={newProvider.name}
                    onChange={(e) => setNewProvider((v) => ({ ...v, name: e.target.value }))}
                    placeholder="My provider" />
                </label>
                <label className="text-sm">
                  <span className="label">Type</span>
                  <input className="input" disabled={readOnly} value={newProvider.type}
                    onChange={(e) => setNewProvider((v) => ({ ...v, type: e.target.value }))}
                    placeholder="custom" />
                </label>
                <label className="text-sm">
                  <span className="label">Base URL</span>
                  <input className="input" disabled={readOnly} value={newProvider.baseUrl}
                    onChange={(e) => setNewProvider((v) => ({ ...v, baseUrl: e.target.value }))}
                    placeholder="https://api.example.com/v1" />
                </label>
                <label className="text-sm sm:col-span-2">
                  <span className="label">
                    Official API key{selectedPreset && !selectedPreset.keyRequired ? " (not needed for this local provider)" : ""}
                  </span>
                  <input className="input" type="password" autoComplete="off"
                    disabled={readOnly} value={newProvider.apiKey}
                    onChange={(e) => setNewProvider((v) => ({ ...v, apiKey: e.target.value }))}
                    placeholder="Paste the key from the provider's own API page" />
                </label>
              </div>
              {selectedPreset && (selectedPreset.defaultModels?.length ?? 0) > 0 && (
                <p className="mt-2 text-xs text-gray-500">
                  Common models:{" "}
                  {selectedPreset.defaultModels!.map((m) => (
                    <code key={m} className="mr-1 rounded bg-gray-100 px-1 py-0.5 dark:bg-slate-800">{m}</code>
                  ))}
                  Use Fetch models after adding to see the live list.
                </p>
              )}
              <button
                className="btn-primary mt-3"
                disabled={readOnly || busy === "add-provider" || !newProvider.name.trim() || !newProvider.baseUrl.trim()}
                onClick={() => void addProvider()}
              >
                {busy === "add-provider" ? "Adding…" : "Add provider"}
              </button>
            </div>
          </div>


          <div className="card mt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="section-title">Routing groups</h2>
              <button
                className="btn-ghost !py-1 text-sm"
                disabled={readOnly}
                onClick={() =>
                  setGroupDraft({
                    id: null,
                    name: "",
                    strategy: "smart",
                    members: [{ providerId: providers[0]?.id ?? "", model: "" }],
                  })
                }
              >
                New group
              </button>
            </div>
            <p className="text-sm text-gray-500">
              A group is a named set of provider models. Assign a group to
              an alias, or pick the group by name as the model in
              Connections. Only your official API keys and local models are
              used.
            </p>
            {gatewayError && <p className="mt-2 text-sm text-amber-700 dark:text-amber-300">{gatewayError}</p>}
            {groups.length === 0 && !groupDraft ? (
              <p className="mt-2 text-sm text-gray-500">No routing groups yet.</p>
            ) : (
              <div className="mt-3 space-y-2">
                {groups.map((group) => (
                  <div key={group.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700">
                    <div>
                      <span className="font-medium">{group.name}</span>{" "}
                      <span className="text-xs text-gray-500">
                        {ROUTING_STRATEGIES.find((x) => x.id === group.strategy)?.label ?? group.strategy}
                      </span>
                      <div className="text-xs text-gray-500">
                        {group.members.length === 0
                          ? "No members yet"
                          : group.members.map((m) => `${providerName(m.providerId)} · ${m.model}`).join("  →  ")}
                      </div>
                    </div>
                    <div className="flex gap-2">
                      <button className="btn-ghost !py-1 text-sm" disabled={readOnly}
                        onClick={() => setGroupDraft({ id: group.id, name: group.name, strategy: group.strategy, members: group.members.length ? group.members.map((m) => ({ ...m })) : [{ providerId: providers[0]?.id ?? "", model: "" }] })}>
                        Edit
                      </button>
                      <button className="btn-ghost !py-1 text-sm" disabled={readOnly || busy === `group:${group.id}`}
                        onClick={() => void deleteGroup(group)}>
                        Delete
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            {groupDraft && (
              <div className="mt-4 rounded-md border border-teal-300 px-4 py-3 dark:border-teal-700">
                <h3 className="text-sm font-semibold">{groupDraft.id ? "Edit group" : "New group"}</h3>
                <div className="mt-3 grid gap-3 sm:grid-cols-2">
                  <label className="text-sm">
                    <span className="label">Group name</span>
                    <input className="input" disabled={readOnly} value={groupDraft.name}
                      onChange={(e) => setGroupDraft({ ...groupDraft, name: e.target.value })}
                      placeholder="e.g. cheap-and-fast" />
                  </label>
                  <label className="text-sm">
                    <span className="label">Strategy</span>
                    <select className="input" disabled={readOnly} value={groupDraft.strategy}
                      onChange={(e) => setGroupDraft({ ...groupDraft, strategy: e.target.value })}>
                      {ROUTING_STRATEGIES.map((x) => (
                        <option key={x.id} value={x.id}>{x.label} — {x.hint}</option>
                      ))}
                      {!ROUTING_STRATEGIES.some((x) => x.id === groupDraft.strategy) && (
                        <option value={groupDraft.strategy}>{groupDraft.strategy}</option>
                      )}
                    </select>
                  </label>
                </div>
                <span className="label mt-3">Members (in order)</span>
                <div className="space-y-2">
                  {groupDraft.members.map((member, i) => (
                    <div key={i} className="flex flex-wrap gap-2">
                      <select className="input !w-52" aria-label="Member provider" disabled={readOnly}
                        value={member.providerId}
                        onChange={(e) => setGroupDraft({ ...groupDraft, members: groupDraft.members.map((m, j) => j === i ? { ...m, providerId: e.target.value } : m) })}>
                        <option value="">Choose provider…</option>
                        {providers.map((prov) => (
                          <option key={prov.id} value={prov.id}>{prov.name}</option>
                        ))}
                      </select>
                      <input className="input min-w-48 flex-1" aria-label="Member model" disabled={readOnly}
                        list={`group-models-${i}`} value={member.model}
                        onChange={(e) => setGroupDraft({ ...groupDraft, members: groupDraft.members.map((m, j) => j === i ? { ...m, model: e.target.value } : m) })}
                        placeholder="Model name (Fetch models above for the list)" />
                      <datalist id={`group-models-${i}`}>
                        {(providerModels[member.providerId] ?? []).map((m) => (
                          <option key={m} value={m} />
                        ))}
                      </datalist>
                      <button className="btn-ghost !py-1 text-sm" disabled={readOnly || groupDraft.members.length === 1}
                        onClick={() => setGroupDraft({ ...groupDraft, members: groupDraft.members.filter((_, j) => j !== i) })}>
                        Remove
                      </button>
                    </div>
                  ))}
                </div>
                <button className="btn-ghost mt-2 !py-1 text-sm" disabled={readOnly}
                  onClick={() => setGroupDraft({ ...groupDraft, members: [...groupDraft.members, { providerId: providers[0]?.id ?? "", model: "" }] })}>
                  Add member
                </button>
                <div className="mt-3 flex gap-2">
                  <button className="btn-primary" disabled={readOnly || busy === "group" || !groupDraft.name.trim() || !groupDraft.members.some((m) => m.providerId && m.model.trim())}
                    onClick={() => void saveGroup()}>
                    {busy === "group" ? "Saving…" : "Save group"}
                  </button>
                  <button className="btn-ghost" onClick={() => setGroupDraft(null)}>Cancel</button>
                </div>
              </div>
            )}

            {groups.length > 0 && (
              <div className="mt-4 border-t border-gray-100 pt-4 dark:border-slate-800">
                <h3 className="text-sm font-semibold">Assign groups to aliases</h3>
                <div className="mt-2 grid gap-3 sm:grid-cols-3">
                  {HUB_ALIASES.map((a) => (
                    <label key={a.id} className="text-sm">
                      <span className="label">{a.label} <code>{a.id}</code></span>
                      <select className="input" disabled={readOnly} value={aliasGroups[a.id] ?? ""}
                        onChange={(e) => setAliasGroups((v) => ({ ...v, [a.id]: e.target.value }))}>
                        <option value="">No group (use alias routes)</option>
                        {groups.map((g) => (
                          <option key={g.id} value={g.id}>{g.name}</option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
                <button className="btn-primary mt-3" disabled={readOnly || busy === "alias-groups"}
                  onClick={() => void saveAliasGroups()}>
                  {busy === "alias-groups" ? "Saving…" : "Save alias groups"}
                </button>
              </div>
            )}
          </div>

          <div className="card mt-4">
            <h2 className="section-title">Profiles</h2>
            <p className="text-sm text-gray-500">
              One click switches your routing: <strong>Budget</strong> keeps
              costs down, <strong>Focus</strong> favours quick replies,{" "}
              <strong>Quality</strong> uses your best models. Save your own
              setup as a custom profile too.
            </p>
            {profiles.length === 0 ? (
              <p className="mt-2 text-sm text-gray-500">
                No profiles yet{gatewayError ? " (see the note above)" : ""}. Save the current routing below to make your first one.
              </p>
            ) : (
              <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {profiles.map((profile) => (
                  <div key={profile.id} className="rounded-md border border-gray-200 px-3 py-3 dark:border-slate-700">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{profile.name}</span>
                      {activeProfileId === profile.id && <span className="pill">active</span>}
                    </div>
                    {profile.description && (
                      <p className="mt-1 text-xs text-gray-500">{profile.description}</p>
                    )}
                    <div className="mt-3 flex gap-2">
                      <button className="btn-primary !py-1 text-sm"
                        disabled={readOnly || busy === `profile:${profile.id}` || activeProfileId === profile.id}
                        onClick={() => void applyProfile(profile)}>
                        {busy === `profile:${profile.id}` ? "Applying…" : activeProfileId === profile.id ? "Applied" : "Apply"}
                      </button>
                      {!profile.builtin && !['budget','focus','quality'].includes(profile.name.trim().toLowerCase()) && (
                        <button className="btn-ghost !py-1 text-sm"
                          disabled={readOnly || busy === `profile:${profile.id}`}
                          onClick={() => void deleteProfile(profile)}>
                          Delete
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
            <div className="mt-4 border-t border-gray-100 pt-4 dark:border-slate-800">
              <h3 className="text-sm font-semibold">Save current routing as a profile</h3>
              <div className="mt-2 grid gap-3 sm:grid-cols-2">
                <label className="text-sm">
                  <span className="label">Profile name</span>
                  <input className="input" disabled={readOnly} value={profileDraft.name}
                    onChange={(e) => setProfileDraft((v) => ({ ...v, name: e.target.value }))}
                    placeholder="e.g. Office hours" />
                </label>
                <label className="text-sm">
                  <span className="label">Description (optional)</span>
                  <input className="input" disabled={readOnly} value={profileDraft.description}
                    onChange={(e) => setProfileDraft((v) => ({ ...v, description: e.target.value }))}
                    placeholder="What is this setup for?" />
                </label>
              </div>
              <button className="btn-ghost mt-3" disabled={readOnly || busy === "profile-new" || !profileDraft.name.trim()}
                onClick={() => void saveCurrentProfile()}>
                {busy === "profile-new" ? "Saving…" : "Save current as profile"}
              </button>
            </div>
          </div>

          <MachineCard hubProviders={providers} readOnly={readOnly} />

          <UsageAnalytics />

          <div className="card mt-4">
            <h2 className="section-title">What your plan includes</h2>
            <ul className="space-y-1 text-sm">
              <li>✓ Local providers (Magnitude, Ollama) — free, private, $0 tokens</li>
              <li>{limits.cloudProviders ? "✓" : "🔒"} Cloud providers (Gemini, Claude, OpenAI, OpenRouter) — Pro &amp; Team</li>
              <li>{limits.mcp ? "✓" : "🔒"} MCP server for coding agents — Pro &amp; Team</li>
              <li>{limits.employeeKeys ? "✓" : "🔒"} Employee/agent hub keys with budgets — Team</li>
              <li>{limits.videoKit ? "✓" : "🔒"} Video Kit — Team</li>
            </ul>
            <p className="mt-2 text-xs text-gray-500">
              Employee keys, routes, jobs and the Hub Doctor live in the full
              dashboard. Keys you add there are encrypted on this PC and never
              shown back.
            </p>
            <button className="btn-ghost mt-3" onClick={() => onOpenSettings("models")}>
              Settings → Models
            </button>
          </div>
        </>
      )}
    </div>
  );
}
