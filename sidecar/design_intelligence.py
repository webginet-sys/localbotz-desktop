"""Design Intelligence for LocalBotz — Webginet Team original.

A self-learning frontend design memory plus website design analysis,
design research/strategy, design-system tokens, measurable quality
scoring and an approval-gated workflow, built on the existing
LocalBotz architecture (SQLite store under the app data dir, like
Planner; fetch safeguards reused from the Browser Agent; secret
refusal reused from Agent Memory).

Honest limits, in plain words:
- Page analysis is structured extraction from HTML/CSS (DOM summary,
  components, palette, typography, spacing, breakpoints, states,
  accessibility signals). Responsive verdicts are inferred from
  breakpoints/layout signals unless a real headless browser is
  installed; screenshots are only captured when Chromium/Chrome is
  actually found on the machine, otherwise the status says so.
- Search is ranked keyword/FTS-style retrieval. No embeddings are
  claimed when none are configured.
- External websites are design inspiration only: patterns are stored
  as abstract guidance, never copied assets, logos, text or designs.
  Login-walled pages are not scraped; robots.txt disallow rules for
  the path are respected where they can be read.
- The workflow never deploys and never writes application code by
  itself. Major changes stop at an approval gate; the approved
  design brief is handed to the Coding Agent / App Builder, whose
  own per-file accept flow still applies.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

MODULES = (
    "b2c-ecommerce", "b2b-commerce", "marketplace",
    "restaurant-management", "food-delivery", "product-catalog",
    "order-management", "inventory", "supply-chain",
    "vendor-management", "customer-management", "delivery",
    "admin-dashboard", "analytics-bi", "general",
)
STYLES = (
    "premium-minimal", "enterprise-dashboard", "modern-saas",
    "marketplace", "food-delivery", "editorial",
    "conversion-ecommerce", "data-dense-admin",
)
CATEGORIES = ("visual", "component", "ux", "learning")
STATUSES = ("candidate", "approved", "rejected", "failed",
            "successful", "superseded")
DEVICES = ("desktop", "tablet", "mobile", "responsive")
MIN_QUALITY = 0.35          # below this, candidate/approved refused
MAX_HTML_CHARS = 2_000_000
FETCH_MIN_INTERVAL = 2.0    # seconds between fetches per host

WORKFLOW_STEPS = (
    "understand-page", "design-system", "memory-search",
    "reference-browse", "extract", "strategy", "approval-gate",
    "generate", "run", "screenshot-evaluate", "refine",
    "functional-tests", "save-learning", "report",
)


class DesignError(ValueError):
    """Plain-words design-intelligence failure."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _id(prefix="des") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _clean(value, limit=2000) -> str:
    return str(value or "").strip()[:limit]


def _slug(value, fallback="general") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-",
                  str(value or "").lower()).strip("-")
    return slug[:60] or fallback


def _clamp01(value, default=0.5) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def detect_secret(text) -> str | None:
    """Reuse Agent Memory's secret patterns; never store secrets."""
    try:
        from agent_memory import detect_secret as _detect
    except ImportError:  # pragma: no cover - package import
        try:
            from .agent_memory import detect_secret as _detect
        except ImportError:
            return None
    return _detect(str(text or ""))


# ---------------------------------------------------------------- tokens

def default_tokens(style="modern-saas") -> dict:
    """Original LocalBotz design tokens, light + dark.

    Colour pairs are chosen to pass WCAG AA for body text; the
    validator below proves it numerically instead of asserting it.
    """
    accents = {
        "premium-minimal": "#111827", "enterprise-dashboard": "#1d4ed8",
        "modern-saas": "#0f766e", "marketplace": "#b45309",
        "food-delivery": "#c2410c", "editorial": "#7c2d12",
        "conversion-ecommerce": "#15803d", "data-dense-admin": "#334155",
    }
    accent = accents.get(style, "#0f766e")
    return {
        "style": style if style in STYLES else "modern-saas",
        "color": {
            "light": {"bg": "#f7fafa", "surface": "#ffffff",
                      "text": "#1f2937", "muted": "#52606d",
                      "border": "#d9e2e2", "accent": accent,
                      "on-accent": "#ffffff",
                      "accent-soft": "#e6f4f1", "danger": "#b91c1c",
                      "success": "#15803d", "warning": "#92400e"},
            "dark": {"bg": "#0f172a", "surface": "#1e293b",
                     "text": "#e2e8f0", "muted": "#a8b6c6",
                     "border": "#334155", "accent": "#5eead4",
                     "on-accent": "#042f2e",
                     "accent-soft": "#134e4a", "danger": "#fca5a5",
                     "success": "#86efac", "warning": "#fcd34d"},
        },
        "typography": {
            "font-ui": "-apple-system, 'Segoe UI', Roboto, sans-serif",
            "font-code": "ui-monospace, Menlo, Consolas, monospace",
            "scale": {"caption": 12, "body": 14, "body-lg": 16,
                      "h3": 18, "h2": 22, "h1": 28, "display": 36},
            "weights": {"regular": 400, "medium": 500,
                        "semibold": 600, "bold": 700},
            "line-height": {"body": 1.5, "heading": 1.2},
        },
        "spacing": {"base": 4,
                    "scale": [0, 4, 8, 12, 16, 20, 24, 32, 40, 48, 64]},
        "radius": {"sm": 6, "md": 8, "lg": 12, "xl": 16, "pill": 999},
        "shadow": {
            "sm": "0 1px 2px rgba(15,23,42,.08)",
            "md": "0 4px 16px rgba(15,23,42,.12)",
            "lg": "0 12px 32px rgba(15,23,42,.18)"},
        "breakpoints": {"mobile": 0, "tablet": 640, "desktop": 1024,
                        "wide": 1280},
        "animation": {"fast": 120, "base": 200, "slow": 320,
                      "easing": "cubic-bezier(.2,.8,.2,1)",
                      "reduced-motion": "respect prefers-reduced-motion"},
        "accessibility": {
            "min-contrast-body": 4.5, "min-contrast-large": 3.0,
            "min-touch-target": 44, "focus-visible": True,
            "rules": [
                "Body text contrast at least 4.5:1, large text 3:1.",
                "Interactive targets at least 44x44 px on touch.",
                "Every input has a visible label; errors are text, "
                "not colour alone.",
                "Keyboard focus is always visible; order follows "
                "the visual order.",
                "Images carry alt text or are marked decorative.",
                "Motion respects prefers-reduced-motion."]},
    }


def _rgb(color):
    text = str(color or "").strip().lower()
    named = {"white": (255, 255, 255), "black": (0, 0, 0),
             "red": (255, 0, 0), "green": (0, 128, 0),
             "blue": (0, 0, 255), "gray": (128, 128, 128),
             "grey": (128, 128, 128)}
    if text in named:
        return named[text]
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", text)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    m = re.fullmatch(r"rgba?\(([^)]+)\)", text)
    if m:
        parts = [p.strip() for p in m.group(1).split(",")]
        try:
            vals = []
            for p in parts[:3]:
                vals.append(int(float(p[:-1]) * 2.55)
                            if p.endswith("%") else int(float(p)))
            return tuple(max(0, min(255, v)) for v in vals)
        except ValueError:
            return None
    return None


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(rgb)


def contrast_ratio(fg, bg):
    """WCAG 2.x contrast ratio, or None if a colour is unparsable."""
    a, b = _rgb(fg), _rgb(bg)
    if a is None or b is None:
        return None

    def lum(rgb):
        def chan(v):
            v = v / 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, bl = (chan(v) for v in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return round((hi + 0.05) / (lo + 0.05), 2)


def validate_tokens(tokens) -> dict:
    """Numeric token validation: contrast pairs + spacing scale."""
    tokens = tokens if isinstance(tokens, dict) else {}
    checks, defects = [], []
    color = tokens.get("color") or {}
    for mode in ("light", "dark"):
        palette = color.get(mode) or {}
        for fg, bg, minimum in (("text", "bg", 4.5),
                                ("text", "surface", 4.5),
                                ("muted", "bg", 4.5),
                                ("on-accent", "accent", 4.5)):
            if fg in palette and bg in palette:
                ratio = contrast_ratio(palette[fg], palette[bg])
                ok = ratio is not None and ratio >= minimum
                checks.append({"check": f"{mode} {fg} on {bg}",
                               "ratio": ratio, "minimum": minimum,
                               "ok": ok})
                if not ok:
                    defects.append(
                        f"{mode}: {fg} on {bg} contrast "
                        f"{ratio} is below {minimum}:1.")
    spacing = (tokens.get("spacing") or {})
    scale = spacing.get("scale") or []
    base = spacing.get("base") or 4
    off_scale = [v for v in scale
                 if isinstance(v, (int, float)) and v % base]
    if off_scale:
        defects.append(f"Spacing values off the {base}px scale: "
                       f"{off_scale}.")
    if scale != sorted(scale):
        defects.append("Spacing scale is not in ascending order.")
    typo = (tokens.get("typography") or {}).get("scale") or {}
    if typo.get("body", 14) < 14:
        defects.append("Body font size below 14px hurts readability.")
    passed = sum(1 for c in checks if c["ok"])
    score = (passed / len(checks)) if checks else 0.0
    if defects:
        score = max(0.0, score - 0.1 * len(defects))
    return {"ok": not defects, "score": round(score, 3),
            "contrast_checks": checks, "defects": defects}


# ------------------------------------------------------------- HTML scan

_COMPONENT_SIGNALS = {
    "navigation": (r"<nav\b", r"role=[\"']navigation", r"navbar|topbar|main-nav"),
    "sidebar": (r"<aside\b", r"sidebar|side-nav|sidenav"),
    "product-card": (r"product[-_ ]?card", r"class=[\"'][^\"']*\bcard\b"),
    "restaurant-card": (r"restaurant[-_ ]?card", r"menu[-_ ]?item"),
    "search": (r"type=[\"']search", r"role=[\"']search", r"search[-_ ]?(box|bar|input)"),
    "filters": (r"filter", r"facet", r"sort[-_ ]?by"),
    "data-table": (r"<table\b", r"role=[\"']grid"),
    "form": (r"<form\b",),
    "dialog": (r"<dialog\b", r"role=[\"']dialog", r"modal"),
    "checkout": (r"checkout", r"add[-_ ]to[-_ ]cart", r"place[-_ ]order"),
    "chart": (r"<canvas\b", r"chart", r"<svg\b[^>]*class=[\"'][^\"']*chart"),
    "notification": (r"toast|notification|snackbar", r"role=[\"']alert"),
    "tabs": (r"role=[\"']tab", r"tab[-_ ]?(list|panel|button)"),
    "dropdown": (r"<select\b", r"dropdown", r"aria-haspopup"),
    "pagination": (r"pagination", r"aria-label=[\"']pagination"),
    "breadcrumb": (r"breadcrumb",),
    "hero": (r"hero", r"<h1\b"),
    "footer": (r"<footer\b",),
}
_STATE_SIGNALS = {
    "hover": r":hover", "focus": r":focus", "loading": r"loading|spinner|skeleton|aria-busy",
    "empty": r"empty[-_ ]?state|no[-_ ]results|nothing[-_ ]here",
    "error": r"error[-_ ]?(state|message)|role=[\"']alert|aria-invalid",
    "disabled": r"disabled|aria-disabled",
    "selected": r"aria-selected|aria-current|\.active\b",
    "expanded": r"aria-expanded",
}


class _DomScan(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = Counter()
        self.depth = 0
        self.max_depth = 0
        self.headings = []
        self.images = self.images_alt = 0
        self.inputs = self.inputs_labelled = 0
        self.buttons = self.links = 0
        self.aria = Counter()
        self.roles = Counter()
        self.classes = Counter()
        self.styles = []
        self.inline_styles = []
        self.title = ""
        self.lang = ""
        self._capture = None
        self._label_for = set()
        self._input_ids = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags[tag] += 1
        self.depth += 1
        self.max_depth = max(self.max_depth, self.depth)
        if tag == "html":
            self.lang = a.get("lang", "")
        if tag in ("h1", "h2", "h3"):
            self._capture = tag
        if tag == "title":
            self._capture = "title"
        if tag == "img":
            self.images += 1
            if "alt" in a:
                self.images_alt += 1
        if tag in ("input", "select", "textarea"):
            self.inputs += 1
            if a.get("aria-label") or a.get("aria-labelledby"):
                self.inputs_labelled += 1
            elif a.get("id"):
                self._input_ids.append(a["id"])
        if tag == "label" and a.get("for"):
            self._label_for.add(a["for"])
        if tag == "button":
            self.buttons += 1
        if tag == "a":
            self.links += 1
        for key in a:
            if key.startswith("aria-"):
                self.aria[key] += 1
        if a.get("role"):
            self.roles[a["role"]] += 1
        for cls in (a.get("class") or "").split():
            self.classes[cls] += 1
        if a.get("style"):
            self.inline_styles.append(a["style"])
        if tag == "style":
            self._capture = "style"

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.depth = max(0, self.depth - 1)

    def handle_endtag(self, tag):
        self.depth = max(0, self.depth - 1)
        if self._capture == tag:
            self._capture = None

    def handle_data(self, data):
        if self._capture == "style":
            self.styles.append(data)
        elif self._capture == "title":
            self.title += data.strip()
        elif self._capture in ("h1", "h2", "h3") and data.strip():
            self.headings.append({"level": self._capture,
                                  "text": data.strip()[:120]})


def _css_values(css, prop):
    return re.findall(rf"{prop}\s*:\s*([^;{{}}]+)", css, re.I)


def analyze_html(html, url="") -> dict:
    """Structured design extraction from supplied HTML/CSS.

    Pure function, no network. Everything reported is measured from
    the markup; responsive verdicts are labelled as inferred.
    """
    raw = str(html or "")[:MAX_HTML_CHARS]
    if not raw.strip():
        raise DesignError("Paste some HTML or give a page URL first.")
    scan = _DomScan()
    try:
        scan.feed(raw)
    except Exception:
        pass
    labelled = scan.inputs_labelled + sum(
        1 for i in scan._input_ids if i in scan._label_for)
    css = "\n".join(scan.styles) + "\n" + "\n".join(scan.inline_styles)
    lower = raw.lower()

    colors = Counter()
    for token in re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]+\)", css):
        rgb = _rgb(token)
        if rgb:
            colors[_hex(rgb)] += 1
    palette = [{"color": c, "uses": n}
               for c, n in colors.most_common(12)]

    families = Counter(
        f.split(",")[0].strip().strip("'\"")
        for f in _css_values(css, "font-family"))
    sizes = Counter(
        s.strip() for s in _css_values(css, "font-size"))
    weights = Counter(
        w.strip() for w in _css_values(css, "font-weight"))
    spacing_vals = []
    for prop in ("margin", "padding", "gap"):
        for val in _css_values(css, prop):
            spacing_vals += [int(v) for v in
                             re.findall(r"(\d+(?:\.\d+)?)px", val)]
    spacing_counter = Counter(int(v) for v in spacing_vals)
    radii = Counter(r.strip()
                    for r in _css_values(css, "border-radius"))
    shadows = [s.strip()[:120]
               for s in _css_values(css, "box-shadow")][:8]
    breakpoints = sorted({
        int(v) for v in re.findall(
            r"@media[^{]*?(?:max|min)-width\s*:\s*(\d+)px", css)})
    layout = {
        "grid": len(re.findall(r"display\s*:\s*(?:inline-)?grid", css)),
        "flex": len(re.findall(r"display\s*:\s*(?:inline-)?flex", css)),
        "float": len(re.findall(r"float\s*:", css)),
        "position_fixed": len(re.findall(r"position\s*:\s*fixed", css)),
        "position_sticky": len(re.findall(r"position\s*:\s*sticky", css)),
    }
    components = {}
    for name, patterns in _COMPONENT_SIGNALS.items():
        hits = sum(len(re.findall(p, lower)) for p in patterns)
        if hits:
            components[name] = hits
    states = {name: bool(re.search(p, lower))
              for name, p in _STATE_SIGNALS.items()}

    # Contrast pairs declared in the same CSS rule.
    pairs = []
    for rule in re.findall(r"\{([^{}]*)\}", css):
        fg = re.search(r"(?<![-\w])color\s*:\s*([^;]+)", rule)
        bg = re.search(r"background(?:-color)?\s*:\s*([^;]+)", rule)
        if fg and bg:
            ratio = contrast_ratio(fg.group(1).strip(),
                                   bg.group(1).strip())
            if ratio:
                pairs.append({"fg": fg.group(1).strip()[:30],
                              "bg": bg.group(1).strip()[:30],
                              "ratio": ratio, "aa": ratio >= 4.5})
    pairs = pairs[:20]

    a11y = {
        "lang": scan.lang or None,
        "images": scan.images, "images_with_alt": scan.images_alt,
        "inputs": scan.inputs, "inputs_labelled": labelled,
        "aria_attributes": dict(scan.aria.most_common(12)),
        "roles": dict(scan.roles.most_common(12)),
        "focus_style": bool(re.search(r":focus", css)),
        "contrast_pairs": pairs,
        "contrast_aa_share": (
            round(sum(1 for p in pairs if p["aa"]) / len(pairs), 3)
            if pairs else None),
    }
    responsive = {
        "basis": "inferred-from-css",
        "breakpoints_px": breakpoints,
        "viewport_meta": bool(re.search(
            r"name=[\"']viewport", lower)),
        "desktop": "layout signals present" if layout["grid"]
                   or layout["flex"] else "no grid/flex signals",
        "tablet": ("breakpoint in 600-1024 range"
                   if any(600 <= b <= 1024 for b in breakpoints)
                   else "no tablet breakpoint found"),
        "mobile": ("breakpoint under 640px"
                   if any(b < 640 for b in breakpoints)
                   else "no mobile breakpoint found"),
    }
    analysis = {
        "url": _safe_url(url) if url else "",
        "title": scan.title[:200],
        "dom": {"elements": sum(scan.tags.values()),
                "max_depth": scan.max_depth,
                "tags": dict(scan.tags.most_common(20)),
                "headings": scan.headings[:20],
                "buttons": scan.buttons, "links": scan.links,
                "top_classes": [c for c, _ in
                                scan.classes.most_common(20)]},
        "components": components,
        "palette": palette,
        "typography": {
            "families": [{"family": f, "uses": n}
                         for f, n in families.most_common(6)],
            "sizes": [{"size": s, "uses": n}
                      for s, n in sizes.most_common(10)],
            "weights": [{"weight": w, "uses": n}
                        for w, n in weights.most_common(6)]},
        "spacing": {
            "values_px": [{"value": v, "uses": n} for v, n in
                          sorted(spacing_counter.items())][:24],
            "base_guess": _spacing_base(spacing_counter)},
        "radius": [{"value": r, "uses": n}
                   for r, n in radii.most_common(8)],
        "shadows": shadows,
        "layout": layout,
        "states": states,
        "accessibility": a11y,
        "responsive": responsive,
        "analyzed_at": _now(),
    }
    analysis["scores"] = score_analysis(analysis)
    analysis["weaknesses"] = weaknesses(analysis)
    return analysis


def _spacing_base(counter):
    vals = [v for v in counter if v]
    if not vals:
        return None
    for base in (8, 4, 5, 10):
        share = sum(counter[v] for v in vals if v % base == 0)
        if share / max(1, sum(counter.values())) >= 0.8:
            return base
    return None


def score_analysis(analysis) -> dict:
    """Measurable rubric: numeric scores with the evidence used."""
    a11y = analysis.get("accessibility") or {}
    resp = analysis.get("responsive") or {}
    states = analysis.get("states") or {}
    spacing = analysis.get("spacing") or {}
    typo = analysis.get("typography") or {}
    dom = analysis.get("dom") or {}

    contrast = a11y.get("contrast_aa_share")
    contrast_score = 0.5 if contrast is None else contrast
    alt = (a11y["images_with_alt"] / a11y["images"]
           if a11y.get("images") else 1.0)
    labels = (a11y["inputs_labelled"] / a11y["inputs"]
              if a11y.get("inputs") else 1.0)
    a11y_score = round(
        0.35 * contrast_score + 0.2 * alt + 0.2 * labels
        + 0.15 * (1 if a11y.get("focus_style") else 0)
        + 0.1 * (1 if a11y.get("lang") else 0), 3)

    h1 = sum(1 for h in dom.get("headings", [])
             if h["level"] == "h1")
    hierarchy = 1.0 if h1 == 1 else (0.6 if h1 else 0.2)
    if len(typo.get("sizes", [])) > 8:
        hierarchy -= 0.2
    if len(typo.get("families", [])) > 3:
        hierarchy -= 0.2

    vals = spacing.get("values_px") or []
    base = spacing.get("base_guess")
    if vals and base:
        on = sum(v["uses"] for v in vals if v["value"] % base == 0)
        spacing_score = on / max(1, sum(v["uses"] for v in vals))
    elif vals:
        spacing_score = 0.4
    else:
        spacing_score = 0.5

    resp_score = round(
        0.4 * (1 if resp.get("viewport_meta") else 0)
        + 0.3 * (1 if any(b < 640 for b in
                          resp.get("breakpoints_px", [])) else 0)
        + 0.3 * (1 if any(600 <= b <= 1024 for b in
                          resp.get("breakpoints_px", [])) else 0), 3)
    state_score = round(
        sum(1 for k in ("hover", "focus", "loading", "empty",
                        "error", "disabled") if states.get(k)) / 6, 3)
    components = analysis.get("components") or {}
    consistency = round(min(1.0, 0.4 + 0.1 * len(components)), 3)

    scores = {
        "contrast": round(contrast_score, 3),
        "accessibility": a11y_score,
        "hierarchy": round(max(0.0, hierarchy), 3),
        "spacing_consistency": round(spacing_score, 3),
        "responsive_coverage": resp_score,
        "state_coverage": state_score,
        "component_consistency": consistency,
    }
    scores["overall"] = round(sum(scores.values()) / len(scores), 3)
    return scores


def weaknesses(analysis) -> list:
    out = []
    a11y = analysis.get("accessibility") or {}
    resp = analysis.get("responsive") or {}
    states = analysis.get("states") or {}
    scores = analysis.get("scores") or score_analysis(analysis)
    if a11y.get("images") and a11y["images_with_alt"] < a11y["images"]:
        out.append(f"{a11y['images'] - a11y['images_with_alt']} of "
                   f"{a11y['images']} images have no alt attribute.")
    if a11y.get("inputs") and a11y["inputs_labelled"] < a11y["inputs"]:
        out.append(f"{a11y['inputs'] - a11y['inputs_labelled']} of "
                   f"{a11y['inputs']} form fields have no label.")
    if not a11y.get("focus_style"):
        out.append("No :focus style found — keyboard focus may be "
                   "invisible.")
    if a11y.get("contrast_aa_share") is not None and \
            a11y["contrast_aa_share"] < 1:
        out.append("Some declared colour pairs fail WCAG AA "
                   "contrast (4.5:1).")
    if not resp.get("viewport_meta"):
        out.append("No viewport meta tag — mobile rendering will "
                   "scale badly.")
    if not any(b < 640 for b in resp.get("breakpoints_px", [])):
        out.append("No mobile breakpoint under 640px found.")
    for state in ("loading", "empty", "error"):
        if not states.get(state):
            out.append(f"No {state} state signals found.")
    if scores.get("spacing_consistency", 1) < 0.7:
        out.append("Spacing values are off a consistent scale.")
    if scores.get("hierarchy", 1) < 0.7:
        out.append("Heading/type hierarchy looks weak or noisy.")
    return out


def _safe_url(url) -> str:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if not parsed.netloc:
        return str(url or "")[:300]
    host = parsed.hostname or ""
    netloc = host + (f":{parsed.port}" if parsed.port else "")
    return urllib.parse.urlunparse(
        (parsed.scheme or "https", netloc, parsed.path or "/",
         "", "", ""))[:500]


def screenshot_status() -> dict:
    """Real availability check — never faked."""
    for name in ("chromium", "chromium-browser", "google-chrome",
                 "google-chrome-stable", "chrome"):
        path = shutil.which(name)
        if path:
            return {"available": True, "engine": name, "path": path,
                    "note": "Headless capture via the installed "
                            "browser binary."}
    return {"available": False, "engine": None,
            "note": "No Chromium/Chrome binary found on this "
                    "machine, so screenshots are unavailable. "
                    "Install Chrome/Chromium to enable capture; "
                    "structured HTML/CSS analysis still works."}


def capture_screenshot(url, out_path, width=1280, height=900,
                       timeout=60) -> dict:
    status = screenshot_status()
    if not status["available"]:
        return {"ok": False, **status}
    url = _validate_public_url(url)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [status["path"], "--headless=new", "--disable-gpu",
           "--no-sandbox", f"--window-size={int(width)},{int(height)}",
           f"--screenshot={out}", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except Exception as exc:
        return {"ok": False, "available": True,
                "note": f"Screenshot failed: {exc}"}
    ok = out.is_file() and out.stat().st_size > 0
    return {"ok": ok, "available": True, "engine": status["engine"],
            "path": str(out) if ok else "",
            "width": int(width), "height": int(height),
            "note": "" if ok else
                    f"Browser exited {proc.returncode} without an "
                    "image."}


def _validate_public_url(url) -> str:
    """Same SSRF posture as the Browser Agent: public http(s) only."""
    url = str(url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise DesignError("Only http(s) pages can be analyzed.")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".local"):
        raise DesignError("That address is on this machine/local "
                          "network, so it will not be fetched.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_private or ip.is_loopback
                           or ip.is_link_local or ip.is_reserved):
        raise DesignError("That address is private/local, so it "
                          "will not be fetched.")
    return url


# ------------------------------------------------------------------ seeds

def _seed_patterns() -> list:
    """Original generic patterns written for LocalBotz modules.

    (title, category, module, page_type, component, style, guidance,
    do, dont, quality) — source is marked localbotz-seed.
    """
    rows = [
        ("Scannable product grid with sticky filters", "component",
         "b2c-ecommerce", "listing", "product-card",
         "conversion-ecommerce",
         "Card grid with one clear price, rating and primary action "
         "per card; filters stay visible while scrolling on desktop "
         "and collapse to a sheet on mobile.",
         "Keep card heights equal; show discount and delivery hint "
         "on the card.",
         "Do not hide price behind hover or mix card sizes.", 0.88),
        ("One-page checkout with order summary rail", "ux",
         "b2c-ecommerce", "checkout", "checkout",
         "conversion-ecommerce",
         "Steps on the left, sticky summary with totals on the "
         "right; guest checkout first, account optional.",
         "Show delivery cost before payment; inline field errors.",
         "Do not force account creation or surprise fees late.",
         0.9),
        ("Bulk price table with quantity tiers", "component",
         "b2b-commerce", "product", "data-table",
         "enterprise-dashboard",
         "Tier pricing table, MOQ, lead time and credit terms next "
         "to the order quantity input; totals update live.",
         "Show per-unit and line totals together.",
         "Do not bury trade terms in a PDF only.", 0.86),
        ("Marketplace seller trust strip", "ux", "marketplace",
         "listing", "product-card", "marketplace",
         "Seller rating, fulfilment badge and return window on "
         "every listing card; sponsored items labelled plainly.",
         "Label ads; keep organic and sponsored visually distinct.",
         "Do not fake urgency counters.", 0.85),
        ("Restaurant menu with category rail", "component",
         "restaurant-management", "menu", "navigation",
         "food-delivery",
         "Sticky category rail, dish cards with photo, price, "
         "spice/diet tags and add button; cart bar pinned on mobile.",
         "Keep add-to-cart one tap; show unavailable items greyed.",
         "Do not reload the page per category.", 0.89),
        ("Live order tracking timeline", "ux", "food-delivery",
         "tracking", "notification", "food-delivery",
         "Status timeline (confirmed, preparing, on the way, "
         "delivered) with honest ETA range and rider contact.",
         "Update in place; show delays plainly.",
         "Do not show a fake moving map without real location.",
         0.87),
        ("Catalog faceted search", "component", "product-catalog",
         "listing", "filters", "marketplace",
         "Facets with counts, applied-filter chips, result count "
         "and sort; empty state offers clearing filters.",
         "Keep facet state in the URL for sharing.",
         "Do not reset scroll on every filter change.", 0.86),
        ("Order management queue", "component", "order-management",
         "list", "data-table", "data-dense-admin",
         "Dense table with status pills, bulk actions, saved views "
         "per status and row expansion for line items.",
         "Colour is never the only status signal; add text.",
         "Do not paginate away urgent orders without a filter.",
         0.88),
        ("Inventory low-stock board", "ux", "inventory", "dashboard",
         "dashboard-widget", "enterprise-dashboard",
         "Low-stock and expiry widgets first, reorder action inline, "
         "warehouse switcher in the header.",
         "Show days-of-cover, not just units.",
         "Do not hide negative stock; flag it as an error state.",
         0.85),
        ("Supply chain shipment timeline", "component",
         "supply-chain", "detail", "notification",
         "enterprise-dashboard",
         "Milestone timeline with documents attached per milestone "
         "and delay reasons in plain words.",
         "Attach invoice/packing list to the milestone.",
         "Do not show ETAs without a confidence note.", 0.84),
        ("Vendor scorecard", "component", "vendor-management",
         "detail", "chart", "enterprise-dashboard",
         "On-time, quality and price-trend scorecards with period "
         "comparison and drill-down to purchase orders.",
         "Show the period and sample size with every score.",
         "Do not rank vendors on tiny samples without a note.",
         0.84),
        ("Customer 360 profile", "ux", "customer-management",
         "detail", "sidebar", "modern-saas",
         "Profile header, tabbed orders/payments/notes, activity "
         "timeline; contact actions one click away.",
         "Keep consent and channel preferences visible.",
         "Do not expose full card or ID numbers.", 0.86),
        ("Delivery route board", "component", "delivery",
         "dashboard", "dashboard-widget", "data-dense-admin",
         "Unassigned, assigned and failed columns; driver capacity "
         "bars; failed deliveries carry a reason and retry action.",
         "Make reassignment drag-or-menu, both keyboard friendly.",
         "Do not auto-assign without showing the rule used.", 0.85),
        ("Admin dashboard KPI row", "visual", "admin-dashboard",
         "dashboard", "dashboard-widget", "enterprise-dashboard",
         "Four KPI cards max in the first row, each with delta vs "
         "previous period and a sparkline; details below the fold.",
         "One number, one delta, one trend per card.",
         "Do not fill the first screen with twelve equal widgets.",
         0.88),
        ("Analytics chart with table twin", "component",
         "analytics-bi", "report", "chart", "modern-saas",
         "Every chart ships with its data table, period picker and "
         "export; insights written as sentences above the chart.",
         "Label axes and units; state the data freshness.",
         "Do not use 3D or dual-axis charts for money.", 0.87),
        ("Premium minimal hero", "visual", "general", "landing",
         "hero", "premium-minimal",
         "One headline, one supporting line, one primary action, "
         "generous white space, single product image.",
         "Let spacing carry the hierarchy.",
         "Do not stack badges, sliders and popups above the fold.",
         0.85),
        ("Editorial article layout", "visual", "general", "article",
         "typography", "editorial",
         "Narrow measure (65ch), large serif or clean sans headings, "
         "pull quotes sparingly, captions under every image.",
         "Keep line length readable on mobile.",
         "Do not interrupt paragraphs with unrelated cards.", 0.84),
        ("Modern SaaS app shell", "component", "general", "app",
         "sidebar", "modern-saas",
         "Left sidebar with grouped nav, top bar with search and "
         "account, content max-width per page type.",
         "Highlight the current section; collapse on tablet.",
         "Do not nest navigation deeper than two levels.", 0.88),
        ("Search with suggestions and recent items", "ux", "general",
         "search", "search", "modern-saas",
         "Instant suggestions grouped by type, recent searches, "
         "keyboard navigation, honest no-results state.",
         "Highlight the matched text; keep Enter predictable.",
         "Do not search on every keystroke without debounce.", 0.86),
        ("Form with inline validation", "ux", "general", "form",
         "form", "modern-saas",
         "Labels above fields, help text under, errors inline in "
         "text with icon, submit keeps entered data on failure.",
         "Validate on blur, re-validate on type after an error.",
         "Do not clear the form or report errors by colour only.",
         0.9),
        ("Loading, empty and error trio", "ux", "general", "list",
         "notification", "modern-saas",
         "Skeleton rows while loading, illustrated empty state with "
         "one action, error state with retry and plain reason.",
         "Keep layout stable between states to avoid jumps.",
         "Do not show a spinner for under 300ms.", 0.88),
        ("Accessible dialog pattern", "component", "general",
         "dialog", "dialog", "modern-saas",
         "Focus moves into the dialog, Esc closes, focus returns to "
         "the opener, background inert, labelled by its heading.",
         "One primary action, one cancel, destructive in red text.",
         "Do not stack dialogs or trap focus incorrectly.", 0.9),
        ("Spacing scale discipline", "visual", "general", "system",
         "spacing", "modern-saas",
         "All margins/padding/gaps from a 4px scale; section gaps "
         "larger than component gaps larger than inline gaps.",
         "Audit with the token validator before shipping.",
         "Do not nudge single elements off-scale to fix alignment.",
         0.87),
        ("Type hierarchy in five sizes", "visual", "general",
         "system", "typography", "premium-minimal",
         "Display, h1, h2, body, caption — weight and spacing do "
         "the rest; body at least 14px, line-height 1.5.",
         "One family for UI, one for code at most.",
         "Do not shrink body text to fit more on screen.", 0.86),
        ("Dark theme parity", "visual", "general", "system",
         "color", "modern-saas",
         "Every light token has a dark pair with AA contrast; "
         "shadows soften, borders carry separation in dark mode.",
         "Validate both themes with contrast checks.",
         "Do not invert colours mechanically.", 0.85),
        ("Data-dense table rules", "component", "admin-dashboard",
         "list", "data-table", "data-dense-admin",
         "Sticky header, right-aligned numbers, row hover, density "
         "toggle, column chooser, export of the filtered set.",
         "Keep row height at least 36px for touch laptops.",
         "Do not centre-align numbers or hide totals.", 0.87),
        ("Mobile bottom action bar", "ux", "food-delivery", "detail",
         "navigation", "food-delivery",
         "Primary action pinned bottom with total price; content "
         "scrolls beneath; safe-area padding respected.",
         "Keep the total visible while choosing options.",
         "Do not cover content without bottom padding.", 0.86),
        ("Trust and proof near the price", "ux", "b2c-ecommerce",
         "product", "checkout", "conversion-ecommerce",
         "Delivery estimate, returns and warranty beside the buy "
         "button; reviews summary with count, not stars alone.",
         "Show the full price including taxes where required.",
         "Do not invent review counts or countdowns.", 0.85),
    ]
    out = []
    for (title, category, module, page_type, component, style,
         guidance, do, dont, quality) in rows:
        out.append({
            "title": title, "category": category, "module": module,
            "page_type": page_type, "component_type": component,
            "visual_style": style, "guidance": guidance,
            "do": do, "dont": dont, "quality": quality,
            "confidence": 0.8, "relevance": 0.85,
            "industry": module, "device": "responsive",
            "source": "localbotz-seed", "status": "approved",
            "tokens_hint": {"style": style},
            "constraints": "Original LocalBotz guidance; adapt to "
                           "the project design system."})
    return out


# ------------------------------------------------------------------ store

class DesignStore:
    """SQLite design memory + evaluations + workflow runs."""

    def __init__(self, data_dir, sidecar=None, fetcher=None):
        self.sidecar = sidecar
        self.fetcher = fetcher
        self.dir = Path(data_dir) / "design-intelligence"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.dir / "design.db"),
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._last_fetch = {}
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS patterns(
              id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE,
              title TEXT, category TEXT, module TEXT, page_type TEXT,
              component_type TEXT, visual_style TEXT, industry TEXT,
              device TEXT, status TEXT, source TEXT,
              quality REAL, confidence REAL, relevance REAL,
              guidance TEXT, data TEXT, created TEXT, updated TEXT);
            CREATE TABLE IF NOT EXISTS pattern_history(
              id TEXT PRIMARY KEY, pattern_id TEXT, event TEXT,
              detail TEXT, created TEXT);
            CREATE TABLE IF NOT EXISTS evaluations(
              id TEXT PRIMARY KEY, target TEXT, scores TEXT,
              defects TEXT, outcome TEXT, pattern_ids TEXT,
              created TEXT);
            CREATE TABLE IF NOT EXISTS workflows(
              id TEXT PRIMARY KEY, request TEXT, module TEXT,
              style TEXT, status TEXT, steps TEXT, strategy TEXT,
              created TEXT, updated TEXT);
        """)
        self.db.commit()
        if not self.db.execute(
                "SELECT COUNT(*) c FROM patterns").fetchone()["c"]:
            for seed in _seed_patterns():
                self.add_pattern(seed, _seed=True)

    # -- patterns ----------------------------------------------------
    def _fingerprint(self, p) -> str:
        basis = "|".join(_clean(p.get(k), 4000).lower() for k in
                         ("title", "category", "module",
                          "component_type", "guidance"))
        return hashlib.sha256(basis.encode()).hexdigest()

    def _row(self, r) -> dict:
        data = json.loads(r["data"] or "{}")
        return {"id": r["id"], "title": r["title"],
                "category": r["category"], "module": r["module"],
                "page_type": r["page_type"],
                "component_type": r["component_type"],
                "visual_style": r["visual_style"],
                "industry": r["industry"], "device": r["device"],
                "status": r["status"], "source": r["source"],
                "quality": r["quality"], "confidence": r["confidence"],
                "relevance": r["relevance"], "guidance": r["guidance"],
                "created": r["created"], "updated": r["updated"],
                **data}

    def _history(self, pattern_id, event, detail=""):
        self.db.execute(
            "INSERT INTO pattern_history VALUES (?,?,?,?,?)",
            (_id("his"), pattern_id, event, _clean(detail, 1000),
             _now()))

    def add_pattern(self, pattern, _seed=False) -> dict:
        p = dict(pattern or {})
        title = _clean(p.get("title"), 200)
        guidance = _clean(p.get("guidance"), 4000)
        if not title or not guidance:
            raise DesignError("A pattern needs a title and guidance.")
        secret = detect_secret(f"{title}\n{guidance}\n"
                               f"{p.get('do','')}\n{p.get('dont','')}")
        if secret:
            raise DesignError(
                f"That looks like it contains {secret}. Design "
                "memory never stores secrets.")
        status = _slug(p.get("status") or "candidate")
        if status not in STATUSES:
            status = "candidate"
        quality = _clamp01(p.get("quality"), 0.6)
        if status in ("candidate", "approved", "successful") \
                and quality < MIN_QUALITY and not _seed:
            raise DesignError(
                f"Quality {quality:.2f} is below the "
                f"{MIN_QUALITY:.2f} floor for stored patterns; "
                "record it as rejected/failed learning instead.")
        record = {
            "title": title,
            "category": _slug(p.get("category") or "visual"),
            "module": _slug(p.get("module") or "general"),
            "page_type": _slug(p.get("page_type") or "general"),
            "component_type": _slug(p.get("component_type")
                                    or "general"),
            "visual_style": _slug(p.get("visual_style")
                                  or "modern-saas"),
            "industry": _slug(p.get("industry")
                              or p.get("module") or "general"),
            "device": _slug(p.get("device") or "responsive"),
            "status": status,
            "source": _clean(p.get("source") or "manual", 300),
            "quality": quality,
            "confidence": _clamp01(p.get("confidence"), 0.6),
            "relevance": _clamp01(p.get("relevance"), 0.7),
            "guidance": guidance,
        }
        if record["category"] not in CATEGORIES:
            record["category"] = "visual"
        extra = {k: p[k] for k in
                 ("do", "dont", "tokens_hint", "constraints",
                  "evidence", "date_analyzed")
                 if p.get(k) not in (None, "")}
        extra.setdefault("date_analyzed", _now()[:10])
        fingerprint = self._fingerprint(record)
        with self._lock:
            existing = self.db.execute(
                "SELECT * FROM patterns WHERE fingerprint=?",
                (fingerprint,)).fetchone()
            if existing:
                # Dedupe: merge into the existing row, keep history.
                old = self._row(existing)
                merged_quality = max(old["quality"], quality)
                new_status = old["status"]
                if status in ("approved", "successful") and \
                        old["status"] in ("candidate", "rejected"):
                    new_status = status
                self.db.execute(
                    "UPDATE patterns SET quality=?, confidence=?, "
                    "status=?, updated=? WHERE id=?",
                    (merged_quality,
                     max(old["confidence"], record["confidence"]),
                     new_status, _now(), old["id"]))
                self._history(old["id"], "merged-duplicate",
                              f"source={record['source']}")
                self.db.commit()
                return {**self.get_pattern(old["id"]),
                        "deduped": True}
            pid = _id("pat")
            self.db.execute(
                "INSERT INTO patterns VALUES "
                "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, fingerprint, record["title"],
                 record["category"], record["module"],
                 record["page_type"], record["component_type"],
                 record["visual_style"], record["industry"],
                 record["device"], record["status"],
                 record["source"], record["quality"],
                 record["confidence"], record["relevance"],
                 record["guidance"], json.dumps(extra), _now(),
                 _now()))
            self._history(pid, "created", f"status={status}")
            # Contradiction: a newer approved pattern with the same
            # title/module/component supersedes older approved ones.
            if status in ("approved", "successful"):
                olds = self.db.execute(
                    "SELECT id FROM patterns WHERE id!=? AND "
                    "lower(title)=lower(?) AND module=? AND "
                    "component_type=? AND status IN "
                    "('approved','candidate')",
                    (pid, title, record["module"],
                     record["component_type"])).fetchall()
                for old in olds:
                    self.db.execute(
                        "UPDATE patterns SET status='superseded', "
                        "updated=? WHERE id=?", (_now(), old["id"]))
                    self._history(old["id"], "superseded",
                                  f"by {pid}")
            self.db.commit()
        return {**self.get_pattern(pid), "deduped": False}

    def get_pattern(self, pattern_id) -> dict:
        row = self.db.execute("SELECT * FROM patterns WHERE id=?",
                              (_clean(pattern_id, 80),)).fetchone()
        if not row:
            raise DesignError("Design pattern not found.")
        pattern = self._row(row)
        pattern["history"] = [dict(r) for r in self.db.execute(
            "SELECT event, detail, created FROM pattern_history "
            "WHERE pattern_id=? ORDER BY created",
            (pattern["id"],)).fetchall()]
        return pattern

    def set_status(self, pattern_id, status, note="") -> dict:
        status = _slug(status)
        if status not in STATUSES:
            raise DesignError(f"Status must be one of {STATUSES}.")
        pattern = self.get_pattern(pattern_id)
        with self._lock:
            self.db.execute(
                "UPDATE patterns SET status=?, updated=? WHERE id=?",
                (status, _now(), pattern["id"]))
            self._history(pattern["id"], f"status:{status}", note)
            self.db.commit()
        return self.get_pattern(pattern["id"])

    def search(self, query="", module="", page_type="",
               component_type="", visual_style="", device="",
               category="", status="", min_quality=0.0,
               limit=20) -> dict:
        rows = self.db.execute("SELECT * FROM patterns").fetchall()
        terms = [t for t in re.split(r"[^a-z0-9]+",
                                     str(query or "").lower()) if t]
        filters = {"module": module, "page_type": page_type,
                   "component_type": component_type,
                   "visual_style": visual_style, "device": device,
                   "category": category, "status": status}
        scored = []
        for row in rows:
            p = self._row(row)
            if p["quality"] < float(min_quality or 0):
                continue
            if any(v and p[k] != _slug(v)
                   for k, v in filters.items()):
                continue
            if not status and p["status"] in ("rejected",
                                              "superseded"):
                continue
            hay = " ".join(str(p.get(k, "")) for k in
                           ("title", "guidance", "module",
                            "page_type", "component_type",
                            "visual_style", "category", "do",
                            "dont")).lower()
            hits = sum(hay.count(t) for t in terms)
            if terms and not hits:
                continue
            rank = (hits * 2.0 + p["quality"] * 2 + p["confidence"]
                    + p["relevance"]
                    + (0.6 if p["status"] == "successful" else
                       0.4 if p["status"] == "approved" else
                       -0.5 if p["status"] == "failed" else 0)
                    + (0.8 if module and p["module"] == _slug(module)
                       else 0))
            scored.append((rank, p))
        scored.sort(key=lambda x: -x[0])
        limit = max(1, min(100, int(limit or 20)))
        return {"method": "ranked-keyword (no embeddings configured)",
                "count": len(scored),
                "results": [{**p, "rank": round(r, 3)}
                            for r, p in scored[:limit]]}

    def overview(self) -> dict:
        rows = [self._row(r) for r in
                self.db.execute("SELECT * FROM patterns").fetchall()]

        def counts(key):
            return dict(Counter(p[key] for p in rows))

        evals = self.db.execute(
            "SELECT COUNT(*) c FROM evaluations").fetchone()["c"]
        runs = self.db.execute(
            "SELECT COUNT(*) c FROM workflows").fetchone()["c"]
        return {
            "patterns": len(rows),
            "by_category": counts("category"),
            "by_module": counts("module"),
            "by_status": counts("status"),
            "by_style": counts("visual_style"),
            "average_quality": round(
                sum(p["quality"] for p in rows) / len(rows), 3)
                if rows else 0,
            "evaluations": evals, "workflow_runs": runs,
            "modules": list(MODULES), "styles": list(STYLES),
            "categories": list(CATEGORIES),
            "screenshot": screenshot_status(),
            "tokens": default_tokens(),
            "token_validation": validate_tokens(default_tokens()),
        }

    # -- website analysis ---------------------------------------------
    def _browser(self):
        sidecar = self.sidecar
        fn = getattr(sidecar, "browser_agent_store", None) \
            if sidecar else None
        if callable(fn):
            try:
                return fn()
            except Exception:
                return None
        return None

    def _robots_allows(self, url) -> bool:
        parsed = urllib.parse.urlparse(url)
        robots = urllib.parse.urlunparse(
            (parsed.scheme, parsed.netloc, "/robots.txt", "", "", ""))
        try:
            req = urllib.request.Request(
                robots, headers={"User-Agent": "LocalBotz-Design"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                text = resp.read(65536).decode("utf-8", "replace")
        except Exception:
            return True  # unreadable robots: proceed, rate-limited
        agent_all, disallows = False, []
        for line in text.splitlines():
            line = line.split("#")[0].strip()
            if line.lower().startswith("user-agent:"):
                agent_all = line.split(":", 1)[1].strip() == "*"
            elif agent_all and line.lower().startswith("disallow:"):
                path = line.split(":", 1)[1].strip()
                if path:
                    disallows.append(path)
        path = parsed.path or "/"
        return not any(path.startswith(d) for d in disallows)

    def analyze_url(self, url, approved=False, save_candidate=False,
                    module="general") -> dict:
        url = _validate_public_url(url)
        host = urllib.parse.urlparse(url).hostname or ""
        wait = FETCH_MIN_INTERVAL - (
            time.time() - self._last_fetch.get(host, 0))
        if wait > 0:
            time.sleep(min(wait, FETCH_MIN_INTERVAL))
        browser = self._browser()
        html = None
        if browser is not None and hasattr(browser, "_fetch_raw"):
            gate = browser.check_permission("visit", url)
            if gate.get("decision") == "deny":
                raise DesignError(
                    f"Browser Agent permission denies {host}: "
                    f"{gate.get('reason', '')}")
            if gate.get("decision") == "ask" and not approved:
                return {"ok": False, "status": "needs_approval",
                        "url": _safe_url(url), "host": host,
                        "reason": gate.get("reason", "")}
            raw = browser._fetch_raw(url)
            if raw.get("status", 200) >= 400:
                raise DesignError(
                    f"Page returned HTTP {raw.get('status')}.")
            html = raw["body"].decode("utf-8", "replace")
        elif self.fetcher is not None:
            html = self.fetcher(url)
            if isinstance(html, bytes):
                html = html.decode("utf-8", "replace")
        else:
            if not self._robots_allows(url):
                raise DesignError(
                    "robots.txt disallows this path, so it was "
                    "not fetched.")
            req = urllib.request.Request(url, headers={
                "User-Agent": "LocalBotz-DesignIntelligence",
                "Accept": "text/html,application/xhtml+xml"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    html = resp.read(MAX_HTML_CHARS).decode(
                        "utf-8", "replace")
            except Exception as exc:
                raise DesignError(
                    f"Could not open {_safe_url(url)} ({exc}).")
        self._last_fetch[host] = time.time()
        analysis = analyze_html(html, url=url)
        result = {"ok": True, "status": "analyzed",
                  "analysis": analysis}
        if save_candidate:
            result["candidate"] = self.save_analysis_candidate(
                analysis, module=module)
        return result

    def save_analysis_candidate(self, analysis, module="general",
                                title="") -> dict:
        """Extract abstract pattern guidance — never copied assets."""
        scores = analysis.get("scores") or {}
        components = ", ".join(
            sorted((analysis.get("components") or {}).keys())) \
            or "general layout"
        guidance = (
            f"Reference structure uses {components}. Palette uses "
            f"{len(analysis.get('palette') or [])} main colours; "
            f"breakpoints {analysis.get('responsive', {}).get('breakpoints_px')}. "
            f"Measured quality {scores.get('overall')}. Adapt the "
            "structure to the LocalBotz design system; do not copy "
            "assets, text or branding.")
        return self.add_pattern({
            "title": title or f"Reference pattern: "
                              f"{analysis.get('title') or analysis.get('url') or 'page'}"[:160],
            "category": "component", "module": module,
            "component_type": "reference",
            "guidance": guidance,
            "quality": max(MIN_QUALITY,
                           float(scores.get("overall") or 0.5)),
            "confidence": 0.55, "relevance": 0.6,
            "source": analysis.get("url") or "pasted-html",
            "status": "candidate",
            "evidence": {"scores": scores,
                         "components": analysis.get("components"),
                         "weaknesses": analysis.get("weaknesses")},
        })

    def compare(self, analyses) -> dict:
        """Rank analyzed pages/approaches with reasons."""
        ranked = []
        for item in analyses or []:
            analysis = item.get("analysis", item) \
                if isinstance(item, dict) else {}
            scores = analysis.get("scores") or score_analysis(analysis)
            ranked.append({
                "url": analysis.get("url", ""),
                "title": analysis.get("title", ""),
                "overall": scores.get("overall", 0),
                "scores": scores,
                "strengths": [k for k, v in scores.items()
                              if k != "overall" and v >= 0.8],
                "weaknesses": analysis.get("weaknesses")
                              or weaknesses(analysis),
            })
        ranked.sort(key=lambda r: -r["overall"])
        for i, row in enumerate(ranked):
            row["rank"] = i + 1
            row["reason"] = (
                f"Overall {row['overall']}; strong on "
                f"{', '.join(row['strengths']) or 'nothing measured'}; "
                f"{len(row['weaknesses'])} measured weaknesses.")
        return {"compared": len(ranked), "ranking": ranked,
                "basis": "measured rubric scores from HTML/CSS "
                         "extraction, not visual opinion"}

    # -- strategy -------------------------------------------------------
    def strategy(self, request, module="general",
                 style="modern-saas", page_type="",
                 current_html="", current_description="",
                 reference_analyses=None) -> dict:
        request = _clean(request, 2000)
        if not request:
            raise DesignError("Describe the design request first.")
        module = _slug(module)
        if module not in MODULES:
            module = "general"
        style = _slug(style)
        if style not in STYLES:
            style = "modern-saas"
        current_weaknesses = []
        if current_html:
            current_weaknesses = analyze_html(
                current_html)["weaknesses"]
        elif current_description:
            current_weaknesses = [
                "Current page described, not measured: "
                + _clean(current_description, 500)]
        found = self.search(request, module=module,
                            visual_style=style, limit=8)["results"]
        for extra_query, extra_module, extra_style in (
                (request, module, ""), ("", module, ""),
                ("", "", style), ("", "general", "")):
            if len(found) >= 6:
                break
            extra = self.search(extra_query, module=extra_module,
                                visual_style=extra_style,
                                limit=8)["results"]
            seen = {p["id"] for p in found}
            found += [p for p in extra if p["id"] not in seen]
        selected = found[:6]
        tokens = default_tokens(style)
        comparison = self.compare(reference_analyses) \
            if reference_analyses else None
        layout_plan = [
            "App shell: grouped sidebar/top bar from the design "
            "system; content width by page type.",
            f"Primary region optimised for {module.replace('-', ' ')} "
            f"in {style.replace('-', ' ')} style.",
            "Responsive: single column under 640px, two-column "
            "tablet, full layout from 1024px.",
            "Loading skeleton, empty state and error state designed "
            "with the page, not after it.",
        ]
        component_plan = [
            {"component": p["component_type"], "pattern": p["title"],
             "why": p["guidance"][:220]} for p in selected]
        brief_lines = [
            f"# Design brief: {request}",
            f"Module: {module} · Style: {style}"
            + (f" · Page: {page_type}" if page_type else ""),
            "", "## Selected patterns (from design memory)"]
        for p in selected:
            brief_lines.append(
                f"- {p['title']} (quality {p['quality']}, "
                f"{p['status']}): {p['guidance']}")
            if p.get("do"):
                brief_lines.append(f"  Do: {p['do']}")
            if p.get("dont"):
                brief_lines.append(f"  Don't: {p['dont']}")
        brief_lines += [
            "", "## Tokens",
            f"Accent {tokens['color']['light']['accent']}, spacing "
            f"base {tokens['spacing']['base']}px, radius md "
            f"{tokens['radius']['md']}px, body "
            f"{tokens['typography']['scale']['body']}px.",
            "", "## Rules",
            "- Reuse existing components and tokens; extend, do "
            "not duplicate.",
            "- Preserve business logic, APIs, auth and workflows.",
            "- WCAG AA contrast, 44px touch targets, visible focus, "
            "labelled fields.",
            "- Original design only; references are inspiration, "
            "never copied assets/text/branding.",
            "- Major changes need user approval before coding; "
            "nothing auto-deploys.",
        ]
        if current_weaknesses:
            brief_lines += ["", "## Current weaknesses"] + \
                [f"- {w}" for w in current_weaknesses]
        return {
            "request": request, "module": module, "style": style,
            "page_type": _slug(page_type) if page_type else "",
            "current_weaknesses": current_weaknesses,
            "selected_patterns": selected,
            "reference_comparison": comparison,
            "tokens": tokens,
            "token_validation": validate_tokens(tokens),
            "layout_plan": layout_plan,
            "component_plan": component_plan,
            "accessibility_plan": tokens["accessibility"]["rules"],
            "risks": [
                "Reference patterns are candidates until approved "
                "and proven in this product.",
                "Responsive verdicts from CSS are inferred unless "
                "screenshots were captured on a real browser.",
                "Do not change business workflows to fit a layout."],
            "approval_required": True,
            "design_brief": "\n".join(brief_lines),
        }

    # -- evaluation / learning -------------------------------------------
    def evaluate(self, html="", analysis=None, target="page",
                 pattern_ids=None, outcome="") -> dict:
        if analysis is None:
            if not html:
                raise DesignError(
                    "Give HTML or an analysis to evaluate.")
            analysis = analyze_html(html)
        scores = analysis.get("scores") or score_analysis(analysis)
        defects = []
        for text in analysis.get("weaknesses") or weaknesses(analysis):
            severity = "high" if any(
                k in text for k in ("alt", "label", "contrast",
                                    "viewport", "focus")) else "medium"
            defects.append({"defect": text, "severity": severity,
                            "fix": _fix_for(text)})
        outcome = _slug(outcome) if outcome else ""
        if outcome and outcome not in ("approved", "rejected",
                                       "failed", "successful"):
            raise DesignError("Outcome must be approved, rejected, "
                              "failed or successful.")
        eid = _id("eval")
        with self._lock:
            self.db.execute(
                "INSERT INTO evaluations VALUES (?,?,?,?,?,?,?)",
                (eid, _clean(target, 200), json.dumps(scores),
                 json.dumps(defects), outcome,
                 json.dumps(pattern_ids or []), _now()))
            self.db.commit()
        learned = []
        if outcome:
            delta = {"successful": 0.05, "approved": 0.03,
                     "rejected": -0.05, "failed": -0.08}[outcome]
            for pid in pattern_ids or []:
                try:
                    p = self.get_pattern(pid)
                except DesignError:
                    continue
                new_quality = round(max(0.05, min(
                    1.0, p["quality"] + delta)), 3)
                with self._lock:
                    self.db.execute(
                        "UPDATE patterns SET quality=?, status=?, "
                        "updated=? WHERE id=?",
                        (new_quality,
                         outcome if outcome in ("successful",
                                                "failed")
                         else p["status"], _now(), pid))
                    self._history(pid, f"evaluation:{outcome}",
                                  f"score={scores.get('overall')} "
                                  f"quality->{new_quality}")
                    self.db.commit()
                learned.append({"pattern_id": pid,
                                "quality": new_quality,
                                "outcome": outcome})
        return {"id": eid, "target": _clean(target, 200),
                "scores": scores, "defects": defects,
                "outcome": outcome, "learning_applied": learned,
                "screenshot": screenshot_status()}

    def list_evaluations(self, limit=30) -> list:
        rows = self.db.execute(
            "SELECT * FROM evaluations ORDER BY created DESC "
            "LIMIT ?", (max(1, min(100, int(limit or 30))),)
        ).fetchall()
        return [{"id": r["id"], "target": r["target"],
                 "scores": json.loads(r["scores"] or "{}"),
                 "defects": json.loads(r["defects"] or "[]"),
                 "outcome": r["outcome"],
                 "pattern_ids": json.loads(r["pattern_ids"] or "[]"),
                 "created": r["created"]} for r in rows]

    # -- workflow ---------------------------------------------------------
    def create_workflow(self, request, module="general",
                        style="modern-saas", page_type="",
                        current_html="", reference_urls=None,
                        approved_fetch=False) -> dict:
        steps = [{"step": s, "status": "pending", "note": ""}
                 for s in WORKFLOW_STEPS]

        def mark(name, status, note=""):
            for step in steps:
                if step["step"] == name:
                    step["status"], step["note"] = status, note

        mark("understand-page", "done",
             "current HTML measured" if current_html
             else "request only; no current page supplied")
        mark("design-system", "done",
             "LocalBotz tokens loaded and validated")
        analyses, fetch_notes = [], []
        for url in (reference_urls or [])[:5]:
            try:
                out = self.analyze_url(url, approved=approved_fetch)
                if out.get("ok"):
                    analyses.append(out["analysis"])
                    self.save_analysis_candidate(
                        out["analysis"], module=module)
                else:
                    fetch_notes.append(
                        f"{url}: {out.get('status')}")
            except DesignError as exc:
                fetch_notes.append(f"{url}: {exc}")
        mark("reference-browse",
             "done" if analyses else "skipped",
             f"{len(analyses)} reference(s) analyzed"
             + (f"; {'; '.join(fetch_notes)}" if fetch_notes else ""))
        mark("extract", "done" if analyses else "skipped",
             "candidates saved to design memory (not auto-approved)"
             if analyses else "no references supplied")
        strategy = self.strategy(
            request, module=module, style=style, page_type=page_type,
            current_html=current_html,
            reference_analyses=analyses or None)
        mark("memory-search", "done",
             f"{len(strategy['selected_patterns'])} patterns selected")
        mark("strategy", "done", "design brief ready")
        mark("approval-gate", "awaiting-approval",
             "major code changes need your approval")
        wid = _id("run")
        with self._lock:
            self.db.execute(
                "INSERT INTO workflows VALUES (?,?,?,?,?,?,?,?,?)",
                (wid, _clean(request, 2000), strategy["module"],
                 strategy["style"], "awaiting-approval",
                 json.dumps(steps), json.dumps(strategy), _now(),
                 _now()))
            self.db.commit()
        return self.get_workflow(wid)

    def get_workflow(self, workflow_id) -> dict:
        row = self.db.execute(
            "SELECT * FROM workflows WHERE id=?",
            (_clean(workflow_id, 80),)).fetchone()
        if not row:
            raise DesignError("Workflow run not found.")
        return {"id": row["id"], "request": row["request"],
                "module": row["module"], "style": row["style"],
                "status": row["status"],
                "steps": json.loads(row["steps"] or "[]"),
                "strategy": json.loads(row["strategy"] or "{}"),
                "created": row["created"], "updated": row["updated"]}

    def list_workflows(self, limit=30) -> list:
        rows = self.db.execute(
            "SELECT id FROM workflows ORDER BY created DESC LIMIT ?",
            (max(1, min(100, int(limit or 30))),)).fetchall()
        return [self.get_workflow(r["id"]) for r in rows]

    def decide_workflow(self, workflow_id, decision,
                        evaluation_html="", outcome="") -> dict:
        run = self.get_workflow(workflow_id)
        if run["status"] != "awaiting-approval":
            raise DesignError(
                f"This run is {run['status']}, not awaiting approval.")
        decision = _slug(decision)
        steps = run["steps"]

        def mark(name, status, note=""):
            for step in steps:
                if step["step"] == name:
                    step["status"], step["note"] = status, note

        if decision in ("reject", "rejected", "deny"):
            mark("approval-gate", "rejected", "stopped by user")
            status = "rejected"
            evaluation = None
        elif decision in ("approve", "approved", "allow"):
            mark("approval-gate", "approved",
                 "brief may go to the Coding Agent / App Builder; "
                 "per-file accept still applies, no auto-deploy")
            mark("generate", "ready",
                 "hand design_brief to coding task")
            status = "approved"
            evaluation = None
            if evaluation_html:
                pattern_ids = [p["id"] for p in
                               run["strategy"].get(
                                   "selected_patterns", [])]
                evaluation = self.evaluate(
                    html=evaluation_html, target=run["request"],
                    pattern_ids=pattern_ids,
                    outcome=outcome or "successful")
                mark("run", "done", "implementation HTML supplied")
                mark("screenshot-evaluate", "done",
                     "rubric evaluation recorded; screenshot "
                     + ("available" if screenshot_status()["available"]
                        else "unavailable on this machine"))
                mark("refine", "done" if not evaluation["defects"]
                     else "needed",
                     f"{len(evaluation['defects'])} defects listed")
                mark("functional-tests", "pending",
                     "run the project test suite; not run by the "
                     "design workflow itself")
                mark("save-learning", "done",
                     "outcome recorded in design memory")
                mark("report", "done", "evaluation attached")
                status = "evaluated"
        else:
            raise DesignError("Decision must be approve or reject.")
        with self._lock:
            self.db.execute(
                "UPDATE workflows SET status=?, steps=?, updated=? "
                "WHERE id=?",
                (status, json.dumps(steps), _now(), run["id"]))
            self.db.commit()
        out = self.get_workflow(run["id"])
        if evaluation:
            out["evaluation"] = evaluation
        return out

    def coding_brief(self, workflow_id="", request="",
                     module="general", style="modern-saas") -> dict:
        """Brief consumable by coding.py run_task / App Builder."""
        if workflow_id:
            run = self.get_workflow(workflow_id)
            if run["status"] not in ("approved", "evaluated"):
                raise DesignError(
                    "Approve the workflow before handing its brief "
                    "to the Coding Agent.")
            strategy = run["strategy"]
        else:
            strategy = self.strategy(request, module=module,
                                     style=style)
        return {
            "task_prefix": strategy["design_brief"],
            "module": strategy["module"], "style": strategy["style"],
            "pattern_ids": [p["id"] for p in
                            strategy["selected_patterns"]],
            "note": "Prepend task_prefix to the coding task. The "
                    "Coding Agent still proposes diffs for per-file "
                    "accept; nothing is written or deployed by "
                    "Design Intelligence."}


def _fix_for(defect) -> str:
    text = defect.lower()
    if "alt" in text:
        return "Add meaningful alt text, or alt=\"\" if decorative."
    if "label" in text:
        return "Add a visible <label for> or aria-label per field."
    if "focus" in text:
        return "Add a :focus-visible outline using the accent token."
    if "contrast" in text:
        return "Darken text or lighten background to reach 4.5:1."
    if "viewport" in text:
        return "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">."
    if "mobile breakpoint" in text:
        return ("Add a max-width:640px layout: single column, "
                "44px targets.")
    if "loading" in text:
        return "Add skeleton rows matching the loaded layout."
    if "empty" in text:
        return "Add an empty state with one clear next action."
    if "error" in text:
        return "Add an error state with plain reason and retry."
    if "spacing" in text:
        return "Snap spacing values to the 4px token scale."
    if "hierarchy" in text:
        return ("One h1, five type sizes max, weight/spacing "
                "for the rest.")
    return "Review against the selected patterns and tokens."


def design_routes(store, method, path, query, body):
    body = body or {}
    q = {k: v[0] if isinstance(v, list) else v
         for k, v in (query or {}).items()}
    if path == "/design-intelligence/overview" and method == "GET":
        return 200, store.overview()
    if path == "/design-intelligence/search" and method == "GET":
        return 200, store.search(
            q.get("q", ""), module=q.get("module", ""),
            page_type=q.get("page_type", ""),
            component_type=q.get("component_type", ""),
            visual_style=q.get("style", ""), device=q.get("device", ""),
            category=q.get("category", ""), status=q.get("status", ""),
            min_quality=float(q.get("min_quality") or 0),
            limit=int(q.get("limit") or 20))
    if path == "/design-intelligence/pattern" and method == "GET":
        return 200, {"pattern": store.get_pattern(q.get("id", ""))}
    if path == "/design-intelligence/pattern" and method == "POST":
        return 200, {"pattern": store.add_pattern(body)}
    if path == "/design-intelligence/pattern/status" \
            and method == "POST":
        return 200, {"pattern": store.set_status(
            body.get("id", ""), body.get("status", ""),
            body.get("note", ""))}
    if path == "/design-intelligence/analyze" and method == "POST":
        if body.get("url"):
            return 200, store.analyze_url(
                body["url"], approved=bool(body.get("approved")),
                save_candidate=bool(body.get("save_candidate")),
                module=body.get("module", "general"))
        analysis = analyze_html(body.get("html", ""))
        out = {"ok": True, "status": "analyzed",
               "analysis": analysis}
        if body.get("save_candidate"):
            out["candidate"] = store.save_analysis_candidate(
                analysis, module=body.get("module", "general"))
        return 200, out
    if path == "/design-intelligence/compare" and method == "POST":
        return 200, store.compare(body.get("analyses") or [])
    if path == "/design-intelligence/strategy" and method == "POST":
        return 200, {"strategy": store.strategy(
            body.get("request", ""), module=body.get("module",
                                                      "general"),
            style=body.get("style", "modern-saas"),
            page_type=body.get("page_type", ""),
            current_html=body.get("current_html", ""),
            current_description=body.get("current_description", ""))}
    if path == "/design-intelligence/evaluate" and method == "POST":
        return 200, {"evaluation": store.evaluate(
            html=body.get("html", ""),
            analysis=body.get("analysis"),
            target=body.get("target", "page"),
            pattern_ids=body.get("pattern_ids"),
            outcome=body.get("outcome", ""))}
    if path == "/design-intelligence/evaluations" and method == "GET":
        return 200, {"evaluations": store.list_evaluations()}
    if path == "/design-intelligence/tokens" and method == "GET":
        tokens = default_tokens(q.get("style", "modern-saas"))
        return 200, {"tokens": tokens,
                     "validation": validate_tokens(tokens),
                     "screenshot": screenshot_status()}
    if path == "/design-intelligence/workflow" and method == "POST":
        return 200, {"workflow": store.create_workflow(
            body.get("request", ""),
            module=body.get("module", "general"),
            style=body.get("style", "modern-saas"),
            page_type=body.get("page_type", ""),
            current_html=body.get("current_html", ""),
            reference_urls=body.get("reference_urls"),
            approved_fetch=bool(body.get("approved_fetch")))}
    if path == "/design-intelligence/workflows" and method == "GET":
        return 200, {"workflows": store.list_workflows()}
    if path == "/design-intelligence/workflow/decide" \
            and method == "POST":
        return 200, {"workflow": store.decide_workflow(
            body.get("id", ""), body.get("decision", ""),
            evaluation_html=body.get("evaluation_html", ""),
            outcome=body.get("outcome", ""))}
    if path == "/design-intelligence/coding-brief" \
            and method == "POST":
        return 200, store.coding_brief(
            workflow_id=body.get("workflow_id", ""),
            request=body.get("request", ""),
            module=body.get("module", "general"),
            style=body.get("style", "modern-saas"))
    return 404, {"error": f"Unknown design-intelligence route: {path}"}
