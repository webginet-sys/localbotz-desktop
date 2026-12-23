import { useEffect, useRef, useState } from "react";
import { Page, Row, Section } from "./common";
import { sidecar } from "../../lib/sidecar";
import type {
  AirLLMModel,
  AirLLMRecommendation,
  AirLLMRecommendations,
  AirLLMStatus,
  HardwareInfo,
  OllamaModel,
} from "../../lib/sidecar";
import { useSettings } from "../../lib/settings";
import { HUB_ALIASES, getHubInfo, hub } from "../../lib/hub";

interface Provider {
  id: string;
  label: string;
  testUrl: (settings: { otherProviderUrl: string }) => string;
  headers: (key: string) => Record<string, string>;
}

const PROVIDERS: Provider[] = [
  {
    id: "openai",
    label: "OpenAI",
    testUrl: () => "https://api.openai.com/v1/models",
    headers: (key) => ({ Authorization: `Bearer ${key}` }),
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    testUrl: () => "https://api.deepseek.com/v1/models",
    headers: (key) => ({ Authorization: `Bearer ${key}` }),
  },
  {
    id: "claude",
    label: "Claude",
    testUrl: () => "https://api.anthropic.com/v1/models",
    headers: (key) => ({
      "x-api-key": key,
      "anthropic-version": "2023-06-01",
    }),
  },
  {
    id: "gemini",
    label: "Google Gemini",
    testUrl: () => "https://generativelanguage.googleapis.com/v1beta/models",
    headers: () => ({}),
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    testUrl: () => "https://openrouter.ai/api/v1/models",
    headers: (key) => ({ Authorization: `Bearer ${key}` }),
  },
  {
    id: "other",
    label: "Other (OpenAI-compatible)",
    testUrl: (s) => `${s.otherProviderUrl.replace(/\/$/, "")}/models`,
    headers: (key) => ({ Authorization: `Bearer ${key}` }),
  },
];

type KeyState = "not-connected" | "saved" | "verified" | "failed";

function formatBytes(size: number): string {
  if (size >= 1024 ** 3) return `${(size / 1024 ** 3).toFixed(1)} GB`;
  if (size >= 1024 ** 2) return `${(size / 1024 ** 2).toFixed(0)} MB`;
  return `${size} B`;
}

export default function Models() {
  const { settings, update } = useSettings();
  const [ollama, setOllama] = useState<{
    running: boolean;
    version: string | null;
    models: OllamaModel[];
    resolvedDefault: string | null;
    error?: string;
  } | null>(null);
  const [hardware, setHardware] = useState<HardwareInfo | null>(null);
  const [keys, setKeys] = useState<Record<string, { value: string; state: KeyState; note: string }>>({});
  const [testing, setTesting] = useState<string>("");
  const [pullName, setPullName] = useState("");
  const [pulling, setPulling] = useState(false);
  const [pullProgress, setPullProgress] = useState<{
    status: string;
    completed: number;
    total: number;
  } | null>(null);
  const [pullError, setPullError] = useState("");
  const [deleting, setDeleting] = useState("");
  const pullAbortRef = useRef<AbortController | null>(null);

  // -- AirLLM (big models on a weak PC) -------------------------------
  const [airllm, setAirllm] = useState<AirLLMStatus | null>(null);
  const [airllmModels, setAirllmModels] = useState<AirLLMModel[]>([]);
  const [recs, setRecs] = useState<AirLLMRecommendations | null>(null);
  const [installing, setInstalling] = useState(false);
  const [installDetail, setInstallDetail] = useState("");
  const [installError, setInstallError] = useState("");
  const [confirmRepo, setConfirmRepo] = useState<AirLLMRecommendation | null>(null);
  const [dlRepo, setDlRepo] = useState("");
  const [dlProgress, setDlProgress] = useState<{
    repo: string;
    stage: string;
    downloaded: number;
    total: number;
    detail: string;
  } | null>(null);
  const [dlError, setDlError] = useState("");
  const [loadingModel, setLoadingModel] = useState("");
  const [loadDetail, setLoadDetail] = useState("");
  const [airllmError, setAirllmError] = useState("");
  const [airllmDeleting, setAirllmDeleting] = useState("");
  const dlAbortRef = useRef<AbortController | null>(null);

  const refreshAirllm = () => {
    sidecar
      .airllmStatus()
      .then(setAirllm)
      .catch(() =>
        setAirllm({ installed: false, airllm_version: null, torch_version: null, cuda: false, models_dir: "", disk_free_bytes: 0, disk_free_gb: 0, loaded: null, busy: false, busy_what: null }),
      );
    sidecar
      .airllmModels()
      .then((data) => setAirllmModels(data.models))
      .catch(() => {});
    sidecar
      .airllmRecommendations()
      .then(setRecs)
      .catch(() => {});
  };

  const refreshOllama = () => {
    sidecar
      .ollamaModels()
      .then((data) =>
        setOllama({
          running: data.running,
          version: data.version,
          models: data.models,
          resolvedDefault: data.resolved_default,
          error: data.error,
        }),
      )
      .catch((e: Error) =>
        setOllama({ running: false, version: null, models: [], resolvedDefault: null, error: e.message }),
      );
    sidecar.ollamaHardware().then(setHardware).catch(() => {});
  };

  useEffect(() => {
    refreshOllama();
    refreshAirllm();
    Promise.all(
      PROVIDERS.map((p) =>
        sidecar
          .secretPresent(p.id)
          .then((r) => [p.id, r.present] as const)
          .catch(() => [p.id, false] as const),
      ),
    ).then((pairs) => {
      const next: Record<string, { value: string; state: KeyState; note: string }> = {};
      for (const [id, present] of pairs) {
        next[id] = { value: "", state: present ? "saved" : "not-connected", note: present ? "Saved, not checked" : "Not connected" };
      }
      setKeys(next);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const saveKey = async (p: Provider) => {
    const entry = keys[p.id];
    if (!entry?.value.trim()) return;
    await sidecar.setSecret(p.id, entry.value.trim());
    setKeys((k) => ({
      ...k,
      [p.id]: { value: "", state: "saved", note: "Saved, not checked" },
    }));
  };

  const testKey = async (p: Provider) => {
    const entry = keys[p.id];
    // The key is only in the input while the user is typing it; once
    // saved it lives in the keychain and is never returned. Testing a
    // saved key needs the key typed again — say so honestly.
    if (!entry?.value.trim()) {
      setKeys((k) => ({
        ...k,
        [p.id]: { ...k[p.id], note: "Paste the key again to test it — saved keys are never shown back." },
      }));
      return;
    }
    if (p.id === "other" && !settings.otherProviderUrl.trim()) {
      setKeys((k) => ({
        ...k,
        [p.id]: { ...k[p.id], note: "Enter the provider's base URL first (e.g. https://api.example.com/v1)." },
      }));
      return;
    }
    setTesting(p.id);
    try {
      const url =
        p.id === "gemini"
          ? `${p.testUrl(settings)}?key=${encodeURIComponent(entry.value.trim())}`
          : p.testUrl(settings);
      const res = await fetch(url, {
        headers: p.headers(entry.value.trim()),
        signal: AbortSignal.timeout(10000),
      });
      if (res.ok) {
        setKeys((k) => ({ ...k, [p.id]: { value: "", state: "verified", note: "Verified" } }));
        await sidecar.setSecret(p.id, entry.value.trim());
      } else {
        setKeys((k) => ({
          ...k,
          [p.id]: { ...k[p.id], state: "failed", note: `Key rejected (HTTP ${res.status})` },
        }));
      }
    } catch (e) {
      setKeys((k) => ({
        ...k,
        [p.id]: { ...k[p.id], state: "failed", note: `Could not reach ${p.label}: ${(e as Error).message}` },
      }));
    } finally {
      setTesting("");
    }
  };

  const startPull = async () => {
    const name = pullName.trim();
    if (!name || pulling) return;
    setPulling(true);
    setPullError("");
    setPullProgress({ status: "starting", completed: 0, total: 0 });
    const controller = new AbortController();
    pullAbortRef.current = controller;
    try {
      await sidecar.ollamaPull(
        name,
        (event) => {
          const status = String(event.status ?? "");
          setPullProgress({
            status,
            completed: Number(event.completed ?? 0),
            total: Number(event.total ?? 0),
          });
        },
        controller.signal,
      );
      setPullName("");
      refreshOllama();
    } catch (e) {
      const err = e as Error;
      if (err.name === "AbortError") {
        setPullError("Pull stopped — Ollama may keep downloading in the background.");
      } else {
        setPullError(err.message);
      }
    } finally {
      setPulling(false);
      pullAbortRef.current = null;
    }
  };

  const deleteModel = async (name: string) => {
    if (!window.confirm(`Delete the local model ${name}?`)) return;
    setDeleting(name);
    try {
      await sidecar.ollamaDelete(name);
      refreshOllama();
    } catch (e) {
      setPullError(`Could not delete ${name}: ${(e as Error).message}`);
    } finally {
      setDeleting("");
    }
  };

  // -- AirLLM actions ---------------------------------------------------
  const installAirllm = async () => {
    if (installing) return;
    setInstalling(true);
    setInstallError("");
    setInstallDetail("Starting the install…");
    const controller = new AbortController();
    try {
      await sidecar.airllmInstall((event) => {
        if (event.type === "error") {
          setInstallError(event.error || "Install failed.");
        } else if (event.detail) {
          setInstallDetail(event.detail);
        }
      }, controller.signal);
      refreshAirllm();
    } catch (e) {
      const err = e as Error;
      if (err.name !== "AbortError") setInstallError(err.message);
    } finally {
      setInstalling(false);
    }
  };

  const loadAirllmModel = async (name: string) => {
    if (loadingModel) return;
    setLoadingModel(name);
    setLoadDetail(`Loading ${name}…`);
    setAirllmError("");
    try {
      await sidecar.airllmLoad(name, (event) => {
        if (event.type === "error") throw new Error(event.error || "Load failed.");
        if (event.detail) setLoadDetail(event.detail);
      });
      setLoadDetail(`${name} is loaded — pick it in Sessions to chat.`);
      refreshAirllm();
    } catch (e) {
      setAirllmError(`Could not load ${name}: ${(e as Error).message}`);
    } finally {
      setLoadingModel("");
    }
  };

  const downloadAndLoad = async (repoId: string) => {
    if (dlProgress || loadingModel) return;
    setDlError("");
    setAirllmError("");
    setConfirmRepo(null);
    setDlProgress({ repo: repoId, stage: "starting", downloaded: 0, total: 0, detail: "Checking disk space…" });
    const controller = new AbortController();
    dlAbortRef.current = controller;
    try {
      await sidecar.airllmDownload(repoId, (event) => {
        if (event.type === "error") throw new Error(event.error || "Download failed.");
        if (event.type === "progress") {
          setDlProgress({
            repo: repoId,
            stage: event.stage ?? "downloading",
            downloaded: event.downloaded ?? 0,
            total: event.total ?? 0,
            detail: event.detail ?? "",
          });
        }
      }, controller.signal);
      setDlProgress(null);
      await loadAirllmModel(repoId);
      refreshAirllm();
    } catch (e) {
      const err = e as Error;
      setDlProgress(null);
      if (err.name === "AbortError") {
        setDlError("Download stopped — the partial download stays on disk; start it again to resume.");
      } else {
        setDlError(err.message);
      }
    } finally {
      dlAbortRef.current = null;
    }
  };

  const downloadOnly = async () => {
    const repoId = dlRepo.trim();
    if (!repoId || dlProgress) return;
    setDlError("");
    setDlProgress({ repo: repoId, stage: "starting", downloaded: 0, total: 0, detail: "Checking disk space…" });
    const controller = new AbortController();
    dlAbortRef.current = controller;
    try {
      await sidecar.airllmDownload(repoId, (event) => {
        if (event.type === "error") throw new Error(event.error || "Download failed.");
        if (event.type === "progress") {
          setDlProgress({
            repo: repoId,
            stage: event.stage ?? "downloading",
            downloaded: event.downloaded ?? 0,
            total: event.total ?? 0,
            detail: event.detail ?? "",
          });
        }
      }, controller.signal);
      setDlRepo("");
      refreshAirllm();
    } catch (e) {
      const err = e as Error;
      if (err.name !== "AbortError") setDlError(err.message);
      else setDlError("Download stopped — the partial download stays on disk; start it again to resume.");
    } finally {
      setDlProgress(null);
      dlAbortRef.current = null;
    }
  };

  const unloadAirllmModel = async () => {
    await sidecar.airllmUnload();
    refreshAirllm();
  };

  const deleteAirllmModel = async (repoId: string) => {
    if (!window.confirm(`Delete the AirLLM model ${repoId}? This frees its disk space.`)) return;
    setAirllmDeleting(repoId);
    try {
      await sidecar.airllmDelete(repoId);
      refreshAirllm();
    } catch (e) {
      setAirllmError(`Could not delete ${repoId}: ${(e as Error).message}`);
    } finally {
      setAirllmDeleting("");
    }
  };

  const speedPill = (cls: string) => {
    if (cls === "usable") return <span className="pill">Usable</span>;
    if (cls === "slow") return <span className="pill warn">Slow</span>;
    return <span className="pill bad">Very slow</span>;
  };

  const statePill = (state: KeyState) => {
    if (state === "verified") return <span className="pill">Verified</span>;
    if (state === "saved") return <span className="pill warn">Saved, not checked</span>;
    if (state === "failed") return <span className="pill bad">Failed</span>;
    return <span className="pill">Not connected</span>;
  };

  const pullPercent =
    pullProgress && pullProgress.total > 0
      ? Math.round((pullProgress.completed / pullProgress.total) * 100)
      : null;

  return (
    <Page
      title="Models"
      sub="Where requests go. Local first — Ollama, AirLLM for big models on a weak PC, and llama.cpp — with optional cloud providers using your own keys."
    >
      <Section title="Local models">
        <Row
          label="Ollama"
          hint={
            ollama?.running
              ? `Running${ollama.version ? ` · ${ollama.version}` : ""} · ${ollama.models.length} model(s) installed`
              : "Not running on this computer"
          }
          control={
            <button className="btn-ghost" onClick={refreshOllama}>
              Check again
            </button>
          }
        />
        {ollama && !ollama.running && (
          <p className="text-sm text-gray-500">
            {ollama.error ?? "Ollama is not running."} Install Ollama from{" "}
            <a className="underline" href="https://ollama.com/download" target="_blank" rel="noreferrer">
              ollama.com/download
            </a>
            , start it, then pull a model below.
          </p>
        )}
        {ollama?.running && ollama.models.length > 0 && (
          <ul className="space-y-1 text-sm">
            {ollama.models.map((m) => (
              <li
                key={m.name}
                className="flex items-center justify-between rounded-md bg-gray-50 px-3 py-1.5 dark:bg-slate-800"
              >
                <span className="font-mono text-xs">
                  {m.name} · {formatBytes(m.size)}
                  {ollama.resolvedDefault === m.name && (
                    <span className="ml-2 text-teal-700 dark:text-teal-300">App default</span>
                  )}
                </span>
                <button
                  className="btn-ghost !py-0.5 text-xs"
                  onClick={() => void deleteModel(m.name)}
                  disabled={deleting === m.name}
                >
                  {deleting === m.name ? "Deleting…" : "Delete"}
                </button>
              </li>
            ))}
          </ul>
        )}
        <div>
          <label className="label" htmlFor="pull-name">Install a model</label>
          <div className="flex gap-2">
            <input
              id="pull-name"
              className="input"
              placeholder="e.g. qwen2.5:7b"
              value={pullName}
              onChange={(e) => setPullName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") void startPull();
              }}
              disabled={pulling || !ollama?.running}
              list="suggested-models"
            />
            <datalist id="suggested-models">
              <option value="qwen2.5:0.5b" />
              <option value="qwen2.5:3b" />
              <option value="qwen2.5:7b" />
              <option value="qwen2.5:14b" />
              <option value="llama3.2:1b" />
              <option value="llama3.2:3b" />
            </datalist>
            {pulling ? (
              <button
                className="btn-ghost shrink-0"
                onClick={() => pullAbortRef.current?.abort()}
              >
                Stop pull
              </button>
            ) : (
              <button
                className="btn-primary shrink-0"
                onClick={() => void startPull()}
                disabled={!pullName.trim() || !ollama?.running}
              >
                Pull
              </button>
            )}
          </div>
          {pullProgress && (
            <div className="mt-2">
              <div className="h-2 overflow-hidden rounded bg-gray-200 dark:bg-slate-700">
                <div
                  className="h-full bg-teal-600 transition-all"
                  style={{ width: `${pullPercent ?? 5}%` }}
                />
              </div>
              <p className="mt-1 text-xs text-gray-500">
                {pullProgress.status}
                {pullPercent !== null && ` · ${pullPercent}%`}
                {pullProgress.status === "success" && " — installed."}
              </p>
            </div>
          )}
          {pullError && <p className="mt-1 text-sm text-red-700">{pullError}</p>}
        </div>
        <div>
          <label className="label" htmlFor="ollama-url">Ollama address</label>
          <input
            id="ollama-url"
            className="input"
            value={settings.ollamaUrl}
            onChange={(e) => update({ ollamaUrl: e.target.value })}
          />
        </div>
        {hardware && (
          <p className="text-sm text-gray-500">
            This computer: {hardware.ram_total_gb} GB RAM
            {hardware.ram_free_gb > 0 && ` (${hardware.ram_free_gb} GB free)`},{" "}
            {hardware.cpu_count} CPUs
            {hardware.gpu
              ? `, GPU ${hardware.gpu.name} (${hardware.gpu.vram_gb} GB VRAM)`
              : ", no GPU detected"}
            . Suggested model: <strong>{hardware.suggested_model}</strong> —{" "}
            {hardware.suggested_reason}.
          </p>
        )}
      </Section>

      <Section title="AirLLM — big models on a weak PC">
        <p className="text-sm text-gray-500">
          AirLLM runs huge models on a small GPU — or on CPU only — by
          streaming the model&apos;s layers from disk one at a time. A 70B
          model runs on a single 4GB GPU; the trade is speed: seconds per
          token is normal on a weak PC. Everything stays on this computer,
          and nothing is sent to the VPS. AirLLM is a pip package (Apache
          2.0), not LocalBotz code.
        </p>
        {airllm && !airllm.installed ? (
          <div>
            <Row
              label="AirLLM"
              hint="Not installed in this Python yet"
              control={
                <button className="btn-primary" onClick={() => void installAirllm()} disabled={installing}>
                  {installing ? "Installing…" : "Install AirLLM"}
                </button>
              }
            />
            <p className="text-sm text-gray-500">
              Installs the <code>airllm</code> package plus torch — about a
              1&nbsp;GB download for the CPU build (more for the GPU build).
              On a PC with an NVIDIA GPU the CUDA build of torch is
              installed instead. In a packaged release build this button
              cannot install packages — AirLLM has to be bundled with the
              app installer.
            </p>
            {installDetail && <p className="mt-1 text-sm text-gray-500">{installDetail}</p>}
            {installError && <p className="mt-1 text-sm text-red-700">{installError}</p>}
          </div>
        ) : (
          <>
            <Row
              label="AirLLM"
              hint={
                airllm
                  ? `Installed${airllm.airllm_version ? ` · airllm ${airllm.airllm_version}` : ""}${airllm.torch_version ? ` · torch ${airllm.torch_version}` : ""} · ${airllm.cuda ? "GPU (CUDA)" : "CPU only"} · ${airllm.disk_free_gb} GB free`
                  : "Checking…"
              }
              control={
                <button className="btn-ghost" onClick={refreshAirllm}>
                  Check again
                </button>
              }
            />
            {airllm?.loaded && (
              <p className="text-sm">
                Loaded: <strong className="font-mono text-xs">{airllm.loaded}</strong>{" "}
                <button className="btn-ghost !py-0.5 text-xs" onClick={() => void unloadAirllmModel()}>
                  Unload
                </button>
              </p>
            )}
            {airllm?.busy && (
              <p className="text-sm text-amber-700">
                AirLLM is busy ({airllm.busy_what}) — wait for it to finish.
              </p>
            )}

            {recs?.recommended && !confirmRepo && !dlProgress && !loadingModel && (
              <div className="rounded-md border border-teal-600 bg-teal-50 p-3 dark:bg-teal-950">
                <div className="font-medium">Biggest model this PC can run</div>
                <p className="mt-1 text-sm text-gray-700 dark:text-gray-300">
                  <strong className="font-mono text-xs">{recs.recommended.label}</strong>{" "}
                  ({recs.recommended.params_b}B) — needs about{" "}
                  {recs.recommended.disk_needed_gb} GB free, you have{" "}
                  {recs.recommended.disk_free_gb} GB. {recs.recommended.speed_note}
                </p>
                <p className="mt-1 text-sm font-medium text-amber-800 dark:text-amber-200">
                  Before you start: big models on a weak PC are slow — seconds
                  per token is normal, and a long answer takes a while. The
                  download + layer split takes a while too, and needs{" "}
                  {recs.recommended.disk_needed_gb} GB free at peak.
                </p>
                <button
                  className="btn-primary mt-2"
                  onClick={() => setConfirmRepo(recs.recommended)}
                  disabled={!!airllm?.busy}
                >
                  Download &amp; load {recs.recommended.label}
                </button>
              </div>
            )}
            {confirmRepo && (
              <div className="rounded-md border border-amber-600 bg-amber-50 p-3 dark:bg-amber-950">
                <div className="font-medium">
                  Download &amp; load {confirmRepo.label}?
                </div>
                <p className="mt-1 text-sm">
                  {confirmRepo.label} ({confirmRepo.params_b}B) needs about{" "}
                  {confirmRepo.disk_needed_gb} GB free at peak (download +
                  layer split) — this PC has {confirmRepo.disk_free_gb} GB
                  free. Speed on this PC: {confirmRepo.speed_note} The
                  download and the first load take a while; leave the app
                  open until it finishes.
                </p>
                <div className="mt-2 flex gap-2">
                  <button
                    className="btn-primary"
                    onClick={() => void downloadAndLoad(confirmRepo.repo_id)}
                  >
                    Yes — start the download
                  </button>
                  <button className="btn-ghost" onClick={() => setConfirmRepo(null)}>
                    Cancel
                  </button>
                </div>
              </div>
            )}
            {dlProgress && (
              <div>
                <div className="h-2 overflow-hidden rounded bg-gray-200 dark:bg-slate-700">
                  <div
                    className="h-full bg-teal-600 transition-all"
                    style={{
                      width: `${
                        dlProgress.total > 0
                          ? Math.min(100, Math.round((dlProgress.downloaded / dlProgress.total) * 100))
                          : 5
                      }%`,
                    }}
                  />
                </div>
                <p className="mt-1 text-xs text-gray-500">
                  {dlProgress.repo} · {dlProgress.stage} — {dlProgress.detail}
                  {dlProgress.total > 0 &&
                    ` · ${(dlProgress.downloaded / 1024 ** 3).toFixed(1)} / ${(dlProgress.total / 1024 ** 3).toFixed(1)} GB`}
                </p>
                <button className="btn-ghost mt-1 !py-0.5 text-xs" onClick={() => dlAbortRef.current?.abort()}>
                  Stop download
                </button>
              </div>
            )}
            {loadingModel && (
              <p className="text-sm text-gray-500">{loadDetail}</p>
            )}
            {dlError && <p className="text-sm text-red-700">{dlError}</p>}
            {airllmError && <p className="text-sm text-red-700">{airllmError}</p>}
            {loadDetail && !loadingModel && !airllmError && (
              <p className="text-sm text-gray-500">{loadDetail}</p>
            )}

            {airllmModels.length > 0 && (
              <ul className="space-y-1 text-sm">
                {airllmModels.map((m) => (
                  <li
                    key={m.repo_id}
                    className="flex items-center justify-between rounded-md bg-gray-50 px-3 py-1.5 dark:bg-slate-800"
                  >
                    <span className="font-mono text-xs">
                      {m.repo_id} · {formatBytes(m.size)}
                      {m.split ? " · split" : " · downloaded, not split yet"}
                      {airllm?.loaded === m.repo_id && (
                        <span className="ml-2 text-teal-700 dark:text-teal-300">Loaded</span>
                      )}
                    </span>
                    <span className="flex gap-1">
                      <button
                        className="btn-ghost !py-0.5 text-xs"
                        onClick={() => void loadAirllmModel(m.repo_id)}
                        disabled={!!loadingModel || !!dlProgress || airllm?.loaded === m.repo_id}
                      >
                        {loadingModel === m.repo_id ? "Loading…" : "Load"}
                      </button>
                      <button
                        className="btn-ghost !py-0.5 text-xs"
                        onClick={() => void deleteAirllmModel(m.repo_id)}
                        disabled={airllmDeleting === m.repo_id}
                      >
                        {airllmDeleting === m.repo_id ? "Deleting…" : "Delete"}
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            )}

            {recs && (
              <div>
                <div className="label">Suggested models — biggest first for this PC</div>
                <ul className="space-y-1 text-sm">
                  {recs.candidates.map((c) => (
                    <li
                      key={c.repo_id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700"
                    >
                      <span>
                        <span className="font-mono text-xs">{c.label}</span>{" "}
                        <span className="text-xs text-gray-500">
                          {c.params_b}B · ~{c.size_gb} GB model · needs ~{c.disk_needed_gb} GB free
                          {c.on_disk ? " · on disk" : ""}
                        </span>
                        <span className="ml-2">{speedPill(c.speed_class)}</span>
                        <span className="block text-xs text-gray-500">{c.speed_note}</span>
                        {!c.fits_disk && (
                          <span className="block text-xs text-red-700">
                            Does not fit — needs {c.disk_needed_gb} GB free, this PC has {c.disk_free_gb} GB.
                          </span>
                        )}
                      </span>
                      <button
                        className="btn-ghost shrink-0 !py-0.5 text-xs"
                        onClick={() => {
                          if (c.on_disk) void loadAirllmModel(c.repo_id);
                          else setConfirmRepo(c);
                        }}
                        disabled={!!dlProgress || !!loadingModel || !c.fits_disk}
                        title={c.on_disk ? "Load this model" : "Download & load — shows the speed warning first"}
                      >
                        {c.on_disk ? "Load" : "Download & load"}
                      </button>
                    </li>
                  ))}
                </ul>
                <p className="mt-1 text-xs text-gray-500">
                  Model sizes are approximate (fp16 weights); the download
                  re-checks the real size first and refuses when the disk is
                  too small. The 70B-on-4GB and 671B-on-12GB figures are
                  AirLLM&apos;s own claims, not measured here.
                </p>
              </div>
            )}

            <div>
              <label className="label" htmlFor="airllm-repo">Or download any Hugging Face model</label>
              <div className="flex gap-2">
                <input
                  id="airllm-repo"
                  className="input"
                  placeholder="e.g. Qwen/Qwen2.5-0.5B-Instruct"
                  value={dlRepo}
                  onChange={(e) => setDlRepo(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void downloadOnly();
                  }}
                  disabled={!!dlProgress}
                />
                <button
                  className="btn-primary shrink-0"
                  onClick={() => void downloadOnly()}
                  disabled={!dlRepo.trim() || !!dlProgress}
                >
                  Download
                </button>
              </div>
              <p className="mt-1 text-xs text-gray-500">
                You never need a repo id by hand — the suggestions above
                cover the usual sizes. Any repo must be a model AirLLM
                supports (Qwen, Llama, DeepSeek, Phi, Gemma and more).
              </p>
            </div>
          </>
        )}
      </Section>

      <Section title="Router rules">
        <div>
          <label className="label" htmlFor="router-fast">Fast model — simple steps</label>
          <select
            id="router-fast"
            className="input"
            value={settings.routerFastModel}
            onChange={(e) => update({ routerFastModel: e.target.value })}
          >
            <option value="">Auto — smallest installed model</option>
            {(ollama?.models ?? []).map((m) => (
              <option key={m.name} value={m.name}>{m.name}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="router-strong">
            Strong model — planning{" "}
            <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-900 dark:text-amber-200">
              Not yet active
            </span>
          </label>
          <select
            id="router-strong"
            className="input"
            value={settings.routerStrongModel}
            disabled
            aria-describedby="router-strong-note"
            onChange={(e) => update({ routerStrongModel: e.target.value })}
          >
            <option value="">Auto — largest installed model</option>
            {(ollama?.models ?? []).map((m) => (
              <option key={m.name} value={m.name}>{m.name}</option>
            ))}
          </select>
        </div>
        <p className="text-sm text-gray-500">
          There is no per-step router yet: a run uses the one model you
          choose in the composer for every step. “App default” uses the
          fast model above when it is installed, otherwise the smallest
          installed model.
        </p>
        <p id="router-strong-note" className="text-sm text-gray-500">
          The strong/planning model is not wired into the agent yet, so
          it is disabled — a previously saved value is kept but unused.
          For planning quality today, pick a stronger model in the
          composer, or set Settings → Service model → Planning (used by
          Browser Agent planning).
        </p>
      </Section>

      <Section title="Creator Hub — providers, aliases, failover">
        <p className="text-sm text-gray-500">
          Sessions can pick <strong>Hub Cheap / Fast / Quality</strong> in
          the model picker. Each alias routes to providers you configure
          in the Hub — local Magnitude/Ollama at $0, or official cloud
          APIs (Gemini, Claude, OpenAI, OpenRouter) with automatic
          failover, employee keys, budgets and cost tracking. Provider
          keys are encrypted inside the Hub on this PC.
        </p>
        {HUB_ALIASES.map((a) => (
          <Row
            key={a.id}
            label={`${a.label} (${a.id})`}
            hint={a.hint}
            control={<span className="text-xs text-gray-500">in model picker</span>}
          />
        ))}
        <Row
          label="Magnitude (free local models)"
          hint="Runs open models across your GPU/RAM/SSD — no API key, $0 tokens. Default http://127.0.0.1:10100/inference/v1"
          control={
            <button
              className="btn-ghost"
              onClick={async () => {
                try {
                  await hub.addMagnitude();
                  window.alert("Magnitude added to Creator Hub. Route hub-cheap to it in the Hub dashboard → Load Balancer.");
                } catch (e) {
                  window.alert((e as Error).message);
                }
              }}
            >
              Add to Hub
            </button>
          }
        />
        <Row
          label="Hub dashboard"
          hint="Providers, routes, employee keys, jobs, usage, Hub Doctor"
          control={
            <button
              className="btn-ghost"
              onClick={async () => {
                const info = await getHubInfo();
                window.open(info.url, "_blank", "noopener");
              }}
            >
              Open dashboard
            </button>
          }
        />
      </Section>

      <Section title="Cloud provider keys (saved in keychain)">
        <p className="text-sm text-gray-500">
          Keys are stored in the OS keychain, never in the database or logs.
          A saved key is never shown back — paste it again to test it.
          For chat, add the same official key inside Creator Hub above —
          that is where load balancing and failover happen.
        </p>
        {PROVIDERS.map((p) => {
          const entry = keys[p.id] ?? { value: "", state: "not-connected" as KeyState, note: "Not connected" };
          return (
            <div key={p.id} className="rounded-md border border-gray-200 p-3 dark:border-slate-700">
              <div className="flex items-center justify-between">
                <span className="font-medium">{p.label}</span>
                {statePill(entry.state)}
              </div>
              {p.id === "other" && (
                <div className="mt-2">
                  <label className="label" htmlFor="other-url">Base URL</label>
                  <input
                    id="other-url"
                    className="input"
                    placeholder="https://api.example.com/v1"
                    value={settings.otherProviderUrl}
                    onChange={(e) => update({ otherProviderUrl: e.target.value })}
                  />
                </div>
              )}
              <div className="mt-2 flex gap-2">
                <input
                  type="password"
                  className="input"
                  placeholder="Paste API key…"
                  value={entry.value}
                  autoComplete="off"
                  onChange={(e) =>
                    setKeys((k) => ({ ...k, [p.id]: { ...entry, value: e.target.value } }))
                  }
                />
                <button className="btn-ghost shrink-0" onClick={() => void saveKey(p)} disabled={!entry.value.trim()}>
                  Save
                </button>
                <button
                  className="btn-ghost shrink-0"
                  onClick={() => void testKey(p)}
                  disabled={testing === p.id}
                >
                  {testing === p.id ? "Testing…" : "Test key"}
                </button>
                {entry.state !== "not-connected" && (
                  <button
                    className="btn-ghost shrink-0"
                    onClick={async () => {
                      await sidecar.deleteSecret(p.id);
                      setKeys((k) => ({
                        ...k,
                        [p.id]: { value: "", state: "not-connected", note: "Not connected" },
                      }));
                    }}
                  >
                    Remove
                  </button>
                )}
              </div>
              <p className="mt-1 text-xs text-gray-500">{entry.note}</p>
            </div>
          );
        })}
      </Section>
    </Page>
  );
}
