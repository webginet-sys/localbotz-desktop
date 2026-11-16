import { useCallback, useEffect, useState } from "react";
import ArtifactView from "../components/ArtifactView";
import { sidecar } from "../lib/sidecar";
import type { Artifact } from "../lib/sidecar";

/** Artifacts gallery — documents, decks, images and code the agent
 * made, in tabs for Files and Images, newest first. Each item opens
 * in an in-app preview; artifacts are local files the user owns. */

type Tab = "all" | "files" | "images";

function tabOf(a: Artifact): "files" | "images" {
  return a.kind === "chart" ? "images" : "files";
}

export default function Artifacts({
  onOpenSessions,
}: {
  onOpenSessions: () => void;
}) {
  const [tab, setTab] = useState<Tab>("all");
  const [sort, setSort] = useState("newest");
  const [query, setQuery] = useState("");
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [openArtifact, setOpenArtifact] = useState<Artifact | null>(null);
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const data = await sidecar.listArtifacts(query.trim() || undefined);
      setArtifacts(data.artifacts);
      setError("");
    } catch (e) {
      setError(`Could not load artifacts: ${(e as Error).message}`);
    }
  }, [query]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const open = async (id: string) => {
    try {
      const art = await sidecar.getArtifact(id);
      setOpenId(id);
      setOpenArtifact(art);
    } catch (e) {
      setError(`Could not open that artifact: ${(e as Error).message}`);
    }
  };

  const remove = async (id: string) => {
    if (!window.confirm("Delete this artifact? The file is deleted too."))
      return;
    await sidecar.deleteArtifact(id);
    if (id === openId) {
      setOpenId(null);
      setOpenArtifact(null);
    }
    await refresh();
  };

  const rename = async (id: string) => {
    if (!renameValue.trim()) {
      setRenamingId(null);
      return;
    }
    await sidecar.renameArtifact(id, renameValue.trim());
    setRenamingId(null);
    await refresh();
    if (id === openId) await open(id);
  };

  const download = async (art: Artifact) => {
    try {
      await sidecar.downloadArtifact(art.id, art.filename);
    } catch (e) {
      setError(`Could not download: ${(e as Error).message}`);
    }
  };

  const counts = {
    all: artifacts.length,
    files: artifacts.filter((a) => tabOf(a) === "files").length,
    images: artifacts.filter((a) => tabOf(a) === "images").length,
  };
  const shown = artifacts
    .filter((a) => tab === "all" || tabOf(a) === tab)
    .sort((a, b) => {
      if (sort === "oldest") return a.created_at - b.created_at;
      if (sort === "name") return a.title.localeCompare(b.title);
      return b.created_at - a.created_at;
    });

  const kindIcon = (kind: Artifact["kind"]) =>
    kind === "code" ? "💻" : kind === "chart" ? "📊" : kind === "table" ? "▦" : "📄";

  return (
    <div className="mx-auto max-w-4xl px-6 py-8">
      <h1 className="page-title">Artifacts</h1>
      <p className="page-sub">
        Documents, decks, images and code the agent makes collect here.
        Artifacts are files in your workspace — yours to keep, open and
        download.
      </p>
      <div className="mt-6 flex flex-wrap items-center gap-2">
        {(["all", "files", "images"] as const).map((t) => (
          <button
            key={t}
            className={`rounded-full px-3 py-1 text-sm font-medium capitalize ${
              tab === t
                ? "bg-teal-700 text-white"
                : "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300"
            }`}
            onClick={() => setTab(t)}
          >
            {t} · {counts[t]}
          </button>
        ))}
        <input
          className="input ml-auto !w-56"
          placeholder="Search artifacts…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search artifacts"
        />
        <select
          className="input !w-auto"
          value={sort}
          onChange={(e) => setSort(e.target.value)}
          aria-label="Sort artifacts"
        >
          <option value="newest">Newest first</option>
          <option value="oldest">Oldest first</option>
          <option value="name">Name</option>
        </select>
      </div>
      {error && (
        <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
          {error}
        </p>
      )}
      {shown.length === 0 ? (
        <div className="card mt-4 py-12 text-center">
          <div className="text-4xl">📄</div>
          <p className="mt-2 font-medium">Nothing made yet</p>
          <p className="mt-1 text-sm text-gray-500">
            When an agent makes a document, table, chart or code file, it
            will appear here. Ask the agent in a session to make one.
          </p>
          <button className="btn-primary mt-4" onClick={onOpenSessions}>
            Start a session
          </button>
        </div>
      ) : (
        <ul className="mt-4 space-y-2">
          {shown.map((a) => (
            <li key={a.id} className="card flex items-center gap-3 !p-3">
              <span className="text-2xl">{kindIcon(a.kind)}</span>
              <div className="min-w-0 flex-1">
                {renamingId === a.id ? (
                  <input
                    className="input !py-1 text-sm"
                    value={renameValue}
                    autoFocus
                    onChange={(e) => setRenameValue(e.target.value)}
                    onBlur={() => void rename(a.id)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") void rename(a.id);
                      if (e.key === "Escape") setRenamingId(null);
                    }}
                    aria-label="Artifact title"
                  />
                ) : (
                  <button
                    className="block truncate text-left font-medium hover:text-teal-700"
                    onClick={() => void open(a.id)}
                  >
                    {a.title}
                  </button>
                )}
                <div className="text-xs text-gray-500">
                  {a.kind} · {a.filename} ·{" "}
                  {new Date(a.created_at * 1000).toLocaleString()}
                </div>
              </div>
              <button
                className="btn-ghost !py-1 text-xs"
                onClick={() => {
                  setRenamingId(a.id);
                  setRenameValue(a.title);
                }}
              >
                Rename
              </button>
              <button
                className="btn-ghost !py-1 text-xs"
                onClick={() => void download(a)}
              >
                ⬇ Download
              </button>
              <button
                className="btn-ghost !py-1 text-xs text-red-600"
                onClick={() => void remove(a.id)}
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      )}
      {openArtifact && (
        <div className="card mt-6">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-lg font-semibold">{openArtifact.title}</h2>
            <button
              className="btn-ghost !py-1 text-sm"
              onClick={() => {
                setOpenId(null);
                setOpenArtifact(null);
              }}
            >
              ✕ Close
            </button>
          </div>
          <ArtifactView
            artifact={openArtifact}
            onDownload={() => void download(openArtifact)}
          />
        </div>
      )}
    </div>
  );
}
