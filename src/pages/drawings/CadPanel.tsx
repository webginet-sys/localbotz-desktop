/**
 * CAD panel for the Drawings studio: DXF/DWG import and export.
 *
 * Honest about DWG: DXF is built in, but DWG (AutoCAD's closed
 * format) only works when a separate converter program is installed
 * on this machine. The status card says which is true, links to
 * where a converter can be downloaded, and the DWG export button
 * stays disabled — with the reason shown — until one is found.
 *
 * Import is two steps on purpose: pick a file, see what is in it
 * (entities, layers, size), then press "Open in canvas". Nothing
 * touches the current drawing before that.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  cadPlainError,
  downloadCadExport,
  exportCad,
  getCadStatus,
  importCadFile,
  type CadFormat,
  type CadImportResult,
  type CadLayer,
  type CadShape,
  type CadStatus,
} from "../../lib/cad";
import { formatBytes } from "../../lib/fileLibrary";

export interface CadPanelProps {
  shapes: CadShape[];
  layers: CadLayer[];
  title: string;
  readOnly: boolean;
  onImportShapes: (shapes: CadShape[], layers: CadLayer[]) => void;
  onNotice: (msg: string) => void;
}

const muted = { color: "var(--muted)" } as const;

function fmtNum(n: number): string {
  if (!Number.isFinite(n)) return "—";
  const rounded = Math.round(n * 100) / 100;
  return Number.isInteger(rounded)
    ? rounded.toLocaleString()
    : rounded.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

export default function CadPanel({
  shapes,
  layers,
  title,
  readOnly,
  onImportShapes,
  onNotice,
}: CadPanelProps) {
  const [status, setStatus] = useState<CadStatus | null>(null);
  const [checking, setChecking] = useState(true);
  const [statusError, setStatusError] = useState("");
  const [importing, setImporting] = useState(false);
  const [exporting, setExporting] = useState<CadFormat | null>(null);
  const [preview, setPreview] = useState<{
    result: CadImportResult;
    size: number;
  } | null>(null);
  const [error, setError] = useState("");
  const fileRef = useRef<HTMLInputElement | null>(null);

  const checkStatus = useCallback(async () => {
    setChecking(true);
    setStatusError("");
    try {
      setStatus(await getCadStatus());
    } catch (e) {
      setStatus(null);
      setStatusError(
        cadPlainError(
          e,
          "LocalBotz could not check whether a DWG converter is installed.",
        ),
      );
    } finally {
      setChecking(false);
    }
  }, []);

  useEffect(() => {
    void checkStatus();
  }, [checkStatus]);

  const dwgReady = status?.available === true;
  const dwgReason = checking
    ? "Checking whether a DWG converter is installed…"
    : statusError
      ? "DWG export is off until LocalBotz can check for a converter (see above). DXF export still works."
      : !dwgReady
        ? "DWG export needs a converter program installed on this computer (see above). DXF export works without one."
        : "";
  const emptyReason =
    shapes.length === 0
      ? "Add something to the canvas first — there is nothing to export yet."
      : "";

  const onPickFile = async (file: File | undefined) => {
    if (!file) return;
    setError("");
    setPreview(null);
    setImporting(true);
    try {
      const result = await importCadFile(file);
      setPreview({ result, size: file.size });
      if (result.shapes.length === 0)
        setError(
          "That file opened, but no shapes LocalBotz can draw were found in it. " +
            "It may contain only blocks, images or 3D objects. Try exporting it as DXF from your CAD program.",
        );
    } catch (e) {
      setError(
        cadPlainError(e, "That CAD file could not be imported. Nothing was changed."),
      );
    } finally {
      setImporting(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const openInCanvas = () => {
    if (!preview || readOnly) return;
    const { result } = preview;
    onImportShapes(result.shapes, result.layers);
    onNotice(
      `Opened “${result.filename}” in the canvas: ` +
        `${result.shapes.length} shape${result.shapes.length === 1 ? "" : "s"} ` +
        `on ${result.layers.length} layer${result.layers.length === 1 ? "" : "s"}.`,
    );
    setPreview(null);
    setError("");
  };

  const doExport = async (format: CadFormat) => {
    setError("");
    setExporting(format);
    try {
      const result = await exportCad({ shapes, layers, title, format });
      downloadCadExport(result, format);
      onNotice(
        `Downloaded “${result.filename}” (${format.toUpperCase()}). ` +
          "It opens in AutoCAD and most other CAD programs.",
      );
    } catch (e) {
      setError(
        cadPlainError(
          e,
          `The ${format.toUpperCase()} export did not work, so nothing was downloaded.`,
        ),
      );
    } finally {
      setExporting(null);
    }
  };

  const bounds = preview?.result.stats.bounds ?? null;

  return (
    <section className="card" aria-label="CAD import and export">
      <h3 className="section-title">CAD files (DXF / DWG)</h3>

      {/* Converter status */}
      <div
        className="rounded-md border p-3 text-sm"
        style={{ borderColor: "var(--border)" }}
        aria-live="polite"
      >
        <div className="flex flex-wrap items-center gap-2">
          <strong>DWG converter</strong>
          {checking ? (
            <span className="pill">Checking…</span>
          ) : statusError ? (
            <span className="pill bad">Could not check</span>
          ) : dwgReady ? (
            <span className="pill">Found — DWG enabled</span>
          ) : (
            <span className="pill warn">Not installed</span>
          )}
          <button
            type="button"
            className="btn-ghost ml-auto text-xs"
            onClick={() => void checkStatus()}
            disabled={checking}
          >
            {checking ? "Checking…" : "Check again"}
          </button>
        </div>

        <p className="mt-2" style={muted}>
          DXF import and export are built in and always work. DWG is
          AutoCAD&apos;s closed format and LocalBotz does not bundle a
          converter for it, so DWG only works when a separate converter
          program is installed on this computer.
        </p>
        {status?.message && <p className="mt-2">{status.message}</p>}
        {statusError && (
          <p className="mt-2 text-red-600" role="alert">
            {statusError}
          </p>
        )}

        {status && status.tools.length > 0 && (
          <ul className="mt-2 space-y-1">
            {status.tools.map((tool) => (
              <li key={tool.name} className="flex flex-wrap items-center gap-2">
                <span>{tool.name}</span>
                {tool.available === true ? (
                  <span className="pill">Installed</span>
                ) : tool.available === false ? (
                  <span className="pill warn">Not found</span>
                ) : (
                  <span className="pill">Unknown</span>
                )}
                {tool.detail && (
                  <span className="text-xs" style={muted}>
                    {tool.detail}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}

        {status && !dwgReady && status.downloadLinks.length > 0 && (
          <p className="mt-2">
            Get a free converter:{" "}
            {status.downloadLinks.map((link, i) => (
              <span key={link.url}>
                {i > 0 && " · "}
                <a
                  className="underline"
                  href={link.url}
                  target="_blank"
                  rel="noreferrer"
                >
                  {link.label}
                </a>
              </span>
            ))}
            . Install it, then press “Check again”.
          </p>
        )}
      </div>

      {/* Import */}
      <div className="mt-4">
        <h4 className="text-sm font-semibold">Import a CAD file</h4>
        <p className="mt-1 text-sm" style={muted}>
          Choose a .dxf file, or a .dwg file if a converter is installed.
          You will see what is inside before anything is put on the canvas.
        </p>
        <input
          ref={fileRef}
          type="file"
          accept=".dxf,.dwg"
          className="hidden"
          aria-label="Choose a DXF or DWG file to import"
          disabled={readOnly || importing}
          onChange={(e) => void onPickFile(e.target.files?.[0])}
        />
        <button
          type="button"
          className="btn-ghost mt-2 text-sm"
          disabled={readOnly || importing}
          aria-describedby={readOnly ? "cad-import-readonly" : undefined}
          onClick={() => fileRef.current?.click()}
        >
          {importing ? "Reading file…" : "Choose DXF / DWG file…"}
        </button>
        {readOnly && (
          <p id="cad-import-readonly" className="mt-1 text-xs" style={muted}>
            Import is off while LocalBotz is read-only. Export below still works.
          </p>
        )}

        {preview && (
          <div
            className="mt-3 rounded-md border p-3 text-sm"
            style={{ borderColor: "var(--border)" }}
            aria-live="polite"
          >
            <div className="flex flex-wrap items-center gap-2">
              <strong className="break-all">{preview.result.filename}</strong>
              <span className="pill">
                {preview.result.format.toUpperCase()}
              </span>
              <span style={muted}>{formatBytes(preview.size)}</span>
            </div>
            <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4">
              <div>
                <dt style={muted}>Entities in file</dt>
                <dd className="font-semibold">
                  {fmtNum(preview.result.stats.entities)}
                </dd>
              </div>
              <div>
                <dt style={muted}>Shapes to draw</dt>
                <dd className="font-semibold">
                  {fmtNum(preview.result.shapes.length)}
                </dd>
              </div>
              <div>
                <dt style={muted}>Layers</dt>
                <dd className="font-semibold">
                  {fmtNum(preview.result.stats.layers)}
                </dd>
              </div>
              <div>
                <dt style={muted}>Drawing size</dt>
                <dd className="font-semibold">
                  {bounds
                    ? `${fmtNum(bounds.width)} × ${fmtNum(bounds.height)}`
                    : "—"}
                </dd>
              </div>
            </dl>
            {bounds && (
              <p className="mt-1 text-xs" style={muted}>
                Extents: ({fmtNum(bounds.minX)}, {fmtNum(bounds.minY)}) to (
                {fmtNum(bounds.maxX)}, {fmtNum(bounds.maxY)}) in the
                file&apos;s own units.
              </p>
            )}
            {preview.result.layers.length > 0 && (
              <p className="mt-1 text-xs" style={muted}>
                Layers:{" "}
                {preview.result.layers
                  .slice(0, 12)
                  .map((l) => l.name)
                  .join(", ")}
                {preview.result.layers.length > 12 &&
                  `, and ${preview.result.layers.length - 12} more`}
              </p>
            )}
            <p className="mt-2 text-xs" style={muted}>
              Save your current drawing first if you want to keep it, then
              open the imported shapes in the canvas.
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-primary text-sm"
                disabled={readOnly || preview.result.shapes.length === 0}
                onClick={openInCanvas}
              >
                Open in canvas
              </button>
              <button
                type="button"
                className="btn-ghost text-sm"
                onClick={() => {
                  setPreview(null);
                  setError("");
                }}
              >
                Discard
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Export */}
      <div className="mt-4">
        <h4 className="text-sm font-semibold">Export this drawing</h4>
        <p className="mt-1 text-sm" style={muted}>
          {shapes.length} shape{shapes.length === 1 ? "" : "s"} on{" "}
          {layers.length} layer{layers.length === 1 ? "" : "s"} will be
          saved as a CAD file in your Downloads folder.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            type="button"
            className="btn-primary text-sm"
            disabled={exporting !== null || shapes.length === 0}
            aria-describedby={emptyReason ? "cad-export-empty" : undefined}
            onClick={() => void doExport("dxf")}
          >
            {exporting === "dxf" ? "Exporting DXF…" : "Export DXF"}
          </button>
          <button
            type="button"
            className="btn-ghost text-sm"
            disabled={
              exporting !== null || shapes.length === 0 || !dwgReady
            }
            aria-describedby={
              emptyReason
                ? "cad-export-empty"
                : dwgReason
                  ? "cad-dwg-reason"
                  : undefined
            }
            title={!dwgReady ? dwgReason : undefined}
            onClick={() => void doExport("dwg")}
          >
            {exporting === "dwg" ? "Exporting DWG…" : "Export DWG"}
          </button>
        </div>
        {emptyReason && (
          <p id="cad-export-empty" className="mt-1 text-xs" style={muted}>
            {emptyReason}
          </p>
        )}
        {!emptyReason && dwgReason && (
          <p id="cad-dwg-reason" className="mt-1 text-xs" style={muted}>
            {dwgReason}
          </p>
        )}
      </div>

      {error && (
        <p className="mt-3 text-sm text-red-600" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
