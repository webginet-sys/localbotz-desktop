"""Marketing Studio — backend core (no HTTP here).

Original Webginet Team implementation for LocalBotz:

* **Business DNA** — scan a website (colors from its CSS, fonts,
  tone, tagline, images, products) into an editable brand profile
  with a completeness percentage, build one from scratch with
  guided choices (palettes, values, aesthetic, fonts), or seed it
  from uploaded documents/photos.
* **Campaigns** — a goal in plain words becomes a brief and 4–6
  on-brand assets (Instagram/Facebook/LinkedIn posts, ad creative,
  YouTube thumbnail, email banner) as editable designs with copy,
  hashtags and SEO keywords. Assets render to PNG (pure-Python
  encoder — the sidecar bundle is stdlib-only) and SVG, download,
  save to the Library, and schedule a posting reminder.
* **Photoshoot** — product photo variations through the user's own
  image-provider key (OpenAI / Gemini) when configured; otherwise
  honest local enhancement (ffmpeg/Pillow when available) labelled
  as enhancement, never passed off as AI generation.
* **Video** — photos to a vertical multi-scene promo with brand
  text (and the user's music file when provided), highlight reels
  from raw footage, and looping animations from a still, via
  ffmpeg; optionally also creates a Video Kit project.
* **Website + Brand Book** generators from the DNA (landing-page
  HTML export; brand book HTML, PDF when reportlab is available).
* **Templates** — fictional sample businesses for demos.

Injectables: ``http(url, data=None, headers=None)``,
``chat_fn(messages)``, ``runner(argv)`` for ffmpeg, ``now_fn``.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import html as html_mod
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import urllib.parse
import urllib.request
import uuid
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PALETTES = {
    "ocean": ["#0B3C5D", "#1D70A2", "#38A3A5", "#EAF6F6", "#F4A261"],
    "sunset": ["#3D348B", "#7678ED", "#F7B801", "#F18701", "#FFF3E2"],
    "forest": ["#1B4332", "#2D6A4F", "#74C69D", "#D8F3DC", "#F4A261"],
    "mono": ["#111111", "#3A3A3A", "#8A8A8A", "#F5F5F5", "#E63946"],
    "rose": ["#5C374C", "#FA6775", "#F8C3CD", "#FFF0F3", "#2B2D42"],
    "gold": ["#1A1A2E", "#C9A227", "#E5C558", "#F7F3E9", "#7A6C3F"],
    "fresh": ["#06D6A0", "#118AB2", "#073B4C", "#FFD166", "#F4FFF8"],
    "clay": ["#7F5539", "#B08968", "#DDB892", "#EDE0D4", "#606C38"],
}
FONT_CHOICES = ("Inter", "Poppins", "Montserrat", "Playfair Display",
                "Roboto", "Open Sans", "Lora", "Archivo",
                "Space Grotesk", "DM Sans")
AESTHETICS = ("minimal", "bold", "elegant", "playful", "corporate",
              "luxury", "rustic", "tech")
VALUES = ("trust", "quality", "speed", "care", "innovation",
          "value", "craft", "community", "sustainability", "fun")
ASSET_SPECS = {
    "instagram_post": {"label": "Instagram post", "w": 1080, "h": 1080},
    "facebook_post": {"label": "Facebook post", "w": 1200, "h": 630},
    "linkedin_post": {"label": "LinkedIn post", "w": 1200, "h": 627},
    "ad_creative": {"label": "Ad creative (portrait)",
                    "w": 1080, "h": 1350},
    "youtube_thumbnail": {"label": "YouTube thumbnail",
                          "w": 1280, "h": 720},
    "email_banner": {"label": "Email banner", "w": 1200, "h": 400},
    "story": {"label": "Story / Reel cover", "w": 1080, "h": 1920},
}
SAMPLE_BUSINESSES = [
    {"name": "Bloom & Bean Café", "industry": "Coffee shop",
     "tagline": "Slow mornings, bright coffee",
     "palette": "clay", "aesthetic": "rustic",
     "values": ["craft", "community"],
     "products": ["Single-origin espresso", "Fresh pastries",
                  "Beans to take home"],
     "audience": "Local coffee lovers and remote workers"},
    {"name": "PulseFit Studio", "industry": "Fitness studio",
     "tagline": "Stronger every week",
     "palette": "fresh", "aesthetic": "bold",
     "values": ["energy", "community", "quality"],
     "products": ["Small-group training", "1-to-1 coaching",
                  "Nutrition plans"],
     "audience": "Busy professionals aged 25-45"},
    {"name": "Northwind Legal", "industry": "Law firm",
     "tagline": "Clear advice, calm outcomes",
     "palette": "ocean", "aesthetic": "corporate",
     "values": ["trust", "quality"],
     "products": ["Business contracts", "Property law",
                  "Employment advice"],
     "audience": "Small business owners"},
    {"name": "GlowLab Skincare", "industry": "Beauty brand",
     "tagline": "Science you can feel",
     "palette": "rose", "aesthetic": "elegant",
     "values": ["care", "innovation", "sustainability"],
     "products": ["Vitamin C serum", "Gentle cleanser",
                  "SPF moisturiser"],
     "audience": "Skincare-conscious shoppers 20-40"},
]
_TONE_WORDS = {
    "luxury": ("luxury", "premium", "exclusive", "bespoke",
               "finest", "elegant"),
    "friendly": ("welcome", "friendly", "family", "love", "happy",
                 "together"),
    "innovative": ("innovative", "cutting-edge", "technology",
                   "future", "smart", "digital"),
    "trusted": ("trusted", "reliable", "since", "expert",
                "certified", "guarantee"),
    "playful": ("fun", "play", "joy", "wow", "amazing", "exciting"),
    "professional": ("solutions", "services", "business",
                     "enterprise", "consulting", "partners"),
}
_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")
_RGB_RE = re.compile(
    r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})")
_FONT_RE = re.compile(r"font-family\s*:\s*([^;}{]+)", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class MarketingError(ValueError):
    """Bad input or missing record (routes: 400 / 404 by message)."""


def _clean(value, limit=500) -> str:
    return _WS_RE.sub(" ", str(value or "")).strip()[:limit].strip()


def _new_id(prefix) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _now_iso(now_fn=None) -> str:
    value = now_fn() if now_fn else datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(
        timespec="seconds")


def _norm_hex(value) -> str:
    text = str(value or "").strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", text):
        text = "#" + "".join(c * 2 for c in text[1:])
    return text.upper() if re.fullmatch(r"#[0-9a-f]{6}", text) else ""


def _hex_rgb(value):
    text = _norm_hex(value) or "#111111"
    return tuple(int(text[i:i + 2], 16) for i in (1, 3, 5))


def _luminance(rgb):
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def extract_colors(css_and_html: str, limit=6) -> list:
    """Most-used meaningful colors from CSS/HTML (near-white/black
    and greys deprioritised, not dropped)."""
    counts = Counter()
    for match in _HEX_RE.findall(css_and_html or ""):
        color = _norm_hex(match)
        if color:
            counts[color] += 1
    for r, g, b in _RGB_RE.findall(css_and_html or ""):
        counts[_norm_hex("#%02x%02x%02x" % (
            int(r), int(g), int(b)))] += 1

    def score(item):
        color, count = item
        rgb = _hex_rgb(color)
        spread = max(rgb) - min(rgb)
        bonus = 3 if spread > 40 else 0
        if _luminance(rgb) > 245 or _luminance(rgb) < 12:
            bonus -= 2
        return count + bonus

    ranked = sorted(counts.items(), key=score, reverse=True)
    return [color for color, _ in ranked[:limit]]


def _png_colors(data: bytes, limit=6) -> list:
    """Dominant colors from a PNG using only the stdlib, so photo
    DNA works in the packaged sidecar where Pillow may be absent.
    Handles 8-bit grey/RGB/palette/RGBA, non-interlaced."""
    import struct
    import zlib
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return []
    pos, idat, palette = 8, b"", []
    width = height = depth = ctype = interlace = None
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            (width, height, depth, ctype, _c, _f,
             interlace) = struct.unpack(">IIBBBBB", chunk[:13])
        elif kind == b"PLTE":
            palette = [tuple(chunk[i:i + 3])
                       for i in range(0, len(chunk) - 2, 3)]
        elif kind == b"IDAT":
            idat += chunk
        elif kind == b"IEND":
            break
        pos += 12 + length
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if not width or depth != 8 or not channels or interlace:
        return []
    try:
        raw = zlib.decompress(idat)
    except Exception:
        return []
    stride = width * channels
    counts = Counter()
    prev = bytearray(stride)
    offset = 0
    step = max(1, (width * height) // 20000)
    seen = 0
    for _y in range(height):
        if offset + 1 + stride > len(raw):
            break
        ftype = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        for i in range(stride):
            left = line[i - channels] if i >= channels else 0
            up = prev[i]
            up_left = prev[i - channels] if i >= channels else 0
            if ftype == 1:
                line[i] = (line[i] + left) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + up) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + (left + up) // 2) & 0xFF
            elif ftype == 4:
                p = left + up - up_left
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - up_left)
                pred = left if pa <= pb and pa <= pc else (
                    up if pb <= pc else up_left)
                line[i] = (line[i] + pred) & 0xFF
        prev = line
        for x in range(width):
            seen += 1
            if seen % step:
                continue
            px = line[x * channels:(x + 1) * channels]
            if ctype == 3:
                rgb = palette[px[0]] if px[0] < len(palette) else None
            elif ctype in (2, 6):
                rgb = tuple(px[:3])
            else:
                rgb = (px[0], px[0], px[0])
            if rgb:
                counts["#%02X%02X%02X" % rgb] += 1
    return [c for c, _ in counts.most_common(limit)]


def extract_fonts(css_and_html: str) -> list:
    fonts = []
    for match in _FONT_RE.findall(css_and_html or ""):
        for part in match.split(","):
            name = part.strip().strip("'\"")
            if name and name.lower() not in (
                    "sans-serif", "serif", "monospace", "inherit",
                    "system-ui", "-apple-system") \
                    and name not in fonts:
                fonts.append(_clean(name, 60))
    for match in re.findall(
            r"family=([A-Za-z+]+)", css_and_html or ""):
        name = match.replace("+", " ")
        if name not in fonts:
            fonts.append(name)
    return fonts[:4]


def dna_completeness(dna: dict) -> int:
    fields = [
        bool(dna.get("name")), bool(dna.get("tagline")),
        bool(dna.get("industry")), bool(dna.get("audience")),
        len(dna.get("colors") or []) >= 3,
        bool(dna.get("fonts")), bool(dna.get("tone")),
        bool(dna.get("values")), bool(dna.get("aesthetic")),
        bool(dna.get("products")), bool(dna.get("logo_url")
                                        or dna.get("images")),
        bool(dna.get("website") or dna.get("description")),
    ]
    return round(100 * sum(fields) / len(fields))


def scan_website_html(html_text: str, css_text: str, url: str) -> dict:
    """Pure extraction from fetched HTML+CSS (fixture-testable)."""
    html_text = str(html_text or "")
    combined = html_text + "\n" + str(css_text or "")

    def meta(name):
        match = re.search(
            rf'<meta[^>]+(?:name|property)=["\']{re.escape(name)}'
            rf'["\'][^>]+content=["\']([^"\']*)["\']', html_text, re.I)
        if not match:
            match = re.search(
                rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+'
                rf'(?:name|property)=["\']{re.escape(name)}["\']',
                html_text, re.I)
        return html_mod.unescape(match.group(1)).strip() \
            if match else ""

    title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text,
                            re.I | re.S)
    title = _clean(html_mod.unescape(
        _TAG_RE.sub(" ", title_match.group(1))) if title_match else "",
        160)
    name = meta("og:site_name") or re.split(
        r"\s*[|\-–—:]\s*", title)[0].strip()
    tagline = meta("description") or meta("og:description")
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html_text, re.I | re.S)
    h1_text = _clean(html_mod.unescape(
        _TAG_RE.sub(" ", h1.group(1))) if h1 else "", 160)
    if h1_text and (not tagline or len(h1_text) < len(tagline)):
        tagline = tagline or h1_text
    images = []
    og_image = meta("og:image")
    if og_image:
        images.append(urllib.parse.urljoin(url, og_image))
    for src in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']',
                          html_text, re.I):
        joined = urllib.parse.urljoin(url, src)
        if joined not in images and not joined.startswith("data:"):
            images.append(joined)
    logo = ""
    for href in re.findall(
            r'<link[^>]+rel=["\'][^"\']*icon[^"\']*["\'][^>]+'
            r'href=["\']([^"\']+)["\']', html_text, re.I):
        logo = urllib.parse.urljoin(url, href)
        break
    headings = [_clean(html_mod.unescape(_TAG_RE.sub(" ", h)), 90)
                for h in re.findall(
                    r"<h[23][^>]*>(.*?)</h[23]>", html_text,
                    re.I | re.S)]
    products = []
    for heading in headings:
        if 3 <= len(heading) <= 60 and heading.lower() not in (
                "about us", "contact", "our services", "services",
                "welcome", "home", "testimonials", "faq"):
            if heading not in products:
                products.append(heading)
    text = _clean(html_mod.unescape(_TAG_RE.sub(" ", html_text)),
                  20000).lower()
    tone_scores = {
        tone: sum(text.count(word) for word in words)
        for tone, words in _TONE_WORDS.items()}
    tone = max(tone_scores, key=tone_scores.get) \
        if max(tone_scores.values() or [0]) > 0 else ""
    return {
        "name": _clean(name, 120), "tagline": _clean(tagline, 240),
        "website": url, "colors": extract_colors(combined),
        "fonts": extract_fonts(combined), "tone": tone,
        "images": images[:8], "logo_url": logo,
        "products": products[:8],
        "description": _clean(meta("description"), 400),
    }

# ------------------------------------------------------- PNG rendering
# Pure-Python PNG encoder + 5x7 bitmap font (stdlib-only bundle).
# Designs also export as SVG/HTML with real fonts; the PNG is the
# quick-download render.

_GLYPHS = {
    "A": "01110 10001 10001 11111 10001 10001 10001",
    "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110",
    "D": "11100 10010 10001 10001 10001 10010 11100",
    "E": "11111 10000 10000 11110 10000 10000 11111",
    "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111",
    "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110",
    "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001",
    "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001",
    "N": "10001 11001 10101 10011 10001 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110",
    "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101",
    "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110",
    "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110",
    "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 11011 10001",
    "X": "10001 01010 00100 00100 00100 01010 10001",
    "Y": "10001 01010 00100 00100 00100 00100 00100",
    "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110",
    "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00110 01000 10000 11111",
    "3": "11111 00010 00100 00010 00001 10001 01110",
    "4": "00010 00110 01010 10010 11111 00010 00010",
    "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110",
    "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 00010 01100",
    " ": "00000 00000 00000 00000 00000 00000 00000",
    ".": "00000 00000 00000 00000 00000 01100 01100",
    ",": "00000 00000 00000 00000 01100 00100 01000",
    "!": "00100 00100 00100 00100 00100 00000 00100",
    "?": "01110 10001 00001 00110 00100 00000 00100",
    "'": "00100 00100 01000 00000 00000 00000 00000",
    "-": "00000 00000 00000 01110 00000 00000 00000",
    "&": "01100 10010 10100 01000 10101 10010 01101",
    ":": "00000 01100 01100 00000 01100 01100 00000",
    "/": "00001 00010 00010 00100 01000 01000 10000",
    "%": "11001 11010 00010 00100 01000 01011 10011",
    "+": "00000 00100 00100 01110 00100 00100 00000",
    "(": "00010 00100 01000 01000 01000 00100 00010",
    ")": "01000 00100 00010 00010 00010 00100 01000",
}


def _png_bytes(width, height, rows) -> bytes:
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)
                              & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                         8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def _wrap(text, max_chars):
    lines, current = [], ""
    for word in str(text or "").upper().split():
        candidate = f"{current} {word}".strip()
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word[:max_chars]
    if current:
        lines.append(current)
    return lines


def render_design_png(design: dict) -> bytes:
    """Render an asset design dict to PNG bytes."""
    width = int(design.get("width") or 1080)
    height = int(design.get("height") or 1080)
    bg = _hex_rgb(design.get("bg") or "#111111")
    accent = _hex_rgb(design.get("accent") or "#F4A261")
    fg = _hex_rgb(design.get("fg") or "#FFFFFF")
    # Vertical gradient bg -> darker, accent band + circle motif.
    rows = []
    cx, cy, radius = int(width * 0.82), int(height * 0.2), \
        int(min(width, height) * 0.28)
    for y in range(height):
        shade = 1.0 - 0.35 * (y / max(1, height - 1))
        base = tuple(int(c * shade) for c in bg)
        row = bytearray()
        band = y > height - max(10, height // 28)
        for x in range(width):
            if band:
                row.extend(accent)
            elif (x - cx) ** 2 + (y - cy) ** 2 < radius ** 2:
                row.extend(tuple(
                    int(base[i] + (accent[i] - base[i]) * 0.55)
                    for i in range(3)))
            else:
                row.extend(base)
        rows.append(row)

    def draw_text(text, x0, y0, scale, color):
        cursor_x, cursor_y = x0, y0
        for char in str(text or "").upper():
            glyph = _GLYPHS.get(char, _GLYPHS[" "]).split()
            for gy, line in enumerate(glyph):
                for gx, bit in enumerate(line):
                    if bit != "1":
                        continue
                    for dy in range(scale):
                        yy = cursor_y + gy * scale + dy
                        if not 0 <= yy < height:
                            continue
                        row = rows[yy]
                        for dx in range(scale):
                            xx = cursor_x + gx * scale + dx
                            if 0 <= xx < width:
                                row[xx * 3:xx * 3 + 3] = bytes(color)
            cursor_x += 6 * scale
        return cursor_y + 8 * scale

    margin = max(40, width // 14)
    scale = max(4, min(width, height) // 90)
    max_chars = max(8, (width - 2 * margin) // (6 * scale))
    y = int(height * 0.3)
    for line in _wrap(design.get("headline"), max_chars)[:5]:
        y = draw_text(line, margin, y, scale, fg) + scale * 2
    sub_scale = max(2, scale // 2)
    sub_chars = max(12, (width - 2 * margin) // (6 * sub_scale))
    y += scale * 2
    for line in _wrap(design.get("sub"), sub_chars)[:4]:
        y = draw_text(line, margin, y, sub_scale, fg) + sub_scale
    cta = _clean(design.get("cta"), 60)
    if cta:
        y += scale * 3
        draw_text(cta, margin, y, sub_scale, accent)
    brand = _clean(design.get("brand"), 60)
    if brand:
        draw_text(brand, margin, margin, sub_scale, accent)
    return _png_bytes(width, height, rows)


def render_design_svg(design: dict) -> str:
    width = int(design.get("width") or 1080)
    height = int(design.get("height") or 1080)
    bg = _norm_hex(design.get("bg")) or "#111111"
    accent = _norm_hex(design.get("accent")) or "#F4A261"
    fg = _norm_hex(design.get("fg")) or "#FFFFFF"
    font = _clean(design.get("font"), 60) or "Inter"
    margin = max(40, width // 14)
    head_size = max(40, min(width, height) // 11)
    sub_size = max(22, head_size // 2)
    lines = _wrap(design.get("headline"),
                  max(8, (width - 2 * margin) // (head_size // 2)))
    tspans = "".join(
        f'<tspan x="{margin}" dy="{0 if i == 0 else head_size * 1.15}">'
        f'{html_mod.escape(line.title())}</tspan>'
        for i, line in enumerate(lines[:5]))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="{bg}"/><stop offset="1" stop-color="{bg}" stop-opacity="0.65"/>
</linearGradient></defs>
<rect width="{width}" height="{height}" fill="url(#g)"/>
<circle cx="{int(width * 0.82)}" cy="{int(height * 0.2)}" r="{int(min(width, height) * 0.28)}" fill="{accent}" opacity="0.55"/>
<rect y="{height - max(10, height // 28)}" width="{width}" height="{max(10, height // 28)}" fill="{accent}"/>
<text x="{margin}" y="{margin + sub_size}" font-family="{html_mod.escape(font)},sans-serif" font-size="{sub_size}" font-weight="700" fill="{accent}">{html_mod.escape(_clean(design.get('brand'), 60))}</text>
<text x="{margin}" y="{int(height * 0.32)}" font-family="{html_mod.escape(font)},sans-serif" font-size="{head_size}" font-weight="800" fill="{fg}">{tspans}</text>
<text x="{margin}" y="{int(height * 0.32) + head_size * (len(lines[:5]) + 1)}" font-family="{html_mod.escape(font)},sans-serif" font-size="{sub_size}" fill="{fg}">{html_mod.escape(_clean(design.get('sub'), 160))}</text>
<text x="{margin}" y="{height - margin}" font-family="{html_mod.escape(font)},sans-serif" font-size="{sub_size}" font-weight="700" fill="{accent}">{html_mod.escape(_clean(design.get('cta'), 60))}</text>
</svg>"""


# ------------------------------------------------------------- the store

class MarketingStore:
    def __init__(self, data_dir, sidecar=None, http=None,
                 chat_fn=None, runner=None, ffmpeg=None,
                 now_fn=None):
        self.dir = Path(data_dir) / "marketing"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.files_dir = self.dir / "files"
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._http = http
        self._chat_fn = chat_fn
        self._runner = runner or subprocess.run
        self._ffmpeg_arg = ffmpeg
        self._now_fn = now_fn
        self._lock = threading.RLock()

    @property
    def ffmpeg(self):
        if self._ffmpeg_arg is False:
            return None
        if isinstance(self._ffmpeg_arg, str):
            return self._ffmpeg_arg
        return shutil.which("ffmpeg")

    def _load(self, name, default):
        path = self.dir / f"{name}.json"
        if not path.exists():
            return copy.deepcopy(default)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return copy.deepcopy(default)

    def _save(self, name, value):
        path = self.dir / f"{name}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _rows(self, name):
        rows = self._load(name, [])
        return rows if isinstance(rows, list) else []

    @staticmethod
    def _find(rows, row_id, label):
        for row in rows:
            if row.get("id") == row_id:
                return row
        raise MarketingError(f"{label} not found: {row_id}")

    def _secret(self, name):
        getter = getattr(self.sidecar, "get_secret", None) \
            if self.sidecar is not None else None
        if getter is None:
            return None
        try:
            return getter(name) or None
        except Exception:
            return None

    def _http_get(self, url, data=None, headers=None, timeout=20):
        hdrs = {"User-Agent": "LocalBotz-Marketing/1.0 "
                              "(+https://localbotz.io)"}
        hdrs.update(headers or {})
        if self._http is not None:
            result = self._http(url, data=data, headers=hdrs)
            if isinstance(result, dict):
                body = result.get("body", result.get("text", ""))
                if isinstance(body, (dict, list)):
                    body = json.dumps(body)
                return int(result.get("status", 200)), str(body or "")
            if isinstance(result, tuple):
                return int(result[0]), str(result[1] or "")
            return 200, str(result or "")
        request = urllib.request.Request(
            url, data=data.encode() if isinstance(data, str) else data,
            headers=hdrs)
        try:
            with urllib.request.urlopen(request,
                                        timeout=timeout) as resp:
                return resp.status, resp.read(2_000_000).decode(
                    "utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(200_000).decode(
                "utf-8", "replace")

    def _chat(self, messages):
        if self._chat_fn is not None:
            result = self._chat_fn(messages)
            return str(result.get("text") if isinstance(result, dict)
                       else result or "").strip()
        if self.sidecar is not None:
            try:
                import hub_client
            except ImportError:  # pragma: no cover
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(self.sidecar, "hub-cheap",
                                          messages)
            return str(result.get("text") or "").strip()
        raise MarketingError("No model is connected yet.")

    # -- Business DNA ---------------------------------------------------
    def _dna_row(self, data, source):
        colors = [_norm_hex(c) for c in data.get("colors") or []]
        colors = [c for c in colors if c][:6]
        if not colors and data.get("palette") in PALETTES:
            colors = list(PALETTES[data["palette"]])
        dna = {
            "id": data.get("id") or _new_id("dna"),
            "name": _clean(data.get("name"), 120),
            "tagline": _clean(data.get("tagline"), 240),
            "industry": _clean(data.get("industry"), 120),
            "audience": _clean(data.get("audience"), 300),
            "description": _clean(data.get("description"), 600),
            "website": _clean(data.get("website"), 300),
            "colors": colors,
            "palette": _clean(data.get("palette"), 40),
            "fonts": [_clean(f, 60) for f in data.get("fonts") or []
                      if _clean(f, 60)][:4],
            "tone": _clean(data.get("tone"), 60),
            "values": [_clean(v, 40) for v in data.get("values")
                       or [] if _clean(v, 40)][:8],
            "aesthetic": _clean(data.get("aesthetic"), 40),
            "products": [_clean(p, 120) for p in
                         data.get("products") or []
                         if _clean(p, 120)][:10],
            "images": [_clean(i, 400) for i in data.get("images")
                       or [] if _clean(i, 400)][:8],
            "logo_url": _clean(data.get("logo_url"), 400),
            "source": source,
            "created_at": data.get("created_at")
            or _now_iso(self._now_fn),
            "updated_at": _now_iso(self._now_fn),
        }
        dna["completeness"] = dna_completeness(dna)
        return dna

    def list_dna(self) -> list:
        return copy.deepcopy(self._rows("dna"))

    def get_dna(self, dna_id) -> dict:
        return copy.deepcopy(self._find(self._rows("dna"), dna_id,
                                        "Business DNA"))

    def save_dna(self, data, source="manual") -> dict:
        data = data or {}
        with self._lock:
            rows = self._rows("dna")
            existing = next((r for r in rows
                             if r["id"] == data.get("id")), None)
            merged = {**(existing or {}), **data}
            dna = self._dna_row(merged, source if not existing
                                else existing.get("source", source))
            if not dna["name"]:
                raise MarketingError("Give the business a name.")
            if existing:
                rows[rows.index(existing)] = dna
            else:
                rows.append(dna)
            self._save("dna", rows)
            return copy.deepcopy(dna)

    def delete_dna(self, dna_id) -> dict:
        with self._lock:
            rows = self._rows("dna")
            self._find(rows, dna_id, "Business DNA")
            self._save("dna", [r for r in rows if r["id"] != dna_id])
        return {"ok": True}

    def scan_website(self, url) -> dict:
        url = _clean(url, 300)
        if not url:
            raise MarketingError("Enter the website address.")
        if "://" not in url:
            url = "https://" + url
        status, html_text = self._http_get(url)
        if status != 200 or not html_text:
            raise MarketingError(
                f"Could not read {url} (HTTP {status}). Check the "
                "address, or build the DNA from scratch.")
        css_text = ""
        for href in re.findall(
                r'<link[^>]+rel=["\']stylesheet["\'][^>]+'
                r'href=["\']([^"\']+)["\']', html_text, re.I)[:4]:
            css_url = urllib.parse.urljoin(url, href)
            if urllib.parse.urlparse(css_url).netloc != \
                    urllib.parse.urlparse(url).netloc:
                continue
            try:
                css_status, css = self._http_get(css_url, timeout=10)
                if css_status == 200:
                    css_text += "\n" + css[:400_000]
            except Exception:
                continue
        for style in re.findall(r"<style[^>]*>(.*?)</style>",
                                html_text, re.I | re.S):
            css_text += "\n" + style
        extracted = scan_website_html(html_text, css_text, url)
        if not extracted["colors"]:
            extracted["colors"] = list(PALETTES["ocean"])
            extracted["palette"] = "ocean"
        dna = self.save_dna(extracted, source="website-scan")
        return {"dna": dna,
                "note": ("Scanned the public homepage and its CSS. "
                         "Edit anything that is not right.")}

    def build_from_scratch(self, data) -> dict:
        data = dict(data or {})
        if data.get("palette") not in PALETTES:
            data["palette"] = "ocean"
        if data.get("aesthetic") not in AESTHETICS:
            data["aesthetic"] = "minimal"
        if not data.get("fonts"):
            data["fonts"] = ["Inter"]
        return {"dna": self.save_dna(data, source="guided"),
                "choices": {"palettes": PALETTES,
                            "fonts": list(FONT_CHOICES),
                            "aesthetics": list(AESTHETICS),
                            "values": list(VALUES)}}

    def dna_from_uploads(self, data) -> dict:
        """Seed DNA from uploaded doc text and/or photo colors."""
        data = dict(data or {})
        text = str(data.pop("document_text", "") or "")[:20000]
        if text:
            plain = _clean(_TAG_RE.sub(" ", text), 20000)
            if not data.get("description"):
                data["description"] = plain[:600]
            if not data.get("tagline"):
                first = re.split(r"[.!?\n]", plain)[0]
                data["tagline"] = _clean(first, 160)
            low = plain.lower()
            scores = {tone: sum(low.count(w) for w in words)
                      for tone, words in _TONE_WORDS.items()}
            if max(scores.values() or [0]) > 0 and not data.get(
                    "tone"):
                data["tone"] = max(scores, key=scores.get)
        photo = data.pop("photo_base64", "")
        if photo:
            colors = self._photo_colors(photo)
            if colors and not data.get("colors"):
                data["colors"] = colors
        return {"dna": self.save_dna(data, source="upload")}

    def _photo_colors(self, photo_base64) -> list:
        raw = str(photo_base64 or "")
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        try:
            data = base64.b64decode(raw, validate=True)
        except Exception:
            raise MarketingError("That photo upload was not valid.")
        try:
            from PIL import Image
            import io
            image = Image.open(io.BytesIO(data)).convert("RGB")
            image.thumbnail((120, 120))
            quantized = image.quantize(colors=6)
            palette = quantized.getpalette() or []
            counts = Counter(quantized.getdata())
            colors = []
            for index, _count in counts.most_common(6):
                rgb = palette[index * 3:index * 3 + 3]
                if len(rgb) == 3:
                    colors.append("#%02X%02X%02X" % tuple(rgb))
            return colors
        except ImportError:
            return _png_colors(data) or extract_colors(
                data.decode("latin-1", "ignore")[:200000])
        except Exception:
            return []

    def sample_templates(self) -> list:
        return copy.deepcopy(SAMPLE_BUSINESSES)

    def use_template(self, index) -> dict:
        try:
            sample = SAMPLE_BUSINESSES[int(index)]
        except (TypeError, ValueError, IndexError):
            raise MarketingError("Unknown sample business.")
        return {"dna": self.save_dna(dict(sample),
                                     source="template")}

    # -- campaigns --------------------------------------------------------
    def list_campaigns(self) -> list:
        return copy.deepcopy(self._rows("campaigns"))

    def get_campaign(self, campaign_id) -> dict:
        return copy.deepcopy(self._find(
            self._rows("campaigns"), campaign_id, "Campaign"))

    def _campaign_copy(self, dna, goal, kinds):
        """Model copy when reachable, honest template otherwise."""
        fallback = []
        product = (dna.get("products") or ["our latest offer"])[0]
        for kind in kinds:
            fallback.append({
                "kind": kind,
                "headline": _clean(goal, 80) or dna.get("tagline")
                or dna["name"],
                "sub": dna.get("tagline") or product,
                "cta": "Learn more",
                "copy": (f"{goal} — {product} from {dna['name']}. "
                         f"{dna.get('tagline','')}").strip(),
                "hashtags": ["#" + re.sub(
                    r"[^A-Za-z0-9]", "", dna["name"]),
                    "#" + re.sub(r"[^A-Za-z0-9]", "",
                                 dna.get("industry") or "local")],
                "seo_keywords": [dna.get("industry") or "",
                                 product, dna.get("audience") or ""],
            })
        try:
            text = self._chat([
                {"role": "system", "content":
                 "You are a brand copywriter. Reply with strict "
                 "JSON only: {\"brief\":\"...\",\"assets\":[{"
                 "\"kind\":\"...\",\"headline\":\"...\",\"sub\":"
                 "\"...\",\"cta\":\"...\",\"copy\":\"...\","
                 "\"hashtags\":[\"#...\"],\"seo_keywords\":[\"...\"]}"
                 "]}. Honest copy, no false claims."},
                {"role": "user", "content":
                 f"Business DNA: {json.dumps({k: dna.get(k) for k in ('name','tagline','industry','audience','tone','values','aesthetic','products')})}\n"
                 f"Goal: {goal}\nAsset kinds: {', '.join(kinds)}"}])
            match = re.search(r"\{.*\}", text, re.S)
            if not match:
                return "", fallback, False
            data = json.loads(match.group(0))
            by_kind = {a.get("kind"): a
                       for a in data.get("assets") or []
                       if isinstance(a, dict)}
            assets = []
            for item in fallback:
                model = by_kind.get(item["kind"]) or {}
                assets.append({
                    **item,
                    "headline": _clean(model.get("headline"), 90)
                    or item["headline"],
                    "sub": _clean(model.get("sub"), 160)
                    or item["sub"],
                    "cta": _clean(model.get("cta"), 40)
                    or item["cta"],
                    "copy": _clean(model.get("copy"), 600)
                    or item["copy"],
                    "hashtags": [_clean(h, 40) for h in
                                 model.get("hashtags") or []
                                 if _clean(h, 40)][:8]
                    or item["hashtags"],
                    "seo_keywords": [_clean(k, 60) for k in
                                     model.get("seo_keywords")
                                     or [] if _clean(k, 60)][:8]
                    or item["seo_keywords"],
                })
            return _clean(data.get("brief"), 600), assets, True
        except Exception:
            return "", fallback, False

    def create_campaign(self, data) -> dict:
        data = data or {}
        dna = self.get_dna(_clean(data.get("dna_id"), 60))
        goal = _clean(data.get("goal"), 300)
        if not goal:
            raise MarketingError(
                "Describe the campaign goal in plain words.")
        kinds = [k for k in (data.get("kinds") or list(ASSET_SPECS))
                 if k in ASSET_SPECS][:6]
        if len(kinds) < 4:
            for kind in ASSET_SPECS:
                if kind not in kinds:
                    kinds.append(kind)
                if len(kinds) >= 6:
                    break
        brief, copy_assets, ai_used = self._campaign_copy(
            dna, goal, kinds)
        colors = dna.get("colors") or PALETTES["ocean"]
        assets = []
        for index, item in enumerate(copy_assets):
            spec = ASSET_SPECS[item["kind"]]
            bg = colors[index % len(colors)]
            fg = "#FFFFFF" if _luminance(_hex_rgb(bg)) < 150 \
                else "#111111"
            accent = colors[(index + 2) % len(colors)]
            if accent == bg:
                accent = colors[(index + 1) % len(colors)]
            assets.append({
                "id": _new_id("asset"), **item,
                "label": spec["label"],
                "width": spec["w"], "height": spec["h"],
                "aspect": f"{spec['w']}:{spec['h']}",
                "design": {
                    "width": spec["w"], "height": spec["h"],
                    "headline": item["headline"],
                    "sub": item["sub"], "cta": item["cta"],
                    "brand": dna["name"], "bg": bg, "fg": fg,
                    "accent": accent,
                    "font": (dna.get("fonts") or ["Inter"])[0],
                },
            })
        campaign = {
            "id": _new_id("camp"), "dna_id": dna["id"],
            "goal": goal,
            "brief": brief or (
                f"Campaign for {dna['name']}: {goal}. Audience: "
                f"{dna.get('audience') or 'local customers'}. "
                f"Tone: {dna.get('tone') or 'friendly'}."),
            "assets": assets, "ai_used": ai_used,
            "status": "draft",
            "created_at": _now_iso(self._now_fn),
            "updated_at": _now_iso(self._now_fn),
        }
        with self._lock:
            rows = self._rows("campaigns")
            rows.append(campaign)
            self._save("campaigns", rows)
        return copy.deepcopy(campaign)

    def update_asset(self, campaign_id, asset_id, data) -> dict:
        with self._lock:
            rows = self._rows("campaigns")
            campaign = self._find(rows, campaign_id, "Campaign")
            asset = self._find(campaign["assets"], asset_id, "Asset")
            for key in ("headline", "sub", "cta", "copy"):
                if key in (data or {}):
                    asset[key] = _clean(data[key], 600)
                    if key in asset["design"]:
                        asset["design"][key] = asset[key]
            design = (data or {}).get("design") or {}
            for key in ("bg", "fg", "accent", "font"):
                if key in design:
                    value = _norm_hex(design[key]) \
                        if key != "font" else _clean(design[key], 60)
                    if value:
                        asset["design"][key] = value
            campaign["updated_at"] = _now_iso(self._now_fn)
            self._save("campaigns", rows)
            return copy.deepcopy(asset)

    def asset_png(self, campaign_id, asset_id) -> dict:
        campaign = self.get_campaign(campaign_id)
        asset = self._find(campaign["assets"], asset_id, "Asset")
        png = render_design_png(asset["design"])
        return {"filename": f"{asset['kind']}.png",
                "png_base64": base64.b64encode(png).decode(),
                "width": asset["width"], "height": asset["height"]}

    def asset_svg(self, campaign_id, asset_id) -> dict:
        campaign = self.get_campaign(campaign_id)
        asset = self._find(campaign["assets"], asset_id, "Asset")
        return {"filename": f"{asset['kind']}.svg",
                "svg": render_design_svg(asset["design"])}

    def save_asset_to_library(self, campaign_id, asset_id) -> dict:
        library = getattr(self.sidecar, "file_library", None) \
            if self.sidecar is not None else None
        if not callable(library):
            raise MarketingError("File Library is not available.")
        rendered = self.asset_png(campaign_id, asset_id)
        campaign = self.get_campaign(campaign_id)
        asset = self._find(campaign["assets"], asset_id, "Asset")
        item = library().add_item({
            "kind": "image", "filename": rendered["filename"],
            "content_base64": rendered["png_base64"],
            "title": f"{asset['label']} — {asset['headline']}",
            "description": asset.get("copy", "")})
        return {"item": item.get("item", item)}

    def schedule_campaign(self, campaign_id, when) -> dict:
        campaign = self.get_campaign(campaign_id)
        reminders = getattr(self.sidecar, "reminders_store", None) \
            if self.sidecar is not None else None
        if not callable(reminders):
            raise MarketingError("Reminders are not available.")
        reminder = reminders().create({
            "title": f"Post campaign: {campaign['goal']}",
            "remind_at": _clean(when, 40),
            "note": campaign.get("brief", "")})
        with self._lock:
            rows = self._rows("campaigns")
            row = self._find(rows, campaign_id, "Campaign")
            row["status"] = "scheduled"
            row["scheduled_for"] = _clean(when, 40)
            self._save("campaigns", rows)
        return {"reminder": reminder,
                "campaign": self.get_campaign(campaign_id)}

    # -- photoshoot ---------------------------------------------------------
    def _save_upload(self, photo_base64, stem) -> Path:
        raw = str(photo_base64 or "")
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        try:
            data = base64.b64decode(raw, validate=True)
        except Exception:
            raise MarketingError("That photo upload was not valid.")
        if len(data) > 20_000_000:
            raise MarketingError("Photo is over 20 MB.")
        ext = ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
        path = self.files_dir / f"{stem}_{uuid.uuid4().hex[:8]}{ext}"
        path.write_bytes(data)
        return path

    @staticmethod
    def _data_url(path: Path) -> str:
        mime = "image/png" if path.suffix == ".png" else "image/jpeg"
        return (f"data:{mime};base64,"
                + base64.b64encode(path.read_bytes()).decode())

    def photoshoot(self, data) -> dict:
        data = data or {}
        dna = self.get_dna(_clean(data.get("dna_id"), 60)) \
            if data.get("dna_id") else {}
        style = _clean(data.get("style"), 120) \
            or "clean studio background, soft light"
        source = self._save_upload(data.get("photo_base64"),
                                   "product")
        provider = _clean(data.get("provider"), 20).lower()
        variations, method = [], ""
        key = None
        if provider == "openai":
            key = self._secret("openai-image-api-key")
        elif provider == "gemini":
            key = self._secret("gemini-image-api-key")
        if provider in ("openai", "gemini") and key:
            variations = self._ai_photoshoot(
                provider, key, dna, style, source)
            method = f"ai:{provider}"
        if not variations:
            variations = self._local_photoshoot(dna, style, source)
            method = "local-enhancement"
        return {
            "method": method,
            "honest_label": (
                "Generated with your image provider key."
                if method.startswith("ai:") else
                "Local background/template enhancement — not AI "
                "generation. Add an OpenAI/Gemini image key in "
                "Set up for AI variations."),
            "before": self._data_url(source),
            "variations": [self._data_url(p) for p in variations],
            "style": style,
        }

    def _ai_photoshoot(self, provider, key, dna, style, source):
        prompt = (f"Product photo variation for "
                  f"{dna.get('name') or 'the product'}: {style}. "
                  f"Brand colors {', '.join(dna.get('colors') or [])}. "
                  "Keep the product recognisable, no text.")
        outputs = []
        for index in range(2):
            if provider == "openai":
                status, text = self._http_get(
                    "https://api.openai.com/v1/images/generations",
                    data=json.dumps({
                        "model": "gpt-image-1", "prompt": prompt,
                        "size": "1024x1024"}),
                    headers={"Authorization": f"Bearer {key}",
                             "Content-Type": "application/json"},
                    timeout=120)
                payload = json.loads(text) if status == 200 else {}
                encoded = ((payload.get("data") or [{}])[0]
                           .get("b64_json") or "")
            else:
                status, text = self._http_get(
                    "https://generativelanguage.googleapis.com/"
                    "v1beta/models/gemini-2.5-flash-image:"
                    "generateContent",
                    data=json.dumps({"contents": [{"parts": [
                        {"text": prompt}]}]}),
                    headers={"x-goog-api-key": key,
                             "Content-Type": "application/json"},
                    timeout=120)
                payload = json.loads(text) if status == 200 else {}
                encoded = ""
                for candidate in payload.get("candidates") or []:
                    for part in (candidate.get("content") or {}
                                 ).get("parts") or []:
                        encoded = (part.get("inlineData") or {}
                                   ).get("data") or encoded
            if status != 200 or not encoded:
                raise MarketingError(
                    f"{provider} image generation failed "
                    f"(HTTP {status}). Check the key and try again.")
            path = self.files_dir / f"shoot_{index}_{uuid.uuid4().hex[:8]}.png"
            path.write_bytes(base64.b64decode(encoded))
            outputs.append(path)
        return outputs

    def _local_photoshoot(self, dna, style, source):
        colors = dna.get("colors") or PALETTES["ocean"]
        outputs = []
        # Pillow path: studio backdrop + product card + brand band.
        try:
            from PIL import Image, ImageEnhance, ImageFilter
            product = Image.open(source).convert("RGB")
            for index, bg_hex in enumerate(colors[:3]):
                canvas = Image.new("RGB", (1080, 1080),
                                   _hex_rgb(bg_hex))
                shot = product.copy()
                shot.thumbnail((860, 760))
                shot = ImageEnhance.Color(shot).enhance(1.12)
                shot = ImageEnhance.Sharpness(shot).enhance(1.3)
                shadow = Image.new("RGB", shot.size, (0, 0, 0))
                shadow = shadow.filter(ImageFilter.GaussianBlur(18))
                x = (1080 - shot.width) // 2
                canvas.paste(shadow, (x + 14, 150 + 18))
                canvas.paste(shot, (x, 150))
                band = Image.new("RGB", (1080, 90),
                                 _hex_rgb(colors[(index + 2)
                                                 % len(colors)]))
                canvas.paste(band, (0, 990))
                path = self.files_dir / \
                    f"studio_{index}_{uuid.uuid4().hex[:8]}.png"
                canvas.save(path)
                outputs.append(path)
            return outputs
        except ImportError:
            pass
        # ffmpeg fallback: pad onto brand color, gentle grade.
        ffmpeg = self.ffmpeg
        if not ffmpeg:
            raise MarketingError(
                "Local enhancement needs Pillow or ffmpeg, and no "
                "image provider key is configured.")
        for index, bg_hex in enumerate(colors[:3]):
            path = self.files_dir / \
                f"studio_{index}_{uuid.uuid4().hex[:8]}.png"
            color = "0x" + bg_hex.lstrip("#")
            result = self._runner([
                ffmpeg, "-y", "-i", str(source), "-vf",
                f"scale=860:760:force_original_aspect_ratio=decrease,"
                f"eq=saturation=1.12:contrast=1.05,"
                f"pad=1080:1080:(ow-iw)/2:150:color={color}",
                "-frames:v", "1", str(path)],
                capture_output=True, text=True, timeout=60)
            if result.returncode != 0 or not path.exists():
                raise MarketingError(
                    "Local photo enhancement failed.")
            outputs.append(path)
        return outputs

    # -- video ----------------------------------------------------------------
    def _run_ffmpeg(self, argv, label):
        ffmpeg = self.ffmpeg
        if not ffmpeg:
            raise MarketingError(
                "ffmpeg is required for video and was not found "
                "on this machine.")
        result = self._runner([ffmpeg, "-y"] + argv,
                              capture_output=True, text=True,
                              timeout=300)
        if result.returncode != 0:
            raise MarketingError(
                f"{label} failed: "
                f"{_clean(getattr(result, 'stderr', ''), 300)}")
        return result

    @staticmethod
    def _drawtext(text, size=54, y="h-220", color="white"):
        safe = str(text or "").replace("\\", "").replace(
            ":", "\\:").replace("'", "\\'")[:80]
        return (f"drawtext=text='{safe}':fontsize={size}:"
                f"fontcolor={color}:x=(w-text_w)/2:y={y}:"
                "shadowcolor=black:shadowx=2:shadowy=2")

    def photos_to_video(self, data) -> dict:
        """Photos -> vertical multi-scene promo (1080x1920)."""
        data = data or {}
        dna = self.get_dna(_clean(data.get("dna_id"), 60)) \
            if data.get("dna_id") else {}
        photos = [self._save_upload(p, "scene")
                  for p in (data.get("photos_base64") or [])[:8]]
        if not photos:
            raise MarketingError("Add at least one photo.")
        scenes = [_clean(s, 90) for s in data.get("scenes") or []]
        seconds = max(2, min(int(data.get("seconds_per_scene")
                                   or 3), 10))
        brand = _clean(data.get("brand_text")
                       or dna.get("name"), 60)
        inputs, filters = [], []
        for index, photo in enumerate(photos):
            inputs += ["-i", str(photo)]  # zoompan expands 1 frame
            caption = scenes[index] if index < len(scenes) else ""
            # Zoompan at half size, then upscale: full-res
            # zoompan is very slow on modest CPUs.
            chain = (f"[{index}:v]scale=540:960:"
                     "force_original_aspect_ratio=increase,"
                     "crop=540:960,zoompan=z='min(zoom+0.0015,"
                     f"1.12)':d={seconds * 30}:s=540x960:fps=30,"
                     "scale=1080:1920")
            if caption:
                chain += "," + self._drawtext(caption)
            if brand:
                chain += "," + self._drawtext(
                    brand, size=44, y="90")
            filters.append(chain + f"[v{index}]")
        concat = "".join(f"[v{i}]" for i in range(len(photos))) \
            + f"concat=n={len(photos)}:v=1:a=0[out]"
        output = self.files_dir / f"promo_{uuid.uuid4().hex[:8]}.mp4"
        argv = inputs + ["-filter_complex",
                         ";".join(filters + [concat]),
                         "-map", "[out]"]
        music_note = "No music (add your own music file)."
        music = data.get("music_base64")
        if music:
            music_path = self.files_dir / \
                f"music_{uuid.uuid4().hex[:8]}.mp3"
            raw = str(music)
            if raw.startswith("data:") and "," in raw:
                raw = raw.split(",", 1)[1]
            music_path.write_bytes(base64.b64decode(raw))
            argv += ["-i", str(music_path), "-map",
                     f"{len(photos)}:a", "-shortest",
                     "-c:a", "aac"]
            music_note = "Your music file was added."
        argv += ["-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-r", "30", str(output)]
        self._run_ffmpeg(argv, "Promo video")
        result = {"path": str(output), "filename": output.name,
                  "width": 1080, "height": 1920,
                  "scenes": len(photos), "music": music_note,
                  "video_base64": base64.b64encode(
                      output.read_bytes()).decode()
                  if output.stat().st_size < 25_000_000 else ""}
        if data.get("create_videokit_project"):
            result["videokit"] = self._videokit_project(
                dna, scenes, photos)
        return result

    def _videokit_project(self, dna, scenes, photos):
        videokit = getattr(self.sidecar, "videokit", None) \
            if self.sidecar is not None else None
        if not callable(videokit):
            return {"note": "Video Kit is not available."}
        script = "\n\n".join(scenes) or (
            dna.get("tagline") or dna.get("name")
            or "Our latest offer")
        project = videokit().create_project(
            f"{dna.get('name') or 'Marketing'} promo", script,
            media=[str(p) for p in photos],
            width=1080, height=1920)
        return {"project_id": project.get("id"),
                "note": "Video Kit project created."}

    def highlight_reel(self, data) -> dict:
        """Raw footage -> highlight reel from chosen segments."""
        data = data or {}
        source = self._save_upload(data.get("video_base64"),
                                   "footage")
        # _save_upload names by magic; rename to mp4 for ffmpeg.
        if source.suffix != ".mp4":
            renamed = source.with_suffix(".mp4")
            source.rename(renamed)
            source = renamed
        segments = []
        for seg in (data.get("segments") or [])[:12]:
            try:
                start = max(0.0, float(seg.get("start") or 0))
                end = float(seg.get("end") or start + 5)
            except (TypeError, ValueError, AttributeError):
                continue
            if end > start:
                segments.append((start, min(end, start + 60)))
        if not segments:
            segments = [(0.0, 10.0)]
        filters, labels = [], []
        for index, (start, end) in enumerate(segments):
            filters.append(
                f"[0:v]trim=start={start}:end={end},"
                f"setpts=PTS-STARTPTS,scale=1080:1920:"
                f"force_original_aspect_ratio=increase,"
                f"crop=1080:1920[v{index}]")
            labels.append(f"[v{index}]")
        filters.append("".join(labels)
                       + f"concat=n={len(segments)}:v=1:a=0[out]")
        output = self.files_dir / f"reel_{uuid.uuid4().hex[:8]}.mp4"
        self._run_ffmpeg(
            ["-i", str(source), "-filter_complex",
             ";".join(filters), "-map", "[out]", "-an",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(output)],
            "Highlight reel")
        return {"path": str(output), "filename": output.name,
                "segments": segments,
                "video_base64": base64.b64encode(
                    output.read_bytes()).decode()
                if output.stat().st_size < 25_000_000 else ""}

    def looping_animation(self, data) -> dict:
        data = data or {}
        source = self._save_upload(data.get("photo_base64"),
                                   "still")
        seconds = max(2, min(int(data.get("seconds") or 4), 15))
        output = self.files_dir / f"loop_{uuid.uuid4().hex[:8]}.mp4"
        self._run_ffmpeg(
            ["-i", str(source), "-vf",
             "scale=540:540:force_original_aspect_ratio=increase,"
             "crop=540:540,"
             f"zoompan=z='1+0.08*sin(2*PI*on/{seconds * 30})':"
             f"d={seconds * 30}:s=540x540:fps=30,scale=1080:1080",
             "-t", str(seconds), "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(output)],
            "Looping animation")
        return {"path": str(output), "filename": output.name,
                "seconds": seconds,
                "video_base64": base64.b64encode(
                    output.read_bytes()).decode()
                if output.stat().st_size < 25_000_000 else ""}

    # -- website & brand book -------------------------------------------------
    def generate_website(self, dna_id) -> dict:
        dna = self.get_dna(dna_id)
        colors = dna.get("colors") or PALETTES["ocean"]
        font = (dna.get("fonts") or ["Inter"])[0]
        products = "".join(
            f'<article class="card"><h3>{html_mod.escape(p)}</h3>'
            f"<p>{html_mod.escape(dna.get('tagline') or '')}</p>"
            "</article>" for p in dna.get("products") or [])
        images = "".join(
            f'<img src="{html_mod.escape(src)}" alt="">'
            for src in dna.get("images") or [])
        page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_mod.escape(dna['name'])} — {html_mod.escape(dna.get('tagline') or '')}</title>
<meta name="description" content="{html_mod.escape(dna.get('description') or dna.get('tagline') or '')}">
<style>
body{{font-family:{html_mod.escape(font)},sans-serif;margin:0;color:#16202a}}
header{{background:{colors[0]};color:#fff;padding:4rem 1.5rem;text-align:center}}
h1{{font-size:2.6rem;margin:.2rem 0}} .tag{{opacity:.9;font-size:1.2rem}}
.btn{{display:inline-block;background:{colors[1] if len(colors)>1 else colors[0]};color:#fff;padding:.8rem 1.6rem;border-radius:999px;text-decoration:none;font-weight:700}}
main{{max-width:1000px;margin:auto;padding:2rem 1.5rem}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:1rem}}
.card{{border:1px solid #e5e7eb;border-radius:16px;padding:1.2rem}}
img{{max-width:100%;border-radius:16px}} footer{{text-align:center;padding:2rem;color:#667}}
</style></head><body>
<header><p>{html_mod.escape(dna.get('industry') or '')}</p>
<h1>{html_mod.escape(dna['name'])}</h1>
<p class="tag">{html_mod.escape(dna.get('tagline') or '')}</p>
<p><a class="btn" href="#contact">Get in touch</a></p></header>
<main><section><h2>About</h2>
<p>{html_mod.escape(dna.get('description') or dna.get('tagline') or '')}</p>
<p>For {html_mod.escape(dna.get('audience') or 'our customers')}.</p></section>
<section><h2>What we offer</h2><div class="grid">{products}</div></section>
<section>{images}</section>
<section id="contact"><h2>Contact</h2>
<p>{html_mod.escape(dna['name'])} · {html_mod.escape(dna.get('website') or '')}</p>
</section></main>
<footer>© {html_mod.escape(dna['name'])} · Built with LocalBotz Marketing Studio</footer>
</body></html>"""
        path = self.files_dir / f"website_{dna['id']}.html"
        path.write_text(page, encoding="utf-8")
        return {"filename": "index.html", "html": page,
                "path": str(path)}

    def generate_brand_book(self, dna_id) -> dict:
        dna = self.get_dna(dna_id)
        colors = dna.get("colors") or []
        swatches = "".join(
            f'<div class="swatch" style="background:{c}">'
            f"<span>{c}</span></div>" for c in colors)
        page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>{html_mod.escape(dna['name'])} — Brand Book</title>
<style>body{{font-family:{html_mod.escape((dna.get('fonts') or ['Inter'])[0])},sans-serif;max-width:900px;margin:auto;padding:2rem;color:#16202a}}
.swatch{{display:inline-flex;width:150px;height:110px;border-radius:14px;margin:.4rem;align-items:flex-end;padding:.6rem;color:#fff;font-weight:700;text-shadow:0 1px 3px #0008}}
h1{{font-size:2.4rem}} section{{margin:2rem 0}}</style></head><body>
<h1>{html_mod.escape(dna['name'])}</h1>
<p><strong>{html_mod.escape(dna.get('tagline') or '')}</strong></p>
<section><h2>About</h2><p>{html_mod.escape(dna.get('description') or '')}</p>
<p>Industry: {html_mod.escape(dna.get('industry') or '')}<br>
Audience: {html_mod.escape(dna.get('audience') or '')}<br>
Website: {html_mod.escape(dna.get('website') or '')}</p></section>
<section><h2>Colors</h2>{swatches}</section>
<section><h2>Typography</h2><p>{html_mod.escape(', '.join(dna.get('fonts') or []))}</p></section>
<section><h2>Voice &amp; values</h2>
<p>Tone: {html_mod.escape(dna.get('tone') or '')} · Aesthetic: {html_mod.escape(dna.get('aesthetic') or '')}</p>
<p>Values: {html_mod.escape(', '.join(dna.get('values') or []))}</p></section>
<section><h2>Products &amp; services</h2><ul>
{''.join(f'<li>{html_mod.escape(p)}</li>' for p in dna.get('products') or [])}
</ul></section>
<section><h2>Do / Don't</h2>
<p>Do: use the palette and fonts above, keep copy honest and specific,
show real work. Don't: stretch the logo, use off-brand colors,
or make claims you cannot prove.</p></section>
<footer>Brand book generated by LocalBotz Marketing Studio · DNA {dna.get('completeness')}% complete</footer>
</body></html>"""
        path = self.files_dir / f"brand-book_{dna['id']}.html"
        path.write_text(page, encoding="utf-8")
        result = {"filename": "brand-book.html", "html": page,
                  "path": str(path), "pdf_base64": "",
                  "pdf_note": ""}
        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.pdfgen import canvas as pdf_canvas
            import io
            buffer = io.BytesIO()
            pdf = pdf_canvas.Canvas(buffer, pagesize=A4)
            y = 800
            lines = [
                dna["name"], dna.get("tagline") or "", "",
                f"Industry: {dna.get('industry') or ''}",
                f"Audience: {dna.get('audience') or ''}",
                f"Colors: {', '.join(colors)}",
                f"Fonts: {', '.join(dna.get('fonts') or [])}",
                f"Tone: {dna.get('tone') or ''}",
                f"Values: {', '.join(dna.get('values') or [])}",
                "", "Products & services:",
                *[f"- {p}" for p in dna.get("products") or []],
            ]
            for line in lines:
                pdf.drawString(50, y, str(line)[:110])
                y -= 22
                if y < 60:
                    pdf.showPage()
                    y = 800
            pdf.save()
            result["pdf_base64"] = base64.b64encode(
                buffer.getvalue()).decode()
        except ImportError:
            result["pdf_note"] = (
                "PDF needs the optional reportlab package; "
                "the HTML brand book prints to PDF from any "
                "browser.")
        return result
