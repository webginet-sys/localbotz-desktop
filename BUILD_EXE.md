# Building the Windows installer

`LocalBotz-Setup.exe` (NSIS) and the MSI package are built on GitHub
Actions Windows runners by `.github/workflows/build-windows.yml`.
The workflow runs on pushes to `main` and `creator-hub-merge`, and can
also be started manually from the Actions tab (**Run workflow**).

## Pipeline

1. Check out the repository.
2. Install Node.js 20, Python 3.11 and the stable Rust toolchain.
3. Build the Python sidecar with PyInstaller
   (`localbotz_sidecar-x86_64-pc-windows-msvc.exe`).
4. Fetch the official Node.js runtime into `node-runtime\`
   (SHA-256 verified). The runtime ships inside the installer and
   hosts the Creator Hub service, so end users do not need Node.js
   installed.
5. Run the Creator Hub test suite and the frontend build.
6. Build the Tauri application (`tauri build --bundles nsis,msi`).
7. Upload the **LocalBotz-Windows-Installer** artifact containing
   `LocalBotz-Setup.exe` and the MSI.

Download the artifact from the workflow run page under **Artifacts**,
extract it, and run `LocalBotz-Setup.exe`. Published builds are also
attached to GitHub Releases.

## Local build (Windows)

Prerequisites: Node.js 20 LTS, Python 3.11, Rust (rustup, MSVC
toolchain) and Visual Studio Build Tools with the C++ workload.

```powershell
npm ci
python -m pip install pyinstaller
.\scripts\build-sidecar.ps1
.\scripts\fetch-node-runtime.ps1
npx tauri build --bundles nsis,msi
```

Output: `src-tauri\target\release\bundle\nsis\` and
`src-tauri\target\release\bundle\msi\`.

## Code signing

Release builds are signed when the repository secrets
`WINDOWS_PFX_BASE64` and `WINDOWS_PFX_PASSWORD` are configured
(Settings → Secrets and variables → Actions). The workflow signs
`LocalBotz-Setup.exe` with `signtool` and a DigiCert timestamp.
Never commit a `.pfx` file or its password to the repository.

Unsigned development builds trigger the Windows SmartScreen prompt
("Windows protected your PC"). Choose **More info → Run anyway** to
install a build you produced or downloaded from this repository's
Actions/Releases.

## Notes

- End users need nothing pre-installed: the Python sidecar and the
  Node.js runtime are bundled. Local models download on first use
  from the Models page.
- If a workflow step fails, open the failed step in the run log;
  the failing command and its output are shown there. Fixes land as
  normal commits on the branch, which re-triggers the build.

## Troubleshooting: "Could not reach the local sidecar"

Logs: `%APPDATA%\com.localbotz.app\logs\sidecar.log` and `shell.log`
in the same folder. The sidecar binary (`localbotz_sidecar.exe`)
installs next to `LocalBotz.exe`; the app picks a free loopback port
if 18721 is taken and retries while the sidecar starts.
