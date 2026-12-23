import { useCallback, useEffect, useMemo, useState } from "react";
import {
  sidecar,
  type EngineModel,
  type HfModel,
  type HfQuant,
  type MachineInfo,
} from "../lib/sidecar";
import { hub } from "../lib/hub";

/** Models — Your models (downloaded, LocalBotz Engine) + Explore
 * (LocalBotz Picks ranked for this machine + Hugging Face GGUF
 * search with fit assessment). Original design. Downloads happen
 * only on explicit click; gated models show the license/import
 * path and are never bypassed. Est. tok/s is a labeled estimate,
 * replaced by measured Usage speed once a model has run. */

const ratingBadge = (rating: string) =>
  rating === "runs_well"
    ? "bg-teal-100 text-teal-900 dark:bg-teal-900 dark:text-teal-100"
    : rating === "offload"
      ? "bg-amber-100 text-amber-900 dark:bg-amber-900 dark:text-amber-100"
      : "bg-red-100 text-red-900 dark:bg-red-900 dark:text-red-100";

function FitBar({ fraction, label, sizeGb }: { fraction: number; label: string; sizeGb: number }) {
  const pct = Math.round(Math.min(1, Math.max(0, fraction)) * 100);
  return (
    <div>
      <div className="h-1.5 w-full overflow-hidden rounded bg-gray-200 dark:bg-slate-700">
        <div
          className={`h-full ${pct >= 100 ? "bg-teal-500" : pct > 0 ? "bg-amber-500" : "bg-red-400"}`}
          style={{ width: `${Math.max(pct, 4)}%` }}
        />
      </div>
      <div className="mt-0.5 text-xs text-gray-500">
        {label} · {sizeGb.toFixed(2)} GB
      </div>
    </div>
  );
}

export default function Models({
  readOnly,
  onOpenHub,
  onOpenSettings,
}: {
  readOnly: boolean;
  onOpenHub: () => void;
  onOpenSettings: (page: string) => void;
}) {
  const [tab, setTab] = useState<"yours" | "explore">("yours");
  const [machine, setMachine] = useState<MachineInfo | null>(null);
  const [models, setModels] = useState<EngineModel[]>([]);
  const [folders, setFolders] = useState<string[]>([]);
  const [modelsDir, setModelsDir] = useState("");
  const [measured, setMeasured] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<"name" | "size" | "speed">("name");
  const [filter, setFilter] = useState<"all" | "installed" | "fits">("all");
  const [menuFor, setMenuFor] = useState("");
  const [folderInput, setFolderInput] = useState("");

  // Explore state
  const [hfQuery, setHfQuery] = useState("");
  const [hfFilter, setHfFilter] = useState<"popular" | "uncensored" | "finetunes">("popular");
  const [hfResults, setHfResults] = useState<HfModel[] | null>(null);
  const [hfLoading, setHfLoading] = useState(false);
  const [hfError, setHfError] = useState("");
  const [expanded, setExpanded] = useState("");
  const [families, setFamilies] = useState<string[]>([]);
  const [familiesNote, setFamiliesNote] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [m, cat, fol] = await Promise.all([
        sidecar.machine(),
        sidecar.engineCatalog(),
        sidecar.engineFolders().catch(() => ({ folders: [], models_dir: "" })),
      ]);
      setMachine(m);
      setModels(cat.models);
      setFolders(fol.folders);
      setModelsDir(fol.models_dir);
      setError("");
      // Measured speed from Usage replaces the estimate when present.
      const installed = cat.models.filter((x) => x.installed);
      const speeds: Record<string, number> = {};
      await Promise.all(
        installed.map(async (x) => {
          try {
            const a = await hub.usageAnalytics("all", x.id);
            if (a.totals.avgGenerationSpeedTokPerSec) {
              speeds[x.id] = a.totals.avgGenerationSpeedTokPerSec;
            }
          } catch {
            /* hub offline: keep estimate */
          }
        }),
      );
      setMeasured(speeds);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    sidecar
      .engineFamilies()
      .then((f) => {
        setFamilies(f.families);
        setFamiliesNote(f.note);
      })
      .catch(() => null);
  }, [refresh]);

  const act = async (id: string, fn: () => Promise<unknown>, done?: string) => {
    setBusy(id);
    setNotice("");
    try {
      await fn();
      if (done) setNotice(done);
      await refresh();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy("");
      setMenuFor("");
    }
  };

  const setHubCheap = async (model: EngineModel) => {
    const { providers } = await hub.providers();
    const engine = providers.find((p) => p.type === "localbotz-engine");
    if (!engine) throw new Error("LocalBotz Engine provider not registered yet — open Hub once, then retry.");
    await hub.setAliasRoute("hub-cheap", engine.id, model.id);
  };

  const speedOf = (m: EngineModel) =>
    measured[m.id]
      ? { value: measured[m.id], label: "Measured" }
      : m.est_tok_per_sec
        ? { value: m.est_tok_per_sec, label: "Est." }
        : null;

  const downloaded = models.filter((m) => m.installed);
  const visible = useMemo(() => {
    let list = tab === "yours" ? downloaded : models;
    if (filter === "installed") list = list.filter((m) => m.installed);
    if (filter === "fits") list = list.filter((m) => m.rating !== "too_big");
    if (search) {
      const q = search.toLowerCase();
      list = list.filter((m) => `${m.name} ${m.quant} ${m.note}`.toLowerCase().includes(q));
    }
    const sorted = [...list];
    if (sort === "size") sorted.sort((a, b) => a.weights_gb - b.weights_gb);
    else if (sort === "speed") sorted.sort((a, b) => (b.est_tok_per_sec ?? 0) - (a.est_tok_per_sec ?? 0));
    else sorted.sort((a, b) => a.name.localeCompare(b.name));
    return sorted;
  }, [tab, models, downloaded, filter, search, sort]);

  // LocalBotz Picks: best fits for this machine, ranked.
  const picks = useMemo(() => {
    const rank = { runs_well: 2, offload: 1, too_big: 0 } as const;
    return [...models]
      .filter((m) => m.rating !== "too_big")
      .sort(
        (a, b) =>
          rank[b.rating] - rank[a.rating] ||
          b.weights_gb - a.weights_gb,
      )
      .slice(0, 3);
  }, [models]);

  const runHfSearch = async (filterTab = hfFilter) => {
    setHfLoading(true);
    setHfError("");
    try {
      const q = hfQuery.trim();
      if (q.includes("huggingface.co/") || /^[\w.-]+\/[\w.-]+$/.test(q)) {
        const r = await sidecar.engineHfResolve(q);
        if (!r.ok || !r.result) throw new Error(r.error || "Could not resolve that link.");
        setHfResults([r.result]);
      } else {
        const r = await sidecar.engineHfSearch(q, filterTab);
        if (!r.ok) throw new Error(r.error || "Hugging Face search failed.");
        setHfResults(r.results);
      }
    } catch (e) {
      setHfError((e as Error).message);
      setHfResults(null);
    } finally {
      setHfLoading(false);
    }
  };

  const addHfQuant = async (model: HfModel, quant: HfQuant, download: boolean) => {
    const entry = {
      id: `${model.repo}-${quant.quant}`,
      name: `${model.repo.split("/")[1]} ${quant.quant}`,
      weights_gb: quant.size_gb,
      quant: quant.quant,
      license: model.license || "See model page",
      gated: model.gated,
      download_url: model.gated
        ? null
        : `https://huggingface.co/${model.repo}/resolve/main/${quant.file}`,
      source_url: model.url,
      note: `From Hugging Face · ${model.repo}`,
    };
    const r = await sidecar.engineRegisterCustom(entry);
    if (download && !model.gated) {
      await sidecar.engineDownload(r.id);
      setNotice(`Downloading ${entry.name} — watch progress in Your models.`);
    } else if (model.gated) {
      setNotice(
        `${entry.name} is license-gated: accept its license on Hugging Face, download the GGUF, then import it from a model folder. LocalBotz never bypasses a gate.`,
      );
    } else {
      setNotice(`${entry.name} added to Your models.`);
    }
    setTab("yours");
    await refresh();
  };

  const machineLine = machine
    ? `${machine.machine_name} · ${machine.cpu.name} · ${
        machine.gpu?.vram_gb ? `${machine.gpu.vram_gb} GB GPU` : "GPU unknown"
      } · ${machine.ram_total_gb} GB RAM · ${machine.disk_free_gb} GB free`
    : "Detecting your machine…";

  const modelCard = (m: EngineModel, rank?: number) => {
    const speed = speedOf(m);
    return (
      <div key={m.id} className="card relative">
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="font-medium">
              {rank ? <span className="mr-1 text-teal-700 dark:text-teal-400">#{rank}</span> : null}
              {m.name}
              {m.installed && <span title="Downloaded" className="ml-1 text-teal-600">✓</span>}
              {m.loaded && (
                <span className="ml-2 rounded bg-teal-600 px-1.5 py-0.5 text-xs text-white">Loaded</span>
              )}
            </div>
            <div className="text-xs text-gray-500">
              {m.quant} · {(m.context_length ?? m.settings.context_length).toLocaleString()} context ·{" "}
              {(m.installed ? m.installed_gb : m.weights_gb).toFixed(2)} GB
              {speed ? ` · ${speed.label} ${speed.value} tok/s` : ""}
            </div>
            <div className="mt-1 text-xs text-gray-500">{m.note} · {m.license}</div>
          </div>
          <span className={`shrink-0 rounded px-2 py-0.5 text-xs ${ratingBadge(m.rating)}`}>
            {m.fit_label}
          </span>
        </div>
        <div className="mt-2">
          <FitBar fraction={m.gpu_fit_fraction} label={m.fit_label} sizeGb={m.weights_gb} />
        </div>
        {m.download?.status === "downloading" && (
          <p className="mt-2 text-xs text-gray-500">
            Downloading… {m.download.downloaded_gb}/{m.download.total_gb} GB
          </p>
        )}
        {m.download?.status === "error" && (
          <p className="mt-2 text-xs text-red-600">Download failed: {m.download.error}</p>
        )}
        <div className="mt-3 flex items-center gap-2">
          {m.loaded ? (
            <button className="btn-ghost !py-1 text-sm" disabled={busy === m.id || readOnly}
              onClick={() => void act(m.id, () => sidecar.engineUnload(), `${m.name} unloaded.`)}>
              Unload
            </button>
          ) : m.installed ? (
            <button className="btn-primary !py-1 text-sm" disabled={busy === m.id || readOnly}
              onClick={() => void act(m.id, () => sidecar.engineLoad(m.id), `${m.name} loaded in LocalBotz Engine.`)}>
              {busy === m.id ? "Loading…" : "Load"}
            </button>
          ) : m.downloadable ? (
            <button className="btn-primary !py-1 text-sm" disabled={busy === m.id || readOnly}
              onClick={() => void act(m.id, () => sidecar.engineDownload(m.id), `Downloading ${m.name}…`)}>
              Download
            </button>
          ) : (
            <span className="text-xs text-gray-500">
              License-gated / no direct GGUF — import from a model folder below.
            </span>
          )}
          <div className="relative ml-auto">
            <button className="btn-ghost !px-2 !py-1" aria-label={`More actions for ${m.name}`}
              onClick={() => setMenuFor(menuFor === m.id ? "" : m.id)}>
              ⋯
            </button>
            {menuFor === m.id && (
              <div className="absolute right-0 z-10 mt-1 w-52 rounded-md border border-gray-200 bg-white py-1 shadow-lg dark:border-slate-700 dark:bg-slate-900">
                <button className="block w-full px-3 py-1.5 text-left text-sm hover:bg-gray-50 dark:hover:bg-slate-800"
                  onClick={() => onOpenSettings("chat")}>
                  Model settings (Settings → Chat)
                </button>
                <button className="block w-full px-3 py-1.5 text-left text-sm hover:bg-gray-50 dark:hover:bg-slate-800"
                  disabled={!m.installed || readOnly}
                  onClick={() => void act(m.id, () => setHubCheap(m), `${m.name} is now your free hub-cheap route.`)}>
                  Set as hub-cheap (free route)
                </button>
                <button className="block w-full px-3 py-1.5 text-left text-sm hover:bg-gray-50 dark:hover:bg-slate-800"
                  onClick={() => { setMenuFor(""); setNotice(`Model files live in ${modelsDir}`); }}>
                  Show folder
                </button>
                {m.source_url && (
                  <button className="block w-full px-3 py-1.5 text-left text-sm hover:bg-gray-50 dark:hover:bg-slate-800"
                    onClick={() => window.open(m.source_url!, "_blank", "noopener")}>
                    Open source page
                  </button>
                )}
                <button className="block w-full px-3 py-1.5 text-left text-sm text-red-600 hover:bg-gray-50 dark:hover:bg-slate-800"
                  disabled={readOnly}
                  onClick={() => {
                    if (window.confirm(`Delete ${m.name} from this machine?`)) {
                      void act(m.id, () => sidecar.engineDelete(m.id), `${m.name} deleted.`);
                    }
                  }}>
                  Delete
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Models</h1>
          <p className="page-sub">🖥️ Your machine: {machineLine}</p>
        </div>
        <div className="flex items-center gap-2">
          <div className="inline-flex overflow-hidden rounded-lg border border-gray-300 bg-gray-50 p-0.5 dark:border-slate-600 dark:bg-slate-800">
            <button
              className={`rounded-md px-3 py-1 text-sm ${tab === "yours" ? "bg-white font-medium shadow-sm dark:bg-slate-900" : "text-gray-500"}`}
              onClick={() => setTab("yours")}>
              Your models ({downloaded.length})
            </button>
            <button
              className={`rounded-md px-3 py-1 text-sm ${tab === "explore" ? "bg-white font-medium shadow-sm dark:bg-slate-900" : "text-gray-500"}`}
              onClick={() => setTab("explore")}>
              🤗 Explore
            </button>
          </div>
          <button className="btn-ghost !py-1 text-sm" onClick={() => void refresh()} disabled={loading}>
            {loading ? "Checking…" : "Refresh"}
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          Could not load models: {error}{" "}
          <button className="underline" onClick={() => void refresh()}>Retry</button>
        </div>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {tab === "yours" && (
        <>
          <p className="mt-4 text-sm text-gray-500">
            {downloaded.length} downloaded model{downloaded.length === 1 ? "" : "s"} · files in{" "}
            <code className="text-xs">{modelsDir || "…"}</code>
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <input
              className="min-w-52 flex-1 rounded-md border border-gray-300 bg-transparent px-3 py-1.5 text-sm dark:border-slate-600"
              placeholder="Search your models…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <select className="rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600"
              value={sort} onChange={(e) => setSort(e.target.value as typeof sort)} aria-label="Sort">
              <option value="name">Sort: Name</option>
              <option value="size">Sort: Size</option>
              <option value="speed">Sort: Speed</option>
            </select>
            <select className="rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600"
              value={filter} onChange={(e) => setFilter(e.target.value as typeof filter)} aria-label="Filter">
              <option value="all">All</option>
              <option value="installed">Downloaded</option>
              <option value="fits">Fits this machine</option>
            </select>
          </div>

          {loading && !models.length ? (
            <p className="mt-6 text-sm text-gray-500">Loading models…</p>
          ) : visible.length === 0 ? (
            <div className="card mt-4 text-sm text-gray-500">
              <p>No downloaded models yet.</p>
              <button className="btn-primary mt-3" onClick={() => setTab("explore")}>
                Explore models for this machine →
              </button>
            </div>
          ) : (
            <div className="mt-4 space-y-3">{visible.map((m) => modelCard(m))}</div>
          )}
          <div className="card mt-3 flex flex-wrap items-center justify-between gap-3">
            <div>
              <div className="font-medium">🤗 Explore more models on Hugging Face</div>
              <p className="text-sm text-gray-500">
                Search any GGUF quant, finetune, or uncensored variant —
                assessed for your machine.
              </p>
            </div>
            <button className="btn-ghost" onClick={() => setTab("explore")}>
              Explore →
            </button>
          </div>

          <div className="card mt-4">
            <h2 className="section-title">Model folders</h2>
            <p className="text-sm text-gray-500">
              Add a folder with .gguf files (for example one you downloaded
              after accepting a model license) — they are imported into
              LocalBotz Engine; originals stay untouched.
            </p>
            {folders.length > 0 && (
              <ul className="mt-2 space-y-1 text-sm">
                {folders.map((f) => (
                  <li key={f}><code className="text-xs">{f}</code></li>
                ))}
              </ul>
            )}
            <div className="mt-3 flex flex-wrap gap-2">
              <input
                className="min-w-64 flex-1 rounded-md border border-gray-300 bg-transparent px-3 py-1.5 text-sm dark:border-slate-600"
                placeholder="Folder path, e.g. D:\models"
                value={folderInput}
                onChange={(e) => setFolderInput(e.target.value)}
              />
              <button className="btn-ghost" disabled={!folderInput.trim() || readOnly || busy === "folder"}
                onClick={() =>
                  void act("folder", async () => {
                    const r = await sidecar.engineAddFolder(folderInput.trim());
                    setFolderInput("");
                    return r;
                  }, "Folder imported — models are in Your models.")
                }>
                Add folder / import GGUF
              </button>
            </div>
          </div>
        </>
      )}

      {tab === "explore" && (
        <>
          <div className="mt-4 flex flex-wrap gap-2">
            <input
              className="min-w-72 flex-1 rounded-md border border-gray-300 bg-transparent px-3 py-2 text-sm dark:border-slate-600"
              placeholder="Search Hugging Face for any model, quant, or finetune — or paste a link"
              value={hfQuery}
              onChange={(e) => setHfQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void runHfSearch()}
            />
            <select className="rounded-md border border-gray-300 bg-transparent px-2 py-2 text-sm dark:border-slate-600"
              aria-label="Supported families" defaultValue=""
              title={familiesNote}>
              <option value="" disabled>Supported families</option>
              {families.map((f) => (
                <option key={f} value={f}>{f}</option>
              ))}
            </select>
            <button className="btn-primary" onClick={() => void runHfSearch()} disabled={hfLoading}>
              {hfLoading ? "Searching…" : "Search"}
            </button>
          </div>
          {familiesNote && <p className="mt-1 text-xs text-gray-500">{familiesNote}</p>}

          <h2 className="section-title mt-6">⭐ LocalBotz Picks</h2>
          {picks.length === 0 ? (
            <p className="text-sm text-gray-500">No catalog model fits this machine yet.</p>
          ) : (
            <div className="grid gap-3 lg:grid-cols-3">
              {picks.map((m, i) => modelCard(m, i + 1))}
            </div>
          )}

          <div className="card mt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="section-title">🤗 Popular on Hugging Face</h2>
              <div className="flex overflow-hidden rounded-md border border-gray-300 text-sm dark:border-slate-600">
                {(["popular", "uncensored", "finetunes"] as const).map((f) => (
                  <button key={f}
                    className={`px-3 py-1 capitalize ${hfFilter === f ? "bg-teal-600 text-white" : ""}`}
                    onClick={() => {
                      setHfFilter(f);
                      void runHfSearch(f);
                    }}>
                    {f}
                  </button>
                ))}
              </div>
            </div>
            <p className="text-sm text-gray-500">
              Search any GGUF quant, finetune, or uncensored variant —
              assessed for your machine before you download.
            </p>
            {hfError && (
              <p className="mt-2 text-sm text-red-700 dark:text-red-300">
                {hfError}{" "}
                <button className="underline" onClick={() => void runHfSearch()}>Retry</button>
              </p>
            )}
            {hfLoading && <p className="mt-3 text-sm text-gray-500">Searching Hugging Face…</p>}
            {!hfLoading && hfResults === null && !hfError && (
              <button className="btn-ghost mt-3" onClick={() => void runHfSearch()}>
                Show popular GGUF models
              </button>
            )}
            {!hfLoading && hfResults !== null && hfResults.length === 0 && (
              <p className="mt-3 text-sm text-gray-500">No GGUF models matched — try another search.</p>
            )}
            <div className="mt-3 space-y-2">
              {(hfResults ?? []).map((r) => (
                <div key={r.repo} className="rounded-md border border-gray-200 px-3 py-2 dark:border-slate-700">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <button className="font-medium underline-offset-2 hover:underline"
                        onClick={() => setExpanded(expanded === r.repo ? "" : r.repo)}>
                        {r.repo}
                      </button>
                      <div className="text-xs text-gray-500">
                        {r.author} · ⬇ {r.downloads >= 1000 ? `${(r.downloads / 1000).toFixed(r.downloads >= 100000 ? 0 : 1)}K` : r.downloads} / mo · {r.quant_count} quants
                        {r.best_quant ? ` · best ${r.best_quant.quant} ${r.best_quant.size_gb.toFixed(2)} GB` : ""}
                        {r.est_tok_per_sec ? ` · Est. ${r.est_tok_per_sec} tok/s` : ""}
                        {r.gated ? " · license-gated" : ""}
                        {r.license ? ` · ${r.license}` : ""}
                      </div>
                    </div>
                    <span className={`rounded px-2 py-0.5 text-xs ${ratingBadge(r.rating)}`}>
                      {r.fit_label}
                    </span>
                  </div>
                  {r.best_quant && (
                    <div className="mt-2 max-w-md">
                      <FitBar fraction={r.best_quant.gpu_fit_fraction}
                        label={r.best_quant.fit_label} sizeGb={r.best_quant.size_gb} />
                    </div>
                  )}
                  {expanded === r.repo && (
                    <div className="mt-2 space-y-1">
                      {r.quants.map((q) => (
                        <div key={q.file}
                          className={`flex flex-wrap items-center justify-between gap-2 rounded px-2 py-1 text-sm ${
                            q.best ? "bg-teal-50 dark:bg-teal-950" : ""
                          }`}>
                          <span>
                            {q.quant} · {q.size_gb.toFixed(2)} GB
                            {q.best && (
                              <span className="ml-2 rounded bg-teal-600 px-1.5 py-0.5 text-xs text-white">
                                Best quant
                              </span>
                            )}{" "}
                            <span className="text-xs text-gray-500">
                              {q.fit_label}
                              {q.est_tok_per_sec ? ` · Est. ${q.est_tok_per_sec} tok/s` : ""}
                            </span>
                          </span>
                          {r.gated ? (
                            <span className="flex gap-2">
                              <button className="btn-ghost !py-0.5 text-sm"
                                onClick={() => window.open(r.url, "_blank", "noopener")}>
                                Accept license on HF
                              </button>
                              <button className="btn-ghost !py-0.5 text-sm" disabled={readOnly}
                                onClick={() => void act(r.repo, () => addHfQuant(r, q, false))}>
                                Add + import later
                              </button>
                            </span>
                          ) : (
                            <button className="btn-ghost !py-0.5 text-sm" disabled={readOnly || busy === r.repo}
                              onClick={() => void act(r.repo, () => addHfQuant(r, q, true))}>
                              Download
                            </button>
                          )}
                        </div>
                      ))}
                      {r.quants.length === 0 && (
                        <p className="text-sm text-gray-500">No GGUF files in this repo.</p>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>

          <p className="mt-3 text-xs text-gray-500">
            Provider settings (Magnitude/Ollama/cloud keys) live in{" "}
            <button className="underline" onClick={() => onOpenSettings("models")}>
              Settings → Models
            </button>
            . Hub routing:{" "}
            <button className="underline" onClick={onOpenHub}>Creator Hub</button>.
          </p>
        </>
      )}
    </div>
  );
}
