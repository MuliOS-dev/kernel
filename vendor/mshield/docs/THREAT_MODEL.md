# MShield threat model (vendored audit baseline)

**Status:** experimental ptrace-control LSM; not independently audited; runtime
behavior UNTESTED on target hardware in this release phase.

## Objective and assets

Reduce unauthorized inspection or manipulation of one process by another on a
multi-user MuliOS system. Assets include process memory, credentials, tokens,
secrets, and confidentiality boundaries between unrelated processes and users.

## Adversaries

- An unprivileged local process attaching to an unrelated process.
- Malware running as an ordinary user and inspecting another user's processes.
- A compromised ordinary account crossing process boundaries.

## Trust assumptions

- The running kernel, booted image, and MShield code are not already compromised.
- `mshield` appears in `/sys/kernel/security/lsm`; compiling it is not enough.
- DAC, capabilities, namespaces, Yama, and other active LSMs still apply.
- Bootloader access is controlled. Someone able to pass `lsm=` can omit MShield
  or boot another kernel unless boot integrity is enforced.

## Enforced policy

- `ptrace_scope=0`: no additional MShield ptrace attach or `PTRACE_TRACEME`
  restriction.
- `ptrace_scope=1`: attach allowed for descendants or a tracer with
  `CAP_SYS_PTRACE` in the target's user namespace; `PTRACE_TRACEME` gets no
  additional restriction.
- `ptrace_scope=2`: attach and `PTRACE_TRACEME` require the capability check.
- `ptrace_scope=3`: deny attach and `PTRACE_TRACEME`.
- `ptrace_read_scope=0`: no additional `PTRACE_MODE_READ` restriction.
- `ptrace_read_scope=1`: read-mode checks allowed for descendants or a caller
  with target-namespace `CAP_SYS_PTRACE`.
- `ptrace_read_scope=2`: read-mode checks require the capability.
- `ptrace_read_scope=3`: deny read-mode checks.

The compiled policy floor is a minimum. Boot parameters may raise a scope but
are ignored when below the compiled floor, and effective scopes are read from
the kernel log. `ptrace_read_scope` covers interfaces reaching the
`ptrace_access_check` hook with `PTRACE_MODE_READ`; it is not a blanket procfs
policy.

## Out of scope

Kernel exploitation, malicious modules, physical/DMA attacks, interfaces outside
the hook, privileged control of a running kernel, booting another kernel,
general file/network/syscall abuse, and tampering with unprotected boot config.
No policy for file opens, executable loading, sockets, mounts, BPF, or module
loading. No antivirus or real-time scanner integration is provided by the LSM.

## Limitations

- A MShield allow does not override a denial by normal Linux checks or another
  LSM. Every active LSM must allow the operation.
- With `CONFIG_LSM` ordering `landlock,lockdown,yama,mshield,integrity,bpf`,
  Yama runs before MShield, and Yama `PR_SET_PTRACER` exceptions do not bypass
  MShield.
- Hooks are not a stable out-of-tree ABI; kernel upgrades require review and
  retesting. MShield uses `LSM_ID_UNDEF` and exposes no LSM context attributes.
- Restrictive read scopes can disrupt monitoring, profiling, procfs consumers,
  and debugging.
- SELinux is compiled in MuliOS configs but not selected by `CONFIG_LSM` and no
  SELinux policy is shipped; do not treat MShield or SELinux as an integrated
  MAC stack.
- Not independently audited; do not describe as fully secure.
