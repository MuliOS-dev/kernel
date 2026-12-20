# Vendored MShield audit (Phase 5)

**Status:** code and documentation review only; **UNTESTED on target hardware**
and **not compiled** in this phase. No QEMU boot test has been run yet.

## Reviewed surface

- `kernel/mshield/mshield_lsm.c`: `ptrace_access_check` and `ptrace_traceme`
  hooks, descendant walk under RCU, target-userns `CAP_SYS_PTRACE` checks,
  `PTRACE_TRACEME` handling, early boot parameter parsing, LSM registration.
- `kernel/mshield/mshield_policy.h.in` and `tools/integrate_kernel.py`:
  generated compiled defaults, config checks, `CONFIG_LSM` insertion.
- `tools/mshield_policy.py`, `policies/*.conf`, and vendor tests.
- Kernel packaging (`PKGBUILD`) reads `policies/default.conf` at build time.

## Findings and fixes

1. **Kernel log did not distinguish compiled floor and effective scope.** The
   init message printed only `MShield: initialized; ptrace_scope=...`; requests
   below the floor logged `ignoring ... below compiled policy floor N`, which
   could be mistaken for the floor. The vendored C source now logs explicit
   `MShield: initialized`, `MShield: compiled policy floor ptrace_scope=...
   read_scope=...`, and `MShield: effective ptrace_scope=... read_scope=...`
   lines. This is a logging change only.
2. **`mulios-profile doctor` parser precedence bug.** The old parser stored the
   ignored requested value (for example `ptrace_scope=0`) as the compiled floor
   (actually `1`). The doctor now parses explicit compiled-floor, effective,
   ignored-request, and legacy initialized log lines separately, records ignored
   boot requests as `requested` and `floor`, falls back to the legacy
   initialized line only when no effective line exists, and prints the scope
   precedence rule. Boot arguments and compile-time configuration alone are not
   treated as proof of effective policy.
3. **Vendored drift.** The upstream working tree contains experimental
   `MShield+`/`PRV` edition options. They are intentionally not vendored because
   MuliOS ships one universal kernel and the published config does not enable
   them. Vendor docs no longer claim a Privacy kernel profile selects a stricter
   compiled read policy; runtime profiles cannot change the compiled floor.
4. **SELinux.** No SELinux integration is claimed. SELinux remains compiled in
   `config.x86_64` but is absent from `CONFIG_LSM`; MuliOS ships no SELinux
   policy. Upstream MShield's optional SELinux test notes are test scaffolding,
   not a support claim.

## Accepted behavior and limits

- LSM stacking is restrictive: every active LSM must allow an operation.
  `CONFIG_LSM` orders Yama before MShield; `PR_SET_PTRACER` exceptions do not
  bypass MShield checks.
- Scope checks use the target's user namespace for `ns_capable()`; target
  credentials are reference-counted outside RCU.
- Compiled floor (`default.conf`: 1/0) cannot be lowered by boot parameters.
  Boot parameters can raise scopes; a bootloader `lsm=` list can omit MShield or
  boot another kernel unless boot integrity is enforced.
- Read scope only covers hooks arriving with `PTRACE_MODE_READ`, not all procfs
  reads or every way to inspect another process.
- No file MAC, network, syscall, module-loading, or antivirus guarantee. The
  optional userspace `mshield-av`/ClamAV front end is not an LSM hook and is not
  vendored here.
- The LSM uses `LSM_ID_UNDEF`; kernel upgrades require source review and a new
  boot test.
- `CONFIG_KUNIT` is not enabled in the published config, so the runtime checks
  are the QEMU smoke script plus target verification in `doctor`.

## Required follow-up before claiming runtime support

1. Compile the exact MuliOS kernel with the vendored source and `default.conf`.
2. Run `tests/qemu-mshield-smoke.sh` (see script header) with the built image;
   it checks MShield init, compiled floor, effective scope, and ignored
   below-floor boot parameters in the serial log.
3. Boot on target hardware, confirm `mshield` in `/sys/kernel/security/lsm`,
   run `mulios-profile doctor`, and execute the scope matrix in
   [docs/TESTING.md](docs/TESTING.md). Keep a known-good kernel for rollback.
