#!/usr/bin/env python3
"""Parser and validator for MShield's small policy format."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

SCOPE_NAMES = {0: "off", 1: "descendants", 2: "capability-only", 3: "deny-all"}
SUPPORTED_KEYS = {"ptrace_scope", "ptrace_read_scope"}
OPTIONAL_DEFAULTS = {"ptrace_read_scope": 0}


class PolicyError(ValueError):
    pass


def parse_policy(path: str | Path) -> dict[str, int]:
    policy_path = Path(path)
    try:
        content = policy_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PolicyError(f"cannot read {policy_path}: {exc}") from exc

    values: dict[str, int] = {}
    for line_number, original in enumerate(content.splitlines(), 1):
        line = original.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" not in line:
            raise PolicyError(f"{policy_path}:{line_number}: expected key=value")
        key, raw = (part.strip() for part in line.split("=", 1))
        if not key or not raw:
            raise PolicyError(f"{policy_path}:{line_number}: empty key or value")
        if key not in SUPPORTED_KEYS:
            raise PolicyError(f"{policy_path}:{line_number}: unsupported setting {key!r}")
        if key in values:
            raise PolicyError(f"{policy_path}:{line_number}: duplicate setting {key!r}")
        try:
            value = int(raw, 10)
        except ValueError as exc:
            raise PolicyError(
                f"{policy_path}:{line_number}: {key} must be an integer from 0 to 3"
            ) from exc
        if value not in SCOPE_NAMES:
            raise PolicyError(
                f"{policy_path}:{line_number}: {key} must be an integer from 0 to 3"
            )
        values[key] = value

    if "ptrace_scope" not in values:
        raise PolicyError(f"{policy_path}: missing required setting: ptrace_scope")
    for key, default in OPTIONAL_DEFAULTS.items():
        values.setdefault(key, default)
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("check", "cmdline", "scope", "read-scope"):
        p = sub.add_parser(command)
        p.add_argument("policy", type=Path)
    sub.add_parser("list")
    args = parser.parse_args(argv)

    if args.command == "list":
        for number, name in SCOPE_NAMES.items():
            print(f"{number}: {name}")
        return 0

    try:
        policy = parse_policy(args.policy)
    except PolicyError as exc:
        print(f"mshield-policy: error: {exc}", file=sys.stderr)
        return 2

    scope = policy["ptrace_scope"]
    read_scope = policy["ptrace_read_scope"]
    if args.command == "check":
        print(
            f"OK: {args.policy}: ptrace_scope={scope} ({SCOPE_NAMES[scope]}), "
            f"ptrace_read_scope={read_scope} ({SCOPE_NAMES[read_scope]})"
        )
    elif args.command == "cmdline":
        print(f"mshield.ptrace_scope={scope} mshield.read_scope={read_scope}")
    elif args.command == "read-scope":
        print(read_scope)
    else:
        print(scope)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
