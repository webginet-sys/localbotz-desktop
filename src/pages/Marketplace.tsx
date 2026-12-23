import { useCallback, useEffect, useState } from "react";
import {
  marketplace, type CatalogEntry, type CreatorProfile,
  type InstalledEntry, type MarketplaceKind, type PublishResult,
} from "../lib/marketplace";
import ImportSkillDialog from "../components/ImportSkillDialog";

/** Marketplace — Agents / MCP Servers / Skills from the
 * localbotz-skills registry plus labelled built-in samples.
 * Installs are manifest-, checksum- and safety-scan-validated in
 * the sidecar; scripts are stored, never auto-run. Publish exports
 * a package + submit guide; nothing is pushed for you.
 * Original Webginet Team implementation. */

const TABS: { id: MarketplaceKind; label: string }[] = [
  { id: "agent", label: "Agents" },
  { id: "mcp", label: "MCP Servers" },
  { id: "skill", label: "Skills" },
];

export default function Marketplace(
  { readOnly }: { readOnly: boolean }) {
  const [kind, setKind] = useState<MarketplaceKind>("agent");
  const [entries, setEntries] = useState<CatalogEntry[]>([]);
  const [installed, setInstalled] = useState<InstalledEntry[]>([]);
  const [creator, setCreator] = useState<CreatorProfile | null>(null);
  const [note, setNote] = useState("");
  const [registryError, setRegistryError] = useState("");
  const [query, setQuery] = useState("");
  const [stability, setStability] = useState("");
  const [sort, setSort] = useState("rating");
  const [source, setSource] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [publishText, setPublishText] = useState(JSON.stringify({
    kind: "agent", name: "my-agent", version: "1.0.0",
    description: "What my agent does.",
    author: "Webginet Team", role: "Helper", model: "hub-fast",
    prompt: "You are a helpful specialist. Never invent facts.",
    tags: ["helper"], stability: "beta",
  }, null, 2));
  const [published, setPublished] = useState<PublishResult | null>(null);
  const [importOpen, setImportOpen] = useState(false);

  const refresh = useCallback(async () => {
    const catalog = await marketplace.catalog(
      { kind, q: query, stability, sort, source });
    setEntries(catalog.entries);
    setNote(catalog.note);
    setRegistryError(catalog.registry_error);
    const mine = await marketplace.installed();
    setInstalled(mine.installed);
    setCreator(mine.creator);
  }, [kind, query, stability, sort, source]);

  useEffect(() => {
    void refresh().catch((e) => setError((e as Error).message));
  }, [refresh]);

  const act = async (label: string, fn: () => Promise<unknown>,
                     done = "") => {
    setBusy(label); setError("");
    try {
      await fn();
      if (done) setNotice(done);
      await refresh().catch(() => undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const downloadZip = () => {
    if (!published) return;
    const bytes = Uint8Array.from(atob(published.zip_base64),
                                  (c) => c.charCodeAt(0));
    const url = URL.createObjectURL(
      new Blob([bytes], { type: "application/zip" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = published.zip_path.split("/").pop() ?? "package.zip";
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div>
      <h1 className="page-title">Marketplace</h1>
      <p className="page-sub">
        Agents, MCP servers and skills from the localbotz-skills
        registry. Every install is validated (manifest, checksum,
        safety scan) and scripts never auto-run.
      </p>
      <div className="mt-4 flex flex-wrap items-center gap-1">
        {TABS.map((t) => (
          <button key={t.id}
            className={kind === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setKind(t.id)}>{t.label}</button>
        ))}
        <button className="btn-ghost ml-auto" disabled={readOnly}
          onClick={() => setImportOpen(true)}>
          ⬇ Import skill
        </button>
      </div>
      {importOpen && (
        <ImportSkillDialog readOnly={readOnly}
          onClose={() => setImportOpen(false)}
          onInstalled={(names) => {
            setNotice(`Imported ${names.join(", ")}.`);
            void refresh().catch(() => undefined);
          }} />
      )}
      {notice && <div className="card mt-4 border-emerald-300">
        {notice}</div>}
      {error && <div className="card mt-4 border-red-300">
        {error}</div>}
      <div className="card mt-4">
        <div className="flex flex-wrap gap-2">
          <input className="input" placeholder="Search name, author, tag…"
            value={query} onChange={(e) => setQuery(e.target.value)} />
          <select className="input" value={stability}
            onChange={(e) => setStability(e.target.value)}>
            <option value="">Any stability</option>
            <option value="stable">Stable</option>
            <option value="beta">Beta</option>
            <option value="experimental">Experimental</option>
          </select>
          <select className="input" value={sort}
            onChange={(e) => setSort(e.target.value)}>
            <option value="rating">Top rated</option>
            <option value="installs">Most installed</option>
            <option value="name">Name</option>
          </select>
          <input className="input"
            placeholder="Registry: GitHub repo URL or local folder (optional)"
            value={source}
            onChange={(e) => setSource(e.target.value)} />
        </div>
        <p className="mt-2 text-xs opacity-80">{note}</p>
        {registryError && <p className="mt-1 text-xs text-amber-600">
          Registry: {registryError}</p>}
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {entries.length === 0 && (
          <p className="text-sm opacity-80">
            Nothing matches. Try another search or registry source.</p>)}
        {entries.map((entry) => (
          <div key={entry.id} className="card">
            <div className="flex items-start justify-between gap-2">
              <h2 className="font-semibold">{entry.name}</h2>
              {entry.sample && (
                <span className="rounded bg-amber-100 px-2 py-0.5
                  text-xs text-amber-800 dark:bg-amber-900
                  dark:text-amber-100">sample</span>)}
            </div>
            <p className="text-sm opacity-80">{entry.description}</p>
            <p className="mt-2 text-xs opacity-80">
              by {entry.author || "unknown"} · v{entry.version || "?"}
              {" "}· {entry.stability} · {entry.source}
            </p>
            <p className="text-xs opacity-80">
              {entry.rating !== null
                ? `★ ${entry.rating} (${entry.rating_count})${entry.rating_is_sample ? " sample" : ""}`
                : "★ not rated yet"}
              {entry.your_rating != null &&
                <> · your rating ★ {entry.your_rating} (local)</>}
              {entry.activity.installs !== null &&
                <> · {entry.activity.installs.toLocaleString()}
                  {" "}installs</>}
              {entry.activity.updated_at &&
                <> · updated {entry.activity.updated_at}</>}
            </p>
            {entry.tags.length > 0 && (
              <p className="mt-1 text-xs">
                {entry.tags.map((t) => `#${t}`).join(" ")}</p>)}
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <button className="btn-primary"
                disabled={readOnly || busy !== "" || entry.installed}
                onClick={() => void act("install", async () => {
                  await marketplace.install(entry.id, source);
                }, `${entry.name} installed. Scripts (if any) were ` +
                   "stored, never run.")}>
                {entry.installed ? "Installed ✓" : "Install"}</button>
              {[5, 4, 3].map((stars) => (
                <button key={stars} className="btn-ghost"
                  disabled={readOnly}
                  title={`Rate ${stars} stars`}
                  onClick={() => void act("rate", async () => {
                    await marketplace.rate(entry.id, stars);
                  }, `Rated ${entry.name} ${stars}★ (local).`)}>
                  {stars}★</button>
              ))}
            </div>
          </div>
        ))}
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div className="card">
          <h2 className="font-semibold">Installed in this workspace</h2>
          {installed.length === 0 && (
            <p className="text-sm opacity-80">Nothing installed yet.</p>)}
          {installed.map((item) => (
            <div key={`${item.kind}:${item.name}`}
              className="mt-3 border-t pt-2 text-sm">
              <p><strong>{item.name}</strong> · {item.kind} ·
                v{item.version} · by {item.author}</p>
              <p className="text-xs opacity-80">
                Safety scan: {item.safety.verdict}
                {item.scripts.length > 0 &&
                  <> · scripts stored (never auto-run):{" "}
                    {item.scripts.join(", ")}</>}
              </p>
              <button className="btn-ghost mt-1" disabled={readOnly}
                onClick={() => void act("uninstall", async () => {
                  await marketplace.uninstall(item.kind, item.name);
                }, `${item.name} removed.`)}>Uninstall</button>
            </div>
          ))}
          <h2 className="mt-6 font-semibold">Creator profile</h2>
          {creator && (
            <div className="mt-2 grid gap-2">
              <input className="input" value={creator.name}
                onChange={(e) => setCreator(
                  { ...creator, name: e.target.value })} />
              <input className="input" value={creator.handle}
                placeholder="Handle"
                onChange={(e) => setCreator(
                  { ...creator, handle: e.target.value })} />
              <textarea className="input" rows={2} value={creator.bio}
                onChange={(e) => setCreator(
                  { ...creator, bio: e.target.value })} />
              <input className="input" value={creator.website}
                placeholder="Website"
                onChange={(e) => setCreator(
                  { ...creator, website: e.target.value })} />
              <button className="btn-ghost" disabled={readOnly}
                onClick={() => void act("creator", async () => {
                  await marketplace.updateCreator(creator);
                }, "Creator profile saved.")}>
                Save profile</button>
            </div>)}
        </div>

        <div className="card">
          <h2 className="font-semibold">Publish your own</h2>
          <p className="text-sm opacity-80">
            Edit the manifest (agent / mcp / skill), then export a
            validated package. MCP manifests list env var
            <strong> names only</strong> — never secret values.
            Nothing is uploaded; you submit it to the
            localbotz-skills repo yourself.
          </p>
          <textarea className="input mt-3 font-mono text-xs" rows={14}
            value={publishText}
            onChange={(e) => setPublishText(e.target.value)} />
          <button className="btn-primary mt-2"
            disabled={readOnly || busy !== ""}
            onClick={() => void act("publish", async () => {
              let manifest: Record<string, unknown>;
              try {
                manifest = JSON.parse(publishText) as
                  Record<string, unknown>;
              } catch {
                throw new Error("Manifest is not valid JSON.");
              }
              setPublished(await marketplace.publish(manifest));
            }, "Package exported and safety-scanned.")}>
            Validate + export package</button>
          {published && (
            <div className="mt-3 text-sm">
              <p>Safety scan: {published.safety.verdict} · saved to{" "}
                <code>{published.zip_path}</code></p>
              <button className="btn-ghost mt-2" onClick={downloadZip}>
                Download zip</button>
              <h3 className="mt-3 font-semibold">Submit guide</h3>
              <ol className="list-decimal pl-5">
                {published.submit_guide.map((step) => (
                  <li key={step}>{step}</li>))}
              </ol>
              <h3 className="mt-3 font-semibold">
                registry.json entry</h3>
              <pre className="overflow-auto text-xs">
                {JSON.stringify(published.registry_entry, null, 2)}
              </pre>
            </div>)}
        </div>
      </div>
    </div>
  );
}
