# MuliOS kernel profile builds

This directory provides profile-specific Linux kernel configurations and build entry points for Arch-based MuliOS.

## Profiles

- `generic`: broad hardware compatibility and balanced desktop defaults.
- `game`: low-latency scheduling; removes selected tracing/debug instrumentation without disabling security mitigations.
- `code`: development/compilation profile; enables kernel debug information for diagnostics.
- `ai`: compute-oriented profile; retains broad hardware support and BPF/IOMMU options where supported by the base config.
- `study`: balanced interactive and power-aware profile.
- `privacy`: enables available kernel security-hardening options; userspace privacy still requires separate configuration.
- `server`: throughput-oriented, lower-tick profile with RCU callback offload where supported.

Each `configs/<profile>.config` is a full configuration derived from the repository's current `config.x86_64`. Every shipping profile explicitly enables MShield with `CONFIG_SECURITY_MSHIELD=y` and includes it in the default active LSM list `landlock,lockdown,yama,mshield,integrity,bpf`; the default major security mode remains DAC. SELinux, AppArmor, Smack, and TOMOYO may be compiled in but are not selected by default. LoadPin and IPE are also configured but intentionally not activated until their runtime impact is validated. `CONFIG_SECURITY_LOADPIN_ENFORCE=y` alone does not activate LoadPin, and IPE requires both an active LSM entry and a suitable policy for policy-based enforcement. Do not enable SELinux as the default until a suitable SELinux userspace policy is included and loaded by MuliOS. SELinux experiments should use a separate test config; MShield is already enabled across the shipping profiles. A boot-time `lsm=` argument can override the configured list, so inspect `/sys/kernel/security/lsm` on the booted system. Unsupported or unavailable symbols are normalized by the kernel's `make olddefconfig` during package preparation.

## MShield integration

The generic `PKGBUILD` integrates the vendored MShield snapshot during the package's `prepare()` phase. Profile scripts copy this snapshot into their isolated build workspaces, so generic, game, code, AI, study, privacy and server profile builds use the same source without cross-repository authentication. The standalone `PKGBUILD.game` recipe is updated as well.

The shipping default policy sets `ptrace_scope=1` and `ptrace_read_scope=0`: ptrace attach is restricted to descendants or callers with `CAP_SYS_PTRACE` in the target user namespace, while read-mode checks receive no additional MShield restriction for desktop compatibility. This does not remove baseline Linux ptrace checks or policy from other active LSMs.

MShield remains experimental. A successful package build does not establish runtime enforcement or a security guarantee. Test every kernel profile in a VM, verify the active LSM list and initialization log, and retain a known-good kernel. Do not enable restrictive read scopes on shipping systems without workload compatibility testing.

## Build

Run from any directory on an Arch Linux build host with the repository checked out:

```bash
./build/generic.sh
./build/game.sh
./build/code.sh
./build/ai.sh
./build/study.sh
./build/privacy.sh
./build/server.sh
```

Build scripts copy the PKGBUILD and selected configuration into a temporary working directory, rewrite the package base and config source, then invoke `makepkg -s`. Packages are emitted under `build/out/<profile>/`. This avoids changing the root `PKGBUILD` or `config.x86_64`.

These profiles are starting points, not benchmark claims. Validate boot, hardware support, suspend/resume, initramfs generation, and workloads before shipping them.
