#!/usr/bin/env python3
"""Validate MuliOS kernel edition configs and install release identity support."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

EDITIONS = {
    "gen": ("CONFIG_MULIOS_GEN", "GEN"),
    "game": ("CONFIG_MULIOS_GAME", "GAM"),
    "code": ("CONFIG_MULIOS_CODE", "COD"),
    "ai": ("CONFIG_MULIOS_AI", "AI"),
    "study": ("CONFIG_MULIOS_STU", "STU"),
    "privacy": ("CONFIG_MULIOS_PRV", "PRI"),
    "server": ("CONFIG_MULIOS_SERV", "SRV"),
}
SYMBOLS = tuple(value[0] for value in EDITIONS.values())
COMMON_REQUIRED = (
    "CONFIG_PCI",
    "CONFIG_USB",
    "CONFIG_NET",
    "CONFIG_BLOCK",
    "CONFIG_SCSI",
    "CONFIG_DRM",
    "CONFIG_EXT4_FS",
    "CONFIG_BTRFS_FS",
)
COMMON_MODULE_SUPPORT = (
    "CONFIG_DRM_AMDGPU",
    "CONFIG_DRM_I915",
    "CONFIG_DRM_NOUVEAU",
    "CONFIG_BT",
    "CONFIG_WLAN",
    "CONFIG_SND",
    "CONFIG_SATA_AHCI",
    "CONFIG_NVME_CORE",
    "CONFIG_USB_STORAGE",
    "CONFIG_VFAT_FS",
    "CONFIG_XFS_FS",
    "CONFIG_F2FS_FS",
)
PROFILE_REQUIRED = {
    "gen": ("CONFIG_HZ=300", "CONFIG_CPU_FREQ_DEFAULT_GOV_SCHEDUTIL=y"),
    "game": ("CONFIG_HZ=1000", "CONFIG_CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y", "# CONFIG_KPROBES is not set", "# CONFIG_TRACING is not set"),
    "code": ("CONFIG_DEBUG_INFO=y", "CONFIG_KVM=m", "CONFIG_VHOST_NET=m", "CONFIG_BPF_SYSCALL=y", "CONFIG_CGROUPS=y", "CONFIG_NAMESPACES=y"),
    "ai": ("CONFIG_HZ=300", "CONFIG_CPU_FREQ_DEFAULT_GOV_PERFORMANCE=y", "CONFIG_NUMA=y", "CONFIG_HUGETLBFS=y", "CONFIG_TRANSPARENT_HUGEPAGE_MADVISE=y", "CONFIG_HUGETLB_PAGE_OPTIMIZE_VMEMMAP_DEFAULT_ON=y", "CONFIG_LOG_BUF_SHIFT=20", "CONFIG_PRINTK_CALLER=y", "CONFIG_DYNAMIC_DEBUG=y"),
    "study": ("CONFIG_HZ=300", "CONFIG_CPU_FREQ_DEFAULT_GOV_SCHEDUTIL=y", "CONFIG_PCIEASPM_POWERSAVE=y"),
    "server": ("CONFIG_HZ=250", "CONFIG_PREEMPT_NONE=y", "CONFIG_NUMA=y", "CONFIG_KVM=m", "CONFIG_VHOST_NET=m", "CONFIG_CGROUPS=y", "CONFIG_NAMESPACES=y"),
}
PRIVACY_REQUIRED = {
    "CONFIG_INIT_ON_FREE_DEFAULT_ON=y",
    "CONFIG_ZERO_CALL_USED_REGS=used-gpr",
    "CONFIG_DEBUG_FS_ALLOW_NONE=y",
    "# CONFIG_PROC_KCORE is not set",
    "# CONFIG_KEXEC is not set",
    "# CONFIG_KEXEC_FILE is not set",
    "# CONFIG_KEXEC_HANDOVER is not set",
    "# CONFIG_KEXEC_HANDOVER_DEBUGFS is not set",
    "# CONFIG_CRASH_DUMP is not set",
    "# CONFIG_LIVEUPDATE is not set",
    "# CONFIG_LIVEUPDATE_MEMFD is not set",
    "# CONFIG_HIBERNATION is not set",
    "# CONFIG_PROC_VMCORE is not set",
    "# CONFIG_PROC_VMCORE_DEVICE_DUMP is not set",
    "# CONFIG_DEBUG_FS_ALLOW_ALL is not set",
}
KCONFIG_SOURCE = 'source "kernel/mulios/Kconfig"'
RELEASE_BRANCH = r'''# MuliOS release identity: upstream version remains available in package metadata.
if [ -f include/config/auto.conf ]; then
    mulios_edition=
    for pair in CONFIG_MULIOS_GEN:GEN CONFIG_MULIOS_GAME:GAM \
        CONFIG_MULIOS_CODE:COD CONFIG_MULIOS_AI:AI \
        CONFIG_MULIOS_STU:STU CONFIG_MULIOS_PRV:PRI \
        CONFIG_MULIOS_SERV:SRV; do
        symbol=${pair%%:*}
        suffix=${pair#*:}
        if grep -q "^${symbol}=y$" include/config/auto.conf; then
            if [ -n "$mulios_edition" ]; then
                echo "setlocalversion: conflicting MuliOS editions" >&2
                exit 1
            fi
            mulios_edition=$suffix
        fi
    done
    if [ -n "$mulios_edition" ]; then
        if [ -n "${SOURCE_DATE_EPOCH:-}" ]; then
            release_date=$(date -u -d "@${SOURCE_DATE_EPOCH}" +%y.%m)
        else
            release_date=$(date -u +%y.%m)
        fi
        if [ -z "${KERNELVERSION:-}" ]; then
            echo "setlocalversion: KERNELVERSION is empty; cannot build a MuliOS release" >&2
            exit 1
        fi
        printf -- '%s-M%s-%s\n' "$KERNELVERSION" "$release_date" "$mulios_edition"
        exit 0
    fi
fi
'''


class ConfigError(ValueError):
    pass


def parse_config(path: Path) -> list[str]:
    if not path.is_file():
        raise ConfigError(f"kernel config not found: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    for symbol in SYMBOLS:
        matches = [line for line in lines if line.startswith(symbol + "=") or line == f"# {symbol} is not set"]
        if len(matches) > 1:
            raise ConfigError(f"duplicate {symbol} entries in {path}")
    return lines


def selected_editions(lines: list[str]) -> list[tuple[str, str]]:
    selected = []
    for name, (symbol, suffix) in EDITIONS.items():
        if f"{symbol}=y" in lines:
            selected.append((name, suffix))
    return selected


def validate_config(path: Path, expected: str | None) -> str:
    lines = parse_config(path)
    selected = selected_editions(lines)
    if len(selected) > 1:
        names = ", ".join(name for name, _ in selected)
        raise ConfigError(f"ERROR: Conflicting MuliOS Kernel. Conflicting editions: {names}.")
    if not selected:
        raise ConfigError("ERROR: No MuliOS kernel edition is selected.")
    name, _ = selected[0]
    if expected and name != expected:
        raise ConfigError(f"ERROR: Config selects {name}, but build requested {expected}.")
    for requirement in PROFILE_REQUIRED.get(name, ()):
        if requirement not in lines:
            raise ConfigError(f"ERROR: {name} profile is missing required optimization {requirement}.")
    if name == "privacy":
        missing = sorted(PRIVACY_REQUIRED.difference(lines))
        if missing:
            raise ConfigError(f"ERROR: PRV hardening is incomplete: {', '.join(missing)}.")
    mshield = [line for line in lines if line.startswith("CONFIG_SECURITY_MSHIELD=")]
    if mshield != ["CONFIG_SECURITY_MSHIELD=y"]:
        raise ConfigError("ERROR: CONFIG_SECURITY_MSHIELD=y is required for every MuliOS edition.")
    for symbol in COMMON_REQUIRED:
        if f"{symbol}=y" not in lines:
            raise ConfigError(f"ERROR: shared hardware/filesystem support {symbol}=y is required.")
    for symbol in COMMON_MODULE_SUPPORT:
        if f"{symbol}=y" not in lines and f"{symbol}=m" not in lines:
            raise ConfigError(f"ERROR: shared hardware/filesystem support {symbol} must be enabled.")
    if "# CONFIG_PROC_KCORE is not set" not in lines or "CONFIG_PROC_KCORE=y" in lines:
        raise ConfigError("ERROR: CONFIG_PROC_KCORE must remain disabled in every MuliOS edition.")
    lsm = [line for line in lines if line.startswith("CONFIG_LSM=")]
    if len(lsm) != 1 or not lsm[0].startswith('CONFIG_LSM="') or "mshield" not in lsm[0].split('"', 2)[1].split(","):
        raise ConfigError("ERROR: active CONFIG_LSM must include mshield.")
    return name


def configure_config(path: Path, edition: str) -> None:
    lines = parse_config(path)
    configured = any(
        line.startswith(symbol + "=") or line == f"# {symbol} is not set"
        for symbol in SYMBOLS
        for line in lines
    )
    selected = selected_editions(lines)
    if configured and len(selected) > 1:
        names = ", ".join(name for name, _ in selected)
        raise ConfigError(f"ERROR: Conflicting MuliOS Kernel. Conflicting editions: {names}.")
    if configured and not selected:
        raise ConfigError("ERROR: No MuliOS kernel edition is selected.")
    if selected and selected[0][0] != edition:
        raise ConfigError(f"ERROR: Config selects {selected[0][0]}, but build requested {edition}.")
    if selected:
        validate_config(path, edition)
    expected = EDITIONS[edition][0]
    output: list[str] = []
    seen: set[str] = set()
    for line in lines:
        found = next((symbol for symbol in SYMBOLS if line.startswith(symbol + "=") or line == f"# {symbol} is not set"), None)
        if found:
            if found in seen:
                continue
            seen.add(found)
            line = f"{found}=y" if found == expected else f"# {found} is not set"
        if line.startswith("CONFIG_LOCALVERSION="):
            line = 'CONFIG_LOCALVERSION="-MUniversal"'
        output.append(line)
    for symbol in SYMBOLS:
        if symbol not in seen:
            output.append(f"{symbol}=y" if symbol == expected else f"# {symbol} is not set")
    if not any(line.startswith("CONFIG_LOCALVERSION=") for line in output):
        output.append('CONFIG_LOCALVERSION="-MUniversal"')
    path.write_text("\n".join(output) + "\n", encoding="utf-8")


def install(kernel_src: Path, kconfig: Path) -> None:
    init_kconfig = kernel_src / "init/Kconfig"
    setlocalversion = kernel_src / "scripts/setlocalversion"
    target = kernel_src / "kernel/mulios/Kconfig"
    for path in (init_kconfig, setlocalversion, kconfig):
        if not path.is_file():
            raise ConfigError(f"required kernel integration file is missing: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(kconfig.read_text(encoding="utf-8"), encoding="utf-8")
    init_text = init_kconfig.read_text(encoding="utf-8")
    if init_text.count(KCONFIG_SOURCE) > 1:
        raise ConfigError(f"duplicate MuliOS Kconfig source in {init_kconfig}")
    if KCONFIG_SOURCE not in init_text:
        init_kconfig.write_text(init_text.rstrip() + "\n\n" + KCONFIG_SOURCE + "\n", encoding="utf-8")
    version_text = setlocalversion.read_text(encoding="utf-8")
    if version_text.count('echo "${KERNELVERSION}${file_localversion}${config_localversion}${LOCALVERSION}${scm_version}"') != 1:
        if "MuliOS release identity" in version_text:
            return
        raise ConfigError(f"cannot find unique upstream release output in {setlocalversion}")
    version_text = version_text.replace(
        'echo "${KERNELVERSION}${file_localversion}${config_localversion}${LOCALVERSION}${scm_version}"',
        RELEASE_BRANCH + '\necho "${KERNELVERSION}${file_localversion}${config_localversion}${LOCALVERSION}${scm_version}"',
        1,
    )
    setlocalversion.write_text(version_text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ip = sub.add_parser("install")
    ip.add_argument("--kernel-src", type=Path, required=True)
    ip.add_argument("--kconfig", type=Path, required=True)
    cp = sub.add_parser("configure")
    cp.add_argument("--config", type=Path, required=True)
    cp.add_argument("--edition", choices=EDITIONS, required=True)
    vp = sub.add_parser("validate")
    vp.add_argument("--config", type=Path, required=True)
    vp.add_argument("--edition", choices=EDITIONS)
    args = parser.parse_args()
    try:
        if args.command == "install":
            install(args.kernel_src, args.kconfig)
            print(f"Installed MuliOS edition Kconfig and release identity in {args.kernel_src}")
        elif args.command == "configure":
            configure_config(args.config, args.edition)
            validate_config(args.config, args.edition)
            print(f"Selected MuliOS {args.edition} edition in {args.config}")
        else:
            edition = validate_config(args.config, args.edition)
            print(f"Valid MuliOS {edition} configuration: {args.config}")
    except (ConfigError, OSError, UnicodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
