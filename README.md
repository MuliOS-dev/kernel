# MuliOS Kernel

MuliOS builds one universal Linux kernel and applies workload profiles at runtime.

**Platform:** x86_64 · **Packaging:** Arch Linux PKGBUILD / makepkg

## One kernel, seven profiles

All profiles use the same kernel binary and module set. The schema target and
kernel baseline are Linux `7.3.10` with the MuliOS release suffix, so
`make kernelrelease` reports `7.3.10-MULIOS`. Profile definitions and validated
key ranges live in [`profile-schema.json`](profile-schema.json) (state schema
version 1). Profiles define objectives, priorities, constraints, and expected
outcomes; every expected outcome stays `unverified` until measured on target
hardware. Values are policy choices, not benchmarked performance claims.

| Profile | Purpose |
| --- | --- |
| Gaming | Latency-sensitive desktop and gaming workloads |
| Code | Development, compilation, containers, and virtual machines |
| AI | AI training, inference, and compute workloads |
| Study | Study, browsing, and laptop power efficiency |
| Privacy | Restrictive kernel information and ptrace defaults |
| Casual | Balanced everyday desktop use |
| Custom | User-defined supported runtime settings |

Build once on Arch Linux with `makepkg -s`. The packages are `linux-mulios`, `linux-mulios-headers`, and `linux-mulios-profiles`. Do not run makepkg as root.

After installation:

```bash
sudo mulios-profile apply gaming
sudo systemctl enable --now mulios-profile.service
```

The service runs `mulios-profile apply --boot`, which reapplies the saved active
profile. With no saved state, `--boot` applies `casual`. Preview changes with
`mulios-profile apply gaming --dry-run` or `mulios-profile diff gaming`.
`mulios-profile apply casual` checks availability first and skips unsupported
kernel knobs with a warning.

### Runtime keys

The engine supports these validated keys (see `profile-schema.json` for
ranges, defaults, rationale, and required kernel symbols):

- Sysctl: `vm.swappiness`, `vm.dirty_background_ratio`, `vm.dirty_ratio`,
  `vm.vfs_cache_pressure`, `vm.max_map_count`, `vm.compaction_proactiveness`,
  `net.core.busy_poll`, `kernel.dmesg_restrict`, `kernel.kptr_restrict`,
  `kernel.perf_event_paranoid`, `kernel.yama.ptrace_scope`, and
  `kernel.split_lock_mitigate`.
- Sysfs: `cpu.epp` (`energy_performance_preference`), `pcie.aspm`
  (`pcie_aspm/parameters/policy`), and `zswap.enabled`.

`kernel.split_lock_mitigate` stays at the safe default `1` in all presets and is
available only to custom profiles because `0` can hide unstable or slow legacy
code.

Runtime sysfs keys are applied through sysfs and are not written to the sysctl
file. If a CPU does not advertise the requested energy-performance preference,
the key is reported as unavailable and skipped. A key whose required kernel
symbol is disabled in the detected kernel configuration is also marked
unavailable and never applied. MuliOS does not change kernel configuration at
runtime.

### Hardware detection and capability matrix

`mulios-profile hardware [--json]` reads CPU vendor, model, topology, SMT,
cache, NUMA, cpufreq driver, governors, EPP preferences, and boost interfaces;
GPU vendor, model, driver, power controls, runtime utilization, and render nodes
for AMD, Intel, and NVIDIA where the driver exposes them; memory totals, swap,
PSI, zswap/zram, and NUMA nodes; block device type, scheduler, and queue
settings; and kernel release, config symbols, cgroup controllers, LSM list, PSI,
and the sched_ext runtime interface. Missing interfaces are reported as unknown
or unsupported, not guessed from vendor names.

`mulios-profile capabilities [--json]` reports one row per managed key with
`owner` (`mulios-profile`), `effective_owner`, `supported`, `state`
(`available_inactive`, `active`, `failed`, or `unsupported`), requested and
observed values, verification, and kernel requirements. A requirement is
`unknown` when no kernel config is available. External sysctl files and power
daemons (`power-profiles-daemon`, `tuned`, `tlp`, `auto-cpufreq`) appear as
effective owners so conflicts are visible instead of silently fought.

`mulios-profile status --json` includes `hardware`, `capabilities`,
`verification`, and `recovery` alongside the existing state fields. `preview`
and `describe --json` expose the declarative profile metadata.

### Package and service manifests

Profiles also define repo packages, explicitly marked AUR packages, system
services, and optional groups in `profile-schema.json`:

| Profile | Repo packages | AUR (manual) | Services | Optional groups |
| --- | --- | --- | --- | --- |
| Gaming | `steam`, `gamemode`, `mangohud`, `lutris`, `wine`, `vulkan-tools` | `protonup-qt` | none | `streaming`, `32bit`, `sched_ext` |
| Code | `base-devel`, `git`, `docker` | none | `docker.service` | `containers`, `sched_ext` |
| AI | `python`, `python-pip`, `python-virtualenv`, `python-numpy` | none | none | `amd`, `nvidia`, `jupyter`, `sched_ext` |
| Study | `libreoffice-fresh`, `zotero` | none | none | `sched_ext` |
| Privacy | `firewalld`, `dnscrypt-proxy` | none | `firewalld.service`, `dnscrypt-proxy.service` | `tor` |
| Casual | none | none | none | `sched_ext` |
| Custom | none | none | none | none |

`apply` prints the package and service plan. Repo packages are installed with
`pacman -S --needed --noconfirm`; AUR packages are never installed automatically
and are listed for manual installation. Optional groups are selected with
`--group NAME` (or `--group all`). If pacman is missing or fails, `apply` prints
a warning and still applies the runtime settings and exits with status 0, so an
offline profile switch is not blocked. Packages from a previous profile are
never removed. Services from the previous profile are disabled and the new
profile services are enabled with `systemctl` when `apply` is called explicitly.

`--no-packages`, `--no-services`, and `--no-scheduler` skip those steps.
`apply --boot` (the systemd service path) skips package installation and
service changes; it still reapplies the profile scheduler selection
best-effort through `scxctl` when `sched_ext` tooling is installed, and keeps
the confirmed scheduler separate from the profile target when switching is
unavailable. The installer does not apply the profile on the live ISO: it
writes target `/etc/mulios-profile/active.json` with the selected profile and
`pending: true` (`source: installer`), excludes live profile state and the live
managed sysctl file from the copy, and enables `mulios-profile.service` in the
target. On first boot the service runs `apply --boot`, which captures the
baseline on the installed system before applying runtime settings. The
installer installs repo packages inside the target chroot after copy when the
network is available; offline installs log a clear message with the command to
run after first boot. Package and service steps record pending actions on
failure instead of silently pretending they completed.

Gaming does not enable `gamemoded.service` system-wide: the gamemode package
ships a user unit that is D-Bus activated on demand. Privacy installs and
enables firewalld and dnscrypt-proxy, but does not overwrite existing DNS
resolver configuration or firewall rules.

Use `mulios-profile preview <profile> [--json] [--group NAME]` for a read-only
plan (settings changes, packages, services, scheduler, cost note, warnings, and
removal policy) and `mulios-profile status --json` for machine-readable state.
`mulios-profile hardware [--json]`, `mulios-profile capabilities [--json]`, and
`mulios-profile recover [--json]` expose detection, policy ownership, and crash
recovery.

### sched_ext scheduler and GameMode hooks

Profiles select an optional sched_ext scheduler in `profile-schema.json`:

| Profile | Scheduler | `scxctl` command |
| --- | --- | --- |
| Gaming | `scx_lavd` | `scxctl switch --sched lavd --mode gaming` |
| Code, AI, Study, Casual | `scx_bpfland` | `scxctl switch --sched bpfland --mode auto` |
| Privacy, Custom | kernel default (EEVDF) | `scxctl stop` when leaving a scheduler profile |

`apply` records the confirmed scheduler in `active.json` (`scheduler`) and the
profile target separately (`scheduler_target`), and calls `scxctl` through
`scx_loader` D-Bus (best-effort enabling `scx_loader.service` when available).
The optional group `sched_ext` installs `scx-scheds` and `scx-tools`; select it
with `--group sched_ext` (or `--group all`). If `scxctl` is not installed, the
switch fails, or the service is unavailable, the engine prints a warning, keeps
the profile runtime settings, and leaves or returns to the kernel default EEVDF
scheduler; an explicit switch failure attempts `scxctl stop`. `mulios-profile
reset` stops an active sched_ext scheduler. Scheduler switching never compiles a
kernel module and does not change kernel configuration. On 7.3.10,
`CONFIG_SCHED_CLASS_EXT` requires `CONFIG_DEBUG_INFO_BTF=y`; the MuliOS config
enables both. When the detected kernel config disables sched_ext or BTF, the
capability report shows `unsupported`, the `scxctl` switch is skipped with a
warning, and the kernel default EEVDF stays active.

Gaming installs `/usr/share/gamemode/gamemode.ini` with `[custom]` `start` and
`end` hooks that call `/usr/lib/mulios/gamemode-hook start|end` with
`script_timeout=10`. There is no process watcher. The hook runs as the gaming
user, calls `mulios-profile gamemode-hook`, and uses `scxctl` best-effort: the
start hook requests the gaming scheduler (`scx_lavd`), and the end hook restores
the active profile scheduler. `scxctl` may require polkit authorization; if it
fails, the hook exits successfully and the kernel scheduler is unchanged. Users
can override the packaged file in `/etc/gamemode.ini` or
`~/.config/gamemode.ini`, which the `gamemode` package merges.

**Status: UNTESTED on target hardware.** Unit tests use a fake `scxctl` and cover
commands, persistence, fallback warnings, reset, hook actions, config contents,
and hook script wrapping. No boot or real GameMode session has been run yet with
sched_ext schedulers.

### State, baseline, and recovery

State is stored under `/etc/mulios-profile/`:

- `active.json`: active profile, applied keys, persistent baseline restorations,
  confirmed scheduler and target scheduler, selected optional groups, pending
  first-boot state, pending package/service actions, state source, and kernel
  release.
- `baseline.json`: runtime values captured before the first apply, with
  provenance (`source`, `sources`, `kernel_release`, `captured_at`).
- `custom.json`: validated custom profile values.

`apply` writes only the current profile keys (plus persistent non-default
baseline restorations) to `/etc/sysctl.d/90-mulios-profile.conf`. Switching
profiles restores keys that the previous profile changed. The baseline never
captures values written by MuliOS: managed keys fall back to schema defaults
when provenance is not trustworthy. After a kernel release change, the next
apply re-captures the baseline and carries trusted previous baseline values.
The installer never writes a baseline: it writes pending target state, and the
first-boot service captures the baseline from the installed system. Sysfs
baseline paths are validated against the schema and must stay under `/sys`.

Apply and reset use a persistent transaction journal
(`/etc/mulios-profile/transaction.json`). Before changing anything the engine
snapshots state files and affected runtime keys. `apply` reads back every
changed setting and compares it with the requested value before committing
`active.json`; a mismatch fails the transaction and restores the snapshot. On
failure the engine restores runtime state, state files, and the previous
scheduler; if rollback itself fails, the journal stays in place and the error
asks for `mulios-profile recover`. A crash or power loss leaves the journal:
the next root engine command, or `mulios-profile recover`, rolls back an
uncommitted transaction and finalizes a transaction whose committed
`active.json` checksum matches. Journal file paths and sysfs snapshot paths are
validated against an allowlist before recovery writes anything.

`reset` restores only keys recorded in the active profile's `applied`/`restore`
state and removes the managed sysctl file; it preserves unrelated administrator
settings and is idempotent when no profile is active. `import` validates
required `active`, `baseline`, and `custom` fields and rolls back state files
and runtime on an exception; crash recovery for an interrupted `import` is not
journaled yet.

Legacy v0 state files are migrated in place and kept as `*.v0.bak`. A legacy
MUpdate state file at `/var/lib/mupdate/profiles/active` is recognized as
pending `legacy-mupdate` state and migrated on the next apply. Existing
installs can inspect and manage state without root:

```bash
mulios-profile doctor
mulios-profile diff ai
mulios-profile diff ai --json
mulios-profile export > profile-state.json
sudo mulios-profile import profile-state.json --dry-run
sudo mulios-profile import profile-state.json
sudo mulios-profile reset
```

`reset` restores baseline runtime values and removes the managed sysctl file;
`doctor` reports missing kernel symbols, unavailable keys, conflicting sysctl
files, tuned/gamemode configuration, the profile service state, recovery state,
and MShield/LSM status. `doctor` requires no root access. `diff --json` returns
structured changes with key, before, after, unit, kind, and description.
`status` reports live verification drift when a managed runtime value no longer
matches `active.json`.

### Benchmarking

`mulios-benchmark` ships in the profiles package. `mulios-benchmark detect
[--json]` lists optional tools (`sysbench`, `stress-ng`, `fio`, `cyclictest`,
`perf`, `turbostat`, `powertop`, `sensors`, `cpupower`, `nvidia-smi`,
`rocm-smi`) and available probes. `sudo mulios-benchmark compare <profile>
--runs 5 --metrics cpu,memory,wakeup,idle,io,psi --min-effect-percent 1
--output report.json --json` repeats three conditions in each run: default
baseline, profile applied (runtime settings only; packages, services, and
scheduler are not changed), then profile disabled again. It restores the
previous active profile in a `finally` block.

The framework uses installed tools where it can and built-in standard-library
probes otherwise. Reports keep raw observations and give mean, median, standard
deviation, 95% t confidence intervals, Welch difference intervals, stale-baseline
drift checks, and a classification (`improvement`, `regression`,
`no_meaningful_change`, or `unverified`). A meaningful drift between the two
baseline phases marks the result `unverified`. One run never proves a claim, and
no FPS, frame-time, GPU, or power claims are fabricated. Built-in probes cover
CPU throughput, memory copy throughput, pipe wake-up latency, temporary-file
I/O throughput, system CPU busy percentage, used RAM, and PSI. FPS, 1% lows,
frame-time variance, GPU throughput, power, and thermal metrics need appropriate
external tools and target hardware; they remain unverified.

Custom runtime settings:

```bash
sudo mulios-profile custom --set vm.swappiness=25 --set vm.dirty_ratio=20
sudo mulios-profile custom --set kernel.split_lock_mitigate=0
sudo mulios-profile custom --unset kernel.split_lock_mitigate
sudo mulios-profile apply custom
```

`custom` settings are validated against the schema; invalid keys, values, or
ranges exit with status 2.

The profile engine changes validated runtime sysctl and sysfs parameters only.
Linux Kconfig `y/m/n` options are compile-time settings and cannot change in a
running kernel. MuliOS Settings reads the installed Kconfig definitions,
validates a separate saved configuration with Kconfiglib, and builds this same
universal kernel package. It preserves MShield and shared hardware support and
does not reboot automatically.

MShield remains integrated in the universal kernel. The vendored snapshot is
reviewed in [`vendor/mshield/AUDIT.md`](vendor/mshield/AUDIT.md), with
[threat model](vendor/mshield/docs/THREAT_MODEL.md) and
[testing notes](vendor/mshield/docs/TESTING.md). The compiled policy comes from
`vendor/mshield/policies/default.conf` (`ptrace_scope=1`,
`ptrace_read_scope=0`); there is no per-edition or PRV compiled policy and
runtime profiles cannot lower the floor. Boot parameters may raise scopes, and
requests below the compiled floor are ignored and logged. `mulios-profile
doctor` parses compiled-floor, effective, and ignored-request log lines and
reports the precedence rule; boot arguments or compile-time config alone are not
proof of effective policy.

Privacy applies additional runtime restrictions where supported; this is not a
substitute for a full MAC policy or security audit. SELinux is compiled in the
kernel configuration but is not selected by `CONFIG_LSM`, and MuliOS ships no
SELinux policy; do not treat SELinux as integrated. MShield runtime policy and
boot behavior are **UNTESTED on target hardware**: the 7.3.10 source and
configuration are validated, but no boot on target hardware has been run. After
installation, verify `/sys/kernel/security/lsm` and `mulios-profile doctor` on
target hardware, and use `tests/qemu-mshield-smoke.sh` (see its header and the
vendored testing notes) for a QEMU smoke test. Hardware-dependent features
(GPU controls across vendors, CPU frequency/EPP drivers, sched_ext schedulers,
thermal and power telemetry) and every profile performance claim remain
unverified until benchmarked and tested on target hardware.

## NVIDIA and external kernel modules

The kernel package installs its matching `linux-mulios-headers` package as a required dependency. This keeps the exact build tree and `Module.symvers` available at `/usr/lib/modules/$(uname -r)/build`, so DKMS drivers such as NVIDIA's `nvidia-open-dkms` can compile against the running MuliOS kernel after driver installation.

NVIDIA's kernel modules are out-of-tree DKMS modules; they are not built into the Linux kernel itself. Install the matching NVIDIA userspace/DKMS packages separately. The open kernel-module flavor supports Turing and newer GPUs; older GPUs require a compatible proprietary legacy driver branch.
