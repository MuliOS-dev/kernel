# MuliOS Kernel

MuliOS builds one universal Linux kernel and applies workload profiles at runtime.

**Platform:** x86_64 · **Packaging:** Arch Linux PKGBUILD / makepkg

## One kernel, seven profiles

All profiles use the same kernel binary and module set.

| Profile | Purpose |
| --- | --- |
| Gaming Focused | Gaming and latency-sensitive desktop workloads |
| Code | Development, compilation and virtualization |
| AI | AI training, inference and compute |
| Study | Study, browsing and laptop power efficiency |
| Privacy | More restrictive kernel information and ptrace defaults |
| Casual | Balanced everyday desktop use |
| Custom | User-defined supported runtime settings |

Build once on Arch Linux with `makepkg -s`. The packages are `linux-mulios`, `linux-mulios-headers`, and `linux-mulios-profiles`. Do not run makepkg as root.

After installation:

```bash
sudo systemctl enable --now mulios-profile.service
sudo mulios-profile list
sudo mulios-profile apply gaming
sudo reboot
```

The last selected profile is saved and reapplied at boot. Preview changes with `mulios-profile apply gaming --dry-run`.

Custom runtime settings:

```bash
sudo mulios-profile custom --set vm.swappiness=25 --set vm.dirty_ratio=20
sudo mulios-profile apply custom
```

The profile engine changes validated runtime sysctl parameters only. Linux Kconfig `y/m/n` options are compile-time settings and cannot change in a running kernel. MuliOS Settings reads the installed Kconfig definitions, validates a separate saved configuration with Kconfiglib, and builds this same universal kernel package. It preserves MShield and shared hardware support and does not reboot automatically.

MShield remains integrated in the universal kernel. Privacy applies additional runtime restrictions where supported; this is not a substitute for a full MAC policy or security audit.
