# MuliOS Kernel

MuliOS Kernel provides profile-specific Linux kernel configurations and Arch Linux package build scripts for MuliOS. The goal is to offer different kernel configuration starting points for different workloads while retaining a common upstream-based kernel source.

**Platform:** x86_64  
**Packaging:** Arch Linux `PKGBUILD` / `makepkg`  
**Kernel base:** Linux with Arch Linux packaging and patch integration

## Kernel profiles

| Profile | Intended use | Configuration focus |
| --- | --- | --- |
| **Generic** | Everyday desktop use and broad compatibility | Balanced defaults and general hardware support |
| **Game** | Gaming and latency-sensitive desktop workloads | Native-CPU code generation, performance CPU governor, low-latency scheduling, selected tracing/debug instrumentation disabled |
| **Code** | Software development and debugging | Enables kernel debug information for diagnostics |
| **AI** | AI and compute-oriented workloads | Native-CPU code generation, performance CPU governor, huge-page defaults, timestamped/caller-tagged kernel logs with a 1 MiB buffer |
| **Study** | Study, browsing, and everyday productivity | Balanced interactive and power-aware settings |
| **Privacy** | Systems prioritizing kernel hardening | Enables selected kernel hardening options; userspace privacy requires separate configuration |
| **Server** | Server workloads | Server-oriented configuration, including a lower scheduler tick rate |

Profiles are configuration starting points, not performance guarantees. Actual results depend on hardware, drivers, workload, userspace configuration, and kernel version.

## Repository layout

```text
.
├── PKGBUILD                 # Generic kernel package recipe
├── PKGBUILD.game            # Game profile package recipe
├── config.x86_64            # Base x86_64 kernel configuration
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

The profile configuration files are full kernel configurations derived from the repository's base configuration. The default active LSM list is `landlock,lockdown,yama,mshield,integrity,bpf`; MShield is enabled in every shipping profile, while the default major security mode remains DAC. SELinux, AppArmor, Smack, and TOMOYO are compiled where configured but are not selected by the default `CONFIG_LSM` list. LoadPin and IPE are also compiled/configured in these profiles but are intentionally not selected until their impact is validated in a booted system. In particular, `CONFIG_SECURITY_LOADPIN_ENFORCE=y` does not make LoadPin active when `loadpin` is absent from `CONFIG_LSM`, and IPE needs an active LSM entry and a suitable policy for policy-based enforcement. SELinux must not be made the default until MuliOS includes and loads a suitable SELinux policy. The kernel's `make olddefconfig` step may normalize options that are unavailable or renamed in the selected kernel source. Always inspect the final `.config` and `/sys/kernel/security/lsm`; a compiled-in LSM is not necessarily active.

## Requirements

Build on a supported Arch Linux x86_64 environment. Install the build tools and dependencies required by the package recipe. At minimum, you will need Git and the Arch packaging toolchain, including `base-devel`; the PKGBUILD declares the kernel's additional build dependencies.

Do not run `makepkg` or the profile build scripts as root. Use a regular build user with write access to the checkout and output directories.

## MShield security integration

MShield is enabled in the base generic and game presets and every profile configuration via `CONFIG_SECURITY_MSHIELD=y` and the active `mshield` entry in `CONFIG_LSM`. The generic kernel package recipe and standalone game recipe also integrate a pinned vendored MShield snapshot during `prepare()`. Profile build scripts copy that snapshot into each isolated workspace, so builds do not require access to the private MShield repository. The package recipes verify that MShield remains enabled after `make olddefconfig` normalizes the configuration.

The pinned MShield default policy adds descendant-aware ptrace attach restrictions while leaving `PTRACE_MODE_READ` checks unchanged for compatibility. MShield is an experimental, narrow LSM, not a replacement for SELinux or a general MAC policy engine. It is not independently audited; test the built kernel in a disposable VM and keep a known-good kernel.

MShield policy can disrupt debuggers and process monitoring when stricter read scopes are selected. Kernel builds should not silently activate SELinux, AppArmor, or other major LSMs as a side effect. At runtime, verify `cat /sys/kernel/security/lsm` and the MShield initialization log rather than inferring enforcement from the compiled config alone.

The vendored snapshot is recorded in `vendor/mshield/README.md`. Update it deliberately from an audited upstream MShield commit, and keep the integration tests and package recipes in sync. The Privacy build selects MShield's `hardened.conf` policy (attach scope 1, read scope 1); the other six profiles use `default.conf` (attach scope 1, read scope 0). Read scope 1 can restrict process monitors and applications that inspect unrelated processes.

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

For example, Generic profile packages are emitted under `build/out/generic/`. The precise package names and versions are determined by the PKGBUILD and profile script.

Builds download and compile a full Linux kernel and can take substantial time, disk space, and memory. Keep the build environment up to date and ensure sufficient free storage before starting.

Game and AI profiles request the highest frequency supported by the CPUFreq policy and use `CONFIG_X86_NATIVE_CPU` for CPU-specific code generation. This raises power draw and heat; firmware, cooling, and thermal limits still govern sustained clocks. Native-CPU builds can fail to boot on older/different processors, so build these profiles on the machine that will run them. The setting targets that CPU's instruction set; it does not overclock it. AI enables timestamped, caller-tagged printk records and a larger log ring buffer by default. Other additional logging/tracing options are available through custom profiles and stay disabled in the normal profiles, except for Code's development diagnostics. See [build/README.md](build/README.md#custom-profiles-from-the-shell) for shell-based config editing and custom builds.

## Privacy profile hardening

The Privacy profile currently requests the following kernel options:

- `CONFIG_INIT_ON_FREE_DEFAULT_ON=y`: initialize freed memory by default.
- `CONFIG_ZERO_CALL_USED_REGS=used-gpr`: clear used general-purpose registers on supported function returns.
- `CONFIG_PROC_KCORE` disabled: do not expose the kernel core image through `/proc/kcore`.
- `CONFIG_KEXEC` and `CONFIG_KEXEC_FILE` disabled: prevent both kexec system calls from replacing the running kernel without a reboot.
- `CONFIG_CRASH_DUMP`, `/proc/vmcore`, and kexec handover disabled: remove crash-dump and live-update paths that expose or preserve kernel memory. This reduces post-crash diagnostics and live-update functionality.
- `CONFIG_HIBERNATION` disabled: avoid writing a hibernation image containing system memory to persistent storage.
- `CONFIG_DEBUG_FS_ALLOW_ALL` disabled and `CONFIG_DEBUG_FS_ALLOW_NONE=y`: restrict debugfs exposure according to the selected kernel's implementation.

All seven shipping profiles disable `CONFIG_PROC_KCORE`, reducing exposure of the kernel memory image even on profiles that retain other debugging facilities.

Kernel Kconfig may normalize or reject options that are not available in the selected source tree. Inspect the final build configuration and verify the behavior on a booted test system before distributing a kernel. These options do not replace userspace security controls or a broader privacy review.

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
