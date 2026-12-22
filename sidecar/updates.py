"""Update check for Settings -> About and the check on app start.

Fetches the signed updates manifest from the VPS (GET
/v1/updates/latest, proxied through the sidecar so the frontend stays
same-origin) and verifies its Ed25519 signature against the public
key embedded in the app (src/lib/publicKey.ts) — the same key and
the same canonical-JSON scheme as bot_templates.py. The gateway
manifest is NOT Tauri-updater format and there is no updater signing
key, so there is no auto-install: the honest update path is verify
-> compare versions -> show the state -> download link.

An unverified or unreachable manifest is reported as such — never
trusted, never shown as "latest". The download_url is only returned
when the signature verified.

Env overrides (tests only):
- LOCALBOTZ_LICENSE_PUBLIC_KEY: base64 DER SPKI public key to verify
  with, instead of the embedded production key.
- LOCALBOTZ_UPDATES_MANIFEST_URL: fetch the manifest from this URL
  instead of the gateway, so tests can serve signed manifests.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request

# Production key — same value as src/lib/publicKey.ts. Base64 of the
# DER-encoded Ed25519 SubjectPublicKeyInfo; private half lives only
# on the VPS.
PRODUCTION_PUBLIC_KEY_B64 = (
    "MCowBQYDK2VwAyEA2HwIWmsT1k7oXP9vJYtc55izF3GN8z8T9dFs4K38Ifs="
)

NOTE_UNREACHABLE = (
    "Could not reach the update server — the version shown may not "
    "be the latest."
)
NOTE_NO_CRYPTO = (
    "Signature library missing — the update list could not be verified."
)
NOTE_BAD_SIGNATURE = (
    "The update list from the VPS failed its signature check — "
    "it cannot be trusted."
)
NOTE_NO_MANIFEST = "The VPS did not return an update list."


def _parse_version(version) -> tuple[int, ...]:
    """'2.0.0' -> (2, 0, 0); junk -> () (never newer than anything)."""
    parts = []
    for chunk in str(version or "").strip().split("."):
        match = re.match(r"(\d+)", chunk)
        if not match:
            return ()
        parts.append(int(match.group(1)))
    return tuple(parts)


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


def _fetch_manifest(sidecar):
    """(status, manifest-or-error-dict). status 0 = unreachable."""
    override = os.environ.get("LOCALBOTZ_UPDATES_MANIFEST_URL")
    if override:
        try:
            with urllib.request.urlopen(override, timeout=15) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, {"error": f"Manifest server answered HTTP {e.code}"}
        except Exception as e:
            return 0, {"error": f"Could not reach the manifest server: {e}"}
    return sidecar._vps("GET", "/v1/updates/latest")


def check_updates(sidecar, current_version: str):
    """Return (http_status, result).

    result is always the same shape:
      {version, download_url, verified, current, update_available,
       note, error?}
    http_status is 200 when a manifest was fetched (verified or not —
    the body says which), 502 when the server could not be reached.
    """
    base = {"version": None, "download_url": None, "verified": False,
            "current": current_version, "update_available": False,
            "note": ""}
    status, resp = _fetch_manifest(sidecar)
    if status == 0:
        base["note"] = NOTE_UNREACHABLE
        base["error"] = resp.get("error") or NOTE_UNREACHABLE
        return 502, base
    if status != 200 or not isinstance(resp, dict) or not resp.get("version"):
        base["note"] = NOTE_NO_MANIFEST
        if isinstance(resp, dict) and resp.get("error"):
            base["error"] = resp["error"]
        else:
            base["error"] = NOTE_NO_MANIFEST
        return 502, base
    sig = _signature_status(resp)
    if sig == "no-lib":
        base["note"] = NOTE_NO_CRYPTO
        return 200, base
    if sig != "ok":
        base["note"] = NOTE_BAD_SIGNATURE
        return 200, base
    latest = str(resp["version"])
    parsed_latest = _parse_version(latest)
    parsed_current = _parse_version(current_version)
    base.update({
        "version": latest,
        "download_url": resp.get("download_url") or None,
        "verified": True,
        "update_available": bool(parsed_latest)
        and bool(parsed_current)
        and parsed_latest > parsed_current,
    })
    return 200, base


def maybe_notify_update_available(sidecar, result: dict) -> None:
    """Record an "update available" notification, if the notifications
    module exists. It is owned by another milestone-7 worker; when it
    is not there yet this is a silent no-op — the state is still shown
    in Settings -> About. Never raises."""
    if not result.get("update_available"):
        return
    try:
        from notifications import add_notification  # type: ignore
    except ImportError:
        return
    except Exception:
        return
    try:
        add_notification(
            sidecar,
            "update_available",
            f"LocalBotz {result.get('version')} is available "
            f"(you have {result.get('current')}).",
            result.get("download_url") or "",
            dedupe_key=f"update:{result.get('version')}",
        )
    except Exception:
        return


# ---------- GitHub Releases check (Settings -> About) ----------
# Public releases of the desktop repo. This only *reports* state and
# links to the release page — it never downloads or installs, and an
# unreachable GitHub is an honest error state, never "up to date".
GITHUB_REPO = "webginet-sys/localbotz-desktop"
NOTE_GITHUB_UNREACHABLE = (
    "Couldn't check for updates — GitHub could not be reached. "
    "You may be offline; your current version keeps working."
)
NOTE_NO_RELEASES = "No releases published yet for this channel."


def compare_versions(a, b) -> int:
    """-1/0/1 for dotted versions; a leading 'v' and suffixes like
    '-beta.1' are handled (release > prerelease of same core)."""
    def parse(v):
        text = str(v or "").strip().lstrip("vV")
        core, _, suffix = text.partition("-")
        nums = []
        for chunk in core.split("."):
            match = re.match(r"(\d+)", chunk)
            if not match:
                return None
            nums.append(int(match.group(1)))
        while len(nums) < 3:
            nums.append(0)
        return tuple(nums), suffix
    pa, pb = parse(a), parse(b)
    if pa is None or pb is None:
        return 0
    if pa[0] != pb[0]:
        return 1 if pa[0] > pb[0] else -1
    if pa[1] == pb[1]:
        return 0
    if not pa[1]:
        return 1  # 2.1.0 > 2.1.0-beta.1
    if not pb[1]:
        return -1
    return 1 if pa[1] > pb[1] else -1


def pick_release(releases, channel: str = "latest"):
    """Newest usable release for the channel, or None.
    Latest = stable only; Beta = prereleases included. Drafts never."""
    usable = []
    for rel in releases or []:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        tag = rel.get("tag_name") or rel.get("name")
        if not tag:
            continue
        if channel != "beta" and rel.get("prerelease"):
            continue
        usable.append(rel)
    if not usable:
        return None
    return max(usable, key=lambda r: (
        _parse_version(str(r.get("tag_name") or "").lstrip("vV").split("-")[0]),
        0 if r.get("prerelease") else 1,
        str(r.get("published_at") or ""),
    ))


def github_update_state(current_version: str, releases,
                        channel: str = "latest") -> dict:
    """Pure state logic over a GitHub releases payload (mockable)."""
    base = {"state": "error", "current": current_version, "channel": channel,
            "latest_version": None, "release_url": None,
            "download_url": None, "prerelease": False,
            "update_available": False, "note": ""}
    rel = pick_release(releases, channel)
    if rel is None:
        base.update({"state": "no_releases", "note": NOTE_NO_RELEASES})
        return base
    latest = str(rel.get("tag_name") or "").lstrip("vV")
    assets = rel.get("assets") or []
    download = None
    for asset in assets:
        name = str(asset.get("name") or "").lower()
        if name.endswith((".exe", ".msi", ".dmg", ".appimage", ".zip")):
            download = asset.get("browser_download_url")
            break
    available = compare_versions(latest, current_version) > 0
    base.update({
        "state": "update_available" if available else "up_to_date",
        "latest_version": latest,
        "release_url": rel.get("html_url"),
        "download_url": download or rel.get("html_url"),
        "prerelease": bool(rel.get("prerelease")),
        "update_available": available,
        "note": (f"Version {latest} is available (you have "
                 f"{current_version})." if available else
                 f"You are on the latest version ({current_version})."),
    })
    return base


def check_github_updates(current_version: str, channel: str = "latest",
                         fetcher=None):
    """(http_status, state). fetcher(url) -> (status, parsed_json)
    is injectable for tests; default hits the GitHub API."""
    channel = "beta" if channel == "beta" else "latest"
    url = (os.environ.get("LOCALBOTZ_GITHUB_RELEASES_URL")
           or f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=20")
    try:
        if fetcher is not None:
            status, payload = fetcher(url)
        else:
            req = urllib.request.Request(url, headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "LocalBotz-Desktop",
            })
            with urllib.request.urlopen(req, timeout=15) as resp:
                status, payload = resp.status, json.loads(resp.read() or b"[]")
    except Exception:
        state = github_update_state(current_version, [], channel)
        state.update({"state": "error", "note": NOTE_GITHUB_UNREACHABLE,
                      "error": NOTE_GITHUB_UNREACHABLE})
        return 502, state
    if status != 200 or not isinstance(payload, list):
        state = github_update_state(current_version, [], channel)
        state.update({"state": "error", "note": NOTE_GITHUB_UNREACHABLE,
                      "error": f"GitHub answered HTTP {status}."})
        return 502, state
    return 200, github_update_state(current_version, payload, channel)
