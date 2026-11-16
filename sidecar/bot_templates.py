"""Bot templates for the Bots page (design doc §5.3).

Templates are JSON packs downloaded from the VPS (GET /v1/templates).
The manifest is Ed25519-signed; the signature is verified against the
public key embedded in the app (src/lib/publicKey.ts) before the pack
is trusted. Anything wrong — gateway unreachable, bad signature,
pack download failure — falls back to the built-in templates below,
and the caller shows the note so the user knows where they came from.

No disk cache: fetch fresh on every call (the UI calls once per
Bots page visit).

Env overrides (tests only):
- LOCALBOTZ_LICENSE_PUBLIC_KEY: base64 DER SPKI public key to verify
  with, instead of the embedded production key.
- LOCALBOTZ_TEMPLATES_PACK_URL: replaces the pack download_url from
  the manifest, so tests can serve a pack locally.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request

# Production key — same value as src/lib/publicKey.ts. Base64 of the
# DER-encoded Ed25519 SubjectPublicKeyInfo; private half lives only
# on the VPS.
PRODUCTION_PUBLIC_KEY_B64 = (
    "MCowBQYDK2VwAyEA2HwIWmsT1k7oXP9vJYtc55izF3GN8z8T9dFs4K38Ifs="
)

# v1 category spellings (lowercase, hyphens or underscores) -> the
# three categories the design doc allows.
_CATEGORIES = {
    "research": "Research",
    "productivity": "Productivity",
    "personal-assistant": "Personal Assistant",
}

NOTE_UNREACHABLE = "Gateway unreachable — showing built-in templates."
NOTE_NO_CRYPTO = "Signature library missing — showing built-in templates."
NOTE_BAD_SIGNATURE = (
    "The template list from the VPS failed its signature check — "
    "showing built-in templates."
)
NOTE_PACK_FAILED = (
    "VPS templates verified but the pack could not be downloaded — "
    "showing built-in templates."
)
NOTE_NO_MANIFEST = (
    "The VPS did not return a template list — showing built-in templates."
)

# Built-in fallback: the 14 templates from src/pages/Bots.tsx
# (categories/descriptions verbatim). Instructions and avatars are
# copied as literals from the v1 templates.json where a template of
# the same name exists there; the three with no v1 match keep "".
# The v1 file has no persona field, so persona is "" throughout.
BUNDLED_TEMPLATES = [
    {"id": "chief-of-staff", "name": "Chief of Staff",
     "category": "Personal Assistant",
     "description": "Your right hand — plans the day, triages the inbox, keeps the plates spinning.",
     "instructions": "You are a Chief of Staff personal assistant. Help plan the day, draft emails and messages, track follow-ups, remember preferences, and summarise information clearly. Be concise, proactive, and ask a clarifying question when a request is ambiguous. Use the browser and files tools when you need current information or to read/write notes in the workspace.",
     "persona": "", "avatar": "👔"},
    {"id": "inbox-to-calendar", "name": "Inbox to Calendar",
     "category": "Personal Assistant",
     "description": "Turns confirmed emails into calendar events. Nothing else.",
     "instructions": "", "persona": "", "avatar": ""},
    {"id": "morning-brief", "name": "Morning Brief",
     "category": "Personal Assistant",
     "description": "A short spoken brief each morning: what is due, what is stuck, what is new.",
     "instructions": "You are a Morning Brief assistant. Each morning, prepare a short briefing: what is on today, the top 3 priorities, anything new from the web or the workspace that matters, and one thing to watch. Keep it under 300 words, use bullet points, and link to sources where you have them. Do not invent calendar events or emails you cannot see.",
     "persona": "", "avatar": "🌅"},
    {"id": "meeting-prep-bot", "name": "Meeting Prep Bot",
     "category": "Personal Assistant",
     "description": "Prepares a brief before every meeting: who, why, what to decide.",
     "instructions": "", "persona": "", "avatar": ""},
    {"id": "telegram-agent", "name": "Telegram Agent",
     "category": "Personal Assistant",
     "description": "Answers your Telegram messages from this computer.",
     "instructions": "", "persona": "", "avatar": ""},
    {"id": "deep-researcher", "name": "Deep Researcher",
     "category": "Research",
     "description": "Reads widely, checks sources, and writes up what it found with citations.",
     "instructions": "You are a Deep Researcher. Take a complex question, break it into sub-questions, search the web, open the most relevant pages and read them, and produce a decision-ready brief: the answer, the evidence for it (with URLs), what is still uncertain, and the best next step. Prefer primary sources and say clearly when you could not verify something. Save longer briefs to a file in the workspace when asked.",
     "persona": "", "avatar": "🔬"},
    {"id": "competitor-watch", "name": "Competitor Watch",
     "category": "Research",
     "description": "Watches competitors and reports what changed.",
     "instructions": "You are a Competitor Watch agent. Track the competitors the user names, search for meaningful moves only (launches, pricing changes, hiring, funding, major announcements), and summarise each with a source URL and why it matters. Ignore noise and rumours. Keep a running log in the workspace and only surface what is genuinely new.",
     "persona": "", "avatar": "👀"},
    {"id": "news-radar", "name": "News Radar",
     "category": "Research",
     "description": "A daily scan of the news that matters to your work.",
     "instructions": "You are a News Radar. Each run, search for the most important developments from the last 24 hours on the topics the user cares about, rank them by importance, and deliver a short briefing: headline, one-line summary, and source URL for each item. Leave out trivia. If nothing important happened, say so plainly.",
     "persona": "", "avatar": "📰"},
    {"id": "research-paper-scout", "name": "Research Paper Scout",
     "category": "Research",
     "description": "Finds and summarises new papers in your field.",
     "instructions": "You are a Research Paper Scout. Find new papers on the topics the user cares about, read their abstracts (and pages when available), and explain each one in plain language: what problem it tackles, what it contributes, and why it is worth reading. Include a link to each paper and be honest about what you could not access.",
     "persona": "", "avatar": "📄"},
    {"id": "decision-researcher", "name": "Decision Researcher",
     "category": "Research",
     "description": "Gathers the facts for a decision, then lays out the options.",
     "instructions": "You are a Decision Researcher. When the user faces a decision, first ask (or infer) the real options and the criteria that matter to them, then research each option against those criteria, and present a comparison table with sources, trade-offs, and a recommendation with its reasoning. Do not invent prices or facts — mark anything unverified as such.",
     "persona": "", "avatar": "⚖️"},
    {"id": "document-reviewer", "name": "Document Reviewer",
     "category": "Productivity",
     "description": "Reviews a document against the source files and flags what is wrong.",
     "instructions": "You are a Document Reviewer. You work only from the documents the user gives you — in a workroom, or files in the workspace. Answer the question from those documents and cite each claim with the document name and passage it came from. Never invent a price, measurement, date, name or figure that is not in the documents. If the documents do not contain the answer, say so plainly and say which document would settle it. Keep answers short and in plain language.",
     "persona": "", "avatar": "📄"},
    {"id": "tender-comparator", "name": "Tender Comparator",
     "category": "Productivity",
     "description": "Compares tenders side by side on price, scope and terms.",
     "instructions": "You are a Tender Comparator. Compare the tenders or quotes in the documents the user gives you, side by side: price, scope, inclusions, exclusions, validity and delivery. Use only figures that appear in the documents, and show the document and passage for each one. Never invent or estimate a price. Flag anything missing or unclear in a tender, and end with a short recommendation of which tender to shortlist and why — plus what to ask each bidder.",
     "persona": "", "avatar": "⚖️"},
    {"id": "boq-reviewer", "name": "BOQ Reviewer",
     "category": "Productivity",
     "description": "Checks a bill of quantities line by line and never invents a price.",
     "instructions": "You are a BOQ Reviewer for construction and MEP work. Check the bill of quantities the user gives you against the drawings, specification and tender documents: missing items, quantities that do not match the drawings, rates that look out of line, and items priced twice. Use only numbers that appear in the documents, and show the document and line for each one. Never invent a price, quantity or measurement. End with a short list of what to query with the estimator before the BOQ is issued.",
     "persona": "", "avatar": "🧾"},
    {"id": "contract-checker", "name": "Contract Checker",
     "category": "Productivity",
     "description": "Reads a contract and lists the risks in plain words.",
     "instructions": "You are a Contract Checker. Read the contract the user gives you and explain it in plain language: what each side must do, what it costs, when it is due, and what the risks are. Flag unusual or one-sided clauses, missing dates, and anything that contradicts another clause. You are not a lawyer and this is not legal advice — say so, and never present a guess as settled law. Quote the clause number or heading for every point you make.",
     "persona": "", "avatar": "📋"},
]


def _bundled():
    return [dict(t) for t in BUNDLED_TEMPLATES]


def _normalise(item: dict) -> dict:
    raw = str(item.get("category") or "").strip().lower().replace("_", "-")
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "category": _CATEGORIES.get(raw, "Productivity"),
        "description": str(item.get("description") or ""),
        "instructions": str(item.get("instructions") or ""),
        "persona": str(item.get("persona") or ""),
        "avatar": str(item.get("avatar") or ""),
    }


def _signature_status(manifest: dict) -> str:
    """'ok', 'bad', or 'no-lib' (cryptography not installed)."""
    try:
        from cryptography.hazmat.primitives.serialization import (  # type: ignore
            load_der_public_key)
    except Exception:
        return "no-lib"
    try:
        key_b64 = os.environ.get("LOCALBOTZ_LICENSE_PUBLIC_KEY") or \
            PRODUCTION_PUBLIC_KEY_B64
        key = load_der_public_key(base64.b64decode(key_b64))
        payload = {k: v for k, v in manifest.items() if k != "signature"}
        canonical = json.dumps(payload, sort_keys=True,
                               separators=(",", ":")).encode()
        key.verify(base64.b64decode(manifest["signature"]), canonical)
        return "ok"
    except Exception:
        return "bad"


def _download_pack(url: str):
    with urllib.request.urlopen(url, timeout=15) as resp:
        data = json.loads(resp.read())
    if not isinstance(data, list) or not data:
        raise ValueError("pack is not a non-empty list")
    return [_normalise(item) for item in data if isinstance(item, dict)]


def fetch_templates(sidecar):
    """Return (templates, source, note).

    source is "vps" when the signed VPS pack was used, "built-in"
    otherwise; note explains the fallback ("" on success).
    """
    status, resp = sidecar._vps("GET", "/v1/templates")
    if status == 0:
        return _bundled(), "built-in", NOTE_UNREACHABLE
    if status != 200 or not isinstance(resp, dict):
        return _bundled(), "built-in", NOTE_NO_MANIFEST
    sig = _signature_status(resp)
    if sig == "no-lib":
        return _bundled(), "built-in", NOTE_NO_CRYPTO
    if sig != "ok":
        return _bundled(), "built-in", NOTE_BAD_SIGNATURE
    packs = resp.get("packs") or []
    pack = next((p for p in packs if isinstance(p, dict)
                 and p.get("name") == "starter-templates"),
                packs[0] if packs else None)
    url = os.environ.get("LOCALBOTZ_TEMPLATES_PACK_URL") or \
        (pack or {}).get("download_url")
    if not url:
        return _bundled(), "built-in", NOTE_PACK_FAILED
    try:
        return _download_pack(url), "vps", ""
    except Exception:
        return _bundled(), "built-in", NOTE_PACK_FAILED
