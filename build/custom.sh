#!/usr/bin/env bash
set -Eeuo pipefail
cat >&2 <<'EOF'
Separate profile-specific kernel builds are retired.
For runtime custom settings:
  sudo mulios-profile custom --set vm.swappiness=25
  sudo mulios-profile apply custom

Compile-time CONFIG_* changes still require editing config.x86_64 and
rebuilding the single linux-mulios package.
EOF
exit 2
