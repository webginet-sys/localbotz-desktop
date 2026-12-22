/**
 * CAD (DXF / DWG) client for the Drawings studio — sidecar routes
 * under /library/drawings/cad.
 *
 * DXF is an open text format, so the sidecar reads and writes it
 * itself. DWG is AutoCAD's closed binary format: LocalBotz does not
 * bundle a DWG converter, so DWG import/export only works when the
 * user has installed a converter (e.g. ODA File Converter or
 * LibreDWG) on this machine and the sidecar can find it. The status
 * route says honestly whether that is the case, and where to get a
 * converter — the UI must never promise DWG without it.
 *
 * Responses are normalised here (wrapped/bare, camelCase/snake_case,
 * string-or-object lists) so the panel can rely on one shape.
 * Webginet Team original.
 */
import { request } from "./sidecar";
import { fileToBase64, MAX_UPLOAD_BYTES } from "./fileLibrary";
import {
  defaultLayers,
  elementBounds,
  newElement,
  uid,
  type DrawingElement,
  type DrawingLayer,
  type ElementType,
} from "./drawings";

/** Canvas shapes/layers, as the Drawings page already uses them. */
export type CadShape = DrawingElement;
export type CadLayer = DrawingLayer;

export type CadFormat = "dxf" | "dwg";

export interface CadToolInfo {
  name: string;
  /** null = the sidecar named the tool but did not say if it works. */
  available: boolean | null;
  detail: string;
}

export interface CadDownloadLink {
  label: string;
  url: string;
}

export interface CadStatus {
  /** True only when a DWG converter was found on this machine. */
  available: boolean;
  tools: CadToolInfo[];
  message: string;
  downloadLinks: CadDownloadLink[];
}

export interface CadBounds {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
  width: number;
  height: number;
}

export interface CadImportStats {
  entities: number;
  layers: number;
  bounds: CadBounds | null;
}

export interface CadImportResult {
  format: CadFormat | string;
  filename: string;
  stats: CadImportStats;
  shapes: CadShape[];
  layers: CadLayer[];
}

export interface CadExportResult {
  filename: string;
  /** Text content (DXF). */
  content?: string;
  /** Base64 content (DWG, or DXF if the sidecar prefers). */
  contentBase64?: string;
}

const BASE = "/library/drawings/cad";

/* ------------------------------------------------------------------ */
/* Small normalisation helpers                                         */
/* ------------------------------------------------------------------ */

type Rec = Record<string, unknown>;
const rec = (v: unknown): Rec =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Rec) : {};
const str = (v: unknown, fallback = "") =>
  typeof v === "string" ? v : v == null ? fallback : String(v);
const numOrNull = (v: unknown): number | null => {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
};
const num = (v: unknown, fallback = 0) => numOrNull(v) ?? fallback;
const list = (v: unknown, ...keys: string[]): unknown[] => {
  if (Array.isArray(v)) return v;
  const o = rec(v);
  for (const k of keys) if (Array.isArray(o[k])) return o[k] as unknown[];
  return [];
};

/* ------------------------------------------------------------------ */
/* Status                                                              */
/* ------------------------------------------------------------------ */

function normaliseTools(raw: unknown): CadToolInfo[] {
  const fromObject = (name: string, v: unknown): CadToolInfo => {
    if (typeof v === "boolean") return { name, available: v, detail: "" };
    if (typeof v === "string") return { name, available: null, detail: v };
    const o = rec(v);
    const flag = o.available ?? o.installed ?? o.found ?? o.ok;
    return {
      name: str(o.name || o.label || o.id, name),
      available: typeof flag === "boolean" ? flag : null,
      detail: str(o.detail || o.version || o.path || o.message),
    };
  };
  if (Array.isArray(raw))
    return raw.map((t) =>
      typeof t === "string"
        ? { name: t, available: null, detail: "" }
        : fromObject(str(rec(t).name || rec(t).label || rec(t).id, "Converter"), t),
    );
  return Object.entries(rec(raw)).map(([name, v]) => fromObject(name, v));
}

function normaliseLinks(raw: unknown): CadDownloadLink[] {
  const keep = (label: string, url: string): CadDownloadLink | null =>
    /^https?:\/\//i.test(url.trim())
      ? { label: label.trim() || url.trim(), url: url.trim() }
      : null;
  const out: (CadDownloadLink | null)[] = Array.isArray(raw)
    ? raw.map((l) => {
        if (typeof l === "string") return keep(l, l);
        const o = rec(l);
        return keep(
          str(o.label || o.name || o.title),
          str(o.url || o.href || o.link),
        );
      })
    : Object.entries(rec(raw)).map(([label, url]) => keep(label, str(url)));
  return out.filter((l): l is CadDownloadLink => l !== null);
}

export async function getCadStatus(): Promise<CadStatus> {
  const r = rec(await request<unknown>("GET", BASE));
  const o = rec(r.status ?? r.cad ?? r);
  const tools = normaliseTools(o.tools ?? o.converters);
  const flag = o.available ?? o.dwg_available ?? o.converter_available;
  return {
    available:
      typeof flag === "boolean"
        ? flag
        : tools.some((t) => t.available === true),
    tools,
    message: str(o.message || o.detail || o.note),
    downloadLinks: normaliseLinks(o.download_links ?? o.downloadLinks ?? o.links),
  };
}

/* ------------------------------------------------------------------ */
/* Import                                                              */
/* ------------------------------------------------------------------ */

function normaliseLayers(raw: unknown): CadLayer[] {
  return list(raw, "layers").map((l, i) => {
    if (typeof l === "string")
      return { id: uid("layer"), name: l, visible: true, locked: false };
    const o = rec(l);
    return {
      id: str(o.id) || uid("layer"),
      name: str(o.name || o.label, `Layer ${i + 1}`),
      visible: o.visible !== false,
      locked: Boolean(o.locked),
    };
  });
}

const ELEMENT_TYPES: ElementType[] = [
  "line", "rectangle", "circle", "polygon", "text",
  "freehand", "dimension", "symbol",
];
const TYPE_ALIASES: Record<string, ElementType> = {
  rect: "rectangle", ellipse: "circle", oval: "circle", arc: "circle",
  polyline: "polygon", lwpolyline: "polygon", path: "freehand",
  spline: "freehand", mtext: "text", label: "text",
  measure: "dimension", block: "symbol", insert: "symbol", icon: "symbol",
};

function normaliseShape(
  raw: unknown,
  layerIdFor: (ref: string) => string,
): CadShape {
  const o = rec(raw);
  const t = str(o.type || o.kind || o.entity, "line").toLowerCase();
  const type = ELEMENT_TYPES.includes(t as ElementType)
    ? (t as ElementType)
    : TYPE_ALIASES[t] ?? "line";
  const points = list(o.points, "vertices").map((p) => {
    if (Array.isArray(p)) return { x: num(p[0]), y: num(p[1]) };
    const q = rec(p);
    return { x: num(q.x), y: num(q.y) };
  });
  return newElement({
    id: str(o.id) || uid("el"),
    type,
    layerId: layerIdFor(str(o.layerId || o.layer_id || o.layer)),
    x: num(o.x), y: num(o.y),
    x2: num(o.x2, num(o.x)), y2: num(o.y2, num(o.y)),
    w: num(o.w ?? o.width, 80), h: num(o.h ?? o.height, 60),
    points,
    text: str(o.text),
    label: str(o.label || o.name),
    symbol: str(o.symbol || o.symbol_id),
    stroke: str(o.stroke || o.color, "#2563eb"),
    fill: str(o.fill, "none"),
    strokeWidth: num(o.strokeWidth ?? o.stroke_width, 2),
    fontSize: num(o.fontSize ?? o.font_size, 16),
    rotation: num(o.rotation ?? o.angle),
    fovAngle: num(o.fovAngle ?? o.fov_angle, 80),
    fovRange: num(o.fovRange ?? o.fov_range, 150),
  });
}

function parseBounds(raw: unknown): CadBounds | null {
  const make = (
    minX: number | null, minY: number | null,
    maxX: number | null, maxY: number | null,
  ): CadBounds | null =>
    minX === null || minY === null || maxX === null || maxY === null
      ? null
      : {
          minX: Math.min(minX, maxX), minY: Math.min(minY, maxY),
          maxX: Math.max(minX, maxX), maxY: Math.max(minY, maxY),
          width: Math.abs(maxX - minX), height: Math.abs(maxY - minY),
        };
  if (Array.isArray(raw) && raw.length >= 4)
    return make(numOrNull(raw[0]), numOrNull(raw[1]), numOrNull(raw[2]), numOrNull(raw[3]));
  const o = rec(raw);
  const min = rec(o.min), max = rec(o.max);
  const byCorners = make(
    numOrNull(o.min_x ?? o.minX ?? min.x), numOrNull(o.min_y ?? o.minY ?? min.y),
    numOrNull(o.max_x ?? o.maxX ?? max.x), numOrNull(o.max_y ?? o.maxY ?? max.y),
  );
  if (byCorners) return byCorners;
  const x = numOrNull(o.x), y = numOrNull(o.y);
  const w = numOrNull(o.width ?? o.w), h = numOrNull(o.height ?? o.h);
  return x !== null && y !== null && w !== null && h !== null
    ? make(x, y, x + w, y + h)
    : null;
}

function boundsOfShapes(shapes: CadShape[]): CadBounds | null {
  if (!shapes.length) return null;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const s of shapes) {
    const b = elementBounds(s);
    minX = Math.min(minX, b.x); minY = Math.min(minY, b.y);
    maxX = Math.max(maxX, b.x + b.w); maxY = Math.max(maxY, b.y + b.h);
  }
  return Number.isFinite(minX)
    ? { minX, minY, maxX, maxY, width: maxX - minX, height: maxY - minY }
    : null;
}

/** Import a picked .dxf/.dwg file. Nothing is put on the canvas yet —
 * the caller previews the stats, then hands shapes/layers over. */
export async function importCadFile(file: File): Promise<CadImportResult> {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
  if (ext !== "dxf" && ext !== "dwg")
    throw new Error(
      "That is not a CAD file LocalBotz can open. Choose a .dxf or .dwg file.",
    );
  if (file.size === 0)
    throw new Error("That file is empty, so there is nothing to import.");
  if (file.size > MAX_UPLOAD_BYTES)
    throw new Error(
      "That CAD file is too large to import here (over 30 MB). " +
        "Try exporting a smaller DXF from your CAD program, with only the layers you need.",
    );
  const content_base64 = await fileToBase64(file);
  const r = rec(
    await request<unknown>("POST", `${BASE}/import`, {
      filename: file.name,
      content_base64,
    }),
  );
  const o = rec(r.result ?? r.import ?? r);

  const layers = normaliseLayers(o.layers);
  // Shapes may reference a layer by id or by CAD layer name; a shape
  // naming a layer we were not given gets that layer created, so no
  // shape ever lands on a layer that does not exist.
  const byRef = new Map<string, string>();
  for (const l of layers) {
    byRef.set(l.id, l.id);
    byRef.set(l.name.toLowerCase(), l.id);
  }
  const layerIdFor = (ref: string): string => {
    const hit = byRef.get(ref) ?? byRef.get(ref.toLowerCase());
    if (hit) return hit;
    const layer: CadLayer = {
      id: uid("layer"),
      name: ref.trim() || "Imported",
      visible: true,
      locked: false,
    };
    layers.push(layer);
    byRef.set(layer.id, layer.id);
    byRef.set(layer.name.toLowerCase(), layer.id);
    return layer.id;
  };

  const shapes = list(o.shapes, "elements", "items").map((s) =>
    normaliseShape(s, layerIdFor),
  );
  const finalLayers = layers.length ? layers : defaultLayers();
  const stats = rec(o.stats);
  return {
    format: str(o.format, ext).toLowerCase(),
    filename: str(o.filename, file.name),
    stats: {
      entities: num(stats.entities ?? stats.entity_count, shapes.length),
      layers: num(stats.layers ?? stats.layer_count, finalLayers.length),
      bounds: parseBounds(stats.bounds) ?? boundsOfShapes(shapes),
    },
    shapes,
    layers: finalLayers,
  };
}

/* ------------------------------------------------------------------ */
/* Export + download                                                   */
/* ------------------------------------------------------------------ */

export async function exportCad(input: {
  shapes: CadShape[];
  layers: CadLayer[];
  title: string;
  format: CadFormat;
}): Promise<CadExportResult> {
  const r = rec(
    await request<unknown>("POST", `${BASE}/export`, {
      shapes: input.shapes,
      layers: input.layers,
      title: input.title,
      format: input.format,
    }),
  );
  const o = rec(r.result ?? r.export ?? r.file ?? r);
  const content = typeof o.content === "string" ? o.content : undefined;
  const contentBase64 =
    typeof o.content_base64 === "string"
      ? o.content_base64
      : typeof o.contentBase64 === "string"
        ? o.contentBase64
        : undefined;
  if (!content && !contentBase64)
    throw new Error(
      `The ${input.format.toUpperCase()} export came back empty, so nothing was downloaded. Try again, or export as DXF.`,
    );
  const safeTitle =
    input.title.trim().replace(/[^\w\- ]+/g, "").trim() || "drawing";
  return {
    filename: str(o.filename, `${safeTitle}.${input.format}`),
    content,
    contentBase64,
  };
}

const MIME: Record<CadFormat, string> = {
  dxf: "application/dxf",
  dwg: "application/acad",
};

/** Save an export result to the user's Downloads folder. Handles
 * text content (DXF) and base64 content (DWG) alike. */
export function downloadCadExport(
  result: CadExportResult,
  format: CadFormat,
): void {
  let blob: Blob;
  if (result.contentBase64) {
    let binary: string;
    try {
      binary = atob(result.contentBase64);
    } catch {
      throw new Error(
        "The exported file came back damaged, so nothing was downloaded. Try exporting again.",
      );
    }
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    blob = new Blob([bytes], { type: MIME[format] });
  } else if (result.content !== undefined) {
    blob = new Blob([result.content], { type: `${MIME[format]};charset=utf-8` });
  } else {
    throw new Error("There is no exported file to download yet.");
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = result.filename || `drawing.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ------------------------------------------------------------------ */
/* Plain-words errors                                                  */
/* ------------------------------------------------------------------ */

/** Turn a sidecar/network failure into something a non-technical
 * user can act on. Server messages that already read plainly are
 * kept as they are. */
export function cadPlainError(err: unknown, fallback: string): string {
  const raw = err instanceof Error ? err.message : str(err);
  const msg = raw.trim();
  const low = msg.toLowerCase();
  if (!msg) return fallback;
  if (
    low.includes("failed to fetch") ||
    low.includes("networkerror") ||
    low.includes("load failed")
  )
    return "LocalBotz could not reach its local helper program. Restart LocalBotz and try again — your drawing is not affected.";
  if (low.includes("http 404") || (low.includes("not found") && low.includes("route")))
    return "CAD import/export is not available in this build of LocalBotz yet. Update LocalBotz, then try again.";
  if (
    (low.includes("converter") || low.includes("oda") || low.includes("libredwg")) &&
    (low.includes("not") || low.includes("no ") || low.includes("missing") || low.includes("install"))
  )
    return "DWG needs a separate converter program installed on this computer, and LocalBotz could not find one. DXF works without it — or install a converter using the links above, then check again.";
  if (
    low.includes("too large") || low.includes("413") || low.includes("payload")
  )
    return "That file is too large to handle here. Try a smaller DXF, with only the layers you need.";
  if (
    low.includes("invalid") || low.includes("corrupt") || low.includes("parse") ||
    low.includes("unsupported") || low.includes("unrecognised") || low.includes("unrecognized")
  )
    return "LocalBotz could not read that file. It may be damaged, or saved in a newer CAD version than the converter understands. In your CAD program, try “Save As” DXF (an older version if offered) and import that instead.";
  if (low.includes("http 5") || low.includes("sidecar answered"))
    return `${fallback} The local helper program hit a problem — restarting LocalBotz usually clears it.`;
  // A short, sentence-like server message is already plain words.
  return msg.length <= 240 ? msg : fallback;
}
