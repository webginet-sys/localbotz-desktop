import { useCallback, useEffect, useState } from "react";
import Markdown from "../components/Markdown";
import ImportSkillDialog from "../components/ImportSkillDialog";
import {
  skillsManager,
  type InstalledSkill, type RegistryEntry, type SkillsSettings,
} from "../lib/skillsManager";

/** Skills Manager — install skills + design tools from the
 * localbotz-skills registry (GitHub or a local folder) into the
 * app-data skills folder. Enable/disable, update, remove, detail
 * view. Scripts never auto-run: running one asks for approval. */

const inputCls =
  "w-full rounded-md border border-gray-300 bg-transparent px-2 py-1.5 text-sm dark:border-slate-600";

export default function Skills({ readOnly }: { readOnly: boolean }) {
  const [installed, setInstalled] = useState<InstalledSkill[]>([]);
  const [settings, setSettings] = useState<SkillsSettings | null>(null);
  const [source, setSource] = useState("");
  const [entries, setEntries] = useState<RegistryEntry[]>([]);
  const [registryName, setRegistryName] = useState("");
  const [query, setQuery] = useState("");
  const [detail, setDetail] = useState<InstalledSkill | null>(null);
  const [scriptOutput, setScriptOutput] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [importOpen, setImportOpen] = useState(false);

  const refreshInstalled = useCallback(async () => {
    const r = await skillsManager.installed();
    setInstalled(r.skills ?? []);
    setSettings(r.settings);
    setSource((prev) => prev || r.settings.registry_url);
    return r.settings;
  }, []);

  const browse = useCallback(async (src: string) => {
    if (!src.trim()) return;
    const r = await skillsManager.registry(src.trim());
    setEntries(r.entries ?? []);
    setRegistryName(
      [r.registry.name, r.registry.version && `v${r.registry.version}`]
        .filter(Boolean).join(" "));
  }, []);

  useEffect(() => {
    void (async () => {
      setLoading(true);
      try {
        const s = await refreshInstalled();
        await browse(s.local_path || s.registry_url);
        setError("");
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setLoading(false);
      }
    })();
  }, [refreshInstalled, browse]);

  const act = async (label: string, fn: () => Promise<unknown>,
                     done: string) => {
    setBusy(label); setError("");
    try {
      await fn();
      setNotice(done);
      await refreshInstalled();
      if (source.trim()) await browse(source).catch(() => undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const matches = (name: string, description: string, tags: string[] = []) =>
    !query.trim() ||
    `${name} ${description} ${tags.join(" ")}`.toLowerCase()
      .includes(query.trim().toLowerCase());

  const installedSkills = installed.filter(
    (s) => s.type === "skill" && matches(s.name, s.description));
  const installedDesign = installed.filter(
    (s) => s.type === "design" && matches(s.name, s.description));
  const registrySkills = entries.filter(
    (e) => e.type === "skill" && matches(e.name, e.description, e.tags));
  const registryDesign = entries.filter(
    (e) => e.type === "design" && matches(e.name, e.description, e.tags));

  const installedCard = (s: InstalledSkill) => (
    <li key={s.name} className="card">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-sm font-semibold">
            {s.type === "design" ? "🎨" : "🧩"} {s.name}
            <span className="ml-2 text-xs font-normal text-gray-500">
              v{s.version} · {s.author}
            </span>
            {!s.enabled && (
              <span className="ml-2 text-xs text-amber-600">disabled</span>
            )}
          </p>
          <p className="mt-0.5 text-sm text-gray-600 dark:text-gray-300">
            {s.description}
          </p>
          <p className="mt-1 text-xs text-gray-400">
            {s.files.length} file(s)
            {s.scripts.length > 0 &&
              ` · scripts: ${s.scripts.join(", ")} (approval to run)`}
          </p>
        </div>
        <div className="flex flex-wrap gap-1">
          <button className="btn-ghost" disabled={busy === s.name}
            onClick={() => void act(s.name, async () => {
              const r = await skillsManager.detail(s.name);
              setDetail(r.skill);
            }, "")}>
            View
          </button>
          <button className="btn-ghost" disabled={readOnly || busy === s.name}
            onClick={() => void act(s.name,
              () => skillsManager.setEnabled(s.name, !s.enabled),
              s.enabled ? `${s.name} disabled.` : `${s.name} enabled.`)}>
            {s.enabled ? "Disable" : "Enable"}
          </button>
          <button className="btn-ghost text-red-600"
            disabled={readOnly || busy === s.name}
            onClick={() => {
              if (window.confirm(`Remove ${s.name} from this computer?`)) {
                void act(s.name, () => skillsManager.remove(s.name),
                  `${s.name} removed.`);
              }
            }}>
            Remove
          </button>
        </div>
      </div>
      {s.scripts.map((script) => (
        <button key={script} className="btn-ghost mt-2 text-xs"
          disabled={readOnly || busy === `${s.name}:${script}`}
          onClick={() => {
            if (!window.confirm(
              `Run ${script} from ${s.name}? Scripts never run ` +
              "automatically — this is your approval.")) return;
            void act(`${s.name}:${script}`, async () => {
              const r = await skillsManager.runScript(s.name, script, true);
              setScriptOutput(
                `$ ${s.name}/${script} (exit ${r.exit_code})\n` +
                `${r.stdout ?? ""}${r.stderr ?? ""}`);
            }, "Script finished.");
          }}>
          ▶ Run {script}
        </button>
      ))}
    </li>
  );

  const registryCard = (e: RegistryEntry) => (
    <li key={e.name} className="card">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <p className="text-sm font-semibold">
            {e.type === "design" ? "🎨" : "🧩"} {e.name}
            <span className="ml-2 text-xs font-normal text-gray-500">
              v{e.version} · {e.author}
            </span>
            {e.installed && (
              <span className="ml-2 text-xs text-teal-700 dark:text-teal-300">
                installed v{e.installed_version}
                {e.update_available ? " · update available" : ""}
              </span>
            )}
          </p>
          <p className="mt-0.5 text-sm text-gray-600 dark:text-gray-300">
            {e.description}
          </p>
          {e.tags.length > 0 && (
            <p className="mt-1 flex flex-wrap gap-1">
              {e.tags.map((t) => (
                <span key={t}
                  className="rounded-full bg-teal-50 px-2 py-0.5 text-xs text-teal-800 dark:bg-teal-950 dark:text-teal-200">
                  {t}
                </span>
              ))}
            </p>
          )}
        </div>
        <button className="btn-primary"
          disabled={readOnly || busy === e.name ||
            (e.installed && !e.update_available)}
          onClick={() => void act(e.name,
            () => skillsManager.install(e.name, source),
            `${e.name} ${e.installed ? "updated" : "installed"}.`)}>
          {busy === e.name ? "Installing…"
            : e.update_available ? "Update"
            : e.installed ? "Installed" : "Install"}
        </button>
      </div>
    </li>
  );

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h1 className="page-title">🧩 Skills</h1>
        <button className="btn-primary" disabled={readOnly}
          onClick={() => setImportOpen(true)}>
          ⬇ Import skill
        </button>
      </div>
      <p className="page-sub">
        Skills and design tools from the LocalBotz registry — install
        into your skills folder, enable for agents, update when new
        versions land. Scripts never run without your approval.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="card mt-4">
        <h2 className="section-title">Registry source</h2>
        <p className="mt-1 text-xs text-gray-500">
          GitHub repository URL (default{" "}
          {settings?.default_registry_url}) or a local folder path
          containing registry.json.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <input className={`${inputCls} max-w-xl flex-1`} value={source}
            placeholder="https://github.com/webginet-sys/localbotz-skills"
            aria-label="Registry source" disabled={readOnly}
            onChange={(e) => setSource(e.target.value)} />
          <button className="btn-primary" disabled={busy === "browse"}
            onClick={() => void act("browse", async () => {
              await skillsManager.updateSettings(
                source.trim().startsWith("https://")
                  ? { registry_url: source.trim() }
                  : { local_path: source.trim() });
              await browse(source);
            }, "Registry loaded.")}>
            {busy === "browse" ? "Loading…" : "Browse registry"}
          </button>
          {settings?.local_path && (
            <button className="btn-ghost"
              onClick={() => {
                setSource(settings.local_path);
                void browse(settings.local_path)
                  .catch((e) => setError((e as Error).message));
              }}>
              Use local folder
            </button>
          )}
        </div>
        {registryName && (
          <p className="mt-2 text-xs text-gray-500">
            Registry: {registryName} · {entries.length} entries
          </p>
        )}
        <input className={`${inputCls} mt-3 max-w-sm`} value={query}
          placeholder="Search skills and design tools…"
          aria-label="Search skills"
          onChange={(e) => setQuery(e.target.value)} />
      </div>

      {loading ? (
        <p className="mt-4 text-sm text-gray-500">Loading skills…</p>
      ) : (
        <>
          <h2 className="section-title mt-6">
            Installed skills ({installedSkills.length})
          </h2>
          {installedSkills.length === 0 ? (
            <div className="mt-2 text-center">
              <p className="text-sm text-gray-500">No skills yet</p>
              <p className="mt-1 text-sm text-gray-400">
                Find skills in the Marketplace, or import one from
                GitHub, a link or a file.
              </p>
              <div className="mt-3 flex flex-wrap justify-center gap-2">
                <button className="btn-ghost"
                  onClick={() => window.dispatchEvent(
                    new CustomEvent("localbotz-open-view",
                      { detail: "marketplace" }))}>
                  🛍️ Marketplace
                </button>
                <button className="btn-primary" disabled={readOnly}
                  onClick={() => setImportOpen(true)}>
                  ⬇ Import skill
                </button>
              </div>
            </div>
          ) : (
            <ul className="mt-3 grid gap-3">
              {installedSkills.map(installedCard)}
            </ul>
          )}

          <h2 className="section-title mt-6">
            Installed design tools ({installedDesign.length})
          </h2>
          {installedDesign.length === 0 ? (
            <p className="mt-2 text-sm text-gray-500">
              No design tools installed yet.
            </p>
          ) : (
            <ul className="mt-3 grid gap-3">
              {installedDesign.map(installedCard)}
            </ul>
          )}

          <h2 className="section-title mt-6">Registry — skills</h2>
          {registrySkills.length === 0 ? (
            <p className="mt-2 text-sm text-gray-500">
              No registry skills loaded. Browse the registry above.
            </p>
          ) : (
            <ul className="mt-3 grid gap-3">
              {registrySkills.map(registryCard)}
            </ul>
          )}

          <h2 className="section-title mt-6">Registry — design tools</h2>
          {registryDesign.length === 0 ? (
            <p className="mt-2 text-sm text-gray-500">
              No registry design tools loaded.
            </p>
          ) : (
            <ul className="mt-3 grid gap-3">
              {registryDesign.map(registryCard)}
            </ul>
          )}
        </>
      )}

      {importOpen && (
        <ImportSkillDialog readOnly={readOnly}
          onClose={() => setImportOpen(false)}
          onInstalled={(names) => {
            setNotice(`Imported ${names.join(", ")}.`);
            void refreshInstalled().catch(() => undefined);
          }} />
      )}

      {scriptOutput && (
        <div className="card mt-6">
          <h2 className="section-title">Script output</h2>
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap text-xs">
            {scriptOutput}
          </pre>
        </div>
      )}

      {detail && (
        <div className="card mt-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="section-title">
              {detail.name} v{detail.version}
            </h2>
            <button className="btn-ghost" onClick={() => setDetail(null)}>
              Close
            </button>
          </div>
          <p className="mt-1 text-xs text-gray-500">
            {detail.type} · {detail.author} · files:{" "}
            {detail.files.join(", ")}
          </p>
          <div className="mt-3">
            <Markdown text={detail.content ?? ""} />
          </div>
        </div>
      )}
    </div>
  );
}
