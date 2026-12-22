import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ANNOTATION_COLORS,
  MAX_PAGES_PER_SHEET,
  clamp01,
  dataUrlBase64,
  extOf,
  feedback,
  formatTimestamp,
  readFileBase64,
  type Annotation,
  type AnnotationKind,
  type FeedbackPage,
  type NewAnnotation,
  type PageStatus,
  type Sheet,
  type SheetSummary,
} from "../lib/feedback";

/**
 * Annotate — Visual Feedback sheets.
 *
 * Original Webginet Team implementation. Import screenshots (file,
 * clipboard paste or drag-and-drop) or grab a frame from a video,
 * mark them up with numbered point / box / circle / arrow / text /
 * drag-reposition annotations, review each page as pending / done /
 * changed, then generate a plain-text change list, send it to the
 * Coding Agent, or export the whole sheet as a zip package.
 *
 * Honest limit: this page cannot capture your desktop screen.
 * Screenshots must be imported, pasted or dropped in.
 */

type Tool = AnnotationKind;

const TOOLS: { id: Tool; label: string; hint: string }[] = [
  { id: "point", label: "Point", hint: "Click a spot to drop a numbered pin." },
  { id: "box", label: "Box", hint: "Drag to draw a box around the problem." },
  { id: "circle", label: "Circle", hint: "Drag to circle the problem." },
  { id: "arrow", label: "Arrow", hint: "Drag from the note towards the problem." },
  { id: "text", label: "Text", hint: "Click a spot; your note shows beside the marker." },
  {
    id: "drag",
    label: "Drag / move",
    hint: "Drag an existing box to where it should be — or draw a box first, then drag it. Before/after is recorded.",
  },
];

const STATUSES: { id: PageStatus; label: string }[] = [
  { id: "pending", label: "Pending" },
  { id: "done", label: "Done" },
  { id: "changed", label: "Changed" },
];

const inputCls = "input w-full !py-1.5 text-sm";
const smallBtn = "btn-ghost !px-2.5 !py-1 text-xs";
const primaryBtn = "btn-primary !px-3 !py-1.5 text-sm";

interface Pt {
  x: number;
  y: number;
}

/** Geometry being drawn / moved right now (normalized 0–1). */
interface Draft {
  kind: Tool;
  start: Pt;
  current: Pt;
  /** For drag-move: the box being moved and where it started. */
  moveBox?: { x: number; y: number; w: number; h: number };
  moveAnnotationId?: string;
  /** True when this draft is a freshly drawn box waiting to be moved. */
  awaitingMove?: boolean;
}

function statusBadge(status: string): string {
  if (status === "done")
    return "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-200";
  if (status === "changed")
    return "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200";
  return "bg-gray-100 text-gray-700 dark:bg-slate-800 dark:text-slate-300";
}

const pct = (v: number) => `${Math.round(v * 100)}%`;
const signedPct = (v: number) => `${v >= 0 ? "+" : "−"}${Math.abs(Math.round(v * 100))}%`;

function boxOf(a: Annotation): { x: number; y: number; w: number; h: number } {
  return { x: a.x, y: a.y, w: a.w ?? 0.08, h: a.h ?? 0.08 };
}

function insideBox(p: Pt, b: { x: number; y: number; w: number; h: number }) {
  return p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h;
}

/** Where the numbered marker sits for an annotation. */
function markerAt(a: Annotation): Pt {
  return { x: a.x, y: a.y };
}

/** SVG shape for one annotation, in a 0–100 viewBox stretched over
 * the image (preserveAspectRatio="none"), so coords are pct values. */
function AnnotationShape({ a, selected }: { a: Annotation; selected: boolean }) {
  const color = a.status === "done" ? "#16a34a" : a.color || "#e11d48";
  const common = {
    stroke: color,
    strokeWidth: selected ? 3 : 2,
    vectorEffect: "non-scaling-stroke" as const,
    opacity: a.status === "done" && !selected ? 0.55 : 1,
  };
  const b = boxOf(a);
  if (a.kind === "box") {
    return (
      <rect
        x={b.x * 100}
        y={b.y * 100}
        width={b.w * 100}
        height={b.h * 100}
        fill={`${color}22`}
        {...common}
      />
    );
  }
  if (a.kind === "circle") {
    return (
      <ellipse
        cx={(b.x + b.w / 2) * 100}
        cy={(b.y + b.h / 2) * 100}
        rx={(b.w / 2) * 100}
        ry={(b.h / 2) * 100}
        fill={`${color}22`}
        {...common}
      />
    );
  }
  if (a.kind === "arrow") {
    const x1 = a.x * 100;
    const y1 = a.y * 100;
    const x2 = (a.x2 ?? a.x) * 100;
    const y2 = (a.y2 ?? a.y) * 100;
    const ang = Math.atan2(y2 - y1, x2 - x1);
    const head = 3.2;
    const p = (da: number) =>
      `${x2 - head * Math.cos(ang + da)},${y2 - head * Math.sin(ang + da)}`;
    return (
      <g {...common}>
        <line x1={x1} y1={y1} x2={x2} y2={y2} />
        <polygon
          points={`${x2},${y2} ${p(0.45)} ${p(-0.45)}`}
          fill={color}
          stroke="none"
        />
      </g>
    );
  }
  if (a.kind === "drag") {
    const from = a.drag?.from ?? { x: a.x, y: a.y };
    return (
      <g>
        {/* Ghost of the old position. */}
        <rect
          x={from.x * 100}
          y={from.y * 100}
          width={b.w * 100}
          height={b.h * 100}
          fill="none"
          stroke={color}
          strokeDasharray="4 3"
          strokeWidth={selected ? 3 : 2}
          vectorEffect="non-scaling-stroke"
          opacity={0.65}
        />
        <line
          x1={(from.x + b.w / 2) * 100}
          y1={(from.y + b.h / 2) * 100}
          x2={(b.x + b.w / 2) * 100}
          y2={(b.y + b.h / 2) * 100}
          stroke={color}
          strokeDasharray="4 3"
          strokeWidth={2}
          vectorEffect="non-scaling-stroke"
        />
        {/* New position. */}
        <rect
          x={b.x * 100}
          y={b.y * 100}
          width={b.w * 100}
          height={b.h * 100}
          fill={`${color}22`}
          {...common}
        />
      </g>
    );
  }
  // point / text / anything else: a ring at the anchor.
  return (
    <circle
      cx={a.x * 100}
      cy={a.y * 100}
      r={1.4}
      fill={`${color}33`}
      {...common}
    />
  );
}

function DraftShape({ draft, color }: { draft: Draft; color: string }) {
  const common = {
    stroke: color,
    strokeWidth: 2,
    strokeDasharray: "5 3",
    vectorEffect: "non-scaling-stroke" as const,
  };
  if (draft.moveBox) {
    const dx = draft.current.x - draft.start.x;
    const dy = draft.current.y - draft.start.y;
    const b = draft.moveBox;
    return (
      <g>
        <rect
          x={b.x * 100}
          y={b.y * 100}
          width={b.w * 100}
          height={b.h * 100}
          fill="none"
          opacity={0.6}
          {...common}
        />
        <rect
          x={(b.x + dx) * 100}
          y={(b.y + dy) * 100}
          width={b.w * 100}
          height={b.h * 100}
          fill={`${color}22`}
          {...common}
        />
      </g>
    );
  }
  const x = Math.min(draft.start.x, draft.current.x) * 100;
  const y = Math.min(draft.start.y, draft.current.y) * 100;
  const w = Math.abs(draft.current.x - draft.start.x) * 100;
  const h = Math.abs(draft.current.y - draft.start.y) * 100;
  if (draft.kind === "circle") {
    return (
      <ellipse cx={x + w / 2} cy={y + h / 2} rx={w / 2} ry={h / 2} fill={`${color}22`} {...common} />
    );
  }
  if (draft.kind === "arrow") {
    return (
      <line
        x1={draft.start.x * 100}
        y1={draft.start.y * 100}
        x2={draft.current.x * 100}
        y2={draft.current.y * 100}
        {...common}
      />
    );
  }
  return <rect x={x} y={y} width={w} height={h} fill={`${color}22`} {...common} />;
}

export default function Annotate({ readOnly }: { readOnly: boolean }) {
  const editable = !readOnly;

  const [sheets, setSheets] = useState<SheetSummary[]>([]);
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [pageId, setPageId] = useState<string | null>(null);
  const [images, setImages] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [newSheetTitle, setNewSheetTitle] = useState("");
  const [needsReviewOnly, setNeedsReviewOnly] = useState(false);
  const [dragOver, setDragOver] = useState(false);

  const [tool, setTool] = useState<Tool>("box");
  const [color, setColor] = useState<string>(ANNOTATION_COLORS[0]);
  const [newNote, setNewNote] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const [pendingBox, setPendingBox] = useState<{
    x: number; y: number; w: number; h: number;
  } | null>(null);
  const [selectedAnnId, setSelectedAnnId] = useState<string | null>(null);
  const [annText, setAnnText] = useState("");
  const [annColor, setAnnColor] = useState<string>(ANNOTATION_COLORS[0]);

  const [author, setAuthor] = useState("Me");
  const [groupText, setGroupText] = useState("");

  const [videoUrl, setVideoUrl] = useState("");
  const [videoName, setVideoName] = useState("");
  const [videoTime, setVideoTime] = useState(0);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  const [changeText, setChangeText] = useState("");
  const [changeCount, setChangeCount] = useState<number | null>(null);
  const [project, setProject] = useState("");
  const [model, setModel] = useState("hub-cheap");
  const [sendResult, setSendResult] = useState("");
  const [sentOk, setSentOk] = useState(false);
  const [exportInfo, setExportInfo] = useState("");

  const attemptedImages = useRef<Set<string>>(new Set());
  const overlayRef = useRef<HTMLDivElement | null>(null);

  const page: FeedbackPage | null = useMemo(
    () => sheet?.pages.find((p) => p.id === pageId) ?? sheet?.pages[0] ?? null,
    [sheet, pageId],
  );
  const visiblePages = useMemo(() => {
    const pages = (sheet?.pages ?? []).slice(0, MAX_PAGES_PER_SHEET);
    return needsReviewOnly
      ? pages.filter((p) => p.status === "pending" || p.status === "changed")
      : pages;
  }, [sheet, needsReviewOnly]);
  const selectedAnn = useMemo(
    () => page?.annotations.find((a) => a.id === selectedAnnId) ?? null,
    [page, selectedAnnId],
  );
  const pageCount = sheet?.pages.length ?? 0;
  const atPageCap = pageCount >= MAX_PAGES_PER_SHEET;

  /* ---------------- data loading ---------------- */

  const run = useCallback(
    async (label: string, fn: () => Promise<void>) => {
      setBusy(label);
      setError("");
      try {
        await fn();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy("");
      }
    },
    [],
  );

  const refreshSheets = useCallback(async () => {
    const r = await feedback.listSheets();
    setSheets(r.sheets ?? []);
    return r.sheets ?? [];
  }, []);

  const openSheet = useCallback(async (sheetId: string, keepPageId?: string) => {
    const s = await feedback.getSheet(sheetId);
    setSheet(s);
    setPageId((prev) => {
      const want = keepPageId ?? prev;
      return s.pages.some((p) => p.id === want) ? want : (s.pages[0]?.id ?? null);
    });
    setSelectedAnnId(null);
    setPendingBox(null);
    setDraft(null);
    return s;
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await refreshSheets();
        if (!cancelled && list.length > 0) await openSheet(list[0].id);
      } catch (e) {
        if (!cancelled)
          setError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [refreshSheets, openSheet]);

  /** Replace one page in the open sheet with the backend's copy. */
  const applyPage = useCallback((updated: FeedbackPage) => {
    setSheet((prev) =>
      prev
        ? {
            ...prev,
            pages: prev.pages.map((p) => (p.id === updated.id ? updated : p)),
          }
        : prev,
    );
  }, []);

  /* Page images (canvas + thumbnails), fetched once per page. */
  useEffect(() => {
    if (!sheet) return;
    const missing = sheet.pages
      .slice(0, MAX_PAGES_PER_SHEET)
      .map((p) => p.id)
      .filter((id) => !images[id] && !attemptedImages.current.has(id));
    if (missing.length === 0) return;
    missing.forEach((id) => attemptedImages.current.add(id));
    let cancelled = false;
    (async () => {
      for (let i = 0; i < missing.length; i += 6) {
        const batch = missing.slice(i, i + 6);
        const results = await Promise.allSettled(
          batch.map((id) => feedback.pageImage(id)),
        );
        if (cancelled) return;
        setImages((prev) => {
          const next = { ...prev };
          results.forEach((r, j) => {
            if (r.status === "fulfilled" && r.value.data_url)
              next[batch[j]] = r.value.data_url;
          });
          return next;
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [sheet, images]);

  /* Keep the annotation editor in sync with the selection. */
  useEffect(() => {
    if (selectedAnn) {
      setAnnText(selectedAnn.text);
      setAnnColor(selectedAnn.color || ANNOTATION_COLORS[0]);
    }
  }, [selectedAnnId]); // eslint-disable-line react-hooks/exhaustive-deps

  /* Revoke the video object URL when replaced / unmounted. */
  useEffect(
    () => () => {
      if (videoUrl) URL.revokeObjectURL(videoUrl);
    },
    [videoUrl],
  );

  /* ---------------- sheets & pages ---------------- */

  const createSheet = () =>
    run("Creating sheet…", async () => {
      const title = newSheetTitle.trim() || "Untitled feedback sheet";
      const created = await feedback.createSheet(title);
      setNewSheetTitle("");
      await refreshSheets();
      await openSheet(created.id);
      setNotice(`Sheet "${created.title}" created. Add a screenshot to start.`);
    });

  const deleteSheet = (s: SheetSummary) => {
    if (!window.confirm(`Delete sheet "${s.title}" and all its pages?`)) return;
    void run("Deleting sheet…", async () => {
      await feedback.deleteSheet(s.id);
      const list = await refreshSheets();
      if (sheet?.id === s.id) {
        setSheet(null);
        setPageId(null);
        if (list.length > 0) await openSheet(list[0].id);
      }
      setNotice(`Sheet "${s.title}" deleted.`);
    });
  };

  const addImagePage = useCallback(
    async (input: {
      title: string;
      imageBase64: string;
      ext: string;
      dataUrl?: string;
      videoTimestampS?: number;
      source: string;
    }) => {
      if (!sheet) throw new Error("Create or open a sheet first, then add pages.");
      if (sheet.pages.length >= MAX_PAGES_PER_SHEET)
        throw new Error(`A sheet holds up to ${MAX_PAGES_PER_SHEET} pages.`);
      const created = await feedback.addPage({
        sheetId: sheet.id,
        title: input.title,
        imageBase64: input.imageBase64,
        ext: input.ext,
        videoTimestampS: input.videoTimestampS,
        source: input.source,
      });
      if (input.dataUrl) {
        attemptedImages.current.add(created.id);
        setImages((prev) => ({ ...prev, [created.id]: input.dataUrl! }));
      }
      await openSheet(sheet.id, created.id);
      await refreshSheets();
      return created;
    },
    [sheet, openSheet, refreshSheets],
  );

  const addImageFiles = useCallback(
    (files: File[], source: string) => {
      const imagesOnly = files.filter((f) => f.type.startsWith("image/"));
      if (imagesOnly.length === 0) {
        setError("No image files found. Drop or choose PNG / JPG screenshots.");
        return;
      }
      void run("Adding page(s)…", async () => {
        let added = 0;
        for (const file of imagesOnly) {
          const { base64, dataUrl } = await readFileBase64(file);
          await addImagePage({
            title: file.name.replace(/\.[^.]+$/, "") || "Screenshot",
            imageBase64: base64,
            ext: extOf(file.name, file.type),
            dataUrl,
            source,
          });
          added += 1;
        }
        setNotice(`${added} page${added === 1 ? "" : "s"} added. Pick a tool and mark it up.`);
      });
    },
    [addImagePage, run],
  );

  /* Clipboard paste: Ctrl+V an image anywhere on this page. */
  useEffect(() => {
    if (!editable) return;
    const onPaste = (e: ClipboardEvent) => {
      const item = Array.from(e.clipboardData?.items ?? []).find((i) =>
        i.type.startsWith("image/"),
      );
      const file = item?.getAsFile();
      if (!file) return;
      e.preventDefault();
      void run("Adding pasted screenshot…", async () => {
        const { base64, dataUrl } = await readFileBase64(file);
        await addImagePage({
          title: `Pasted screenshot ${new Date().toLocaleTimeString()}`,
          imageBase64: base64,
          ext: extOf(file.name, file.type),
          dataUrl,
          source: "paste",
        });
        setNotice("Pasted screenshot added as a new page.");
      });
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [editable, addImagePage, run]);

  const loadVideoFile = (file: File) => {
    setVideoUrl(URL.createObjectURL(file));
    setVideoName(file.name);
    setVideoTime(0);
    setNotice("Video loaded. Pause at the right moment, then use “Annotate this frame”.");
  };

  const annotateFrame = () => {
    const video = videoRef.current;
    if (!video || !video.videoWidth) {
      setError("Load a video first, then pause it at the frame you want.");
      return;
    }
    video.pause();
    const ts = video.currentTime;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      setError("Could not capture that frame in this browser.");
      return;
    }
    ctx.drawImage(video, 0, 0);
    const dataUrl = canvas.toDataURL("image/png");
    void run("Adding video frame…", async () => {
      await addImagePage({
        title: `${videoName.replace(/\.[^.]+$/, "") || "Video"} @ ${formatTimestamp(ts)}`,
        imageBase64: dataUrlBase64(dataUrl),
        ext: "png",
        dataUrl,
        videoTimestampS: Math.round(ts * 100) / 100,
        source: "video-frame",
      });
      setNotice(`Frame at ${formatTimestamp(ts)} added as a page. Now mark it up.`);
    });
  };

  const deletePage = () => {
    if (!page || !sheet) return;
    if (!window.confirm(`Delete page "${page.title}"?`)) return;
    void run("Deleting page…", async () => {
      await feedback.deletePage(page.id);
      await openSheet(sheet.id);
      await refreshSheets();
      setNotice("Page deleted.");
    });
  };

  const setStatus = (status: PageStatus) => {
    if (!page) return;
    void run("Saving status…", async () => {
      const updated = await feedback.setPageStatus(page.id, status);
      if (updated) applyPage(updated);
      else
        setSheet((prev) =>
          prev
            ? {
                ...prev,
                pages: prev.pages.map((p) =>
                  p.id === page.id ? { ...p, status } : p,
                ),
              }
            : prev,
        );
    });
  };

  const addGroupComment = () => {
    if (!page || !groupText.trim()) return;
    void run("Adding comment…", async () => {
      const updated = await feedback.addGroupComment(
        page.id,
        author.trim() || "Me",
        groupText.trim(),
      );
      applyPage(updated);
      setGroupText("");
    });
  };

  /* ---------------- annotations ---------------- */

  const createAnnotation = useCallback(
    (annotation: NewAnnotation) => {
      if (!page) return;
      void run("Adding annotation…", async () => {
        const r = await feedback.addAnnotation(page.id, annotation);
        applyPage(r.page);
        setSelectedAnnId(r.annotation.id);
        setNewNote("");
      });
    },
    [page, run, applyPage],
  );

  const saveAnnotation = () => {
    if (!page || !selectedAnn) return;
    void run("Saving annotation…", async () => {
      const updated = await feedback.updateAnnotation(page.id, selectedAnn.id, {
        text: annText,
        color: annColor,
      });
      applyPage(updated);
      setNotice(`Annotation #${selectedAnn.number} saved.`);
    });
  };

  const setAnnotationStatus = (status: string) => {
    if (!page || !selectedAnn) return;
    void run("Saving annotation…", async () => {
      const updated = await feedback.updateAnnotation(page.id, selectedAnn.id, {
        status,
      });
      applyPage(updated);
    });
  };

  const deleteAnnotation = () => {
    if (!page || !selectedAnn) return;
    void run("Deleting annotation…", async () => {
      const updated = await feedback.deleteAnnotation(page.id, selectedAnn.id);
      applyPage(updated);
      setSelectedAnnId(null);
    });
  };

  const toNormalized = (e: React.PointerEvent): Pt | null => {
    const el = overlayRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return null;
    return {
      x: clamp01((e.clientX - rect.left) / rect.width),
      y: clamp01((e.clientY - rect.top) / rect.height),
    };
  };

  const onPointerDown = (e: React.PointerEvent) => {
    if (!page) return;
    const p = toNormalized(e);
    if (!p) return;
    // Clicking a numbered marker selects that annotation (any tool).
    const hit = page.annotations.find((a) => {
      const m = markerAt(a);
      return Math.hypot(m.x - p.x, m.y - p.y) < 0.028;
    });
    if (hit && tool !== "drag") {
      setSelectedAnnId(hit.id);
      return;
    }
    if (!editable) {
      // Read-only: selection only, via marker or shape hit-test.
      const shapeHit = [...page.annotations].reverse().find((a) =>
        a.kind === "box" || a.kind === "circle" || a.kind === "drag"
          ? insideBox(p, boxOf(a))
          : Math.hypot(a.x - p.x, a.y - p.y) < 0.04,
      );
      if (shapeHit) setSelectedAnnId(shapeHit.id);
      return;
    }
    (e.target as HTMLElement).setPointerCapture?.(e.pointerId);

    if (tool === "point" || tool === "text") {
      createAnnotation({
        kind: tool,
        x: p.x,
        y: p.y,
        text: newNote.trim(),
        color,
      });
      return;
    }

    if (tool === "drag") {
      // A freshly drawn box is waiting: grabbing it starts the move.
      if (pendingBox && insideBox(p, pendingBox)) {
        setDraft({
          kind: "drag",
          start: p,
          current: p,
          moveBox: pendingBox,
        });
        return;
      }
      // Grab an existing box/circle/drag annotation and move it.
      const existing = [...page.annotations]
        .reverse()
        .find(
          (a) =>
            (a.kind === "box" || a.kind === "circle" || a.kind === "drag") &&
            insideBox(p, boxOf(a)),
        );
      if (existing) {
        setSelectedAnnId(existing.id);
        setPendingBox(null);
        setDraft({
          kind: "drag",
          start: p,
          current: p,
          moveBox: boxOf(existing),
          moveAnnotationId: existing.id,
        });
        return;
      }
      // Otherwise draw the box that will be moved next.
      setPendingBox(null);
      setDraft({ kind: "drag", start: p, current: p, awaitingMove: true });
      return;
    }

    setDraft({ kind: tool, start: p, current: p });
  };

  const onPointerMove = (e: React.PointerEvent) => {
    if (!draft) return;
    const p = toNormalized(e);
    if (p) setDraft({ ...draft, current: p });
  };

  const onPointerUp = (e: React.PointerEvent) => {
    if (!draft || !page) return;
    const p = toNormalized(e) ?? draft.current;
    const d = { ...draft, current: p };
    setDraft(null);

    if (d.moveBox) {
      const dx = d.current.x - d.start.x;
      const dy = d.current.y - d.start.y;
      const from = { x: d.moveBox.x, y: d.moveBox.y };
      const to = {
        x: clamp01(d.moveBox.x + dx),
        y: clamp01(d.moveBox.y + dy),
      };
      const drag = { from, to, delta: { x: to.x - from.x, y: to.y - from.y } };
      if (Math.abs(drag.delta.x) < 0.002 && Math.abs(drag.delta.y) < 0.002) {
        if (!d.moveAnnotationId) setPendingBox(d.moveBox);
        return;
      }
      if (d.moveAnnotationId) {
        const annId = d.moveAnnotationId;
        void run("Recording move…", async () => {
          const updated = await feedback.updateAnnotation(page.id, annId, {
            x: to.x,
            y: to.y,
            drag,
          });
          applyPage(updated);
          setNotice(
            `Moved: ${pct(from.x)},${pct(from.y)} → ${pct(to.x)},${pct(to.y)} (${signedPct(drag.delta.x)}, ${signedPct(drag.delta.y)}).`,
          );
        });
      } else {
        setPendingBox(null);
        createAnnotation({
          kind: "drag",
          x: to.x,
          y: to.y,
          w: d.moveBox.w,
          h: d.moveBox.h,
          text: newNote.trim(),
          color,
          drag,
        });
      }
      return;
    }

    const x = Math.min(d.start.x, d.current.x);
    const y = Math.min(d.start.y, d.current.y);
    const w = Math.abs(d.current.x - d.start.x);
    const h = Math.abs(d.current.y - d.start.y);

    if (d.awaitingMove) {
      // First half of drag-reposition: keep the box, wait for the move.
      setPendingBox({
        x,
        y,
        w: Math.max(w, 0.04),
        h: Math.max(h, 0.04),
      });
      setNotice("Box drawn. Now drag it to where it should go.");
      return;
    }

    if (d.kind === "arrow") {
      createAnnotation({
        kind: "arrow",
        x: d.start.x,
        y: d.start.y,
        x2: d.current.x,
        y2: d.current.y,
        text: newNote.trim(),
        color,
      });
      return;
    }
    // box / circle — a plain click makes a small default shape.
    createAnnotation({
      kind: d.kind,
      x,
      y,
      w: Math.max(w, 0.06),
      h: Math.max(h, 0.06),
      text: newNote.trim(),
      color,
    });
  };

  /* ---------------- change list / coding / packages ---------------- */

  const generateChangeList = () => {
    if (!sheet) return;
    void run("Generating change list…", async () => {
      const r = await feedback.changeList(sheet.id);
      setChangeText(r.text ?? "");
      setChangeCount(Array.isArray(r.items) ? r.items.length : null);
      setNotice("Change list ready. You can edit the text before copying it.");
    });
  };

  const sendToCoding = () => {
    if (!sheet) return;
    if (!project.trim()) {
      setError("Enter the project folder path first (for example C:\\Projects\\my-app).");
      return;
    }
    void run("Sending to Coding Agent…", async () => {
      const r = await feedback.sendToCoding(sheet.id, project.trim(), model.trim() || "hub-cheap");
      const parts: string[] = [];
      if (r.turn?.summary) parts.push(r.turn.summary);
      else if (r.message) parts.push(r.message);
      if (r.task_text) parts.push(`Task sent:\n${r.task_text}`);
      if (r.feedback_json !== undefined)
        parts.push(
          `Feedback data:\n${
            typeof r.feedback_json === "string"
              ? r.feedback_json
              : JSON.stringify(r.feedback_json, null, 2)
          }`,
        );
      setSendResult(parts.join("\n\n") || "Sent. The Coding Agent has the change list.");
      setSentOk(true);
      setNotice("Sent to the Coding Agent.");
    });
  };

  const markAllPagesDone = () => {
    if (!sheet) return;
    void run("Marking pages done…", async () => {
      for (const p of sheet.pages) {
        if (p.status !== "done") await feedback.setPageStatus(p.id, "done");
      }
      await openSheet(sheet.id, page?.id);
      setNotice("All pages marked done.");
    });
  };

  const exportSheet = () => {
    if (!sheet) return;
    void run("Exporting package…", async () => {
      const r = await feedback.exportSheet(sheet.id);
      setExportInfo(`${r.filename} — saved at ${r.zip_path}`);
      setNotice("Package exported.");
    });
  };

  const importPackage = (file: File) => {
    void run("Importing package…", async () => {
      const { base64 } = await readFileBase64(file);
      const imported = await feedback.importSheet(base64);
      await refreshSheets();
      await openSheet(imported.id);
      setNotice(`Imported sheet "${imported.title}" (${imported.pages.length} pages).`);
    });
  };

  /* ---------------- render ---------------- */

  const toolHint = TOOLS.find((t) => t.id === tool)?.hint ?? "";
  const pageImage = page ? images[page.id] : undefined;

  return (
    <div
      className="mx-auto max-w-7xl p-4"
      onDragOver={(e) => {
        if (!editable) return;
        e.preventDefault();
        setDragOver(true);
      }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        if (!editable) return;
        e.preventDefault();
        setDragOver(false);
        const files = Array.from(e.dataTransfer.files);
        const video = files.find((f) => f.type.startsWith("video/"));
        if (video) loadVideoFile(video);
        const imgs = files.filter((f) => f.type.startsWith("image/"));
        if (imgs.length > 0) addImageFiles(imgs, "drop");
        else if (!video)
          setError("Drop image screenshots or a video file here.");
      }}
    >
      <h1 className="page-title">Annotate</h1>
      <p className="page-sub">
        Visual feedback sheets: mark up screenshots and video frames, review
        them page by page, then send a clear change list to the Coding Agent.
      </p>
      <p className="mt-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
        Please note: LocalBotz cannot capture your desktop screen here.
        Import a screenshot file, paste one with Ctrl+V, drag &amp; drop it
        in, or grab a frame from a video below.
      </p>
      {readOnly && (
        <p className="mt-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Read-only mode: you can view sheets and export a package, but not
          add or change anything.
        </p>
      )}
      {dragOver && (
        <p className="mt-2 rounded-md border border-teal-400 bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          Drop to add the screenshot(s) as new page(s).
        </p>
      )}
      {error && (
        <p className="mt-2 rounded-md border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">
          {error}
        </p>
      )}
      {notice && !error && (
        <p className="mt-2 rounded-md border border-teal-300 bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}
      {busy && <p className="mt-2 text-sm text-gray-500">{busy}</p>}

      {loading ? (
        <p className="mt-6 text-sm text-gray-500">Loading feedback sheets…</p>
      ) : (
        <div className="mt-4 grid gap-4 lg:grid-cols-[260px_1fr]">
          {/* ---------- sheets sidebar ---------- */}
          <aside className="card h-fit p-3">
            <h2 className="text-sm font-semibold">Feedback sheets</h2>
            <div className="mt-2 space-y-1">
              {sheets.length === 0 && (
                <p className="text-sm text-gray-500">
                  No sheets yet. Create your first one below.
                </p>
              )}
              {sheets.map((s) => (
                <div
                  key={s.id}
                  className={`flex items-center gap-1 rounded-md px-2 py-1.5 ${
                    sheet?.id === s.id
                      ? "bg-teal-50 dark:bg-teal-950"
                      : "hover:bg-gray-50 dark:hover:bg-slate-800"
                  }`}
                >
                  <button
                    type="button"
                    className="min-w-0 flex-1 text-left"
                    onClick={() =>
                      void run("Opening sheet…", async () => {
                        await openSheet(s.id);
                      })
                    }
                  >
                    <span className="block truncate text-sm font-medium">
                      {s.title}
                    </span>
                    <span className="block text-xs text-gray-500">
                      {s.page_count} page{s.page_count === 1 ? "" : "s"}
                      {s.updated_at
                        ? ` · ${new Date(s.updated_at).toLocaleDateString()}`
                        : ""}
                    </span>
                  </button>
                  <button
                    type="button"
                    className={`${smallBtn} shrink-0`}
                    disabled={!editable || Boolean(busy)}
                    title="Delete this sheet"
                    onClick={() => deleteSheet(s)}
                  >
                    Delete
                  </button>
                </div>
              ))}
            </div>
            <label className="label mt-3 block" htmlFor="new-sheet-title">
              New sheet title
            </label>
            <input
              id="new-sheet-title"
              className={inputCls}
              value={newSheetTitle}
              disabled={!editable}
              placeholder="e.g. Website homepage review"
              onChange={(e) => setNewSheetTitle(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && editable) void createSheet();
              }}
            />
            <button
              type="button"
              className={`${primaryBtn} mt-2 w-full`}
              disabled={!editable || Boolean(busy)}
              onClick={() => void createSheet()}
            >
              Create sheet
            </button>

            <h2 className="mt-5 text-sm font-semibold">Package</h2>
            <p className="mt-1 text-xs text-gray-500">
              Export this sheet as a zip to share it, or import a zip someone
              sent you.
            </p>
            <button
              type="button"
              className={`${smallBtn} mt-2 w-full`}
              disabled={!sheet || Boolean(busy)}
              onClick={exportSheet}
            >
              Export package (.zip)
            </button>
            {exportInfo && (
              <p className="mt-1 text-xs break-all text-gray-600 dark:text-slate-300">
                {exportInfo}
              </p>
            )}
            <label className="label mt-3 block" htmlFor="import-package">
              Import package (.zip)
            </label>
            <input
              id="import-package"
              type="file"
              accept=".zip,application/zip"
              className="w-full text-sm"
              disabled={!editable || Boolean(busy)}
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (f) importPackage(f);
              }}
            />
          </aside>

          {/* ---------- main column ---------- */}
          <div className="min-w-0 space-y-4">
            {!sheet ? (
              <section className="card p-4">
                <h2 className="text-base font-semibold">Start a feedback sheet</h2>
                <p className="mt-1 text-sm text-gray-500">
                  Create a sheet on the left, then add screenshots by file
                  import, Ctrl+V paste, or drag &amp; drop. Each sheet holds
                  up to {MAX_PAGES_PER_SHEET} pages.
                </p>
              </section>
            ) : (
              <>
                {/* pages strip */}
                <section className="card p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-base font-semibold">{sheet.title}</h2>
                    <span className="text-xs text-gray-500">
                      {pageCount} / {MAX_PAGES_PER_SHEET} pages
                    </span>
                    <label className="ml-auto flex items-center gap-1.5 text-sm">
                      <input
                        type="checkbox"
                        checked={needsReviewOnly}
                        onChange={(e) => {
                          setNeedsReviewOnly(e.target.checked);
                          if (e.target.checked && page?.status === "done") {
                            const first = sheet.pages.find(
                              (p) => p.status !== "done",
                            );
                            if (first) setPageId(first.id);
                          }
                        }}
                      />
                      Needs review only (pending + changed)
                    </label>
                  </div>

                  <div className="mt-3 flex gap-2 overflow-x-auto pb-1">
                    {visiblePages.length === 0 && (
                      <p className="text-sm text-gray-500">
                        {pageCount === 0
                          ? "No pages yet. Add a screenshot below."
                          : "Nothing needs review — every page is done. 🎉"}
                      </p>
                    )}
                    {visiblePages.map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        onClick={() => {
                          setPageId(p.id);
                          setSelectedAnnId(null);
                          setPendingBox(null);
                        }}
                        className={`w-28 shrink-0 rounded-md border p-1 text-left ${
                          page?.id === p.id
                            ? "border-teal-500 ring-1 ring-teal-500"
                            : "border-gray-200 dark:border-slate-700"
                        }`}
                        title={p.title}
                      >
                        {images[p.id] ? (
                          <img
                            src={images[p.id]}
                            alt={p.title}
                            className="h-16 w-full rounded object-cover"
                          />
                        ) : (
                          <span className="flex h-16 w-full items-center justify-center rounded bg-gray-100 text-xs text-gray-400 dark:bg-slate-800">
                            loading…
                          </span>
                        )}
                        <span className="mt-1 block truncate text-xs font-medium">
                          {p.title}
                        </span>
                        <span
                          className={`mt-0.5 inline-block rounded px-1.5 py-0.5 text-[11px] font-medium ${statusBadge(p.status)}`}
                        >
                          {p.status}
                          {p.video_timestamp_s !== null &&
                          p.video_timestamp_s !== undefined
                            ? ` · ${formatTimestamp(p.video_timestamp_s)}`
                            : ""}
                          {p.annotations.length > 0
                            ? ` · ${p.annotations.length} mark${p.annotations.length === 1 ? "" : "s"}`
                            : ""}
                        </span>
                      </button>
                    ))}
                  </div>
                  {pageCount > MAX_PAGES_PER_SHEET && (
                    <p className="mt-1 text-xs text-gray-500">
                      Showing the first {MAX_PAGES_PER_SHEET} pages.
                    </p>
                  )}

                  <div className="mt-3 flex flex-wrap items-end gap-3">
                    <label className="block text-sm">
                      <span className="label mb-1 block">
                        Add screenshot(s) from file
                      </span>
                      <input
                        type="file"
                        accept="image/*"
                        multiple
                        className="text-sm"
                        disabled={!editable || atPageCap || Boolean(busy)}
                        onChange={(e) => {
                          const files = Array.from(e.target.files ?? []);
                          e.target.value = "";
                          if (files.length > 0) addImageFiles(files, "import");
                        }}
                      />
                    </label>
                    <p className="text-xs text-gray-500">
                      …or press Ctrl+V to paste a screenshot, or drag &amp;
                      drop images anywhere on this page.
                      {atPageCap &&
                        ` This sheet is full (${MAX_PAGES_PER_SHEET} pages).`}
                    </p>
                  </div>
                </section>

                {/* video frame grab */}
                <section className="card p-3">
                  <h2 className="text-sm font-semibold">Annotate a video frame</h2>
                  <div className="mt-2 flex flex-wrap items-end gap-3">
                    <label className="block text-sm">
                      <span className="label mb-1 block">Video file</span>
                      <input
                        type="file"
                        accept="video/*"
                        className="text-sm"
                        disabled={Boolean(busy)}
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          e.target.value = "";
                          if (f) loadVideoFile(f);
                        }}
                      />
                    </label>
                    {videoUrl && (
                      <>
                        <button
                          type="button"
                          className={smallBtn}
                          onClick={() => videoRef.current?.pause()}
                        >
                          Pause
                        </button>
                        <span className="text-sm text-gray-500">
                          {videoName} · {formatTimestamp(videoTime)}
                        </span>
                        <button
                          type="button"
                          className={primaryBtn}
                          disabled={!editable || atPageCap || Boolean(busy)}
                          onClick={annotateFrame}
                        >
                          Annotate this frame
                        </button>
                      </>
                    )}
                  </div>
                  {videoUrl && (
                    <video
                      ref={videoRef}
                      src={videoUrl}
                      controls
                      className="mt-3 max-h-80 w-full rounded-md bg-black"
                      onTimeUpdate={(e) =>
                        setVideoTime(e.currentTarget.currentTime)
                      }
                      onLoadedMetadata={(e) =>
                        setVideoTime(e.currentTarget.currentTime)
                      }
                    />
                  )}
                </section>

                {/* canvas + annotation editor */}
                {page ? (
                  <section className="card p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="min-w-0 truncate text-base font-semibold">
                        {page.title}
                      </h2>
                      {page.video_timestamp_s !== null &&
                        page.video_timestamp_s !== undefined && (
                          <span className="text-xs text-gray-500">
                            video @ {formatTimestamp(page.video_timestamp_s)}
                          </span>
                        )}
                      <span
                        className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${statusBadge(page.status)}`}
                      >
                        {page.status}
                      </span>
                      <div className="ml-auto flex flex-wrap gap-1">
                        {STATUSES.map((s) => (
                          <button
                            key={s.id}
                            type="button"
                            className={
                              page.status === s.id ? primaryBtn : smallBtn
                            }
                            disabled={!editable || Boolean(busy)}
                            onClick={() => setStatus(s.id)}
                          >
                            {s.label}
                          </button>
                        ))}
                        <button
                          type="button"
                          className={smallBtn}
                          disabled={!editable || Boolean(busy)}
                          onClick={deletePage}
                        >
                          Delete page
                        </button>
                      </div>
                    </div>

                    {/* tools */}
                    <div className="mt-3 flex flex-wrap items-center gap-1.5">
                      {TOOLS.map((t) => (
                        <button
                          key={t.id}
                          type="button"
                          className={tool === t.id ? primaryBtn : smallBtn}
                          disabled={!editable && t.id !== tool}
                          onClick={() => {
                            setTool(t.id);
                            setPendingBox(null);
                            setDraft(null);
                          }}
                        >
                          {t.label}
                        </button>
                      ))}
                      <span className="ml-2 flex items-center gap-1">
                        {ANNOTATION_COLORS.map((c) => (
                          <button
                            key={c}
                            type="button"
                            aria-label={`Colour ${c}`}
                            title={c}
                            disabled={!editable}
                            onClick={() => setColor(c)}
                            className={`h-6 w-6 rounded-full border-2 ${
                              color === c
                                ? "border-gray-800 dark:border-white"
                                : "border-transparent"
                            }`}
                            style={{ background: c }}
                          />
                        ))}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-gray-500">
                      {editable
                        ? toolHint
                        : "Read-only: click a marker to read its note."}{" "}
                      Click a numbered marker to select it.
                    </p>
                    <label className="mt-2 block text-sm">
                      <span className="label mb-1 block">
                        Note for the next annotation (optional — you can edit
                        it after)
                      </span>
                      <input
                        className={inputCls}
                        value={newNote}
                        disabled={!editable}
                        placeholder="e.g. Make this button bigger and green"
                        onChange={(e) => setNewNote(e.target.value)}
                      />
                    </label>
                    {pendingBox && (
                      <p className="mt-2 flex flex-wrap items-center gap-2 rounded-md border border-teal-300 bg-teal-50 px-3 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
                        Box drawn at {pct(pendingBox.x)},{pct(pendingBox.y)}.
                        Now drag it to where it should go.
                        <button
                          type="button"
                          className={smallBtn}
                          onClick={() => setPendingBox(null)}
                        >
                          Cancel
                        </button>
                      </p>
                    )}

                    <div className="mt-3 grid gap-3 xl:grid-cols-[1fr_300px]">
                      {/* image + overlay */}
                      <div className="min-w-0">
                        {pageImage ? (
                          <div
                            ref={overlayRef}
                            className="relative w-full touch-none overflow-hidden rounded-md border border-gray-200 select-none dark:border-slate-700"
                            style={{
                              cursor: editable ? "crosshair" : "default",
                            }}
                            onPointerDown={onPointerDown}
                            onPointerMove={onPointerMove}
                            onPointerUp={onPointerUp}
                          >
                            <img
                              src={pageImage}
                              alt={page.title}
                              draggable={false}
                              className="block h-auto w-full"
                            />
                            <svg
                              className="pointer-events-none absolute inset-0 h-full w-full"
                              viewBox="0 0 100 100"
                              preserveAspectRatio="none"
                            >
                              {page.annotations.map((a) => (
                                <AnnotationShape
                                  key={a.id}
                                  a={a}
                                  selected={a.id === selectedAnnId}
                                />
                              ))}
                              {pendingBox && !draft && (
                                <rect
                                  x={pendingBox.x * 100}
                                  y={pendingBox.y * 100}
                                  width={pendingBox.w * 100}
                                  height={pendingBox.h * 100}
                                  fill={`${color}22`}
                                  stroke={color}
                                  strokeWidth={2}
                                  strokeDasharray="5 3"
                                  vectorEffect="non-scaling-stroke"
                                />
                              )}
                              {draft && <DraftShape draft={draft} color={color} />}
                            </svg>
                            {page.annotations.map((a) => {
                              const m = markerAt(a);
                              return (
                                <span
                                  key={a.id}
                                  className="pointer-events-none absolute flex h-6 min-w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full px-1 text-xs font-bold text-white shadow"
                                  style={{
                                    left: `${m.x * 100}%`,
                                    top: `${m.y * 100}%`,
                                    background:
                                      a.status === "done"
                                        ? "#16a34a"
                                        : a.color || "#e11d48",
                                    outline:
                                      a.id === selectedAnnId
                                        ? "2px solid #111827"
                                        : undefined,
                                  }}
                                >
                                  {a.number}
                                </span>
                              );
                            })}
                            {page.annotations
                              .filter((a) => a.kind === "text" && a.text)
                              .map((a) => (
                                <span
                                  key={`t-${a.id}`}
                                  className="pointer-events-none absolute max-w-48 truncate rounded bg-black/70 px-1.5 py-0.5 text-xs text-white"
                                  style={{
                                    left: `calc(${a.x * 100}% + 14px)`,
                                    top: `${a.y * 100}%`,
                                    transform: "translateY(-50%)",
                                  }}
                                >
                                  {a.text}
                                </span>
                              ))}
                          </div>
                        ) : (
                          <p className="rounded-md border border-gray-200 px-3 py-10 text-center text-sm text-gray-500 dark:border-slate-700">
                            Loading page image…
                          </p>
                        )}
                        <p className="mt-1 text-xs text-gray-500">
                          {page.annotations.length} annotation
                          {page.annotations.length === 1 ? "" : "s"} on this
                          page. Positions are stored as % of the image, so
                          they stay correct at any size.
                        </p>
                      </div>

                      {/* annotation list + editor */}
                      <div className="min-w-0">
                        <h3 className="text-sm font-semibold">Annotations</h3>
                        <div className="mt-1 max-h-56 space-y-1 overflow-y-auto">
                          {page.annotations.length === 0 && (
                            <p className="text-sm text-gray-500">
                              None yet. Pick a tool and click or drag on the
                              image.
                            </p>
                          )}
                          {page.annotations.map((a) => (
                            <button
                              key={a.id}
                              type="button"
                              onClick={() => setSelectedAnnId(a.id)}
                              className={`block w-full rounded-md px-2 py-1.5 text-left text-sm ${
                                a.id === selectedAnnId
                                  ? "bg-teal-50 dark:bg-teal-950"
                                  : "hover:bg-gray-50 dark:hover:bg-slate-800"
                              }`}
                            >
                              <span
                                className="mr-1.5 inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1 text-[11px] font-bold text-white"
                                style={{
                                  background:
                                    a.status === "done"
                                      ? "#16a34a"
                                      : a.color || "#e11d48",
                                }}
                              >
                                {a.number}
                              </span>
                              <span className="font-medium">{a.kind}</span>{" "}
                              <span className="text-gray-500">
                                {a.text || "(no note yet)"}
                              </span>
                              {a.status === "done" && (
                                <span className="ml-1 text-xs text-green-700 dark:text-green-300">
                                  done
                                </span>
                              )}
                            </button>
                          ))}
                        </div>

                        {selectedAnn ? (
                          <div className="mt-3 rounded-md border border-gray-200 p-2 dark:border-slate-700">
                            <h3 className="text-sm font-semibold">
                              #{selectedAnn.number} · {selectedAnn.kind}
                            </h3>
                            <p className="mt-0.5 text-xs text-gray-500">
                              At {pct(selectedAnn.x)},{pct(selectedAnn.y)}
                              {selectedAnn.w !== undefined &&
                                ` · size ${pct(selectedAnn.w)}×${pct(selectedAnn.h ?? 0)}`}
                              {selectedAnn.kind === "arrow" &&
                                selectedAnn.x2 !== undefined &&
                                ` → ${pct(selectedAnn.x2)},${pct(selectedAnn.y2 ?? 0)}`}
                            </p>
                            {selectedAnn.drag && (
                              <p className="mt-1 text-xs text-gray-600 dark:text-slate-300">
                                Moved from {pct(selectedAnn.drag.from.x)},
                                {pct(selectedAnn.drag.from.y)} to{" "}
                                {pct(selectedAnn.drag.to.x)},
                                {pct(selectedAnn.drag.to.y)} (change{" "}
                                {signedPct(selectedAnn.drag.delta.x)},{" "}
                                {signedPct(selectedAnn.drag.delta.y)}).
                              </p>
                            )}
                            <label className="label mt-2 block" htmlFor="ann-text">
                              Comment — what should change?
                            </label>
                            <textarea
                              id="ann-text"
                              className={inputCls}
                              rows={3}
                              value={annText}
                              disabled={!editable}
                              placeholder="Describe the change clearly…"
                              onChange={(e) => setAnnText(e.target.value)}
                            />
                            <label className="label mt-2 block" htmlFor="ann-color">
                              Colour
                            </label>
                            <input
                              id="ann-color"
                              type="color"
                              className="h-8 w-14"
                              value={annColor}
                              disabled={!editable}
                              onChange={(e) => setAnnColor(e.target.value)}
                            />
                            <div className="mt-2 flex flex-wrap gap-1.5">
                              <button
                                type="button"
                                className={primaryBtn}
                                disabled={!editable || Boolean(busy)}
                                onClick={saveAnnotation}
                              >
                                Save comment
                              </button>
                              {selectedAnn.status === "done" ? (
                                <button
                                  type="button"
                                  className={smallBtn}
                                  disabled={!editable || Boolean(busy)}
                                  onClick={() => setAnnotationStatus("pending")}
                                >
                                  Reopen
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  className={smallBtn}
                                  disabled={!editable || Boolean(busy)}
                                  onClick={() => setAnnotationStatus("done")}
                                >
                                  Mark done
                                </button>
                              )}
                              <button
                                type="button"
                                className={smallBtn}
                                disabled={!editable || Boolean(busy)}
                                onClick={deleteAnnotation}
                              >
                                Delete
                              </button>
                            </div>
                          </div>
                        ) : (
                          <p className="mt-3 text-sm text-gray-500">
                            Select an annotation to edit its comment, mark it
                            done, or delete it.
                          </p>
                        )}

                        {/* group comments */}
                        <h3 className="mt-4 text-sm font-semibold">
                          Page comments
                        </h3>
                        <div className="mt-1 max-h-44 space-y-1.5 overflow-y-auto">
                          {page.group_comments.length === 0 && (
                            <p className="text-sm text-gray-500">
                              No comments for the whole page yet.
                            </p>
                          )}
                          {page.group_comments.map((c, i) => (
                            <div
                              key={i}
                              className="rounded-md bg-gray-50 px-2 py-1.5 text-sm dark:bg-slate-800"
                            >
                              <span className="font-medium">{c.author}</span>
                              {c.ts && (
                                <span className="ml-1 text-xs text-gray-500">
                                  {new Date(c.ts).toLocaleString()}
                                </span>
                              )}
                              <p className="whitespace-pre-wrap">{c.text}</p>
                            </div>
                          ))}
                        </div>
                        <label className="label mt-2 block" htmlFor="comment-author">
                          Your name
                        </label>
                        <input
                          id="comment-author"
                          className={inputCls}
                          value={author}
                          disabled={!editable}
                          onChange={(e) => setAuthor(e.target.value)}
                        />
                        <label className="label mt-2 block" htmlFor="comment-text">
                          Comment for this page
                        </label>
                        <textarea
                          id="comment-text"
                          className={inputCls}
                          rows={2}
                          value={groupText}
                          disabled={!editable}
                          placeholder="e.g. Overall this screen feels crowded…"
                          onChange={(e) => setGroupText(e.target.value)}
                        />
                        <button
                          type="button"
                          className={`${smallBtn} mt-2`}
                          disabled={!editable || !groupText.trim() || Boolean(busy)}
                          onClick={addGroupComment}
                        >
                          Add comment
                        </button>
                      </div>
                    </div>
                  </section>
                ) : (
                  <section className="card p-4">
                    <p className="text-sm text-gray-500">
                      Add a screenshot above to start annotating.
                    </p>
                  </section>
                )}

                {/* change list + send to coding */}
                <section className="card p-3">
                  <h2 className="text-base font-semibold">
                    Change list &amp; Coding Agent
                  </h2>
                  <p className="mt-1 text-sm text-gray-500">
                    Turn every annotation and comment in this sheet into a
                    plain-text list an AI coding agent can follow.
                  </p>
                  <button
                    type="button"
                    className={`${primaryBtn} mt-2`}
                    disabled={Boolean(busy) || pageCount === 0}
                    onClick={generateChangeList}
                  >
                    Generate change list
                  </button>
                  {changeCount !== null && (
                    <span className="ml-2 text-sm text-gray-500">
                      {changeCount} item{changeCount === 1 ? "" : "s"}
                    </span>
                  )}
                  <label className="label mt-3 block" htmlFor="change-list">
                    Change list (editable preview)
                  </label>
                  <textarea
                    id="change-list"
                    className={`${inputCls} font-mono`}
                    rows={10}
                    value={changeText}
                    placeholder="Press “Generate change list” and the list will appear here."
                    onChange={(e) => setChangeText(e.target.value)}
                  />
                  <p className="mt-1 text-xs text-gray-500">
                    Edits here are for checking/copying. Sending below uses
                    the saved sheet, so save annotation comments first.
                  </p>

                  <div className="mt-3 grid gap-3 sm:grid-cols-2">
                    <label className="block text-sm">
                      <span className="label mb-1 block">Project folder path</span>
                      <input
                        className={inputCls}
                        value={project}
                        disabled={!editable}
                        placeholder="C:\Projects\my-app"
                        onChange={(e) => setProject(e.target.value)}
                      />
                    </label>
                    <label className="block text-sm">
                      <span className="label mb-1 block">Model</span>
                      <input
                        className={inputCls}
                        value={model}
                        disabled={!editable}
                        list="annotate-models"
                        placeholder="hub-cheap"
                        onChange={(e) => setModel(e.target.value)}
                      />
                      <datalist id="annotate-models">
                        <option value="hub-cheap" />
                        <option value="hub-fast" />
                        <option value="hub-quality" />
                        <option value="engine:loaded" />
                      </datalist>
                    </label>
                  </div>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button
                      type="button"
                      className={primaryBtn}
                      disabled={!editable || Boolean(busy) || pageCount === 0}
                      onClick={sendToCoding}
                    >
                      Send to Coding Agent
                    </button>
                    {sentOk && (
                      <button
                        type="button"
                        className={smallBtn}
                        disabled={!editable || Boolean(busy)}
                        onClick={markAllPagesDone}
                      >
                        Mark all pages done
                      </button>
                    )}
                  </div>
                  {sendResult && (
                    <pre className="mt-3 max-h-80 overflow-auto rounded-md border border-gray-200 p-3 font-mono text-xs whitespace-pre-wrap dark:border-slate-700">
                      {sendResult}
                    </pre>
                  )}
                </section>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
