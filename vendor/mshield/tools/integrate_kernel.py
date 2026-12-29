#!/usr/bin/env python3
"""Integrate MShield into a Linux 7.2.x or 7.3.x tree and configure its LSM entry."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys
import tempfile


class IntegrationError(RuntimeError):
    pass


def kernel_version(source: Path) -> tuple[int, int, int]:
    makefile = source / "Makefile"
    if not makefile.is_file():
        raise IntegrationError(f"{source} does not look like a Linux kernel source tree")
    text = makefile.read_text(encoding="utf-8", errors="replace")
    values = []
    for key in ("VERSION", "PATCHLEVEL", "SUBLEVEL"):
        match = re.search(rf"^{key}\s*=\s*(\d+)\s*$", text, re.MULTILINE)
        if not match:
            raise IntegrationError(f"could not read {key} from {makefile}")
        values.append(int(match.group(1)))
    return tuple(values)  # type: ignore[return-value]


def atomic_write(path: Path, content: str) -> None:
    """Replace a text file atomically while preserving its existing mode."""
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=f".{path.name}.", delete=False
        ) as tmp:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = Path(tmp.name)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


def add_after_anchor(text: str, anchor: str, insertion: str, label: str) -> str:
    inserted_line = insertion.strip()
    if inserted_line in text:
        if text.count(inserted_line) != 1:
            raise IntegrationError(f"duplicate MShield Kconfig entry in {label}")
        return text
    count = text.count(anchor)
    if count != 1:
        raise IntegrationError(
            f"expected exactly one integration anchor in {label}; found {count}: {anchor!r}"
        )
    return text.replace(anchor, anchor + insertion, 1)


def install(
    kernel_src: Path, repo_root: Path, scope: int, read_scope: int = 0
) -> tuple[int, int, int]:
    kernel_src, repo_root = kernel_src.resolve(), repo_root.resolve()
    version = kernel_version(kernel_src)
    if version[:2] not in ((7, 2), (7, 3)):
        raise IntegrationError(
            f"unsupported kernel {version}; this integration targets Linux 7.2.x and 7.3.x"
        )
    if scope not in range(4) or read_scope not in range(4):
        raise IntegrationError("ptrace and read scopes must be 0, 1, 2, or 3")

    kconfig = kernel_src / "security/Kconfig"
    makefile = kernel_src / "security/Makefile"
    source_dir = repo_root / "kernel/mshield"
    required_files = ("Kconfig", "Makefile", "mshield_lsm.c")
    for path in (kconfig, makefile, source_dir / "mshield_policy.h.in", *(
        source_dir / name for name in required_files
    )):
        if not path.is_file():
            raise IntegrationError(f"required integration file is missing: {path}")

    template = (source_dir / "mshield_policy.h.in").read_text(encoding="utf-8")
    if template.count("@MSHIELD_DEFAULT_PTRACE_SCOPE@") != 1:
        raise IntegrationError("ptrace scope template token must occur exactly once")
    if template.count("@MSHIELD_DEFAULT_READ_SCOPE@") != 1:
        raise IntegrationError("read scope template token must occur exactly once")
    generated = template.replace("@MSHIELD_DEFAULT_PTRACE_SCOPE@", str(scope))
    generated = generated.replace("@MSHIELD_DEFAULT_READ_SCOPE@", str(read_scope))
    if "@" in generated:
        raise IntegrationError("unexpanded token remains in generated policy header")

    ktext = kconfig.read_text(encoding="utf-8")
    ktext = add_after_anchor(
        ktext,
        'source "security/integrity/Kconfig"',
        '\nsource "security/mshield/Kconfig"',
        str(kconfig),
    )

    mtext = makefile.read_text(encoding="utf-8")
    mshield_entries = re.findall(
        r"(?m)^obj-\$\(CONFIG_SECURITY_MSHIELD\).*$", mtext
    )
    if len(mshield_entries) > 1:
        raise IntegrationError(f"duplicate MShield object entries in {makefile}")
    if mshield_entries:
        if not re.fullmatch(
            r"obj-\$\(CONFIG_SECURITY_MSHIELD\)\s*\+=\s*mshield/\s*",
            mshield_entries[0],
        ):
            raise IntegrationError(f"unexpected existing MShield object entry in {makefile}")
    else:
        match = re.search(
            r"(?m)^obj-\$\(CONFIG_SECURITY_YAMA\)\s*\+=\s*yama/\s*$",
            mtext,
        )
        if not match:
            raise IntegrationError(f"cannot locate Yama object entry in {makefile}")
        mtext = (
            mtext[:match.end()]
            + "\nobj-$(CONFIG_SECURITY_MSHIELD)\t+= mshield/"
            + mtext[match.end():]
        )

    target = kernel_src / "security/mshield"
    target.mkdir(parents=True, exist_ok=True)
    for name in required_files:
        atomic_write(target / name, (source_dir / name).read_text(encoding="utf-8"))
    atomic_write(target / "mshield_policy.h", generated)
    atomic_write(kconfig, ktext)
    atomic_write(makefile, mtext)
    return version


def config_matches(lines: list[str], name: str) -> list[int]:
    pattern = re.compile(rf"^(?:{re.escape(name)}=.*|# {re.escape(name)} is not set)$")
    return [index for index, line in enumerate(lines) if pattern.match(line)]


def configure(config_path: Path) -> None:
    if not config_path.is_file():
        raise IntegrationError(f"kernel config not found: {config_path}")
    lines = config_path.read_text(encoding="utf-8").splitlines()

    for name in (
        "CONFIG_SECURITY",
        "CONFIG_SECURITY_SELINUX",
        "CONFIG_SECURITY_MSHIELD",
        "CONFIG_LSM",
    ):
        if len(config_matches(lines, name)) > 1:
            raise IntegrationError(f"duplicate {name} entries in {config_path}")

    security = config_matches(lines, "CONFIG_SECURITY")
    if not security or lines[security[0]] != "CONFIG_SECURITY=y":
        raise IntegrationError("MShield requires CONFIG_SECURITY=y")

    lsm_matches = config_matches(lines, "CONFIG_LSM")
    if not lsm_matches:
        raise IntegrationError(
            "CONFIG_LSM is missing; run make olddefconfig with the intended kernel config first"
        )
    lsm_line = lines[lsm_matches[0]]
    match = re.fullmatch(r'CONFIG_LSM="([^"\n]*)"', lsm_line)
    if not match:
        raise IntegrationError(f"unexpected CONFIG_LSM syntax: {lsm_line}")

    entries = [entry.strip() for entry in match.group(1).split(",") if entry.strip()]
    if len(entries) != len(set(entries)):
        raise IntegrationError("CONFIG_LSM contains duplicate entries")
    if "selinux" in entries:
        selinux = config_matches(lines, "CONFIG_SECURITY_SELINUX")
        if not selinux or lines[selinux[0]] != "CONFIG_SECURITY_SELINUX=y":
            raise IntegrationError(
                "CONFIG_LSM selects selinux, but CONFIG_SECURITY_SELINUX=y is not enabled"
            )
    if "mshield" not in entries:
        if "yama" in entries:
            entries.insert(entries.index("yama") + 1, "mshield")
        else:
            entries.append("mshield")

    def set_symbol(name: str, value: str) -> None:
        matches = config_matches(lines, name)
        if matches:
            lines[matches[0]] = f"{name}={value}"
        else:
            lines.append(f"{name}={value}")

    set_symbol("CONFIG_SECURITY_MSHIELD", "y")
    set_symbol("CONFIG_LSM", '"' + ",".join(entries) + '"')
    atomic_write(config_path, "\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ip = sub.add_parser("install")
    ip.add_argument("--kernel-src", type=Path, required=True)
    ip.add_argument("--repo-root", type=Path, required=True)
    ip.add_argument("--scope", type=int, required=True)
    ip.add_argument("--read-scope", type=int, default=0)
    cp = sub.add_parser("configure")
    cp.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            version = install(
                args.kernel_src, args.repo_root, args.scope, args.read_scope
            )
            print(
                f"MShield integrated into Linux {'.'.join(map(str, version))}; "
                f"ptrace scope={args.scope}, read scope={args.read_scope}"
            )
        else:
            configure(args.config)
            print(f"Enabled MShield in {args.config}")
    except (IntegrationError, OSError, UnicodeError) as exc:
        print(f"integrate_kernel.py: error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
