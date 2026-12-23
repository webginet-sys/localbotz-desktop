import { useCallback, useEffect, useState } from "react";
import {
  getSidecarInfo,
  sidecar,
  type EngineModel,
  type EngineStatus,
  type LocalProviderStatus,
  type MachineInfo,
  type MachineModelFit,
} from "../lib/sidecar";
import { hub, type HubProvider } from "../lib/hub";
import { useSettings } from "../lib/settings";
import { Row, Toggle } from "../pages/settings/common";

/** "Your machine" — hardware, loaded-model status, memory settings,
 * live local providers, and which local models this PC can handle.
 * Sizes/ratings are labeled estimates; unknown hardware is shown as
 * unknown, never invented. */
export default function MachineCard({
  hubProviders,
  readOnly,
}: {
  hubProviders: HubProvider[];
  readOnly: boolean;
}) {
  const { settings, update } = useSettings();
  const [machine, setMachine] = useState<MachineInfo | null>(null);
  const [providers, setProviders] = useState<Record<string, LocalProviderStatus>>({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [engine, setEngine] = useState<EngineStatus | null>(null);
  const [engineModels, setEngineModels] = useState<EngineModel[]>([]);
  const [engineBusy, setEngineBusy] = useState("");

  const refresh = useCallback(async (force = false) => {
    setLoading(true);
    try {
      const [m, p, es, ec] = await Promise.all([
        sidecar.machine(force),
        sidecar.machineProviders().catch(() => ({})),
        sidecar.engineStatus().catch(() => null),
        sidecar.engineCatalog().catch(() => ({ models: [] as EngineModel[] })),
      ]);
      setMachine(m);
      setProviders(p);
      setEngine(es);
      setEngineModels(ec.models);
      setError("");
    } catch (e) {
      setError(`Could not read this machine: ${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const loaded = providers.ollama?.loaded ?? [];
  const magnitudeModels = providers.magnitude?.models ?? [];
  const loadedName =
    loaded[0]?.name ?? (magnitudeModels.length ? magnitudeModels[0] : null);

  const ratingPill = (m: MachineModelFit) =>
    m.rating === "runs_well" ? (
      <span className="rounded-full bg-teal-100 px-2 py-0.5 text-xs font-medium text-teal-800 dark:bg-teal-900 dark:text-teal-100">
        Runs well
      </span>
    ) : m.rating === "offload" ? (
      <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900 dark:text-amber-100">
        Runs (RAM offload, slower)
      </span>
    ) : (
      <span className="rounded-full bg-gray-200 px-2 py-0.5 text-xs font-medium text-gray-600 dark:bg-slate-700 dark:text-gray-300">
        Too big
      </span>
    );

  const engineAction = async (action: string, id?: string) => {
    setEngineBusy(action + (id ?? ""));
    setNotice("");
    try {
      if (action === "download" && id) {
        await sidecar.engineDownload(id);
        setNotice("Download started — progress shows on the model row. Nothing downloads without your click.");
      } else if (action === "load" && id) {
        await sidecar.engineLoad(id);
        setNotice("Model loaded in LocalBotz Engine.");
      } else if (action === "unload") {
        await sidecar.engineUnload();
        setNotice("Model unloaded; memory freed.");
      }
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setEngineBusy("");
    }
  };

  const useForHubCheap = async (m: MachineModelFit) => {
    // Prefer our own engine; external local providers are optional.
    let local = hubProviders.find((p) => p.type === "localbotz-engine");
    if (!local) {
      try {
        const info = await getSidecarInfo();
        local = await hub.ensureEngineProvider(info.token);
      } catch {
        local = undefined;
      }
    }
    local =
      local ??
      hubProviders.find((p) => p.type === "magnitude" || p.type === "ollama");
    if (!local) {
      setNotice(
        "Add Magnitude or Ollama as a Hub provider first (button above), download the model there, then set the route.",
      );
      return;
    }
    try {
      await hub.setAliasRoute("hub-cheap", local.id, m.ollama || m.id);
      setNotice(
        `hub-cheap now routes to ${local.name} · ${m.ollama || m.id}. Make sure that model is downloaded in ${local.type === "magnitude" ? "Magnitude" : "Ollama"} — LocalBotz never downloads multi-GB models silently.`,
      );
    } catch (e) {
      setNotice((e as Error).message);
    }
  };

  const stat = (label: string, value: string, hint: string) => (
    <div className="rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700">
      <div className="text-xs uppercase tracking-wide text-gray-500">{label}</div>
      <div className="mt-0.5 text-lg font-semibold">{value}</div>
      <div className="text-xs text-gray-500">{hint}</div>
    </div>
  );

  return (
    <div className="card mt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="section-title">Your machine</h2>
        <button className="btn-ghost !py-1 text-sm" onClick={() => void refresh(true)} disabled={loading}>
          {loading ? "Reading…" : "Refresh"}
        </button>
      </div>

      {error && <p className="text-sm text-red-700">{error}</p>}
      {loading && !machine && !error && (
        <p className="text-sm text-gray-500">Reading CPU, GPU, RAM and disk…</p>
      )}
      {notice && (
        <p className="mb-3 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {machine && (
        <>
          <p className="text-sm">
            <strong>{machine.machine_name}</strong> · {machine.os} ·{" "}
            {machine.cpu.name} ({machine.cpu.cores} threads)
          </p>
          <div className="mt-3 grid grid-cols-2 gap-3 lg:grid-cols-4">
            {stat(
              "GPU memory",
              machine.gpu?.vram_gb ? `${machine.gpu.vram_gb} GB` : "Unknown",
              machine.gpu
                ? `${machine.gpu.name}${machine.gpu.vram_used_gb != null ? ` · ${machine.gpu.vram_used_gb} GB used` : ""}${machine.gpu.shared ? " · shared with RAM" : ""}`
                : "No GPU detected",
            )}
            {stat(
              "RAM",
              `${machine.ram_total_gb || "?"} GB`,
              machine.ram_free_gb ? `${machine.ram_free_gb} GB free now` : "free amount unknown",
            )}
            {stat(
              "Free disk",
              `${machine.disk_free_gb} GB`,
              `of ${machine.disk_total_gb} GB — models live here`,
            )}
            {stat(
              "Loaded model",
              loadedName ?? "No model loaded",
              loaded[0]
                ? `weights ~${loaded[0].size_gb} GB · VRAM ${loaded[0].vram_gb} GB (Ollama report)`
                : magnitudeModels.length
                  ? "reported by Magnitude"
                  : "start Magnitude/Ollama and load one",
            )}
          </div>
          {machine.gpu && (
            <p className="mt-2 text-xs text-gray-500">
              GPU read via {machine.gpu.source}. Integrated GPUs share system
              RAM, so ratings stay conservative when VRAM is unknown/shared.
            </p>
          )}

          <div className="mt-5 rounded-md border border-teal-200 bg-teal-50 px-3 py-3 dark:border-teal-800 dark:bg-teal-950">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <strong>LocalBotz Engine</strong>
              <span className="text-xs text-gray-500">
                built-in — no Magnitude/Ollama needed · backend:{" "}
                {engine?.backend ?? "checking…"}
                {engine?.backend === "mock" ? " (labeled mock, not real inference)" : ""}
                {engine?.backend === "unavailable"
                  ? " (llama.cpp bundling pending — see MERGE_NOTES)"
                  : ""}
              </span>
            </div>
            <p className="mt-1 text-sm">
              {engine?.loaded
                ? `${engine.loaded.display_name} loaded · weights ~${engine.loaded.weights_gb_estimate} GB + context ~${engine.loaded.context_gb_estimate} GB (estimates) · ${engine.loaded.license}`
                : "No model loaded in LocalBotz Engine yet. Download one below, load it, then set it as Hub Cheap — $0 tokens, fully on this PC."}
            </p>
            {engine?.loaded && (
              <button
                className="btn-ghost mt-2 !py-1 text-sm"
                disabled={readOnly || engineBusy === "unload"}
                onClick={() => void engineAction("unload")}
              >
                Unload model
              </button>
            )}
          </div>

          <p className="mt-4 text-xs text-gray-500">
            Per-model chat settings (thinking, system prompt, temperature)
            live in Settings → Chat.
          </p>

          <h3 className="mt-5 text-sm font-semibold">
            Which local models can this machine handle?{" "}
            <span className="font-normal text-gray-500">(estimates, Q4 sizes)</span>
          </h3>
          <div className="mt-2 space-y-2">
            {(engineModels.length ? engineModels : machine.models).map((m) => {
              const em = m as EngineModel;
              return (
              <div
                key={m.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
              >
                <div>
                  <span className="font-medium">{m.name}</span>{" "}
                  <span className="text-xs text-gray-500">
                    ~{m.weights_gb} GB weights · needs ~{m.needed_gb} GB with
                    context (estimate) · {m.speed}
                  </span>
                  <div className="text-xs text-gray-500">
                    {m.note}
                    {em.license ? ` · ${em.license}` : ""}
                    {em.installed ? ` · installed (${em.installed_gb} GB)` : ""}
                    {em.download?.status === "downloading"
                      ? ` · downloading ${em.download.downloaded_gb}/${em.download.total_gb} GB`
                      : ""}
                    {em.download?.status === "error"
                      ? ` · download failed: ${em.download.error}`
                      : ""}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {ratingPill(m)}
                  {m.rating !== "too_big" && !em.installed && em.downloadable && (
                    <button
                      className="btn-ghost !py-1 text-sm"
                      disabled={readOnly || engineBusy === `download${m.id}`}
                      onClick={() => void engineAction("download", m.id)}
                    >
                      Download
                    </button>
                  )}
                  {m.rating !== "too_big" && !em.installed && !em.downloadable && (
                    <span className="text-xs text-gray-500" title="License-gated on Hugging Face — accept terms there, then import the GGUF">
                      gated download
                    </span>
                  )}
                  {em.installed && !em.loaded && (
                    <button
                      className="btn-ghost !py-1 text-sm"
                      disabled={readOnly || engineBusy === `load${m.id}`}
                      onClick={() => void engineAction("load", m.id)}
                    >
                      Load
                    </button>
                  )}
                  {em.loaded && <span className="text-xs font-medium text-teal-700">Loaded</span>}
                  {m.rating !== "too_big" && (
                    <button
                      className="btn-ghost !py-1 text-sm"
                      disabled={readOnly}
                      onClick={() => void useForHubCheap(m)}
                    >
                      Use for Hub Cheap
                    </button>
                  )}
                </div>
              </div>
              );
            })}
          </div>
          <p className="mt-2 text-xs text-gray-500">
            Download models inside Magnitude or Ollama (they show progress and
            size first). Then “Use for Hub Cheap” points the alias at it.
          </p>

          <h3 className="mt-5 text-sm font-semibold">
            Optional external providers{" "}
            <span className="font-normal text-gray-500">(not required — LocalBotz Engine is built in)</span>
          </h3>
          <div className="mt-2 space-y-1 text-sm">
            {Object.values(providers).map((p) => (
              <div key={p.label} className="flex flex-wrap justify-between gap-2">
                <span>
                  {p.reachable ? "🟢" : "⚪"} {p.label}
                  <span className="text-xs text-gray-500"> {p.url}</span>
                </span>
                <span className="text-xs text-gray-500">
                  {p.reachable
                    ? p.models.length
                      ? p.models.slice(0, 4).join(", ") + (p.models.length > 4 ? "…" : "")
                      : "running, no model loaded"
                    : "not running"}
                </span>
              </div>
            ))}
          </div>

          <h3 className="mt-5 text-sm font-semibold">Memory &amp; startup</h3>
          <div className="mt-2 space-y-3">
            <Row
              label="Memory limit for local models"
              hint="0 = no limit. Saved here and in the Hub; providers enforce their own caps."
              control={
                <select
                  className="input !w-32"
                  value={settings.hubMemoryLimitGb}
                  disabled={readOnly}
                  onChange={async (e) => {
                    const gb = Number(e.target.value);
                    await update({ hubMemoryLimitGb: gb });
                    await hub.setSettings({ memoryLimitGb: gb }).catch(() => null);
                  }}
                  aria-label="Memory limit"
                >
                  <option value={0}>No limit</option>
                  {[4, 8, 12, 16, 24, 32].map((gb) => (
                    <option key={gb} value={gb}>
                      {gb} GB
                    </option>
                  ))}
                </select>
              }
            />
            <Row
              label="Unload idle local models"
              hint="Ask providers to free memory after inactivity (Hub setting)."
              control={
                <select
                  className="input !w-32"
                  value={settings.hubUnloadIdleMinutes}
                  disabled={readOnly}
                  onChange={async (e) => {
                    const mins = Number(e.target.value);
                    await update({ hubUnloadIdleMinutes: mins });
                    await hub.setSettings({ unloadIdleMinutes: mins }).catch(() => null);
                  }}
                  aria-label="Unload idle models"
                >
                  <option value={0}>Never</option>
                  <option value={5}>After 5 min</option>
                  <option value={15}>After 15 min</option>
                  <option value={30}>After 30 min</option>
                  <option value={60}>After 1 hour</option>
                </select>
              }
            />
            <Row
              label="Launch LocalBotz at login"
              hint="Same setting as Settings → General."
              control={
                <Toggle
                  checked={settings.launchAtLogin}
                  disabled={readOnly}
                  label="Launch at login"
                  onChange={(v) => void update({ launchAtLogin: v })}
                />
              }
            />
          </div>
        </>
      )}
    </div>
  );
}
