# MuliOS kernel profile builds

This directory provides profile-specific Linux kernel configurations and build entry points for Arch-based MuliOS.

## Editions

- `GEN` (`CONFIG_MULIOS_GEN`): broad hardware compatibility, balanced `schedutil`, 300 Hz tick.
- `GAM` (`CONFIG_MULIOS_GAME`): 1000 Hz tick and performance CPUFreq default; Kprobes and tracing are disabled, and CPU code generation remains generic.
- `CODE` (`CONFIG_MULIOS_CODE`): kernel debug information plus KVM/vhost, BPF, cgroups, and namespaces.
- `AI` (`CONFIG_MULIOS_AI`): performance CPUFreq default, NUMA, Hugetlb vmemmap optimization, a 1 MiB printk buffer, caller metadata and dynamic-debug support; transparent huge pages use MADVISE.
- `STU` (`CONFIG_MULIOS_STU`): laptop and runtime power-management drivers, PCIe ASPM power-save default, `schedutil`, 300 Hz tick.
- `PRV` (`CONFIG_MULIOS_PRV`): strict MShield read policy and additional kernel hardening.
- `SERV` (`CONFIG_MULIOS_SERV`): NUMA, KVM/vhost, network scaling, and a 250 Hz tick.

All seven editions share broad device drivers and `CONFIG_SECURITY_MSHIELD=y`. The Kconfig choice presents one edition; `mulios-kernel.py` validates saved configs before Kconfig normalization and rejects conflicting or missing selections.

## MShield integration

The generic `PKGBUILD` integrates the vendored MShield snapshot during the package's `prepare()` phase. Profile scripts copy this snapshot into their isolated build workspaces, so generic, game, code, AI, study, privacy and server profile builds use the same source without cross-repository authentication. The standalone `PKGBUILD.game` recipe is updated as well.

Generic, Game, Code, AI, Study, and Server select `ptrace_scope=1` and `ptrace_read_scope=0`: ptrace attach is restricted to descendants or callers with `CAP_SYS_PTRACE` in the target user namespace, while read-mode checks receive no additional MShield restriction for compatibility. PRV selects `ptrace_scope=1` and `ptrace_read_scope=1`, which also restricts MShield-governed process reads. This can disrupt process monitors and applications that inspect unrelated processes. These controls do not remove baseline Linux ptrace checks or policy from other active LSMs.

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

GAM and AI select the performance CPUFreq governor by default where the generic governor layer is used; Intel P-state can apply its own policy. Runtime policy and hardware control actual frequencies. Native CPU code generation is disabled to keep installed kernels portable across supported x86_64 CPUs. AI transparent huge pages use MADVISE, so software opts in where workload measurements support it. AI also enables HugeTLB vmemmap optimization, which saves metadata memory for hugepage pools but can add overhead when pages are returned to the buddy allocator. AI diagnostic metadata and dynamic-debug support are compiled in; diagnostic call sites stay quiet unless enabled at runtime.

Tracing and dynamic-debug call sites are disabled in Generic, Game, Study, PRV, and SERV defaults to reduce instrumentation and image overhead. Code keeps its development diagnostics. Additional logging and tracing are opt-in in custom configs.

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
