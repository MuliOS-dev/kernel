#!/usr/bin/env python3
"""Apply MuliOS workload profiles through validated Linux sysctl settings."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

PROFILE_DIR = Path("/etc/mulios-profile")
ACTIVE_FILE = PROFILE_DIR / "active.json"
BASELINE_FILE = PROFILE_DIR / "baseline.json"
CUSTOM_FILE = PROFILE_DIR / "custom.json"
SYSCTL_FILE = Path("/etc/sysctl.d/90-mulios-profile.conf")
SYSCTL_ROOT = Path("/proc/sys")

PROFILES = {
    "gaming": {
        "vm.swappiness": "10",
        "vm.dirty_background_ratio": "5",
        "vm.dirty_ratio": "15",
        "vm.vfs_cache_pressure": "50",
    },
    "code": {
        "vm.swappiness": "30",
        "vm.dirty_background_ratio": "10",
        "vm.dirty_ratio": "20",
        "vm.vfs_cache_pressure": "100",
    },
    "ai": {
        "vm.swappiness": "10",
        "vm.dirty_background_ratio": "5",
        "vm.dirty_ratio": "15",
        "vm.vfs_cache_pressure": "100",
    },
    "study": {
        "vm.swappiness": "60",
        "vm.dirty_background_ratio": "10",
        "vm.dirty_ratio": "20",
        "vm.vfs_cache_pressure": "100",
    },
    "privacy": {
        "vm.swappiness": "60",
        "kernel.dmesg_restrict": "1",
        "kernel.kptr_restrict": "2",
        "kernel.perf_event_paranoid": "3",
        "kernel.yama.ptrace_scope": "1",
    },
    "casual": {
        "vm.swappiness": "60",
        "vm.dirty_background_ratio": "10",
        "vm.dirty_ratio": "20",
        "vm.vfs_cache_pressure": "100",
    },
    "custom": {},
}

PROFILE_DESCRIPTIONS = {
    "gaming": "Favors lower swap pressure and faster writeback thresholds for interactive, latency-sensitive workloads.",
    "code": "Balances memory reclaim and writeback for development tools, builds, and virtual machines.",
    "ai": "Keeps swap pressure low while using balanced cache reclaim for compute and data workloads.",
    "study": "Uses balanced memory reclaim and writeback behavior for browsing, documents, and laptop use.",
    "privacy": "Restricts kernel log, address, performance-counter, and cross-process inspection access where supported.",
    "casual": "Uses balanced memory reclaim, writeback, and cache pressure for everyday workloads.",
    "custom": "Applies the validated runtime sysctl values stored in the custom profile.",
}

LIMITS = {
    "vm.swappiness": (0, 200),
    "vm.dirty_background_ratio": (0, 100),
    "vm.dirty_ratio": (0, 100),
    "vm.vfs_cache_pressure": (0, 1000),
    "kernel.dmesg_restrict": (0, 1),
    "kernel.kptr_restrict": (0, 2),
    "kernel.perf_event_paranoid": (-1, 4),
    "kernel.yama.ptrace_scope": (0, 3),
}


class ProfileError(ValueError):
    pass


def validate(settings: dict[str, str]) -> dict[str, str]:
    if not isinstance(settings, dict):
        raise ProfileError("settings must be an object")
    result = {}
    for key, raw in settings.items():
        if key not in LIMITS:
            raise ProfileError(f"unsupported kernel setting: {key}")
        try:
            value = int(str(raw), 10)
        except ValueError as exc:
            raise ProfileError(f"{key} must be an integer") from exc
        minimum, maximum = LIMITS[key]
        if not minimum <= value <= maximum:
            raise ProfileError(f"{key} must be between {minimum} and {maximum}")
        result[key] = str(value)
    background = int(result.get("vm.dirty_background_ratio", 0))
    dirty = int(result.get("vm.dirty_ratio", 100))
    if background > dirty:
        raise ProfileError("vm.dirty_background_ratio cannot exceed vm.dirty_ratio")
    return result


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"cannot read {path}: {exc}") from exc


def read_baseline() -> dict[str, str]:
    saved = read_json(BASELINE_FILE, None)
    if saved is not None:
        return saved
    baseline = {}
    for key in LIMITS:
        path = SYSCTL_ROOT / key.replace(".", "/")
        if path.is_file():
            baseline[key] = path.read_text(encoding="utf-8").strip()
    return baseline


def read_custom() -> dict[str, str]:
    return validate(read_json(CUSTOM_FILE, {}))


def write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    os.chmod(temporary, 0o644)
    temporary.replace(path)


def effective_settings(profile: str, baseline: dict[str, str]) -> dict[str, str]:
    overrides = read_custom() if profile == "custom" else PROFILES[profile]
    return {**baseline, **validate(overrides)}


def apply_profile(profile: str, dry_run: bool = False, boot: bool = False) -> None:
    if profile not in PROFILES:
        raise ProfileError(f"unknown profile: {profile}")
    baseline = read_baseline()
    settings = effective_settings(profile, baseline)
    available = {
        key: value for key, value in settings.items()
        if (SYSCTL_ROOT / key.replace(".", "/")).is_file()
    }
    missing = sorted(set(settings) - set(available))
    if missing:
        print("Unavailable on this kernel: " + ", ".join(missing), file=sys.stderr)

    config = "# Managed by mulios-profile; do not edit.\n"
    config += "".join(f"{key} = {value}\n" for key, value in sorted(available.items()))
    if dry_run:
        print(f"Profile: {profile}\n{config}", end="")
        return
    if os.geteuid() != 0:
        raise ProfileError("applying a profile requires root")

    if not BASELINE_FILE.exists():
        write_atomic(BASELINE_FILE, json.dumps(baseline, indent=2, sort_keys=True) + "\n")
    write_atomic(SYSCTL_FILE, config)
    write_atomic(ACTIVE_FILE, json.dumps({"profile": profile}, indent=2) + "\n")
    if available:
        subprocess.run(["/usr/bin/sysctl", "-p", str(SYSCTL_FILE)], check=True)
    print(f"Applied MuliOS {profile} profile" + (" at boot" if boot else ""))


def set_custom(items: list[str]) -> None:
    if os.geteuid() != 0:
        raise ProfileError("editing custom settings requires root")
    settings = read_custom()
    for item in items:
        if "=" not in item:
            raise ProfileError(f"expected KEY=VALUE, got {item}")
        key, value = item.split("=", 1)
        settings[key] = value
    settings = validate(settings)
    write_atomic(CUSTOM_FILE, json.dumps(settings, indent=2, sort_keys=True) + "\n")
    print(f"Saved {len(settings)} custom settings")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")

    show = commands.add_parser("show")
    show.add_argument("profile", choices=PROFILES)

    describe = commands.add_parser("describe")
    describe.add_argument("profile", choices=PROFILES)

    apply = commands.add_parser("apply")
    apply.add_argument("profile", choices=PROFILES)
    apply.add_argument("--dry-run", action="store_true")
    apply.add_argument("--boot", action="store_true")

    custom = commands.add_parser("custom")
    custom.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    args = parser.parse_args()

    try:
        if args.command == "list":
            print("\n".join(PROFILES))
        elif args.command == "show":
            settings = read_custom() if args.profile == "custom" else PROFILES[args.profile]
            print(json.dumps(settings, indent=2, sort_keys=True))
        elif args.command == "describe":
            print(PROFILE_DESCRIPTIONS[args.profile])
        elif args.command == "apply":
            if args.boot:
                active = read_json(ACTIVE_FILE, {"profile": "casual"})
                profile = active.get("profile", "casual")
            else:
                profile = args.profile
            apply_profile(profile, args.dry_run, args.boot)
        else:
            set_custom(args.set)
    except (ProfileError, OSError, subprocess.CalledProcessError) as exc:
        print(f"mulios-profile: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
