import { useCallback, useEffect, useRef, useState } from "react";
import type { LicenseState } from "../../lib/types";
import { skillsApi, type Skill, type SkillsList } from "../../lib/librarySkills";

function scopeLabel(scope: Skill["scope"]): string {
  if (scope === "marketplace") return "Shipped";
  return scope === "workspace" ? "Workspace" : "Global";
}

export default function SkillsTab({
  readOnly,
}: {
  license: LicenseState;
  readOnly: boolean;
}) {
  const [skills, setSkills] = useState<SkillsList | null>(null);
  const [loadError, setLoadError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState<{ name: string; content: string } | null>(null);
  const [editing, setEditing] = useState<Skill | null>(null);
  const [editName, setEditName] = useState("");
  const [editContent, setEditContent] = useState("");

  const [impName, setImpName] = useState("");
  const [impScope, setImpScope] = useState<"workspace" | "global">("workspace");
  const [impText, setImpText] = useState("");
  const [impFileName, setImpFileName] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    try {
      setSkills(await skillsApi.list());
      setLoadError("");
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : "Could not load skills.");
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  async function view(skill: Skill) {
    try {
      const full = await skillsApi.get(skill.id);
      setViewing({ name: full.name, content: full.content });
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not open the skill.");
    }
  }

  async function install(skill: Skill) {
    if (readOnly) return;
    setBusy(true);
    setNotice("");
    try {
      const full = await skillsApi.get(skill.id);
      await skillsApi.import({
        name: full.name,
        scope: "workspace",
        source: "text",
        content: full.content,
      });
      setNotice(`Installed “${full.name}” into Workspace.`);
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not install the skill.");
    } finally {
      setBusy(false);
    }
  }

  function startEdit(skill: Skill) {
    setEditing(skill);
    setEditName(skill.name);
    setEditContent("");
    void skillsApi
      .get(skill.id)
      .then((full) => setEditContent(full.content))
      .catch((e: unknown) =>
        setNotice(e instanceof Error ? e.message : "Could not open the skill."),
      );
  }

  async function saveEdit() {
    if (!editing) return;
    setBusy(true);
    setNotice("");
    try {
      await skillsApi.update(editing.id, { name: editName, content: editContent });
      setNotice(`Saved “${editName.trim()}”.`);
      setEditing(null);
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not save the skill.");
    } finally {
      setBusy(false);
    }
  }

  async function uninstall(skill: Skill) {
    if (readOnly) return;
    if (!window.confirm(`Uninstall “${skill.name}”? Its SKILL.md file will be deleted.`)) {
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await skillsApi.remove(skill.id);
      setNotice(`Uninstalled “${skill.name}”.`);
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not uninstall the skill.");
    } finally {
      setBusy(false);
    }
  }

  function onPickFile(file: File | undefined) {
    if (!file) return;
    setImpFileName(file.name);
    void file.text().then((text) => {
      setImpText(text);
      if (!impName.trim()) setImpName(file.name.replace(/\.md$/i, ""));
    });
  }

  async function doImport() {
    if (readOnly) return;
    setBusy(true);
    setNotice("");
    try {
      const rec = await skillsApi.import({
        name: impName,
        scope: impScope,
        source: impFileName ? "file" : "text",
        content: impText,
        filename: impFileName || undefined,
      });
      setNotice(`Imported “${rec.name}” into ${scopeLabel(rec.scope)}.`);
      setImpName("");
      setImpText("");
      setImpFileName("");
      if (fileRef.current) fileRef.current.value = "";
      await refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Could not import the skill.");
    } finally {
      setBusy(false);
    }
  }

  function card(skill: Skill) {
    const shipped = skill.scope === "marketplace";
    return (
      <div key={skill.id} className="card flex flex-col gap-1">
        <div className="flex items-center gap-2">
          <span className="font-medium">{skill.name}</span>
          <span className="pill">{scopeLabel(skill.scope)}</span>
        </div>
        <p className="text-sm text-gray-500">{skill.description || "No description."}</p>
        <div className="mt-2 flex gap-2">
          <button className="btn-ghost" onClick={() => void view(skill)}>
            View
          </button>
          {shipped ? (
            <button
              className="btn-ghost"
              disabled={readOnly || busy}
              onClick={() => void install(skill)}
            >
              Install
            </button>
          ) : (
            <>
              <button
                className="btn-ghost"
                disabled={readOnly || busy}
                onClick={() => startEdit(skill)}
              >
                Edit
              </button>
              <button
                className="btn-ghost"
                disabled={readOnly || busy}
                onClick={() => void uninstall(skill)}
              >
                Uninstall
              </button>
            </>
          )}
        </div>
      </div>
    );
  }

  function section(title: string, list: Skill[], empty: string) {
    return (
      <section className="mt-6">
        <h2 className="text-base font-semibold">{title}</h2>
        {list.length === 0 ? (
          <p className="mt-2 text-sm text-gray-500">{empty}</p>
        ) : (
          <div className="mt-3 grid gap-3 sm:grid-cols-2">{list.map(card)}</div>
        )}
      </section>
    );
  }

  return (
    <div>
      <p className="text-sm text-gray-500">
        Skills are instruction packs (SKILL.md) your bots can follow — a code
        review checklist, a debugging method, and so on.
      </p>
      {loadError && <p className="mt-3 text-sm text-red-600">{loadError}</p>}
      {notice && <p className="mt-3 text-sm text-teal-700">{notice}</p>}

      {skills === null && !loadError && (
        <p className="mt-6 text-sm text-gray-500">Loading skills…</p>
      )}
      {skills !== null && (
        <>
      {section("Marketplace", skills?.marketplace ?? [], "No shipped skills found.")}
      <p className="mt-2 text-xs text-gray-500">
        More packs will arrive from the server later — for now these 3 ship
        with the app. Install copies one into your Workspace, where you can
        edit it.
      </p>
      {section("Workspace", skills?.workspace ?? [], "Nothing installed yet — install a shipped skill or import your own below.")}
      {section("Global", skills?.global ?? [], "No global skills yet. Global skills are available to every workspace on this computer.")}
        </>
      )}

      <section className="card mt-8">
        <h2 className="text-base font-semibold">Import a skill</h2>
        <p className="mt-1 text-sm text-gray-500">
          Pick a SKILL.md file, or paste its text. The file is read in your
          browser and sent to the app — nothing is read from disk by the app
          itself.
        </p>
        <div className="mt-3 flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-sm">
            Name
            <input
              className="input"
              value={impName}
              disabled={readOnly}
              onChange={(e) => setImpName(e.target.value)}
              placeholder="e.g. Tender checker"
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            Scope
            <select
              className="input"
              value={impScope}
              disabled={readOnly}
              onChange={(e) => setImpScope(e.target.value as "workspace" | "global")}
            >
              <option value="workspace">Workspace</option>
              <option value="global">Global</option>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-sm">
            SKILL.md file {impFileName && <span className="text-gray-500">— {impFileName}</span>}
            <input
              ref={fileRef}
              type="file"
              accept=".md,text/markdown"
              disabled={readOnly}
              onChange={(e) => onPickFile(e.target.files?.[0])}
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            Or paste SKILL.md text
            <textarea
              className="input min-h-32 font-mono text-xs"
              value={impText}
              disabled={readOnly}
              onChange={(e) => setImpText(e.target.value)}
              placeholder={"# My skill\n\nWhat it does…"}
            />
          </label>
          <div>
            <button
              className="btn-primary"
              disabled={readOnly || busy || !impText.trim()}
              onClick={() => void doImport()}
            >
              Import
            </button>
          </div>
        </div>
      </section>

      {viewing && (
        <div className="card mt-6">
          <div className="flex items-center justify-between">
            <h2 className="text-base font-semibold">{viewing.name}</h2>
            <button className="btn-ghost" onClick={() => setViewing(null)}>
              Close
            </button>
          </div>
          <pre className="mt-3 overflow-auto whitespace-pre-wrap text-xs leading-relaxed">
            {viewing.content}
          </pre>
        </div>
      )}

      {editing && (
        <div className="card mt-6">
          <h2 className="text-base font-semibold">Edit “{editing.name}”</h2>
          <div className="mt-3 flex flex-col gap-3">
            <label className="flex flex-col gap-1 text-sm">
              Name
              <input
                className="input"
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              SKILL.md
              <textarea
                className="input min-h-48 font-mono text-xs"
                value={editContent}
                onChange={(e) => setEditContent(e.target.value)}
              />
            </label>
            <div className="flex gap-2">
              <button
                className="btn-primary"
                disabled={busy || !editName.trim() || !editContent.trim()}
                onClick={() => void saveEdit()}
              >
                Save
              </button>
              <button className="btn-ghost" onClick={() => setEditing(null)}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
