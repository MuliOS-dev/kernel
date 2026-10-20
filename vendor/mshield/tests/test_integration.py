import tempfile
import unittest
from pathlib import Path

from tools.integrate_kernel import IntegrationError, configure, install

ROOT = Path(__file__).parents[1]


def make_kernel_tree(root):
    (root / "security").mkdir(parents=True)
    (root / "Makefile").write_text(
        "VERSION = 7\nPATCHLEVEL = 2\nSUBLEVEL = 3\n", encoding="utf-8"
    )
    (root / "security/Kconfig").write_text(
        'source "security/yama/Kconfig"\n'
        'source "security/integrity/Kconfig"\n',
        encoding="utf-8",
    )
    (root / "security/Makefile").write_text(
        "obj-$(CONFIG_SECURITY_YAMA)\t+= yama/\n"
        "obj-$(CONFIG_INTEGRITY)\t+= integrity/\n",
        encoding="utf-8",
    )


class IntegrationTests(unittest.TestCase):
    def test_install_is_idempotent_and_generates_both_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            kernel = Path(temp) / "linux"
            kernel.mkdir()
            make_kernel_tree(kernel)
            self.assertEqual(install(kernel, ROOT, 2, 1), (7, 2, 3))
            install(kernel, ROOT, 2, 1)
            kconfig = (kernel / "security/Kconfig").read_text()
            makefile = (kernel / "security/Makefile").read_text()
            header = (kernel / "security/mshield/mshield_policy.h").read_text()
            self.assertEqual(kconfig.count('source "security/mshield/Kconfig"'), 1)
            self.assertEqual(makefile.count("obj-$(CONFIG_SECURITY_MSHIELD)"), 1)
            self.assertIn("#define MSHIELD_DEFAULT_PTRACE_SCOPE 2", header)
            self.assertIn("#define MSHIELD_DEFAULT_READ_SCOPE 1", header)

    def test_rejects_unsupported_version(self):
        with tempfile.TemporaryDirectory() as temp:
            kernel = Path(temp) / "linux"
            kernel.mkdir()
            make_kernel_tree(kernel)
            (kernel / "Makefile").write_text(
                "VERSION = 6\nPATCHLEVEL = 12\nSUBLEVEL = 1\n",
                encoding="utf-8",
            )
            with self.assertRaises(IntegrationError):
                install(kernel, ROOT, 1)

    def test_rejects_invalid_scopes(self):
        with tempfile.TemporaryDirectory() as temp:
            kernel = Path(temp) / "linux"
            kernel.mkdir()
            make_kernel_tree(kernel)
            with self.assertRaises(IntegrationError):
                install(kernel, ROOT, 1, 4)

    def test_rejects_missing_anchor(self):
        with tempfile.TemporaryDirectory() as temp:
            kernel = Path(temp) / "linux"
            kernel.mkdir()
            make_kernel_tree(kernel)
            (kernel / "security/Kconfig").write_text(
                'mainmenu "Security"\n', encoding="utf-8"
            )
            with self.assertRaises(IntegrationError):
                install(kernel, ROOT, 1)

    def test_missing_sources_fail_before_modifying_kernel_files(self):
        with tempfile.TemporaryDirectory() as temp:
            kernel = Path(temp) / "linux"
            kernel.mkdir()
            make_kernel_tree(kernel)
            (kernel / "security/Kconfig").write_text(
                'source "security/integrity/Kconfig"\n', encoding="utf-8"
            )
            before_kconfig = (kernel / "security/Kconfig").read_text()
            with self.assertRaises(IntegrationError):
                install(kernel, Path(temp) / "missing-repo", 1)
            self.assertEqual((kernel / "security/Kconfig").read_text(), before_kconfig)

    def test_configure_sets_lsm_and_symbol_without_dropping_entries(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".config"
            config.write_text(
                "CONFIG_SECURITY=y\n"
                "CONFIG_SECURITY_SELINUX=y\n"
                "# CONFIG_SECURITY_MSHIELD is not set\n"
                'CONFIG_LSM="landlock,lockdown,yama,loadpin,safesetid,integrity,selinux,ipe,bpf"\n',
                encoding="utf-8",
            )
            configure(config)
            output = config.read_text()
            self.assertIn("CONFIG_SECURITY_MSHIELD=y", output)
            self.assertIn(
                'CONFIG_LSM="landlock,lockdown,yama,mshield,loadpin,safesetid,integrity,selinux,ipe,bpf"',
                output,
            )
            self.assertIn("CONFIG_SECURITY_SELINUX=y", output)

    def test_configure_does_not_duplicate_existing_mshield(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".config"
            config.write_text(
                'CONFIG_SECURITY=y\nCONFIG_SECURITY_MSHIELD=y\n'
                'CONFIG_LSM="landlock,yama,mshield,bpf"\n',
                encoding="utf-8",
            )
            configure(config)
            self.assertEqual(
                config.read_text().count('CONFIG_LSM="landlock,yama,mshield,bpf"'), 1
            )

    def test_configure_rejects_duplicate_symbols(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".config"
            config.write_text(
                'CONFIG_SECURITY=y\nCONFIG_SECURITY=y\nCONFIG_LSM="yama"\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(IntegrationError, "duplicate CONFIG_SECURITY"):
                configure(config)

    def test_configure_rejects_missing_lsm_list(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".config"
            config.write_text("CONFIG_SECURITY=y\nCONFIG_SECURITY_SELINUX=y\n")
            with self.assertRaisesRegex(IntegrationError, "CONFIG_LSM is missing"):
                configure(config)

    def test_configure_rejects_unenabled_selected_selinux(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".config"
            config.write_text('CONFIG_SECURITY=y\nCONFIG_LSM="yama,selinux,bpf"\n')
            with self.assertRaisesRegex(IntegrationError, "CONFIG_SECURITY_SELINUX=y"):
                configure(config)

    def test_configure_requires_security(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / ".config"
            config.write_text("CONFIG_SECURITY=n\n")
            with self.assertRaises(IntegrationError):
                configure(config)


if __name__ == "__main__":
    unittest.main()
