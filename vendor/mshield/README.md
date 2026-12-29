# Vendored MShield integration

This directory contains the MShield integration snapshot used by the MuliOS kernel
packaging recipes. It is vendored so kernel builds and CI do not require
cross-repository access to the private `MuliOS-dev/MShield` repository.

Upstream: https://github.com/MuliOS-dev/MShield
Base snapshot: `703c35620a484f3488880e87114dde4225e409a6` (merge commit for MShield PR #3), plus the audited compiled-policy-floor and log-format changes recorded in [AUDIT.md](AUDIT.md).

License: GPL-2.0-only. See the Linux kernel repository's `COPYING` file and the
SPDX headers in source files.

## Scope in the MuliOS universal kernel

- One universal kernel is built from `policies/default.conf`
  (`ptrace_scope=1`, `ptrace_read_scope=0`). Runtime workload profiles do not
  change the compiled MShield policy; there is no per-edition or PRV build.
- Boot parameters `mshield.ptrace_scope=` and `mshield.read_scope=` may raise
  scopes above the compiled floor. Requests below the floor are ignored and
  logged; they cannot lower it.
- `CONFIG_LSM` selects `mshield`. Kernel compilation alone is not proof that it
  is active; verify `/sys/kernel/security/lsm` and the kernel log.
- SELinux is compiled in the kernel configuration but is not selected by
  `CONFIG_LSM`, and MuliOS ships no SELinux policy. Optional SELinux test notes
  in upstream MShield are not a MuliOS integration or support claim.
- Experimental `MShield+`/`PRV` edition work in the upstream working tree is not
  imported here because MuliOS ships one universal kernel.

See [AUDIT.md](AUDIT.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), and
[docs/TESTING.md](docs/TESTING.md). Update this snapshot deliberately from an
audited MShield commit, keeping the kernel recipe and tests in sync.
