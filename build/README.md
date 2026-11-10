# MuliOS kernel profile builds

This directory provides profile-specific Linux kernel configurations and build entry points for Arch-based MuliOS.

## Profiles

- `generic`: broad hardware compatibility and balanced desktop defaults.
- `game`: low-latency scheduling, native-CPU code generation, the performance CPUFreq governor, and selected tracing/debug instrumentation disabled; thermal and firmware limits remain in effect.
- `code`: development/compilation profile; enables kernel debug information for diagnostics.
- `ai`: compute-oriented profile with native-CPU code generation, the performance CPUFreq governor, AI huge-page defaults, timestamped/caller-tagged printk records, and a 1 MiB kernel log buffer.
- `study`: balanced interactive and power-aware profile.
- `privacy`: enables available kernel security-hardening options; userspace privacy still requires separate configuration.
- `server`: throughput-oriented, lower-tick profile with RCU callback offload where supported.

Each `configs/<profile>.config` is a full configuration derived from the repository's current `config.x86_64`. Every shipping profile explicitly enables MShield with `CONFIG_SECURITY_MSHIELD=y` and includes it in the default active LSM list `landlock,lockdown,yama,mshield,integrity,bpf`; the default major security mode remains DAC. SELinux, AppArmor, Smack, and TOMOYO may be compiled in but are not selected by default. LoadPin and IPE are also configured but intentionally not activated until their runtime impact is validated. `CONFIG_SECURITY_LOADPIN_ENFORCE=y` alone does not activate LoadPin, and IPE requires both an active LSM entry and a suitable policy for policy-based enforcement. Do not enable SELinux as the default until a suitable SELinux userspace policy is included and loaded by MuliOS. SELinux experiments should use a separate test config; MShield is already enabled across the shipping profiles. A boot-time `lsm=` argument can override the configured list, so inspect `/sys/kernel/security/lsm` on the booted system. Unsupported or unavailable symbols are normalized by the kernel's `make olddefconfig` during package preparation.

## MShield integration

The generic `PKGBUILD` integrates the vendored MShield snapshot during the package's `prepare()` phase. Profile scripts copy this snapshot into their isolated build workspaces, so generic, game, code, AI, study, privacy and server profile builds use the same source without cross-repository authentication. The standalone `PKGBUILD.game` recipe is updated as well.

Generic, Game, Code, AI, Study, and Server select `ptrace_scope=1` and `ptrace_read_scope=0`: ptrace attach is restricted to descendants or callers with `CAP_SYS_PTRACE` in the target user namespace, while read-mode checks receive no additional MShield restriction for compatibility. Privacy selects `ptrace_scope=1` and `ptrace_read_scope=1`, which also restricts MShield-governed process reads. This can disrupt process monitors and applications that inspect unrelated processes. These controls do not remove baseline Linux ptrace checks or policy from other active LSMs.

These compiled values are minimum scopes: boot arguments may make them stricter, but MShield ignores and logs attempts to lower them. This prevents a routine kernel command-line override from silently weakening the selected MShield policy.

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

The Game and AI profiles request the highest frequency supported by the active CPUFreq policy and set `CONFIG_X86_NATIVE_CPU=y`, which builds for the CPU running the compiler (including native ISA selection). This increases power draw, heat, and fan activity; firmware, cooling, and thermal limits still control sustained clocks. It does not overclock the processor or bypass hardware protections. Build these packages on the machine that will run them: native-CPU kernels may not boot on older or different processors. The AI profile stores ordinary kernel messages with timestamps and caller identifiers in a larger ring buffer; dynamic debug support is compiled in for AI, but verbose `pr_debug()` messages remain disabled until enabled at runtime.

Tracing and dynamic-debug call sites are disabled in Generic, Game, Study, Privacy, and Server defaults to reduce instrumentation and image overhead. Code keeps its development diagnostics. Additional logging and tracing are opt-in in custom configs.

## Custom profiles from the shell

Copy a stock config to a new name, then edit the copy with the terminal menu:

```bash
mkdir -p build/custom-profiles build/work/config-arcade
cp build/configs/game.config build/work/config-arcade/.config
make -C linux-7.2.3 O="$PWD/build/work/config-arcade" menuconfig
cp build/work/config-arcade/.config build/custom-profiles/arcade.config
./build/custom.sh arcade game
```

Replace `game` with any of the seven base profile names. `menuconfig` requires the matching kernel source tree and ncurses development tools. You can also edit a copied config directly and skip the `menuconfig` and `cp` steps. The stock profile configs remain unchanged.

The MShield hook also has a source-level fast path: when the read policy is set to compatibility scope 0, it returns immediately instead of running the rest of MShield's scope-policy check. Strict read scopes still go through the existing enforcement path; this changes no policy decisions.

The custom build script takes a profile name, base profile, and optional config path:

```bash
./build/custom.sh <name> <base-profile> [config-file]
```

For example, `./build/custom.sh living-room game` reads `build/custom-profiles/living-room.config` and emits packages under `build/out/custom-game-living-room/`. Privacy-derived custom configs retain the hardened MShield policy and required privacy Kconfig floor. All custom builds keep `CONFIG_PROC_KCORE` disabled and the package preparation step re-enables/verifies MShield. Kernel Kconfig may normalize settings that are unavailable or conflict with dependencies.

These profiles are starting points, not benchmark claims. Validate boot, hardware support, suspend/resume, initramfs generation, and workloads before shipping them.
