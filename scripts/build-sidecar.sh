#!/usr/bin/env bash
# Build the packaged sidecar binary and stage it for `cargo tauri build`.
#   ./scripts/build-sidecar.sh
# Requires: python3 + pip install pyinstaller
# Output: src-tauri/binaries/localbotz_sidecar-<target-triple>
# (that is where tauri.conf.json `bundle.externalBin` looks for it).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if ! python3 -c "import PyInstaller" 2>/dev/null; then
  echo "PyInstaller is not installed. Run: python3 -m pip install pyinstaller" >&2
  exit 1
fi

RUSTC="$(command -v rustc || echo "$HOME/.cargo/bin/rustc")"
TRIPLE="$("$RUSTC" -vV | awk '/^host:/ {print $2}')"
OUT="$ROOT/src-tauri/binaries/localbotz_sidecar-$TRIPLE"
mkdir -p "$ROOT/src-tauri/binaries"

cd "$ROOT/sidecar"
python3 -m PyInstaller --noconfirm --clean localbotz_sidecar.spec
cp dist/localbotz_sidecar "$OUT"
chmod +x "$OUT"
echo "staged: $OUT"
"$OUT" --help >/dev/null && echo "binary runs"
