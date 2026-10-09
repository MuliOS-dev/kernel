#!/usr/bin/env bash
set -Eeuo pipefail

# Build the MuliOS privacy kernel profile.
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE="privacy"
BUILD_ROOT="$ROOT/build/work/$PROFILE"
OUT_DIR="$ROOT/build/out/$PROFILE"
PKGBUILD_SRC="$ROOT/PKGBUILD"
CONFIG_SRC="$ROOT/build/configs/$PROFILE.config"

for command in makepkg make git; do
    command -v "$command" >/dev/null 2>&1 || {
        echo "Error: required command not found: $command" >&2
        exit 1
    }
done

[[ -f "$PKGBUILD_SRC" ]] || { echo "Error: missing $PKGBUILD_SRC" >&2; exit 1; }
[[ -f "$CONFIG_SRC" ]] || { echo "Error: missing $CONFIG_SRC" >&2; exit 1; }

rm -rf -- "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT" "$OUT_DIR"
cp -- "$PKGBUILD_SRC" "$BUILD_ROOT/PKGBUILD"
cp -- "$CONFIG_SRC" "$BUILD_ROOT/config.x86_64"

# Keep the shared upstream source/patch checksums intact while selecting a
# distinct package base and profile-specific config file.
python - "$BUILD_ROOT/PKGBUILD" "$PROFILE" <<'PY'
from pathlib import Path
import re, sys
path = Path(sys.argv[1])
profile = sys.argv[2]
text = path.read_text()
text, n = re.subn(r"(?m)^pkgbase=.*$", f"pkgbase=linux-mulios-{profile}", text, count=1)
if n != 1:
    raise SystemExit("Could not safely set pkgbase in PKGBUILD")
text, n = re.subn(r"(?m)^pkgdesc=.*$", f"pkgdesc='MuliOS {profile} Linux'", text, count=1)
if n != 1:
    raise SystemExit("Could not safely set pkgdesc in PKGBUILD")
path.write_text(text)
PY

# The profile config differs from the generic config shipped with the PKGBUILD.
# Skip only this local config checksum; upstream source checksums remain verified.
python - "$BUILD_ROOT/PKGBUILD" <<'PY'
from pathlib import Path
import re, sys
path = Path(sys.argv[1])
text = path.read_text()
text, n = re.subn(r"(?m)^b2sums_x86_64=.*$", "b2sums_x86_64=('SKIP')", text, count=1)
if n != 1:
    raise SystemExit("Could not safely update the profile config checksum")
path.write_text(text)
PY

# Ensure the config's local version matches this profile.
python - "$BUILD_ROOT/config.x86_64" "$PROFILE" <<'PY'
from pathlib import Path
import re, sys
path = Path(sys.argv[1])
profile = sys.argv[2]
text = path.read_text()
text, n = re.subn(r'(?m)^CONFIG_LOCALVERSION=.*$', f'CONFIG_LOCALVERSION="-mulios-{profile}"', text, count=1)
if n != 1:
    raise SystemExit("Could not safely set CONFIG_LOCALVERSION")
path.write_text(text)
PY

# Harden freed memory and reduce kernel memory/debug interfaces exposed to userspace.
python - "$BUILD_ROOT/config.x86_64" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
text = path.read_text()
changes = {
    "CONFIG_PROC_KCORE=y": "# CONFIG_PROC_KCORE is not set",
    "# CONFIG_INIT_ON_FREE_DEFAULT_ON is not set": "CONFIG_INIT_ON_FREE_DEFAULT_ON=y",
    "# CONFIG_ZERO_CALL_USED_REGS is not set": "CONFIG_ZERO_CALL_USED_REGS=used-gpr",
    "CONFIG_DEBUG_FS_ALLOW_ALL=y": "# CONFIG_DEBUG_FS_ALLOW_ALL is not set",
    "# CONFIG_DEBUG_FS_ALLOW_NONE is not set": "CONFIG_DEBUG_FS_ALLOW_NONE=y",
}
for old, new in changes.items():
    if old not in text:
        raise SystemExit(f"Expected privacy config setting not found: {old}")
    text = text.replace(old, new, 1)
path.write_text(text)
PY

echo "Building linux-mulios-$PROFILE..."
cd "$BUILD_ROOT"
makepkg -s --noconfirm

shopt -s nullglob
packages=( ./*.pkg.tar.* )
(("${#packages[@]}" > 0)) || {
    echo "Error: makepkg completed without producing package archives." >&2
    exit 1
}
cp -- "${packages[@]}" "$OUT_DIR/"
echo "Packages copied to: $OUT_DIR"
