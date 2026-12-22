# Get the Windows .exe — LocalBotz-Setup.exe

The installer is built by GitHub Actions on a Windows runner
(`.github/workflows/build-windows.yml`). One push (or one manual
run) produces a downloadable **LocalBotz-Setup.exe** (NSIS) plus an
MSI. Nothing to install on your PC for options A and B.

What the workflow does: checkout → Node 20 + Python 3.11 + Rust →
PyInstaller sidecar (`localbotz_sidecar-x86_64-pc-windows-msvc.exe`)
→ downloads the official Node.js runtime into `node-runtime\`
(checksum-verified; this is what runs Creator Hub inside the app,
so customers do **not** need Node installed) → hub tests →
frontend build → `tauri build` NSIS+MSI → uploads artifact
**LocalBotz-Windows-Installer** containing `LocalBotz-Setup.exe`.

## Option A — Muse pushes for you (easiest)

1. In Muse: **Settings → Connectors → GitHub → enable write
   access** (currently read-only: push fails with 403).
2. Tell Muse "done". Muse pushes branch `creator-hub-merge`,
   opens the pull request, and the workflow runs automatically.
3. GitHub repo → **Actions** tab → latest "Build Windows
   installer (.exe)" run → **Artifacts** → download
   `LocalBotz-Windows-Installer`, unzip, run `LocalBotz-Setup.exe`.

## Option B — Upload it yourself on GitHub (no tools needed)

1. Unzip `localbotz-merged-phase1.zip` on your PC.
2. Open https://github.com/webginet-sys/localbotz-desktop →
   **Add file → Upload files** → drag the whole unzipped folder
   contents in (including the hidden `.github` folder — if your
   file manager hides it, drag `.github/workflows/build-windows.yml`
   separately via "Create new file" with that exact path) →
   **Commit changes**.
   - Tip: commit to a new branch `creator-hub-merge` if GitHub
     offers it, so `main` stays untouched until you review.
3. **Actions** tab → "Build Windows installer (.exe)" →
   **Run workflow** (or it already ran on your push).
4. When green: open the run → **Artifacts** →
   `LocalBotz-Windows-Installer` → unzip → `LocalBotz-Setup.exe`.

## Option C — Build on your OMEN

Install once: Node.js 20 LTS, Python 3.11, Rust (rustup, MSVC
toolchain), Visual Studio Build Tools (C++ workload). Then in
PowerShell inside the repo:

```powershell
npm ci
python -m pip install pyinstaller
.\scripts\build-sidecar.ps1
.\scripts\fetch-node-runtime.ps1
npx tauri build --bundles nsis,msi
```

Output: `src-tauri\target\release\bundle\nsis\LocalBotz_2.0.0_x64-setup.exe`
(rename to `LocalBotz-Setup.exe` if you like) and `...\msi\*.msi`.

## First install: SmartScreen warning (expected)

The exe is **unsigned** until a code-signing certificate is added,
so Windows shows "Windows protected your PC". Click
**More info → Run anyway**. This is normal for unsigned apps; it
does not mean the file is broken.

To sign later: buy an OV/EV code-signing certificate (or Azure
Trusted Signing), export a `.pfx`, and add repo secrets
`WINDOWS_PFX_BASE64` (base64 of the .pfx) and
`WINDOWS_PFX_PASSWORD` under GitHub → Settings → Secrets and
variables → Actions. The workflow then signs
`LocalBotz-Setup.exe` automatically. Never commit the .pfx or
password to the repo.

## Honest status

- Frontend build and Creator Hub tests pass locally (Linux).
- The Windows compile itself (Rust/Tauri/PyInstaller on
  `windows-latest`) has not run yet — the first Actions run is
  the real test. If a step fails, send Muse the red step's log
  and it gets fixed; nothing here is faked.
- Customers need nothing pre-installed: sidecar and Node runtime
  are inside the installer. Local models download on first use
  from the Models page.
