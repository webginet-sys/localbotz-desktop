import { useCallback, useEffect, useState } from "react";
import { Page, Row, Section, Toggle } from "./common";
import { useSettings } from "../../lib/settings";
import {
  browserAgent,
  browserEngine,
  DEFAULT_BROWSER_PERMISSIONS,
  type BrowserPermissions,
  type EngineInfo,
} from "../../lib/browserAgent";

type EngineId = "builtin" | "lightpanda" | "chrome";
type ApprovalPreset = "ask" | "visit" | "custom";

function presetOf(perms: BrowserPermissions): ApprovalPreset {
  const values = Object.values(perms);
  if (values.every((v) => v === "ask")) return "ask";
  if (
    perms.visit_websites === "allow" &&
    values.filter((v) => v === "allow").length === 1 &&
    !values.includes("deny")
  ) {
    return "visit";
  }
  return "custom";
}

/**
 * Settings > Browser.
 *
 * Wired for real: "Which browser" reads/writes the sidecar engine
 * setting (GET/POST /browser/engine/settings — the same setting the
 * Browser Agent engine picker uses), "Approval" is a preset over the
 * real per-action browser permissions (GET/POST /browser/permissions,
 * detailed in Settings > Browser permissions), and Browsing data
 * shows/clears the real Browser Agent history.
 *
 * Not wired (no backend consumer exists): there is no master
 * enable/disable switch and no home-page setting in the sidecar, so
 * those controls are disabled and labelled instead of pretending.
 * To stop browsing today, set "Visit websites" to Deny in Browser
 * permissions — the sidecar enforces that.
 */
export default function Browser() {
  const { settings, update } = useSettings();
  const [engine, setEngine] = useState<EngineId | null>(null);
  const [engineInfo, setEngineInfo] = useState<EngineInfo | null>(null);
  const [perms, setPerms] = useState<BrowserPermissions | null>(null);
  const [historyCount, setHistoryCount] = useState<number | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    const [info, permissions, history] = await Promise.all([
      browserEngine.info().catch(() => null),
      browserAgent.getPermissions().catch(() => null),
      browserAgent.history().catch(() => null),
    ]);
    if (info) {
      setEngineInfo(info);
      const saved = info.settings.engine;
      setEngine(saved === "lightpanda" || saved === "chrome" ? saved : "builtin");
    }
    if (permissions) setPerms(permissions);
    if (history) setHistoryCount(history.length);
    if (!info && !permissions) {
      setError(
        "Could not read the browser settings from the sidecar. " +
          "Check that LocalBotz is fully started, then reopen this page.",
      );
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function changeEngine(next: EngineId) {
    const before = engine;
    setEngine(next);
    setBusy("engine");
    setError("");
    setNotice("");
    try {
      const saved = await browserEngine.setSettings({ engine: next });
      const applied = saved.settings.engine;
      setEngine(applied === "lightpanda" || applied === "chrome" ? applied : "builtin");
      void update({ browserChoice: next });
      setNotice(
        next === "chrome"
          ? "Saved. Chrome/Edge is used only when it answers on the DevTools port (launched with --remote-debugging-port); otherwise browser tasks say so instead of pretending."
          : next === "lightpanda"
            ? "Saved. Lightpanda is used when it is installed and serving; see the Browser Agent page for its status."
            : "Saved. The built-in fetch engine reads pages over HTTP(S).",
      );
      void load();
    } catch (e) {
      setEngine(before);
      setError(`Your choice was not saved: ${(e as Error).message} Nothing was changed.`);
    } finally {
      setBusy("");
    }
  }

  async function changePreset(preset: "ask" | "visit") {
    if (!perms) return;
    const before = perms;
    const next: BrowserPermissions =
      preset === "ask"
        ? { ...DEFAULT_BROWSER_PERMISSIONS }
        : { ...perms, visit_websites: "allow" };
    setPerms(next);
    setBusy("approval");
    setError("");
    setNotice("");
    try {
      setPerms(
        await browserAgent.setPermissions(next, {
          key: "visit_websites",
          decision: next.visit_websites,
        }),
      );
      void update({ browserApproval: preset === "ask" ? "ask" : "always" });
      setNotice(
        preset === "ask"
          ? "Saved. The Browser Agent asks before every action."
          : "Saved. Visiting websites is allowed; every other action still asks first. Fine-tune each action in Browser permissions.",
      );
    } catch (e) {
      setPerms(before);
      setError(`Your choice was not saved: ${(e as Error).message} Nothing was changed.`);
    } finally {
      setBusy("");
    }
  }

  async function clearHistory() {
    setBusy("history");
    setError("");
    setNotice("");
    try {
      await browserAgent.clearHistory();
      setHistoryCount(0);
      setNotice("Browser Agent history cleared.");
    } catch (e) {
      setError(`History was not cleared: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  const preset = perms ? presetOf(perms) : null;
  const engineHint =
    engine === "chrome" && engineInfo
      ? engineInfo.chrome.cdp_answering
        ? `Chrome/Edge is answering (${engineInfo.chrome.browser}).`
        : `Not answering yet: ${engineInfo.chrome.note}`
      : engine === "lightpanda" && engineInfo
        ? engineInfo.lightpanda.installed
          ? `Lightpanda ${engineInfo.lightpanda.version} installed${engineInfo.lightpanda.serving ? ", serving now" : ", not serving"}.`
          : "Lightpanda is not installed on this computer yet."
        : "The engine the Browser Agent reads pages with.";

  return (
    <Page title="Browser" sub="How the Browser Agent reads websites.">
      {error && <p className="text-sm text-red-700">{error}</p>}
      {notice && <p className="text-sm text-teal-800 dark:text-teal-300">{notice}</p>}
      <Section title="Browser Agent">
        <Row
          label="Let the agent control the browser"
          hint="Not yet active — there is no master on/off switch in this version, so this toggle does nothing. To stop browsing today, set “Visit websites” to Deny in Browser permissions; that is enforced."
          control={
            <Toggle
              checked={settings.browserEnabled}
              onChange={() => {}}
              label="Let the agent control the browser (not yet active)"
              disabled
            />
          }
        />
        <div>
          <button
            className="btn-ghost text-sm"
            onClick={() =>
              window.dispatchEvent(
                new CustomEvent("localbotz-open-view", {
                  detail: { view: "settings", settingsPage: "browser-permissions" },
                }),
              )
            }
          >
            Open Browser permissions
          </button>
        </div>
        <Row
          label="Which browser"
          hint={engine === null ? "Reading the saved engine…" : engineHint}
          control={
            <select
              className="input !w-auto"
              value={engine ?? "builtin"}
              disabled={engine === null || busy === "engine"}
              aria-label="Which browser"
              onChange={(e) => void changeEngine(e.target.value as EngineId)}
            >
              <option value="builtin">Built-in fetch</option>
              <option value="lightpanda">Lightpanda</option>
              <option value="chrome">Chrome / Edge (DevTools)</option>
            </select>
          }
        />
        <div>
          <label className="label" htmlFor="browser-home">
            Home page (not yet active)
          </label>
          <input
            id="browser-home"
            className="input"
            value={settings.browserHomePage}
            placeholder="Not used yet — set the start address on the Browser Agent page"
            disabled
          />
          <p className="mt-1 text-xs text-gray-500">
            No home-page setting is wired up yet, so this field is disabled.
            Each Browser Agent task takes its own start address.
          </p>
        </div>
        <Row
          label="Approval"
          hint="Preset over the real per-action permissions. Sign-in, submit and payment always ask first, whatever you pick here. “Ask before every action” resets every per-action choice to Ask."
          control={
            <select
              className="input !w-auto"
              value={preset ?? "ask"}
              disabled={perms === null || busy === "approval"}
              aria-label="Approval"
              onChange={(e) => {
                const v = e.target.value;
                if (v === "ask" || v === "visit") void changePreset(v);
              }}
            >
              <option value="ask">Ask before every action</option>
              <option value="visit">Allow visiting, ask for the rest</option>
              {preset === "custom" && (
                <option value="custom" disabled>
                  Custom (set per action)
                </option>
              )}
            </select>
          }
        />
      </Section>
      <Section title="Browsing data">
        <Row
          label="Browser Agent history"
          hint={
            historyCount === null
              ? "Reading history…"
              : historyCount === 0
                ? "No Browser Agent tasks stored yet."
                : `${historyCount} stored task${historyCount === 1 ? "" : "s"} (prompt, address, result).`
          }
          control={
            <button
              className="btn-ghost text-sm"
              disabled={!historyCount || busy === "history"}
              onClick={() => void clearHistory()}
            >
              {busy === "history" ? "Clearing…" : "Clear history"}
            </button>
          }
        />
      </Section>
    </Page>
  );
}
