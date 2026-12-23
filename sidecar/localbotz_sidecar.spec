# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the LocalBotz sidecar.

Builds a single self-contained `localbotz_sidecar` binary from the
stdlib-only sidecar (sidecar/localbotz_sidecar.py). The binary is what
the Tauri shell spawns in a release build — see tauri.conf.json
`bundle.externalBin` and src-tauri/src/main.rs.

The skill packs are NOT bundled here: they ship as Tauri resources
(`skills/`) and the shell passes their location to the sidecar in
LOCALBOTZ_RESOURCE_DIR. Optional Python deps (keyring, PyJWT,
airllm, torch) are imported lazily by the sidecar and are NOT
bundled either — the sidecar reports honestly when they are absent.

Build:  ./scripts/build-sidecar.sh        (Linux / macOS)
        .\scripts\build-sidecar.ps1       (Windows, PowerShell)
Requires: pip install pyinstaller
"""

import os
from pathlib import Path

SPEC_DIR = Path(SPECPATH)  # noqa: F821  (set by PyInstaller)

a = Analysis(  # noqa: F821
    [str(SPEC_DIR / "localbotz_sidecar.py")],
    pathex=[str(SPEC_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="localbotz_sidecar",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed: no console window pops up next to the app
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
