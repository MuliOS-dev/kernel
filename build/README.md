# Universal kernel profiles

MuliOS builds one shared x86_64 kernel. Gaming, Code, AI, Study, Privacy, Casual and Custom are runtime profiles, not separate kernel builds.

Build on Arch Linux from the repository root with `makepkg -s`. The build produces `linux-mulios`, `linux-mulios-headers`, and `linux-mulios-profiles`.

Enable boot-time profile application and select a preset:

```bash
sudo systemctl enable --now mulios-profile.service
sudo mulios-profile list
sudo mulios-profile apply gaming
```

Custom runtime sysctls are allowlisted and range-checked:

```bash
sudo mulios-profile custom --set vm.swappiness=25
sudo mulios-profile apply custom
mulios-profile apply gaming --dry-run
```

MuliOS Settings uses the installed kernel's Kconfig files and Kconfiglib to validate saved compile-time changes. It builds this same universal package and leaves the current installed kernel in place if a build or package installation fails. Runtime workload profiles never trigger a kernel rebuild.
