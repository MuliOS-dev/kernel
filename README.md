# MuliOS Kernel

MuliOS Kernel provides profile-specific Linux kernel configurations and Arch Linux package build scripts for MuliOS. The goal is to offer different kernel configuration starting points for different workloads while retaining a common upstream-based kernel source.

**Platform:** x86_64  
**Packaging:** Arch Linux `PKGBUILD` / `makepkg`  
**Kernel base:** Linux with Arch Linux packaging and patch integration

## Kernel editions and release identity

MuliOS release IDs retain the upstream Linux version and use `-MYY.MM-SUFFIX`. The upstream Linux version is retained in the kernel release. The year and month are generated in UTC from `SOURCE_DATE_EPOCH` when supplied and otherwise from the release build date. The resulting `uname -r` and `/lib/modules` identity is `<upstream-version>-M<YY>.<MM>-<PROFILE>`, for example `7.2.3-M26.11-GEN`. The same value is recorded in `/usr/share/mulios-kernels/*.release`. The seven profile suffixes are `GEN`, `GAM`, `CODE`, `AI`, `STU`, `PRV`, and `SERV`.

The edition choice is defined in [Kconfig.mulios](Kconfig.mulios). Generic is the interactive Kconfig default; profile builds explicitly select their edition. Saved configs are validated before `olddefconfig`, since Kconfig choices may normalize conflicting values. The validator reports `ERROR: Conflicting MuliOS Kernel.` with the conflicting editions.

Package bases are `linux-mulios-gen`, `linux-mulios-gam`, `linux-mulios-code`, `linux-mulios-ai`, `linux-mulios-stu`, `linux-mulios-prv`, and `linux-mulios-serv`. Their `pkgver` remains upstream Linux for traceability. Each package writes its base to the installed module `pkgbase` file used by initramfs and boot-entry tooling.

## Kernel editions

| Profile | Intended use | Configuration focus |
| --- | --- | --- |
| **GEN** | Everyday desktop use and broad compatibility | Broad driver and filesystem support, balanced `schedutil`, 300 Hz tick |
| **GAM** | Gaming and latency-sensitive desktop workloads | 1000 Hz tick, performance CPUFreq default, responsive scheduling, broad GPU and peripheral support |
| **CODE** | Development, builds, and virtualization | Kernel debug information, KVM/vhost modules, BPF, cgroups, namespaces, and containers |
| **AI** | AI training, inference, and development | Performance CPUFreq default, NUMA, huge-page facilities, PCIe/DMA/GPU interfaces; THP stays opt-in |
| **STU** | Study, browsing, and laptops | `schedutil`, 300 Hz tick, PCIe ASPM power-save default, ACPI, Intel/AMD P-state and laptop power-management drivers |
| **PRV** | Systems prioritizing kernel hardening | Strict MShield read policy, restricted debugfs, disabled kexec/hibernation, memory initialization hardening |
| **SERV** | Server and infrastructure workloads | NUMA, KVM/vhost, networking scale support, 250 Hz tick, cgroups/namespaces and server storage |

Profiles are configuration starting points, not performance guarantees. Actual results depend on hardware, drivers, workload, userspace configuration, and kernel version.

## Repository layout

```text
.
├── PKGBUILD                 # GEN recipe and shared package logic
├── PKGBUILD.game            # Direct GAM recipe
├── Kconfig.mulios           # Mutually exclusive edition choice
├── mulios-kernel.py         # Config validation and Kconfig/release integration
├── profile-build.sh         # Shared profile build entry point
├── config.x86_64            # GEN x86_64 kernel configuration
├── build/
│   ├── README.md             # Profile build notes
│   ├── generic.sh            # Build Generic profile
│   ├── game.sh               # Build Game profile
│   ├── code.sh               # Build Code profile
│   ├── ai.sh                 # Build AI profile
│   ├── custom.sh             # Build a saved custom profile
│   ├── study.sh              # Build Study profile
│   ├── privacy.sh            # Build Privacy profile
│   ├── server.sh             # Build Server profile
│   └── configs/
│       ├── generic.config
│       ├── game.config
│       ├── code.config
│       ├── ai.config
│       ├── study.config
│       ├── privacy.config
│       └── server.config
└── LICENSE
```

The profile configs are full kernel configs derived from the base. Each selects one of `CONFIG_MULIOS_GEN`, `CONFIG_MULIOS_GAME`, `CONFIG_MULIOS_CODE`, `CONFIG_MULIOS_AI`, `CONFIG_MULIOS_STU`, `CONFIG_MULIOS_PRV`, or `CONFIG_MULIOS_SERV`. The validator also checks shared PCI, USB, networking, block/SCSI, DRM, ext4, and Btrfs support, keeps `/proc/kcore` disabled, and enforces the PRV hardening floor. All editions enable `CONFIG_SECURITY_MSHIELD=y` and include `mshield` in the default active LSM list `landlock,lockdown,yama,mshield,integrity,bpf`; the default major security mode remains DAC. Other compiled LSMs are not selected by default. Always inspect the final `.config` and `/sys/kernel/security/lsm`; a compiled-in LSM is not necessarily active.

## Requirements

Build on a supported Arch Linux x86_64 environment. Install the build tools and dependencies required by the package recipe. At minimum, you will need Git and the Arch packaging toolchain, including `base-devel`; the PKGBUILD declares the kernel's additional build dependencies.

Do not run `makepkg` or the profile build scripts as root. Use a regular build user with write access to the checkout and output directories.

## MShield security integration

MShield is enabled in all seven profile configurations with `CONFIG_SECURITY_MSHIELD=y` and an active `mshield` entry in `CONFIG_LSM`. The shared kernel package recipe and direct GAM recipe integrate the pinned vendored MShield snapshot during `prepare()`. Profile scripts copy that snapshot into each isolated workspace, so builds do not require access to the private MShield repository. The package recipes verify MShield after `make olddefconfig` normalizes the configuration.

The pinned MShield default policy adds descendant-aware ptrace attach restrictions while leaving `PTRACE_MODE_READ` checks unchanged for compatibility. MShield is an experimental, narrow LSM, not a replacement for SELinux or a general MAC policy engine. It is not independently audited; test the built kernel in a disposable VM and keep a known-good kernel.

MShield policy can disrupt debuggers and process monitoring when stricter read scopes are selected. Kernel builds should not silently activate SELinux, AppArmor, or other major LSMs as a side effect. At runtime, verify `cat /sys/kernel/security/lsm` and the MShield initialization log rather than inferring enforcement from the compiled config alone.

The vendored snapshot is recorded in `vendor/mshield/README.md`. Update it deliberately from an audited upstream MShield commit, and keep the integration tests and package recipes in sync. The PRV build selects MShield's `hardened.conf` policy (attach scope 1, read scope 1); the other six editions use `default.conf` (attach scope 1, read scope 0). Read scope 1 can restrict process monitors and applications that inspect unrelated processes.

## Getting the source

```bash
git clone https://github.com/MuliOS-dev/kernel.git
cd kernel
```

To update an existing checkout, first check for local modifications:

```bash
git status --short
```

If you have uncommitted work, commit it or stash it before pulling. For example, to temporarily save tracked and untracked changes:

```bash
git stash push -u -m "work before kernel update"
git pull --ff-only origin main
```

Restore the saved changes later with:

```bash
git stash pop
```

Review any conflicts before continuing. Do not discard local changes unless you are certain they are no longer needed.

## Building a profile

From the repository root, run the script for the profile you want:

```bash
./build/generic.sh
./build/game.sh
./build/code.sh
./build/ai.sh
./build/study.sh
./build/privacy.sh
./build/server.sh
```

Build one profile at a time. Each script prepares an isolated working directory, selects the profile configuration, adjusts the package metadata/configuration, and invokes `makepkg`. Generated packages are placed under:

```text
build/out/<profile>/
```

For example, GEN packages are emitted under `build/out/gen/`, and GAM packages under `build/out/gam/`. Package names use the lowercase suffixes shown above; the version field continues to show the upstream Linux version.

Builds download and compile a full Linux kernel and can take substantial time, disk space, and memory. Keep the build environment up to date and ensure sufficient free storage before starting.

GAM uses a 1000 Hz tick, performance CPUFreq default, and disables Kprobes/tracing instrumentation to lower overhead. AI selects the performance CPUFreq default, enables the Hugetlb vmemmap optimization default, increases the printk ring buffer to 1 MiB, and compiles dynamic debug and caller metadata while keeping transparent huge pages at MADVISE. HugeTLB vmemmap optimization can save memory for hugepage pools but adds work when optimized pages return to the buddy allocator; measure it with the intended model and allocation pattern. These are configuration differences, not measured benchmark results. Intel P-state can use its own performance policy instead of the generic governor; actual frequency remains subject to driver mode, userspace policy, firmware, cooling, and thermal limits. Native CPU code generation stays disabled so installed kernels remain portable. CODE retains kernel debug information and KVM/vhost support without forcing virtualization use. See [build/README.md](build/README.md#custom-profiles-from-the-shell) for custom profiles.

## Privacy profile hardening

The PRV profile currently requests the following kernel options:

- `CONFIG_INIT_ON_FREE_DEFAULT_ON=y`: initialize freed memory by default.
- `CONFIG_ZERO_CALL_USED_REGS=used-gpr`: clear used general-purpose registers on supported function returns.
- `CONFIG_PROC_KCORE` disabled: do not expose the kernel core image through `/proc/kcore`.
- `CONFIG_KEXEC` and `CONFIG_KEXEC_FILE` disabled: prevent both kexec system calls from replacing the running kernel without a reboot.
- `CONFIG_CRASH_DUMP`, `/proc/vmcore`, and kexec handover disabled: remove crash-dump and live-update paths that expose or preserve kernel memory. This reduces post-crash diagnostics and live-update functionality.
- `CONFIG_HIBERNATION` disabled: avoid writing a hibernation image containing system memory to persistent storage.
- `CONFIG_DEBUG_FS_ALLOW_ALL` disabled and `CONFIG_DEBUG_FS_ALLOW_NONE=y`: restrict debugfs exposure according to the selected kernel's implementation.

All seven shipping profiles disable `CONFIG_PROC_KCORE`, reducing exposure of the kernel memory image even on profiles that retain other debugging facilities.

Disabling kexec, crash dumps, hibernation, and debugfs removes useful recovery, diagnostics, suspend-to-disk, and developer tooling paths. PRV remains a usable desktop profile, but those functions are unavailable by design. The stronger MShield read scope can also affect process monitors and debuggers that inspect unrelated processes. STU enables the upstream PCIe ASPM powersave default; PCIe devices with firmware or hardware quirks may show latency or stability problems, so users can select the BIOS default in a custom config.

Kernel Kconfig may normalize or reject options that are not available in the selected source tree. Inspect the final build configuration and verify the behavior on a booted test system before distributing a kernel. These options do not replace userspace security controls or a broader privacy review.

## Configuration references

The profiles use upstream Kconfig interfaces and leave runtime tuning to userspace where hardware-specific policy is needed. References: [Kconfig choice semantics](https://docs.kernel.org/kbuild/kconfig-language.html), [CPUFreq and schedutil](https://docs.kernel.org/admin-guide/pm/cpufreq.html), [AMD P-State](https://docs.kernel.org/admin-guide/pm/amd-pstate.html), [runtime power management](https://docs.kernel.org/power/runtime_pm.html), [PCI power management](https://docs.kernel.org/power/pci.html), [transparent huge pages](https://docs.kernel.org/7.2/admin-guide/mm/transhuge.html), [HugeTLB pages and vmemmap optimization](https://docs.kernel.org/admin-guide/mm/hugetlbpage.html), and [network scaling (RSS/RPS/XPS)](https://docs.kernel.org/networking/scaling.html). Compiling network queue scaling does not configure CPU queue affinity automatically; this depends on device queues and runtime CPU/NUMA topology.

## Hardware and drivers

The kernel configurations enable a range of standard Linux hardware and graphics driver options, including modular support for Nouveau and AMD GPU drivers where configured. This does **not** guarantee support for every GPU, firmware combination, proprietary NVIDIA driver, or external kernel module.

Check the final kernel configuration, install required firmware, and test the target hardware. Before replacing a working kernel, keep a known-good kernel and a recovery path available.

## Testing checklist

Before using a profile as a daily driver or distributing packages, test at least:

- Successful package build and package installation
- Boot and initramfs generation
- Storage, networking, audio, and graphics
- Suspend/resume and power management on laptops
- GPU acceleration and any proprietary or out-of-tree modules you require
- The workloads the profile is intended to support
- Recovery by booting a known-good kernel

No benchmark or hardware compatibility result should be assumed from the profile name alone.

## Troubleshooting

### A pull fails because local changes exist

Git may refuse to pull when the working tree has unstaged changes. Start with:

```bash
git status --short
git diff
```

Commit changes you want to keep, or stash them before pulling. Avoid `git reset --hard` unless you intentionally want to discard local work.

### A build fails during dependency installation

Run the script as a regular user on Arch Linux and review the missing package or dependency reported by `makepkg`. The PKGBUILD is the source of truth for the declared build dependencies.

### A configuration option does not appear in the final build

The kernel's `make olddefconfig` can normalize configuration symbols. Review the build log and resulting `.config` to confirm which options survived. Do not assume an option is active merely because it appears in a profile source file.

## Contributing

Changes to kernel configuration should explain the intended workload or security outcome and identify the relevant Kconfig symbols. When practical, include build logs and hardware/workload test results. Keep profile claims measurable and avoid describing an option as a performance or security improvement without validation.

## Licensing

This repository contains Linux kernel sources or packaging material with their applicable upstream licensing terms. Review the repository's license files and the license notices associated with the relevant source files before redistribution.
