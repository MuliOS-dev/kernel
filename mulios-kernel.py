#!/usr/bin/env python3
"""Validate the single MuliOS universal kernel configuration."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

UNIVERSAL_SYMBOL = "CONFIG_MULIOS_UNIVERSAL"
LEGACY_SYMBOLS = (
    "CONFIG_MULIOS_GEN",
    "CONFIG_MULIOS_GAME",
    "CONFIG_MULIOS_CODE",
    "CONFIG_MULIOS_AI",
    "CONFIG_MULIOS_STU",
    "CONFIG_MULIOS_PRV",
    "CONFIG_MULIOS_SERV",
)
NVIDIA_DKMS_REQUIRED = (
    "CONFIG_MODULES",
    "CONFIG_DRM",
    "CONFIG_DRM_KMS_HELPER",
)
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
KCONFIG_SOURCE = 'source "kernel/mulios/Kconfig"'
UPSTREAM_RELEASE_LINE = 'echo "${KERNELVERSION}${file_localversion}${config_localversion}${LOCALVERSION}${scm_version}"'
RELEASE_IDENTITY = r"""# MuliOS release identity for the one universal kernel.
if [ -f include/config/auto.conf ] && grep -q '^CONFIG_MULIOS_UNIVERSAL=y$' include/config/auto.conf; then
    if [ -z "${KERNELVERSION:-}" ]; then
        echo "setlocalversion: KERNELVERSION is empty; cannot build a MuliOS release" >&2
        exit 1
    fi
    printf -- '%s-MULIOS\n' "$KERNELVERSION"
    exit 0
fi
"""


class ConfigError(ValueError):
    pass


def parse_config(path: Path) -> list[str]:
    if not path.is_file():
        raise ConfigError(f"kernel config not found: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    for symbol in (UNIVERSAL_SYMBOL, *LEGACY_SYMBOLS):
        matches = [
            line
            for line in lines
            if line.startswith(symbol + "=") or line == f"# {symbol} is not set"
        ]
        if len(matches) > 1:
            raise ConfigError(f"duplicate {symbol} entries in {path}")
    return lines


def value_of(lines: list[str], symbol: str) -> str:
    for line in lines:
        if line.startswith(symbol + "="):
            return line.split("=", 1)[1].strip('"')
        if line == f"# {symbol} is not set":
            return "n"
    return "n"


def validate_config(path: Path) -> None:
    lines = parse_config(path)
    if value_of(lines, UNIVERSAL_SYMBOL) != "y":
        raise ConfigError("ERROR: CONFIG_MULIOS_UNIVERSAL=y is required.")
    for symbol in LEGACY_SYMBOLS:
        if value_of(lines, symbol) == "y":
            raise ConfigError(
                f"ERROR: legacy edition selector {symbol} must not be enabled."
            )

    for symbol in NVIDIA_DKMS_REQUIRED:
        if value_of(lines, symbol) != "y":
            raise ConfigError(f"ERROR: NVIDIA DKMS build support requires {symbol}=y.")
    for symbol in COMMON_REQUIRED:
        if value_of(lines, symbol) != "y":
            raise ConfigError(
                f"ERROR: shared hardware/filesystem support {symbol}=y is required."
            )
    for symbol in COMMON_MODULE_SUPPORT:
        if value_of(lines, symbol) not in {"y", "m"}:
            raise ConfigError(
                f"ERROR: shared hardware/filesystem support {symbol} must be enabled."
            )

    if value_of(lines, "CONFIG_SECURITY") != "y":
        raise ConfigError("ERROR: CONFIG_SECURITY=y is required for MShield.")
    if value_of(lines, "CONFIG_SECURITY_MSHIELD") != "y":
        raise ConfigError(
            "ERROR: CONFIG_SECURITY_MSHIELD=y is required for the universal kernel."
        )
    if value_of(lines, "CONFIG_PROC_KCORE") != "n":
        raise ConfigError(
            "ERROR: CONFIG_PROC_KCORE must remain disabled in MuliOS kernels."
        )

    lsm = [line for line in lines if line.startswith("CONFIG_LSM=")]
    if (
        len(lsm) != 1
        or not lsm[0].startswith('CONFIG_LSM="')
        or "mshield" not in lsm[0].split('"', 2)[1].split(",")
    ):
        raise ConfigError("ERROR: active CONFIG_LSM must include mshield.")


def configure_config(path: Path) -> None:
    """Normalize old edition selectors into the one universal configuration."""
    lines = parse_config(path)
    managed = {UNIVERSAL_SYMBOL, *LEGACY_SYMBOLS, "CONFIG_LOCALVERSION"}
    output = [
        line
        for line in lines
        if not any(
            line.startswith(symbol + "=") or line == f"# {symbol} is not set"
            for symbol in managed
        )
    ]
    output.extend((f"{UNIVERSAL_SYMBOL}=y", 'CONFIG_LOCALVERSION=""'))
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
        init_kconfig.write_text(
            init_text.rstrip() + "\n\n" + KCONFIG_SOURCE + "\n", encoding="utf-8"
        )

    version_text = setlocalversion.read_text(encoding="utf-8")
    marker = "# MuliOS release identity for the one universal kernel."
    if marker in version_text:
        version_text = re.sub(
            re.escape(marker)
            + r"[\s\S]*?(?="
            + re.escape(UPSTREAM_RELEASE_LINE)
            + r")",
            "",
            version_text,
            count=1,
        )
    elif re.search(r"(?m)^# MuliOS release identity[^\n]*\n", version_text):
        # Replace the previous edition-specific release suffix block when
        # upgrading an already prepared source tree.
        start = re.search(r"(?m)^# MuliOS release identity[^\n]*\n", version_text)
        end = version_text.find(UPSTREAM_RELEASE_LINE, start.end())
        if end < 0:
            raise ConfigError(
                f"cannot find upstream release output after old MuliOS block in {setlocalversion}"
            )
        version_text = version_text[: start.start()] + version_text[end:]
    elif "MuliOS release identity" in version_text:
        raise ConfigError(
            f"unrecognized MuliOS release identity block in {setlocalversion}"
        )
    if version_text.count(UPSTREAM_RELEASE_LINE) != 1:
        raise ConfigError(
            f"cannot find unique upstream release output in {setlocalversion}"
        )
    version_text = version_text.replace(
        UPSTREAM_RELEASE_LINE, RELEASE_IDENTITY + "\n" + UPSTREAM_RELEASE_LINE, 1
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
    vp = sub.add_parser("validate")
    vp.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()

    try:
        if args.command == "install":
            install(args.kernel_src, args.kconfig)
            print(f"Installed MuliOS universal kernel integration in {args.kernel_src}")
        elif args.command == "configure":
            configure_config(args.config)
            validate_config(args.config)
            print(f"Configured the MuliOS universal kernel in {args.config}")
        else:
            validate_config(args.config)
            print(f"Valid MuliOS universal kernel configuration: {args.config}")
    except (ConfigError, OSError, UnicodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
