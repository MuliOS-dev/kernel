import importlib.util
import tempfile
import unittest
from pathlib import Path

TOOL_PATH = Path(__file__).resolve().parents[1] / "mulios-kernel.py"
spec = importlib.util.spec_from_file_location("mulios_kernel", TOOL_PATH)
kernel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kernel)

BASE_CONFIG = [
    "CONFIG_SECURITY=y",
    "CONFIG_SECURITY_MSHIELD=y",
    "CONFIG_MODULES=y",
    "CONFIG_DRM_KMS_HELPER=y",
    'CONFIG_LSM="landlock,lockdown,yama,mshield,integrity,bpf"',
    "CONFIG_PCI=y",
    "CONFIG_USB=y",
    "CONFIG_NET=y",
    "CONFIG_BLOCK=y",
    "CONFIG_SCSI=y",
    "CONFIG_DRM=y",
    "CONFIG_EXT4_FS=y",
    "CONFIG_BTRFS_FS=y",
    "CONFIG_DRM_AMDGPU=m",
    "CONFIG_DRM_I915=m",
    "CONFIG_DRM_NOUVEAU=m",
    "CONFIG_BT=m",
    "CONFIG_WLAN=y",
    "CONFIG_SND=m",
    "CONFIG_SATA_AHCI=y",
    "CONFIG_NVME_CORE=m",
    "CONFIG_USB_STORAGE=m",
    "CONFIG_VFAT_FS=m",
    "CONFIG_XFS_FS=m",
    "CONFIG_F2FS_FS=m",
    "# CONFIG_PROC_KCORE is not set",
]


class UniversalKernelTests(unittest.TestCase):
    def write_config(self, path, lines):
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_legacy_edition_config_normalizes_to_one_universal_kernel(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".config"
            self.write_config(
                config,
                BASE_CONFIG + ["CONFIG_MULIOS_GEN=y", 'CONFIG_LOCALVERSION="-GEN"'],
            )
            kernel.configure_config(config)
            lines = config.read_text(encoding="utf-8").splitlines()
            self.assertIn("CONFIG_MULIOS_UNIVERSAL=y", lines)
            self.assertIn('CONFIG_LOCALVERSION=""', lines)
            self.assertFalse(
                any(line.startswith("CONFIG_MULIOS_GEN=") for line in lines)
            )
            kernel.validate_config(config)

    def test_nvidia_dkms_kernel_support_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".config"
            lines = [line for line in BASE_CONFIG if line != "CONFIG_MODULES=y"] + [
                "CONFIG_MULIOS_UNIVERSAL=y"
            ]
            self.write_config(config, lines)
            with self.assertRaisesRegex(
                kernel.ConfigError,
                "NVIDIA DKMS build support requires CONFIG_MODULES=y",
            ):
                kernel.validate_config(config)

    def test_mshield_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".config"
            self.write_config(
                config,
                [line for line in BASE_CONFIG if line != "CONFIG_SECURITY_MSHIELD=y"]
                + ["CONFIG_MULIOS_UNIVERSAL=y"],
            )
            with self.assertRaisesRegex(
                kernel.ConfigError, "CONFIG_SECURITY_MSHIELD=y is required"
            ):
                kernel.validate_config(config)

    def test_required_hardware_support_cannot_be_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".config"
            lines = [line for line in BASE_CONFIG if line != "CONFIG_DRM_I915=m"] + [
                "# CONFIG_DRM_I915 is not set",
                "CONFIG_MULIOS_UNIVERSAL=y",
            ]
            self.write_config(config, lines)
            with self.assertRaisesRegex(
                kernel.ConfigError, "CONFIG_DRM_I915 must be enabled"
            ):
                kernel.validate_config(config)

    def test_edition_selector_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".config"
            self.write_config(
                config,
                BASE_CONFIG + ["CONFIG_MULIOS_UNIVERSAL=y", "CONFIG_MULIOS_AI=y"],
            )
            with self.assertRaisesRegex(kernel.ConfigError, "legacy edition selector"):
                kernel.validate_config(config)

    def test_mshield_must_remain_in_active_lsm_list(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".config"
            lines = [line for line in BASE_CONFIG if not line.startswith("CONFIG_LSM=")]
            self.write_config(
                config,
                lines
                + [
                    'CONFIG_LSM="landlock,lockdown,yama,integrity,bpf"',
                    "CONFIG_MULIOS_UNIVERSAL=y",
                ],
            )
            with self.assertRaisesRegex(
                kernel.ConfigError, "active CONFIG_LSM must include mshield"
            ):
                kernel.validate_config(config)

    def test_release_hook_is_universal_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "init").mkdir()
            (root / "scripts").mkdir()
            (root / "init/Kconfig").write_text('mainmenu "Linux"\n', encoding="utf-8")
            (root / "scripts/setlocalversion").write_text(
                'echo "${KERNELVERSION}${file_localversion}${config_localversion}${LOCALVERSION}${scm_version}"\n',
                encoding="utf-8",
            )
            kconfig = root / "Kconfig.mulios"
            kconfig.write_text(
                'config MULIOS_UNIVERSAL\n\tbool "MuliOS universal kernel"\n\tdefault y\n',
                encoding="utf-8",
            )
            kernel.install(root, kconfig)
            kernel.install(root, kconfig)
            init = (root / "init/Kconfig").read_text(encoding="utf-8")
            release = (root / "scripts/setlocalversion").read_text(encoding="utf-8")
            self.assertEqual(init.count(kernel.KCONFIG_SOURCE), 1)
            self.assertEqual(
                release.count("MuliOS release identity for the one universal kernel."),
                1,
            )
            self.assertIn("%s-MULIOS\\n", release)

    def test_release_hook_replaces_legacy_edition_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "init").mkdir()
            (root / "scripts").mkdir()
            (root / "init/Kconfig").write_text('mainmenu "Linux"\n', encoding="utf-8")
            (root / "scripts/setlocalversion").write_text(
                "# MuliOS release identity: old edition suffixes\n"
                "if [ -f include/config/auto.conf ]; then\n"
                "    echo 7.3.10-MGEN\n"
                "    exit 0\n"
                "fi\n" + kernel.UPSTREAM_RELEASE_LINE + "\n",
                encoding="utf-8",
            )
            kconfig = root / "Kconfig.mulios"
            kconfig.write_text(
                'config MULIOS_UNIVERSAL\n\tbool "MuliOS universal kernel"\n\tdefault y\n',
                encoding="utf-8",
            )

            kernel.install(root, kconfig)
            release = (root / "scripts/setlocalversion").read_text(encoding="utf-8")
            self.assertNotIn("MGEN", release)
            self.assertEqual(
                release.count("MuliOS release identity for the one universal kernel."),
                1,
            )
            self.assertEqual(release.count(kernel.UPSTREAM_RELEASE_LINE), 1)


if __name__ == "__main__":
    unittest.main()
