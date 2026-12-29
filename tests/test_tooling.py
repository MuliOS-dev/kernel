import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_script(name, filename):
    path = ROOT / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config_sanity = load_script("check_config_sanity", "check-config-sanity.py")
markdown_links = load_script("check_markdown_links", "scripts/check-markdown-links.py")


class ConfigSanityTests(unittest.TestCase):
    def write_temp(self, lines):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config.x86_64"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def minimal_lines(self):
        lines = [
            "CONFIG_MULIOS_UNIVERSAL=y",
            'CONFIG_LOCALVERSION=""',
            "# CONFIG_LOCALVERSION_AUTO is not set",
            "# CONFIG_PROC_KCORE is not set",
            "CONFIG_SECURITY=y",
            "CONFIG_SECURITY_MSHIELD=y",
            'CONFIG_LSM="landlock,lockdown,yama,mshield,integrity,bpf"',
        ]
        schema = json.loads((ROOT / "profile-schema.json").read_text(encoding="utf-8"))
        for symbol in sorted(config_sanity.schema_symbols(schema)):
            lines.append(f"{symbol}=y")
        return lines

    def test_repo_config_and_schema_pass(self):
        errors = config_sanity.validate(
            ROOT / "config.x86_64",
            ROOT / "profile-schema.json",
            ROOT / "PKGBUILD",
        )
        self.assertEqual(errors, [])

    def test_missing_schema_symbol_is_reported(self):
        config = self.write_temp(self.minimal_lines())
        lines = config.read_text(encoding="utf-8").splitlines()
        config.write_text(
            "\n".join(line for line in lines if line != "CONFIG_MMU=y") + "\n",
            encoding="utf-8",
        )
        errors = config_sanity.validate(
            config, ROOT / "profile-schema.json", ROOT / "PKGBUILD"
        )
        self.assertTrue(
            any(
                "CONFIG_MMU" in error and "does not exist" in error for error in errors
            ),
            errors,
        )

    def test_selinux_lsm_and_legacy_symbol_are_rejected(self):
        lines = self.minimal_lines()
        lines = [line for line in lines if not line.startswith("CONFIG_LSM=")]
        lines.append('CONFIG_LSM="landlock,yama,mshield,selinux,bpf"')
        lines.append("CONFIG_MULIOS_PRV=y")
        config = self.write_temp(lines)
        errors = config_sanity.validate(
            config, ROOT / "profile-schema.json", ROOT / "PKGBUILD"
        )
        self.assertTrue(any("must not select selinux" in error for error in errors))
        self.assertTrue(any("CONFIG_MULIOS_PRV" in error for error in errors))

    def test_cli_missing_symbol_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.x86_64"
            config.write_text("CONFIG_SECURITY=n\n", encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "check-config-sanity.py"),
                    "--config",
                    str(config),
                    "--schema",
                    str(ROOT / "profile-schema.json"),
                    "--pkgbuild",
                    str(ROOT / "PKGBUILD"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("config sanity:", result.stderr)


class MarkdownLinkTests(unittest.TestCase):
    def test_repo_markdown_links_pass(self):
        self.assertEqual(markdown_links.check_root(ROOT), [])

    def test_broken_relative_link_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "README.md").write_text(
                "[ok](docs/guide.md) [bad](docs/missing.md)\n",
                encoding="utf-8",
            )
            (root / "docs/guide.md").write_text("# Guide\n", encoding="utf-8")
            errors = markdown_links.check_root(root)
        self.assertEqual(len(errors), 1)
        self.assertIn("docs/missing.md", errors[0])

    def test_external_anchor_and_code_fence_links_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "doc.md").write_text(
                "[web](https://example.com) [anchor](#section) "
                "[abs](/etc/hosts)\n"
                "```\n[ignored](missing.md)\n```\n",
                encoding="utf-8",
            )
            self.assertEqual(markdown_links.check_root(root), [])


class WorkflowTests(unittest.TestCase):
    def test_kernel_workflow_has_no_stale_edition_references(self):
        workflow = (ROOT / ".github/workflows/kernel-recipe-checks.yml").read_text(
            encoding="utf-8"
        )
        for stale in ("PKGBUILD.game", "config.x86_64.game", "build/configs"):
            # The only allowed mention is the explicit absence guard.
            self.assertEqual(workflow.count(stale), 1, stale)
        self.assertNotIn("for recipe in PKGBUILD", workflow)
        self.assertNotIn("for config in config.x86_64", workflow)
        for required in (
            "black --check",
            "ruff check",
            "pytest",
            "shellcheck",
            "check-config-sanity.py",
            "scripts/check-markdown-links.py",
            "tests/qemu-mshield-smoke.sh",
            "tests/test_tooling.py",
        ):
            self.assertIn(required, workflow)

    def test_qemu_script_and_markdown_checker_exit_codes(self):
        script = ROOT / "tests/qemu-mshield-smoke.sh"
        result = subprocess.run(
            ["sh", "-n", str(script)], capture_output=True, text=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/check-markdown-links.py"), str(ROOT)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("markdown links: ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
