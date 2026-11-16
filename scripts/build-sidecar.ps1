# Build the packaged sidecar binary and stage it for `cargo tauri build`.
#   .\scripts\build-sidecar.ps1
# Requires: python + pip install pyinstaller, and rustc on PATH.
# Output: src-tauri\binaries\localbotz_sidecar-x86_64-pc-windows-msvc.exe
# (that is where tauri.conf.json `bundle.externalBin` looks for it).
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)

python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
  Write-Error "PyInstaller is not installed. Run: python -m pip install pyinstaller"
  exit 1
}

$Triple = (rustc -vV | Select-String '^host:').ToString().Split(' ')[1].Trim()
$Out = Join-Path $Root "src-tauri\binaries\localbotz_sidecar-$Triple.exe"
New-Item -ItemType Directory -Force -Path (Join-Path $Root "src-tauri\binaries") | Out-Null

Push-Location (Join-Path $Root "sidecar")
python -m PyInstaller --noconfirm --clean localbotz_sidecar.spec
Pop-Location

Copy-Item (Join-Path $Root "sidecar\dist\localbotz_sidecar.exe") $Out -Force
Write-Host "staged: $Out"
& $Out --help | Out-Null
Write-Host "binary runs"
