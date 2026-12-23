/** Design Drawings studio client (sidecar routes under /library/drawings).
 * Floor plans, CCTV layouts, network diagrams and simple sketches.
 * Responses are normalised here so the page can rely on one shape even
 * if the sidecar wraps lists ({ drawings: [...] }) or returns a bare
 * array, and elements arrive with flat or nested fields. Built-in
 * templates/symbols below are only a fallback when the sidecar is not
 * reachable yet — the editor still works and can export locally. */
import { request } from "./sidecar";

export type DrawingUnit = "m" | "ft";
export type ElementType =
  | "line" | "rectangle" | "circle" | "polygon" | "text"
  | "freehand" | "dimension" | "symbol";

export interface Point { x: number; y: number }

export interface DrawingLayer {
  id: string;
  name: string;
  visible: boolean;
  locked: boolean;
}

export interface DrawingElement {
  id: string;
  type: ElementType;
  layerId: string;
  /** Anchor / top-left. For line & dimension, (x,y)->(x2,y2). */
  x: number; y: number;
  x2: number; y2: number;
  w: number; h: number;
  points: Point[];
  /** Text body for text elements; label shown under/next to others. */
  text: string;
  label: string;
  /** Symbol kind when type === "symbol" (e.g. "camera-bullet"). */
  symbol: string;
  stroke: string;
  fill: string; // "none" = transparent
  strokeWidth: number;
  fontSize: number;
  rotation: number; // degrees, around element centre
  /** Cameras only: field-of-view cone. */
  fovAngle: number; // degrees
  fovRange: number; // canvas pixels
}

export interface Drawing {
  id?: string;
  title: string;
  description: string;
  template: string;
  width: number;
  height: number;
  unit: DrawingUnit;
  /** Canvas pixels that equal one unit (for dimension labels). */
  pixelsPerUnit: number;
  elements: DrawingElement[];
  layers: DrawingLayer[];
  space: string;
  quotation: string;
  project: string;
  goal: string;
  /** From list summaries, when shapes are not included. */
  shapeCount?: number;
  created_at?: string | number | null;
  updated_at?: string | number | null;
}

export interface DrawingTemplate {
  id: string;
  name: string;
  description: string;
  category: string;
  /** Full starter drawing when the sidecar provides one. */
  drawing: Drawing | null;
}

export interface SymbolDef {
  id: string;
  name: string;
  category: string;
  glyph: string;
  isCamera: boolean;
}

export interface CctvItem { label: string; qty: number; note: string }
export interface CctvSummary {
  cameras: number;
  bullet: number;
  dome: number;
  ptz: number;
  nvr: number;
  switches: number;
  items: CctvItem[];
  notes: string[];
  raw: Record<string, unknown>;
}

/* ------------------------------------------------------------------ */
/* Built-in fallbacks                                                  */
/* ------------------------------------------------------------------ */

export const SYMBOL_GLYPHS: Record<string, string> = {
  "camera-bullet": "📷", "camera-dome": "🔘", "camera-ptz": "🎥",
  nvr: "🗄️", switch: "🔀", router: "📡", pc: "🖥️",
  door: "🚪", window: "🪟", desk: "🪑", chair: "💺",
  person: "🧍", arrow: "➡️", callout: "💬",
};

export const BUILTIN_SYMBOLS: SymbolDef[] = [
  ["camera-bullet", "Bullet camera", "CCTV"], ["camera-dome", "Dome camera", "CCTV"],
  ["camera-ptz", "PTZ camera", "CCTV"], ["nvr", "NVR / DVR", "CCTV"],
  ["switch", "Network switch", "Network"], ["router", "Router / Wi-Fi", "Network"],
  ["pc", "PC / Monitor", "Office"], ["door", "Door", "Building"],
  ["window", "Window", "Building"], ["desk", "Desk / Table", "Office"],
  ["chair", "Chair", "Office"], ["person", "Person", "People"],
  ["arrow", "Arrow", "Marks"], ["callout", "Callout note", "Marks"],
].map(([id, name, category]) => ({
  id, name, category,
  glyph: SYMBOL_GLYPHS[id] ?? "⬜",
  isCamera: id.startsWith("camera"),
}));

export const BUILTIN_TEMPLATES: DrawingTemplate[] = [
  { id: "blank", name: "Blank page", description: "Empty canvas. Draw anything.", category: "General", drawing: null },
  { id: "cctv-layout", name: "CCTV layout", description: "Cameras with view cones, NVR, switch and cable runs.", category: "CCTV", drawing: null },
  { id: "floor-plan", name: "Floor plan", description: "Rooms, doors, windows and a dimension.", category: "Building", drawing: null },
  { id: "office-layout", name: "Office layout", description: "Desks, chairs, PCs and a meeting corner.", category: "Building", drawing: null },
  { id: "network-diagram", name: "Network diagram", description: "Router, switch and PCs with cable runs.", category: "Network", drawing: null },
  { id: "flowchart", name: "Flowchart", description: "Start, process, decision and end boxes.", category: "General", drawing: null },
];

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

let seq = 0;
export const uid = (p: string) =>
  `${p}-${Date.now().toString(36)}-${(seq++).toString(36)}${Math.floor(Math.random() * 1e4).toString(36)}`;

export function defaultLayers(): DrawingLayer[] {
  return [
    { id: "layer-plan", name: "Plan", visible: true, locked: false },
    { id: "layer-devices", name: "Devices", visible: true, locked: false },
    { id: "layer-notes", name: "Notes", visible: true, locked: false },
  ];
}

export function blankDrawing(title = "Untitled drawing"): Drawing {
  return {
    title, description: "", template: "blank",
    width: 1100, height: 750, unit: "m", pixelsPerUnit: 40,
    elements: [], layers: defaultLayers(),
    space: "", quotation: "", project: "", goal: "",
  };
}

export function newElement(patch: Partial<DrawingElement>): DrawingElement {
  return {
    id: uid("el"), type: "rectangle", layerId: "layer-plan",
    x: 0, y: 0, x2: 0, y2: 0, w: 80, h: 60, points: [],
    text: "", label: "", symbol: "",
    stroke: "#2563eb", fill: "none", strokeWidth: 2, fontSize: 16,
    rotation: 0, fovAngle: 80, fovRange: 150,
    ...patch,
  };
}

export const isCameraSymbol = (s: string) => s.startsWith("camera");

/** Centre of an element (for rotation / handles). */
export function elementCentre(e: DrawingElement): Point {
  if (e.type === "line" || e.type === "dimension")
    return { x: (e.x + e.x2) / 2, y: (e.y + e.y2) / 2 };
  if ((e.type === "polygon" || e.type === "freehand") && e.points.length) {
    const xs = e.points.map((p) => p.x), ys = e.points.map((p) => p.y);
    return { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: (Math.min(...ys) + Math.max(...ys)) / 2 };
  }
  return { x: e.x + e.w / 2, y: e.y + e.h / 2 };
}

export function elementBounds(e: DrawingElement): { x: number; y: number; w: number; h: number } {
  if (e.type === "line" || e.type === "dimension")
    return { x: Math.min(e.x, e.x2), y: Math.min(e.y, e.y2), w: Math.abs(e.x2 - e.x) || 4, h: Math.abs(e.y2 - e.y) || 4 };
  if ((e.type === "polygon" || e.type === "freehand") && e.points.length) {
    const xs = e.points.map((p) => p.x), ys = e.points.map((p) => p.y);
    return { x: Math.min(...xs), y: Math.min(...ys), w: Math.max(...xs) - Math.min(...xs) || 4, h: Math.max(...ys) - Math.min(...ys) || 4 };
  }
  return { x: e.x, y: e.y, w: e.w, h: e.h };
}

/** Dimension text, e.g. "4.50 m". Uses label override when set. */
export function dimensionLabel(e: DrawingElement, d: Pick<Drawing, "unit" | "pixelsPerUnit">): string {
  if (e.label.trim()) return e.label;
  const px = Math.hypot(e.x2 - e.x, e.y2 - e.y);
  const v = px / Math.max(1, d.pixelsPerUnit);
  return `${v.toFixed(2)} ${d.unit}`;
}

/** Count CCTV / network devices straight from the canvas. */
export function localCctvSummary(d: Drawing): CctvSummary {
  const sym = d.elements.filter((e) => e.type === "symbol");
  const count = (k: string) => sym.filter((e) => e.symbol === k).length;
  const bullet = count("camera-bullet"), dome = count("camera-dome"), ptz = count("camera-ptz");
  const items: CctvItem[] = [];
  const add = (label: string, qty: number, note = "") => { if (qty > 0) items.push({ label, qty, note }); };
  add("Bullet camera", bullet); add("Dome camera", dome); add("PTZ camera", ptz);
  add("NVR / DVR", count("nvr")); add("Network switch", count("switch"));
  add("Router / Wi-Fi", count("router")); add("PC / Monitor", count("pc"));
  const cameras = bullet + dome + ptz;
  const notes: string[] = [];
  if (cameras > 0 && count("nvr") === 0) notes.push("Cameras on the plan but no NVR — add one before quoting.");
  if (cameras > 0) notes.push("Check cable lengths, power (PoE switch ports) and recording days on site.");
  return {
    cameras, bullet, dome, ptz,
    nvr: count("nvr"), switches: count("switch"),
    items, notes, raw: {},
  };
}

/* ------------------------------------------------------------------ */
/* Normalisation (accept wrapped / bare / alias fields)                */
/* ------------------------------------------------------------------ */

type Rec = Record<string, unknown>;
const rec = (v: unknown): Rec => (v && typeof v === "object" ? (v as Rec) : {});
const str = (v: unknown, fallback = "") => (typeof v === "string" ? v : v == null ? fallback : String(v));
const num = (v: unknown, fallback = 0) => (typeof v === "number" && Number.isFinite(v) ? v : Number(v) || fallback);
const list = (v: unknown, ...keys: string[]): unknown[] => {
  if (Array.isArray(v)) return v;
  const o = rec(v);
  for (const k of keys) if (Array.isArray(o[k])) return o[k] as unknown[];
  return [];
};

const ELEMENT_TYPES: ElementType[] = ["line", "rectangle", "circle", "polygon", "text", "freehand", "dimension", "symbol"];

/** Sidecar shapes live in unit space (e.g. 30 x 20 m, type "rect",
 * symbol "camera-bullet", line = x/y + signed w/h, points as pairs,
 * camera rotation 0 = east). The editor canvas is pixels with camera
 * rotation 0 = up, so convert with `scale` px-per-unit both ways. */
function normaliseElement(raw: unknown, scale = 1): DrawingElement {
  const o = rec(raw);
  const alias: Record<string, ElementType> = {
    rect: "rectangle", ellipse: "circle", oval: "circle", path: "freehand",
    draw: "freehand", measure: "dimension", device: "symbol", icon: "symbol",
  };
  const t = str(o.type || o.kind, "rectangle").toLowerCase();
  const type = ELEMENT_TYPES.includes(t as ElementType) ? (t as ElementType) : alias[t] ?? "rectangle";
  const pts = list(o.points).map((pt) => {
    if (Array.isArray(pt)) return { x: num(pt[0]) * scale, y: num(pt[1]) * scale };
    const q = rec(pt); return { x: num(q.x) * scale, y: num(q.y) * scale };
  });
  const symbol = str(o.symbol || o.symbol_id || o.device || (type === "symbol" ? o.kind : ""))
    .replace(/_/g, "-");
  const x = num(o.x) * scale, y = num(o.y) * scale;
  const w = num(o.w ?? o.width, 80 / scale) * scale;
  const h = num(o.h ?? o.height, 60 / scale) * scale;
  const isLine = type === "line" || type === "dimension";
  const rotation = num(o.rotation ?? o.angle) + (isCameraSymbol(symbol) && scale !== 1 ? 90 : 0);
  return newElement({
    id: str(o.id) || uid("el"), type,
    layerId: str(o.layerId || o.layer_id || o.layer, "layer-plan"),
    x: pts.length && isLine ? pts[0].x : x,
    y: pts.length && isLine ? pts[0].y : y,
    x2: o.x2 !== undefined ? num(o.x2) * scale : pts.length > 1 && isLine ? pts[pts.length - 1].x : x + w,
    y2: o.y2 !== undefined ? num(o.y2) * scale : pts.length > 1 && isLine ? pts[pts.length - 1].y : y + h,
    w: isLine ? Math.abs(w) : w, h: isLine ? Math.abs(h) : h,
    points: pts,
    text: str(o.text), label: str(o.label || o.name),
    symbol,
    stroke: str(o.stroke || o.color, "#2563eb"),
    fill: str(o.fill, "none"),
    strokeWidth: Math.max(1, num(o.strokeWidth ?? o.stroke_width, 2 / scale) * scale),
    fontSize: num(o.fontSize ?? o.font_size, type === "text" ? Math.min(42, Math.max(12, h * 0.55)) : 16),
    rotation,
    fovAngle: num(o.fovAngle ?? o.fov_angle, 80),
    fovRange: num(o.fovRange ?? o.fov_range, 150 / scale) * scale,
  });
}

export function normaliseDrawing(raw: unknown): Drawing {
  const o = rec(rec(raw).drawing ?? raw);
  const base = blankDrawing(str(o.title || o.name, "Untitled drawing"));
  const rawW = num(o.width, 0), rawH = num(o.height, 0);
  // Unit-space plan (30 x 20 m): scale to a ~1100px-wide canvas.
  // Pixel canvas (thumbnails, >= 200): keep as-is, scale 40 px/unit.
  const unitSpace = rawW > 0 && Math.max(rawW, rawH) < 200;
  const scale = unitSpace ? 1100 / rawW : 1;
  const layers = list(o.layers).map((l, i) => {
    const q = rec(l);
    return {
      id: str(q.id) || `layer-${i + 1}`, name: str(q.name, `Layer ${i + 1}`),
      visible: q.visible !== false, locked: Boolean(q.locked),
    };
  });
  const shapes = list(o.shapes, "elements", "items");
  return {
    ...base,
    id: str(o.id) || undefined,
    description: str(o.description),
    template: str(o.template || o.template_id, "blank") || "blank",
    width: rawW ? Math.round(rawW * scale) : base.width,
    height: rawH ? Math.round(rawH * scale) : base.height,
    unit: str(o.unit) === "ft" ? "ft" : "m",
    pixelsPerUnit: unitSpace ? Math.round(scale * 10) / 10
      : num(o.pixelsPerUnit ?? o.pixels_per_unit, base.pixelsPerUnit),
    elements: shapes.map((sh) => normaliseElement(sh, scale)),
    layers: layers.length ? layers : base.layers,
    space: str(o.space || o.space_id), quotation: str(o.quotation || o.quotation_id),
    project: str(o.project || o.project_id), goal: str(o.goal || o.goal_id),
    shapeCount: o.shape_count !== undefined ? num(o.shape_count) : shapes.length,
    created_at: (o.created_at as string) ?? null,
    updated_at: (o.updated_at as string) ?? null,
  };
}

const TEMPLATE_NAMES: Record<string, string> = {
  "floor-plan": "Floor plan", "office-layout": "Office layout",
  "cctv-layout": "CCTV layout", "network-diagram": "Network diagram",
  flowchart: "Flowchart", "thumbnail-9-16": "Thumbnail 9:16",
  "thumbnail-16-9": "Thumbnail 16:9",
};

function normaliseTemplate(raw: unknown): DrawingTemplate {
  const o = rec(raw);
  // Sidecar templates are starter drawings: {template, title, shapes…}.
  const inner = o.drawing ?? o.data ?? (Array.isArray(o.shapes) || Array.isArray(o.elements) ? o : null);
  const id = str(o.template || o.template_id || o.id || o.slug, uid("tpl"))
    .replace(/^template-/, "");
  return {
    id,
    name: str(o.name || o.title, TEMPLATE_NAMES[id] ?? "Template"),
    description: str(o.description),
    category: str(o.category, id.includes("cctv") ? "CCTV" : id.includes("thumbnail") ? "Video" : "General"),
    drawing: inner ? normaliseDrawing(inner) : null,
  };
}

function normaliseSymbol(raw: unknown): SymbolDef {
  const o = rec(raw);
  const id = str(o.id || o.kind || o.slug);
  return {
    id, name: str(o.name || o.label, id), category: str(o.category, "Symbols"),
    glyph: str(o.glyph || o.icon, SYMBOL_GLYPHS[id] ?? "⬜"),
    isCamera: Boolean(o.is_camera ?? o.isCamera) || isCameraSymbol(id),
  };
}

function normaliseSummary(raw: unknown, fallback: Drawing): CctvSummary {
  const o = rec(rec(raw).summary ?? raw);
  const local = localCctvSummary(fallback);
  const items = list(o.quotation_items, "items", "lines", "devices").map((it) => {
    const q = rec(it);
    const unit = str(q.unit);
    return {
      label: str(q.description || q.label || q.name || q.item),
      qty: num(q.qty ?? q.quantity ?? q.count),
      note: str(q.note) || (unit && unit !== "pcs" ? unit : ""),
    };
  }).filter((i) => i.label);
  const cams = rec(o.cameras);
  const counts = rec(o.symbol_counts ?? o.counts);
  const pick = (v: unknown, fb: number) => (v === undefined ? fb : num(v, fb));
  const notes = list(o.notes).map((n) => str(n)).filter(Boolean);
  if (str(o.note)) notes.push(str(o.note));
  if (o.cable_length_estimate !== undefined && num(o.cable_length_estimate) > 0)
    notes.push(`Cable estimate: ${num(o.cable_length_estimate)} ${str(o.unit, fallback.unit)} (incl. 10% slack).`);
  return {
    cameras: pick(o.camera_total ?? (typeof o.cameras === "number" ? o.cameras : undefined), local.cameras),
    bullet: pick(cams["camera-bullet"] ?? counts["camera-bullet"] ?? o.bullet, local.bullet),
    dome: pick(cams["camera-dome"] ?? counts["camera-dome"] ?? o.dome, local.dome),
    ptz: pick(cams["camera-ptz"] ?? counts["camera-ptz"] ?? o.ptz, local.ptz),
    nvr: pick(o.nvr ?? counts.nvr, local.nvr),
    switches: pick(o.switch ?? o.switches ?? counts.switch, local.switches),
    items: items.length ? items : local.items,
    notes: notes.length ? notes : local.notes,
    raw: o,
  };
}

/** Payload in the sidecar's unit space: shapes[], type "rect",
 * hyphen symbol ids, points as [x, y] pairs, camera rotation 0=east. */
function payload(d: Drawing): Rec {
  const ppu = Math.max(1, d.pixelsPerUnit);
  const u = (v: number) => Math.round((v / ppu) * 1000) / 1000;
  const shapes = d.elements.map((e) => {
    const isLine = e.type === "line" || e.type === "dimension";
    return {
      id: e.id,
      type: e.type === "rectangle" ? "rect" : e.type,
      x: u(e.x), y: u(e.y),
      w: u(isLine ? e.x2 - e.x : e.w), h: u(isLine ? e.y2 - e.y : e.h),
      points: isLine ? [[u(e.x), u(e.y)], [u(e.x2), u(e.y2)]]
        : e.points.map((pt) => [u(pt.x), u(pt.y)]),
      text: e.type === "dimension" ? dimensionLabel(e, d) : e.text,
      label: e.label,
      color: e.stroke, fill: e.fill,
      stroke_width: Math.max(0.01, u(e.strokeWidth)),
      rotation: isCameraSymbol(e.symbol) ? e.rotation - 90 : e.rotation,
      layer_id: e.layerId,
      symbol: e.symbol,
      fov_angle: e.fovAngle, fov_range: u(e.fovRange),
    };
  });
  const template = d.template === "blank" ? "" : d.template;
  return {
    ...(d.id ? { id: d.id } : {}),
    title: d.title, template,
    width: u(d.width), height: u(d.height), unit: d.unit,
    shapes, layers: d.layers,
    space_id: d.space, quotation_id: d.quotation,
    project: d.project, goal_id: d.goal,
  };
}

/* ------------------------------------------------------------------ */
/* API                                                                 */
/* ------------------------------------------------------------------ */

const BASE = "/library/drawings";

export async function listDrawings(): Promise<Drawing[]> {
  const r = await request<unknown>("GET", BASE);
  return list(r, "drawings", "items").map(normaliseDrawing);
}
/** Full drawing by id (list rows are summaries without shapes). */
export async function getDrawing(id: string): Promise<Drawing> {
  try {
    return normaliseDrawing(await request<unknown>("GET", `${BASE}?id=${encodeURIComponent(id)}`));
  } catch {
    return normaliseDrawing(await request<unknown>("GET", `${BASE}/${encodeURIComponent(id)}`));
  }
}
export async function createDrawing(d: Drawing): Promise<Drawing> {
  return normaliseDrawing(await request<unknown>("POST", BASE, payload(d)));
}
export async function updateDrawing(d: Drawing): Promise<Drawing> {
  return normaliseDrawing(await request<unknown>("POST", `${BASE}/update`, payload(d)));
}
export async function deleteDrawing(id: string): Promise<void> {
  await request<unknown>("POST", `${BASE}/delete`, { id });
}
export async function listTemplates(): Promise<DrawingTemplate[]> {
  const r = await request<unknown>("GET", `${BASE}/templates`);
  const out = list(r, "templates", "items").map(normaliseTemplate);
  return out.length ? out : BUILTIN_TEMPLATES;
}
export async function listSymbols(): Promise<SymbolDef[]> {
  const r = await request<unknown>("GET", `${BASE}/symbols`);
  const out = list(r, "symbols", "items").map(normaliseSymbol).filter((s) => s.id);
  // Keep every built-in available even if the sidecar lists fewer.
  const seen = new Set(out.map((s) => s.id));
  return [...out, ...BUILTIN_SYMBOLS.filter((s) => !seen.has(s.id))];
}
export async function exportSvg(id: string): Promise<string> {
  const r = await request<unknown>("GET", `${BASE}/export-svg?id=${encodeURIComponent(id)}`);
  const svg = str(rec(r).svg);
  if (!svg) throw new Error("The sidecar returned no SVG.");
  return svg;
}
export async function cctvSummary(id: string, fallback: Drawing): Promise<CctvSummary> {
  const r = await request<unknown>("GET", `${BASE}/cctv-summary?id=${encodeURIComponent(id)}`);
  return normaliseSummary(r, fallback);
}
export async function aiLayout(description: string, template: string): Promise<Drawing> {
  const r = await request<unknown>("POST", `${BASE}/ai-layout`, { description, template });
  const o = rec(r);
  return normaliseDrawing(o.drawing ?? o.layout ?? r);
}
export async function explainDrawing(id: string): Promise<string> {
  const r = await request<unknown>("POST", `${BASE}/explain`, { id });
  const o = rec(r);
  return str(o.explanation || o.text || o.answer || o.message, "No explanation came back.");
}
export async function saveToLibrary(id: string): Promise<string> {
  const r = await request<unknown>("POST", `${BASE}/save-to-library`, { id });
  const o = rec(r);
  return str(o.message || o.file_id || o.id, "Saved to your library.");
}
export async function addToQuotation(id: string, quotationId: string): Promise<string> {
  const r = await request<unknown>("POST", `${BASE}/add-to-quotation`, { id, quotation_id: quotationId });
  const o = rec(r);
  return str(o.message, "Camera items added to the quotation.");
}

/* ------------------------------------------------------------------ */
/* Local SVG export (fallback + PNG / print source)                    */
/* ------------------------------------------------------------------ */

const esc = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

function fovCone(e: DrawingElement): string {
  const c = elementCentre(e);
  const dir = ((e.rotation - 90) * Math.PI) / 180; // rotation 0 = facing up
  const half = ((e.fovAngle / 2) * Math.PI) / 180;
  const p = (a: number) => `${(c.x + e.fovRange * Math.cos(a)).toFixed(1)},${(c.y + e.fovRange * Math.sin(a)).toFixed(1)}`;
  return `<polygon points="${c.x},${c.y} ${p(dir - half)} ${p(dir + half)}" fill="rgba(245,158,11,0.22)" stroke="rgba(245,158,11,0.6)" stroke-width="1"/>`;
}

function elementSvg(e: DrawingElement, d: Drawing): string {
  const c = elementCentre(e);
  const common = `stroke="${esc(e.stroke)}" stroke-width="${e.strokeWidth}" fill="${esc(e.fill)}"`;
  const label = e.label && e.type !== "dimension"
    ? `<text x="${c.x}" y="${elementBounds(e).y + elementBounds(e).h + 16}" font-size="13" text-anchor="middle" fill="#334155">${esc(e.label)}</text>` : "";
  let body = "";
  switch (e.type) {
    case "line": body = `<line x1="${e.x}" y1="${e.y}" x2="${e.x2}" y2="${e.y2}" ${common}/>`; break;
    case "rectangle": body = `<rect x="${e.x}" y="${e.y}" width="${e.w}" height="${e.h}" ${common}/>`; break;
    case "circle": body = `<ellipse cx="${c.x}" cy="${c.y}" rx="${e.w / 2}" ry="${e.h / 2}" ${common}/>`; break;
    case "polygon": body = `<polygon points="${e.points.map((p) => `${p.x},${p.y}`).join(" ")}" ${common}/>`; break;
    case "freehand": body = `<polyline points="${e.points.map((p) => `${p.x},${p.y}`).join(" ")}" fill="none" stroke="${esc(e.stroke)}" stroke-width="${e.strokeWidth}" stroke-linecap="round"/>`; break;
    case "text": body = `<text x="${e.x}" y="${e.y + e.fontSize}" font-size="${e.fontSize}" fill="${esc(e.stroke)}">${esc(e.text || e.label)}</text>`; break;
    case "dimension": {
      const mx = (e.x + e.x2) / 2, my = (e.y + e.y2) / 2;
      body = `<line x1="${e.x}" y1="${e.y}" x2="${e.x2}" y2="${e.y2}" stroke="${esc(e.stroke)}" stroke-width="${e.strokeWidth}"/>`
        + `<circle cx="${e.x}" cy="${e.y}" r="3" fill="${esc(e.stroke)}"/><circle cx="${e.x2}" cy="${e.y2}" r="3" fill="${esc(e.stroke)}"/>`
        + `<text x="${mx}" y="${my - 6}" font-size="14" text-anchor="middle" fill="${esc(e.stroke)}">${esc(dimensionLabel(e, d))}</text>`;
      break;
    }
    case "symbol": {
      const cone = isCameraSymbol(e.symbol) ? fovCone({ ...e, rotation: 0 }) : "";
      body = cone
        + `<rect x="${e.x}" y="${e.y}" width="${e.w}" height="${e.h}" rx="8" fill="#ffffff" stroke="${esc(e.stroke)}" stroke-width="${e.strokeWidth}"/>`
        + `<text x="${c.x}" y="${c.y + e.fontSize * 0.7}" font-size="${Math.max(18, e.fontSize + 6)}" text-anchor="middle">${esc(SYMBOL_GLYPHS[e.symbol] ?? "⬜")}</text>`;
      break;
    }
  }
  const rot = e.rotation ? ` transform="rotate(${e.rotation} ${c.x} ${c.y})"` : "";
  return `<g${rot}>${body}${label}</g>`;
}

/** Standalone SVG of the visible layers — used for download/PNG/print. */
export function buildSvgString(d: Drawing): string {
  const visible = new Set(d.layers.filter((l) => l.visible).map((l) => l.id));
  const body = d.elements.filter((e) => visible.has(e.layerId)).map((e) => elementSvg(e, d)).join("\n");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${d.width}" height="${d.height}" viewBox="0 0 ${d.width} ${d.height}">`
    + `<rect width="100%" height="100%" fill="#ffffff"/>`
    + `<text x="16" y="28" font-size="18" font-weight="bold" fill="#0f172a">${esc(d.title)}</text>\n${body}\n</svg>`;
}

/** Starter layout for a built-in template id (or a keyword match). */
export function templateDrawing(t: DrawingTemplate): Drawing {
  if (t.drawing) return { ...t.drawing, id: undefined, title: t.drawing.title || t.name, template: t.id };
  const d = blankDrawing(t.name);
  d.template = t.id;
  const key = `${t.id} ${t.name}`.toLowerCase();
  const rect = (x: number, y: number, w: number, h: number, label = "") =>
    newElement({ type: "rectangle", x, y, w, h, label, stroke: "#334155", strokeWidth: 3 });
  const sym = (symbol: string, x: number, y: number, label: string, rotation = 0) =>
    newElement({ type: "symbol", symbol, x, y, w: 52, h: 52, label, rotation, layerId: "layer-devices", stroke: "#b45309" });
  if (key.includes("cctv") || key.includes("shop") || key.includes("warehouse")) {
    d.elements = [
      rect(80, 80, 940, 560, "Building"), rect(80, 80, 420, 300, "Office"), rect(500, 380, 520, 260, "Store"),
      sym("door", 480, 610, "Entrance"), sym("camera-bullet", 110, 110, "CAM 1", 135),
      sym("camera-dome", 290, 200, "CAM 2"), sym("camera-bullet", 940, 110, "CAM 3", 225),
      sym("camera-dome", 730, 480, "CAM 4"), sym("nvr", 160, 500, "NVR"), sym("switch", 250, 500, "PoE switch"),
      newElement({ type: "dimension", x: 80, y: 690, x2: 1020, y2: 690, layerId: "layer-notes", stroke: "#0f766e" }),
    ];
  } else if (key.includes("network")) {
    d.elements = [
      sym("router", 500, 70, "Router"), sym("switch", 500, 230, "Switch"),
      sym("nvr", 220, 420, "NVR"), sym("pc", 470, 420, "Office PC"), sym("pc", 720, 420, "Reception PC"),
      ...[[526, 122, 526, 230], [500, 282, 246, 420], [526, 282, 496, 420], [552, 282, 746, 420]]
        .map(([x, y, x2, y2]) => newElement({ type: "line", x, y, x2, y2, stroke: "#64748b" })),
    ];
  } else if (key.includes("office") || key.includes("floor")) {
    d.elements = [
      rect(80, 80, 940, 560, "Office"), sym("door", 500, 610, "Door"),
      sym("window", 200, 70, "Window"), sym("window", 800, 70, "Window"),
      ...[180, 420, 660].flatMap((x) => [sym("desk", x, 220, "Desk"), sym("chair", x, 300, "Chair")]),
      sym("person", 520, 470, "Reception"),
    ];
  }
  return d;
}
