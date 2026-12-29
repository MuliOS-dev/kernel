#!/usr/bin/env python3
"""Check relative Markdown links without network access."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote

LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
SKIP_DIRS = {
    ".git",
    ".build",
    ".ruff_cache",
    "__pycache__",
    "build",
    "evidence",
    "linux-7.2.3",
    "linux-7.3.10",
    "node_modules",
    "output",
    "pkg",
    "src",
    "target",
    "temp",
}
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def markdown_files(root: Path) -> list[Path]:
    files = []
    for path in root.rglob("*.md"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts[:-1]):
            continue
        files.append(path)
    return sorted(files)


def check_file(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return [f"{path}: cannot read: {exc}"]
    in_fence = False
    for line_number, line in enumerate(lines, start=1):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in LINK_RE.finditer(line):
            target = match.group(1).strip()
            if (
                not target
                or target.startswith(("#", "/", "<"))
                or SCHEME_RE.match(target)
            ):
                continue
            target_path = unquote(target.split("#", 1)[0].split("?", 1)[0])
            if not target_path:
                continue
            resolved = (path.parent / target_path).resolve()
            if not resolved.exists():
                errors.append(f"{path}:{line_number}: broken markdown link: {target}")
    return errors


def check_root(root: Path) -> list[str]:
    errors: list[str] = []
    for markdown in markdown_files(root):
        errors.extend(check_file(markdown))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"markdown links: not a directory: {root}", file=sys.stderr)
        return 2
    errors = check_root(root)
    if errors:
        for error in errors:
            print(f"markdown links: {error}", file=sys.stderr)
        return 1
    print(
        f"markdown links: ok ({len(markdown_files(root))} files checked under {root})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
