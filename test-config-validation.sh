#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python3 -m unittest discover -s "$ROOT/tests" -p 'test_mulios_kernel.py' -v
