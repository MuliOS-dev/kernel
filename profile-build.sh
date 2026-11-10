#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROFILE="${1:-}"
case "$PROFILE" in
    gen) CONFIG_PROFILE=generic; EDITION=gen; SUFFIX=GEN ;;
    gam) CONFIG_PROFILE=game; EDITION=game; SUFFIX=GAM ;;
    code) CONFIG_PROFILE=code; EDITION=code; SUFFIX=CODE ;;
    ai) CONFIG_PROFILE=ai; EDITION=ai; SUFFIX=AI ;;
    stu) CONFIG_PROFILE=study; EDITION=study; SUFFIX=STU ;;
    prv) CONFIG_PROFILE=privacy; EDITION=privacy; SUFFIX=PRV ;;
    serv) CONFIG_PROFILE=server; EDITION=server; SUFFIX=SERV ;;
    *) echo "Usage: $0 <gen|gam|code|ai|stu|prv|serv>" >&2; exit 2 ;;
esac

BUILD_ROOT="$ROOT/build/work/$PROFILE"
OUT_DIR="$ROOT/build/out/$PROFILE"
CONFIG_SRC="$ROOT/build/configs/$CONFIG_PROFILE.config"
TOOL="$ROOT/mulios-kernel.py"

for command in makepkg python3; do
    command -v "$command" >/dev/null 2>&1 || {
        echo "Error: required command not found: $command" >&2
        exit 1
    }
done
for file in "$ROOT/PKGBUILD" "$CONFIG_SRC" "$TOOL" "$ROOT/Kconfig.mulios"; do
    [[ -f "$file" ]] || { echo "Error: missing $file" >&2; exit 1; }
done

# Validate a saved choice before rewriting it so conflicting editions are never hidden.
if grep -Eq '^(# )?CONFIG_MULIOS_(GEN|GAME|CODE|AI|STU|PRV|SERV)(=| is not set$)' "$CONFIG_SRC"; then
    python3 "$TOOL" validate --config "$CONFIG_SRC" --edition "$EDITION"
fi

rm -rf -- "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT" "$OUT_DIR"
cp -- "$ROOT/PKGBUILD" "$BUILD_ROOT/PKGBUILD"
cp -- "$CONFIG_SRC" "$BUILD_ROOT/config.x86_64"
cp -- "$TOOL" "$BUILD_ROOT/mulios-kernel.py"
cp -- "$ROOT/Kconfig.mulios" "$BUILD_ROOT/Kconfig.mulios"
cp -a -- "$ROOT/vendor/mshield" "$BUILD_ROOT/mshield"
python3 "$TOOL" configure --config "$BUILD_ROOT/config.x86_64" --edition "$EDITION"
if [[ "$PROFILE" == prv ]]; then
    cp -- "$BUILD_ROOT/mshield/policies/hardened.conf" \
        "$BUILD_ROOT/mshield/policies/default.conf"
fi

python3 - "$BUILD_ROOT/PKGBUILD" "$PROFILE" "$SUFFIX" <<'PY'
from pathlib import Path
import re, sys

path = Path(sys.argv[1])
profile, suffix = sys.argv[2:]
description = {
    "gen": "MuliOS generic Linux",
    "gam": "MuliOS gaming Linux",
    "code": "MuliOS development Linux",
    "ai": "MuliOS artificial intelligence Linux",
    "stu": "MuliOS study and laptop Linux",
    "prv": "MuliOS privacy Linux",
    "serv": "MuliOS server Linux",
}[profile]
text = path.read_text()
for pattern, replacement, label in (
    (r"(?m)^pkgbase=.*$", f"pkgbase=linux-mulios-{profile}", "pkgbase"),
    (r"(?m)^pkgdesc=.*$", f"pkgdesc='{description}'", "description"),
    (r"(?m)^b2sums_x86_64=.*$", "b2sums_x86_64=('SKIP')", "config checksum"),
):
    text, count = re.subn(pattern, replacement, text, count=1)
    if count != 1:
        raise SystemExit(f"Could not safely set {label} in PKGBUILD")
path.write_text(text)
PY

echo "Building MuliOS $SUFFIX profile ($BUILD_ROOT)."
cd "$BUILD_ROOT"
makepkg -s --noconfirm

shopt -s nullglob
packages=( ./*.pkg.tar.* )
((${#packages[@]} > 0)) || {
    echo "Error: makepkg completed without producing package archives." >&2
    exit 1
}
cp -- "${packages[@]}" "$OUT_DIR/"
echo "Packages copied to: $OUT_DIR"
