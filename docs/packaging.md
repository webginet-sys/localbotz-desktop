# Packaging — LocalBotz 2.0.0 (Tauri)

How a release build is made, what lands inside it, and how to build
the Windows installer (which cannot be built on Linux).

## What ships in the bundle

| Piece | How it gets in | Where it lands |
| --- | --- | --- |
| Frontend (React) | `npm run build` → `dist/` | app webview |
| Rust shell | `cargo tauri build` | app binary |
| Sidecar binary | `scripts/build-sidecar.sh` (Linux/macOS) or `scripts/build-sidecar.ps1` (Windows) → `src-tauri/binaries/localbotz_sidecar-<target-triple>`; declared in `tauri.conf.json` `bundle.externalBin` | next to the app binary |
| Skill packs (`skills/`) | `tauri.conf.json` `bundle.resources` | `<install>/resources/skills/` — on Linux the bundle lays parent-relative resources out under `<install>/lib/LocalBotz/_up_/skills/`; `src-tauri/src/main.rs` probes for that `_up_/` layout when it passes `LOCALBOTZ_RESOURCE_DIR` to the sidecar |
| `THIRD_PARTY_LICENSES` | `scripts/generate-licenses.py` → `tauri.conf.json` `bundle.resources` | same resource dir as the skill packs; also inlined into Settings → About |

The shell spawns the sidecar at startup (see `src-tauri/src/main.rs`)
and passes the bundle's resource dir in `LOCALBOTZ_RESOURCE_DIR`, so
the sidecar finds the shipped skill packs (`sidecar/skills.py`).
Without that env var the sidecar falls back to `<repo>/skills/`,
which is how dev keeps working. In dev the shell falls back to
running the Python script (`python3 sidecar/localbotz_sidecar.py`).

## The sidecar binary (PyInstaller)

The sidecar is Python stdlib only, so the PyInstaller build needs no
third-party packages — just PyInstaller itself:

```sh
python3 -m pip install pyinstaller
./scripts/build-sidecar.sh        # Linux / macOS
```

```powershell
python -m pip install pyinstaller
.\scripts\build-sidecar.ps1       # Windows (PowerShell)
```

This builds `sidecar/localbotz_sidecar.spec` (onefile) and stages the
binary at `src-tauri/binaries/localbotz_sidecar-<target-triple>` (for
example `localbotz_sidecar-x86_64-pc-windows-msvc.exe` on Windows).
`cargo tauri build` fails if that file is missing — build the sidecar
first. The staged binary is a build artefact, not committed source.

Optional Python deps (keyring, PyJWT, airllm, torch) are imported
lazily by the sidecar and are NOT bundled: the sidecar reports
honestly when they are absent.

## Third-party licences

```sh
python3 scripts/generate-licenses.py   # writes THIRD_PARTY_LICENSES
```

Reads the real dependency lists — `package-lock.json` for npm,
`cargo metadata` on `src-tauri/Cargo.lock` for Rust (filtered to the
build target, so regenerate on Windows for the NSIS build). Nothing
in the file is typed by hand. Regenerate it before a release if the
dependencies changed. Settings → About shows the file (inlined at
build time with Vite `?raw`).

## Linux bundle (verified here)

Prerequisites (Debian/Ubuntu): the Tauri system libraries —
`libwebkit2gtk-4.1-dev libgtk-3-dev` and the rest from the
[Tauri prerequisites](https://v2.tauri.app/start/prerequisites/)
(`build-essential curl wget file libxdo-dev libssl-dev
libayatana-appindicator3-dev librsvg2-dev`). `cargo check` fails
without them (missing `gdk-3.0.pc` / `gdk-pixbuf-2.0.pc`).

```sh
npm install
./scripts/build-sidecar.sh
npx tauri build --bundles deb        # .deb
npx tauri build --bundles appimage   # AppImage (same flow)
```

`tauri.conf.json` `bundle.targets` is `["nsis", "msi"]` (Windows);
`--bundles` overrides it for the Linux build. Output:
`src-tauri/target/release/bundle/deb/*.deb`.

## Windows installer (NSIS) — build on Windows only

NSIS/MSI cannot be built on Linux. Build on a Windows machine (or
Windows CI runner) with Rust + Node.js + Python installed:

```powershell
npm install
python -m pip install pyinstaller
.\scripts\build-sidecar.ps1
npx tauri build
```

`npx tauri build` with no `--bundles` uses the config targets
(`nsis`, `msi`). Output: `src-tauri\target\release\bundle\nsis\LocalBotz_2.0.0_x64-setup.exe`
and `...\msi\LocalBotz_2.0.0_x64_en-US.msi`.

CI (GitHub Actions, `windows-latest` runner) — the same four steps:

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-node@v4
  with: { node-version: 20 }
- uses: dtolnay/rust-toolchain@stable
- uses: actions/setup-python@v5
  with: { python-version: "3.12" }
- run: npm install
- run: python -m pip install pyinstaller
- run: .\scripts\build-sidecar.ps1
- run: npx tauri build
```

No CI workflow is committed yet — the step above is the recipe for
the owner to add when the repo gets Actions.

## Code signing (owner step, not done here)

The Windows installer is unsigned until the owner buys a code-signing
certificate (OV, under WEBGINET ENTERPRISE PRIVATE LIMITED) and wires
it into the build — see the project notes for the purchase link. No
certificate, thumbprint or signing command is invented here. Until
then Windows SmartScreen will warn on first install; that is
expected for an unsigned installer.

## Version numbers

`package.json`, `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`,
`src/lib/publicKey.ts` (`APP_VERSION`) and
`sidecar/localbotz_sidecar.py` (`VERSION`) must all agree — currently
all `2.0.0`. Bump them together for a release, then regenerate
`THIRD_PARTY_LICENSES` (its header carries the version).
