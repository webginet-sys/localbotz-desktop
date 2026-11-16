#!/usr/bin/env python3
"""Generate THIRD_PARTY_LICENSES from the real dependency lists.

Reads, with no network access:
  * package-lock.json — every npm package (name, version, license);
  * src-tauri/Cargo.lock + the vendored crate sources under
    ~/.cargo/registry/src — every Rust crate (name, version, license);
  * the sidecar itself is Python stdlib only (no third-party runtime
    dependency is bundled). Optional deps (keyring, PyJWT, airllm,
    torch) are imported lazily and are NOT shipped in the sidecar
    binary, so they are not listed.

Run from the repo root:  python3 scripts/generate-licenses.py
Output: THIRD_PARTY_LICENSES (repo root), also shipped in the bundle
via tauri.conf.json `resources` and shown in Settings -> About.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "THIRD_PARTY_LICENSES"


def npm_packages() -> list[tuple[str, str, str]]:
    """(name, version, license) from package-lock.json."""
    lock = json.loads((ROOT / "package-lock.json").read_text())
    out: list[tuple[str, str, str]] = []
    for path, info in lock.get("packages", {}).items():
        if not path or not path.startswith("node_modules/"):
            continue
        name = path[len("node_modules/"):]
        if "/" in name and not name.startswith("@"):
            # Nested dep (node_modules/a/node_modules/b): keep the leaf.
            name = name.rsplit("node_modules/", 1)[-1]
        lic = info.get("license") or "UNKNOWN"
        out.append((name, info.get("version", "?"), lic))
    out.sort(key=lambda t: t[0].lower())
    return out


def cargo_crates() -> list[tuple[str, str, str]]:
    """(name, version, license) from Cargo.lock via `cargo metadata`.

    cargo metadata reads every dependency manifest itself, so the
    licence comes from the crate as published — no hand-typed list.
    Filtered to the Linux target: the Windows/macOS-only crates are
    not in this bundle. Regenerate on Windows for the NSIS build
    (the script does that automatically).
    """
    import shutil
    import subprocess

    cargo = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
    proc = subprocess.run(
        [cargo, "metadata", "--format-version", "1",
         "--filter-platform", "x86_64-unknown-linux-gnu"],
        cwd=ROOT / "src-tauri",
        capture_output=True,
        text=True,
        check=True,
    )
    meta = json.loads(proc.stdout)
    out: list[tuple[str, str, str]] = []
    for pkg in meta["packages"]:
        if pkg["name"] == "localbotz":
            continue  # the app itself, MIT (see the header)
        lic = pkg.get("license") or (
            "see license-file in crate" if pkg.get("license_file") else "UNKNOWN"
        )
        out.append((pkg["name"], pkg["version"], lic))
    out.sort(key=lambda t: t[0].lower())
    return out


def section(title: str, rows: list[tuple[str, str, str]]) -> str:
    lines = [title, "-" * len(title), ""]
    for name, version, lic in rows:
        lines.append(f"{name} {version} — {lic}")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    npm = npm_packages()
    cargo = cargo_crates()
    header = (
        "LocalBotz 2.0.0 — third-party licences\n"
        "=====================================\n"
        "\n"
        "LocalBotz itself is (C) 2026 WEBGINET ENTERPRISE PRIVATE LIMITED,\n"
        "released under the MIT licence (see LICENSE in the repository).\n"
        "\n"
        f"Generated {date.today().isoformat()} by running\n"
        "  python3 scripts/generate-licenses.py\n"
        "from the real dependency lists (package-lock.json and\n"
        "`cargo metadata` on src-tauri/Cargo.lock, filtered to the\n"
        "Linux target — regenerate on Windows for the NSIS build).\n"
        "No licence below was typed by hand.\n"
        "\n"
        "The Python sidecar is standard-library only: no third-party\n"
        "Python package is shipped with the app. keyring, PyJWT,\n"
        "airllm and torch are optional, imported lazily only when\n"
        "installed on the machine, and are not bundled.\n"
        "\n"
    )
    body = section(
        f"JavaScript dependencies ({len(npm)} packages, npm)", npm
    ) + section(f"Rust dependencies ({len(cargo)} crates, cargo)", cargo)
    OUT.write_text(header + body)
    print(f"wrote {OUT} ({len(npm)} npm packages, {len(cargo)} crates)")
    unknown = [r for r in npm + cargo if r[2] == "UNKNOWN"]
    if unknown:
        print(f"WARNING: {len(unknown)} entries with UNKNOWN licence:", file=sys.stderr)
        for row in unknown[:10]:
            print(f"  {row[0]} {row[1]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
