import { useState } from "react";
import { Page, Row, Section } from "./common";
import { sidecar } from "../../lib/sidecar";
import { useSettings } from "../../lib/settings";
import { APP_VERSION } from "../../lib/publicKey";
// Inlined at build time from the generated file at the repo root; the
// same file also ships inside the installed bundle (see
// scripts/generate-licenses.py and docs/packaging.md).
import licensesText from "../../../THIRD_PARTY_LICENSES?raw";

export default function About() {
  const { settings } = useSettings();
  const [updateNote, setUpdateNote] = useState("");
  const [updateUrl, setUpdateUrl] = useState("");
  const [checking, setChecking] = useState(false);

  const checkForUpdates = async () => {
    setChecking(true);
    setUpdateNote("");
    setUpdateUrl("");
    try {
      const data = await sidecar.updatesLatest();
      // The sidecar verifies the manifest signature first: an
      // unverified result is never shown as "latest".
      if (!data.verified) {
        setUpdateNote(
          `Update check failed: ${data.note || data.error || "the update list could not be verified."}`,
        );
        return;
      }
      const latest = data.version ?? "unknown";
      if (data.update_available) {
        setUpdateNote(
          `Version ${latest} is available (you have ${APP_VERSION}).`,
        );
        if (data.download_url) setUpdateUrl(data.download_url);
      } else {
        setUpdateNote(`You are on the latest version (${APP_VERSION}).`);
      }
    } catch (e) {
      setUpdateNote(`Could not reach the update server: ${(e as Error).message}`);
    } finally {
      setChecking(false);
    }
  };

  return (
    <Page title="About" sub="Version, updates, logs and licences.">
      <Section title="LocalBotz">
        <Row label="Version" control={<span className="text-sm font-medium">{APP_VERSION}</span>} />
        <Row
          label="License server"
          control={<span className="text-sm">{settings.vpsBaseUrl}</span>}
        />
        <div className="flex items-center gap-2">
          <button className="btn-ghost" onClick={checkForUpdates} disabled={checking}>
            {checking ? "Checking…" : "Check for updates"}
          </button>
          {updateNote && <span className="text-sm text-gray-500">{updateNote}</span>}
          {updateUrl && (
            <button
              className="btn-ghost"
              onClick={() => window.open(updateUrl, "_blank", "noopener")}
            >
              Download
            </button>
          )}
        </div>
      </Section>
      <Section title="Logs">
        <p className="text-sm text-gray-500">
          The sidecar writes its log to standard error (run it in a terminal
          to see it). Every tool call is written to the session log — tool
          calls arrive in milestone 4.
        </p>
      </Section>
      <Section title="Open-source licences">
        <p className="text-sm text-gray-600 dark:text-gray-300">
          LocalBotz is built on open source: React, Tauri, Tailwind CSS,
          Python, SQLite and Ollama. The full licence list ships with the
          installer and is shown below — generated from the real
          dependency lists by <code>scripts/generate-licenses.py</code>.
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
