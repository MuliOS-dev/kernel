#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if (($#)); then echo "All workload profiles now use one universal kernel build." >&2; fi
command -v makepkg >/dev/null 2>&1 || { echo "Error: makepkg is required (build on Arch Linux)." >&2; exit 1; }
cd "$ROOT"
makepkg -s --noconfirm
