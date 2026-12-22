import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Markdown from "../components/Markdown";
import {
  MAX_UPLOAD_BYTES,
  SPACE_FILTER_EVENT,
  SPACE_FILTER_KEY,
  fileLibrary,
  fileToBase64,
  formatBytes,
  formatDuration,
  formatItemDate,
  type LibraryItem,
  type LibraryKind,
  type LibrarySpace,
} from "../lib/fileLibrary";

/** Shared Files & Media Library page — Documents, Images, Videos and
 * Podcasts are the same library filtered by kind. Search, filter by
 * space, add a file (picked, or by path for large files), preview,
 * rename, move between spaces and delete. Podcasts can also be
 * generated from a script with your own voice-provider key.
 * Everything is stored on this machine by the sidecar. */

const KIND_CONFIG: Record<
  LibraryKind,
  {
    title: string;
    icon: string;
    singular: string;
    plural: string;
    sub: string;
    accept: string;
    emptyTitle: string;
    emptyText: string;
  }
> = {
  document: {
    title: "Documents",
    icon: "📄",
    singular: "document",
    plural: "documents",
    sub: "Notes, quotations, scripts and reference files for your spaces.",
    accept: ".md,.markdown,.txt,.pdf,.doc,.docx,.rtf,.csv,.json,.html,.htm",
    emptyTitle: "No documents yet",
    emptyText:
      "Add your first document — pick a file, or paste the full path of a large file already on this PC.",
  },
  image: {
    title: "Images",
    icon: "🖼",
    singular: "image",
    plural: "images",
    sub: "Photos, thumbnails, covers and artwork for your projects.",
    accept: "image/*",
    emptyTitle: "No images yet",
    emptyText:
      "Add your first image — pick a file, or paste the full path of a large file already on this PC.",
  },
  video: {
    title: "Videos",
    icon: "🎬",
    singular: "video",
    plural: "videos",
    sub: "Clips and finished videos, ready to play here or use in a project.",
    accept: "video/*",
    emptyTitle: "No videos yet",
    emptyText:
      "Add your first video — pick a file, or paste the full path of a large file already on this PC.",
  },
  podcast: {
    title: "Podcasts",
    icon: "🎙",
    singular: "episode",
    plural: "episodes",
    sub: "Audio episodes — add your own recordings, or generate one from a script.",
    accept: "audio/*",
    emptyTitle: "No episodes yet",
    emptyText:
      "Add a recording, or generate your first episode from a script with your own ElevenLabs or ai33 key.",
  },
};

export default function LibraryItems({
  kind,
  readOnly,
}: {
  kind: LibraryKind;
  readOnly: boolean;
}) {
  const config = KIND_CONFIG[kind];
  const [items, setItems] = useState<LibraryItem[]>([]);
  const [spaces, setSpaces] = useState<LibrarySpace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [query, setQuery] = useState("");
  const [spaceFilter, setSpaceFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // Add-file form.
  const [showAdd, setShowAdd] = useState(false);
  const [addFile, setAddFile] = useState<File | null>(null);
  const [addPath, setAddPath] = useState("");
  const [addTitle, setAddTitle] = useState("");
  const [addDescription, setAddDescription] = useState("");
  const [addSpace, setAddSpace] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Selected-item editing + preview.
  const [editTitle, setEditTitle] = useState("");
  const [editDescription, setEditDescription] = useState("");
  const [editSpace, setEditSpace] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [preview, setPreview] = useState<{
    content: string;
    truncated: boolean;
  } | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [mediaUrl, setMediaUrl] = useState("");
  const [mediaError, setMediaError] = useState("");

  // Image thumbnails (blob URLs, cached per item, revoked on unmount).
  const [thumbs, setThumbs] = useState<Record<string, string>>({});
  const thumbCache = useRef<Map<string, string>>(new Map());

  // Podcast generation form.
  const [showGenerate, setShowGenerate] = useState(false);
  const [genTitle, setGenTitle] = useState("");
  const [genDescription, setGenDescription] = useState("");
  const [genScript, setGenScript] = useState("");
  const [genProvider, setGenProvider] = useState<"elevenlabs" | "ai33">(
    "elevenlabs",
  );
  const [genVoiceId, setGenVoiceId] = useState("");
  const [genSpace, setGenSpace] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fileLibrary.listItems(kind, {
        space: spaceFilter,
        q: query,
      });
      setItems(data.items);
      setSpaces(data.spaces);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [kind, spaceFilter, query]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Debounced search.
  useEffect(() => {
    const t = setTimeout(() => setQuery(searchInput), 300);
    return () => clearTimeout(t);
  }, [searchInput]);

  // "Open space" on the Spaces page hands over a space filter.
  useEffect(() => {
    try {
      const handed = sessionStorage.getItem(SPACE_FILTER_KEY);
      if (handed) {
        sessionStorage.removeItem(SPACE_FILTER_KEY);
        setSpaceFilter(handed);
      }
    } catch {
      /* storage unavailable — the event listener below still works */
    }
    const handler = (e: Event) => {
      const spaceId = (e as CustomEvent<string>).detail;
      if (spaceId) setSpaceFilter(spaceId);
    };
    window.addEventListener(SPACE_FILTER_EVENT, handler);
    return () => window.removeEventListener(SPACE_FILTER_EVENT, handler);
  }, []);

  const selected = useMemo(
    () => items.find((item) => item.id === selectedId) ?? null,
    [items, selectedId],
  );

  // Keep the edit fields in step with the selection — once per item,
  // so a list refresh never overwrites what is being typed. The ref
  // also covers a just-added item selected before it reaches the list.
  const syncedItemId = useRef<string | null>(null);
  useEffect(() => {
    if (!selectedId) {
      syncedItemId.current = null;
      return;
    }
    if (selected && syncedItemId.current !== selected.id) {
      syncedItemId.current = selected.id;
      setEditTitle(selected.title ?? "");
      setEditDescription(selected.description ?? "");
      setEditSpace(selected.space_id ?? "");
      setConfirmDelete(false);
    }
  }, [selected, selectedId]);

  // Preview / playback for the selected item.
  const selectedItemId = selected?.id ?? null;
  const selectedPreviewable = selected?.previewable ?? false;
  useEffect(() => {
    setPreview(null);
    setPreviewError("");
    setMediaUrl("");
    setMediaError("");
    if (!selectedItemId) return;
    let cancelled = false;
    let objectUrl = "";
    if (kind === "document") {
      if (!selectedPreviewable) return;
      setPreviewLoading(true);
      fileLibrary
        .previewItem(selectedItemId)
        .then((data) => {
          if (!cancelled) {
            setPreview({
              content: data.content ?? "",
              truncated: Boolean(data.truncated),
            });
          }
        })
        .catch((e: Error) => {
          if (!cancelled) setPreviewError(e.message);
        })
        .finally(() => {
          if (!cancelled) setPreviewLoading(false);
        });
    } else {
      setPreviewLoading(true);
      fileLibrary
        .fetchFileBlob(selectedItemId)
        .then((blob) => {
          if (cancelled) return;
          objectUrl = URL.createObjectURL(blob);
          setMediaUrl(objectUrl);
        })
        .catch((e: Error) => {
          if (!cancelled) setMediaError(e.message);
        })
        .finally(() => {
          if (!cancelled) setPreviewLoading(false);
        });
    }
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [kind, selectedItemId, selectedPreviewable]);

  // Image thumbnails.
  useEffect(() => {
    if (kind !== "image") return;
    let cancelled = false;
    const missing = items.filter((item) => !thumbCache.current.has(item.id));
    if (missing.length === 0) return;
    void Promise.allSettled(
      missing.map(async (item) => {
        const blob = await fileLibrary.fetchFileBlob(item.id);
        return { id: item.id, url: URL.createObjectURL(blob) };
      }),
    ).then((results) => {
      const fresh: Record<string, string> = {};
      for (const result of results) {
        if (result.status === "fulfilled") {
          thumbCache.current.set(result.value.id, result.value.url);
          fresh[result.value.id] = result.value.url;
        }
      }
      if (!cancelled && Object.keys(fresh).length > 0) {
        setThumbs((prev) => ({ ...prev, ...fresh }));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [kind, items]);

  // Revoke every thumbnail URL when the page goes away.
  useEffect(() => {
    const cache = thumbCache.current;
    return () => {
      for (const url of cache.values()) URL.revokeObjectURL(url);
      cache.clear();
    };
  }, []);

  const spaceName = useCallback(
    (spaceId: string | null) =>
      spaceId
        ? (spaces.find((space) => space.id === spaceId)?.name ?? "Space")
        : "Unassigned",
    [spaces],
  );

  const oversize = addFile !== null && addFile.size > MAX_UPLOAD_BYTES;

  const onPickFile = (file: File | null) => {
    setAddFile(file);
    setError("");
    if (file && !addTitle.trim()) {
      setAddTitle(file.name.replace(/\.[^.]+$/, ""));
    }
  };

  const showAdded = (item: LibraryItem | null, fallbackTitle: string) => {
    setSearchInput("");
    setQuery("");
    if (item) {
      setSpaceFilter(item.space_id ?? "unassigned");
      setSelectedId(item.id);
      setNotice(`“${item.title || fallbackTitle}” added to the library.`);
    } else {
      setNotice(`“${fallbackTitle}” added to the library.`);
    }
    void refresh();
  };

  const addItem = async () => {
    const sourcePath = addPath.trim();
    if (!sourcePath && !addFile) {
      setError(
        `Choose a ${config.singular} file, or paste the full path of one on this PC.`,
      );
      return;
    }
    if (!sourcePath && oversize && addFile) {
      setError(
        `“${addFile.name}” is ${formatBytes(addFile.size)}. Files picked here can be up to 30 MB — paste its full path below instead and LocalBotz will read it straight from disk.`,
      );
      return;
    }
    setBusy("add");
    setError("");
    try {
      const title =
        addTitle.trim() ||
        (addFile ? addFile.name.replace(/\.[^.]+$/, "") : "Untitled");
      const item = await fileLibrary.addItem({
        kind,
        title,
        description: addDescription.trim(),
        space_id: addSpace || null,
        ...(sourcePath
          ? { source_path: sourcePath }
          : {
              filename: addFile?.name,
              content_base64: addFile
                ? await fileToBase64(addFile)
                : undefined,
            }),
      });
      setShowAdd(false);
      setAddFile(null);
      setAddPath("");
      setAddTitle("");
      setAddDescription("");
      if (fileInputRef.current) fileInputRef.current.value = "";
      showAdded(item, title);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const generatePodcast = async () => {
    if (!genTitle.trim() || !genScript.trim()) {
      setError("Give the episode a title and a script first.");
      return;
    }
    setBusy("generate");
    setError("");
    setNotice("Generating the episode — this can take a little while…");
    try {
      const item = await fileLibrary.generatePodcast({
        title: genTitle.trim(),
        description: genDescription.trim(),
        script: genScript.trim(),
        voice_provider: genProvider,
        voice_id: genVoiceId.trim(),
        space_id: genSpace || null,
      });
      setShowGenerate(false);
      setGenTitle("");
      setGenDescription("");
      setGenScript("");
      showAdded(item, genTitle.trim());
    } catch (e) {
      setNotice("");
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const rename = async () => {
    if (!selected || !editTitle.trim()) return;
    setBusy("rename");
    setError("");
    try {
      await fileLibrary.renameItem(selected.id, editTitle.trim());
      setNotice(`Renamed to “${editTitle.trim()}”.`);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const saveDetails = async () => {
    if (!selected) return;
    setBusy("update");
    setError("");
    try {
      await fileLibrary.updateItem(selected.id, {
        description: editDescription.trim(),
        space_id: editSpace || null,
      });
      setNotice("Details saved.");
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const remove = async () => {
    if (!selected) return;
    setBusy("delete");
    setError("");
    try {
      await fileLibrary.deleteItem(selected.id);
      setNotice(`“${selected.title}” deleted from the library.`);
      setSelectedId(null);
      setConfirmDelete(false);
      void refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const copyPath = async (path: string) => {
    try {
      await navigator.clipboard.writeText(path);
      setNotice("Path copied.");
    } catch {
      const area = document.createElement("textarea");
      area.value = path;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
      setNotice("Path copied.");
    }
  };

  const filtering = query.trim() !== "" || spaceFilter !== "all";
  const isMarkdown =
    selected !== null &&
    ["md", "markdown"].includes(
      (selected.ext || "").replace(/^\./, "").toLowerCase(),
    );

  const spaceOptions = (
    <>
      <option value="">Unassigned</option>
      {spaces.map((space) => (
        <option key={space.id} value={space.id}>
          {space.name}
        </option>
      ))}
    </>
  );

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">
            {config.icon} {config.title}
          </h1>
          <p className="page-sub">{config.sub}</p>
        </div>
        <div className="flex gap-2">
          {kind === "podcast" && (
            <button
              className="btn-ghost"
              disabled={readOnly}
              onClick={() => {
                if (spaceFilter !== "all" && spaceFilter !== "unassigned") {
                  setGenSpace(spaceFilter);
                }
                setShowGenerate((v) => !v);
              }}
            >
              🎙 Generate from script
            </button>
          )}
          <button
            className="btn-primary"
            disabled={readOnly}
            onClick={() => {
              if (spaceFilter !== "all" && spaceFilter !== "unassigned") {
                setAddSpace(spaceFilter);
              }
              setShowAdd((v) => !v);
            }}
          >
            + Add {config.singular}
          </button>
        </div>
      </div>

      {readOnly && (
        <p className="mt-4 rounded-md bg-amber-50 px-4 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Your license is not active, so the library is read-only. You can
          still browse, preview and play everything.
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

      {showAdd && (
        <div className="card mt-4">
          <h2 className="section-title">Add {config.singular}</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="lib-add-file">
                Pick a file (up to 30 MB)
              </label>
              <input
                id="lib-add-file"
                ref={fileInputRef}
                type="file"
                accept={config.accept}
                className="input"
                disabled={readOnly}
                onChange={(e) => onPickFile(e.target.files?.[0] ?? null)}
              />
              {addFile && (
                <p
                  className={`mt-1 text-xs ${oversize ? "text-red-700 dark:text-red-300" : "text-gray-500"}`}
                >
                  {addFile.name} · {formatBytes(addFile.size)}
                  {oversize &&
                    " — too big to pick here (30 MB limit). Paste its full path on the right instead."}
                </p>
              )}
            </div>
            <div>
              <label className="label" htmlFor="lib-add-path">
                …or add by path (any size, stays on this PC)
              </label>
              <input
                id="lib-add-path"
                className="input"
                value={addPath}
                placeholder={
                  kind === "video"
                    ? "C:\\Users\\you\\Videos\\clip.mp4"
                    : "C:\\Users\\you\\Documents\\file"
                }
                disabled={readOnly}
                onChange={(e) => setAddPath(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="lib-add-title">
                Title
              </label>
              <input
                id="lib-add-title"
                className="input"
                value={addTitle}
                placeholder={`Title for this ${config.singular}`}
                disabled={readOnly}
                onChange={(e) => setAddTitle(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="lib-add-space">
                Space
              </label>
              <select
                id="lib-add-space"
                className="input"
                value={addSpace}
                disabled={readOnly}
                onChange={(e) => setAddSpace(e.target.value)}
              >
                {spaceOptions}
              </select>
            </div>
            <div className="sm:col-span-2">
              <label className="label" htmlFor="lib-add-description">
                Description
              </label>
              <textarea
                id="lib-add-description"
                className="input"
                rows={2}
                value={addDescription}
                placeholder="What is it, and what is it for?"
                disabled={readOnly}
                onChange={(e) => setAddDescription(e.target.value)}
              />
            </div>
          </div>
          <div className="mt-4 flex gap-2">
            <button
              className="btn-primary"
              disabled={readOnly || busy === "add"}
              onClick={() => void addItem()}
            >
              {busy === "add" ? "Adding…" : `Add ${config.singular}`}
            </button>
            <button className="btn-ghost" onClick={() => setShowAdd(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {kind === "podcast" && showGenerate && (
        <div className="card mt-4">
          <h2 className="section-title">Generate from script</h2>
          <p className="text-sm text-gray-500">
            The voice comes from your own ElevenLabs or ai33 account through
            its official API. Save the API key once in{" "}
            <button
              className="font-semibold text-teal-700 underline dark:text-teal-300"
              onClick={() =>
                window.dispatchEvent(
                  new CustomEvent("localbotz-open-view", {
                    detail: "videokit",
                  }),
                )
              }
            >
              Video Kit
            </button>{" "}
            — the same saved key is used here, and it is never shown back.
          </p>
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <div>
              <label className="label" htmlFor="pod-gen-title">
                Episode title
              </label>
              <input
                id="pod-gen-title"
                className="input"
                value={genTitle}
                placeholder="Episode title"
                disabled={readOnly}
                onChange={(e) => setGenTitle(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="pod-gen-space">
                Space
              </label>
              <select
                id="pod-gen-space"
                className="input"
                value={genSpace}
                disabled={readOnly}
                onChange={(e) => setGenSpace(e.target.value)}
              >
                {spaceOptions}
              </select>
            </div>
            <div className="sm:col-span-2">
              <label className="label" htmlFor="pod-gen-description">
                Description
              </label>
              <input
                id="pod-gen-description"
                className="input"
                value={genDescription}
                placeholder="One line about this episode"
                disabled={readOnly}
                onChange={(e) => setGenDescription(e.target.value)}
              />
            </div>
            <div className="sm:col-span-2">
              <label className="label" htmlFor="pod-gen-script">
                Script
              </label>
              <textarea
                id="pod-gen-script"
                className="input"
                rows={8}
                value={genScript}
                placeholder="Write the words the voice should speak…"
                disabled={readOnly}
                onChange={(e) => setGenScript(e.target.value)}
              />
            </div>
            <div>
              <label className="label" htmlFor="pod-gen-provider">
                Voice provider
              </label>
              <select
                id="pod-gen-provider"
                className="input"
                value={genProvider}
                disabled={readOnly}
                onChange={(e) =>
                  setGenProvider(e.target.value as "elevenlabs" | "ai33")
                }
              >
                <option value="elevenlabs">ElevenLabs</option>
                <option value="ai33">ai33</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="pod-gen-voice">
                Voice ID
              </label>
              <input
                id="pod-gen-voice"
                className="input"
                value={genVoiceId}
                placeholder="voice id from the provider"
                disabled={readOnly}
                onChange={(e) => setGenVoiceId(e.target.value)}
              />
            </div>
          </div>
          <div className="mt-4 flex gap-2">
            <button
              className="btn-primary"
              disabled={readOnly || busy === "generate"}
              onClick={() => void generatePodcast()}
            >
              {busy === "generate" ? "Generating…" : "Generate episode"}
            </button>
            <button
              className="btn-ghost"
              onClick={() => setShowGenerate(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        <input
          className="input min-w-52 flex-1"
          value={searchInput}
          placeholder={`Search ${config.plural}…`}
          aria-label={`Search ${config.plural}`}
          onChange={(e) => setSearchInput(e.target.value)}
        />
        <select
          className="input !w-auto"
          value={spaceFilter}
          aria-label="Filter by space"
          onChange={(e) => setSpaceFilter(e.target.value)}
        >
          <option value="all">All spaces</option>
          <option value="unassigned">Unassigned</option>
          {spaces.map((space) => (
            <option key={space.id} value={space.id}>
              {space.name}
            </option>
          ))}
        </select>
      </div>

      <div className="mt-4 grid items-start gap-4 lg:grid-cols-[1fr_380px]">
        <div>
          {loading && items.length === 0 ? (
            <p className="text-sm text-gray-500">
              Loading {config.plural}…
            </p>
          ) : items.length === 0 && !error ? (
            <div className="card text-center">
              <div className="text-4xl">{config.icon}</div>
              <h2 className="section-title mt-2">
                {filtering
                  ? `No ${config.plural} match`
                  : config.emptyTitle}
              </h2>
              <p className="mx-auto max-w-md text-sm text-gray-500">
                {filtering
                  ? "Try a different search, or choose All spaces."
                  : config.emptyText}
              </p>
              {!filtering && (
                <button
                  className="btn-primary mt-4"
                  disabled={readOnly}
                  onClick={() =>
                    kind === "podcast"
                      ? setShowGenerate(true)
                      : setShowAdd(true)
                  }
                >
                  {kind === "podcast"
                    ? "🎙 Generate from script"
                    : `+ Add ${config.singular}`}
                </button>
              )}
            </div>
          ) : kind === "image" ? (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {items.map((item) => (
                <button
                  key={item.id}
                  className={`card !p-2 text-left ${selectedId === item.id ? "ring-2 ring-teal-600" : ""}`}
                  onClick={() => setSelectedId(item.id)}
                >
                  {thumbs[item.id] ? (
                    <img
                      src={thumbs[item.id]}
                      alt={item.title}
                      className="aspect-video w-full rounded-md object-cover"
                    />
                  ) : (
                    <div className="flex aspect-video w-full items-center justify-center rounded-md bg-gray-100 text-3xl dark:bg-slate-800">
                      🖼
                    </div>
                  )}
                  <div className="mt-2 truncate text-sm font-semibold">
                    {item.title}
                  </div>
                  <div className="truncate text-xs text-gray-500">
                    {spaceName(item.space_id)} · {formatBytes(item.size)}
                  </div>
                </button>
              ))}
            </div>
          ) : (
            <div className="card !p-2">
              {items.map((item) => {
                const duration = formatDuration(item.duration_sec);
                return (
                  <button
                    key={item.id}
                    className={`flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left hover:bg-gray-50 dark:hover:bg-slate-800 ${selectedId === item.id ? "bg-teal-50 dark:bg-teal-950" : ""}`}
                    onClick={() => setSelectedId(item.id)}
                  >
                    <span className="text-2xl">{config.icon}</span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-semibold">
                        {item.title}
                      </span>
                      <span className="block truncate text-xs text-gray-500">
                        {item.description || item.filename}
                      </span>
                      <span className="block text-xs text-gray-500">
                        {spaceName(item.space_id)} · {formatBytes(item.size)}
                        {duration ? ` · ${duration}` : ""}
                        {item.created_at
                          ? ` · ${formatItemDate(item.created_at)}`
                          : ""}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          {items.length > 0 && (
            <p className="mt-2 text-xs text-gray-500">
              {items.length} {items.length === 1 ? config.singular : config.plural}
              {loading ? " · refreshing…" : ""}
            </p>
          )}
        </div>

        <div className="card">
          {!selected ? (
            <div className="text-center">
              <div className="text-4xl">{config.icon}</div>
              <h2 className="section-title mt-2">
                Select a {config.singular}
              </h2>
              <p className="text-sm text-gray-500">
                {kind === "document"
                  ? "Its preview, path and details will show here."
                  : kind === "image"
                    ? "The full image, path and details will show here."
                    : "Press play here, and see its path and details."}
              </p>
            </div>
          ) : (
            <>
              <h2 className="section-title !mb-1">{selected.title}</h2>
              <p className="text-xs text-gray-500">
                {selected.filename} · {formatBytes(selected.size)}
                {formatDuration(selected.duration_sec)
                  ? ` · ${formatDuration(selected.duration_sec)}`
                  : ""}
                {selected.created_at
                  ? ` · ${formatItemDate(selected.created_at)}`
                  : ""}
              </p>
              <p className="mt-1 text-xs text-gray-500">
                {spaceName(selected.space_id)} ·{" "}
                {selected.owned
                  ? "Stored in your LocalBotz library"
                  : "Linked from disk"}
                {selected.source ? ` · Source: ${selected.source}` : ""}
              </p>

              <div className="mt-3">
                {previewLoading && (
                  <p className="text-sm text-gray-500">
                    {kind === "document" ? "Loading preview…" : "Loading…"}
                  </p>
                )}
                {previewError && (
                  <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
                    {previewError}
                  </p>
                )}
                {mediaError && (
                  <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
                    {mediaError}
                  </p>
                )}
                {kind === "document" &&
                  !previewLoading &&
                  !previewError &&
                  (preview ? (
                    <div className="max-h-96 overflow-y-auto rounded-md border border-gray-200 p-3 dark:border-slate-700">
                      {isMarkdown ? (
                        <Markdown text={preview.content} />
                      ) : (
                        <pre className="font-mono text-xs whitespace-pre-wrap">
                          {preview.content}
                        </pre>
                      )}
                      {preview.truncated && (
                        <p className="mt-3 text-xs text-gray-500">
                          Preview shortened — open the file itself for the
                          rest.
                        </p>
                      )}
                    </div>
                  ) : (
                    !selected.previewable && (
                      <p className="rounded-md bg-gray-50 px-3 py-2 text-sm text-gray-500 dark:bg-slate-800">
                        No preview for this file type. Its path is below —
                        copy it to open the file in its own app.
                      </p>
                    )
                  ))}
                {kind === "image" && mediaUrl && (
                  <img
                    src={mediaUrl}
                    alt={selected.title}
                    className="max-h-96 w-full rounded-md object-contain"
                  />
                )}
                {kind === "video" && mediaUrl && (
                  <video
                    src={mediaUrl}
                    controls
                    className="max-h-96 w-full rounded-md bg-black"
                  />
                )}
                {kind === "podcast" && mediaUrl && (
                  <audio src={mediaUrl} controls className="w-full" />
                )}
                {mediaUrl && kind !== "document" && (
                  <a
                    href={mediaUrl}
                    download={selected.filename || selected.title}
                    className="mt-2 inline-block text-sm font-semibold text-teal-700 underline dark:text-teal-300"
                  >
                    Download a copy
                  </a>
                )}
              </div>

              <div className="mt-4">
                <label className="label" htmlFor="lib-item-path">
                  Path on this PC
                </label>
                <div className="flex gap-2">
                  <input
                    id="lib-item-path"
                    className="input font-mono !text-xs"
                    value={selected.path ?? ""}
                    readOnly
                  />
                  <button
                    className="btn-ghost shrink-0 text-sm"
                    disabled={!selected.path}
                    onClick={() => void copyPath(selected.path)}
                  >
                    Copy path
                  </button>
                </div>
              </div>

              <div className="mt-4 border-t border-gray-200 pt-4 dark:border-slate-700">
                <label className="label" htmlFor="lib-item-title">
                  Title
                </label>
                <div className="flex gap-2">
                  <input
                    id="lib-item-title"
                    className="input"
                    value={editTitle}
                    disabled={readOnly}
                    onChange={(e) => setEditTitle(e.target.value)}
                  />
                  <button
                    className="btn-ghost shrink-0 text-sm"
                    disabled={
                      readOnly ||
                      busy === "rename" ||
                      !editTitle.trim() ||
                      editTitle.trim() === selected.title
                    }
                    onClick={() => void rename()}
                  >
                    {busy === "rename" ? "Renaming…" : "Rename"}
                  </button>
                </div>
                <label className="label mt-3" htmlFor="lib-item-description">
                  Description
                </label>
                <textarea
                  id="lib-item-description"
                  className="input"
                  rows={2}
                  value={editDescription}
                  disabled={readOnly}
                  onChange={(e) => setEditDescription(e.target.value)}
                />
                <label className="label mt-3" htmlFor="lib-item-space">
                  Space
                </label>
                <select
                  id="lib-item-space"
                  className="input"
                  value={editSpace}
                  disabled={readOnly}
                  onChange={(e) => setEditSpace(e.target.value)}
                >
                  {spaceOptions}
                </select>
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    className="btn-primary text-sm"
                    disabled={readOnly || busy === "update"}
                    onClick={() => void saveDetails()}
                  >
                    {busy === "update" ? "Saving…" : "Save details"}
                  </button>
                  {confirmDelete ? (
                    <>
                      <button
                        className="btn-ghost text-sm !border-red-300 text-red-700 dark:text-red-300"
                        disabled={readOnly || busy === "delete"}
                        onClick={() => void remove()}
                      >
                        {busy === "delete" ? "Deleting…" : "Confirm delete"}
                      </button>
                      <button
                        className="btn-ghost text-sm"
                        onClick={() => setConfirmDelete(false)}
                      >
                        Keep
                      </button>
                    </>
                  ) : (
                    <button
                      className="btn-ghost text-sm"
                      disabled={readOnly}
                      onClick={() => setConfirmDelete(true)}
                    >
                      Delete
                    </button>
                  )}
                </div>
                {confirmDelete && (
                  <p className="mt-2 text-xs text-red-700 dark:text-red-300">
                    Delete “{selected.title}” from the library?
                    {selected.owned
                      ? " The stored file goes with it."
                      : " The original file on disk is not touched."}
                  </p>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
