#!/usr/bin/env python3
"""Validate MuliOS kernel config sanity against the profile schema and release policy."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LEGACY_SYMBOLS = (
    "CONFIG_MULIOS_GEN",
    "CONFIG_MULIOS_GAME",
    "CONFIG_MULIOS_CODE",
    "CONFIG_MULIOS_AI",
    "CONFIG_MULIOS_STU",
    "CONFIG_MULIOS_PRV",
    "CONFIG_MULIOS_SERV",
)


def parse_config_values(lines: list[str]) -> dict[str, str | None]:
    values: dict[str, str | None] = {}
    for line in lines:
        match = re.match(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$", line)
        if match:
            values[match.group(1)] = match.group(2)
            continue
        match = re.match(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$", line)
        if match:
            values[match.group(1)] = None
    return values


def schema_symbols(schema: dict) -> set[str]:
    symbols: set[str] = set()
    for spec in (schema.get("keys") or {}).values():
        for requirement in spec.get("requires") or []:
            kind = requirement.get("kind")
            if kind == "kernel" and isinstance(requirement.get("symbol"), str):
                symbols.add(requirement["symbol"])
            elif kind == "kernel_any":
                for symbol in requirement.get("symbols") or []:
                    if isinstance(symbol, str):
                        symbols.add(symbol)
    return symbols


def validate(
    config_path: Path, schema_path: Path, pkgbuild_path: Path | None = None
) -> list[str]:
    errors: list[str] = []
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"cannot read profile schema {schema_path}: {exc}"]
    if not isinstance(schema, dict):
        return [f"profile schema {schema_path} is not a JSON object"]
    target_kernel = schema.get("target_kernel")
    if target_kernel != "7.3.10-MULIOS":
        errors.append(
            f"schema target_kernel must be 7.3.10-MULIOS (got {target_kernel!r})"
        )

    try:
        lines = config_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return [f"cannot read kernel config {config_path}: {exc}"]
    values = parse_config_values(lines)

    for symbol in sorted(schema_symbols(schema)):
        if symbol not in values:
            errors.append(
                f"profile schema references {symbol}, but it does not exist in {config_path}"
            )

    required_enabled = (
        "CONFIG_MULIOS_UNIVERSAL",
        "CONFIG_SECURITY",
        "CONFIG_SECURITY_MSHIELD",
        "CONFIG_SCHED_CLASS_EXT",
        "CONFIG_DEBUG_INFO_BTF",
        "CONFIG_PSI",
        "CONFIG_BPF_SYSCALL",
        "CONFIG_CGROUPS",
    )
    for symbol in required_enabled:
        if values.get(symbol) != "y":
            errors.append(f"{symbol}=y is required in {config_path}")
    if values.get("CONFIG_LOCALVERSION") != '""':
        errors.append(f'CONFIG_LOCALVERSION="" is required in {config_path}')
    for symbol in ("CONFIG_LOCALVERSION_AUTO", "CONFIG_PROC_KCORE"):
        if values.get(symbol) is not None:
            errors.append(f"{symbol} must be disabled in {config_path}")
    for symbol in LEGACY_SYMBOLS:
        if values.get(symbol) is not None:
            errors.append(f"legacy edition symbol {symbol} must not be enabled")

    lsm_lines = [line for line in lines if line.startswith("CONFIG_LSM=")]
    if len(lsm_lines) != 1:
        errors.append(f"{config_path} must define CONFIG_LSM exactly once")
    else:
        match = re.fullmatch(r'CONFIG_LSM="([^"]*)"', lsm_lines[0])
        if not match:
            errors.append(f"invalid CONFIG_LSM syntax: {lsm_lines[0]}")
        else:
            entries = [
                entry.strip() for entry in match.group(1).split(",") if entry.strip()
            ]
            if len(entries) != len(set(entries)):
                errors.append("CONFIG_LSM contains duplicate entries")
            if "mshield" not in entries:
                errors.append("CONFIG_LSM must select mshield")
            if "selinux" in entries:
                errors.append(
                    "CONFIG_LSM must not select selinux; no SELinux policy is shipped"
                )

    if pkgbuild_path is not None:
        try:
            pkgbuild = pkgbuild_path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"cannot read PKGBUILD {pkgbuild_path}: {exc}")
        else:
            match = re.search(
                r"^pkgver=(\d+\.\d+\.\d+)\.arch\d+$", pkgbuild, re.MULTILINE
            )
            if not match:
                errors.append(f"cannot parse pkgver from {pkgbuild_path}")
            else:
                release = f"{match.group(1)}-MULIOS"
                if target_kernel != release:
                    errors.append(
                        f"schema target_kernel {target_kernel!r} does not match "
                        f"PKGBUILD release {release!r}"
                    )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.x86_64"))
    parser.add_argument("--schema", type=Path, default=Path("profile-schema.json"))
    parser.add_argument("--pkgbuild", type=Path, default=Path("PKGBUILD"))
    args = parser.parse_args(argv)
    errors = validate(args.config, args.schema, args.pkgbuild)
    if errors:
        for error in errors:
            print(f"config sanity: {error}", file=sys.stderr)
        return 1
    print(
        "config sanity: ok "
        f"({args.config} satisfies schema symbols, universal kernel, MShield LSM, "
        f"release {args.schema.name})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
