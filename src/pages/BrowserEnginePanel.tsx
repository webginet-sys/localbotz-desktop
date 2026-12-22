import { useCallback, useEffect, useState } from "react";
import { browserEngine, type EngineInfo } from "../lib/browserAgent";

const ENGINES = [
  { id: "builtin", label: "Built-in fetch",
    note: "Fetch + extract, no JavaScript. Always available." },
  { id: "lightpanda", label: "Lightpanda CDP/MCP",
    note: "Fast headless engine with JavaScript. Optional, " +
      "user-installed (AGPL) — LocalBotz runs it as a separate " +
      "process, telemetry off, robots.txt obeyed by default." },
  { id: "chrome", label: "Chrome / Edge CDP",
    note: "Your browser, already running with " +
      "--remote-debugging-port=9222. LocalBotz never launches " +
      "it or reads its profile." },
];

export default function BrowserEnginePanel(
  { readOnly }: { readOnly?: boolean }) {
  const [info, setInfo] = useState<EngineInfo | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [url, setUrl] = useState("https://example.com");
  const [dump, setDump] = useState("markdown");
  const [output, setOutput] = useState("");
  const [selector, setSelector] = useState("h1");
  const [recordName, setRecordName] = useState("");
  const [scripts, setScripts] = useState<{ name: string;
    engine: string; steps: number }[]>([]);
  const [bench, setBench] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [engineInfo, scriptList] = await Promise.all([
        browserEngine.info(), browserEngine.scripts()]);
      setInfo(engineInfo);
      setScripts(scriptList.scripts);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally { setBusy(false); }
  };

  if (!info) return null;
  const engine = info.settings.engine;
  const lp = info.lightpanda;

  return (
    <div className="card mt-6">
      <h2 className="section-title">Browser engine</h2>
      <div className="grid gap-2 md:grid-cols-3">
        {ENGINES.map((e) => (
          <button key={e.id} disabled={busy || readOnly}
            className={engine === e.id
              ? "btn-primary text-left" : "btn-ghost text-left"}
            onClick={() => act(async () => {
              await browserEngine.setSettings({ engine: e.id });
              return `Engine: ${e.label}.`;
            })}>
            <b>{e.label}</b>
            <div className="text-sm opacity-80">{e.note}</div>
            {e.id === "lightpanda" && (
              <div className="text-sm">
                {lp.installed
                  ? `Installed${lp.version
                    ? ` v${lp.version}` : ""} · ${lp.path}`
                  : "Not installed yet"}
                {lp.serving ? " · CDP serving" : ""}
              </div>
            )}
            {e.id === "chrome" && (
              <div className="text-sm">
                {info.chrome.cdp_answering
                  ? `CDP answering · ${info.chrome.browser}`
                  : "CDP not answering on 127.0.0.1:9222"}
              </div>
            )}
          </button>
        ))}
      </div>

      <label className="mt-3 flex items-center gap-2">
        <input type="checkbox"
          checked={info.settings.obey_robots}
          disabled={busy || readOnly}
          onChange={(e) => act(async () => {
            await browserEngine.setSettings(
              { obey_robots: e.target.checked });
            return e.target.checked
              ? "Obey robots.txt: ON (recommended)."
              : "Obey robots.txt: OFF — only for sites you own " +
                "or have permission for.";
          })} />
        Obey robots.txt (default on)
      </label>

      {!lp.installed && (
        <div className="mt-3">
          <p><b>Install Lightpanda (optional):</b>{" "}
            {lp.guidance.license}</p>
          <ol className="list-decimal pl-5">
            {lp.guidance.steps.map((step) => (
              <li key={step}>{step}</li>))}
          </ol>
          <p className="opacity-80">{lp.guidance.windows_note}</p>
          <div className="mt-2 flex gap-2">
            <a className="btn-primary"
              href={lp.guidance.releases_url}
              target="_blank" rel="noreferrer">
              Download from official releases</a>
            <a className="btn-ghost" href={lp.guidance.docs_url}
              target="_blank" rel="noreferrer">Docs</a>
          </div>
        </div>
      )}

      {lp.installed && (
        <div className="mt-3 flex flex-wrap gap-2">
          <button className="btn-ghost" disabled={busy || readOnly}
            onClick={() => act(async () => {
              const r = await browserEngine.serveStart();
              return `Lightpanda CDP serving at ${r.cdp_url}. ` +
                `${r.note}`;
            })}>Start CDP server (127.0.0.1)</button>
          <button className="btn-ghost" disabled={busy || readOnly}
            onClick={() => act(async () => {
              await browserEngine.serveStop();
              return "Lightpanda CDP server stopped.";
            })}>Stop CDP server</button>
        </div>
      )}

      <h3 className="mt-5 font-semibold">Fetch dump / agent task</h3>
      <div className="mt-2 grid gap-2">
        <div className="flex flex-wrap gap-2">
          <input className="input" value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://…" />
          <select className="input" style={{ width: "auto" }}
            value={dump}
            onChange={(e) => setDump(e.target.value)}>
            {["markdown", "html", "structured_data", "png",
              "pdf"].map((d) => <option key={d}>{d}</option>)}
          </select>
          <button className="btn-primary"
            disabled={busy || readOnly}
            onClick={() => act(async () => {
              const r = await browserEngine.fetchDump(url, dump);
              setOutput(r.data
                ? JSON.stringify(r.data, null, 2)
                : r.text || `${r.kind} · ${r.size} bytes` +
                  (r.base64 ? " (base64 in response)" : ""));
              return `Dumped ${dump} (${r.size} bytes` +
                `${r.seconds ? `, ${r.seconds}s` : ""}).`;
            })}>Fetch dump (Lightpanda)</button>
        </div>
        <div className="flex flex-wrap gap-2">
          <input className="input" value={selector}
            onChange={(e) => setSelector(e.target.value)}
            placeholder="CSS selector to extract" />
          <input className="input" value={recordName}
            onChange={(e) => setRecordName(e.target.value)}
            placeholder="Record as script (optional name)" />
          <button className="btn-ghost"
            disabled={busy || readOnly || engine === "builtin"}
            onClick={() => act(async () => {
              const r = await browserEngine.task(
                [{ tool: "goto", url }, { tool: "tree" },
                 { tool: "extract", selector }],
                engine, recordName);
              setOutput(r.results.map(
                (s) => `## ${s.tool}\n${s.text}`).join("\n\n"));
              return `Session ${r.session_id} on ${r.engine}` +
                (recordName
                  ? ` — recorded as “${recordName}”.` : ".");
            })}>
            Run goto → tree → extract ({engine})</button>
        </div>
        {engine === "builtin" && (
          <p className="opacity-70">
            Built-in fetch cannot click/fill — pick Lightpanda or
            Chrome/Edge CDP for agent steps.</p>
        )}
        {output && (
          <pre className="max-h-80 overflow-auto whitespace-pre-wrap">
            {output}</pre>
        )}
      </div>

      <h3 className="mt-5 font-semibold">
        Recorded scripts (deterministic replay)</h3>
      <div className="mt-2 flex flex-wrap gap-2">
        {scripts.map((s) => (
          <button key={s.name} className="btn-ghost"
            disabled={busy || readOnly}
            onClick={() => act(async () => {
              const r = await browserEngine.replay(s.name);
              setOutput(r.results.map(
                (step) => `## ${step.tool}\n${step.text}`)
                .join("\n\n"));
              return `Replayed ${r.replayed}.`;
            })}>▶ {s.name} ({s.engine}, {s.steps} steps)</button>
        ))}
        {scripts.length === 0 && (
          <p className="opacity-70">No scripts yet — run an agent
            task with a record name.</p>
        )}
      </div>

      <h3 className="mt-5 font-semibold">Benchmark</h3>
      <div className="mt-2 flex gap-2">
        <button className="btn-ghost" disabled={busy}
          onClick={() => act(async () => {
            const r = await browserEngine.benchmark([url]);
            setBench(JSON.stringify(r, null, 2));
            return r.measured
              ? "Measured on this machine."
              : "Vendor claim shown — not measured here.";
          })}>Run benchmark</button>
      </div>
      {bench && (
        <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap">
          {bench}</pre>
      )}

      {notice && <p className="mt-3">{notice}</p>}
      {error && <p className="mt-3 text-red-700 dark:text-red-300">
        {error}</p>}
    </div>
  );
}
