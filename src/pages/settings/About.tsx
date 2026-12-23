import { useCallback, useEffect, useRef, useState } from "react";
import { Page, Row, Section, Toggle } from "./common";
import { sidecar } from "../../lib/sidecar";
import { hub } from "../../lib/hub";
import { useSettings } from "../../lib/settings";
import { APP_VERSION } from "../../lib/publicKey";
// Inlined at build time from the generated file at the repo root; the
// same file also ships inside the installed bundle (see
// scripts/generate-licenses.py and docs/packaging.md).
import licensesText from "../../../THIRD_PARTY_LICENSES?raw";

type UpdateState =
  | { kind: "idle" }
  | { kind: "checking" }
  | { kind: "up_to_date"; latest: string | null }
  | { kind: "update_available"; latest: string; url: string | null; prerelease: boolean }
  | { kind: "no_releases" }
  | { kind: "error"; message: string };

export default function About() {
  const { settings, update } = useSettings();
  const [state, setState] = useState<UpdateState>({ kind: "idle" });
  const [hubVersion, setHubVersion] = useState<string>("—");
  const [engineInfo, setEngineInfo] = useState<string>("—");
  const [dataDir, setDataDir] = useState<string>("");
  const [folderNote, setFolderNote] = useState("");
  const autoChecked = useRef(false);

  const checkForUpdates = useCallback(async () => {
    setState({ kind: "checking" });
    try {
      const data = await sidecar.githubUpdates(settings.releaseChannel);
      if (data.state === "update_available" && data.latest_version) {
        setState({
          kind: "update_available",
          latest: data.latest_version,
          url: data.download_url || data.release_url,
          prerelease: data.prerelease,
        });
      } else if (data.state === "up_to_date") {
        setState({ kind: "up_to_date", latest: data.latest_version });
      } else if (data.state === "no_releases") {
        setState({ kind: "no_releases" });
      } else {
        setState({
          kind: "error",
          message:
            data.note ||
            data.error ||
            "Couldn't check for updates. You may be offline.",
        });
      }
    } catch (e) {
      setState({
        kind: "error",
        message: `Couldn't check for updates: ${(e as Error).message}`,
      });
    }
  }, [settings.releaseChannel]);

  useEffect(() => {
    hub
      .health()
      .then((h) => setHubVersion(h.version))
      .catch(() => setHubVersion("not running"));
    sidecar
      .aboutInfo()
      .then((info) => {
        setDataDir(info.data_dir);
        setEngineInfo(
          info.engine_loaded
            ? `${info.engine_backend} · ${info.engine_loaded} loaded`
            : `${info.engine_backend} · no model loaded`,
        );
      })
      .catch(() => setEngineInfo("sidecar not reachable"));
  }, []);

  // Checks automatically on open when the toggle is on (once).
  useEffect(() => {
    if (settings.autoUpdateCheck && !autoChecked.current) {
      autoChecked.current = true;
      void checkForUpdates();
    }
  }, [settings.autoUpdateCheck, checkForUpdates]);

  const openFolder = async () => {
    setFolderNote("");
    try {
      await sidecar.openDataDir();
    } catch (e) {
      setFolderNote(`Could not open the folder: ${(e as Error).message}`);
    }
  };

  const link = (label: string, url: string) => (
    <button
      className="text-sm text-teal-700 underline dark:text-teal-400"
      onClick={() => window.open(url, "_blank", "noopener")}
    >
      {label}
    </button>
  );

  return (
    <Page title="About">
      <div className="card">
        <div className="text-base font-bold">LocalBotz {APP_VERSION}</div>
        <p className="text-sm text-gray-500">Update checks only — nothing is downloaded or installed without you.</p>
        {state.kind === "error" && (
          <div className="mt-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 dark:border-red-900 dark:bg-red-950">
            <div className="text-sm font-medium text-red-800 dark:text-red-200">
              ⚠ Couldn&apos;t check for updates
            </div>
            <p className="text-sm text-red-700 dark:text-red-300">{state.message}</p>
            <button className="mt-1 text-sm font-medium text-red-700 underline dark:text-red-300"
              onClick={() => void checkForUpdates()}>
              Check for updates
            </button>
          </div>
        )}
        <div className="mt-3 border-t border-gray-100 pt-3 dark:border-slate-800">
          <Row
            label="Release"
            hint={dataDir ? `Saved in ${dataDir}` : "Release channel for update checks."}
            control={
              <select
                className="input !w-auto"
                value={settings.releaseChannel}
                onChange={(e) =>
                  update({ releaseChannel: e.target.value as "latest" | "beta" })
                }
                aria-label="Release channel"
              >
                <option value="latest">Latest</option>
                <option value="beta">Beta</option>
              </select>
            }
          />
        </div>
      </div>
      <Section title="Versions">
        <Row label="App version" control={<span className="text-sm font-medium">{APP_VERSION}</span>} />
        <Row label="Creator Hub" control={<span className="text-sm">{hubVersion}</span>} />
        <Row label="LocalBotz Engine" control={<span className="text-sm">{engineInfo}</span>} />
        <Row
          label="License server"
          control={<span className="text-sm">{settings.vpsBaseUrl}</span>}
        />
      </Section>

      <Section title="Updates">
        <Row
          label="Check for updates automatically"
          hint="Checks GitHub Releases when this page opens. Nothing is downloaded or installed without you."
          control={
            <Toggle
              label="Check for updates automatically"
              checked={settings.autoUpdateCheck}
              onChange={(v) => update({ autoUpdateCheck: v })}
            />
          }
        />
        <div className="flex flex-wrap items-center gap-2">
          <button
            className="btn-ghost"
            onClick={() => void checkForUpdates()}
            disabled={state.kind === "checking"}
          >
            {state.kind === "checking" ? "Checking…" : "Check for updates"}
          </button>
          {state.kind === "up_to_date" && (
            <span className="text-sm text-gray-500">
              ✓ You are on the latest version ({APP_VERSION}).
            </span>
          )}
          {state.kind === "update_available" && (
            <>
              <span className="text-sm font-medium">
                Version {state.latest}
                {state.prerelease ? " (beta)" : ""} is available — you have{" "}
                {APP_VERSION}.
              </span>
              {state.url && (
                <button
                  className="btn-primary"
                  onClick={() => window.open(state.url!, "_blank", "noopener")}
                >
                  Download
                </button>
              )}
            </>
          )}
          {state.kind === "no_releases" && (
            <span className="text-sm text-gray-500">
              No releases published yet on the{" "}
              {settings.releaseChannel === "beta" ? "Beta" : "Latest"} channel.
            </span>
          )}
        </div>
      </Section>

      <Section title="Data & config">
        <Row
          label="Data folder"
          hint="Settings, chats, models and hub data live here. Back this folder up to keep everything."
          control={
            <button className="btn-ghost" onClick={() => void openFolder()} disabled={!dataDir}>
              Open folder
            </button>
          }
        />
        <code className="block break-all rounded bg-gray-50 px-3 py-2 text-xs dark:bg-slate-800">
          {dataDir || "—"}
        </code>
        {folderNote && <p className="text-sm text-red-700 dark:text-red-300">{folderNote}</p>}
      </Section>

      <Section title="Links">
        <div className="flex flex-wrap gap-4">
          {link("localbotz.io", "https://localbotz.io")}
          {link("GitHub — localbotz-desktop", "https://github.com/webginet-sys/localbotz-desktop")}
          {link("GitHub — localbotz", "https://github.com/webginet-sys/localbotz")}
          {link("Releases", "https://github.com/webginet-sys/localbotz-desktop/releases")}
        </div>
      </Section>

      <Section title="Logs">
        <p className="text-sm text-gray-500">
          The sidecar writes its log to standard error (run it in a terminal
          to see it). Every tool call is written to the session log.
        </p>
      </Section>

      <Section title="Open-source licences">
        <p className="text-sm text-gray-600 dark:text-gray-300">
          LocalBotz is built on open source: React, Tauri, Tailwind CSS,
          Python, SQLite and Ollama. LocalBotz Engine runs open models
          (Gemma, Qwen, Llama, Nemotron — each under its own licence, shown
          in the model catalog) via llama.cpp (MIT). The full licence list
          ships with the installer and is shown below — generated from the
          real dependency lists by <code>scripts/generate-licenses.py</code>.
        </p>
        <details className="mt-2">
          <summary className="cursor-pointer text-sm font-medium text-teal-700 dark:text-teal-400">
            Show all third-party licences
          </summary>
          <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap rounded border border-gray-200 bg-gray-50 p-3 text-xs text-gray-700 dark:border-gray-700 dark:bg-gray-900 dark:text-gray-300">
            {licensesText}
          </pre>
        </details>
        <p className="mt-2 text-sm text-gray-500">
          © 2026 WEBGINET ENTERPRISE PRIVATE LIMITED. LocalBotz is a product
          of WEBGINET ENTERPRISE PRIVATE LIMITED.
        </p>
      </Section>
    </Page>
  );
}
