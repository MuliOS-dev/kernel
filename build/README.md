# Universal kernel profiles

MuliOS builds one shared x86_64 kernel. Gaming, Code, AI, Study, Privacy, Casual and Custom are runtime profiles, not separate kernel builds.

Build once from the repository root on Arch Linux: `makepkg -s`.

Enable boot-time profile application and select a preset:

```bash
sudo systemctl enable --now mulios-profile.service
sudo mulios-profile list
sudo mulios-profile apply gaming
sudo reboot
```

Custom runtime sysctls are allowlisted and range-checked:

```bash
sudo mulios-profile custom --set vm.swappiness=25
sudo mulios-profile apply custom
mulios-profile apply gaming --dry-run
```

Kconfig `y/m/n` changes require rebuilding the universal kernel. The runtime manager does not pretend compile-time options can be changed after boot; a graphical Kconfig editor and rebuild workflow remain future work.
