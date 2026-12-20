#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# UNTESTED: QEMU boot smoke test for MShield logs and compiled floor precedence.
set -eu

usage() {
    echo "Usage: KERNEL=/path/to/vmlinuz $0" >&2
    echo "Optional: INITRD=... ROOTFS=... QEMU=qemu-system-x86_64 TIMEOUT=30" >&2
    echo "          EXPECT_PTRACE_FLOOR=1 EXPECT_READ_FLOOR=0 TEST_PTRACE_SCOPE=0 TEST_READ_SCOPE=0" >&2
}

kernel="${KERNEL:-}"
if [ -z "$kernel" ] && [ "$#" -gt 0 ]; then
    kernel="$1"
fi
if [ -z "$kernel" ] || [ ! -f "$kernel" ]; then
    usage
    exit 2
fi

qemu="${QEMU:-qemu-system-x86_64}"
timeout_seconds="${TIMEOUT:-30}"
expected_ptrace_floor="${EXPECT_PTRACE_FLOOR:-1}"
expected_read_floor="${EXPECT_READ_FLOOR:-0}"
test_ptrace_scope="${TEST_PTRACE_SCOPE:-0}"
test_read_scope="${TEST_READ_SCOPE:-0}"

if ! command -v "$qemu" >/dev/null 2>&1; then
    echo "FAIL: QEMU binary not found: $qemu" >&2
    exit 2
fi
if ! command -v timeout >/dev/null 2>&1; then
    echo "FAIL: timeout utility is required" >&2
    exit 2
fi

log="$(mktemp "${TMPDIR:-/tmp}/mshield-qemu.XXXXXX")"
cleanup() {
    rm -f "$log"
}
trap cleanup 0 1 2 15

set -- -m 1024 -smp 2 -nographic -no-reboot -kernel "$kernel"
if [ -n "${INITRD:-}" ]; then
    set -- "$@" -initrd "$INITRD"
fi
append="console=ttyS0 earlycon=uart8250,io,0x3f8 ignore_loglevel panic=-1"
append="$append mshield.ptrace_scope=$test_ptrace_scope mshield.read_scope=$test_read_scope"
if [ -n "${ROOTFS:-}" ]; then
    set -- "$@" -drive "file=$ROOTFS,format=raw,if=virtio"
    append="root=/dev/vda rw $append"
fi
set -- "$@" -append "$append"

timeout "$timeout_seconds" "$qemu" "$@" >"$log" 2>&1 || true

fail() {
    echo "FAIL: $1" >&2
    grep -E 'MShield|Kernel panic' "$log" | tail -20 >&2 || true
    exit 1
}

grep -q "MShield: initialized" "$log" ||
    fail "MShield initialization line missing from serial log"
grep -q "MShield: compiled policy floor ptrace_scope=$expected_ptrace_floor read_scope=$expected_read_floor" "$log" ||
    fail "compiled policy floor line did not match expected $expected_ptrace_floor/$expected_read_floor"
grep -q "MShield: effective ptrace_scope=" "$log" ||
    fail "effective scope line missing from serial log"
if [ "$test_ptrace_scope" -lt "$expected_ptrace_floor" ]; then
    grep -q "MShield: ignoring ptrace_scope=$test_ptrace_scope below compiled policy floor $expected_ptrace_floor" "$log" ||
        fail "below-floor ptrace_scope request was not logged as ignored"
fi
if [ "$test_read_scope" -lt "$expected_read_floor" ]; then
    grep -q "MShield: ignoring read_scope=$test_read_scope below compiled policy floor $expected_read_floor" "$log" ||
        fail "below-floor read_scope request was not logged as ignored"
fi

echo "PASS: MShield boot logs and floor precedence verified in QEMU (UNTESTED on target hardware)"
