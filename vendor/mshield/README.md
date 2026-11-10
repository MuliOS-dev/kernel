# Vendored MShield integration

This directory contains the MShield integration snapshot used by the MuliOS kernel packaging recipes. It is vendored so kernel builds and CI do not require cross-repository access to the private `MuliOS-dev/MShield` repository.

Upstream: https://github.com/MuliOS-dev/MShield
Base snapshot: `703c35620a484f3488880e87114dde4225e409a6` (merge commit for MShield PR #3). This vendored copy also includes compiled policy floors for boot-time scope settings. The Privacy kernel profile selects a stricter read policy.
License: GPL-2.0-only. See the Linux kernel repository's `COPYING` file and the SPDX headers in source files.

Update this snapshot deliberately from an audited MShield commit, keeping the kernel recipe and tests in sync.
