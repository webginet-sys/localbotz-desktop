import { useEffect, useState } from "react";
import { CardRow, Page } from "./common";
import { sidecar } from "../../lib/sidecar";

type StorageInfo = Awaited<ReturnType<typeof sidecar.storage>>;

const gb = (bytes: number) => `${(bytes / 1024 ** 3).toFixed(2)} GB`;

/** Settings > Storage: disk, app data and downloaded models. */
export default function Storage() {
  const [info, setInfo] = useState<StorageInfo | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = () => {
    sidecar
      .storage()
      .then(setInfo)
      .catch((e: Error) => setError(e.message));
  };
  useEffect(refresh, []);

  const usedPct = info
    ? Math.min(100, ((info.disk_total_bytes - info.disk_free_bytes) / info.disk_total_bytes) * 100)
    : 0;

  return (
    <Page title="Storage">
      {error && (
        <p className="text-sm text-red-700">
          Could not read storage: {error}{" "}
          <button className="underline" onClick={refresh}>Retry</button>
        </p>
      )}
      {!info && !error && <p className="text-sm text-gray-500">Measuring disk use…</p>}
      {info && (
        <>
          <div className="card">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div>
                <h2 className="text-base font-bold">This computer</h2>
                <p className="mt-1 text-sm text-gray-500">
                  {gb(info.disk_free_bytes)} free of {gb(info.disk_total_bytes)}
                </p>
              </div>
              <div className="text-right">
                <div className="text-xs text-gray-500">Free disk</div>
                <div className="text-xl font-bold">{gb(info.disk_free_bytes)}</div>
              </div>
            </div>
            <div className="mt-3 h-2 w-full overflow-hidden rounded bg-gray-100 dark:bg-slate-800">
              <div className="h-full bg-teal-600" style={{ width: `${usedPct}%` }} />
            </div>
            <div className="mt-2 flex flex-wrap gap-4 text-xs text-gray-500">
              <span>LocalBotz data {gb(info.data_bytes)}</span>
              <span>Downloaded models {gb(info.models_bytes)}</span>
              <span className="ml-auto">{Math.round(usedPct)}% of disk used</span>
            </div>
          </div>

          <div className="card space-y-1">
            <CardRow
              label="App data folder"
              hint={info.data_dir}
              control={
                <button
                  className="btn-ghost !py-1 text-sm"
                  onClick={() =>
                    sidecar.openDataDir()
                      .then(() => setNotice("Opened the app data folder."))
                      .catch((e: Error) => setNotice(e.message))
                  }
                >
                  Open folder
                </button>
              }
            />
            <div className="border-t border-gray-100 dark:border-slate-800">
              <CardRow
                label="Models folder"
                hint={info.models_dir}
                control={<span className="text-sm font-medium">{gb(info.models_bytes)}</span>}
              />
            </div>
            {info.folders.map((f) => (
              <div key={f} className="border-t border-gray-100 dark:border-slate-800">
                <CardRow label="Imported model folder" hint={f} control={<span />} />
              </div>
            ))}
            {notice && <p className="pt-2 text-sm text-teal-700 dark:text-teal-300">{notice}</p>}
          </div>

          <div className="card">
            <h2 className="section-title">
              Downloaded models ({info.downloaded.length})
            </h2>
            {info.downloaded.length === 0 ? (
              <p className="text-sm text-gray-500">
                No models downloaded yet. Open Models → Explore to add one
                that fits this machine.
              </p>
            ) : (
              <div className="space-y-1">
                {info.downloaded.map((m) => (
                  <div
                    key={m.id}
                    className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 py-2 first:border-t-0 dark:border-slate-800"
                  >
                    <div>
                      <span className="text-sm font-medium">{m.name}</span>
                      <span className="ml-2 text-xs text-gray-500">
                        {m.quant ?? ""}{m.loaded ? " · loaded" : ""}
                      </span>
                    </div>
                    <span className="text-sm">
                      {m.installed_gb != null ? `${m.installed_gb} GB` : "—"}
                    </span>
                  </div>
                ))}
              </div>
            )}
            <p className="mt-3 text-xs text-gray-500">
              Delete or unload models from the Models page. Deleting frees
              the space shown here.
            </p>
          </div>
        </>
      )}
    </Page>
  );
}
