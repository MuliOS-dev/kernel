# Testing vendored MShield

**Status:** automated parser/unit tests can run without a kernel build; QEMU and
runtime scope tests are UNTESTED until the kernel is compiled and booted.

## Automated checks (no kernel compile)

```bash
python3 -m unittest discover -s tests -v   # from vendor/mshield
python3 tools/mshield_policy.py check policies/default.conf
sh -n ../../../tests/qemu-mshield-smoke.sh
```

Vendor tests cover policy parsing, backward-compatible read-scope defaults,
configuration validation, and source integration against a synthetic kernel
tree. They do not prove that the C implementation compiles or enforces policy
correctly.

## QEMU boot smoke test (UNTESTED)

After building the MuliOS kernel image, run:

```bash
KERNEL=/path/to/vmlinuz-linux-mulios EXPECT_PTRACE_FLOOR=1 EXPECT_READ_FLOOR=0 \
  ../../../tests/qemu-mshield-smoke.sh
```

The script boots the image under QEMU with serial logging and requests scopes
below the compiled floor (`mshield.ptrace_scope=0`, `mshield.read_scope=0` by
default). It checks the serial log for `MShield: initialized`, the compiled
floor, effective scopes, and ignored below-floor requests. Optional `INITRD` or
`ROOTFS` values can boot a full test image. The script does not verify
`/sys/kernel/security/lsm` or enforce policy by itself.

## Target runtime matrix (UNTESTED)

Use a disposable VM or test system. A MShield allow does not guarantee success;
DAC or another LSM may still deny. Boot parameters can raise scopes but cannot
lower the compiled floor. Use a separately built policy (for example
`policies/development.conf`) to exercise scopes below the compiled floor.

| Setting | Test | Expected MShield decision |
| --- | --- | --- |
| `ptrace_scope=0` | Otherwise-permitted unrelated attach | No additional denial |
| `ptrace_scope=1` | Process attaches to child | Allow |
| `ptrace_scope=1` | Unprivileged attach to unrelated process | Deny |
| `ptrace_scope=1` | Tracer with target-namespace `CAP_SYS_PTRACE` | Allow by MShield |
| `ptrace_scope=2` | Unprivileged attach even to child | Deny |
| `ptrace_scope=2` | Tracer with target-namespace `CAP_SYS_PTRACE` | Allow by MShield |
| `ptrace_scope=3` | Any attach or `PTRACE_TRACEME` | Deny |
| `ptrace_read_scope=0` | Otherwise-permitted `PTRACE_MODE_READ` | No additional denial |
| `ptrace_read_scope=1` | Unprivileged read check against unrelated process | Deny |
| `ptrace_read_scope=1` | Read check against descendant | Allow |
| `ptrace_read_scope=2` | Read check without target-namespace capability | Deny |
| `ptrace_read_scope=3` | Any `PTRACE_MODE_READ` check | Deny |

## Verify activation and precedence

```bash
cat /sys/kernel/security/lsm
journalctl -k -b | grep -i MShield
mulios-profile doctor
```

Confirm `mshield` appears in the active list, the log shows compiled floor and
effective scopes, and `doctor` reports the same values and any ignored boot
requests. Keep a known-good kernel until the new kernel is validated. A clean
build or a green unit test run is not a security audit.
