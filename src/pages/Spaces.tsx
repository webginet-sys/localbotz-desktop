import { useCallback, useEffect, useState } from "react";
import {
  fileLibrary,
  openSpaceInDocuments,
  type LibrarySpace,
  type SpaceInput,
} from "../lib/fileLibrary";

/** Spaces — named collections for your files and media. A space can
 * point at a folder on this PC and carry its own memory scope, skills
 * and agents, so a project keeps its documents, images, videos and
 * podcasts together. Everything stays on this machine. */

const EMPTY_FORM: SpaceInput = {
  name: "",
  description: "",
  folder: "",
  memory_scope: "",
  skill_ids: [],
  agent_names: [],
};

function splitList(value: string): string[] {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

const COUNT_LABELS: { key: keyof LibrarySpace["counts"]; label: string; icon: string }[] = [
  { key: "documents", label: "Documents", icon: "📄" },
  { key: "images", label: "Images", icon: "🖼" },
  { key: "videos", label: "Videos", icon: "🎬" },
  { key: "podcasts", label: "Podcasts", icon: "🎙" },
  { key: "memories", label: "Memories", icon: "🧠" },
  { key: "skills", label: "Skills", icon: "🧩" },
  { key: "agents", label: "Agents", icon: "🤖" },
];

export default function Spaces({ readOnly }: { readOnly: boolean }) {
  const [spaces, setSpaces] = useState<LibrarySpace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<SpaceInput>(EMPTY_FORM);
  const [skillsText, setSkillsText] = useState("");
  const [agentsText, setAgentsText] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setSpaces(await fileLibrary.listSpaces());
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const openCreate = () => {
    setEditingId(null);
    setForm(EMPTY_FORM);
    setSkillsText("");
    setAgentsText("");
    setShowForm(true);
    setNotice("");
  };

  const openEdit = (space: LibrarySpace) => {
    setEditingId(space.id);
    setForm({
      name: space.name ?? "",
      description: space.description ?? "",
      folder: space.folder ?? "",
      memory_scope: space.memory_scope ?? "",
      skill_ids: space.skill_ids ?? [],
      agent_names: space.agent_names ?? [],
    });
    setSkillsText((space.skill_ids ?? []).join(", "));
    setAgentsText((space.agent_names ?? []).join(", "));
    setShowForm(true);
    setNotice("");
  };

  const save = async () => {
    if (!form.name.trim()) {
      setError("Give the space a name first.");
      return;
    }
    setBusy("save");
    setError("");
    try {
      const input: SpaceInput = {
        name: form.name.trim(),
        description: form.description.trim(),
        folder: form.folder?.trim() ? form.folder.trim() : null,
        memory_scope: form.memory_scope?.trim()
          ? form.memory_scope.trim()
          : null,
        skill_ids: splitList(skillsText),
        agent_names: splitList(agentsText),
      };
      if (editingId) {
        await fileLibrary.updateSpace(editingId, input);
        setNotice(`Space “${input.name}” saved.`);
      } else {
        await fileLibrary.createSpace(input);
        setNotice(`Space “${input.name}” created.`);
      }
      setShowForm(false);
      setEditingId(null);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const remove = async (space: LibrarySpace) => {
    setBusy(space.id);
    setError("");
    try {
      await fileLibrary.deleteSpace(space.id);
      setConfirmDeleteId(null);
      if (editingId === space.id) {
        setShowForm(false);
        setEditingId(null);
      }
      setNotice(`Space “${space.name}” deleted.`);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">🌐 Spaces</h1>
          <p className="page-sub">
            Collections for a project or topic — its documents, images,
            videos and podcasts in one place, on this machine.
          </p>
        </div>
        <button
          className="btn-primary"
          disabled={readOnly}
          onClick={openCreate}
        >
          + New space
        </button>
      </div>

      {readOnly && (
        <p className="mt-4 rounded-md bg-amber-50 px-4 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Your license is not active, so spaces are read-only. You can
          still open and browse everything.
        </p>
      )}
      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          {error}{" "}
          <button className="underline" onClick={() => void refresh()}>
            Retry
          </button>
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      {showForm && (
        <div className="card mt-4">
          <h2 className="section-title">
            {editingId ? "Edit space" : "New space"}
          </h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="space-name">
                Name
              </label>
              <input
                id="space-name"
                className="input"
                value={form.name}
                placeholder="e.g. Client quotations"
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </div>
            <div>
              <label className="label" htmlFor="space-folder">
                Folder on this PC (optional)
              </label>
              <input
                id="space-folder"
                className="input"
                value={form.folder ?? ""}
                placeholder="C:\\Users\\you\\Documents\\Project"
                disabled={readOnly}
                onChange={(e) => setForm({ ...form, folder: e.target.value })}
              />
            </div>
            <div className="sm:col-span-2">
              <label className="label" htmlFor="space-description">
                Description
              </label>
              <textarea
                id="space-description"
                className="input"
                rows={2}
                value={form.description}
                placeholder="What belongs in this space?"
                disabled={readOnly}
                onChange={(e) =>
                  setForm({ ...form, description: e.target.value })
                }
              />
            </div>
            <div>
              <label className="label" htmlFor="space-memory-scope">
                Memory scope (optional)
              </label>
              <input
                id="space-memory-scope"
                className="input"
                value={form.memory_scope ?? ""}
                placeholder="e.g. project:quotations"
                disabled={readOnly}
                onChange={(e) =>
                  setForm({ ...form, memory_scope: e.target.value })
                }
              />
            </div>
            <div>
              <label className="label" htmlFor="space-skills">
                Skill ids (comma separated, optional)
              </label>
              <input
                id="space-skills"
                className="input"
                value={skillsText}
                placeholder="office-quotations, reels-seo"
                disabled={readOnly}
                onChange={(e) => setSkillsText(e.target.value)}
              />
            </div>
            <div className="sm:col-span-2">
              <label className="label" htmlFor="space-agents">
                Agent names (comma separated, optional)
              </label>
              <input
                id="space-agents"
                className="input"
                value={agentsText}
                placeholder="Researcher, Writer"
                disabled={readOnly}
                onChange={(e) => setAgentsText(e.target.value)}
              />
            </div>
          </div>
          <div className="mt-4 flex gap-2">
            <button
              className="btn-primary"
              disabled={readOnly || busy === "save"}
              onClick={() => void save()}
            >
              {busy === "save"
                ? "Saving…"
                : editingId
                  ? "Save space"
                  : "Create space"}
            </button>
            <button
              className="btn-ghost"
              onClick={() => {
                setShowForm(false);
                setEditingId(null);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {loading && spaces.length === 0 ? (
        <p className="mt-6 text-sm text-gray-500">Loading spaces…</p>
      ) : spaces.length === 0 && !error ? (
        <div className="card mt-6 text-center">
          <div className="text-4xl">🌐</div>
          <h2 className="section-title mt-2">No spaces yet</h2>
          <p className="mx-auto max-w-md text-sm text-gray-500">
            Create a space for a project or topic, then add its documents,
            images, videos and podcasts to it. Nothing is created for you —
            the first space is yours to name.
          </p>
          <button
            className="btn-primary mt-4"
            disabled={readOnly}
            onClick={openCreate}
          >
            + New space
          </button>
        </div>
      ) : (
        <div className="mt-6 grid items-start gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {spaces.map((space) => (
            <div key={space.id} className="card">
              <div className="flex items-start justify-between gap-2">
                <h2 className="section-title !mb-0">🌐 {space.name}</h2>
              </div>
              {space.description && (
                <p className="mt-1 text-sm text-gray-500">
                  {space.description}
                </p>
              )}
              <div className="mt-3 flex flex-wrap gap-1.5">
                {COUNT_LABELS.map(({ key, label, icon }) => (
                  <span key={key} className="pill" title={label}>
                    {icon} {space.counts?.[key] ?? 0} {label.toLowerCase()}
                  </span>
                ))}
              </div>
              {(space.folder || space.memory_scope) && (
                <dl className="mt-3 space-y-1 text-xs text-gray-500">
                  {space.folder && (
                    <div className="break-all">
                      <dt className="inline font-semibold">Folder: </dt>
                      <dd className="inline">{space.folder}</dd>
                    </div>
                  )}
                  {space.memory_scope && (
                    <div>
                      <dt className="inline font-semibold">Memory scope: </dt>
                      <dd className="inline">{space.memory_scope}</dd>
                    </div>
                  )}
                </dl>
              )}
              {(space.skill_ids?.length > 0 ||
                space.agent_names?.length > 0) && (
                <p className="mt-2 text-xs text-gray-500">
                  {space.skill_ids?.length > 0 &&
                    `Skills: ${space.skill_ids.join(", ")}`}
                  {space.skill_ids?.length > 0 &&
                    space.agent_names?.length > 0 &&
                    " · "}
                  {space.agent_names?.length > 0 &&
                    `Agents: ${space.agent_names.join(", ")}`}
                </p>
              )}
              <div className="mt-4 flex flex-wrap gap-2">
                <button
                  className="btn-primary text-sm"
                  onClick={() => openSpaceInDocuments(space.id)}
                >
                  Open space
                </button>
                <button
                  className="btn-ghost text-sm"
                  disabled={readOnly}
                  onClick={() => openEdit(space)}
                >
                  Edit
                </button>
                {confirmDeleteId === space.id ? (
                  <>
                    <button
                      className="btn-ghost text-sm !border-red-300 text-red-700 dark:text-red-300"
                      disabled={readOnly || busy === space.id}
                      onClick={() => void remove(space)}
                    >
                      {busy === space.id ? "Deleting…" : "Confirm delete"}
                    </button>
                    <button
                      className="btn-ghost text-sm"
                      onClick={() => setConfirmDeleteId(null)}
                    >
                      Keep
                    </button>
                  </>
                ) : (
                  <button
                    className="btn-ghost text-sm"
                    disabled={readOnly}
                    onClick={() => setConfirmDeleteId(space.id)}
                  >
                    Delete
                  </button>
                )}
              </div>
              {confirmDeleteId === space.id && (
                <p className="mt-2 text-xs text-red-700 dark:text-red-300">
                  Delete “{space.name}”? Its files stay in the library as
                  unassigned unless the sidecar says otherwise.
                </p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
