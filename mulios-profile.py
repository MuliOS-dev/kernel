#!/usr/bin/env python3
"""Apply MuliOS workload profiles through validated kernel runtime settings."""

from __future__ import annotations

import argparse
import fnmatch
import glob
import gzip
import json
import os
import platform
import posixpath
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION = 1
DEFAULT_SCHEMA_PATH = Path("/usr/share/mulios-profile/profile-schema.json")
DEFAULT_SYSCTL_FILE = Path("/etc/sysctl.d/90-mulios-profile.conf")
DEFAULT_PROFILE_DIR = Path("/etc/mulios-profile")
PROFILE_NONE = "none"
SYSCTL_HEADER = "# Managed by mulios-profile; do not edit.\n"


class ProfileError(ValueError):
    pass


def _schema_candidates() -> list[Path]:
    candidates = []
    override = os.environ.get("MULIOS_PROFILE_SCHEMA")
    if override:
        candidates.append(Path(override))
    candidates.append(DEFAULT_SCHEMA_PATH)
    candidates.append(Path(__file__).resolve().with_name("profile-schema.json"))
    return candidates


PACKAGE_NAME_RE = re.compile(r"^[a-z0-9@_+][a-z0-9@._+-]*$")
SERVICE_UNIT_RE = re.compile(r"^[A-Za-z0-9_.@-]+\.service$")
GROUP_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _validate_name_list(value, field: str, pattern: re.Pattern) -> None:
    if not isinstance(value, list):
        raise ProfileError(f"{field} must be a list")
    seen = set()
    for item in value:
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise ProfileError(f"invalid name in {field}: {item!r}")
        if item in seen:
            raise ProfileError(f"duplicate name in {field}: {item}")
        seen.add(item)


def _validate_profile_manifest(name: str, profile: dict) -> None:
    for field in ("packages", "aur_packages", "services", "optional_groups"):
        if field not in profile:
            raise ProfileError(f"profile {name} is missing manifest field {field}")
    _validate_name_list(profile["packages"], f"{name}.packages", PACKAGE_NAME_RE)
    _validate_name_list(
        profile["aur_packages"], f"{name}.aur_packages", PACKAGE_NAME_RE
    )
    _validate_name_list(profile["services"], f"{name}.services", SERVICE_UNIT_RE)
    overlap = set(profile["packages"]) & set(profile["aur_packages"])
    if overlap:
        raise ProfileError(
            f"profile {name} lists packages in both repo and AUR lists: "
            + ", ".join(sorted(overlap))
        )
    groups = profile["optional_groups"]
    if not isinstance(groups, dict):
        raise ProfileError(f"profile {name} optional_groups must be an object")
    all_group_packages = set()
    for group, packages in groups.items():
        if not isinstance(group, str) or not GROUP_NAME_RE.fullmatch(group):
            raise ProfileError(f"profile {name} has invalid optional group: {group!r}")
        _validate_name_list(
            packages, f"{name}.optional_groups.{group}", PACKAGE_NAME_RE
        )
        for package in packages:
            if package in profile["packages"] or package in profile["aur_packages"]:
                raise ProfileError(
                    f"profile {name} package {package} is both default and optional"
                )
            if package in all_group_packages:
                raise ProfileError(
                    f"profile {name} package {package} is in more than one optional group"
                )
            all_group_packages.add(package)
    if name == "custom" and (
        profile["packages"] or profile["aur_packages"] or profile["services"] or groups
    ):
        raise ProfileError(
            "custom profile must not define packages, AUR packages, services, or groups"
        )


def _validate_schema_document(schema: dict) -> dict:
    if not isinstance(schema, dict):
        raise ProfileError("profile schema must be a JSON object")
    if schema.get("schema_version") != SCHEMA_VERSION:
        raise ProfileError("unsupported profile schema version")
    keys = schema.get("keys")
    profiles = schema.get("profiles")
    if not isinstance(keys, dict) or not keys:
        raise ProfileError("profile schema has no keys")
    if not isinstance(profiles, dict) or "custom" not in profiles:
        raise ProfileError("profile schema has no profiles")
    schedulers = schema.get("schedulers")
    if not isinstance(schedulers, dict) or not schedulers:
        raise ProfileError("profile schema has no schedulers")
    for name, scheduler in schedulers.items():
        if not isinstance(name, str) or not re.fullmatch(r"scx_[a-z0-9_]+", name):
            raise ProfileError(f"invalid sched_ext scheduler name: {name!r}")
        if not isinstance(scheduler, dict):
            raise ProfileError(f"invalid sched_ext scheduler entry: {name}")
        scxctl_name = scheduler.get("scxctl_name")
        if not isinstance(scxctl_name, str) or not re.fullmatch(
            r"[a-z0-9_]+", scxctl_name
        ):
            raise ProfileError(f"{name} has invalid scxctl_name")
        if scheduler.get("mode") not in (
            "auto",
            "gaming",
            "powersave",
            "lowlatency",
            "server",
        ):
            raise ProfileError(f"{name} has invalid scx_loader mode")
        if not str(scheduler.get("description", "")).strip():
            raise ProfileError(f"{name} has no description")
    gamemode = schema.get("gamemode", {})
    if not isinstance(gamemode, dict):
        raise ProfileError("gamemode section must be an object")
    gamemode_scheduler = gamemode.get("start_scheduler")
    if gamemode_scheduler not in schedulers:
        raise ProfileError("gamemode start_scheduler is not in schedulers")
    for key, spec in keys.items():
        if not isinstance(spec, dict):
            raise ProfileError(f"invalid schema entry for {key}")
        kind = spec.get("kind")
        if kind not in ("sysctl", "sysfs"):
            raise ProfileError(f"{key} has unsupported kind {kind!r}")
        if spec.get("type") == "int":
            if not isinstance(spec.get("min"), int) or not isinstance(
                spec.get("max"), int
            ):
                raise ProfileError(f"{key} has invalid integer limits")
            if "default" not in spec:
                raise ProfileError(f"{key} has no default")
        elif spec.get("type") == "enum":
            values = spec.get("values")
            if not isinstance(values, list) or not values:
                raise ProfileError(f"{key} has no enum values")
            if spec.get("default") not in values:
                raise ProfileError(f"{key} default is not a valid enum value")
        else:
            raise ProfileError(f"{key} has unsupported type {spec.get('type')!r}")
        if kind == "sysctl" and "." not in key:
            raise ProfileError(f"{key} is not a valid sysctl name")
        if kind == "sysfs":
            sysfs_pattern = str(spec.get("path", ""))
            if not sysfs_pattern.startswith("/sys/") or any(
                part in ("", ".", "..") for part in sysfs_pattern.split("/")[2:]
            ):
                raise ProfileError(f"{key} must have a clean absolute /sys path")
    for name, profile in profiles.items():
        if not isinstance(profile, dict):
            raise ProfileError(f"invalid profile {name}")
        if not str(profile.get("description", "")).strip():
            raise ProfileError(f"profile {name} has no description")
        if not isinstance(profile.get("settings"), dict):
            raise ProfileError(f"profile {name} has no settings object")
        if name != "custom":
            _validate_settings(profile["settings"], keys)
        _validate_profile_manifest(name, profile)
        if "scheduler" not in profile:
            raise ProfileError(f"profile {name} is missing scheduler field")
        scheduler = profile["scheduler"]
        if scheduler is not None and scheduler not in schedulers:
            raise ProfileError(f"profile {name} has unknown scheduler: {scheduler!r}")
        if name == "custom" and scheduler is not None:
            raise ProfileError("custom profile must not select a scheduler")
    return schema


def load_schema(path: Path | None = None) -> dict:
    candidates = [path] if path is not None else _schema_candidates()
    for candidate in candidates:
        try:
            data = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, json.JSONDecodeError) as exc:
            raise ProfileError(
                f"cannot read profile schema {candidate}: {exc}"
            ) from exc
        return _validate_schema_document(data)
    if path is not None:
        raise ProfileError(f"profile schema not found: {path}")
    raise ProfileError(
        "profile schema not found: " + ", ".join(str(p) for p in candidates)
    )


def _validate_settings(settings: dict, keys: dict, allow_partial: bool = True) -> dict:
    if not isinstance(settings, dict):
        raise ProfileError("settings must be an object")
    result: dict[str, str] = {}
    for key, raw in settings.items():
        if key not in keys:
            raise ProfileError(f"unsupported kernel setting: {key}")
        spec = keys[key]
        if isinstance(raw, bool):
            raise ProfileError(f"{key} must be a string or integer")
        value_text = str(raw).strip()
        if spec["type"] == "int":
            try:
                value = int(value_text, 10)
            except ValueError as exc:
                raise ProfileError(f"{key} must be an integer") from exc
            if not spec["min"] <= value <= spec["max"]:
                raise ProfileError(
                    f"{key} must be between {spec['min']} and {spec['max']}"
                )
            result[key] = str(value)
        else:
            if value_text not in spec["values"]:
                raise ProfileError(f"{key} must be one of: {', '.join(spec['values'])}")
            result[key] = value_text
    if (
        "vm.dirty_background_ratio" in result
        and "vm.dirty_ratio" in result
        and int(result["vm.dirty_background_ratio"]) > int(result["vm.dirty_ratio"])
    ):
        raise ProfileError("vm.dirty_background_ratio cannot exceed vm.dirty_ratio")
    if not allow_partial and not result:
        raise ProfileError("settings must not be empty")
    return dict(sorted(result.items()))


SCHEMA = load_schema()
KEYS = SCHEMA["keys"]
PROFILES = {name: profile["settings"] for name, profile in SCHEMA["profiles"].items()}
PROFILE_DESCRIPTIONS = {
    name: profile["description"] for name, profile in SCHEMA["profiles"].items()
}
PROFILE_NAMES = {
    name: profile.get("name", name.title())
    for name, profile in SCHEMA["profiles"].items()
}


def validate(settings: dict[str, str]) -> dict[str, str]:
    return _validate_settings(settings, KEYS)


def effective_settings(
    profile: str, baseline: dict[str, str], schema: dict | None = None
) -> dict[str, str]:
    """Compatibility helper: merge preset overrides over a baseline mapping."""
    active_schema = schema if schema is not None else SCHEMA
    profiles = active_schema["profiles"]
    if profile not in profiles:
        raise ProfileError(f"unknown profile: {profile}")
    overrides = _validate_settings(profiles[profile]["settings"], active_schema["keys"])
    return {**baseline, **overrides}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_text(data) -> str:
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


class Engine:
    def __init__(
        self,
        root: str | Path = "/",
        schema: dict | None = None,
        kernel_release: str | None = None,
        sysctl_bin: str = "/usr/bin/sysctl",
        systemctl_bin: str = "/usr/bin/systemctl",
        pacman_bin: str = "/usr/bin/pacman",
        dmesg_bin: str = "/usr/bin/dmesg",
        scxctl_bin: str = "/usr/bin/scxctl",
    ) -> None:
        self.root = Path(root)
        self.schema = schema if schema is not None else SCHEMA
        self.keys = self.schema["keys"]
        self.profiles = self.schema["profiles"]
        self.kernel_release = (
            kernel_release
            or os.environ.get("MULIOS_PROFILE_KERNEL_RELEASE")
            or platform.release()
        )
        self.sysctl_bin = sysctl_bin
        self.systemctl_bin = systemctl_bin
        self.pacman_bin = pacman_bin
        self.dmesg_bin = dmesg_bin
        self.scxctl_bin = scxctl_bin
        self.kernel_log_text: str | None = None
        self.profile_dir = self.root / "etc/mulios-profile"
        self.active_file = self.profile_dir / "active.json"
        self.baseline_file = self.profile_dir / "baseline.json"
        self.custom_file = self.profile_dir / "custom.json"
        self.sysctl_file = self.root / "etc/sysctl.d/90-mulios-profile.conf"

    # -- generic files -----------------------------------------------------
    def write_atomic(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        os.chmod(temporary, 0o644)
        temporary.replace(path)

    def _backup_legacy(self, path: Path) -> None:
        if not path.exists():
            return
        backup = path.with_name(path.name + ".v0.bak")
        if not backup.exists():
            shutil.copy2(path, backup)

    def _read_json(self, path: Path, default=None):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (OSError, json.JSONDecodeError) as exc:
            raise ProfileError(f"cannot read {path}: {exc}") from exc

    # -- runtime paths and values -----------------------------------------
    def sysctl_runtime_path(self, key: str) -> Path:
        return self.root / "proc/sys" / key.replace(".", "/")

    def _validate_sysfs_relative(self, key: str, relative: str) -> str:
        if not isinstance(relative, str) or "\\" in relative:
            raise ProfileError(f"invalid sysfs path for {key}: {relative!r}")
        if ".." in relative.split("/"):
            raise ProfileError(f"baseline path for {key} escapes /sys: {relative}")
        normalized = posixpath.normpath(relative)
        if normalized != relative or not normalized.startswith("/sys/"):
            raise ProfileError(f"baseline path for {key} is not clean under /sys")
        spec = self.keys[key]
        if not fnmatch.fnmatchcase(normalized, spec["path"]):
            raise ProfileError(
                f"baseline path for {key} does not match schema path: {relative}"
            )
        return normalized

    def _sysfs_abs_path(self, relative: str) -> Path:
        if ".." in str(relative).split("/"):
            raise ProfileError(f"refusing unsafe sysfs path: {relative}")
        path = self.root / str(relative).lstrip("/")
        sys_root = (self.root / "sys").resolve(strict=False)
        resolved = path.resolve(strict=False)
        if resolved != sys_root and sys_root not in resolved.parents:
            raise ProfileError(f"refusing sysfs path outside /sys: {relative}")
        return path

    def _sysfs_glob(self, key: str) -> list[str]:
        spec = self.keys[key]
        pattern = str(self.root / spec["path"].lstrip("/"))
        result = []
        for match in sorted(glob.glob(pattern)):
            path = Path(match)
            if path.exists():
                result.append("/" + str(path.relative_to(self.root)))
        return result

    def _read_text(self, path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ProfileError(f"cannot read {path}: {exc}") from exc

    def read_sysfs_value(self, relative: str) -> str | None:
        text = self._read_text(self._sysfs_abs_path(relative))
        if text is None:
            return None
        match = re.search(r"\[([^\]]+)\]", text)
        if match:
            return match.group(1).strip()
        tokens = text.split()
        return tokens[0] if tokens else text

    def read_key_values(self, key: str) -> dict[str, str]:
        spec = self.keys[key]
        if spec["kind"] == "sysctl":
            value = self._read_text(self.sysctl_runtime_path(key))
            return (
                {"/proc/sys/" + key.replace(".", "/"): value}
                if value is not None
                else {}
            )
        result = {}
        for relative in self._sysfs_glob(key):
            value = self.read_sysfs_value(relative)
            if value is not None:
                result[relative] = value
        return result

    def read_key(self, key: str) -> str | None:
        values = self.read_key_values(key)
        if not values:
            return None
        return next(iter(values.values()))

    def _sysfs_available_values(self, key: str) -> list[str] | None:
        spec = self.keys[key]
        available_glob = spec.get("available_path")
        if not available_glob:
            return None
        available_basename = Path(available_glob).name
        paths = self._sysfs_glob(key)
        if not paths:
            return None
        available_path = self._sysfs_abs_path(
            str(Path(paths[0]).parent / available_basename)
        )
        if not available_path.is_file():
            return None
        try:
            text = available_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        values = [part.strip("[]") for part in text.split()]
        return values or None

    def _probe_sysfs_value(self, key: str, value: str) -> tuple[bool, str]:
        spec = self.keys[key]
        paths = self._sysfs_glob(key)
        if not paths:
            return False, "no matching sysfs path"
        if value not in spec["values"]:
            return False, "value is not in the schema enum"
        available_basename = (
            Path(spec["available_path"]).name if spec.get("available_path") else None
        )
        for relative in paths:
            absolute = self._sysfs_abs_path(relative)
            if available_basename:
                available_path = absolute.parent / available_basename
                if available_path.is_file():
                    try:
                        available_text = available_path.read_text(
                            encoding="utf-8"
                        ).strip()
                    except OSError:
                        available_text = ""
                    available = [part.strip("[]") for part in available_text.split()]
                    if available and value not in available:
                        return (
                            False,
                            f"{value} is not supported (available: "
                            + ", ".join(available)
                            + ")",
                        )
            text = self._read_text(absolute) or ""
            tokens = [part.strip("[]") for part in text.split()]
            if len(tokens) > 1 and value not in tokens:
                return (
                    False,
                    f"{value} is not supported (available: {', '.join(tokens)})",
                )
        return True, ""

    def _write_sysfs_relative(self, key: str, relative: str, value: str) -> bool:
        relative = self._validate_sysfs_relative(key, relative)
        if value not in self.keys[key]["values"]:
            return False
        path = self._sysfs_abs_path(relative)
        if not path.exists():
            return False
        try:
            path.write_text(str(value) + "\n", encoding="utf-8")
        except OSError as exc:
            raise ProfileError(f"cannot write {relative}: {exc}") from exc
        return True

    def _snapshot_files(self, paths) -> dict[Path, bytes | None]:
        snapshot: dict[Path, bytes | None] = {}
        for path in paths:
            try:
                snapshot[path] = path.read_bytes() if path.is_file() else None
            except OSError as exc:
                raise ProfileError(f"cannot snapshot {path}: {exc}") from exc
        return snapshot

    def _state_snapshot_paths(self) -> list[Path]:
        paths: list[Path] = [
            self.active_file,
            self.baseline_file,
            self.custom_file,
            self.sysctl_file,
        ]
        for base in (self.active_file, self.baseline_file, self.custom_file):
            paths.append(base.with_name(base.name + ".v0.bak"))
        return paths

    def _restore_files(self, snapshot: dict[Path, bytes | None]) -> None:
        for path, data in snapshot.items():
            temporary = path.with_name(path.name + ".rollback")
            try:
                if data is None:
                    if path.exists() or path.is_symlink():
                        path.unlink()
                    for extra in (
                        path.with_name(path.name + ".tmp"),
                        path.with_name(path.name + ".rollback"),
                    ):
                        if extra.exists() or extra.is_symlink():
                            extra.unlink()
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    temporary.write_bytes(data)
                    os.chmod(temporary, 0o644)
                    temporary.replace(path)
            except OSError:
                pass

    def _snapshot_runtime(self, keys) -> dict[str, dict[str, str | None]]:
        snapshot: dict[str, dict[str, str | None]] = {}
        for key in sorted(keys):
            if key not in self.keys:
                continue
            spec = self.keys[key]
            if spec["kind"] == "sysctl":
                relative = "/proc/sys/" + key.replace(".", "/")
                snapshot[key] = {
                    relative: self._read_text(self.sysctl_runtime_path(key))
                }
            else:
                snapshot[key] = {}
                for relative in self._sysfs_glob(key):
                    snapshot[key][relative] = self._read_text(
                        self._sysfs_abs_path(relative)
                    )
        return snapshot

    def _restore_runtime_snapshot(
        self, snapshot: dict[str, dict[str, str | None]]
    ) -> None:
        for key, values in snapshot.items():
            if key not in self.keys:
                continue
            spec = self.keys[key]
            for relative, value in values.items():
                if value is None:
                    continue
                try:
                    if spec["kind"] == "sysctl":
                        path = self.sysctl_runtime_path(key)
                    else:
                        path = self._sysfs_abs_path(relative)
                    path.write_text(str(value) + "\n", encoding="utf-8")
                except (OSError, ProfileError):
                    pass

    def _probe_key(self, key: str, value: str) -> tuple[bool, str]:
        spec = self.keys[key]
        if spec["kind"] == "sysctl":
            path = self.sysctl_runtime_path(key)
            if not path.is_file():
                return False, "sysctl path is not present"
            return True, ""
        return self._probe_sysfs_value(key, value)

    def _write_runtime_key(self, key: str, value: str) -> bool:
        spec = self.keys[key]
        if spec["kind"] == "sysctl":
            path = self.sysctl_runtime_path(key)
            if not path.is_file():
                return False
            try:
                path.write_text(value + "\n", encoding="utf-8")
            except OSError as exc:
                raise ProfileError(f"cannot write {key}: {exc}") from exc
            return True
        ok, _ = self._probe_sysfs_value(key, value)
        if not ok:
            return False
        for relative in self._sysfs_glob(key):
            path = self._sysfs_abs_path(relative)
            try:
                path.write_text(value + "\n", encoding="utf-8")
            except OSError as exc:
                raise ProfileError(f"cannot write {relative}: {exc}") from exc
        return True

    def _restore_sysfs_baseline(self, baseline: dict, keys=None) -> None:
        selected = set(keys) if keys is not None else None
        for key, paths in baseline.get("sysfs", {}).items():
            if key not in self.keys:
                continue
            if selected is not None and key not in selected:
                continue
            for relative, value in paths.items():
                relative = self._validate_sysfs_relative(key, relative)
                path = self._sysfs_abs_path(relative)
                if not path.exists():
                    continue
                try:
                    path.write_text(str(value) + "\n", encoding="utf-8")
                except OSError as exc:
                    raise ProfileError(f"cannot restore {relative}: {exc}") from exc

    # -- state files -------------------------------------------------------
    def _managed_sysctl_values(self) -> dict[str, str]:
        if not self.sysctl_file.is_file():
            return {}
        try:
            text = self.sysctl_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise ProfileError(f"cannot read {self.sysctl_file}: {exc}") from exc
        result = {}
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if key in self.keys and self.keys[key]["kind"] == "sysctl":
                result[key] = value
        return result

    def _empty_active(self, source: str) -> dict:
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "profile": PROFILE_NONE,
            "kernel_release": None,
            "applied": {},
            "restore": {},
            "scheduler": None,
            "scheduler_target": None,
            "groups": [],
            "pending": False,
            "pending_actions": [],
            "source": source,
        }

    def _legacy_mupdate_profile(self) -> str | None:
        path = self.root / "var/lib/mupdate/profiles/active"
        try:
            name = (
                path.read_text(encoding="utf-8").strip().splitlines()[0].strip().lower()
            )
        except (FileNotFoundError, IndexError, OSError):
            return None
        aliases = {"generic": "casual"}
        name = aliases.get(name, name)
        return name if name in self.profiles else None

    def _normalize_active(self, raw) -> dict:
        if raw is None:
            return self._empty_active("default")
        if not isinstance(raw, dict):
            raise ProfileError("active state must be a JSON object")
        legacy = "schema_version" not in raw
        if legacy:
            profile = raw.get("profile", "casual")
            known = set(self.profiles) | {PROFILE_NONE}
            if profile not in known:
                raise ProfileError(f"active state has unknown profile: {profile}")
            applied = {}
            restore = {}
            if profile != PROFILE_NONE:
                if profile == "custom":
                    overrides = self._normalize_custom(
                        self._read_json(self.custom_file, None)
                    )["values"]
                else:
                    overrides = self.profiles[profile]["settings"]
                applied = {
                    key: value
                    for key, value in self._managed_sysctl_values().items()
                    if key in overrides
                }
            state = self._empty_active("legacy-migration")
            state.update(
                profile=profile,
                applied=applied,
                restore=restore,
                scheduler=self.profile_scheduler(profile),
                scheduler_target=self.profile_scheduler(profile),
            )
            return state
        if raw.get("schema_version") != STATE_SCHEMA_VERSION:
            raise ProfileError("unsupported active state version")
        profile = raw.get("profile", PROFILE_NONE)
        known = set(self.profiles) | {PROFILE_NONE}
        if profile not in known:
            raise ProfileError(f"active state has unknown profile: {profile}")
        applied_raw = raw.get("applied", {})
        restore_raw = raw.get("restore", {})
        if not isinstance(applied_raw, dict) or not isinstance(restore_raw, dict):
            raise ProfileError("active state applied/restore must be objects")
        applied = _validate_settings(applied_raw, self.keys) if applied_raw else {}
        restore = _validate_settings(restore_raw, self.keys) if restore_raw else {}
        schedulers = self.schema.get("schedulers", {})
        scheduler = raw.get("scheduler")
        if scheduler is not None and scheduler not in schedulers:
            raise ProfileError(f"active state has unknown scheduler: {scheduler!r}")
        scheduler_target = raw.get("scheduler_target", scheduler)
        if scheduler_target is not None and scheduler_target not in schedulers:
            raise ProfileError(
                f"active state has unknown scheduler target: {scheduler_target!r}"
            )
        groups = raw.get("groups", [])
        if not isinstance(groups, list) or any(
            not isinstance(group, str) for group in groups
        ):
            raise ProfileError("active state groups must be a list of strings")
        pending_actions = raw.get("pending_actions", [])
        if not isinstance(pending_actions, list):
            raise ProfileError("active state pending_actions must be a list")
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "profile": profile,
            "kernel_release": raw.get("kernel_release"),
            "applied": applied,
            "restore": restore,
            "scheduler": scheduler,
            "scheduler_target": scheduler_target,
            "groups": list(groups),
            "pending": bool(raw.get("pending", False)),
            "pending_actions": pending_actions,
            "source": raw.get("source", "state"),
            "updated_at": raw.get("updated_at"),
        }

    def load_active(self, write: bool = False) -> dict:
        raw = self._read_json(self.active_file, None)
        if raw is None:
            legacy_profile = self._legacy_mupdate_profile()
            if legacy_profile is not None:
                state = self._empty_active("legacy-mupdate")
                state.update(
                    profile=legacy_profile,
                    pending=True,
                    scheduler_target=self.profile_scheduler(legacy_profile),
                )
                if write:
                    self.write_atomic(self.active_file, _json_text(state))
                return state
            return self._normalize_active(None)
        legacy = isinstance(raw, dict) and "schema_version" not in raw
        active = self._normalize_active(raw)
        if legacy and write:
            self._backup_legacy(self.active_file)
            self.write_atomic(self.active_file, _json_text(active))
        return active

    def _normalize_custom(self, raw) -> dict:
        if raw is None:
            return {"schema_version": STATE_SCHEMA_VERSION, "values": {}}
        if not isinstance(raw, dict):
            raise ProfileError("custom state must be a JSON object")
        legacy = "schema_version" not in raw
        if legacy:
            return {
                "schema_version": STATE_SCHEMA_VERSION,
                "values": _validate_settings(raw, self.keys),
            }
        if raw.get("schema_version") != STATE_SCHEMA_VERSION:
            raise ProfileError("unsupported custom state version")
        values = raw.get("values", {})
        if not isinstance(values, dict):
            raise ProfileError("custom values must be an object")
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "values": _validate_settings(values, self.keys),
        }

    def load_custom(self, write: bool = False) -> dict:
        raw = self._read_json(self.custom_file, None)
        custom = self._normalize_custom(raw)
        legacy = isinstance(raw, dict) and "schema_version" not in raw
        if legacy and write:
            self._backup_legacy(self.custom_file)
            self.write_atomic(self.custom_file, _json_text(custom))
        return custom

    def read_custom(self, write: bool = False) -> dict[str, str]:
        return self.load_custom(write=write)["values"]

    def _normalize_baseline(self, raw) -> dict | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ProfileError("baseline state must be a JSON object")
        if "schema_version" not in raw:
            legacy_values = {}
            for key, value in raw.items():
                if key in self.keys and self.keys[key]["kind"] == "sysctl":
                    legacy_values[key] = value
            return {
                "schema_version": STATE_SCHEMA_VERSION,
                "kernel_release": None,
                "captured_at": None,
                "source": "legacy-migration",
                "values": _validate_settings(legacy_values, self.keys),
                "sysfs": {},
                "sources": {key: "legacy" for key in legacy_values},
            }
        if raw.get("schema_version") != STATE_SCHEMA_VERSION:
            raise ProfileError("unsupported baseline state version")
        values_raw = raw.get("values", {})
        sysfs_raw = raw.get("sysfs", {})
        if not isinstance(values_raw, dict) or not isinstance(sysfs_raw, dict):
            raise ProfileError("baseline values/sysfs must be objects")
        values = _validate_settings(values_raw, self.keys) if values_raw else {}
        for key in values:
            if self.keys[key]["kind"] != "sysctl":
                raise ProfileError(f"baseline values has non-sysctl key: {key}")
        sysfs: dict[str, dict[str, str]] = {}
        for key, paths in sysfs_raw.items():
            if key not in self.keys:
                raise ProfileError(f"baseline has unknown sysfs key: {key}")
            spec = self.keys[key]
            if spec["kind"] != "sysfs":
                raise ProfileError(f"baseline sysfs has non-sysfs key: {key}")
            if not isinstance(paths, dict):
                raise ProfileError(f"baseline sysfs key {key} must map paths to values")
            clean_paths = {}
            for relative, value in paths.items():
                clean_relative = self._validate_sysfs_relative(key, relative)
                if str(value) not in spec["values"]:
                    raise ProfileError(f"baseline value for {key} is invalid: {value}")
                clean_paths[clean_relative] = str(value)
            sysfs[key] = clean_paths
        sources = raw.get("sources", {})
        if not isinstance(sources, dict):
            sources = {}
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "kernel_release": raw.get("kernel_release"),
            "previous_kernel_release": raw.get("previous_kernel_release"),
            "captured_at": raw.get("captured_at"),
            "source": raw.get("source", "state"),
            "values": values,
            "sysfs": sysfs,
            "sources": sources,
        }

    def load_baseline(self, write: bool = False) -> dict | None:
        raw = self._read_json(self.baseline_file, None)
        if raw is None:
            return None
        legacy = isinstance(raw, dict) and "schema_version" not in raw
        baseline = self._normalize_baseline(raw)
        if legacy and write:
            self._backup_legacy(self.baseline_file)
            self.write_atomic(self.baseline_file, _json_text(baseline))
        return baseline

    def capture_baseline(
        self,
        previous: dict | None = None,
        active: dict | None = None,
        reason: str = "first-apply",
    ) -> dict:
        active = active or self.load_active(write=False)
        managed_sysctl = self._managed_sysctl_values()
        applied_keys = set(active.get("applied", {}))
        managed_all = set(applied_keys)
        if (
            not self.active_file.is_file()
            or active.get("source") in ("legacy-mupdate", "installer")
        ) and managed_sysctl:
            managed_all |= set(managed_sysctl)

        def previous_is_trustworthy(source: str | None) -> bool:
            if previous is None:
                return False
            if previous.get("source") in ("legacy-migration", "legacy"):
                return False
            return source not in (None, "legacy", "unknown")

        baseline = {
            "schema_version": STATE_SCHEMA_VERSION,
            "kernel_release": self.kernel_release,
            "captured_at": _now(),
            "source": reason,
            "values": {},
            "sysfs": {},
            "sources": {},
        }
        if previous is not None:
            baseline["previous_kernel_release"] = previous.get("kernel_release")
        for key, spec in self.keys.items():
            if spec["kind"] == "sysctl":
                runtime = self._read_text(self.sysctl_runtime_path(key))
                if runtime is None:
                    continue
                if key in managed_all:
                    previous_value = (
                        previous.get("values", {}).get(key) if previous else None
                    )
                    previous_source = (
                        previous.get("sources", {}).get(key) if previous else None
                    )
                    applied_value = managed_sysctl.get(key) or active.get(
                        "applied", {}
                    ).get(key)
                    if previous_value is not None and (
                        previous_is_trustworthy(previous_source)
                        or previous_value != applied_value
                    ):
                        value = previous_value
                        source = "carried-previous-baseline"
                    else:
                        value = spec["default"]
                        source = "schema-default"
                else:
                    value = runtime
                    source = "proc-sys"
                try:
                    canonical = _validate_settings({key: value}, self.keys)[key]
                except ProfileError:
                    canonical = spec["default"]
                    source = "schema-default"
                baseline["values"][key] = canonical
                baseline["sources"][key] = source
            else:
                paths = self._sysfs_glob(key)
                if not paths:
                    continue
                for relative in paths:
                    runtime = self.read_sysfs_value(relative)
                    if runtime is None:
                        continue
                    if key in applied_keys:
                        previous_value = (
                            previous.get("sysfs", {}).get(key, {}).get(relative)
                            if previous
                            else None
                        )
                        previous_source = (
                            previous.get("sources", {}).get(key) if previous else None
                        )
                        applied_value = active.get("applied", {}).get(key)
                        if previous_value is not None and (
                            previous_is_trustworthy(previous_source)
                            or previous_value != applied_value
                        ):
                            value = previous_value
                            source = "carried-previous-baseline"
                        else:
                            value = spec["default"]
                            source = "schema-default"
                    else:
                        value = runtime
                        source = "proc-sys"
                    if value not in spec["values"]:
                        value = spec["default"]
                        source = "schema-default"
                    baseline["sysfs"].setdefault(key, {})[relative] = value
                    existing_source = baseline["sources"].get(key)
                    if existing_source and existing_source != source:
                        baseline["sources"][key] = "mixed"
                    else:
                        baseline["sources"][key] = source
        return baseline

    def _baseline_scalar(self, baseline: dict | None, key: str) -> str | None:
        if baseline is None or key not in self.keys:
            return None
        spec = self.keys[key]
        if spec["kind"] == "sysctl":
            return baseline.get("values", {}).get(key)
        paths = baseline.get("sysfs", {}).get(key, {})
        if not paths:
            return None
        return next(iter(paths.values()))

    def _rebaseline_if_needed(
        self, baseline: dict | None, active: dict, write: bool
    ) -> tuple[dict, bool]:
        if baseline is None:
            new_baseline = self.capture_baseline(
                previous=None, active=active, reason="first-apply"
            )
            if write:
                self.write_atomic(self.baseline_file, _json_text(new_baseline))
            return new_baseline, True
        if baseline.get("kernel_release") == self.kernel_release:
            return baseline, False
        old_release = baseline.get("kernel_release")
        new_baseline = self.capture_baseline(
            previous=baseline, active=active, reason="kernel-release-change"
        )
        new_baseline["previous_kernel_release"] = old_release
        if write:
            self.write_atomic(self.baseline_file, _json_text(new_baseline))
        print(
            f"Kernel release changed ({old_release or 'unknown'} -> "
            f"{self.kernel_release}); re-captured baseline",
            file=sys.stderr,
        )
        return new_baseline, True

    # -- apply, reset, diff ------------------------------------------------
    def _custom_or_profile_settings(self, profile: str, write: bool) -> dict[str, str]:
        if profile not in self.profiles:
            raise ProfileError(f"unknown profile: {profile}")
        if profile == "custom":
            return _validate_settings(self.read_custom(write=write), self.keys)
        return _validate_settings(self.profiles[profile]["settings"], self.keys)

    def _build_plan(
        self, profile: str, active: dict, baseline: dict, overrides: dict
    ) -> tuple[
        dict[str, str],
        dict[str, str],
        dict[str, str],
        dict[str, dict[str, str]],
        list[str],
    ]:
        previous_applied = active.get("applied", {})
        previous_restore = active.get("restore", {})
        restore_sysctl: dict[str, str] = {}
        restore_sysfs: dict[str, dict[str, str]] = {}
        unavailable: list[str] = []
        if active.get("profile") != PROFILE_NONE:
            for key in sorted(set(previous_applied) | set(previous_restore)):
                if key in overrides:
                    continue
                spec = self.keys[key]
                if spec["kind"] == "sysctl":
                    value = (baseline or {}).get("values", {}).get(key) or spec[
                        "default"
                    ]
                    try:
                        value = _validate_settings({key: value}, self.keys)[key]
                    except ProfileError:
                        value = spec["default"]
                    ok, _ = self._probe_key(key, value)
                    if ok:
                        restore_sysctl[key] = value
                    else:
                        unavailable.append(key)
                else:
                    paths = (baseline or {}).get("sysfs", {}).get(key, {})
                    clean_paths: dict[str, str] = {}
                    if isinstance(paths, dict):
                        for relative, value in sorted(paths.items()):
                            try:
                                relative = self._validate_sysfs_relative(key, relative)
                            except ProfileError:
                                continue
                            if str(value) not in spec["values"]:
                                continue
                            if self._sysfs_abs_path(relative).exists():
                                clean_paths[relative] = str(value)
                    if clean_paths:
                        restore_sysfs[key] = clean_paths
        available_overrides: dict[str, str] = {}
        for key, value in sorted(overrides.items()):
            ok, _ = self._probe_key(key, value)
            if ok:
                available_overrides[key] = value
            else:
                unavailable.append(key)
        persistent_restore = {
            key: value
            for key, value in restore_sysctl.items()
            if value != self.keys[key]["default"]
        }
        available = dict(restore_sysctl)
        available.update(available_overrides)
        for key, paths in restore_sysfs.items():
            available[key] = next(iter(paths.values()))
        return (
            available,
            persistent_restore,
            available_overrides,
            restore_sysfs,
            sorted(set(unavailable)),
        )

    def _reset_plan(self, active: dict, baseline: dict | None) -> tuple[
        dict[str, str],
        dict[str, dict[str, str]],
        dict[str, str],
    ]:
        applied = active.get("applied", {}) or {}
        restore = active.get("restore", {}) or {}
        sysctl_entries: dict[str, str] = {}
        sysfs_entries: dict[str, dict[str, str]] = {}
        display: dict[str, str] = {}
        for key in sorted(set(applied) | set(restore)):
            if key not in self.keys:
                continue
            spec = self.keys[key]
            if spec["kind"] == "sysctl":
                value = (baseline or {}).get("values", {}).get(key)
                if value is None:
                    value = restore.get(key, spec["default"])
                try:
                    value = _validate_settings({key: value}, self.keys)[key]
                except ProfileError:
                    value = spec["default"]
                sysctl_entries[key] = value
                display[key] = value
            elif key in applied:
                paths = (baseline or {}).get("sysfs", {}).get(key, {})
                clean_paths: dict[str, str] = {}
                if isinstance(paths, dict):
                    for relative, value in sorted(paths.items()):
                        try:
                            relative = self._validate_sysfs_relative(key, relative)
                        except ProfileError:
                            continue
                        if str(value) in spec["values"]:
                            clean_paths[relative] = str(value)
                if clean_paths:
                    sysfs_entries[key] = clean_paths
                    display[key] = next(iter(clean_paths.values()))
        return sysctl_entries, sysfs_entries, display

    def _restore_active_runtime(self, active: dict, baseline: dict | None) -> None:
        sysctl_entries, sysfs_entries, _ = self._reset_plan(active, baseline)
        for key, value in sorted(sysctl_entries.items()):
            path = self.sysctl_runtime_path(key)
            if path.is_file():
                try:
                    path.write_text(value + "\n", encoding="utf-8")
                except OSError as exc:
                    raise ProfileError(f"cannot restore {key}: {exc}") from exc
        for key, paths in sorted(sysfs_entries.items()):
            for relative, value in sorted(paths.items()):
                self._write_sysfs_relative(key, relative, value)

    def _sysctl_config_for(self, available: dict[str, str]) -> str:
        lines = [SYSCTL_HEADER]
        for key, value in sorted(available.items()):
            if self.keys[key]["kind"] == "sysctl":
                lines.append(f"{key} = {value}\n")
        return "".join(lines)

    def profile_scheduler(self, profile: str) -> str | None:
        if profile not in self.profiles:
            return None
        return self.profiles[profile].get("scheduler")

    def scheduler_command(self, scheduler: str | None) -> list[str] | None:
        if scheduler is None:
            return ["stop"]
        meta = self.schema.get("schedulers", {}).get(scheduler)
        if not meta:
            return None
        return ["switch", "--sched", meta["scxctl_name"], "--mode", meta["mode"]]

    def _run_scxctl(self, scheduler: str | None, quiet: bool = False) -> bool:
        command = self.scheduler_command(scheduler)
        if command is None:
            return False
        scxctl = Path(self.scxctl_bin)
        if not scxctl.is_file():
            if not quiet:
                wanted = scheduler or "kernel default (EEVDF)"
                print(
                    f"Scheduler change skipped: scxctl not found (wanted {wanted}); "
                    "kernel default scheduler remains active. Install scx-scheds "
                    "and scx-tools (optional group sched_ext) to enable sched_ext.",
                    file=sys.stderr,
                )
            return False
        try:
            result = subprocess.run([str(scxctl), *command], check=False)
        except OSError as exc:
            if not quiet:
                print(f"Scheduler change skipped: {exc}", file=sys.stderr)
            return False
        if result.returncode != 0:
            if not quiet:
                print(
                    "Scheduler change did not complete "
                    f"(scxctl exit {result.returncode}); falling back to the "
                    "kernel default scheduler if scxctl stop succeeds.",
                    file=sys.stderr,
                )
            if command[0] == "switch":
                try:
                    subprocess.run([str(scxctl), "stop"], check=False)
                except OSError:
                    pass
            return False
        return True

    def _restore_previous_scheduler(self, scheduler: str | None) -> None:
        try:
            self._run_scxctl(scheduler, quiet=True)
        except ProfileError as exc:
            print(
                f"Warning: could not restore previous scheduler: {exc}",
                file=sys.stderr,
            )

    def _apply_scheduler(
        self,
        desired: str | None,
        previous: str | None,
        quiet: bool = False,
    ) -> tuple[bool, str | None]:
        if desired is None:
            if previous is None:
                return False, None
            if self._run_scxctl(None, quiet=quiet):
                return True, None
            return False, previous
        if self._run_scxctl(desired, quiet=quiet):
            return True, desired
        return False, None

    def gamemode_hook(self, action: str) -> dict:
        if action not in ("start", "end"):
            raise ProfileError(f"unknown gamemode hook action: {action}")
        if action == "start":
            target = self.schema.get("gamemode", {}).get("start_scheduler")
        else:
            active = self.load_active(write=False)
            target = self.profile_scheduler(active.get("profile", PROFILE_NONE))
        changed = self._run_scxctl(target, quiet=True)
        return {"action": action, "scheduler": target, "changed": changed}

    def _manifest(self, profile: str) -> dict:
        preset = self.profiles[profile]
        return {
            "packages": list(preset.get("packages", [])),
            "aur_packages": list(preset.get("aur_packages", [])),
            "services": list(preset.get("services", [])),
            "optional_groups": {
                name: list(packages)
                for name, packages in preset.get("optional_groups", {}).items()
            },
        }

    def resolve_groups(
        self, profile: str, groups: list[str] | None
    ) -> tuple[list[str], list[str]]:
        if profile not in self.profiles:
            raise ProfileError(f"unknown profile: {profile}")
        optional = self._manifest(profile)["optional_groups"]
        selected: list[str] = []
        for name in groups or []:
            if name == "all":
                for group in optional:
                    if group not in selected:
                        selected.append(group)
                continue
            if name not in optional:
                raise ProfileError(f"unknown optional group for {profile}: {name}")
            if name not in selected:
                selected.append(name)
        packages: list[str] = []
        for name in selected:
            for package in optional[name]:
                if package not in packages:
                    packages.append(package)
        return selected, packages

    def _package_service_plan(
        self, profile: str, previous_profile: str, groups: list[str] | None
    ) -> dict:
        manifest = self._manifest(profile)
        selected, group_packages = self.resolve_groups(profile, groups)
        repo = list(manifest["packages"])
        for package in group_packages:
            if package not in repo:
                repo.append(package)
        enable = list(manifest["services"])
        previous_services = (
            self._manifest(previous_profile)["services"]
            if previous_profile in self.profiles
            else []
        )
        disable = [service for service in previous_services if service not in enable]
        return {
            "repo": repo,
            "aur": list(manifest["aur_packages"]),
            "enable": enable,
            "disable": disable,
            "selected_groups": selected,
            "optional_groups": manifest["optional_groups"],
        }

    def _print_apply_plan(
        self,
        profile: str,
        plan: dict,
        *,
        boot: bool,
        no_packages: bool,
        no_services: bool,
        no_scheduler: bool = False,
    ) -> None:
        print(f"Profile plan: {profile}")
        desired_scheduler = plan.get("scheduler")
        previous_scheduler = plan.get("previous_scheduler")
        scheduler_suffix = " (skipped: --no-scheduler)" if no_scheduler else ""
        if desired_scheduler is not None:
            command = self.scheduler_command(desired_scheduler) or []
            command_text = "scxctl " + " ".join(command) if command else "unavailable"
            print(
                f"Scheduler: {desired_scheduler} ({command_text}; fallback: "
                f"kernel default EEVDF if scxctl is missing or fails){scheduler_suffix}"
            )
        elif previous_scheduler is not None:
            print("Scheduler: kernel default (EEVDF) (scxctl stop)" + scheduler_suffix)
        else:
            print("Scheduler: kernel default (EEVDF)")
        package_suffix = ""
        if boot:
            package_suffix = " (skipped: boot apply)"
        elif no_packages:
            package_suffix = " (skipped: --no-packages)"
        if plan["repo"]:
            print("Packages to install: " + " ".join(plan["repo"]) + package_suffix)
        if plan["aur"]:
            print(
                "AUR packages (not installed automatically): " + " ".join(plan["aur"])
            )
        if plan["optional_groups"]:
            groups_text = ", ".join(
                f"{name} ({' '.join(packages) or 'empty'})"
                for name, packages in plan["optional_groups"].items()
            )
            selected_text = ", ".join(plan["selected_groups"]) or "none"
            print(f"Optional groups: {groups_text}; selected: {selected_text}")
        service_suffix = ""
        if boot:
            service_suffix = " (skipped: boot apply)"
        elif no_services:
            service_suffix = " (skipped: --no-services)"
        if plan["enable"]:
            print("Services to enable: " + " ".join(plan["enable"]) + service_suffix)
        if plan["disable"]:
            print("Services to disable: " + " ".join(plan["disable"]) + service_suffix)
        if not (plan["repo"] or plan["aur"] or plan["enable"] or plan["disable"]):
            print("No package or service changes")

    def _apply_packages(self, packages: list[str]) -> list[dict]:
        if not packages:
            return []
        command = "sudo pacman -S --needed " + " ".join(packages)
        pending = [
            {
                "action": "packages",
                "items": list(packages),
                "command": command,
            }
        ]
        pacman = Path(self.pacman_bin)
        if not pacman.is_file():
            print(
                "Package installation skipped: pacman not found; install after boot: "
                + command,
                file=sys.stderr,
            )
            return pending
        try:
            result = subprocess.run(
                [str(pacman), "-S", "--needed", "--noconfirm", *packages],
                check=False,
            )
        except OSError as exc:
            print(
                f"Package installation skipped: {exc}; install after boot: " + command,
                file=sys.stderr,
            )
            return pending
        if result.returncode != 0:
            print(
                "Package installation did not complete (offline or repository error); "
                "profile settings were applied. Install after boot: " + command,
                file=sys.stderr,
            )
            return pending
        return []

    def _apply_services(self, enable: list[str], disable: list[str]) -> list[dict]:
        if not enable and not disable:
            return []
        systemctl = Path(self.systemctl_bin)
        if not systemctl.is_file():
            print("Service changes skipped: systemctl not found", file=sys.stderr)
            return [
                {
                    "action": "services",
                    "enable": list(enable),
                    "disable": list(disable),
                    "command": "systemctl enable --now " + " ".join(enable + disable),
                }
            ]
        pending: list[dict] = []
        enable_ok = True
        if enable:
            try:
                result = subprocess.run(
                    [str(systemctl), "enable", "--now", *enable], check=False
                )
            except OSError as exc:
                print(f"Service changes (enable) skipped: {exc}", file=sys.stderr)
                enable_ok = False
            else:
                if result.returncode != 0:
                    print(
                        "Service changes (enable) did not complete for: "
                        + " ".join(enable),
                        file=sys.stderr,
                    )
                    enable_ok = False
            if not enable_ok:
                pending.append(
                    {
                        "action": "services",
                        "enable": list(enable),
                        "command": "systemctl enable --now " + " ".join(enable),
                    }
                )
        if disable:
            if enable and not enable_ok:
                print(
                    "Service changes (disable) skipped because enable failed: "
                    + " ".join(disable),
                    file=sys.stderr,
                )
                pending.append(
                    {
                        "action": "services",
                        "disable": list(disable),
                        "command": "systemctl disable --now " + " ".join(disable),
                    }
                )
            else:
                try:
                    result = subprocess.run(
                        [str(systemctl), "disable", "--now", *disable],
                        check=False,
                    )
                except OSError as exc:
                    print(f"Service changes (disable) skipped: {exc}", file=sys.stderr)
                else:
                    if result.returncode != 0:
                        print(
                            "Service changes (disable) did not complete for: "
                            + " ".join(disable),
                            file=sys.stderr,
                        )
                    else:
                        return pending
                pending.append(
                    {
                        "action": "services",
                        "disable": list(disable),
                        "command": "systemctl disable --now " + " ".join(disable),
                    }
                )
        return pending

    def _ensure_scx_loader(self, desired: str | None) -> list[dict]:
        if desired is None or not Path(self.scxctl_bin).is_file():
            return []
        systemctl = Path(self.systemctl_bin)
        if not systemctl.is_file():
            return []
        try:
            result = subprocess.run(
                [str(systemctl), "enable", "--now", "scx_loader.service"],
                check=False,
            )
        except OSError as exc:
            print(f"scx_loader.service could not be enabled: {exc}", file=sys.stderr)
            return []
        if result.returncode != 0:
            print(
                "scx_loader.service could not be enabled; scxctl may still work "
                "if the service is already active.",
                file=sys.stderr,
            )
            return [
                {
                    "action": "services",
                    "enable": ["scx_loader.service"],
                    "command": "systemctl enable --now scx_loader.service",
                }
            ]
        return []

    def apply(
        self,
        profile: str,
        dry_run: bool = False,
        boot: bool = False,
        no_packages: bool = False,
        no_services: bool = False,
        no_scheduler: bool = False,
        groups: list[str] | None = None,
    ) -> dict:
        if profile not in self.profiles:
            raise ProfileError(f"unknown profile: {profile}")
        if not dry_run and os.geteuid() != 0:
            raise ProfileError("applying a profile requires root")
        self.resolve_groups(profile, groups)
        if dry_run:
            overrides = self._custom_or_profile_settings(profile, write=False)
            active = self.load_active(write=False)
            baseline = self.load_baseline(write=False)
            baseline, _ = self._rebaseline_if_needed(baseline, active, write=False)
            previous_profile = active.get("profile", PROFILE_NONE)
            previous_scheduler = active.get("scheduler")
            desired_scheduler = self.profile_scheduler(profile)
            plan = self._package_service_plan(profile, previous_profile, groups)
            plan["scheduler"] = desired_scheduler
            plan["previous_scheduler"] = previous_scheduler
            (
                available,
                persistent_restore,
                available_overrides,
                restore_sysfs,
                unavailable,
            ) = self._build_plan(profile, active, baseline, overrides)
            config_entries = {**persistent_restore, **available_overrides}
            config = self._sysctl_config_for(config_entries)
            print(f"Profile: {profile} ({PROFILE_NAMES.get(profile, profile)})")
            print(config, end="")
            for key, value in sorted(config_entries.items()):
                if self.keys[key]["kind"] == "sysfs":
                    print(f"# sysfs: {key} = {value}")
            for key, paths in sorted(restore_sysfs.items()):
                for relative, value in sorted(paths.items()):
                    print(f"# sysfs restore: {relative} = {value}")
            if unavailable:
                print("# Unavailable: " + ", ".join(sorted(unavailable)))
            self._print_apply_plan(
                profile,
                plan,
                boot=boot,
                no_packages=no_packages,
                no_services=no_services,
                no_scheduler=no_scheduler,
            )
            return {
                "profile": profile,
                "available": available,
                "unavailable": unavailable,
                "plan": plan,
            }

        file_snapshot = self._snapshot_files(self._state_snapshot_paths())
        try:
            active = self.load_active(write=True)
            baseline = self.load_baseline(write=True)
            overrides = self._custom_or_profile_settings(profile, write=True)
            baseline, _ = self._rebaseline_if_needed(baseline, active, write=True)
            previous_profile = active.get("profile", PROFILE_NONE)
            previous_scheduler = active.get("scheduler")
            desired_scheduler = self.profile_scheduler(profile)
            plan = self._package_service_plan(profile, previous_profile, groups)
            plan["scheduler"] = desired_scheduler
            plan["previous_scheduler"] = previous_scheduler
            (
                available,
                persistent_restore,
                available_overrides,
                restore_sysfs,
                unavailable,
            ) = self._build_plan(profile, active, baseline, overrides)
        except Exception as exc:
            self._restore_files(file_snapshot)
            if isinstance(exc, ProfileError):
                raise
            raise ProfileError(f"cannot prepare profile {profile}: {exc}") from exc
        restore_sysctl = {
            key: value
            for key, value in available.items()
            if self.keys[key]["kind"] == "sysctl" and key not in available_overrides
        }
        config_entries = {**persistent_restore, **available_overrides}
        if unavailable:
            print(
                "Unavailable on this kernel: " + ", ".join(sorted(unavailable)),
                file=sys.stderr,
            )
        config = self._sysctl_config_for(config_entries)
        self._print_apply_plan(
            profile,
            plan,
            boot=boot,
            no_packages=no_packages,
            no_services=no_services,
            no_scheduler=no_scheduler,
        )
        runtime_keys = (
            set(available_overrides)
            | set(restore_sysctl)
            | set(restore_sysfs)
            | set(persistent_restore)
            | set(active.get("applied", {}))
            | set(active.get("restore", {}))
        )
        runtime_snapshot = self._snapshot_runtime(runtime_keys)
        scheduler_attempted = False
        scheduler_changed = False
        scheduler_actual = previous_scheduler
        pending_actions: list[dict] = []
        try:
            if not boot and not no_packages:
                pending_actions.extend(self._apply_packages(plan["repo"]))
            self.write_atomic(self.sysctl_file, config)
            for key, value in sorted(restore_sysctl.items()):
                self._write_runtime_key(key, value)
            for key, paths in sorted(restore_sysfs.items()):
                for relative, value in sorted(paths.items()):
                    self._write_sysfs_relative(key, relative, value)
            for key, value in sorted(available_overrides.items()):
                self._write_runtime_key(key, value)
            if (
                self.root == Path("/")
                and any(self.keys[key]["kind"] == "sysctl" for key in config_entries)
                and Path(self.sysctl_bin).is_file()
            ):
                subprocess.run(
                    [self.sysctl_bin, "-p", str(self.sysctl_file)],
                    check=True,
                )
            if not boot and not no_services:
                pending_actions.extend(self._ensure_scx_loader(desired_scheduler))
            if no_scheduler:
                scheduler_actual = previous_scheduler
            else:
                scheduler_attempted = True
                scheduler_changed, scheduler_actual = self._apply_scheduler(
                    desired_scheduler, previous_scheduler
                )
            if not boot and not no_services:
                pending_actions.extend(
                    self._apply_services(plan["enable"], plan["disable"])
                )
            active_state = {
                "schema_version": STATE_SCHEMA_VERSION,
                "profile": profile,
                "kernel_release": self.kernel_release,
                "applied": available_overrides,
                "restore": persistent_restore,
                "scheduler": scheduler_actual,
                "scheduler_target": desired_scheduler,
                "groups": list(plan["selected_groups"]),
                "pending": False,
                "pending_actions": pending_actions,
                "source": "boot" if boot else "apply",
                "updated_at": _now(),
            }
            self.write_atomic(self.active_file, _json_text(active_state))
        except Exception as exc:
            self._restore_runtime_snapshot(runtime_snapshot)
            self._restore_files(file_snapshot)
            if scheduler_attempted and scheduler_changed:
                self._restore_previous_scheduler(previous_scheduler)
            if isinstance(exc, ProfileError):
                raise
            raise ProfileError(f"cannot apply profile {profile}: {exc}") from exc
        print(f"Applied MuliOS {profile} profile" + (" at boot" if boot else ""))
        return {
            "profile": profile,
            "available": available,
            "unavailable": unavailable,
            "plan": plan,
            "scheduler": scheduler_actual,
            "pending_actions": pending_actions,
        }

    def reset(self, dry_run: bool = False) -> dict:
        if not dry_run and os.geteuid() != 0:
            raise ProfileError("resetting a profile requires root")
        if dry_run:
            baseline = self.load_baseline(write=False)
            active = self.load_active(write=False)
            previous_profile = active.get("profile", PROFILE_NONE)
            previous_scheduler = active.get("scheduler")
            previous_services = (
                self._manifest(previous_profile)["services"]
                if previous_profile in self.profiles
                else []
            )
            _, _, restore_entries = self._reset_plan(active, baseline)
            print("Reset MuliOS profile (dry run)")
            print(f"Active profile: {previous_profile}")
            for key, value in sorted(restore_entries.items()):
                print(f"restore {key} = {value}")
            if previous_services:
                print("Services to disable: " + " ".join(previous_services))
            if previous_scheduler is not None:
                print("Scheduler: kernel default (EEVDF) (scxctl stop)")
            else:
                print("Scheduler: kernel default (EEVDF)")
            if self.sysctl_file.exists():
                print(f"remove {self.sysctl_file}")
            return {"restore": restore_entries, "disable_services": previous_services}

        preview_active = self.load_active(write=False)
        if (
            preview_active.get("profile", PROFILE_NONE) == PROFILE_NONE
            and not preview_active.get("applied")
            and not preview_active.get("restore")
            and preview_active.get("scheduler") is None
            and not self.sysctl_file.exists()
        ):
            print("Reset MuliOS profile")
            return {"restore": {}}

        file_snapshot = self._snapshot_files(self._state_snapshot_paths())
        baseline = self.load_baseline(write=True)
        active = self.load_active(write=True)
        previous_profile = active.get("profile", PROFILE_NONE)
        previous_scheduler = active.get("scheduler")
        previous_services = (
            self._manifest(previous_profile)["services"]
            if previous_profile in self.profiles
            else []
        )
        sysctl_entries, sysfs_entries, restore_entries = self._reset_plan(
            active, baseline
        )
        runtime_snapshot = self._snapshot_runtime(
            set(sysctl_entries) | set(sysfs_entries)
        )
        scheduler_attempted = False
        scheduler_changed = False
        scheduler_actual = previous_scheduler
        try:
            for key, value in sorted(sysctl_entries.items()):
                self._write_runtime_key(key, value)
            for key, paths in sorted(sysfs_entries.items()):
                for relative, value in sorted(paths.items()):
                    self._write_sysfs_relative(key, relative, value)
            if self.sysctl_file.exists():
                self.sysctl_file.unlink()
            if previous_scheduler is not None:
                scheduler_attempted = True
                scheduler_changed, scheduler_actual = self._apply_scheduler(
                    None, previous_scheduler
                )
            pending_actions = (
                self._apply_services([], previous_services) if previous_services else []
            )
            active_state = self._empty_active("reset")
            active_state.update(
                kernel_release=self.kernel_release,
                scheduler=scheduler_actual,
                scheduler_target=None,
                pending_actions=pending_actions,
                updated_at=_now(),
            )
            self.write_atomic(self.active_file, _json_text(active_state))
        except Exception as exc:
            self._restore_runtime_snapshot(runtime_snapshot)
            self._restore_files(file_snapshot)
            if scheduler_attempted and scheduler_changed:
                self._restore_previous_scheduler(previous_scheduler)
            if isinstance(exc, ProfileError):
                raise
            raise ProfileError(f"cannot reset profile: {exc}") from exc
        print("Reset MuliOS profile")
        return {"restore": restore_entries}

    def diff_data(self, profile: str) -> list[dict]:
        if profile not in self.profiles:
            raise ProfileError(f"unknown profile: {profile}")
        active = self.load_active(write=False)
        overrides = self._custom_or_profile_settings(profile, write=False)
        baseline = self.load_baseline(write=False)
        if baseline is None:
            baseline = self.capture_baseline(
                previous=None, active=active, reason="diff"
            )
        previous_applied = active.get("applied", {})
        previous_restore = active.get("restore", {})
        keys = sorted(set(previous_applied) | set(previous_restore) | set(overrides))
        changes = []
        for key in keys:
            before = self.read_key(key)
            if before is None:
                before = previous_applied.get(key, "unavailable")
            if key in overrides:
                after = overrides[key]
            elif key in previous_restore:
                after = previous_restore[key]
            else:
                after = self._baseline_scalar(baseline, key) or before
            if before != after:
                spec = self.keys[key]
                changes.append(
                    {
                        "key": key,
                        "before": before,
                        "after": after,
                        "unit": spec.get("unit", ""),
                        "kind": spec["kind"],
                        "description": spec.get("description", ""),
                    }
                )
        return changes

    def diff(self, profile: str) -> list[str]:
        lines = []
        for change in self.diff_data(profile):
            unit = change["unit"]
            suffix = f" {unit}" if unit else ""
            lines.append(
                f"{change['key']}: {change['before']} -> " f"{change['after']}{suffix}"
            )
        return lines

    # -- preview and status ------------------------------------------------
    def preview(self, profile: str, groups: list[str] | None = None) -> dict:
        if profile not in self.profiles:
            raise ProfileError(f"unknown profile: {profile}")
        overrides = self._custom_or_profile_settings(profile, write=False)
        active = self.load_active(write=False)
        baseline = self.load_baseline(write=False)
        baseline_needs_rebaseline = bool(
            baseline and baseline.get("kernel_release") != self.kernel_release
        )
        if baseline is None:
            baseline = self.capture_baseline(
                previous=None, active=active, reason="preview"
            )
        elif baseline_needs_rebaseline:
            baseline = self.capture_baseline(
                previous=baseline, active=active, reason="preview-rebaseline"
            )
        selected_groups, group_packages = self.resolve_groups(profile, groups)
        manifest = self._manifest(profile)
        repo_packages = list(manifest["packages"])
        for package in group_packages:
            if package not in repo_packages:
                repo_packages.append(package)
        previous_profile = active.get("profile", PROFILE_NONE)
        previous_services = (
            self._manifest(previous_profile)["services"]
            if previous_profile in self.profiles
            else []
        )
        enable_services = list(manifest["services"])
        disable_services = [
            service for service in previous_services if service not in enable_services
        ]
        previous_scheduler = active.get("scheduler")
        desired_scheduler = self.profile_scheduler(profile)
        if desired_scheduler is not None:
            scheduler_cmd = self.scheduler_command(desired_scheduler)
        elif previous_scheduler is not None:
            scheduler_cmd = self.scheduler_command(None)
        else:
            scheduler_cmd = None
        previous_applied = active.get("applied", {})
        previous_restore = active.get("restore", {})
        keys = sorted(set(previous_applied) | set(previous_restore) | set(overrides))
        sysctl_changes = []
        sysfs_changes = []
        unavailable = []
        for key in keys:
            spec = self.keys[key]
            current = self.read_key(key)
            if current is None:
                current = previous_applied.get(key, "unavailable")
            if key in overrides:
                proposed = overrides[key]
            elif key in previous_restore:
                proposed = previous_restore[key]
            else:
                proposed = self._baseline_scalar(baseline, key) or current
            ok, reason = self._probe_key(key, proposed)
            if not ok:
                unavailable.append({"key": key, "reason": reason, "proposed": proposed})
            if current != proposed:
                change = {
                    "key": key,
                    "kind": spec["kind"],
                    "current": current,
                    "proposed": proposed,
                    "unit": spec.get("unit", ""),
                    "available": ok,
                }
                if not ok:
                    change["reason"] = reason
                if spec["kind"] == "sysctl":
                    sysctl_changes.append(change)
                else:
                    sysfs_changes.append(change)
        conflicts = self._conflicting_sysctl_files()
        conflicting_keys = sorted(
            {key for found in conflicts.values() for key in found}
        )
        warnings = []
        if unavailable:
            warnings.append(
                "Unavailable on this kernel: "
                + ", ".join(item["key"] for item in unavailable)
            )
        if manifest["aur_packages"]:
            warnings.append(
                "AUR packages are not installed automatically; install manually: "
                + " ".join(manifest["aur_packages"])
            )
        if conflicting_keys:
            warnings.append(
                "Other sysctl files also define managed keys: "
                + ", ".join(conflicting_keys)
            )
        optional_groups = {
            name: list(packages)
            for name, packages in manifest["optional_groups"].items()
        }
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "profile": profile,
            "name": PROFILE_NAMES.get(profile, profile),
            "description": self.profiles[profile]["description"],
            "settings": overrides,
            "changes": {"sysctl": sysctl_changes, "sysfs": sysfs_changes},
            "unavailable": unavailable,
            "conflicts": conflicts,
            "packages": {
                "repo": repo_packages,
                "aur": list(manifest["aur_packages"]),
                "optional_groups": optional_groups,
                "selected_groups": selected_groups,
                "group_packages": group_packages,
            },
            "services": {
                "enable": enable_services,
                "disable": disable_services,
            },
            "scheduler": {
                "profile": desired_scheduler,
                "previous": previous_scheduler,
                "command": ["scxctl", *scheduler_cmd] if scheduler_cmd else None,
                "scxctl_available": Path(self.scxctl_bin).is_file(),
                "fallback": "kernel default (EEVDF)",
            },
            "cost": {
                "repo_packages": len(repo_packages),
                "aur_packages": len(manifest["aur_packages"]),
                "services": len(enable_services),
                "groups_selected": len(selected_groups),
                "download_size": "unknown",
                "note": "Package download size is resolved by pacman at install time; no size is estimated here.",
            },
            "removal_policy": "No packages are removed when switching profiles; previous profile services are disabled when they are not part of the new profile.",
            "warnings": warnings,
            "baseline": {
                "kernel_release": baseline.get("kernel_release"),
                "needs_rebaseline": baseline_needs_rebaseline
                or baseline.get("kernel_release") != self.kernel_release,
                "source": baseline.get("source"),
            },
        }

    def preview_text(self, data: dict) -> str:
        lines = [
            f"Profile: {data['profile']} ({data['name']})",
            data["description"],
            "Runtime changes:",
        ]
        changes = data["changes"]["sysctl"] + data["changes"]["sysfs"]
        if not changes:
            lines.append("  no runtime setting changes")
        for change in changes:
            suffix = f" {change['unit']}" if change["unit"] else ""
            note = ""
            if not change["available"]:
                note = f" [unavailable: {change.get('reason', 'not supported')}]"
            lines.append(
                f"  {change['key']}: {change['current']} -> "
                f"{change['proposed']}{suffix}{note}"
            )
        scheduler = data.get("scheduler", {})
        if scheduler.get("profile"):
            command = " ".join(scheduler.get("command") or []) or "unavailable"
            lines.append(
                f"Scheduler: {scheduler['profile']} ({command}; fallback: "
                f"{scheduler.get('fallback', 'kernel default (EEVDF)')})"
            )
            if not scheduler.get("scxctl_available", False):
                lines.append(
                    "  note: scxctl not installed; install optional group sched_ext "
                    "(scx-scheds scx-tools) or keep the kernel default EEVDF"
                )
        else:
            stop_note = " (scxctl stop)" if scheduler.get("previous") else ""
            lines.append(f"Scheduler: kernel default (EEVDF){stop_note}")
        packages = data["packages"]
        lines.append("Packages (repo): " + (" ".join(packages["repo"]) or "none"))
        lines.append("Packages (AUR, manual): " + (" ".join(packages["aur"]) or "none"))
        if packages["optional_groups"]:
            lines.append(
                "Optional groups: "
                + ", ".join(
                    f"{name} ({' '.join(items) or 'empty'})"
                    for name, items in packages["optional_groups"].items()
                )
            )
        lines.append(
            "Services to enable: " + (" ".join(data["services"]["enable"]) or "none")
        )
        lines.append(
            "Services to disable: " + (" ".join(data["services"]["disable"]) or "none")
        )
        lines.append(
            f"Cost: {data['cost']['repo_packages']} repo packages, "
            f"{data['cost']['aur_packages']} AUR packages, "
            f"{data['cost']['services']} services; download size {data['cost']['download_size']}"
        )
        lines.append(f"Removal policy: {data['removal_policy']}")
        if data["warnings"]:
            lines.append("Warnings:")
            for warning in data["warnings"]:
                lines.append(f"  {warning}")
        return "\n".join(lines)

    def status_data(self) -> dict:
        info = self.collect_doctor()
        current = {}
        for key in self.keys:
            value = self.read_key(key)
            if value is not None:
                current[key] = value
        active = info["active"]
        baseline = info["baseline"]
        active_scheduler = active.get("scheduler")
        target_scheduler = active.get(
            "scheduler_target",
            self.profile_scheduler(active.get("profile", PROFILE_NONE)),
        )
        status_scheduler_cmd = (
            self.scheduler_command(target_scheduler)
            if target_scheduler is not None
            else None
        )
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "active_profile": active.get("profile", PROFILE_NONE),
            "active_source": active.get("source"),
            "pending": bool(active.get("pending", False)),
            "groups": active.get("groups", []),
            "pending_actions": active.get("pending_actions", []),
            "kernel_release": info["kernel_release"],
            "target_kernel": info["target_kernel"],
            "applied": active.get("applied", {}),
            "restore": active.get("restore", {}),
            "scheduler": {
                "active": active_scheduler,
                "profile": target_scheduler,
                "target": target_scheduler,
                "confirmed": bool(active_scheduler == target_scheduler),
                "command": (
                    ["scxctl", *status_scheduler_cmd] if status_scheduler_cmd else None
                ),
                "scxctl_available": Path(self.scxctl_bin).is_file(),
            },
            "current": current,
            "baseline": baseline,
            "needs_rebaseline": bool(
                baseline and baseline.get("kernel_release") != self.kernel_release
            ),
            "state_files": info["state_files"],
            "kernel_config": {
                "path": info["config_path"],
                "available": bool(info["config_path"]),
            },
            "unavailable_keys": info["unavailable"],
            "conflicts": info["conflicts"],
            "mshield": info["mshield"],
            "service": info["service"],
            "profiles": list(self.profiles),
            "custom_keys": info["custom_keys"],
        }

    def status_text(self, data: dict) -> str:
        lines = [
            f"Active profile: {data['active_profile']}",
            f"Kernel: {data['kernel_release']}",
            f"Applied keys: {len(data['applied'])}; restore keys: {len(data['restore'])}",
        ]
        if data.get("pending"):
            lines.append("Pending: selected profile has not been applied yet")
        if data.get("groups"):
            lines.append("Optional groups: " + ", ".join(data["groups"]))
        baseline = data["baseline"]
        if baseline:
            lines.append(
                f"Baseline: kernel {baseline.get('kernel_release') or 'unknown'}, "
                f"source {baseline.get('source')}"
            )
        else:
            lines.append("Baseline: not captured")
        if data["needs_rebaseline"]:
            lines.append("Rebaseline needed: yes (kernel release changed)")
        lines.append(
            "Unavailable keys: " + (", ".join(data["unavailable_keys"]) or "none")
        )
        scheduler = data.get("scheduler", {})
        scheduler_command_text = " ".join(scheduler.get("command") or []) or "default"
        lines.append(
            f"Scheduler: active {scheduler.get('active') or 'kernel default (EEVDF)'} "
            f"(profile target: {scheduler.get('profile') or 'kernel default (EEVDF)'}, "
            f"{scheduler_command_text}; scxctl "
            f"{'available' if scheduler.get('scxctl_available') else 'not installed'})"
        )
        lines.append(f"Profile service: {data['service']}")
        return "\n".join(lines)

    # -- custom ------------------------------------------------------------
    def set_custom(self, items: list[str], unset: list[str] | None = None) -> int:
        if os.geteuid() != 0:
            raise ProfileError("editing custom settings requires root")
        settings = dict(self.read_custom(write=False))
        for item in items:
            if "=" not in item:
                raise ProfileError(f"expected KEY=VALUE, got {item}")
            key, value = item.split("=", 1)
            settings[key] = value
        for key in unset or []:
            if key not in self.keys:
                raise ProfileError(f"unsupported kernel setting: {key}")
            settings.pop(key, None)
        settings = _validate_settings(settings, self.keys)
        state = {"schema_version": STATE_SCHEMA_VERSION, "values": settings}
        # Migrate legacy custom state only after the new values validate.
        self.read_custom(write=True)
        self.write_atomic(self.custom_file, _json_text(state))
        print(f"Saved {len(settings)} custom settings")
        return len(settings)

    # -- export / import ---------------------------------------------------
    def export_state(self) -> dict:
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "exported_by": "mulios-profile",
            "target_kernel": self.schema.get("target_kernel"),
            "active": self.load_active(write=False),
            "baseline": self.load_baseline(write=False),
            "custom": self.load_custom(write=False),
        }

    def import_state(
        self, path: Path, dry_run: bool = False, apply_active: bool = True
    ) -> dict:
        data = self._read_json(path, None)
        if data is None:
            raise ProfileError(f"import file not found: {path}")
        if not isinstance(data, dict):
            raise ProfileError("import file must be a JSON object")
        if data.get("schema_version") != STATE_SCHEMA_VERSION:
            raise ProfileError("unsupported import schema version")
        if "active" not in data:
            raise ProfileError("import file is missing required field: active")
        active = self._normalize_active(data.get("active"))
        if "custom" not in data:
            raise ProfileError("import file is missing required field: custom")
        custom = self._normalize_custom(data.get("custom"))
        if "baseline" not in data:
            raise ProfileError("import file is missing required field: baseline")
        baseline_raw = data.get("baseline")
        baseline = (
            self._normalize_baseline(baseline_raw) if baseline_raw is not None else None
        )
        if (
            active.get("profile") != PROFILE_NONE
            and active.get("profile") not in self.profiles
        ):
            raise ProfileError(
                f"import has unknown active profile: {active.get('profile')}"
            )
        if dry_run:
            print("Import MuliOS profile state (dry run)")
            print(f"Active profile: {active.get('profile', PROFILE_NONE)}")
            print(
                f"Baseline keys: {len(baseline.get('values', {})) if baseline else 0}"
            )
            print(f"Custom keys: {len(custom.get('values', {}))}")
            return {"active": active, "baseline": baseline, "custom": custom}
        if os.geteuid() != 0:
            raise ProfileError("importing profile state requires root")
        file_snapshot = self._snapshot_files(self._state_snapshot_paths())
        runtime_snapshot = self._snapshot_runtime(set(self.keys))
        old_active = self.load_active(write=False)
        old_baseline = self.load_baseline(write=False)
        previous_scheduler = old_active.get("scheduler")
        scheduler_changed = False
        try:
            if (
                old_active.get("profile", PROFILE_NONE) != PROFILE_NONE
                or old_active.get("applied")
                or old_active.get("restore")
                or self.sysctl_file.exists()
            ):
                self._restore_active_runtime(old_active, old_baseline)
                if self.sysctl_file.exists():
                    self.sysctl_file.unlink()
            if previous_scheduler is not None:
                changed, _ = self._apply_scheduler(None, previous_scheduler, quiet=True)
                scheduler_changed = changed
            if baseline is not None:
                self.write_atomic(self.baseline_file, _json_text(baseline))
            elif self.baseline_file.exists():
                self.baseline_file.unlink()
            self.write_atomic(self.custom_file, _json_text(custom))
            self.write_atomic(self.active_file, _json_text(active))
            if apply_active and active.get("profile") != PROFILE_NONE:
                self.apply(active["profile"], no_packages=True, no_services=True)
            print("Imported MuliOS profile state")
            return {"active": active, "baseline": baseline, "custom": custom}
        except Exception as exc:
            self._restore_runtime_snapshot(runtime_snapshot)
            self._restore_files(file_snapshot)
            if scheduler_changed and previous_scheduler is not None:
                self._restore_previous_scheduler(previous_scheduler)
            if isinstance(exc, ProfileError):
                raise
            raise ProfileError(f"cannot import profile state: {exc}") from exc

    # -- doctor ------------------------------------------------------------
    def kernel_config_path(self) -> Path | None:
        override = os.environ.get("MULIOS_PROFILE_KERNEL_CONFIG")
        if override:
            path = Path(override)
            return path if path.is_file() else None
        candidates = [
            self.root / "boot" / f"config-{self.kernel_release}",
            self.root / "lib/modules" / self.kernel_release / "build" / ".config",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        proc_config = self.root / "proc/config.gz"
        if proc_config.is_file():
            return proc_config
        return None

    def read_kernel_config(self) -> tuple[str | None, dict[str, str]]:
        path = self.kernel_config_path()
        if path is None:
            return None, {}
        try:
            if path.name == "config.gz":
                text = gzip.decompress(path.read_bytes()).decode("utf-8", "replace")
            else:
                text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return str(path), {"__error__": str(exc)}
        config: dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("CONFIG_") and "=" in line:
                name, value = line.split("=", 1)
                config[name] = value.strip()
            elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
                name = line[2 : -len(" is not set")].strip()
                config[name] = "n"
        return str(path), config

    def _missing_kernel_requirements(
        self, key: str, config: dict[str, str]
    ) -> list[str]:
        if not config:
            return []
        missing = []
        for requirement in self.keys[key].get("requires", []):
            kind = requirement.get("kind")
            if kind == "kernel":
                symbol = requirement["symbol"]
                if config.get(symbol) not in ("y", "m"):
                    missing.append(symbol)
            elif kind == "kernel_any":
                symbols = requirement.get("symbols", [])
                if symbols and not any(config.get(s) in ("y", "m") for s in symbols):
                    missing.extend(symbols)
        return missing

    def _conflicting_sysctl_files(self) -> dict[str, list[str]]:
        conflicts: dict[str, list[str]] = {}
        schema_sysctls = {
            key for key, spec in self.keys.items() if spec["kind"] == "sysctl"
        }
        candidates: list[tuple[str, Path]] = [
            ("/etc/sysctl.conf", self.root / "etc/sysctl.conf"),
        ]
        for directory in (
            "etc/sysctl.d",
            "run/sysctl.d",
            "usr/lib/sysctl.d",
        ):
            base = self.root / directory
            if base.is_dir():
                for path in sorted(base.glob("*.conf")):
                    relative = "/" + str(path.relative_to(self.root))
                    if relative == "/etc/sysctl.d/90-mulios-profile.conf":
                        continue
                    candidates.append((relative, path))
        for label, path in candidates:
            if not path.is_file():
                continue
            found = []
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                line = line.split("#", 1)[0].strip()
                if "=" not in line:
                    continue
                key = line.split("=", 1)[0].strip()
                if key in schema_sysctls and key not in found:
                    found.append(key)
            if found:
                conflicts[label] = found
        return conflicts

    def _profile_service_enabled(self) -> str:
        link = (
            self.root
            / "etc/systemd/system/multi-user.target.wants/mulios-profile.service"
        )
        if link.exists() or link.is_symlink():
            return "enabled"
        if self.root == Path("/") and Path(self.systemctl_bin).is_file():
            try:
                result = subprocess.run(
                    [self.systemctl_bin, "is-enabled", "mulios-profile.service"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                state = result.stdout.strip()
                if state:
                    return state
            except (OSError, subprocess.SubprocessError):
                pass
        return "not detected"

    def mshield_status(self, config: dict[str, str]) -> dict:
        lsm_text = self._read_text(self.root / "sys/kernel/security/lsm")
        lsm_list = [
            part.strip() for part in (lsm_text or "").split(",") if part.strip()
        ]
        cmdline = self._read_text(self.root / "proc/cmdline") or ""
        boot_params = {}
        for token in cmdline.split():
            if token.startswith("mshield.") and "=" in token:
                name, value = token.split("=", 1)
                boot_params[name] = value
        log_text = self.kernel_log_text
        if log_text is None:
            if self.root == Path("/") and Path(self.dmesg_bin).is_file():
                try:
                    result = subprocess.run(
                        [self.dmesg_bin],
                        capture_output=True,
                        text=True,
                        timeout=3,
                        check=False,
                    )
                    log_text = result.stdout
                except (OSError, subprocess.SubprocessError):
                    log_text = ""
            else:
                log_text = ""
        effective: dict[str, str] = {}
        floor: dict[str, str] = {}
        ignored: dict[str, dict[str, str]] = {}
        legacy_effective: dict[str, str] = {}
        for line in log_text.splitlines():
            if "MShield" not in line:
                continue
            lower = line.lower()
            ignored_match = re.search(
                r"ignoring\s+(ptrace_scope|read_scope)\s*=\s*(\d+)"
                r"\s+below\s+compiled\s+policy\s+floor\s+(\d+)",
                line,
                re.IGNORECASE,
            )
            if ignored_match:
                scope_key = ignored_match.group(1).lower()
                requested = ignored_match.group(2)
                floor_value = ignored_match.group(3)
                ignored[scope_key] = {
                    "requested": requested,
                    "floor": floor_value,
                }
                floor.setdefault(scope_key, floor_value)
                continue
            if "compiled policy floor" in lower:
                for scope_key in ("ptrace_scope", "read_scope"):
                    match = re.search(rf"{scope_key}\s*[=:]\s*(\d+)", line)
                    if match:
                        floor[scope_key] = match.group(1)
                continue
            if "effective" in lower:
                for scope_key in ("ptrace_scope", "read_scope"):
                    match = re.search(rf"{scope_key}\s*[=:]\s*(\d+)", line)
                    if match:
                        effective[scope_key] = match.group(1)
                continue
            if "initialized" in lower:
                for scope_key in ("ptrace_scope", "read_scope"):
                    match = re.search(rf"{scope_key}\s*[=:]\s*(\d+)", line)
                    if match:
                        legacy_effective[scope_key] = match.group(1)
        for scope_key, value in legacy_effective.items():
            effective.setdefault(scope_key, value)
        return {
            "lsm_list": lsm_list,
            "lsm_text": lsm_text,
            "mshield_active": "mshield" in lsm_list,
            "boot_params": boot_params,
            "effective": effective,
            "floor": floor,
            "ignored": ignored,
            "selinux_compiled": (
                "y" if config.get("CONFIG_SECURITY_SELINUX") == "y" else "unknown"
            ),
            "lsm_config": config.get("CONFIG_LSM", "").strip('"') if config else "",
        }

    def collect_doctor(self) -> dict:
        config_path, config = self.read_kernel_config()
        active = self.load_active(write=False)
        baseline = self.load_baseline(write=False)
        custom = self.load_custom(write=False)
        key_rows = []
        unavailable = []
        for key in self.keys:
            values = self.read_key_values(key)
            missing_requires = self._missing_kernel_requirements(key, config)
            if values:
                value_text = ", ".join(
                    f"{path}={value}" for path, value in values.items()
                )
                state = "ok"
            else:
                state = "unavailable"
                unavailable.append(key)
                value_text = ""
            if missing_requires:
                state += (
                    " (kernel symbols missing: " + ", ".join(missing_requires) + ")"
                )
            key_rows.append((key, state, value_text))
        return {
            "kernel_release": self.kernel_release,
            "schema_version": self.schema.get("schema_version"),
            "target_kernel": self.schema.get("target_kernel"),
            "active": active,
            "baseline": baseline,
            "custom_keys": len(custom.get("values", {})),
            "config_path": config_path,
            "config": config,
            "keys": key_rows,
            "unavailable": unavailable,
            "conflicts": self._conflicting_sysctl_files(),
            "service": self._profile_service_enabled(),
            "mshield": self.mshield_status(config),
            "state_files": {
                "active": "present" if self.active_file.is_file() else "missing",
                "baseline": "present" if self.baseline_file.is_file() else "missing",
                "custom": "present" if self.custom_file.is_file() else "missing",
            },
        }

    def doctor_text(self) -> str:
        info = self.collect_doctor()
        lines = ["MuliOS profile doctor"]
        lines.append(f"Kernel: {info['kernel_release']}")
        lines.append(
            f"Schema: version {info['schema_version']} (target {info['target_kernel']})"
        )
        active = info["active"]
        active_profile = active.get("profile", PROFILE_NONE)
        applied_count = len(active.get("applied", {}))
        restore_count = len(active.get("restore", {}))
        lines.append(
            f"Active profile: {active_profile} "
            f"(applied keys: {applied_count}, restore keys: {restore_count})"
        )
        baseline = info["baseline"]
        if baseline:
            baseline_release = baseline.get("kernel_release") or "unknown"
            rebaseline_note = ""
            if baseline.get("kernel_release") != self.kernel_release:
                rebaseline_note = (
                    f" (rebaseline needed: {baseline_release} -> {self.kernel_release})"
                )
            lines.append(
                f"Baseline: kernel {baseline_release}, "
                f"captured {baseline.get('captured_at') or 'unknown'}, "
                f"source {baseline.get('source')}{rebaseline_note}"
            )
        else:
            lines.append("Baseline: not captured (captured on first apply)")
        lines.append(
            "State files: active={active}, baseline={baseline}, custom={custom}".format(
                **info["state_files"]
            )
        )
        if info["config_path"]:
            lines.append(f"Kernel config: {info['config_path']}")
        else:
            lines.append(
                "Kernel config: unavailable (pass MULIOS_PROFILE_KERNEL_CONFIG)"
            )
        lines.append("Keys:")
        for key, state, value_text in info["keys"]:
            suffix = f" [{value_text}]" if value_text else ""
            lines.append(f"  {key}: {state}{suffix}")
        if info["unavailable"]:
            lines.append("Unavailable keys: " + ", ".join(info["unavailable"]))
        else:
            lines.append("Unavailable keys: none")
        mshield = info["mshield"]
        if mshield["lsm_text"] is None:
            lines.append("MShield: unknown (LSM list file not available)")
        elif mshield["mshield_active"]:
            lines.append("MShield: active (mshield listed in /sys/kernel/security/lsm)")
        else:
            reported = mshield["lsm_text"] or "empty"
            lines.append(
                "MShield: not active (mshield not listed in /sys/kernel/security/lsm; "
                f"reported list: {reported})"
            )
        if mshield["boot_params"]:
            params = ", ".join(
                f"{key}={value}"
                for key, value in sorted(mshield["boot_params"].items())
            )
            lines.append(f"MShield boot request: {params}")
        else:
            lines.append("MShield boot request: none")
        if mshield["effective"]:
            effective = ", ".join(
                f"{key}={value}" for key, value in sorted(mshield["effective"].items())
            )
            lines.append(f"MShield log effective scope: {effective}")
        if mshield["floor"]:
            floor = ", ".join(
                f"{key}={value}" for key, value in sorted(mshield["floor"].items())
            )
            lines.append(f"MShield compiled floor: {floor}")
        else:
            lines.append(
                "MShield compiled floor: unknown (not reported in available log)"
            )
        ignored = mshield.get("ignored") or {}
        if ignored:
            details = ", ".join(
                f"{key}={item['requested']} (floor {item['floor']})"
                for key, item in sorted(ignored.items())
            )
            lines.append(
                f"MShield ignored boot requests below compiled floor: {details}"
            )
        lines.append(
            "MShield scope precedence: the compiled policy floor is the minimum; "
            "boot parameters can raise scopes but requests below the floor are "
            "ignored; effective scopes are read from the kernel log, not from "
            "boot arguments or compile-time configuration alone."
        )
        if mshield["lsm_config"]:
            lines.append(f"LSM order (CONFIG_LSM): {mshield['lsm_config']}")
            lines.append(
                "ptrace precedence: every active LSM must allow; with this order "
                "Yama runs before MShield, and Yama PR_SET_PTRACER exceptions do "
                "not bypass MShield."
            )
        if mshield["selinux_compiled"] == "y":
            active_lsms = mshield["lsm_list"]
            if active_lsms and "selinux" not in active_lsms:
                lines.append(
                    "SELinux: compiled but not selected by CONFIG_LSM; "
                    "no SELinux policy is verified by MuliOS."
                )
            else:
                lines.append(
                    "SELinux: compiled; selection in the active LSM list is not verified."
                )
        lines.append("Conflicts:")
        if info["conflicts"]:
            for path, keys in sorted(info["conflicts"].items()):
                lines.append(f"  {path}: {', '.join(keys)}")
        else:
            lines.append("  no other sysctl files define profile keys")
        tuned_detected = (self.root / "etc/tuned").exists() or (
            self.root / "etc/systemd/system/multi-user.target.wants/tuned.service"
        ).exists()
        lines.append(
            "  tuned: "
            + (
                "configuration/service present; sysctl precedence may conflict"
                if tuned_detected
                else "not detected"
            )
        )
        gamemode_configs = [
            self.root / "etc/gamemode.ini",
            self.root / "usr/share/gamemode/gamemode.ini",
        ]
        gamemode_notes = []
        for gamemode_config in gamemode_configs:
            if not gamemode_config.is_file():
                continue
            try:
                text = gamemode_config.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if "/usr/lib/mulios/gamemode-hook" in text:
                gamemode_notes.append("MuliOS start/end hooks")
            elif re.search(r"(?m)^\s*(start|end)\s*=", text):
                gamemode_notes.append(
                    "custom start/end hooks present; check for duplicate hooks"
                )
            else:
                gamemode_notes.append(
                    "configuration present (no custom start/end hooks detected)"
                )
        gamemode_note = "; ".join(gamemode_notes) if gamemode_notes else "not detected"
        lines.append(f"  gamemode: {gamemode_note}")
        active_scheduler = active.get("scheduler")
        target_scheduler = active.get(
            "scheduler_target",
            self.profile_scheduler(active.get("profile", PROFILE_NONE)),
        )
        scxctl_state = (
            "available" if Path(self.scxctl_bin).is_file() else "not installed"
        )
        target_text = (
            f"; target {target_scheduler}"
            if target_scheduler and target_scheduler != active_scheduler
            else ""
        )
        lines.append(
            f"Scheduler: {active_scheduler or 'kernel default (EEVDF)'} "
            f"(scxctl {scxctl_state}{target_text})"
        )
        lines.append(f"Profile service: {info['service']}")
        return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")

    show = commands.add_parser("show")
    show.add_argument("profile", choices=PROFILES)

    describe = commands.add_parser("describe")
    describe.add_argument("profile", choices=PROFILES)

    apply_parser = commands.add_parser("apply")
    apply_parser.add_argument("profile", nargs="?", choices=PROFILES)
    apply_parser.add_argument("--dry-run", action="store_true")
    apply_parser.add_argument("--boot", action="store_true")
    apply_parser.add_argument("--no-packages", action="store_true")
    apply_parser.add_argument("--no-services", action="store_true")
    apply_parser.add_argument("--no-scheduler", action="store_true")
    apply_parser.add_argument("--group", action="append", default=[], metavar="NAME")

    preview = commands.add_parser("preview")
    preview.add_argument("profile", choices=PROFILES)
    preview.add_argument("--json", action="store_true")
    preview.add_argument("--group", action="append", default=[], metavar="NAME")

    status = commands.add_parser("status")
    status.add_argument("--json", action="store_true")

    custom = commands.add_parser("custom")
    custom.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    custom.add_argument("--unset", action="append", default=[], metavar="KEY")

    reset = commands.add_parser("reset")
    reset.add_argument("--dry-run", action="store_true")

    diff = commands.add_parser("diff")
    diff.add_argument("profile", choices=PROFILES)
    diff.add_argument("--json", action="store_true")

    commands.add_parser("doctor")

    gamemode_hook = commands.add_parser("gamemode-hook")
    gamemode_hook.add_argument("action", choices=("start", "end"))

    commands.add_parser("export")

    import_parser = commands.add_parser("import")
    import_parser.add_argument("file")
    import_parser.add_argument("--dry-run", action="store_true")
    import_parser.add_argument("--no-apply", action="store_true")

    args = parser.parse_args(argv)
    engine = Engine()
    try:
        if args.command == "list":
            print("\n".join(engine.profiles))
        elif args.command == "show":
            settings = (
                engine.read_custom()
                if args.profile == "custom"
                else engine.profiles[args.profile]["settings"]
            )
            print(json.dumps(settings, indent=2, sort_keys=True))
        elif args.command == "describe":
            print(engine.profiles[args.profile]["description"])
        elif args.command == "apply":
            if args.boot and args.profile is not None:
                profile = args.profile
            elif args.boot:
                active = engine.load_active(write=False)
                profile = active.get("profile", "casual")
                if (
                    profile == PROFILE_NONE
                    and active.get("source", "default") == "default"
                ):
                    profile = "casual"
                if profile == PROFILE_NONE:
                    print("No profile active; nothing to apply at boot")
                    return 0
                if profile not in PROFILES:
                    raise ProfileError(f"unknown active profile: {profile}")
            else:
                profile = args.profile
                if profile is None:
                    parser.error("apply requires a profile unless --boot is used")
            engine.apply(
                profile,
                dry_run=args.dry_run,
                boot=args.boot,
                no_packages=args.no_packages,
                no_services=args.no_services,
                no_scheduler=args.no_scheduler,
                groups=args.group,
            )
        elif args.command == "preview":
            data = engine.preview(args.profile, args.group)
            if args.json:
                print(json.dumps(data, indent=2, sort_keys=True))
            else:
                print(engine.preview_text(data))
        elif args.command == "status":
            data = engine.status_data()
            if args.json:
                print(json.dumps(data, indent=2, sort_keys=True))
            else:
                print(engine.status_text(data))
        elif args.command == "custom":
            engine.set_custom(args.set, unset=args.unset)
        elif args.command == "reset":
            engine.reset(dry_run=args.dry_run)
        elif args.command == "diff":
            if args.json:
                print(
                    json.dumps(engine.diff_data(args.profile), indent=2, sort_keys=True)
                )
            else:
                lines = engine.diff(args.profile)
                print("\n".join(lines) if lines else "No differences")
        elif args.command == "doctor":
            print(engine.doctor_text())
        elif args.command == "gamemode-hook":
            engine.gamemode_hook(args.action)
        elif args.command == "export":
            print(json.dumps(engine.export_state(), indent=2, sort_keys=True))
        elif args.command == "import":
            data = engine.import_state(
                Path(args.file),
                dry_run=args.dry_run,
                apply_active=not args.no_apply,
            )
            if (
                args.no_apply
                and not args.dry_run
                and data.get("active", {}).get("profile") not in (None, PROFILE_NONE)
            ):
                print("Run mulios-profile apply " + str(data["active"]["profile"]))
        else:
            parser.error("unknown command")
    except (ProfileError, OSError, subprocess.CalledProcessError) as exc:
        print(f"mulios-profile: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
