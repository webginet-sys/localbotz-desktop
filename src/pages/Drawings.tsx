import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BUILTIN_SYMBOLS, BUILTIN_TEMPLATES, SYMBOL_GLYPHS,
  addToQuotation, aiLayout, blankDrawing, buildSvgString, cctvSummary,
  createDrawing, deleteDrawing, dimensionLabel, elementBounds, elementCentre,
  explainDrawing, exportSvg, getDrawing, isCameraSymbol, listDrawings, listSymbols,
  listTemplates, localCctvSummary, newElement, saveToLibrary, templateDrawing,
  uid, updateDrawing,
  type CctvSummary, type Drawing, type DrawingElement, type DrawingTemplate,
  type Point, type SymbolDef,
} from "../lib/drawings";
import CadPanel from "./drawings/CadPanel";

/** Design Drawings studio — floor plans, CCTV layouts and diagrams.
 * SVG canvas editor: draw shapes, place device symbols (cameras show
 * their view cone), layers, dimensions in metres or feet, templates,
 * AI layout help, CCTV count summary and export to PNG / SVG / print.
 * Everything saves through the sidecar (/library/drawings). */

type Tool = "select" | "pan" | "line" | "rectangle" | "circle" | "polygon"
  | "text" | "freehand" | "eraser" | "dimension";

const TOOLS: { id: Tool; label: string; icon: string }[] = [
  { id: "select", label: "Select / move", icon: "↖" },
  { id: "pan", label: "Pan view", icon: "✋" },
  { id: "line", label: "Line / wall", icon: "╱" },
  { id: "rectangle", label: "Rectangle / room", icon: "▭" },
  { id: "circle", label: "Circle", icon: "○" },
  { id: "polygon", label: "Polygon (click points)", icon: "⬠" },
  { id: "text", label: "Text", icon: "T" },
  { id: "freehand", label: "Freehand", icon: "✎" },
  { id: "dimension", label: "Dimension", icon: "↔" },
  { id: "eraser", label: "Eraser (click item)", icon: "⌫" },
];

const inputCls = "input !py-1.5 text-sm";
const smallBtn = "btn-ghost !px-2 !py-1 text-xs";

function download(name: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}
const fileBase = (t: string) => (t.trim() || "drawing").replace(/[^\w\- ]+/g, "").trim().replace(/\s+/g, "-") || "drawing";

/* ---------------- one element on the canvas ---------------- */

function ElementShape({ e, drawing, onPointerDown }: {
  e: DrawingElement; drawing: Drawing;
  onPointerDown: (ev: React.PointerEvent, e: DrawingElement) => void;
}) {
  const c = elementCentre(e);
  const b = elementBounds(e);
  const common = {
    stroke: e.stroke, strokeWidth: e.strokeWidth, fill: e.fill,
    onPointerDown: (ev: React.PointerEvent) => onPointerDown(ev, e),
    style: { cursor: "pointer" } as React.CSSProperties,
  };
  let body: React.ReactNode = null;
  if (e.type === "line") {
    body = (<>
      <line x1={e.x} y1={e.y} x2={e.x2} y2={e.y2} stroke="transparent" strokeWidth={16} onPointerDown={common.onPointerDown} style={common.style} />
      <line x1={e.x} y1={e.y} x2={e.x2} y2={e.y2} {...common} />
    </>);
  } else if (e.type === "rectangle") {
    body = <rect x={e.x} y={e.y} width={e.w} height={e.h} {...common} />;
  } else if (e.type === "circle") {
    body = <ellipse cx={c.x} cy={c.y} rx={e.w / 2} ry={e.h / 2} {...common} />;
  } else if (e.type === "polygon") {
    body = <polygon points={e.points.map((p) => `${p.x},${p.y}`).join(" ")} {...common} />;
  } else if (e.type === "freehand") {
    body = <polyline points={e.points.map((p) => `${p.x},${p.y}`).join(" ")} fill="none"
      stroke={e.stroke} strokeWidth={e.strokeWidth} strokeLinecap="round" strokeLinejoin="round"
      onPointerDown={common.onPointerDown} style={common.style} />;
  } else if (e.type === "text") {
    body = (<>
      <rect x={e.x} y={e.y} width={Math.max(e.w, 30)} height={Math.max(e.h, e.fontSize + 8)} fill="transparent" onPointerDown={common.onPointerDown} style={common.style} />
      <text x={e.x} y={e.y + e.fontSize} fontSize={e.fontSize} fill={e.stroke} pointerEvents="none">{e.text || e.label || "Text"}</text>
    </>);
  } else if (e.type === "dimension") {
    const label = dimensionLabel(e, drawing);
    body = (<>
      <line x1={e.x} y1={e.y} x2={e.x2} y2={e.y2} stroke="transparent" strokeWidth={16} onPointerDown={common.onPointerDown} style={common.style} />
      <line x1={e.x} y1={e.y} x2={e.x2} y2={e.y2} stroke={e.stroke} strokeWidth={e.strokeWidth} pointerEvents="none" />
      <circle cx={e.x} cy={e.y} r={3.5} fill={e.stroke} pointerEvents="none" />
      <circle cx={e.x2} cy={e.y2} r={3.5} fill={e.stroke} pointerEvents="none" />
      <rect x={c.x - label.length * 4.2 - 4} y={c.y - 22} width={label.length * 8.4 + 8} height={18} fill="#ffffff" opacity={0.85} pointerEvents="none" />
      <text x={c.x} y={c.y - 8} fontSize={14} textAnchor="middle" fill={e.stroke} pointerEvents="none">{label}</text>
    </>);
  } else if (e.type === "symbol") {
    const cone = isCameraSymbol(e.symbol) ? (() => {
      const half = ((e.fovAngle / 2) * Math.PI) / 180;
      const p = (a: number) => `${c.x + e.fovRange * Math.sin(a)},${c.y - e.fovRange * Math.cos(a)}`;
      return <polygon points={`${c.x},${c.y} ${p(-half)} ${p(half)}`}
        fill="rgba(245,158,11,0.20)" stroke="rgba(245,158,11,0.55)" strokeWidth={1} pointerEvents="none" />;
    })() : null;
    body = (<>
      {cone}
      <rect x={e.x} y={e.y} width={e.w} height={e.h} rx={8} fill="#ffffff"
        stroke={e.stroke} strokeWidth={e.strokeWidth} onPointerDown={common.onPointerDown} style={common.style} />
      <text x={c.x} y={c.y + Math.max(18, e.fontSize + 6) * 0.36}
        fontSize={Math.max(18, e.fontSize + 6)} textAnchor="middle" pointerEvents="none">
        {SYMBOL_GLYPHS[e.symbol] ?? "⬜"}
      </text>
    </>);
  }
  return (
    <g transform={e.rotation ? `rotate(${e.rotation} ${c.x} ${c.y})` : undefined}>
      {body}
      {e.label && e.type !== "dimension" && e.type !== "text" && (
        <text x={c.x} y={b.y + b.h + 16} fontSize={13} textAnchor="middle" fill="#334155" pointerEvents="none">{e.label}</text>
      )}
    </g>
  );
}

/* ---------------- main page ---------------- */

interface DragState {
  mode: "move" | "resize" | "rotate" | "pan" | "draw";
  id?: string;
  start: Point;          // canvas coords
  startClient: Point;    // screen coords (pan)
  orig?: DrawingElement;
  origDrawing: Drawing;
  recorded: boolean;
}

export default function Drawings({ readOnly }: { readOnly: boolean }) {
  const [drawing, setDrawing] = useState<Drawing>(() => templateDrawing(BUILTIN_TEMPLATES[1]));
  const [tool, setTool] = useState<Tool>("select");
  const [armedSymbol, setArmedSymbol] = useState<SymbolDef | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [activeLayer, setActiveLayer] = useState("layer-devices");
  const [stroke, setStroke] = useState("#2563eb");
  const [fill, setFill] = useState("#dbeafe");
  const [fillNone, setFillNone] = useState(true);
  const [strokeWidth, setStrokeWidth] = useState(2);
  const [fontSize, setFontSize] = useState(16);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState<Point>({ x: 0, y: 0 });
  const [grid, setGrid] = useState(true);
  const [snap, setSnap] = useState(true);
  const [draft, setDraft] = useState<DrawingElement | null>(null);
  const [polyPoints, setPolyPoints] = useState<Point[]>([]);
  const [past, setPast] = useState<Drawing[]>([]);
  const [future, setFuture] = useState<Drawing[]>([]);
  const [saved, setSaved] = useState<Drawing[]>([]);
  const [templates, setTemplates] = useState<DrawingTemplate[]>(BUILTIN_TEMPLATES);
  const [symbols, setSymbols] = useState<SymbolDef[]>(BUILTIN_SYMBOLS);
  const [templateId, setTemplateId] = useState("cctv-layout");
  const [aiDesc, setAiDesc] = useState("");
  const [explanation, setExplanation] = useState("");
  const [serverSummary, setServerSummary] = useState<CctvSummary | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const svgRef = useRef<SVGSVGElement | null>(null);
  const dragRef = useRef<DragState | null>(null);

  const selected = drawing.elements.find((e) => e.id === selectedId) ?? null;
  const localSummary = useMemo(() => localCctvSummary(drawing), [drawing]);
  const summary = serverSummary ?? localSummary;
  const layerOf = (id: string) => drawing.layers.find((l) => l.id === id);
  const editable = !readOnly;

  const refreshSaved = useCallback(async () => {
    try { setSaved(await listDrawings()); } catch { /* sidecar may not be live yet */ }
  }, []);

  useEffect(() => {
    void refreshSaved();
    listTemplates().then(setTemplates).catch(() => undefined);
    listSymbols().then(setSymbols).catch(() => undefined);
  }, [refreshSaved]);

  /* history */
  const commit = useCallback((next: Drawing) => {
    setPast((p) => [...p.slice(-59), drawing]);
    setFuture([]);
    setDrawing(next);
    setServerSummary(null);
  }, [drawing]);

  const undo = () => {
    const prev = past[past.length - 1];
    if (!prev) return;
    setPast(past.slice(0, -1)); setFuture([drawing, ...future]);
    setDrawing(prev); setSelectedId(null);
  };
  const redo = () => {
    const next = future[0];
    if (!next) return;
    setFuture(future.slice(1)); setPast([...past, drawing]);
    setDrawing(next); setSelectedId(null);
  };

  const patchDrawing = (patch: Partial<Drawing>) =>
    setDrawing((d) => ({ ...d, ...patch }));
  const patchElement = (id: string, patch: Partial<DrawingElement>) =>
    setDrawing((d) => ({ ...d, elements: d.elements.map((e) => (e.id === id ? { ...e, ...patch } : e)) }));

  const addElement = (e: DrawingElement) => {
    commit({ ...drawing, elements: [...drawing.elements, e] });
    setSelectedId(e.id);
  };
  const deleteElement = (id: string) => {
    commit({ ...drawing, elements: drawing.elements.filter((e) => e.id !== id) });
    if (selectedId === id) setSelectedId(null);
  };

  /* coordinates */
  const toCanvas = (ev: React.PointerEvent): Point => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect) return { x: 0, y: 0 };
    const raw = {
      x: (((ev.clientX - rect.left) / rect.width) * drawing.width - pan.x) / zoom,
      y: (((ev.clientY - rect.top) / rect.height) * drawing.height - pan.y) / zoom,
    };
    if (!snap) return raw;
    return { x: Math.round(raw.x / 10) * 10, y: Math.round(raw.y / 10) * 10 };
  };

  const styleFor = () => ({
    stroke, fill: fillNone ? "none" : fill, strokeWidth, fontSize, layerId: activeLayer,
  });

  const placeSymbol = (sym: SymbolDef, at: Point) => {
    addElement(newElement({
      type: "symbol", symbol: sym.id, x: at.x - 26, y: at.y - 26, w: 52, h: 52,
      label: sym.name.replace(/ camera$/, "").toUpperCase() === sym.name.toUpperCase() ? sym.name : sym.name,
      ...styleFor(), layerId: "layer-devices", fill: "none",
      stroke: sym.isCamera ? "#b45309" : stroke,
    }));
  };

  const finishPolygon = useCallback(() => {
    if (polyPoints.length >= 3) {
      addElement(newElement({ type: "polygon", points: polyPoints, ...styleFor() }));
    }
    setPolyPoints([]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [polyPoints, drawing, stroke, fill, fillNone, strokeWidth, fontSize, activeLayer]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const t = ev.target as HTMLElement;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT")) return;
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "z") { ev.preventDefault(); if (ev.shiftKey) redo(); else undo(); }
      else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "y") { ev.preventDefault(); redo(); }
      else if (editable && (ev.key === "Delete" || ev.key === "Backspace") && selectedId) deleteElement(selectedId);
      else if (ev.key === "Enter" && polyPoints.length) finishPolygon();
      else if (ev.key === "Escape") { setPolyPoints([]); setDraft(null); setArmedSymbol(null); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  /* pointer handling */
  const startDrag = (mode: DragState["mode"], ev: React.PointerEvent, orig?: DrawingElement) => {
    dragRef.current = {
      mode, id: orig?.id, start: toCanvas(ev),
      startClient: { x: ev.clientX, y: ev.clientY },
      orig: orig ? { ...orig, points: orig.points.map((p) => ({ ...p })) } : undefined,
      origDrawing: drawing, recorded: false,
    };
    (ev.target as Element).setPointerCapture?.(ev.pointerId);
  };

  const onElementDown = (ev: React.PointerEvent, e: DrawingElement) => {
    ev.stopPropagation();
    setSelectedId(e.id);
    if (!editable) return;
    if (tool === "eraser") { if (!layerOf(e.layerId)?.locked) deleteElement(e.id); return; }
    if (tool !== "select" || layerOf(e.layerId)?.locked) return;
    startDrag("move", ev, e);
  };

  const onCanvasDown = (ev: React.PointerEvent) => {
    const at = toCanvas(ev);
    if (armedSymbol && editable) {
      placeSymbol(armedSymbol, at);
      if (!ev.shiftKey) setArmedSymbol(null);
      return;
    }
    if (tool === "pan" || ev.button === 1 || !editable) { startDrag("pan", ev); return; }
    if (layerOf(activeLayer)?.locked && tool !== "select") {
      setError(`Layer "${layerOf(activeLayer)?.name}" is locked. Unlock it or pick another layer.`);
      return;
    }
    setError("");
    if (tool === "select") { setSelectedId(null); startDrag("pan", ev); return; }
    if (tool === "eraser") return;
    if (tool === "text") {
      addElement(newElement({ type: "text", x: at.x, y: at.y, w: 160, h: fontSize + 10, text: "New text", ...styleFor(), layerId: "layer-notes", fill: "none" }));
      setTool("select");
      return;
    }
    if (tool === "polygon") {
      setPolyPoints((pts) => {
        const last = pts[pts.length - 1];
        if (last && Math.hypot(last.x - at.x, last.y - at.y) < 6) return pts;
        return [...pts, at];
      });
      return;
    }
    const type = tool === "rectangle" ? "rectangle" : tool;
    const el = newElement({
      type, x: at.x, y: at.y, x2: at.x, y2: at.y, w: 0, h: 0,
      points: type === "freehand" ? [at] : [], ...styleFor(),
      layerId: tool === "dimension" ? "layer-notes" : activeLayer,
      fill: type === "line" || type === "freehand" || type === "dimension" ? "none" : (fillNone ? "none" : fill),
    });
    setDraft(el);
    startDrag("draw", ev, el);
  };

  const onCanvasMove = (ev: React.PointerEvent) => {
    const drag = dragRef.current;
    if (!drag) return;
    const at = toCanvas(ev);
    if (drag.mode === "pan") {
      const rect = svgRef.current?.getBoundingClientRect();
      if (!rect) return;
      setPan({
        x: pan.x + ((ev.clientX - drag.startClient.x) / rect.width) * drawing.width,
        y: pan.y + ((ev.clientY - drag.startClient.y) / rect.height) * drawing.height,
      });
      drag.startClient = { x: ev.clientX, y: ev.clientY };
      return;
    }
    if (!editable) return;
    if (!drag.recorded && drag.mode !== "draw") {
      setPast((p) => [...p.slice(-59), drag.origDrawing]);
      setFuture([]);
      drag.recorded = true;
    }
    const orig = drag.orig;
    if (drag.mode === "draw" && orig) {
      setDraft((d) => {
        if (!d) return d;
        if (d.type === "freehand") return { ...d, points: [...d.points, at] };
        if (d.type === "line" || d.type === "dimension") return { ...d, x2: at.x, y2: at.y };
        return { ...d, x: Math.min(orig.x, at.x), y: Math.min(orig.y, at.y), w: Math.abs(at.x - orig.x), h: Math.abs(at.y - orig.y) };
      });
      return;
    }
    if (!orig || !drag.id) return;
    const dx = at.x - drag.start.x, dy = at.y - drag.start.y;
    if (drag.mode === "move") {
      patchElement(drag.id, {
        x: orig.x + dx, y: orig.y + dy, x2: orig.x2 + dx, y2: orig.y2 + dy,
        points: orig.points.map((p) => ({ x: p.x + dx, y: p.y + dy })),
      });
    } else if (drag.mode === "resize") {
      if (orig.type === "line" || orig.type === "dimension") {
        patchElement(drag.id, { x2: at.x, y2: at.y });
      } else if ((orig.type === "polygon" || orig.type === "freehand") && orig.points.length) {
        const b = elementBounds(orig);
        const sx = Math.max(0.1, (at.x - b.x) / Math.max(1, b.w));
        const sy = Math.max(0.1, (at.y - b.y) / Math.max(1, b.h));
        patchElement(drag.id, { points: orig.points.map((p) => ({ x: b.x + (p.x - b.x) * sx, y: b.y + (p.y - b.y) * sy })) });
      } else {
        patchElement(drag.id, { w: Math.max(12, at.x - orig.x), h: Math.max(12, at.y - orig.y) });
      }
    } else if (drag.mode === "rotate") {
      const c = elementCentre(orig);
      let deg = (Math.atan2(at.y - c.y, at.x - c.x) * 180) / Math.PI + 90;
      if (ev.shiftKey) deg = Math.round(deg / 15) * 15;
      patchElement(drag.id, { rotation: Math.round(((deg + 540) % 360) - 180) });
    }
  };

  const onCanvasUp = () => {
    const drag = dragRef.current;
    dragRef.current = null;
    if (drag?.mode === "draw" && draft) {
      const ok = draft.type === "freehand" ? draft.points.length > 1
        : draft.type === "line" || draft.type === "dimension"
          ? Math.hypot(draft.x2 - draft.x, draft.y2 - draft.y) > 4
          : draft.w > 4 && draft.h > 4;
      if (ok && editable) addElement(draft);
      setDraft(null);
    }
  };

  const onWheel = (ev: React.WheelEvent) => {
    setZoom((z) => Math.min(3, Math.max(0.25, z * (ev.deltaY < 0 ? 1.1 : 0.9))));
  };

  /* save / load / AI / export */
  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(""); }
  };

  const ensureSaved = async (): Promise<string> => {
    const savedDrawing = drawing.id ? await updateDrawing(drawing) : await createDrawing(drawing);
    // Keep the local pixel canvas; only adopt the id (the sidecar
    // stores unit-space shapes, converting back could shift things).
    const merged = { ...drawing, id: savedDrawing.id ?? drawing.id };
    setDrawing(merged);
    void refreshSaved();
    if (!merged.id) throw new Error("Saved, but the sidecar gave no drawing id.");
    return merged.id;
  };

  const doSave = () => run("save", async () => {
    await ensureSaved();
    setNotice("Drawing saved.");
  });

  const doNew = () => {
    if (drawing.elements.length && !window.confirm("Start a new blank drawing? Unsaved changes will be lost.")) return;
    commit(blankDrawing());
    setSelectedId(null); setExplanation("");
  };

  const doLoad = (d: Drawing) => {
    // List rows are summaries; fetch the full drawing when shapes
    // are missing so we never wipe the canvas with an empty plan.
    if (d.id && d.elements.length === 0 && (d.shapeCount ?? 0) > 0) {
      void run("load", async () => {
        const full = await getDrawing(d.id!);
        commit({ ...full, id: d.id });
        setSelectedId(null); setExplanation("");
        setNotice(`Opened "${full.title}".`);
      });
      return;
    }
    commit(d);
    setSelectedId(null); setExplanation("");
    setNotice(`Opened "${d.title}".`);
  };

  const doDeleteSaved = (d: Drawing) => {
    if (!d.id || !window.confirm(`Delete saved drawing "${d.title}"?`)) return;
    void run("delete", async () => {
      await deleteDrawing(d.id!);
      if (drawing.id === d.id) patchDrawing({ id: undefined });
      await refreshSaved();
      setNotice("Drawing deleted.");
    });
  };

  const applyTemplate = () => {
    const t = templates.find((x) => x.id === templateId) ?? BUILTIN_TEMPLATES[0];
    if (drawing.elements.length && !window.confirm(`Replace this drawing with the "${t.name}" template?`)) return;
    commit(templateDrawing(t));
    setSelectedId(null);
    setNotice(`Template "${t.name}" loaded. Edit it, then Save.`);
  };

  const doAiLayout = () => run("ai", async () => {
    if (!aiDesc.trim()) throw new Error("Describe the place first, e.g. \"small shop, entrance at front, counter, store room at back, 4 cameras\".");
    const made = await aiLayout(aiDesc.trim(), templateId);
    commit({ ...made, id: undefined, title: made.title === "Untitled drawing" ? drawing.title : made.title,
      space: drawing.space, quotation: drawing.quotation, project: drawing.project, goal: drawing.goal });
    setSelectedId(null);
    setNotice("AI layout created. Check it, move things, then Save.");
  });

  const doExplain = () => run("explain", async () => {
    const id = drawing.id ?? (await ensureSaved());
    setExplanation(await explainDrawing(id));
  });

  const doCctvRefresh = () => run("cctv", async () => {
    const id = drawing.id ?? (await ensureSaved());
    setServerSummary(await cctvSummary(id, drawing));
    setNotice("CCTV summary updated from the saved drawing.");
  });

  const doAddToQuotation = () => run("quotation", async () => {
    if (!drawing.quotation.trim()) throw new Error("Type the quotation ID in the link fields first.");
    const id = drawing.id ?? (await ensureSaved());
    setNotice(await addToQuotation(id, drawing.quotation.trim()));
  });

  const doSaveToLibrary = () => run("library", async () => {
    const id = drawing.id ?? (await ensureSaved());
    setNotice(await saveToLibrary(id));
  });

  const doExportSvg = () => run("svg", async () => {
    let svg: string;
    if (drawing.id) {
      try { svg = await exportSvg(drawing.id); }
      catch { svg = buildSvgString(drawing); }
    } else svg = buildSvgString(drawing);
    download(`${fileBase(drawing.title)}.svg`, new Blob([svg], { type: "image/svg+xml" }));
    setNotice("SVG downloaded.");
  });

  const doExportPng = () => run("png", async () => {
    const svg = buildSvgString(drawing);
    const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
    try {
      const img = new Image();
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("Could not render the drawing as PNG."));
        img.src = url;
      });
      const scale = 2;
      const canvas = document.createElement("canvas");
      canvas.width = drawing.width * scale; canvas.height = drawing.height * scale;
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new Error("Canvas is not available in this browser.");
      ctx.fillStyle = "#ffffff"; ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise<Blob | null>((r) => canvas.toBlob(r, "image/png"));
      if (!blob) throw new Error("Could not create the PNG file.");
      download(`${fileBase(drawing.title)}.png`, blob);
      setNotice("PNG downloaded.");
    } finally { URL.revokeObjectURL(url); }
  });

  const doPrint = () => {
    const w = window.open("", "_blank");
    if (!w) { setError("Print window was blocked. Allow pop-ups, or download the PNG/SVG instead."); return; }
    const escHtml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const items = summary.items.map((i) => `<li>${i.qty} × ${escHtml(i.label)}</li>`).join("");
    w.document.write(`<!doctype html><title>${escHtml(drawing.title)}</title>`
      + `<style>body{font-family:sans-serif;margin:24px}svg{max-width:100%;height:auto;border:1px solid #ccc}</style>`
      + `<h1>${escHtml(drawing.title)}</h1>${buildSvgString(drawing)}`
      + (items ? `<h2>Device summary</h2><ul>${items}</ul>` : "")
      + `<p>Printed from LocalBotz Design Drawings. Choose "Save as PDF" in the print window for a PDF file.</p>`);
    w.document.close();
    w.focus();
    setTimeout(() => w.print(), 300);
  };

  const applyStyle = (patch: Partial<DrawingElement>) => {
    if (selected && editable && !layerOf(selected.layerId)?.locked) patchElement(selected.id, patch);
  };

  const symbolGroups = useMemo(() => {
    const groups = new Map<string, SymbolDef[]>();
    for (const s of symbols) groups.set(s.category, [...(groups.get(s.category) ?? []), s]);
    return [...groups.entries()];
  }, [symbols]);

  const visibleElements = drawing.elements.filter((e) => layerOf(e.layerId)?.visible !== false);
  const selBounds = selected ? elementBounds(selected) : null;
  const selCentre = selected ? elementCentre(selected) : null;

  return (
    <div className="p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Design Drawings</h1>
          <p className="page-sub">Draw floor plans and CCTV layouts. Place cameras, see their view, count devices, export and quote.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button className="btn-ghost text-sm" onClick={undo} disabled={!past.length || !editable}>↩ Undo</button>
          <button className="btn-ghost text-sm" onClick={redo} disabled={!future.length || !editable}>↪ Redo</button>
          <button className="btn-ghost text-sm" onClick={doNew} disabled={!editable}>New</button>
          <button className="btn-primary text-sm" onClick={doSave} disabled={!editable || busy !== ""}>
            {busy === "save" ? "Saving…" : drawing.id ? "Save changes" : "Save drawing"}
          </button>
        </div>
      </div>

      {readOnly && <p className="mt-3 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">Read-only mode: you can view, zoom and export, but not edit or save.</p>}
      {error && <p className="mt-3 rounded-md border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">{error}</p>}
      {notice && <p className="mt-3 rounded-md border border-emerald-300 bg-emerald-50 px-3 py-2 text-sm text-emerald-800 dark:bg-emerald-950 dark:text-emerald-100">{notice}</p>}

      <div className="mt-4 grid gap-4 xl:grid-cols-[230px_minmax(0,1fr)_300px]">
        {/* left: tools, style, symbols, layers */}
        <div className="space-y-4">
          <section className="card !p-3">
            <h2 className="section-title">Tools</h2>
            <div className="grid grid-cols-2 gap-1.5">
              {TOOLS.map((t) => (
                <button key={t.id} title={t.label} disabled={!editable && t.id !== "select" && t.id !== "pan"}
                  className={`${smallBtn} text-left ${tool === t.id && !armedSymbol ? "!border-blue-500 font-bold" : ""}`}
                  onClick={() => { setTool(t.id); setArmedSymbol(null); }}>
                  {t.icon} {t.label.split(" (")[0]}
                </button>
              ))}
            </div>
            {tool === "polygon" && (
              <button className="btn-primary mt-2 w-full text-sm" onClick={finishPolygon} disabled={polyPoints.length < 3}>
                Finish polygon ({polyPoints.length} points)
              </button>
            )}
            <div className="mt-3 space-y-2 text-sm">
              <label className="flex items-center justify-between gap-2">Line colour
                <input type="color" value={stroke} disabled={!editable}
                  onChange={(e) => { setStroke(e.target.value); applyStyle({ stroke: e.target.value }); }} /></label>
              <label className="flex items-center justify-between gap-2">Fill colour
                <input type="color" value={fill} disabled={!editable || fillNone}
                  onChange={(e) => { setFill(e.target.value); applyStyle({ fill: e.target.value }); }} /></label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={fillNone} disabled={!editable}
                  onChange={(e) => { setFillNone(e.target.checked); applyStyle({ fill: e.target.checked ? "none" : fill }); }} />
                No fill (transparent)</label>
              <label className="block">Line thickness: {strokeWidth}
                <input type="range" min={1} max={10} value={strokeWidth} disabled={!editable} className="w-full"
                  onChange={(e) => { setStrokeWidth(Number(e.target.value)); applyStyle({ strokeWidth: Number(e.target.value) }); }} /></label>
              <label className="block">Text size: {fontSize}
                <input type="range" min={10} max={48} value={fontSize} disabled={!editable} className="w-full"
                  onChange={(e) => { setFontSize(Number(e.target.value)); applyStyle({ fontSize: Number(e.target.value) }); }} /></label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={grid} onChange={(e) => setGrid(e.target.checked)} /> Show grid</label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={snap} onChange={(e) => setSnap(e.target.checked)} /> Snap to grid</label>
            </div>
          </section>

          <section className="card !p-3">
            <h2 className="section-title">Symbols</h2>
            <p className="mb-2 text-xs opacity-70">Pick a symbol, then click on the plan to place it. Hold Shift to place many.</p>
            {symbolGroups.map(([category, list]) => (
              <div key={category} className="mb-2">
                <p className="text-xs font-bold uppercase opacity-60">{category}</p>
                <div className="mt-1 grid grid-cols-2 gap-1.5">
                  {list.map((s) => (
                    <button key={s.id} disabled={!editable} title={`Place ${s.name}`}
                      className={`${smallBtn} text-left ${armedSymbol?.id === s.id ? "!border-amber-500 font-bold" : ""}`}
                      onClick={() => setArmedSymbol(armedSymbol?.id === s.id ? null : s)}>
                      {s.glyph} {s.name}
                    </button>
                  ))}
                </div>
              </div>
            ))}
            {armedSymbol && <p className="text-xs font-semibold text-amber-700 dark:text-amber-300">Now click on the plan to place: {armedSymbol.name}</p>}
          </section>

          <section className="card !p-3">
            <h2 className="section-title">Layers</h2>
            <div className="space-y-1.5">
              {drawing.layers.map((l) => (
                <div key={l.id} className={`flex items-center gap-1.5 rounded-md border px-2 py-1 ${activeLayer === l.id ? "border-blue-500" : "border-transparent"}`}>
                  <button className="flex-1 text-left text-sm" onClick={() => setActiveLayer(l.id)} title="Draw on this layer">
                    {activeLayer === l.id ? "● " : "○ "}{l.name}
                  </button>
                  <button className={smallBtn} title={l.visible ? "Hide layer" : "Show layer"}
                    onClick={() => patchDrawing({ layers: drawing.layers.map((x) => x.id === l.id ? { ...x, visible: !x.visible } : x) })}>
                    {l.visible ? "👁" : "🚫"}</button>
                  <button className={smallBtn} title={l.locked ? "Unlock layer" : "Lock layer"} disabled={!editable}
                    onClick={() => patchDrawing({ layers: drawing.layers.map((x) => x.id === l.id ? { ...x, locked: !x.locked } : x) })}>
                    {l.locked ? "🔒" : "🔓"}</button>
                </div>
              ))}
            </div>
            <button className="btn-ghost mt-2 w-full text-sm" disabled={!editable}
              onClick={() => {
                const id = uid("layer");
                patchDrawing({ layers: [...drawing.layers, { id, name: `Layer ${drawing.layers.length + 1}`, visible: true, locked: false }] });
                setActiveLayer(id);
              }}>+ Add layer</button>
            <p className="mt-1 text-xs opacity-70">New shapes go on the ● layer. Cameras go on Devices, notes on Notes.</p>
          </section>
        </div>

        {/* centre: canvas */}
        <section className="card !p-3">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <input className={`${inputCls} min-w-52 flex-1 font-semibold`} value={drawing.title} disabled={!editable}
              onChange={(e) => patchDrawing({ title: e.target.value })} placeholder="Drawing title" />
            <button className={smallBtn} onClick={() => setZoom((z) => Math.max(0.25, z * 0.85))}>− Zoom</button>
            <span className="text-xs">{Math.round(zoom * 100)}%</span>
            <button className={smallBtn} onClick={() => setZoom((z) => Math.min(3, z * 1.18))}>+ Zoom</button>
            <button className={smallBtn} onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); }}>Reset view</button>
          </div>
          <p className="mb-2 text-xs opacity-70">
            Mouse wheel zooms. Drag empty space to pan. Select an item to move it; drag its corner to resize, the top dot to rotate (Shift = 15° steps). Delete key removes it.
          </p>
          <div className="overflow-hidden rounded-md border border-slate-300 bg-slate-200 dark:border-slate-600 dark:bg-slate-800">
            <svg ref={svgRef} viewBox={`0 0 ${drawing.width} ${drawing.height}`}
              className="block h-auto w-full touch-none select-none"
              style={{ cursor: armedSymbol ? "copy" : tool === "pan" ? "grab" : tool === "select" ? "default" : "crosshair" }}
              onPointerDown={onCanvasDown} onPointerMove={onCanvasMove}
              onPointerUp={onCanvasUp} onPointerLeave={onCanvasUp}
              onWheel={onWheel} onDoubleClick={() => { if (tool === "polygon") finishPolygon(); }}>
              <defs>
                <pattern id="drawings-grid" width={20} height={20} patternUnits="userSpaceOnUse">
                  <path d="M20 0H0V20" fill="none" stroke="#e2e8f0" strokeWidth={1} />
                </pattern>
              </defs>
              <g transform={`translate(${pan.x} ${pan.y}) scale(${zoom})`}>
                <rect x={0} y={0} width={drawing.width} height={drawing.height} fill="#ffffff" />
                {grid && <rect x={0} y={0} width={drawing.width} height={drawing.height} fill="url(#drawings-grid)" pointerEvents="none" />}
                {visibleElements.map((e) => (
                  <ElementShape key={e.id} e={e} drawing={drawing} onPointerDown={onElementDown} />
                ))}
                {draft && <ElementShape e={draft} drawing={drawing} onPointerDown={() => undefined} />}
                {polyPoints.length > 0 && (
                  <g pointerEvents="none">
                    <polyline points={polyPoints.map((p) => `${p.x},${p.y}`).join(" ")} fill="rgba(37,99,235,0.08)" stroke={stroke} strokeWidth={strokeWidth} />
                    {polyPoints.map((p, i) => <circle key={i} cx={p.x} cy={p.y} r={4} fill={stroke} />)}
                  </g>
                )}
                {selected && selBounds && selCentre && layerOf(selected.layerId)?.visible !== false && (
                  <g transform={selected.rotation ? `rotate(${selected.rotation} ${selCentre.x} ${selCentre.y})` : undefined}>
                    <rect x={selBounds.x - 6} y={selBounds.y - 6} width={selBounds.w + 12} height={selBounds.h + 12}
                      fill="none" stroke="#2563eb" strokeWidth={1.5 / zoom} strokeDasharray="6 4" pointerEvents="none" />
                    {editable && !layerOf(selected.layerId)?.locked && (<>
                      <line x1={selCentre.x} y1={selBounds.y - 6} x2={selCentre.x} y2={selBounds.y - 30} stroke="#2563eb" strokeWidth={1.5 / zoom} pointerEvents="none" />
                      <circle cx={selCentre.x} cy={selBounds.y - 36} r={8 / zoom} fill="#ffffff" stroke="#2563eb" strokeWidth={2 / zoom}
                        style={{ cursor: "grab" }} onPointerDown={(ev) => { ev.stopPropagation(); startDrag("rotate", ev, selected); }}>
                        <title>Drag to rotate</title>
                      </circle>
                      <rect x={selBounds.x + selBounds.w - 2} y={selBounds.y + selBounds.h - 2} width={16 / zoom} height={16 / zoom}
                        fill="#2563eb" style={{ cursor: "nwse-resize" }}
                        onPointerDown={(ev) => { ev.stopPropagation(); startDrag("resize", ev, selected); }}>
                        <title>Drag to resize</title>
                      </rect>
                    </>)}
                  </g>
                )}
              </g>
            </svg>
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <button className="btn-ghost text-sm" onClick={doExportPng} disabled={busy !== ""}>{busy === "png" ? "Making PNG…" : "⬇ PNG image"}</button>
            <button className="btn-ghost text-sm" onClick={doExportSvg} disabled={busy !== ""}>{busy === "svg" ? "Making SVG…" : "⬇ SVG file"}</button>
            <button className="btn-ghost text-sm" onClick={doPrint}>🖨 Print / PDF</button>
            <button className="btn-ghost text-sm" onClick={doSaveToLibrary} disabled={!editable || busy !== ""}>
              {busy === "library" ? "Saving…" : "Save to Library"}</button>
            <span className="ml-auto self-center text-xs opacity-70">{drawing.elements.length} items · {drawing.width}×{drawing.height}</span>
          </div>
        </section>

        {/* right: inspector, links, templates, saved, AI, CCTV */}
        <div className="space-y-4">
          <section className="card !p-3">
            <h2 className="section-title">Selected item</h2>
            {!selected ? (
              <p className="text-sm opacity-70">Nothing selected. Click an item on the plan.</p>
            ) : (
              <div className="space-y-2 text-sm">
                <p className="font-semibold">
                  {selected.type === "symbol" ? `${SYMBOL_GLYPHS[selected.symbol] ?? ""} ${symbols.find((s) => s.id === selected.symbol)?.name ?? selected.symbol}` : selected.type}
                  <span className="ml-2 text-xs font-normal opacity-60">on {layerOf(selected.layerId)?.name ?? selected.layerId}</span>
                </p>
                <label className="block">Label
                  <input className={inputCls} value={selected.label} disabled={!editable}
                    onChange={(e) => patchElement(selected.id, { label: e.target.value })}
                    placeholder={selected.type === "dimension" ? "Leave empty for auto length" : "e.g. CAM 1"} /></label>
                {(selected.type === "text" || selected.symbol === "callout") && (
                  <label className="block">Text
                    <textarea className={inputCls} rows={2} value={selected.text} disabled={!editable}
                      onChange={(e) => patchElement(selected.id, { text: e.target.value })} /></label>
                )}
                {selected.type === "symbol" && isCameraSymbol(selected.symbol) && (
                  <>
                    <label className="block">Camera view angle: {selected.fovAngle}°
                      <input type="range" min={20} max={180} value={selected.fovAngle} disabled={!editable} className="w-full"
                        onChange={(e) => patchElement(selected.id, { fovAngle: Number(e.target.value) })} /></label>
                    <label className="block">Camera view range: {(selected.fovRange / Math.max(1, drawing.pixelsPerUnit)).toFixed(1)} {drawing.unit}
                      <input type="range" min={40} max={420} step={10} value={selected.fovRange} disabled={!editable} className="w-full"
                        onChange={(e) => patchElement(selected.id, { fovRange: Number(e.target.value) })} /></label>
                    <p className="text-xs opacity-70">Rotate the camera to aim the orange view cone.</p>
                  </>
                )}
                <div className="grid grid-cols-3 gap-2">
                  {(["x", "y", "rotation"] as const).map((k) => (
                    <label key={k} className="block text-xs">{k === "rotation" ? "Rotate °" : k.toUpperCase()}
                      <input type="number" className={inputCls} value={Math.round(selected[k])} disabled={!editable}
                        onChange={(e) => {
                          const v = Number(e.target.value) || 0;
                          const d = v - selected[k];
                          patchElement(selected.id, k === "rotation" ? { rotation: v }
                            : k === "x" ? { x: v, x2: selected.x2 + d, points: selected.points.map((p) => ({ ...p, x: p.x + d })) }
                            : { y: v, y2: selected.y2 + d, points: selected.points.map((p) => ({ ...p, y: p.y + d })) });
                        }} /></label>
                  ))}
                  {selected.type !== "line" && selected.type !== "dimension" && (["w", "h"] as const).map((k) => (
                    <label key={k} className="block text-xs">{k === "w" ? "Width" : "Height"}
                      <input type="number" min={8} className={inputCls} value={Math.round(selected[k])} disabled={!editable}
                        onChange={(e) => patchElement(selected.id, { [k]: Math.max(8, Number(e.target.value) || 8) })} /></label>
                  ))}
                </div>
                <label className="block text-xs">Move to layer
                  <select className={inputCls} value={selected.layerId} disabled={!editable}
                    onChange={(e) => patchElement(selected.id, { layerId: e.target.value })}>
                    {drawing.layers.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
                  </select></label>
                <div className="flex flex-wrap gap-1.5">
                  <button className={smallBtn} disabled={!editable}
                    onClick={() => addElement({ ...selected, id: uid("el"), x: selected.x + 24, y: selected.y + 24, x2: selected.x2 + 24, y2: selected.y2 + 24, points: selected.points.map((p) => ({ x: p.x + 24, y: p.y + 24 })) })}>
                    Duplicate</button>
                  <button className={smallBtn} disabled={!editable}
                    onClick={() => commit({ ...drawing, elements: [...drawing.elements.filter((e) => e.id !== selected.id), selected] })}>
                    Bring to front</button>
                  <button className={`${smallBtn} !border-red-400 text-red-600`} disabled={!editable}
                    onClick={() => deleteElement(selected.id)}>Delete item</button>
                </div>
              </div>
            )}
            <div className="mt-3 grid grid-cols-2 gap-2 border-t pt-3 text-sm dark:border-slate-700">
              <label className="block text-xs">Dimension unit
                <select className={inputCls} value={drawing.unit} disabled={!editable}
                  onChange={(e) => {
                    const unit = e.target.value === "ft" ? "ft" : "m";
                    if (unit === drawing.unit) return;
                    patchDrawing({ unit, pixelsPerUnit: Math.round((unit === "ft" ? drawing.pixelsPerUnit / 3.28084 : drawing.pixelsPerUnit * 3.28084) * 10) / 10 });
                  }}>
                  <option value="m">Metres (m)</option>
                  <option value="ft">Feet (ft)</option>
                </select></label>
              <label className="block text-xs">Pixels = 1 {drawing.unit}
                <input type="number" min={1} className={inputCls} value={drawing.pixelsPerUnit} disabled={!editable}
                  onChange={(e) => patchDrawing({ pixelsPerUnit: Math.max(1, Number(e.target.value) || 1) })} /></label>
            </div>
          </section>

          <section className="card !p-3">
            <h2 className="section-title">Link this drawing</h2>
            <div className="space-y-2 text-sm">
              {([["space", "Space (name or ID)"], ["quotation", "Quotation ID"], ["project", "Project"], ["goal", "Goal"]] as const).map(([k, label]) => (
                <label key={k} className="block text-xs">{label}
                  <input className={inputCls} value={drawing[k]} disabled={!editable}
                    onChange={(e) => patchDrawing({ [k]: e.target.value })} placeholder={label} /></label>
              ))}
              <label className="block text-xs">Notes
                <textarea className={inputCls} rows={2} value={drawing.description} disabled={!editable}
                  onChange={(e) => patchDrawing({ description: e.target.value })} placeholder="Site notes, client wishes…" /></label>
            </div>
          </section>

          <section className="card !p-3">
            <h2 className="section-title">📹 CCTV summary</h2>
            <p className="text-sm">
              <strong>{summary.cameras}</strong> cameras
              {" "}({summary.bullet} bullet · {summary.dome} dome · {summary.ptz} PTZ)
              {" "}· {summary.nvr} NVR · {summary.switches} switches
            </p>
            {summary.items.length ? (
              <ul className="mt-2 space-y-1 text-sm">
                {summary.items.map((i, idx) => (
                  <li key={idx} className="flex justify-between gap-2"><span>{i.label}{i.note ? ` — ${i.note}` : ""}</span><strong>× {i.qty}</strong></li>
                ))}
              </ul>
            ) : <p className="mt-2 text-sm opacity-70">No devices yet. Place cameras and an NVR from Symbols.</p>}
            {summary.notes.map((n, i) => <p key={i} className="mt-1 text-xs text-amber-700 dark:text-amber-300">⚠ {n}</p>)}
            <div className="mt-3 flex flex-wrap gap-2">
              <button className="btn-ghost text-sm" onClick={doCctvRefresh} disabled={busy !== ""}>
                {busy === "cctv" ? "Counting…" : "Refresh count"}</button>
              <button className="btn-primary text-sm" onClick={doAddToQuotation} disabled={!editable || busy !== ""}>
                {busy === "quotation" ? "Adding…" : "Add items to quotation"}</button>
            </div>
            <p className="mt-1 text-xs opacity-70">Uses the Quotation ID from the link fields above. The drawing saves first if needed.</p>
          </section>

          <CadPanel
            shapes={drawing.elements}
            layers={drawing.layers}
            title={drawing.title}
            readOnly={readOnly}
            onNotice={setNotice}
            onImportShapes={(shapes, layers) => {
              const known = new Set(drawing.layers.map((l) => l.id));
              commit({
                ...drawing,
                layers: [
                  ...drawing.layers,
                  ...layers.filter((l) => !known.has(l.id)),
                ],
                elements: [...drawing.elements, ...shapes],
              });
              setSelectedId(null);
            }}
          />

          <section className="card !p-3">
            <h2 className="section-title">Templates</h2>
            <select className={inputCls} value={templateId} onChange={(e) => setTemplateId(e.target.value)}>
              {templates.map((t) => <option key={t.id} value={t.id}>{t.category} — {t.name}</option>)}
            </select>
            <p className="mt-1 text-xs opacity-70">{templates.find((t) => t.id === templateId)?.description}</p>
            <button className="btn-ghost mt-2 w-full text-sm" onClick={applyTemplate} disabled={!editable}>Use this template</button>
          </section>

          <section className="card !p-3">
            <h2 className="section-title">✨ AI help</h2>
            <textarea className={inputCls} rows={3} value={aiDesc} disabled={!editable}
              onChange={(e) => setAiDesc(e.target.value)}
              placeholder="Describe the place: small shop, entrance at front, counter, store room at back, office, 6 cameras…" />
            <div className="mt-2 flex flex-wrap gap-2">
              <button className="btn-primary text-sm" onClick={doAiLayout} disabled={!editable || busy !== ""}>
                {busy === "ai" ? "Drawing…" : "Generate layout"}</button>
              <button className="btn-ghost text-sm" onClick={doExplain} disabled={busy !== ""}>
                {busy === "explain" ? "Reading…" : "Explain this drawing"}</button>
            </div>
            {explanation && <p className="mt-2 whitespace-pre-wrap rounded-md bg-slate-100 p-2 text-sm dark:bg-slate-800">{explanation}</p>}
          </section>

          <section className="card !p-3">
            <div className="flex items-center justify-between">
              <h2 className="section-title !mb-0">Saved drawings</h2>
              <button className={smallBtn} onClick={() => void refreshSaved()}>Refresh</button>
            </div>
            {saved.length === 0 ? (
              <p className="mt-2 text-sm opacity-70">None saved yet. Draw something and press Save drawing.</p>
            ) : (
              <ul className="mt-2 space-y-1.5">
                {saved.map((d) => (
                  <li key={d.id ?? d.title} className={`flex items-center gap-2 rounded-md border px-2 py-1.5 ${drawing.id && d.id === drawing.id ? "border-blue-500" : "border-transparent"}`}>
                    <button className="min-w-0 flex-1 text-left" onClick={() => doLoad(d)}>
                      <span className="block truncate text-sm font-semibold">{d.title}</span>
                      <span className="block text-xs opacity-60">
                        {d.shapeCount ?? d.elements.length} items{d.project ? ` · ${d.project}` : ""}{d.quotation ? ` · Q: ${d.quotation}` : ""}
                      </span>
                    </button>
                    <button className={`${smallBtn} !border-red-400 text-red-600`} disabled={!editable || !d.id}
                      onClick={() => doDeleteSaved(d)}>Delete</button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
