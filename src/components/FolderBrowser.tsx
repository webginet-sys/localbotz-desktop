import { useEffect, useState } from "react";
import { sidecar } from "../lib/sidecar";

/** In-app folder browser: lists subdirectories through the sidecar
 * (localhost only, directories only — never files). Works the same
 * in the browser preview and in the Tauri app; the native OS dialog
 * is a later polish item. */
export default function FolderBrowser({
  initialPath,
  onPick,
  onClose,
}: {
  initialPath: string;
  onPick: (path: string) => void;
  onClose: () => void;
}) {
  const [path, setPath] = useState(initialPath);
  const [dirs, setDirs] = useState<string[]>([]);
  const [parent, setParent] = useState("");
  const [home, setHome] = useState("");
  const [typed, setTyped] = useState(initialPath);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    sidecar
      .listDirs(path || undefined)
      .then((data) => {
        if (cancelled) return;
        setPath(data.path);
        setTyped(data.path);
        setDirs(data.dirs);
        setParent(data.parent);
        setHome(data.home);
        setError("");
      })
      .catch((e: Error) => {
        if (!cancelled) setError(e.message);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);

  return (
    <div
      className="fixed inset-0 z-40 flex items-start justify-center bg-black/40 p-8"
      onClick={onClose}
    >
      <div
        className="card w-full max-w-xl !p-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold">Choose a workspace folder</h2>
          <button className="btn-ghost !py-1" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>
        <div className="mt-3 flex gap-2">
          <input
            className="input"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") setPath(typed);
            }}
            aria-label="Folder path"
          />
          <button className="btn-ghost shrink-0" onClick={() => setPath(typed)}>
            Go
          </button>
          <button className="btn-ghost shrink-0" onClick={() => setPath(home)}>
            Home
          </button>
        </div>
        {error && <p className="mt-2 text-sm text-red-700">{error}</p>}
        <ul className="mt-3 max-h-72 overflow-y-auto rounded-md border border-gray-200 dark:border-slate-700">
          {parent && parent !== path && (
            <li>
              <button
                className="w-full px-3 py-1.5 text-left text-sm hover:bg-teal-50 dark:hover:bg-teal-950"
                onClick={() => setPath(parent)}
              >
                ↑ .. (parent folder)
              </button>
            </li>
          )}
          {dirs.map((d) => (
            <li key={d}>
              <button
                className="w-full px-3 py-1.5 text-left text-sm hover:bg-teal-50 dark:hover:bg-teal-950"
                onClick={() => setPath(`${path.replace(/[/\\]$/, "")}/${d}`)}
              >
                📁 {d}
              </button>
            </li>
          ))}
          {dirs.length === 0 && !error && (
            <li className="px-3 py-2 text-sm text-gray-500">
              No subfolders here.
            </li>
          )}
        </ul>
        <div className="mt-3 flex justify-end gap-2">
          <button className="btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn-primary" onClick={() => onPick(path)}>
            Use this folder
          </button>
        </div>
      </div>
    </div>
  );
}
