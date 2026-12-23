import { useEffect, useState } from "react";
import { CardRow, Page, Segmented, Toggle } from "./common";
import { useSettings } from "../../lib/settings";
import {
  sidecar,
  type EngineStatus,
  type MachineInfo,
} from "../../lib/sidecar";
import { hub } from "../../lib/hub";

const LANGUAGES = [
  { code: "en", name: "English" },
  { code: "ar", name: "العربية (Arabic)" },
  { code: "de", name: "Deutsch" },
  { code: "es", name: "Español" },
  { code: "fr", name: "Français" },
  { code: "zh", name: "中文 (Chinese)" },
];

/** Settings > General: Your machine card, memory limits, loaded-model
 * status, theme, launch at login, automatic updates, Hugging Face
 * sign-in status, unload idle models. */
export default function General() {
  const { settings, update } = useSettings();
  const [machine, setMachine] = useState<MachineInfo | null>(null);
  const [engine, setEngine] = useState<EngineStatus | null>(null);
  const [hf, setHf] = useState<{ signed_in: boolean; source: string | null } | null>(null);
  const [launchDetail, setLaunchDetail] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      sidecar.machine().catch(() => null),
      sidecar.engineStatus().catch(() => null),
      sidecar.hfStatus().catch(() => null),
    ]).then(([m, e, h]) => {
      if (cancelled) return;
      setMachine(m);
      setEngine(e);
      setHf(h);
      if (!m) setError("Could not read this machine from the sidecar.");
    });
    sidecar
      .getLaunchAtLogin()
      .then((s) => {
        if (!cancelled) setLaunchDetail(s.detail);
      })
      .catch(() => null);
    return () => {
      cancelled = true;
    };
  }, []);

  async function setLaunchAtLogin(v: boolean) {
    await update({ launchAtLogin: v });
    try {
      const s = await sidecar.setLaunchAtLogin(v);
      setLaunchDetail(s.detail);
    } catch (e) {
      setLaunchDetail(
        `Could not apply the system setting: ${e instanceof Error ? e.message : "unknown error"}`,
      );
    }
  }

  const loaded = engine?.loaded ?? null;
  const vramTotal = machine?.gpu?.vram_gb ?? null;
  const weights = loaded?.weights_gb_estimate ?? 0;
  const context = loaded?.context_gb_estimate ?? 0;
  const overhead = loaded ? Math.max(0.1, weights * 0.05) : 0;
  const usedGb = weights + context + overhead;
  const barPct = (gb: number) =>
    vramTotal ? Math.min(100, (gb / vramTotal) * 100) : 0;
  const ramOptions = [4, 8, 12, 16, 24, 26, 32, 48, 64].filter(
    (gb) => !machine || gb <= Math.max(4, machine.ram_total_gb),
  );

  const stat = (label: string, value: string) => (
    <div className="text-right">
      <div className="text-xs text-gray-500">{label}</div>
      <div className="text-xl font-bold">{value}</div>
    </div>
  );

  return (
    <Page title="General">
      {error && <p className="text-sm text-red-700">{error}</p>}

      <div className="card">
        <CardRow
          label="Your name"
          hint="Used in the Home greeting, e.g. “Good afternoon, David.”"
          control={
            <input
              className="input !w-56"
              placeholder="David"
              value={settings.profileName}
              aria-label="Your name"
              onChange={(e) => void update({ profileName: e.target.value })}
            />
          }
        />
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Simple menu"
            hint="Home, Tasks and goals, Library, Marketplace and your Agents. More shows every page."
            control={
              <Toggle
                checked={settings.railSimple}
                onChange={(v) => void update({ railSimple: v })}
                label="Simple menu"
              />
            }
          />
        </div>
      </div>

      <div className="card">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="text-base font-bold">Your machine</h2>
            <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
              {machine
                ? `${machine.machine_name} · ${machine.cpu.name}`
                : "Reading this machine…"}
            </p>
            <p className="text-sm text-gray-500">
              {machine?.gpu ? machine.gpu.name : "No GPU detected"}
            </p>
          </div>
          <div className="flex gap-6">
            {stat("GPU memory", vramTotal ? `${vramTotal} GB` : "—")}
            {stat("RAM", machine ? `${machine.ram_total_gb} GB` : "—")}
            {stat("Free disk", machine ? `${machine.disk_free_gb} GB` : "—")}
          </div>
        </div>
        <div className="mt-4 border-t border-gray-100 pt-3 dark:border-slate-800">
          <CardRow
            label="Memory limits"
            hint="RAM cap for local models (0 = no limit)."
            control={
              <select
                className="input !w-auto"
                value={settings.hubMemoryLimitGb}
                aria-label="Memory limit"
                onChange={async (e) => {
                  const gb = Number(e.target.value);
                  await update({ hubMemoryLimitGb: gb });
                  await hub.setSettings({ memoryLimitGb: gb }).catch(() => null);
                }}
              >
                <option value={0}>No limit</option>
                {ramOptions.map((gb) => (
                  <option key={gb} value={gb}>
                    RAM {gb} GB
                  </option>
                ))}
              </select>
            }
          />
        </div>
      </div>

      <div>
        <div className="mb-2 text-xs font-bold uppercase tracking-wide text-gray-400">
          Status
        </div>
        <div className="card">
          <div className="text-sm font-medium">
            {loaded ? loaded.display_name : "No model loaded"}
          </div>
          <div className="mt-3 flex flex-wrap justify-between gap-2 text-xs text-gray-500">
            <span>
              {machine?.gpu ? `${machine.gpu.name} · GPU 1` : "LocalBotz Engine"}
            </span>
            <span>
              <strong className="text-gray-700 dark:text-gray-200">
                {loaded ? `${Math.round(usedGb * 1024)} MB` : "0 MB"}
              </strong>{" "}
              model{vramTotal ? ` · ${vramTotal} GB total` : ""}
            </span>
          </div>
          <div className="mt-1 flex h-2 w-full overflow-hidden rounded bg-gray-100 dark:bg-slate-800">
            <div className="bg-teal-600" style={{ width: `${barPct(weights)}%` }} />
            <div className="bg-violet-400" style={{ width: `${barPct(context)}%` }} />
            <div className="bg-gray-300 dark:bg-slate-600" style={{ width: `${barPct(overhead)}%` }} />
          </div>
          <div className="mt-2 flex flex-wrap gap-4 text-xs text-gray-500">
            <span><span className="mr-1 inline-block h-2 w-2 bg-teal-600" />Weights {loaded ? `${Math.round(weights * 1024)} MB` : "0 MB"}</span>
            <span><span className="mr-1 inline-block h-2 w-2 bg-violet-400" />Context {loaded ? `${Math.round(context * 1024)} MB` : "0 MB"}</span>
            <span><span className="mr-1 inline-block h-2 w-2 bg-gray-300" />Overhead {loaded ? `${Math.round(overhead * 1024)} MB` : "0 MB"}</span>
            <span className="ml-auto">
              {loaded ? "Estimates from LocalBotz Engine." : "Load a model from Models to see memory use."}
            </span>
          </div>
        </div>
      </div>

      <div className="card space-y-1">
        <CardRow
          label="Theme"
          control={
            <Segmented
              label="Theme"
              value={settings.theme}
              onChange={(v) => void update({ theme: v })}
              options={[
                { value: "system", label: "System" },
                { value: "light", label: "Light" },
                { value: "dark", label: "Dark" },
              ]}
            />
          }
        />
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Launch at login"
            hint="Starts in the background with its tray icon, so routines run."
            control={
              <Toggle
                checked={settings.launchAtLogin}
                onChange={setLaunchAtLogin}
                label="Launch at login"
              />
            }
          />
          {launchDetail && <p className="pb-2 text-xs text-gray-500">{launchDetail}</p>}
        </div>
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Check for updates automatically"
            hint="Check-only: looks for a newer version and tells you. Nothing is downloaded or installed without you (Settings > About)."
            control={
              <Toggle
                checked={settings.autoUpdateCheck}
                onChange={(v) => void update({ autoUpdateCheck: v })}
                label="Check for updates automatically"
              />
            }
          />
        </div>
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Hugging Face 🤗"
            hint={
              hf === null
                ? "Checking sign-in on this machine…"
                : hf.signed_in
                  ? `Signed in on this machine (${hf.source}). LocalBotz never stores your token.`
                  : "Not signed in. Needed only for gated model downloads."
            }
            control={
              <a
                className="btn-ghost !py-1 text-sm"
                href="https://huggingface.co/settings/tokens"
                target="_blank"
                rel="noreferrer"
              >
                {hf?.signed_in ? "Manage" : "Sign in"}
              </a>
            }
          />
        </div>
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Unload idle models"
            hint="Frees memory after a model sits unused."
            control={
              <select
                className="input !w-auto"
                value={settings.hubUnloadIdleMinutes}
                aria-label="Unload idle models"
                onChange={async (e) => {
                  const mins = Number(e.target.value);
                  await update({ hubUnloadIdleMinutes: mins });
                  await hub.setSettings({ unloadIdleMinutes: mins }).catch(() => null);
                }}
              >
                <option value={0}>Never</option>
                <option value={5}>5 minutes</option>
                <option value={15}>15 minutes</option>
                <option value={30}>30 minutes</option>
                <option value={60}>1 hour</option>
              </select>
            }
          />
        </div>
      </div>

      <div className="card space-y-1">
        <CardRow
          label="Reply language"
          hint="Agent replies follow this language (saved as a marked instruction line in Settings > Memory). The interface itself stays in English for now."
          control={
            <select
              className="input !w-auto"
              value={settings.language}
              onChange={(e) => void update({ language: e.target.value })}
            >
              {LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.name}
                </option>
              ))}
            </select>
          }
        />
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Default permission mode"
            hint="What agents may do without asking first."
            control={
              <select
                className="input !w-auto"
                value={settings.defaultPermission}
                onChange={(e) =>
                  void update({
                    defaultPermission: e.target.value as "ask" | "edit" | "full",
                  })
                }
              >
                <option value="ask">Ask each time</option>
                <option value="edit">Edit files</option>
                <option value="full">Full access</option>
              </select>
            }
          />
        </div>
        <div className="border-t border-gray-100 dark:border-slate-800">
          <CardRow
            label="Link previews"
            hint="Planned — chats do not show link preview cards yet, so this switch is disabled and changes nothing."
            control={
              <Toggle
                checked={settings.linkPreviews}
                onChange={() => {}}
                label="Link previews (planned, not available yet)"
                disabled
              />
            }
          />
        </div>
      </div>
    </Page>
  );
}
