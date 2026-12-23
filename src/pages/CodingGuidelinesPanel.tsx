import { useCallback, useEffect, useState } from "react";
import {
  coding, type InstructionsPreview,
} from "../lib/coding";

const TARGETS = [
  { id: "agents", label: "AGENTS.md" },
  { id: "claude", label: "CLAUDE.md" },
  { id: "cursor", label: ".cursor/rules" },
];

export default function CodingGuidelinesPanel(
  { projectPath, readOnly }:
  { projectPath?: string; readOnly?: boolean }) {
  const [enabled, setEnabled] = useState(true);
  const [targets, setTargets] = useState<string[]>(
    ["agents", "claude", "cursor"]);
  const [preview, setPreview] =
    useState<InstructionsPreview | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const r = await coding.guidelines();
      setEnabled(r.coding_guidelines);
    } catch {
      /* older sidecar: default on */
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };

  return (
    <div className="card mt-4">
      <h2 className="section-title">Coding guidelines</h2>
      <p className="text-sm opacity-80">
        Think before coding · simplicity first · surgical changes
        · goal-driven execution. On by default for the Coding
        Agent and Engineering AI Employees; the diff checker warns
        on unrelated files, large diffs and unrequested dead-code
        removal.
      </p>
      <label className="mt-3 flex items-center gap-2">
        <input type="checkbox" checked={enabled}
          disabled={busy || readOnly}
          onChange={(e) => act(async () => {
            const r = await coding.setGuidelines(
              e.target.checked);
            setEnabled(r.coding_guidelines);
            return r.coding_guidelines
              ? "Coding guidelines ON for the Coding Agent."
              : "Coding guidelines OFF.";
          })} />
        Inject guidelines into Coding Agent prompts
      </label>

      <h3 className="mt-5 font-semibold">
        Project instructions generator</h3>
      <p className="text-sm opacity-80">
        Create or append AGENTS.md / CLAUDE.md / .cursor/rules in
        the opened project, with language and test command
        detected from the repo. Existing content is preserved —
        only the marked LocalBotz section is added or refreshed.
        Nothing writes without preview + your approval.
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-3">
        {TARGETS.map((t) => (
          <label key={t.id} className="flex items-center gap-1">
            <input type="checkbox"
              checked={targets.includes(t.id)}
              onChange={(e) => setTargets(e.target.checked
                ? [...targets, t.id]
                : targets.filter((x) => x !== t.id))} />
            {t.label}
          </label>
        ))}
        <button className="btn-ghost"
          disabled={busy || !projectPath || targets.length === 0}
          onClick={() => act(async () => {
            const r = await coding.previewInstructions(
              projectPath ?? "", targets);
            setPreview(r);
            return `Detected ${r.detected.languages.join(", ")
              || "unknown language"}` +
              (r.detected.test_command
                ? ` · test: ${r.detected.test_command}` : "") +
              ". Review the diff, then approve.";
          })}>
          Preview diff{projectPath ? "" : " (open a project first)"}
        </button>
      </div>
      {preview && (
        <div className="mt-3 grid gap-3">
          {preview.files.map((file) => (
            <div key={file.path}>
              <b>{file.path}</b>{" "}
              <span className="opacity-70">({file.action})</span>
              <pre className="mt-1 max-h-64 overflow-auto whitespace-pre-wrap text-xs">{file.diff || "(no changes)"}</pre>
            </div>
          ))}
          <div className="flex gap-2">
            <button className="btn-primary"
              disabled={busy || readOnly || !projectPath}
              onClick={() => act(async () => {
                const hashes: Record<string, string> = {};
                for (const file of preview.files) {
                  hashes[file.path] = file.current_hash;
                }
                const r = await coding.applyInstructions(
                  projectPath ?? "", targets, hashes);
                setPreview(null);
                return "Written: " + r.written.map(
                  (w) => `${w.path} (${w.action})`).join(", ")
                  + ".";
              })}>Approve &amp; write</button>
            <button className="btn-ghost"
              onClick={() => setPreview(null)}>Cancel</button>
          </div>
        </div>
      )}
      {notice && <p className="mt-3 text-sm">{notice}</p>}
      {error && (
        <p className="mt-3 text-sm text-red-700 dark:text-red-300">
          {error}</p>
      )}
    </div>
  );
}
