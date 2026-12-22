import { useCallback, useEffect, useState } from "react";
import { Page, Section, Row, Toggle } from "./common";
import {
  MASKING_KINDS,
  gateway,
  type MaskingLogEntry,
  type MaskingMode,
  type MaskingSettings,
  type MaskingTestResult,
} from "../../lib/gateway";

const MODES: { id: MaskingMode; label: string }[] = [
  { id: "mask", label: "Mask" },
  { id: "warn", label: "Warn" },
  { id: "block", label: "Block" },
];

const lines = (v: string[]) => v.join("\n");
const parseLines = (v: string) =>
  v.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);

function fmtTime(ts: string | number): string {
  const d = new Date(typeof ts === "number" && ts < 1e12 ? ts * 1000 : ts);
  return Number.isNaN(d.getTime()) ? String(ts) : d.toLocaleString();
}

/** Settings → Privacy masking. Secrets found in a request are
 * replaced with placeholders before it leaves this PC, and restored
 * in the reply. The log keeps kind/length/first characters only —
 * never the full value. */
export default function PrivacyMasking({ readOnly }: { readOnly: boolean }) {
  const [settings, setSettings] = useState<MaskingSettings | null>(null);
  const [log, setLog] = useState<MaskingLogEntry[]>([]);
  const [customWords, setCustomWords] = useState("");
  const [neverMask, setNeverMask] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [testText, setTestText] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<MaskingTestResult | null>(null);
  const [testError, setTestError] = useState("");

  const apply = useCallback((s: MaskingSettings, entries: MaskingLogEntry[]) => {
    setSettings(s);
    setLog(entries);
    setCustomWords(lines(s.customWords));
    setNeverMask(lines(s.neverMask));
    setDirty(false);
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const state = await gateway.masking();
      apply(state.settings, state.log);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [apply]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const patch = (p: Partial<MaskingSettings>) => {
    setSettings((s) => (s ? { ...s, ...p } : s));
    setDirty(true);
    setNotice("");
  };

  const save = async () => {
    if (!settings) return;
    setSaving(true);
    setNotice("");
    try {
      const state = await gateway.saveMasking({
        ...settings,
        customWords: parseLines(customWords),
        neverMask: parseLines(neverMask),
        customPatterns: settings.customPatterns.filter(
          (p) => p.name.trim() || p.pattern.trim(),
        ),
      });
      apply(state.settings, state.log);
      setNotice("Privacy masking settings saved.");
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const runTest = async () => {
    setTesting(true);
    setTestError("");
    setTestResult(null);
    try {
      setTestResult(await gateway.testMasking(testText));
    } catch (e) {
      setTestError((e as Error).message);
    } finally {
      setTesting(false);
    }
  };

  const selectClass =
    "rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

  return (
    <Page
      title="Privacy masking"
      sub="Hide secrets before a request leaves this PC. Found values are replaced with placeholders and put back in the reply, so the provider never sees the real value."
    >
      {error && (
        <div className="rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          <p>Could not load privacy masking: {error}</p>
          <button className="btn-ghost mt-3" onClick={() => void refresh()}>
            Try again
          </button>
        </div>
      )}
      {notice && (
        <p className="rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}
      {loading && !settings && !error && (
        <p className="text-sm text-gray-500">Loading privacy masking…</p>
      )}

      {settings && (
        <>
          <Section title="Masking">
            <Row
              label="Turn on privacy masking"
              hint="Applies to requests sent through Creator Hub to official provider APIs. Local models never leave this PC."
              control={
                <Toggle
                  checked={settings.enabled}
                  disabled={readOnly}
                  label="Turn on privacy masking"
                  onChange={(v) => patch({ enabled: v })}
                />
              }
            />
            <p className="text-xs text-gray-500">
              Fail-closed: if masking cannot run, the request is blocked
              rather than sent unmasked.
            </p>
            {MASKING_KINDS.map((kind) => (
              <Row
                key={kind.id}
                label={kind.label}
                hint={kind.hint}
                control={
                  <select
                    className={selectClass}
                    aria-label={`${kind.label} action`}
                    disabled={readOnly || !settings.enabled}
                    value={settings.modes[kind.id]}
                    onChange={(e) =>
                      patch({
                        modes: {
                          ...settings.modes,
                          [kind.id]: e.target.value as MaskingMode,
                        },
                      })
                    }
                  >
                    {MODES.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.label}
                      </option>
                    ))}
                  </select>
                }
              />
            ))}
            <p className="text-xs text-gray-500">
              <strong>Mask</strong> replaces the value with a placeholder.{" "}
              <strong>Warn</strong> lets it through and records it in the log
              below. <strong>Block</strong> stops the request.
            </p>
          </Section>

          <Section title="Your own words and patterns">
            <div>
              <label className="label" htmlFor="mask-custom-words">
                Custom words (one per line)
              </label>
              <textarea
                id="mask-custom-words"
                className="input min-h-24"
                disabled={readOnly}
                placeholder={"Project codename\nClient name"}
                value={customWords}
                onChange={(e) => {
                  setCustomWords(e.target.value);
                  setDirty(true);
                }}
              />
            </div>
            <div>
              <span className="label">Custom patterns (regular expressions)</span>
              <div className="space-y-2">
                {settings.customPatterns.map((p, i) => (
                  <div key={i} className="flex flex-wrap gap-2">
                    <input
                      className="input !w-40"
                      aria-label="Pattern name"
                      placeholder="Name, e.g. Order no."
                      disabled={readOnly}
                      value={p.name}
                      onChange={(e) =>
                        patch({
                          customPatterns: settings.customPatterns.map((x, j) =>
                            j === i ? { ...x, name: e.target.value } : x,
                          ),
                        })
                      }
                    />
                    <input
                      className="input min-w-52 flex-1 font-mono text-sm"
                      aria-label="Pattern regular expression"
                      placeholder="ORD-[0-9]{6}"
                      disabled={readOnly}
                      value={p.pattern}
                      onChange={(e) =>
                        patch({
                          customPatterns: settings.customPatterns.map((x, j) =>
                            j === i ? { ...x, pattern: e.target.value } : x,
                          ),
                        })
                      }
                    />
                    <button
                      className="btn-ghost !py-1 text-sm"
                      disabled={readOnly}
                      onClick={() =>
                        patch({
                          customPatterns: settings.customPatterns.filter(
                            (_, j) => j !== i,
                          ),
                        })
                      }
                    >
                      Remove
                    </button>
                  </div>
                ))}
              </div>
              <button
                className="btn-ghost mt-2 !py-1 text-sm"
                disabled={readOnly}
                onClick={() =>
                  patch({
                    customPatterns: [
                      ...settings.customPatterns,
                      { name: "", pattern: "" },
                    ],
                  })
                }
              >
                Add pattern
              </button>
            </div>
            <div>
              <label className="label" htmlFor="mask-never">
                Never mask (one per line)
              </label>
              <textarea
                id="mask-never"
                className="input min-h-20"
                disabled={readOnly}
                placeholder="Values that are safe to send as-is"
                value={neverMask}
                onChange={(e) => {
                  setNeverMask(e.target.value);
                  setDirty(true);
                }}
              />
              <p className="mt-1 text-xs text-gray-500">
                Exact values listed here are left alone, even if they match a
                rule above.
              </p>
            </div>
            <div className="flex items-center gap-3">
              <button
                className="btn-primary"
                disabled={readOnly || saving || !dirty}
                onClick={() => void save()}
              >
                {saving ? "Saving…" : "Save settings"}
              </button>
              {dirty && <span className="text-xs text-gray-500">Unsaved changes</span>}
              {readOnly && (
                <span className="text-xs text-gray-500">
                  Read-only mode: settings cannot be changed.
                </span>
              )}
            </div>
          </Section>

          <Section title="Try it">
            <p className="text-sm text-gray-500">
              Paste sample text to see what would be sent. This uses your{" "}
              <strong>saved</strong> settings — save first if you changed
              anything above. Nothing is sent to a provider.
            </p>
            <textarea
              className="input min-h-24"
              aria-label="Text to test"
              placeholder="Paste text with a sample key, email or card number…"
              value={testText}
              onChange={(e) => setTestText(e.target.value)}
            />
            <button
              className="btn-primary"
              disabled={testing || !testText.trim()}
              onClick={() => void runTest()}
            >
              {testing ? "Checking…" : "Test masking"}
            </button>
            {testError && (
              <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
                {testError}
              </p>
            )}
            {testResult && (
              <div className="space-y-3">
                <div>
                  <span className="label">What the provider would see</span>
                  <pre className="overflow-x-auto rounded-md bg-gray-50 px-3 py-2 text-sm whitespace-pre-wrap dark:bg-slate-800">
                    {testResult.masked || "(empty)"}
                  </pre>
                </div>
                {testResult.found.length === 0 ? (
                  <p className="text-sm text-gray-500">
                    Nothing found in this text with the saved settings.
                  </p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead>
                        <tr className="text-xs text-gray-500">
                          <th className="py-1 pr-3 font-medium">Kind</th>
                          <th className="py-1 pr-3 font-medium">Placeholder</th>
                          <th className="py-1 pr-3 font-medium">Length</th>
                          <th className="py-1 font-medium">Starts with</th>
                        </tr>
                      </thead>
                      <tbody>
                        {testResult.found.map((f, i) => (
                          <tr key={i} className="border-t border-gray-100 dark:border-slate-800">
                            <td className="py-1.5 pr-3">{f.kind}</td>
                            <td className="py-1.5 pr-3">
                              <code className="text-xs">{f.placeholder}</code>
                            </td>
                            <td className="py-1.5 pr-3">{f.length}</td>
                            <td className="py-1.5">
                              <code className="text-xs">{f.firstChars}…</code>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <div>
                  <span className="label">Restored in the reply</span>
                  <pre className="overflow-x-auto rounded-md bg-gray-50 px-3 py-2 text-sm whitespace-pre-wrap dark:bg-slate-800">
                    {testResult.restored || "(empty)"}
                  </pre>
                </div>
              </div>
            )}
          </Section>

          <Section title="Masking log">
            <p className="text-xs text-gray-500">
              Only the kind, length and first characters are recorded — the
              full value is never stored in this log.
            </p>
            {log.length === 0 ? (
              <p className="text-sm text-gray-500">Nothing masked yet.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="text-xs text-gray-500">
                      <th className="py-1 pr-3 font-medium">Time</th>
                      <th className="py-1 pr-3 font-medium">Kind</th>
                      <th className="py-1 pr-3 font-medium">Length</th>
                      <th className="py-1 pr-3 font-medium">Starts with</th>
                      <th className="py-1 pr-3 font-medium">Action</th>
                      <th className="py-1 font-medium">Alias / key</th>
                    </tr>
                  </thead>
                  <tbody>
                    {log.map((entry, i) => (
                      <tr key={i} className="border-t border-gray-100 dark:border-slate-800">
                        <td className="py-1.5 pr-3 whitespace-nowrap">{fmtTime(entry.ts)}</td>
                        <td className="py-1.5 pr-3">{entry.kind}</td>
                        <td className="py-1.5 pr-3">{entry.length}</td>
                        <td className="py-1.5 pr-3">
                          <code className="text-xs">{entry.firstChars}…</code>
                        </td>
                        <td className="py-1.5 pr-3">{entry.action}</td>
                        <td className="py-1.5 text-xs text-gray-500">
                          {[entry.alias, entry.hubKeyName].filter(Boolean).join(" · ") || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <button className="btn-ghost !py-1 text-sm" onClick={() => void refresh()}>
              Refresh log
            </button>
          </Section>
        </>
      )}
    </Page>
  );
}
