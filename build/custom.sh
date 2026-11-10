#!/usr/bin/env bash
set -Eeuo pipefail

# Build a saved custom config derived from one of the seven supported profiles.
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
usage() {
    echo "Usage: $0 <name> <generic|game|code|ai|study|privacy|server> [config-file]" >&2
    exit 2
}

[[ $# -ge 2 && $# -le 3 ]] || usage
NAME="$1"
BASE_PROFILE="$2"
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]] || {
    echo "Error: name must be 1-32 lowercase letters, digits, or hyphens, starting with a letter or digit." >&2
    exit 2
}
case "$BASE_PROFILE" in
    generic) SUFFIX=gen; EDITION=gen ;;
    game) SUFFIX=gam; EDITION=game ;;
    code) SUFFIX=code; EDITION=code ;;
    ai) SUFFIX=ai; EDITION=ai ;;
    study) SUFFIX=stu; EDITION=study ;;
    privacy) SUFFIX=prv; EDITION=privacy ;;
    server) SUFFIX=serv; EDITION=server ;;
    *) usage ;;
esac

CONFIG_SRC="${3:-$ROOT/build/custom-profiles/$NAME.config}"
BUILD_NAME="custom-$BASE_PROFILE-$NAME"
PKGBASE="linux-mulios-$SUFFIX-$NAME"
BUILD_ROOT="$ROOT/build/work/$BUILD_NAME"
OUT_DIR="$ROOT/build/out/$BUILD_NAME"
TOOL="$ROOT/mulios-kernel.py"

for command in makepkg make python3; do
    command -v "$command" >/dev/null 2>&1 || {
        echo "Error: required command not found: $command" >&2
        exit 1
    }
done
[[ -f "$ROOT/PKGBUILD" ]] || { echo "Error: missing $ROOT/PKGBUILD" >&2; exit 1; }
[[ -f "$CONFIG_SRC" ]] || { echo "Error: missing custom config $CONFIG_SRC" >&2; exit 1; }
[[ -f "$TOOL" && -f "$ROOT/Kconfig.mulios" ]] || { echo "Error: missing MuliOS kernel configuration tooling" >&2; exit 1; }

if grep -Eq '^(# )?CONFIG_MULIOS_(GEN|GAME|CODE|AI|STU|PRV|SERV)(=| is not set$)' "$CONFIG_SRC"; then
    python3 "$TOOL" validate --config "$CONFIG_SRC" --edition "$EDITION"
fi

rm -rf -- "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT" "$OUT_DIR"
cp -- "$ROOT/PKGBUILD" "$BUILD_ROOT/PKGBUILD"
cp -- "$CONFIG_SRC" "$BUILD_ROOT/config.x86_64"
cp -a -- "$ROOT/vendor/mshield" "$BUILD_ROOT/mshield"
cp -- "$TOOL" "$BUILD_ROOT/mulios-kernel.py"
cp -- "$ROOT/Kconfig.mulios" "$BUILD_ROOT/Kconfig.mulios"

if [[ "$BASE_PROFILE" == privacy ]]; then
    cp -- "$BUILD_ROOT/mshield/policies/hardened.conf" \
        "$BUILD_ROOT/mshield/policies/default.conf"
fi

python3 - "$BUILD_ROOT/PKGBUILD" "$BUILD_ROOT/config.x86_64" "$BASE_PROFILE" "$NAME" "$PKGBASE" <<'PY'
from pathlib import Path
import re, sys

pkgbuild = Path(sys.argv[1])
config = Path(sys.argv[2])
base, name, pkgbase = sys.argv[3:6]
description = f"MuliOS {base} custom kernel ({name})"

text = pkgbuild.read_text()
for pattern, replacement, label in (
    (r"(?m)^pkgbase=.*$", f"pkgbase={pkgbase}", "pkgbase"),
    (r"(?m)^pkgdesc=.*$", f"pkgdesc='{description}'", "pkgdesc"),
    (r"(?m)^b2sums_x86_64=.*$", "b2sums_x86_64=('SKIP')", "config checksum"),
):
    text, count = re.subn(pattern, replacement, text, count=1)
    if count != 1:
        raise SystemExit(f"Could not safely set {label} in PKGBUILD")
pkgbuild.write_text(text)

config_text = config.read_text()
def set_symbol(symbol: str, value: str) -> None:
    global config_text
    pattern = re.compile(rf"^(?:# )?{re.escape(symbol)}(?:=.*| is not set)$", re.MULTILINE)
    replacement = f"{symbol}={value}" if value != "n" else f"# {symbol} is not set"
    config_text, count = pattern.subn(replacement, config_text, count=1)
    if count == 0:
        config_text += f"\n{replacement}\n"
    elif count != 1:
        raise SystemExit(f"Could not safely set {symbol}: found more than one entry")

set_symbol("CONFIG_PROC_KCORE", "n")
set_symbol("CONFIG_LOCALVERSION", '""')

if base == "privacy":
    hardened = {
        "CONFIG_KEXEC": "n",
        "CONFIG_KEXEC_FILE": "n",
        "CONFIG_KEXEC_HANDOVER": "n",
        "CONFIG_KEXEC_HANDOVER_DEBUGFS": "n",
        "CONFIG_CRASH_DUMP": "n",
        "CONFIG_LIVEUPDATE": "n",
        "CONFIG_LIVEUPDATE_MEMFD": "n",
        "CONFIG_HIBERNATION": "n",
        "CONFIG_PROC_VMCORE": "n",
        "CONFIG_PROC_VMCORE_DEVICE_DUMP": "n",
        "CONFIG_INIT_ON_FREE_DEFAULT_ON": "y",
        "CONFIG_ZERO_CALL_USED_REGS": "used-gpr",
        "CONFIG_DEBUG_FS_ALLOW_ALL": "n",
        "CONFIG_DEBUG_FS_ALLOW_NONE": "y",
    }
    for symbol, value in hardened.items():
        set_symbol(symbol, value)

config.write_text(config_text)
PY

echo "Building $PKGBASE..."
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
