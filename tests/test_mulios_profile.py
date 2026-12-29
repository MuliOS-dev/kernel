import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SPEC_PATH = Path(__file__).resolve().parents[1] / "mulios-profile.py"
spec = importlib.util.spec_from_file_location("mulios_profile", SPEC_PATH)
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)

KERNEL_RELEASE = "7.3.10-MULIOS"

SYSCTL_DEFAULTS = {
    "vm.swappiness": "60",
    "vm.dirty_background_ratio": "10",
    "vm.dirty_ratio": "20",
    "vm.vfs_cache_pressure": "100",
    "vm.max_map_count": "65530",
    "vm.compaction_proactiveness": "20",
    "net.core.busy_poll": "0",
    "kernel.dmesg_restrict": "0",
    "kernel.kptr_restrict": "0",
    "kernel.perf_event_paranoid": "2",
    "kernel.yama.ptrace_scope": "0",
    "kernel.split_lock_mitigate": "1",
}


class ProfileTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.euid = mock.patch.object(profile.os, "geteuid", return_value=0)
        self.euid.start()
        self.addCleanup(self.euid.stop)
        self.engine = self.make_engine()
        self.create_runtime()

    def make_engine(self, kernel_release=KERNEL_RELEASE):
        return profile.Engine(
            self.root,
            kernel_release=kernel_release,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(self.root / "bin/systemctl"),
            pacman_bin=str(self.root / "bin/pacman"),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(self.root / "bin/scxctl"),
        )

    def write_file(self, relative, content):
        path = self.root / relative.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def read_file(self, relative):
        return (self.root / relative.lstrip("/")).read_text(encoding="utf-8")

    def create_runtime(self):
        for key, value in SYSCTL_DEFAULTS.items():
            self.write_file("proc/sys/" + key.replace(".", "/"), value + "\n")
        for cpu in ("cpu0", "cpu1"):
            base = f"sys/devices/system/cpu/{cpu}/cpufreq/"
            self.write_file(base + "energy_performance_preference", "default\n")
            self.write_file(
                base + "energy_performance_available_preferences",
                "performance balance_performance balance_power power default\n",
            )
        self.write_file(
            "sys/module/pcie_aspm/parameters/policy",
            "[default] powersave performance\n",
        )
        self.write_file("sys/module/zswap/parameters/enabled", "Y\n")

    def fake_bin(self, name, body):
        path = self.root / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def runtime_value(self, key):
        return self.engine.read_key(key)

    def config_keys(self):
        lines = self.read_file("etc/sysctl.d/90-mulios-profile.conf").splitlines()
        return [
            line.split("=", 1)[0].strip()
            for line in lines
            if line.strip() and not line.lstrip().startswith("#")
        ]

    def baseline(self):
        return json.loads(self.read_file("etc/mulios-profile/baseline.json"))

    def active(self):
        return json.loads(self.read_file("etc/mulios-profile/active.json"))


class SchemaTests(ProfileTestBase):
    def test_seven_profiles_exist_in_documented_order(self):
        self.assertEqual(
            list(profile.PROFILES),
            ["gaming", "code", "ai", "study", "privacy", "casual", "custom"],
        )

    def test_all_presets_validate(self):
        for settings in profile.PROFILES.values():
            profile.validate(settings)

    def test_every_supported_profile_has_a_description(self):
        self.assertEqual(set(profile.PROFILE_DESCRIPTIONS), set(profile.PROFILES))
        self.assertTrue(
            all(text.strip() for text in profile.PROFILE_DESCRIPTIONS.values())
        )
        for name, preset in profile.SCHEMA["profiles"].items():
            if name != "custom":
                self.assertTrue(preset["name"].strip())
                self.assertEqual(
                    preset["description"], profile.PROFILE_DESCRIPTIONS[name]
                )

    def test_schema_targets_release_7_3_10_mulios(self):
        self.assertEqual(profile.SCHEMA["target_kernel"], "7.3.10-MULIOS")
        self.assertEqual(profile.SCHEMA["schema_version"], 1)

    def test_unknown_setting_is_rejected(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate({"kernel.unknown": "1"})

    def test_out_of_range_value_is_rejected(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate({"vm.swappiness": "201"})

    def test_enum_value_is_validated(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate({"cpu.epp": "turbo"})
        profile.validate({"cpu.epp": "balance_performance"})

    def test_background_dirty_ratio_cannot_exceed_dirty_ratio(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate(
                {"vm.dirty_background_ratio": "30", "vm.dirty_ratio": "20"}
            )

    def test_split_lock_mitigate_is_custom_only_and_defaults_enabled(self):
        spec = profile.KEYS["kernel.split_lock_mitigate"]
        self.assertEqual(spec["default"], "1")
        self.assertEqual(spec["min"], 0)
        self.assertEqual(spec["max"], 1)
        for name, settings in profile.PROFILES.items():
            self.assertNotIn("kernel.split_lock_mitigate", settings, name)
        profile.validate({"kernel.split_lock_mitigate": "0"})

    def test_schema_keys_have_descriptions_rationale_and_requirements(self):
        for key, spec in profile.KEYS.items():
            self.assertTrue(spec["description"].strip(), key)
            self.assertTrue(spec["rationale"].strip(), key)
            self.assertTrue(spec["safe_runtime"], key)
            self.assertTrue(spec.get("requires"), key)

    def test_switching_profiles_restores_unmodified_baseline_values(self):
        baseline = {"kernel.dmesg_restrict": "0", "vm.swappiness": "60"}
        settings = profile.effective_settings("casual", baseline)
        self.assertEqual(settings["kernel.dmesg_restrict"], "0")
        self.assertEqual(settings["vm.swappiness"], "60")


class ApplyTests(ProfileTestBase):
    def test_first_apply_captures_baseline_and_writes_only_profile_keys(self):
        self.engine.apply("gaming")
        baseline = self.baseline()
        self.assertEqual(baseline["schema_version"], 1)
        self.assertEqual(baseline["kernel_release"], KERNEL_RELEASE)
        self.assertEqual(baseline["source"], "first-apply")
        self.assertTrue(baseline["captured_at"])
        self.assertEqual(baseline["values"]["vm.swappiness"], "60")
        self.assertEqual(baseline["sources"]["vm.swappiness"], "proc-sys")
        self.assertEqual(
            baseline["sysfs"]["cpu.epp"][
                "/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"
            ],
            "default",
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "10")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "1048576")
        self.assertEqual(self.runtime_value("vm.compaction_proactiveness"), "0")
        self.assertEqual(self.runtime_value("net.core.busy_poll"), "50")
        self.assertEqual(self.runtime_value("cpu.epp"), "performance")
        self.assertEqual(self.runtime_value("pcie.aspm"), "performance")
        self.assertEqual(self.runtime_value("zswap.enabled"), "Y")
        config_keys = self.config_keys()
        self.assertIn("vm.swappiness", config_keys)
        self.assertIn("vm.max_map_count", config_keys)
        self.assertNotIn("kernel.dmesg_restrict", config_keys)
        self.assertNotIn("kernel.kptr_restrict", config_keys)
        self.assertNotIn("cpu.epp", config_keys)
        active = self.active()
        self.assertEqual(active["profile"], "gaming")
        self.assertEqual(active["applied"]["vm.swappiness"], "10")
        self.assertEqual(active["applied"]["cpu.epp"], "performance")
        self.assertEqual(active["restore"], {})

    def test_switch_restores_previous_keys_and_does_not_write_stale_values(self):
        self.engine.apply("gaming")
        self.engine.apply("casual")
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "65530")
        self.assertEqual(self.runtime_value("vm.compaction_proactiveness"), "20")
        self.assertEqual(self.runtime_value("net.core.busy_poll"), "0")
        self.assertEqual(self.runtime_value("cpu.epp"), "balance_performance")
        self.assertEqual(self.runtime_value("pcie.aspm"), "default")
        self.assertEqual(
            self.config_keys(),
            [
                "vm.dirty_background_ratio",
                "vm.dirty_ratio",
                "vm.swappiness",
                "vm.vfs_cache_pressure",
            ],
        )
        self.assertNotIn(
            "vm.max_map_count = 1048576",
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"),
        )
        self.assertEqual(self.active()["profile"], "casual")
        self.assertEqual(self.active()["restore"], {})

    def test_non_default_baseline_restoration_is_persisted(self):
        self.write_file("proc/sys/vm/max_map_count", "70000\n")
        self.engine.apply("gaming")
        self.assertEqual(self.baseline()["values"]["vm.max_map_count"], "70000")
        self.engine.apply("casual")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "70000")
        self.assertIn("vm.max_map_count", self.config_keys())
        self.assertIn(
            "vm.max_map_count = 70000",
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"),
        )
        self.assertEqual(self.active()["restore"]["vm.max_map_count"], "70000")

    def test_apply_is_idempotent(self):
        self.engine.apply("gaming")
        baseline_before = self.read_file("etc/mulios-profile/baseline.json")
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        applied_before = self.active()["applied"]
        self.engine.apply("gaming")
        self.assertEqual(
            self.read_file("etc/mulios-profile/baseline.json"), baseline_before
        )
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(self.active()["applied"], applied_before)

    def test_reset_restores_baseline_and_removes_managed_sysctl_file(self):
        self.write_file("proc/sys/vm/max_map_count", "70000\n")
        self.engine.apply("gaming")
        self.engine.reset()
        self.assertFalse((self.root / "etc/sysctl.d/90-mulios-profile.conf").exists())
        self.assertEqual(self.active()["profile"], "none")
        self.assertEqual(self.active()["applied"], {})
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "70000")
        self.assertEqual(self.runtime_value("cpu.epp"), "default")
        self.assertEqual(self.runtime_value("pcie.aspm"), "default")
        self.assertEqual(self.baseline()["values"]["vm.swappiness"], "60")

    def test_dry_run_writes_nothing_and_reports_unavailable_keys(self):
        (self.root / "proc/sys/vm/compaction_proactiveness").unlink()
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.engine.apply("gaming", dry_run=True)
        self.assertIn("Profile: gaming (Gaming)", out.getvalue())
        self.assertIn("vm.swappiness = 10", out.getvalue())
        self.assertIn("# sysfs: cpu.epp = performance", out.getvalue())
        self.assertIn("# Unavailable: vm.compaction_proactiveness", out.getvalue())
        self.assertFalse((self.root / "etc/mulios-profile").exists())
        self.assertFalse((self.root / "etc/sysctl.d/90-mulios-profile.conf").exists())
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")

    def test_apply_requires_root(self):
        with (
            mock.patch.object(profile.os, "geteuid", return_value=1000),
            self.assertRaisesRegex(profile.ProfileError, "requires root"),
        ):
            self.engine.apply("gaming")
        self.assertFalse((self.root / "etc/mulios-profile").exists())

    def test_unsupported_cpu_epp_preference_is_skipped(self):
        for cpu in ("cpu0", "cpu1"):
            self.write_file(
                f"sys/devices/system/cpu/{cpu}/cpufreq/energy_performance_available_preferences",
                "performance balance_performance balance_power default\n",
            )
        self.engine.set_custom(["cpu.epp=power"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.engine.apply("custom", dry_run=True)
        self.assertIn("# Unavailable: cpu.epp", out.getvalue())
        self.engine.apply("custom")
        self.assertEqual(self.runtime_value("cpu.epp"), "default")
        self.assertNotIn("cpu.epp", self.active()["applied"])

    def test_pcie_aspm_bracket_list_and_zswap_boolean_apply_and_revert(self):
        self.engine.set_custom(["pcie.aspm=powersave", "zswap.enabled=N"])
        self.engine.apply("custom")
        self.assertEqual(self.runtime_value("pcie.aspm"), "powersave")
        self.assertEqual(self.runtime_value("zswap.enabled"), "N")
        self.assertEqual(
            self.baseline()["sysfs"]["pcie.aspm"][
                "/sys/module/pcie_aspm/parameters/policy"
            ],
            "default",
        )
        self.assertEqual(
            self.baseline()["sysfs"]["zswap.enabled"][
                "/sys/module/zswap/parameters/enabled"
            ],
            "Y",
        )
        self.engine.apply("casual")
        self.assertEqual(self.runtime_value("pcie.aspm"), "default")
        self.assertEqual(self.runtime_value("zswap.enabled"), "Y")

    def test_boot_apply_without_state_defaults_to_casual(self):
        out = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
        ):
            result = profile.main(["apply", "--boot"])
        self.assertEqual(result, 0)
        self.assertEqual(self.active()["profile"], "casual")
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")

    def test_boot_apply_after_reset_is_a_no_op(self):
        self.engine.apply("gaming")
        self.engine.reset()
        config_before = (
            self.read_file("etc/sysctl.d/90-mulios-profile.conf")
            if (self.root / "etc/sysctl.d/90-mulios-profile.conf").exists()
            else None
        )
        active_before = self.read_file("etc/mulios-profile/active.json")
        out = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
        ):
            result = profile.main(["apply", "--boot"])
        self.assertEqual(result, 0)
        self.assertIn("No profile active", out.getvalue())
        self.assertIsNone(config_before)
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )


class MigrationTests(ProfileTestBase):
    def write_legacy_state(self, baseline=None, active=None, custom=None):
        if baseline is not None:
            self.write_file("etc/mulios-profile/baseline.json", json.dumps(baseline))
        if active is not None:
            self.write_file("etc/mulios-profile/active.json", json.dumps(active))
        if custom is not None:
            self.write_file("etc/mulios-profile/custom.json", json.dumps(custom))

    def test_legacy_state_migrates_with_backups_and_pollution_guard(self):
        self.write_file("proc/sys/vm/swappiness", "10\n")
        self.write_file("proc/sys/vm/max_map_count", "1048576\n")
        self.write_file("proc/sys/vm/dirty_background_ratio", "5\n")
        self.write_file("proc/sys/vm/dirty_ratio", "15\n")
        self.write_file("proc/sys/vm/vfs_cache_pressure", "50\n")
        self.write_file("proc/sys/vm/compaction_proactiveness", "0\n")
        self.write_file("proc/sys/net/core/busy_poll", "50\n")
        self.write_file(
            "etc/sysctl.d/90-mulios-profile.conf",
            "# Managed by mulios-profile; do not edit.\n"
            "net.core.busy_poll = 50\n"
            "vm.compaction_proactiveness = 0\n"
            "vm.dirty_background_ratio = 5\n"
            "vm.dirty_ratio = 15\n"
            "vm.max_map_count = 1048576\n"
            "vm.swappiness = 10\n"
            "vm.vfs_cache_pressure = 50\n",
        )
        self.write_legacy_state(
            baseline={"vm.swappiness": "10", "vm.max_map_count": "65530"},
            active={"profile": "gaming"},
            custom={"vm.swappiness": "25"},
        )
        self.engine.apply("gaming")
        baseline = self.baseline()
        self.assertEqual(baseline["schema_version"], 1)
        self.assertEqual(baseline["kernel_release"], KERNEL_RELEASE)
        self.assertEqual(baseline["source"], "kernel-release-change")
        self.assertIsNone(baseline["previous_kernel_release"])
        self.assertEqual(baseline["values"]["vm.swappiness"], "60")
        self.assertEqual(baseline["sources"]["vm.swappiness"], "schema-default")
        self.assertEqual(baseline["values"]["vm.max_map_count"], "65530")
        self.assertEqual(
            baseline["sources"]["vm.max_map_count"], "carried-previous-baseline"
        )
        self.assertTrue(
            (self.root / "etc/mulios-profile/baseline.json.v0.bak").exists()
        )
        self.assertTrue((self.root / "etc/mulios-profile/active.json.v0.bak").exists())
        old_baseline = json.loads(
            self.read_file("etc/mulios-profile/baseline.json.v0.bak")
        )
        self.assertEqual(
            old_baseline, {"vm.swappiness": "10", "vm.max_map_count": "65530"}
        )
        custom = self.engine.load_custom(write=True)
        self.assertEqual(custom["schema_version"], 1)
        self.assertEqual(custom["values"]["vm.swappiness"], "25")
        self.assertTrue((self.root / "etc/mulios-profile/custom.json.v0.bak").exists())

    def test_legacy_baseline_unpolluted_value_different_from_applied_is_carried(self):
        self.write_legacy_state(
            baseline={"vm.swappiness": "42"},
            active={"profile": "gaming"},
        )
        self.write_file(
            "etc/sysctl.d/90-mulios-profile.conf",
            "vm.swappiness = 10\n",
        )
        self.write_file("proc/sys/vm/swappiness", "10\n")
        self.engine.apply("gaming")
        baseline = self.baseline()
        self.assertEqual(baseline["values"]["vm.swappiness"], "42")
        self.assertEqual(
            baseline["sources"]["vm.swappiness"], "carried-previous-baseline"
        )

    def test_kernel_change_rebaselines_without_losing_clean_baseline(self):
        self.engine.apply("gaming")
        self.engine2 = self.make_engine(kernel_release="7.2.4-MULIOS")
        self.engine2.load_baseline()  # sanity: readable before rebaseline
        self.engine2.apply("gaming")
        baseline = self.baseline()
        self.assertEqual(baseline["kernel_release"], "7.2.4-MULIOS")
        self.assertEqual(baseline["previous_kernel_release"], KERNEL_RELEASE)
        self.assertEqual(baseline["source"], "kernel-release-change")
        self.assertEqual(baseline["values"]["vm.swappiness"], "60")
        self.assertEqual(
            baseline["sources"]["vm.swappiness"], "carried-previous-baseline"
        )
        self.assertEqual(
            baseline["sysfs"]["cpu.epp"][
                "/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"
            ],
            "default",
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "10")

    def test_kernel_change_preserves_clean_baseline_equal_to_applied_value(self):
        self.write_file("proc/sys/vm/swappiness", "10\n")
        self.engine.apply("gaming")
        self.assertEqual(self.baseline()["values"]["vm.swappiness"], "10")
        self.engine2 = self.make_engine(kernel_release="7.2.4-MULIOS")
        self.engine2.apply("gaming")
        self.assertEqual(self.baseline()["values"]["vm.swappiness"], "10")
        self.assertEqual(
            self.baseline()["sources"]["vm.swappiness"], "carried-previous-baseline"
        )

    def test_custom_legacy_migration_and_unset(self):
        self.write_file(
            "etc/mulios-profile/custom.json", json.dumps({"vm.swappiness": "25"})
        )
        self.engine.set_custom(
            ["kernel.split_lock_mitigate=0"], unset=["vm.swappiness"]
        )
        custom = self.engine.load_custom()
        self.assertEqual(custom["schema_version"], 1)
        self.assertEqual(custom["values"], {"kernel.split_lock_mitigate": "0"})
        self.assertTrue((self.root / "etc/mulios-profile/custom.json.v0.bak").exists())
        self.engine.set_custom([], unset=["vm.swappiness"])
        self.assertEqual(
            self.engine.load_custom()["values"], {"kernel.split_lock_mitigate": "0"}
        )
        with self.assertRaisesRegex(profile.ProfileError, "unsupported kernel setting"):
            self.engine.set_custom([], unset=["kernel.unknown"])
        with self.assertRaises(profile.ProfileError):
            self.engine.set_custom(["vm.swappiness=999"])

    def test_custom_apply_and_switch_restores_previous_profile(self):
        self.engine.set_custom(
            ["vm.swappiness=25", "kernel.split_lock_mitigate=0", "cpu.epp=power"]
        )
        self.engine.apply("gaming")
        self.engine.apply("custom")
        self.assertEqual(self.runtime_value("vm.swappiness"), "25")
        self.assertEqual(self.runtime_value("kernel.split_lock_mitigate"), "0")
        self.assertEqual(self.runtime_value("cpu.epp"), "power")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "65530")
        self.assertEqual(self.active()["profile"], "custom")
        self.engine.set_custom([], unset=["kernel.split_lock_mitigate"])
        self.engine.apply("custom")
        self.assertEqual(self.runtime_value("kernel.split_lock_mitigate"), "1")

    def test_custom_editing_requires_root(self):
        with (
            mock.patch.object(profile.os, "geteuid", return_value=1000),
            self.assertRaisesRegex(profile.ProfileError, "requires root"),
        ):
            self.engine.set_custom(["vm.swappiness=25"])


class DiffTests(ProfileTestBase):
    def test_diff_reports_runtime_to_proposed_changes(self):
        self.engine.apply("casual")
        lines = self.engine.diff("gaming")
        self.assertIn("vm.swappiness: 60 -> 10 percent", lines)
        self.assertIn("vm.max_map_count: 65530 -> 1048576 maps", lines)
        self.assertIn("cpu.epp: balance_performance -> performance policy", lines)
        self.assertEqual(self.engine.diff("casual"), [])

    def test_diff_does_not_write_state(self):
        self.engine.diff("gaming")
        self.assertFalse((self.root / "etc/mulios-profile").exists())


class ExportImportTests(ProfileTestBase):
    def test_export_import_round_trip(self):
        self.engine.apply("gaming")
        self.engine.set_custom(["vm.swappiness=25"])
        exported = self.engine.export_state()
        self.assertEqual(exported["schema_version"], 1)
        self.assertEqual(exported["active"]["profile"], "gaming")
        self.assertEqual(exported["baseline"]["kernel_release"], KERNEL_RELEASE)
        self.assertEqual(exported["custom"]["values"]["vm.swappiness"], "25")
        export_file = self.root / "export.json"
        export_file.write_text(json.dumps(exported), encoding="utf-8")
        with tempfile.TemporaryDirectory() as second:
            root2 = Path(second)
            engine2 = profile.Engine(
                root2,
                kernel_release=KERNEL_RELEASE,
                sysctl_bin=str(root2 / "bin/sysctl"),
                systemctl_bin=str(root2 / "bin/systemctl"),
                pacman_bin=str(root2 / "bin/pacman"),
                dmesg_bin=str(root2 / "bin/dmesg"),
                scxctl_bin=str(root2 / "bin/scxctl"),
            )
            for key, value in SYSCTL_DEFAULTS.items():
                path = root2 / "proc/sys" / key.replace(".", "/")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value + "\n", encoding="utf-8")
            for cpu in ("cpu0",):
                base = root2 / f"sys/devices/system/cpu/{cpu}/cpufreq/"
                base.mkdir(parents=True, exist_ok=True)
                (base / "energy_performance_preference").write_text(
                    "default\n", encoding="utf-8"
                )
            pcie = root2 / "sys/module/pcie_aspm/parameters/policy"
            pcie.parent.mkdir(parents=True, exist_ok=True)
            pcie.write_text("[default] powersave performance\n", encoding="utf-8")
            zswap = root2 / "sys/module/zswap/parameters/enabled"
            zswap.parent.mkdir(parents=True, exist_ok=True)
            zswap.write_text("Y\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                engine2.import_state(export_file, dry_run=True)
            self.assertRegex(out.getvalue(), "dry run")
            self.assertFalse((root2 / "etc/mulios-profile").exists())
            with contextlib.redirect_stdout(io.StringIO()):
                engine2.import_state(export_file, apply_active=False)
            self.assertEqual(engine2.load_active()["profile"], "gaming")
            self.assertEqual(engine2.load_custom()["values"]["vm.swappiness"], "25")
            self.assertEqual(engine2.read_key("vm.swappiness"), "60")
            with contextlib.redirect_stdout(io.StringIO()):
                engine2.import_state(export_file, apply_active=True)
            self.assertEqual(engine2.read_key("vm.swappiness"), "10")

    def test_import_rejects_bad_schema_and_unknown_settings(self):
        export_file = self.root / "bad.json"
        export_file.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
        with self.assertRaisesRegex(profile.ProfileError, "unsupported import schema"):
            self.engine.import_state(export_file)
        export_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "active": {"profile": "casual"},
                    "custom": {"values": {"kernel.unknown": "1"}},
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(profile.ProfileError, "unsupported kernel setting"):
            self.engine.import_state(export_file)


class DoctorTests(ProfileTestBase):
    def write_cli_environment(self, lsm="landlock,lockdown,yama,mshield,integrity,bpf"):
        config_lines = [
            'CONFIG_LSM="landlock,lockdown,yama,mshield,integrity,bpf"',
            "CONFIG_SECURITY_SELINUX=y",
            "CONFIG_PRINTK=y",
            "CONFIG_MMU=y",
            "CONFIG_BLOCK=y",
            "CONFIG_KALLSYMS=y",
            "CONFIG_PERF_EVENTS=y",
            "CONFIG_SECURITY_YAMA=y",
            "CONFIG_X86_BUS_LOCK_DETECT=y",
            "CONFIG_CPU_FREQ=y",
            "CONFIG_X86_AMD_PSTATE=y",
            "# CONFIG_COMPACTION is not set",
            "CONFIG_NET_RX_BUSY_POLL=y",
            "CONFIG_PCIEASPM=y",
            "CONFIG_ZSWAP=y",
        ]
        self.write_file(f"boot/config-{KERNEL_RELEASE}", "\n".join(config_lines) + "\n")
        self.write_file("sys/kernel/security/lsm", lsm + "\n")
        self.write_file(
            "proc/cmdline",
            "BOOT_IMAGE=/vmlinuz root=/dev/sda2 mshield.ptrace_scope=1 mshield.read_scope=1\n",
        )
        self.write_file(
            "etc/sysctl.d/99-custom.conf",
            "vm.swappiness = 30\n# kernel.unknown = 1\n",
        )
        (self.root / "etc/tuned").mkdir(parents=True)
        self.write_file("etc/gamemode.ini", "[custom]\nstart=echo start\n")
        self.engine.kernel_log_text = (
            "MShield: effective ptrace_scope=1 read_scope=1\n"
            "MShield: compiled policy floor ptrace_scope=1 read_scope=0\n"
        )

    def test_doctor_reports_state_requirements_conflicts_and_mshield(self):
        self.engine.apply("gaming")
        self.write_cli_environment()
        service_link = (
            self.root
            / "etc/systemd/system/multi-user.target.wants/mulios-profile.service"
        )
        service_link.parent.mkdir(parents=True, exist_ok=True)
        service_link.write_text("", encoding="utf-8")
        text = self.engine.doctor_text()
        self.assertIn("MuliOS profile doctor", text)
        self.assertIn(f"Kernel: {KERNEL_RELEASE}", text)
        self.assertIn("Active profile: gaming", text)
        self.assertIn("Baseline: kernel 7.3.10-MULIOS", text)
        self.assertIn(
            "vm.compaction_proactiveness: ok (kernel symbols missing: CONFIG_COMPACTION)",
            text,
        )
        self.assertIn("MShield: active", text)
        self.assertIn(
            "MShield boot request: mshield.ptrace_scope=1, mshield.read_scope=1", text
        )
        self.assertIn("MShield log effective scope: ptrace_scope=1, read_scope=1", text)
        self.assertIn("MShield compiled floor: ptrace_scope=1, read_scope=0", text)
        self.assertIn(
            "LSM order (CONFIG_LSM): landlock,lockdown,yama,mshield,integrity,bpf", text
        )
        self.assertIn("Yama runs before MShield", text)
        self.assertIn("SELinux: compiled but not selected by CONFIG_LSM", text)
        self.assertIn("/etc/sysctl.d/99-custom.conf: vm.swappiness", text)
        self.assertIn("tuned: configuration/service present", text)
        self.assertIn("gamemode: custom start/end hooks present", text)
        self.assertIn("Profile service: enabled", text)

    def test_doctor_reports_mshield_inactive_and_unknown_floor(self):
        self.engine.apply("gaming")
        self.write_cli_environment(lsm="landlock,lockdown,yama,integrity,bpf")
        self.engine.kernel_log_text = ""
        text = self.engine.doctor_text()
        self.assertIn("MShield: not active", text)
        self.assertIn("MShield compiled floor: unknown", text)

    def test_doctor_without_kernel_config_or_lsm_file(self):
        text = self.engine.doctor_text()
        self.assertIn("Kernel config: unavailable", text)
        self.assertIn("MShield: unknown", text)
        self.assertIn("Baseline: not captured", text)
        self.assertIn("Profile service: not detected", text)


class MshieldAuditTests(ProfileTestBase):
    def test_doctor_parses_ignored_boot_request_floor_and_effective(self):
        self.write_file("proc/cmdline", "mshield.ptrace_scope=0 mshield.read_scope=0\n")
        self.engine.kernel_log_text = (
            "MShield: ignoring ptrace_scope=0 below compiled policy floor 1\n"
            "MShield: initialized\n"
            "MShield: compiled policy floor ptrace_scope=1 read_scope=0\n"
            "MShield: effective ptrace_scope=1 read_scope=0\n"
        )
        status = self.engine.mshield_status({})
        self.assertEqual(status["floor"], {"ptrace_scope": "1", "read_scope": "0"})
        self.assertEqual(status["effective"], {"ptrace_scope": "1", "read_scope": "0"})
        self.assertEqual(
            status["ignored"],
            {"ptrace_scope": {"requested": "0", "floor": "1"}},
        )
        text = self.engine.doctor_text()
        self.assertIn(
            "MShield ignored boot requests below compiled floor: "
            "ptrace_scope=0 (floor 1)",
            text,
        )
        self.assertIn(
            "MShield scope precedence: the compiled policy floor is the minimum",
            text,
        )
        self.assertIn("requests below the floor are ignored", text)
        self.assertIn("effective scopes are read from the kernel log", text)

    def test_doctor_parses_legacy_initialized_log_as_effective_fallback(self):
        self.write_file("proc/cmdline", "mshield.ptrace_scope=2\n")
        self.engine.kernel_log_text = (
            "MShield: initialized; ptrace_scope=2 read_scope=1\n"
        )
        status = self.engine.mshield_status({})
        self.assertEqual(status["effective"], {"ptrace_scope": "2", "read_scope": "1"})
        self.assertEqual(status["floor"], {})
        self.assertEqual(status["ignored"], {})

    def test_vendor_mshield_audit_invariants_and_qemu_script(self):
        repo = SPEC_PATH.parent
        vendor = repo / "vendor/mshield"
        source = (vendor / "kernel/mshield/mshield_lsm.c").read_text(encoding="utf-8")
        self.assertIn('pr_info("MShield: initialized\\n");', source)
        self.assertIn(
            '"MShield: compiled policy floor ptrace_scope=%d read_scope=%d\\n"',
            source,
        )
        self.assertIn('"MShield: effective ptrace_scope=%d read_scope=%d\\n"', source)
        self.assertNotIn("MSHIELD_PLUS", source)
        kconfig = (vendor / "kernel/mshield/Kconfig").read_text(encoding="utf-8")
        self.assertNotIn("SECURITY_MSHIELD_PLUS", kconfig)
        policy_lines = [
            line.strip()
            for line in (vendor / "policies/default.conf")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(policy_lines, ["ptrace_scope=1", "ptrace_read_scope=0"])
        readme = (vendor / "README.md").read_text(encoding="utf-8")
        self.assertNotIn(
            "Privacy kernel profile selects a stricter read policy", readme
        )
        self.assertIn("not a MuliOS integration or support claim", readme)
        self.assertTrue((vendor / "AUDIT.md").is_file())
        self.assertTrue((vendor / "docs/THREAT_MODEL.md").is_file())
        self.assertTrue((vendor / "docs/TESTING.md").is_file())
        script = repo / "tests/qemu-mshield-smoke.sh"
        self.assertTrue(os.access(script, os.X_OK))
        script_text = script.read_text(encoding="utf-8")
        self.assertIn("UNTESTED", script_text)
        self.assertIn("MShield: compiled policy floor", script_text)
        self.assertIn("MShield: ignoring ptrace_scope=", script_text)
        syntax = subprocess.run(
            ["sh", "-n", str(script)], capture_output=True, text=True, check=False
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        missing = subprocess.run(
            [str(script)],
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("Usage:", missing.stderr)


class CliTests(ProfileTestBase):
    def run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = profile.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_list_show_describe(self):
        code, out, _ = self.run_cli(["list"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip().splitlines(), list(profile.PROFILES))
        code, out, _ = self.run_cli(["show", "gaming"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["vm.swappiness"], "10")
        code, out, _ = self.run_cli(["show", "custom"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {})
        code, out, _ = self.run_cli(["describe", "gaming"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), profile.PROFILE_DESCRIPTIONS["gaming"])

    def test_invalid_validation_exits_with_code_2(self):
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = profile.main(["custom", "--set", "vm.swappiness=999"])
        self.assertEqual(code, 2)
        self.assertIn("between 0 and 200", err.getvalue())

    def test_diff_cli_prints_no_differences(self):
        self.engine.apply("casual")
        code, out, _ = self.run_cli(["diff", "casual"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "No differences")

    def test_diff_cli_json_returns_structured_changes(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            self.engine.apply(
                "gaming", no_packages=True, no_services=True, no_scheduler=True
            )
        code, out, _ = self.run_cli(["diff", "casual", "--json"])
        self.assertEqual(code, 0)
        changes = json.loads(out)
        self.assertIsInstance(changes, list)
        self.assertTrue(changes)
        for change in changes:
            self.assertIn("key", change)
            self.assertIn("before", change)
            self.assertIn("after", change)
            self.assertIn("kind", change)
            self.assertIn("description", change)
            self.assertTrue(change["description"])

    def test_custom_cli_set_and_unset(self):
        code, out, _ = self.run_cli(
            [
                "custom",
                "--set",
                "vm.swappiness=25",
                "--set",
                "kernel.split_lock_mitigate=0",
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn("Saved 2 custom settings", out)
        code, out, _ = self.run_cli(["custom", "--unset", "kernel.split_lock_mitigate"])
        self.assertEqual(code, 0)
        self.assertIn("Saved 1 custom settings", out)
        self.assertEqual(self.engine.load_custom()["values"], {"vm.swappiness": "25"})


class ManifestSchemaTests(ProfileTestBase):
    def test_manifest_fields_are_validated(self):
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["custom"]["packages"] = ["steam"]
        with self.assertRaisesRegex(
            profile.ProfileError, "custom profile must not define"
        ):
            profile._validate_schema_document(schema)
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["gaming"]["aur_packages"] = ["steam"]
        with self.assertRaisesRegex(profile.ProfileError, "both repo and AUR"):
            profile._validate_schema_document(schema)
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["code"]["services"] = ["docker"]
        with self.assertRaisesRegex(
            profile.ProfileError, "invalid name in code.services"
        ):
            profile._validate_schema_document(schema)
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["code"]["packages"] = ["Bad Package"]
        with self.assertRaisesRegex(profile.ProfileError, "invalid name"):
            profile._validate_schema_document(schema)

    def test_profile_manifests_match_plan(self):
        gaming = self.engine._manifest("gaming")
        self.assertEqual(
            gaming["packages"],
            ["steam", "gamemode", "mangohud", "lutris", "wine", "vulkan-tools"],
        )
        self.assertEqual(gaming["aur_packages"], ["protonup-qt"])
        self.assertNotIn("gamemoded.service", gaming["services"])
        code = self.engine._manifest("code")
        self.assertEqual(code["packages"], ["base-devel", "git", "docker"])
        self.assertEqual(code["services"], ["docker.service"])
        ai = self.engine._manifest("ai")
        self.assertIn("amd", ai["optional_groups"])
        self.assertIn("nvidia", ai["optional_groups"])
        self.assertIn("python-pip", ai["packages"])
        study = self.engine._manifest("study")
        self.assertEqual(study["packages"], ["libreoffice-fresh", "zotero"])
        privacy = self.engine._manifest("privacy")
        self.assertIn("firewalld", privacy["packages"])
        self.assertIn("dnscrypt-proxy", privacy["packages"])
        self.assertIn("firewalld.service", privacy["services"])
        casual = self.engine._manifest("casual")
        self.assertEqual(
            casual,
            {
                "packages": [],
                "aur_packages": [],
                "services": [],
                "optional_groups": {"sched_ext": ["scx-scheds", "scx-tools"]},
            },
        )
        custom = self.engine._manifest("custom")
        self.assertEqual(custom["packages"], [])
        self.assertEqual(custom["services"], [])


class PackageServiceTests(ProfileTestBase):
    def instrument(self, pacman_exit=0, systemctl_exit=0):
        self.pacman_log = self.root / "pacman.log"
        self.systemctl_log = self.root / "systemctl.log"
        pacman = self.fake_bin(
            "pacman",
            f'printf "%s\\n" "$*" >> {self.pacman_log}\nexit {pacman_exit}\n',
        )
        systemctl = self.fake_bin(
            "systemctl",
            f'printf "%s\\n" "$*" >> {self.systemctl_log}\nexit {systemctl_exit}\n',
        )
        return profile.Engine(
            self.root,
            kernel_release=KERNEL_RELEASE,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(systemctl),
            pacman_bin=str(pacman),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(self.root / "bin/scxctl"),
        )

    def test_apply_installs_repo_packages_and_never_removes_packages(self):
        engine = self.instrument()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.apply("gaming")
        self.assertIn(
            "Packages to install: steam gamemode mangohud lutris wine vulkan-tools",
            out.getvalue(),
        )
        self.assertIn(
            "AUR packages (not installed automatically): protonup-qt", out.getvalue()
        )
        calls = self.pacman_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            calls,
            [
                "-S --needed --noconfirm steam gamemode mangohud lutris wine vulkan-tools"
            ],
        )
        self.assertNotIn("protonup-qt", "\n".join(calls))
        self.assertFalse(any(call.split()[0].startswith("-R") for call in calls))
        self.assertEqual(engine.load_active()["profile"], "gaming")

    def test_switch_enables_new_service_and_disables_old_service(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("code")
        self.assertEqual(
            self.pacman_log.read_text(encoding="utf-8").splitlines(),
            ["-S --needed --noconfirm base-devel git docker"],
        )
        self.assertEqual(
            self.systemctl_log.read_text(encoding="utf-8").splitlines(),
            ["enable --now docker.service"],
        )
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("casual")
        self.assertEqual(
            self.systemctl_log.read_text(encoding="utf-8").splitlines(),
            ["enable --now docker.service", "disable --now docker.service"],
        )
        # Switching profiles never removes packages.
        self.assertEqual(
            len(self.pacman_log.read_text(encoding="utf-8").splitlines()), 1
        )

    def test_offline_or_failed_pacman_is_a_warning_not_an_error(self):
        engine = self.instrument(pacman_exit=1)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            engine.apply("gaming")
        self.assertIn("did not complete (offline or repository error)", err.getvalue())
        self.assertIn("sudo pacman -S --needed", err.getvalue())
        self.assertEqual(engine.load_active()["profile"], "gaming")
        self.assertEqual(engine.read_key("vm.swappiness"), "10")

    def test_missing_pacman_warns_and_keeps_profile(self):
        engine = self.make_engine()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            engine.apply("gaming")
        self.assertIn("Package installation skipped: pacman not found", err.getvalue())
        self.assertEqual(engine.load_active()["profile"], "gaming")

    def test_no_packages_and_no_services_flags_skip_commands(self):
        engine = self.instrument()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.apply("code", no_packages=True, no_services=True)
        self.assertIn(
            "Packages to install: base-devel git docker (skipped: --no-packages)",
            out.getvalue(),
        )
        self.assertIn(
            "Services to enable: docker.service (skipped: --no-services)",
            out.getvalue(),
        )
        self.assertFalse(self.pacman_log.exists())
        self.assertFalse(self.systemctl_log.exists())
        self.assertEqual(engine.load_active()["applied"]["vm.swappiness"], "30")

    def test_boot_apply_skips_packages_and_services(self):
        engine = self.instrument()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.apply("code", boot=True)
        self.assertIn("(skipped: boot apply)", out.getvalue())
        self.assertFalse(self.pacman_log.exists())
        self.assertFalse(self.systemctl_log.exists())
        self.assertEqual(engine.load_active()["source"], "boot")

    def test_optional_groups_selection(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("ai", groups=["amd"])
        self.assertEqual(
            self.pacman_log.read_text(encoding="utf-8").splitlines(),
            [
                (
                    "-S --needed --noconfirm python python-pip python-virtualenv "
                    "python-numpy rocm-hip-sdk rocm-opencl-runtime"
                )
            ],
        )

    def test_unknown_optional_group_is_rejected(self):
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = profile.main(["apply", "ai", "--group", "bogus"])
        self.assertEqual(code, 2)
        self.assertIn("unknown optional group for ai: bogus", err.getvalue())

    def test_service_failure_warns_but_keeps_profile(self):
        engine = self.instrument(systemctl_exit=1)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            engine.apply("code")
        self.assertIn("Service changes (enable) did not complete", err.getvalue())
        self.assertEqual(engine.load_active()["profile"], "code")

    def test_reset_disables_profile_services(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("code")
        with contextlib.redirect_stdout(io.StringIO()):
            engine.reset()
        self.assertEqual(
            self.systemctl_log.read_text(encoding="utf-8").splitlines(),
            ["enable --now docker.service", "disable --now docker.service"],
        )
        self.assertEqual(engine.load_active()["profile"], "none")


class PreviewStatusTests(ProfileTestBase):
    def test_preview_json_is_side_effect_free_and_lists_manifest(self):
        data = self.engine.preview("gaming")
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["profile"], "gaming")
        self.assertEqual(
            data["packages"]["repo"],
            ["steam", "gamemode", "mangohud", "lutris", "wine", "vulkan-tools"],
        )
        self.assertEqual(data["packages"]["aur"], ["protonup-qt"])
        self.assertIn("streaming", data["packages"]["optional_groups"])
        self.assertEqual(data["services"], {"enable": [], "disable": []})
        keys = [change["key"] for change in data["changes"]["sysctl"]]
        self.assertIn("vm.swappiness", keys)
        sysfs_keys = [change["key"] for change in data["changes"]["sysfs"]]
        self.assertIn("cpu.epp", sysfs_keys)
        self.assertEqual(data["cost"]["repo_packages"], 6)
        self.assertEqual(data["cost"]["download_size"], "unknown")
        self.assertTrue(any("AUR packages" in warning for warning in data["warnings"]))
        self.assertIn("No packages are removed", data["removal_policy"])
        self.assertFalse((self.root / "etc/mulios-profile").exists())

    def test_preview_services_and_groups(self):
        code = self.engine.preview("code")
        self.assertEqual(code["services"]["enable"], ["docker.service"])
        ai = self.engine.preview("ai", ["amd"])
        self.assertEqual(ai["packages"]["selected_groups"], ["amd"])
        self.assertIn("rocm-hip-sdk", ai["packages"]["repo"])
        self.assertEqual(ai["cost"]["groups_selected"], 1)

    def test_preview_reports_unavailable_and_conflicts(self):
        (self.root / "proc/sys/vm/compaction_proactiveness").unlink()
        self.write_file("etc/sysctl.d/99-custom.conf", "vm.swappiness = 30\n")
        data = self.engine.preview("gaming")
        self.assertIn(
            "vm.compaction_proactiveness",
            [item["key"] for item in data["unavailable"]],
        )
        self.assertIn("/etc/sysctl.d/99-custom.conf", data["conflicts"])
        self.assertTrue(
            any("Other sysctl files" in warning for warning in data["warnings"])
        )

    def test_preview_cli_json_and_text(self):
        code, out, _ = self.run_cli_engine(["preview", "code", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["services"]["enable"], ["docker.service"])
        code, out, _ = self.run_cli_engine(["preview", "code"])
        self.assertEqual(code, 0)
        self.assertIn("Packages (repo): base-devel git docker", out)
        self.assertIn("Services to enable: docker.service", out)

    def run_cli_engine(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = profile.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_status_json_reports_active_values_and_mshield(self):
        self.engine.apply("gaming", no_packages=True, no_services=True)
        self.write_file(
            "sys/kernel/security/lsm", "landlock,lockdown,yama,mshield,integrity,bpf\n"
        )
        self.write_file("proc/cmdline", "mshield.ptrace_scope=1 mshield.read_scope=0\n")
        self.engine.kernel_log_text = "MShield: effective ptrace_scope=1 read_scope=0\n"
        data = self.engine.status_data()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["active_profile"], "gaming")
        self.assertEqual(data["applied"]["vm.swappiness"], "10")
        self.assertEqual(data["current"]["vm.swappiness"], "10")
        self.assertEqual(data["baseline"]["values"]["vm.swappiness"], "60")
        self.assertTrue(data["mshield"]["mshield_active"])
        self.assertEqual(data["mshield"]["boot_params"]["mshield.ptrace_scope"], "1")
        self.assertEqual(data["mshield"]["effective"]["ptrace_scope"], "1")
        self.assertEqual(data["profiles"], list(profile.PROFILES))
        code, out, _ = self.run_cli_engine(["status", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed["active_profile"], "gaming")
        code, out, _ = self.run_cli_engine(["status"])
        self.assertEqual(code, 0)
        self.assertIn("Active profile: gaming", out)


class SchedulerTests(ProfileTestBase):
    def instrument(self, switch_exit=0, stop_exit=0):
        self.scxctl_log = self.root / "scxctl.log"
        self.pacman_log = self.root / "pacman.log"
        self.systemctl_log = self.root / "systemctl.log"
        scxctl = self.fake_bin(
            "scxctl",
            "printf '%s\\n' \"$*\" >> "
            + str(self.scxctl_log)
            + '\ncase "$1" in switch) exit '
            + str(switch_exit)
            + ";; stop) exit "
            + str(stop_exit)
            + ";; *) exit 0;; esac\n",
        )
        pacman = self.fake_bin(
            "pacman",
            "printf '%s\\n' \"$*\" >> " + str(self.pacman_log) + "\nexit 0\n",
        )
        systemctl = self.fake_bin(
            "systemctl",
            "printf '%s\\n' \"$*\" >> " + str(self.systemctl_log) + "\nexit 0\n",
        )
        return profile.Engine(
            self.root,
            kernel_release=KERNEL_RELEASE,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(systemctl),
            pacman_bin=str(pacman),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(scxctl),
        )

    def scxctl_calls(self):
        if not self.scxctl_log.exists():
            return []
        return self.scxctl_log.read_text(encoding="utf-8").splitlines()

    def test_schema_declares_schedulers_per_profile(self):
        expected = {
            "gaming": "scx_lavd",
            "code": "scx_bpfland",
            "ai": "scx_bpfland",
            "study": "scx_bpfland",
            "privacy": None,
            "casual": "scx_bpfland",
            "custom": None,
        }
        self.assertEqual(
            {name: self.engine.profile_scheduler(name) for name in expected},
            expected,
        )
        self.assertEqual(profile.SCHEMA["gamemode"]["start_scheduler"], "scx_lavd")
        self.assertEqual(
            self.engine.scheduler_command("scx_lavd"),
            ["switch", "--sched", "lavd", "--mode", "gaming"],
        )
        self.assertEqual(
            self.engine.scheduler_command("scx_bpfland"),
            ["switch", "--sched", "bpfland", "--mode", "auto"],
        )
        self.assertEqual(self.engine.scheduler_command(None), ["stop"])

    def test_schema_rejects_unknown_or_custom_scheduler(self):
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["gaming"]["scheduler"] = "scx_unknown"
        with self.assertRaisesRegex(profile.ProfileError, "unknown scheduler"):
            profile._validate_schema_document(schema)
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["custom"]["scheduler"] = "scx_bpfland"
        with self.assertRaisesRegex(profile.ProfileError, "custom profile must not"):
            profile._validate_schema_document(schema)
        schema = copy.deepcopy(profile.SCHEMA)
        schema["gamemode"]["start_scheduler"] = "scx_missing"
        with self.assertRaisesRegex(profile.ProfileError, "gamemode start_scheduler"):
            profile._validate_schema_document(schema)

    def test_apply_switches_scheduler_and_switching_to_none_stops(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("gaming")
        self.assertEqual(engine.load_active()["scheduler"], "scx_lavd")
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("casual")
        self.assertEqual(engine.load_active()["scheduler"], "scx_bpfland")
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("privacy")
        self.assertEqual(engine.load_active()["scheduler"], None)
        self.assertEqual(
            self.scxctl_calls(),
            [
                "switch --sched lavd --mode gaming",
                "switch --sched bpfland --mode auto",
                "stop",
            ],
        )

    def test_applying_none_scheduler_profile_first_does_not_call_scxctl(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("privacy")
        self.assertEqual(self.scxctl_calls(), [])
        self.assertIsNone(engine.load_active()["scheduler"])

    def test_reset_stops_active_scheduler(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("gaming")
        with contextlib.redirect_stdout(io.StringIO()):
            engine.reset()
        self.assertEqual(
            self.scxctl_calls(),
            ["switch --sched lavd --mode gaming", "stop"],
        )
        self.assertIsNone(engine.load_active()["scheduler"])

    def test_missing_scxctl_warns_and_keeps_profile(self):
        engine = self.make_engine()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            engine.apply("gaming", no_packages=True, no_services=True)
        self.assertIn("scxctl not found", err.getvalue())
        self.assertIn("kernel default scheduler remains active", err.getvalue())
        self.assertEqual(engine.load_active()["profile"], "gaming")
        self.assertIsNone(engine.load_active()["scheduler"])
        self.assertEqual(engine.load_active()["scheduler_target"], "scx_lavd")
        self.assertEqual(engine.status_data()["scheduler"]["active"], None)
        self.assertEqual(engine.status_data()["scheduler"]["profile"], "scx_lavd")
        self.assertFalse(engine.status_data()["scheduler"]["confirmed"])
        self.assertEqual(engine.read_key("vm.swappiness"), "10")

    def test_failed_switch_attempts_stop_fallback_and_keeps_profile(self):
        engine = self.instrument(switch_exit=1, stop_exit=0)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            engine.apply("gaming", no_packages=True, no_services=True)
        self.assertIn("Scheduler change did not complete", err.getvalue())
        self.assertEqual(
            self.scxctl_calls(),
            ["switch --sched lavd --mode gaming", "stop"],
        )
        self.assertEqual(engine.load_active()["profile"], "gaming")

    def test_no_scheduler_and_dry_run_skip_scxctl(self):
        engine = self.instrument()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            engine.apply(
                "gaming",
                dry_run=True,
                no_packages=True,
                no_services=True,
            )
        self.assertEqual(self.scxctl_calls(), [])
        self.assertIn(
            "Scheduler: scx_lavd (scxctl switch --sched lavd --mode gaming",
            out.getvalue(),
        )
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply(
                "gaming",
                no_packages=True,
                no_services=True,
                no_scheduler=True,
            )
        self.assertEqual(self.scxctl_calls(), [])
        self.assertIsNone(engine.load_active()["scheduler"])
        self.assertEqual(engine.load_active()["scheduler_target"], "scx_lavd")

    def test_no_scheduler_keeps_actual_scheduler_and_records_target(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("gaming", no_packages=True, no_services=True)
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply(
                "casual",
                no_packages=True,
                no_services=True,
                no_scheduler=True,
            )
        active = engine.load_active()
        self.assertEqual(active["scheduler"], "scx_lavd")
        self.assertEqual(active["scheduler_target"], "scx_bpfland")
        status = engine.status_data()
        self.assertEqual(status["scheduler"]["active"], "scx_lavd")
        self.assertEqual(status["scheduler"]["profile"], "scx_bpfland")
        self.assertFalse(status["scheduler"]["confirmed"])

    def test_boot_apply_still_applies_scheduler_without_packages(self):
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("gaming", boot=True)
        self.assertEqual(self.scxctl_calls(), ["switch --sched lavd --mode gaming"])
        self.assertEqual(engine.load_active()["source"], "boot")

    def test_preview_and_status_include_scheduler(self):
        data = self.engine.preview("gaming")
        self.assertEqual(data["scheduler"]["profile"], "scx_lavd")
        self.assertEqual(
            data["scheduler"]["command"],
            ["scxctl", "switch", "--sched", "lavd", "--mode", "gaming"],
        )
        self.assertFalse(data["scheduler"]["scxctl_available"])
        self.assertIn("Scheduler: scx_lavd", self.engine.preview_text(data))
        self.assertFalse((self.root / "etc/mulios-profile").exists())
        engine = self.instrument()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply("gaming", no_packages=True, no_services=True)
        privacy = engine.preview("privacy")
        self.assertEqual(privacy["scheduler"]["previous"], "scx_lavd")
        self.assertEqual(privacy["scheduler"]["command"], ["scxctl", "stop"])
        status = engine.status_data()
        self.assertEqual(status["scheduler"]["active"], "scx_lavd")
        self.assertTrue(status["scheduler"]["scxctl_available"])
        self.assertIn("Scheduler: active scx_lavd", engine.status_text(status))
        self.assertIn("Scheduler: scx_lavd", engine.doctor_text())


class GamemodeTests(ProfileTestBase):
    def make_scxctl_engine(self):
        self.scxctl_log = self.root / "scxctl.log"
        self.scxctl = self.fake_bin(
            "scxctl",
            "printf '%s\\n' \"$*\" >> " + str(self.scxctl_log) + "\nexit 0\n",
        )
        pacman = self.fake_bin("pacman", "exit 0\n")
        systemctl = self.fake_bin("systemctl", "exit 0\n")
        return profile.Engine(
            self.root,
            kernel_release=KERNEL_RELEASE,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(systemctl),
            pacman_bin=str(pacman),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(self.scxctl),
        )

    def calls(self):
        if not self.scxctl_log.exists():
            return []
        return self.scxctl_log.read_text(encoding="utf-8").splitlines()

    def test_start_hook_switches_to_gaming_scheduler(self):
        engine = self.make_scxctl_engine()
        result = engine.gamemode_hook("start")
        self.assertEqual(
            result,
            {"action": "start", "scheduler": "scx_lavd", "changed": True},
        )
        self.assertEqual(self.calls(), ["switch --sched lavd --mode gaming"])

    def test_end_hook_restores_active_profile_scheduler(self):
        engine = self.make_scxctl_engine()
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply(
                "casual",
                no_packages=True,
                no_services=True,
                no_scheduler=True,
            )
        result = engine.gamemode_hook("end")
        self.assertEqual(result["scheduler"], "scx_bpfland")
        self.assertEqual(self.calls(), ["switch --sched bpfland --mode auto"])
        with contextlib.redirect_stdout(io.StringIO()):
            engine.apply(
                "privacy",
                no_packages=True,
                no_services=True,
                no_scheduler=True,
            )
        engine.gamemode_hook("end")
        self.assertEqual(self.calls()[-1], "stop")

    def test_hook_without_scxctl_is_quiet_and_succeeds_via_cli(self):
        engine = self.make_engine()
        out = io.StringIO()
        err = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=engine),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = profile.main(["gamemode-hook", "start"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")
        self.assertFalse(engine.gamemode_hook("start")["changed"])

    def test_hook_rejects_unknown_action(self):
        with self.assertRaisesRegex(profile.ProfileError, "unknown gamemode"):
            self.engine.gamemode_hook("bogus")

    def test_gamemode_files_install_and_hook_wrapper(self):
        repo = SPEC_PATH.parent
        ini = (repo / "gamemode/gamemode.ini").read_text(encoding="utf-8")
        self.assertIn("[custom]", ini)
        self.assertIn("start=/usr/lib/mulios/gamemode-hook start", ini)
        self.assertIn("end=/usr/lib/mulios/gamemode-hook end", ini)
        self.assertIn("script_timeout=10", ini)
        hook = repo / "gamemode/mulios-gamemode-hook"
        self.assertTrue(os.access(hook, os.X_OK))
        pkgbuild = (repo / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn('"$pkgdir/usr/share/gamemode/gamemode.ini"', pkgbuild)
        self.assertIn('"$pkgdir/usr/lib/mulios/gamemode-hook"', pkgbuild)
        self.assertIn('"$builder/gamemode/mulios-gamemode-hook"', pkgbuild)
        log = self.root / "hook.log"
        fake_profile = self.fake_bin(
            "fake-mulios-profile",
            "printf '%s\\n' \"$*\" >> " + str(log) + "\nexit 7\n",
        )
        env = dict(os.environ, MULIOS_PROFILE_BIN=str(fake_profile))
        result = subprocess.run(
            [str(hook), "start"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "")
        self.assertEqual(
            log.read_text(encoding="utf-8").splitlines(), ["gamemode-hook start"]
        )
        result = subprocess.run(
            [str(hook), "unexpected"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            log.read_text(encoding="utf-8").splitlines()[-1], "gamemode-hook end"
        )
        missing = subprocess.run(
            [str(hook), "end"],
            env=dict(os.environ, MULIOS_PROFILE_BIN=str(self.root / "nope")),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 0)
        self.assertIn("/usr/share/gamemode/gamemode.ini", ini)

    def test_doctor_detects_mulios_gamemode_hooks(self):
        repo = SPEC_PATH.parent
        self.write_file(
            "usr/share/gamemode/gamemode.ini",
            (repo / "gamemode/gamemode.ini").read_text(encoding="utf-8"),
        )
        self.assertIn("MuliOS start/end hooks", self.engine.doctor_text())


class RegressionTests(ProfileTestBase):
    def apply_bookkeeping(self, name, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            return self.engine.apply(name, **kwargs)

    def test_reset_preserves_unmanaged_admin_setting(self):
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        self.write_file("proc/sys/kernel/kptr_restrict", "2\n")
        with contextlib.redirect_stdout(io.StringIO()):
            self.engine.reset()
        self.assertEqual(self.runtime_value("kernel.kptr_restrict"), "2")
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")
        self.assertEqual(self.runtime_value("cpu.epp"), "default")

    def test_reset_is_idempotent(self):
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.engine.reset()
        active_before = self.read_file("etc/mulios-profile/active.json")
        with contextlib.redirect_stdout(io.StringIO()):
            self.engine.reset()
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")

    def test_runtime_write_failure_rolls_back_state_runtime_and_sysctl(self):
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        active_before = self.read_file("etc/mulios-profile/active.json")
        baseline_before = self.read_file("etc/mulios-profile/baseline.json")
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        original = self.engine._write_runtime_key
        calls = []

        def failing_write(key, value):
            calls.append(key)
            if len(calls) >= 4:
                raise profile.ProfileError("injected write failure")
            return original(key, value)

        with mock.patch.object(
            self.engine, "_write_runtime_key", side_effect=failing_write
        ), self.assertRaisesRegex(profile.ProfileError, "injected write failure"):
            self.engine.apply("casual", no_packages=True, no_services=True)
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(
            self.read_file("etc/mulios-profile/baseline.json"), baseline_before
        )
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "10")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "1048576")
        self.assertEqual(self.runtime_value("cpu.epp"), "performance")

    def test_reset_write_failure_rolls_back_state_runtime_and_sysctl(self):
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        active_before = self.read_file("etc/mulios-profile/active.json")
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        original = self.engine._write_runtime_key
        calls = []

        def failing_write(key, value):
            calls.append(key)
            if len(calls) >= 2:
                raise profile.ProfileError("injected reset failure")
            return original(key, value)

        with mock.patch.object(
            self.engine, "_write_runtime_key", side_effect=failing_write
        ), self.assertRaisesRegex(profile.ProfileError, "injected reset failure"):
            self.engine.reset()
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "10")
        self.assertEqual(self.runtime_value("cpu.epp"), "performance")

    def test_baseline_rejects_path_traversal_and_non_schema_paths(self):
        self.write_file(
            "etc/mulios-profile/baseline.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "values": {},
                    "sysfs": {"cpu.epp": {"/sys/../../etc/passwd": "performance"}},
                }
            ),
        )
        with self.assertRaisesRegex(profile.ProfileError, "escapes /sys"):
            self.engine.load_baseline()
        self.write_file(
            "etc/mulios-profile/baseline.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "values": {},
                    "sysfs": {
                        "cpu.epp": {"/sys/devices/../../etc/passwd": "performance"}
                    },
                }
            ),
        )
        with self.assertRaises(profile.ProfileError):
            self.engine.load_baseline()

    def test_import_rolls_back_state_runtime_and_sysctl_on_failure(self):
        self.apply_bookkeeping("casual", no_packages=True, no_services=True)
        self.engine.set_custom(["vm.swappiness=25"])
        active_before = self.read_file("etc/mulios-profile/active.json")
        baseline_before = self.read_file("etc/mulios-profile/baseline.json")
        custom_before = self.read_file("etc/mulios-profile/custom.json")
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        exported = self.engine.export_state()
        exported["active"]["profile"] = "gaming"
        export_file = self.root / "import.json"
        export_file.write_text(json.dumps(exported), encoding="utf-8")
        with mock.patch.object(
            self.engine,
            "_write_runtime_key",
            side_effect=profile.ProfileError("import write failed"),
        ), contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(
            profile.ProfileError, "import write failed"
        ):
            self.engine.import_state(export_file)
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(
            self.read_file("etc/mulios-profile/baseline.json"), baseline_before
        )
        self.assertEqual(
            self.read_file("etc/mulios-profile/custom.json"), custom_before
        )
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "65530")

    def test_import_active_none_restores_runtime_and_removes_sysctl(self):
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        exported = self.engine.export_state()
        exported["active"] = {
            "schema_version": 1,
            "profile": "none",
            "kernel_release": KERNEL_RELEASE,
            "applied": {},
            "restore": {},
            "scheduler": None,
        }
        export_file = self.root / "none.json"
        export_file.write_text(json.dumps(exported), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.engine.import_state(export_file)
        self.assertEqual(self.runtime_value("vm.swappiness"), "60")
        self.assertEqual(self.runtime_value("vm.max_map_count"), "65530")
        self.assertEqual(self.runtime_value("cpu.epp"), "default")
        self.assertFalse((self.root / "etc/sysctl.d/90-mulios-profile.conf").exists())
        self.assertEqual(self.engine.load_active()["profile"], "none")

    def test_import_requires_active_baseline_and_custom_fields(self):
        for payload, field in (
            (
                {
                    "schema_version": 1,
                    "baseline": None,
                    "custom": {"schema_version": 1, "values": {}},
                },
                "active",
            ),
            (
                {
                    "schema_version": 1,
                    "active": None,
                    "custom": {"schema_version": 1, "values": {}},
                },
                "baseline",
            ),
            ({"schema_version": 1, "active": None, "baseline": None}, "custom"),
        ):
            path = self.root / "missing.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(
                profile.ProfileError, f"missing required field: {field}"
            ):
                self.engine.import_state(path)

    def test_legacy_mupdate_profile_state_is_recognized_and_migrated(self):
        self.write_file("var/lib/mupdate/profiles/active", "gaming\n")
        self.write_file("var/lib/mupdate/profiles/gaming.sha", "abc123\n")
        self.write_file("var/lib/mupdate/profiles/last-install", "2026-01-01\n")
        active = self.engine.load_active()
        self.assertEqual(active["profile"], "gaming")
        self.assertEqual(active["source"], "legacy-mupdate")
        self.assertTrue(active["pending"])
        status = self.engine.status_data()
        self.assertEqual(status["active_profile"], "gaming")
        self.assertTrue(status["pending"])
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        active = self.engine.load_active()
        self.assertEqual(active["profile"], "gaming")
        self.assertEqual(active["source"], "apply")
        self.assertFalse(active["pending"])
        self.assertEqual(self.baseline()["kernel_release"], KERNEL_RELEASE)
        self.assertEqual(self.read_file("var/lib/mupdate/profiles/active"), "gaming\n")

    def test_installer_pending_selection_captures_baseline_at_first_boot(self):
        self.write_file(
            "etc/mulios-profile/active.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "profile": "gaming",
                    "kernel_release": None,
                    "applied": {},
                    "restore": {},
                    "scheduler": None,
                    "scheduler_target": None,
                    "groups": [],
                    "pending": True,
                    "pending_actions": [],
                    "source": "installer",
                }
            ),
        )
        self.write_file("proc/sys/vm/swappiness", "55\n")
        self.write_file(
            "sys/devices/system/cpu/cpu1/cpufreq/energy_performance_preference",
            "power\n",
        )
        out = io.StringIO()
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = profile.main(["apply", "--boot"])
        self.assertEqual(code, 0)
        baseline = self.baseline()
        self.assertEqual(baseline["source"], "first-apply")
        self.assertEqual(baseline["kernel_release"], KERNEL_RELEASE)
        self.assertEqual(baseline["values"]["vm.swappiness"], "55")
        self.assertEqual(
            baseline["sysfs"]["cpu.epp"][
                "/sys/devices/system/cpu/cpu1/cpufreq/energy_performance_preference"
            ],
            "power",
        )
        active = self.active()
        self.assertEqual(active["profile"], "gaming")
        self.assertEqual(active["source"], "boot")
        self.assertFalse(active["pending"])
        self.assertEqual(self.runtime_value("vm.swappiness"), "10")
        baseline_before = self.read_file("etc/mulios-profile/baseline.json")
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(profile.main(["apply", "--boot"]), 0)
        self.assertEqual(
            self.read_file("etc/mulios-profile/baseline.json"), baseline_before
        )

    def test_apply_boot_accepts_explicit_profile(self):
        with (
            mock.patch.object(profile, "Engine", return_value=self.engine),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = profile.main(["apply", "study", "--boot"])
        self.assertEqual(code, 0)
        self.assertEqual(self.active()["profile"], "study")
        self.assertEqual(self.active()["source"], "boot")
        self.assertEqual(self.runtime_value("cpu.epp"), "balance_power")

    def test_custom_invalid_set_does_not_write_state(self):
        with self.assertRaises(profile.ProfileError):
            self.engine.set_custom(["vm.swappiness=999"])
        self.assertFalse((self.root / "etc/mulios-profile").exists())

    def test_package_name_rejects_option_like_names(self):
        schema = copy.deepcopy(profile.SCHEMA)
        schema["profiles"]["gaming"]["packages"] = ["-Syu"]
        with self.assertRaisesRegex(profile.ProfileError, "invalid name"):
            profile._validate_schema_document(schema)
        self.assertIsNone(profile.PACKAGE_NAME_RE.fullmatch("-Rns"))
        self.assertIsNone(profile.PACKAGE_NAME_RE.fullmatch(".hidden"))
        self.assertIsNotNone(profile.PACKAGE_NAME_RE.fullmatch("scx-scheds"))

    def test_groups_persist_in_state_and_status(self):
        self.apply_bookkeeping("ai", no_packages=True, no_services=True, groups=["amd"])
        self.assertEqual(self.active()["groups"], ["amd"])
        self.assertEqual(self.engine.status_data()["groups"], ["amd"])

    def test_heterogeneous_cpu_epp_baseline_restores_each_path(self):
        cpu1 = (
            self.root
            / "sys/devices/system/cpu/cpu1/cpufreq/energy_performance_preference"
        )
        cpu1.write_text("power\n", encoding="utf-8")
        self.engine.set_custom(["vm.swappiness=25"])
        self.apply_bookkeeping("gaming", no_packages=True, no_services=True)
        self.assertEqual(cpu1.read_text(encoding="utf-8").strip(), "performance")
        self.apply_bookkeeping("custom", no_packages=True, no_services=True)
        self.assertEqual(
            (
                self.root
                / "sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference"
            )
            .read_text(encoding="utf-8")
            .strip(),
            "default",
        )
        self.assertEqual(cpu1.read_text(encoding="utf-8").strip(), "power")

    def test_packages_install_before_scheduler_switch(self):
        pacman_log = self.root / "pacman.log"
        scxctl_log = self.root / "scxctl.log"
        scxctl_path = self.root / "bin/scxctl"
        pacman = self.fake_bin(
            "pacman",
            f'printf "%s\\n" "$*" >> {pacman_log}\n'
            f"if [ ! -f '{scxctl_path}' ]; then\n"
            f"  printf '#!/bin/sh\\nprintf \"%%s\\\\n\" \"$*\" >> {scxctl_log}\\nexit 0\\n' > '{scxctl_path}'\n"
            f"  chmod +x '{scxctl_path}'\n"
            "fi\n"
            "exit 0\n",
        )
        systemctl = self.fake_bin("systemctl", "exit 0\n")
        engine = profile.Engine(
            self.root,
            kernel_release=KERNEL_RELEASE,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(systemctl),
            pacman_bin=str(pacman),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(scxctl_path),
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            engine.apply("gaming", no_services=True)
        self.assertIn("steam", pacman_log.read_text(encoding="utf-8"))
        self.assertIn(
            "switch --sched lavd --mode gaming",
            scxctl_log.read_text(encoding="utf-8"),
        )
        self.assertEqual(engine.load_active()["scheduler"], "scx_lavd")

    def test_scx_loader_best_effort_enable_when_scxctl_present(self):
        scxctl = self.fake_bin("scxctl", "exit 0\n")
        systemctl_log = self.root / "systemctl.log"
        systemctl = self.fake_bin(
            "systemctl", f'printf "%s\\n" "$*" >> {systemctl_log}\nexit 0\n'
        )
        engine = profile.Engine(
            self.root,
            kernel_release=KERNEL_RELEASE,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(systemctl),
            pacman_bin=str(self.root / "bin/pacman"),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(scxctl),
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            engine.apply("gaming", no_packages=True)
        self.assertIn(
            "enable --now scx_loader.service",
            systemctl_log.read_text(encoding="utf-8"),
        )

    def test_scheduler_failure_does_not_record_unapplied_scheduler(self):
        scxctl = self.fake_bin("scxctl", "exit 1\n")
        engine = profile.Engine(
            self.root,
            kernel_release=KERNEL_RELEASE,
            sysctl_bin=str(self.root / "bin/sysctl"),
            systemctl_bin=str(self.root / "bin/systemctl"),
            pacman_bin=str(self.root / "bin/pacman"),
            dmesg_bin=str(self.root / "bin/dmesg"),
            scxctl_bin=str(scxctl),
        )
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            engine.apply("gaming", no_packages=True, no_services=True)
        self.assertIsNone(engine.load_active()["scheduler"])
        self.assertEqual(engine.load_active()["scheduler_target"], "scx_lavd")
        self.assertIn(
            "Scheduler: active kernel default (EEVDF)",
            engine.status_text(engine.status_data()),
        )

    def test_apply_preparation_failure_restores_state_files(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ):
            self.engine.apply(
                "casual", no_packages=True, no_services=True, no_scheduler=True
            )
        baseline_path = "etc/mulios-profile/baseline.json"
        baseline = json.loads(self.read_file(baseline_path))
        baseline["kernel_release"] = "old-release"
        self.write_file(baseline_path, json.dumps(baseline))
        active_before = self.read_file("etc/mulios-profile/active.json")
        baseline_before = self.read_file(baseline_path)
        with (
            mock.patch.object(
                self.engine,
                "_build_plan",
                side_effect=profile.ProfileError("injected plan failure"),
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(profile.ProfileError, "injected plan failure"),
        ):
            self.engine.apply(
                "gaming", no_packages=True, no_services=True, no_scheduler=True
            )
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(self.read_file(baseline_path), baseline_before)


REQUIRED_KERNEL_SYMBOLS = (
    "CONFIG_MMU",
    "CONFIG_BLOCK",
    "CONFIG_COMPACTION",
    "CONFIG_NET_RX_BUSY_POLL",
    "CONFIG_PRINTK",
    "CONFIG_KALLSYMS",
    "CONFIG_PERF_EVENTS",
    "CONFIG_SECURITY_YAMA",
    "CONFIG_X86_BUS_LOCK_DETECT",
    "CONFIG_CPU_FREQ",
    "CONFIG_X86_AMD_PSTATE",
    "CONFIG_PCIEASPM",
    "CONFIG_ZSWAP",
    "CONFIG_SCHED_CLASS_EXT",
    "CONFIG_DEBUG_INFO_BTF",
)


def kernel_config_text(overrides=None):
    values = {symbol: "y" for symbol in REQUIRED_KERNEL_SYMBOLS}
    values.update(overrides or {})
    lines = []
    for symbol, value in values.items():
        if value == "n":
            lines.append(f"# {symbol} is not set")
        else:
            lines.append(f"{symbol}={value}")
    return "\n".join(lines) + "\n"


class PolicyEngineV2Tests(ProfileTestBase):
    apply_quietly = RegressionTests.apply_bookkeeping

    def write_kernel_config(self, overrides=None):
        self.write_file(
            f"boot/config-{KERNEL_RELEASE}",
            kernel_config_text(overrides),
        )

    def matrix(self):
        return self.engine.capability_matrix()

    def test_profile_metadata_and_owners_are_declarative(self):
        for name, preset in profile.SCHEMA["profiles"].items():
            self.assertTrue(preset["objective"].strip(), name)
            self.assertTrue(preset["priorities"], name)
            self.assertTrue(preset["constraints"], name)
            if name == "custom":
                self.assertEqual(preset["expected_outcomes"], [])
            else:
                self.assertTrue(preset["expected_outcomes"], name)
                for outcome in preset["expected_outcomes"]:
                    self.assertEqual(outcome["status"], "unverified")
                    self.assertIn(outcome["direction"], ("higher", "lower", "maintain"))
                    self.assertTrue(outcome["metric"])
        for key, spec in profile.SCHEMA["keys"].items():
            self.assertEqual(spec["owner"], "mulios-profile", key)

    def test_hardware_detection_cpu_gpu_memory_storage_kernel(self):
        self.write_file(
            "proc/cpuinfo",
            "processor\t: 0\n"
            "vendor_id\t: AuthenticAMD\n"
            "model name\t: Test Ryzen\n"
            "cpu family\t: 25\n"
            "model\t\t: 33\n"
            "flags\t\t: fpu avx avx2 sha_ni\n\n",
        )
        for cpu, thread in (("cpu0", "0,1"), ("cpu1", "0,1")):
            base = f"sys/devices/system/cpu/{cpu}/topology/"
            self.write_file(base + "core_id", "0\n")
            self.write_file(base + "physical_package_id", "0\n")
            self.write_file(base + "thread_siblings_list", thread + "\n")
            self.write_file(base + "core_type", "0\n")
        self.write_file(
            "sys/devices/system/cpu/cpu0/cpufreq/scaling_driver",
            "amd-pstate-epp\n",
        )
        self.write_file(
            "sys/devices/system/cpu/cpu0/cpufreq/scaling_governor",
            "powersave\n",
        )
        self.write_file(
            "sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors",
            "performance powersave\n",
        )
        self.write_file("sys/devices/system/cpu/cpufreq/boost", "1\n")
        self.write_file("sys/devices/system/cpu/amd_pstate/status", "active\n")
        self.write_file("sys/devices/system/cpu/cpu0/cache/index0/level", "1\n")
        self.write_file("sys/devices/system/cpu/cpu0/cache/index0/type", "Data\n")
        self.write_file("sys/devices/system/cpu/cpu0/cache/index0/size", "32K\n")
        self.write_file(
            "sys/devices/system/cpu/cpu0/cache/index0/shared_cpu_list", "0,1\n"
        )
        self.write_file("sys/devices/system/node/node0/cpulist", "0-1\n")

        gpu = "sys/class/drm/card0/device/"
        self.write_file(gpu + "vendor", "0x1002\n")
        self.write_file(gpu + "device", "0x744c\n")
        self.write_file(
            gpu + "uevent",
            "DRIVER=amdgpu\nPCI_ID=1002:744C\nPCI_SLOT_NAME=0000:03:00.0\n",
        )
        self.write_file(gpu + "gpu_busy_percent", "42\n")
        self.write_file(gpu + "power_dpm_force_performance_level", "auto\n")
        self.write_file(gpu + "power/control", "auto\n")
        self.write_file("dev/dri/renderD128", "")
        self.write_file(
            "usr/share/hwdata/pci.ids",
            "1002  Advanced Micro Devices, Inc.\n" "\t744c  Test Radeon\n",
        )

        self.write_file(
            "proc/meminfo",
            "MemTotal:       16384000 kB\n"
            "MemAvailable:    8192000 kB\n"
            "SwapTotal:       2097152 kB\n"
            "SwapFree:        1048576 kB\n",
        )
        self.write_file(
            "proc/pressure/memory",
            "some avg10=0.50 avg60=0.20 avg300=0.10 total=123\n"
            "full avg10=0.10 avg60=0.00 avg300=0.00 total=45\n",
        )

        nvme_queue = "sys/block/nvme0n1/queue/"
        self.write_file(nvme_queue + "rotational", "0\n")
        self.write_file(nvme_queue + "scheduler", "[none] mq-deadline kyber bfq\n")
        self.write_file(nvme_queue + "nr_requests", "1023\n")
        self.write_file(nvme_queue + "logical_block_size", "512\n")
        self.write_file("sys/block/nvme0n1/device/model", "Test NVMe\n")
        sda_queue = "sys/block/sda/queue/"
        self.write_file(sda_queue + "rotational", "1\n")
        self.write_file(sda_queue + "scheduler", "[bfq] mq-deadline\n")
        self.write_file("sys/block/sda/device/model", "Test Disk\n")

        self.write_kernel_config()
        self.write_file(
            "proc/pressure/cpu",
            "some avg10=0.10 avg60=0.00 avg300=0.00 total=1\n",
        )
        self.write_file("sys/fs/cgroup/cgroup.controllers", "cpu io memory pids\n")
        self.write_file("sys/kernel/security/lsm", "capability,yama,mshield\n")
        (self.root / "sys/kernel/sched_ext").mkdir(parents=True, exist_ok=True)
        self.write_file("proc/kcore", "")

        hardware = self.engine.detect_hardware()
        cpu = hardware["cpu"]
        self.assertEqual(cpu["vendor"], "AuthenticAMD")
        self.assertEqual(cpu["model"], "Test Ryzen")
        self.assertEqual(cpu["physical_cores"], 1)
        self.assertEqual(cpu["logical_processors"], 2)
        self.assertTrue(cpu["smt"])
        self.assertEqual(cpu["frequency"]["driver"], "amd-pstate-epp")
        self.assertEqual(cpu["frequency"]["current_governor"], "powersave")
        self.assertIn("performance", cpu["frequency"]["governors"])
        self.assertIn("avx2", cpu["instruction_set_extensions"])
        self.assertEqual(len(cpu["cache"]), 1)
        self.assertEqual(cpu["numa"][0]["cpulist"], "0-1")

        self.assertEqual(len(hardware["gpu"]), 1)
        gpu_entry = hardware["gpu"][0]
        self.assertEqual(gpu_entry["vendor"], "amd")
        self.assertEqual(gpu_entry["driver"], "amdgpu")
        self.assertEqual(gpu_entry["model"], "Test Radeon")
        self.assertEqual(gpu_entry["runtime_utilization_percent"], 42)
        self.assertIn("gpu_busy_percent", gpu_entry["controls"])
        self.assertTrue(gpu_entry["acceleration_available"])

        memory = hardware["memory"]
        self.assertEqual(memory["total_mib"], 16000.0)
        self.assertEqual(memory["available_mib"], 8000.0)
        self.assertTrue(memory["psi_available"])
        self.assertEqual(memory["zswap_enabled"], "Y")
        self.assertEqual(memory["psi"]["memory"]["some"]["avg10"], 0.5)

        storage = {item["name"]: item for item in hardware["storage"]}
        self.assertEqual(storage["nvme0n1"]["type"], "nvme")
        self.assertEqual(storage["nvme0n1"]["scheduler"]["current"], "none")
        self.assertIn("bfq", storage["nvme0n1"]["scheduler"]["available"])
        self.assertEqual(storage["sda"]["type"], "rotational")
        self.assertEqual(storage["sda"]["scheduler"]["current"], "bfq")

        kernel = hardware["kernel"]
        self.assertEqual(kernel["release"], KERNEL_RELEASE)
        self.assertTrue(kernel["config"]["available"])
        self.assertEqual(kernel["features"]["CONFIG_SCHED_CLASS_EXT"], "enabled")
        self.assertEqual(kernel["features"]["CONFIG_DEBUG_INFO_BTF"], "enabled")
        self.assertTrue(kernel["runtime"]["psi"]["memory"])
        self.assertIn("memory", kernel["runtime"]["cgroup_controllers"])
        self.assertTrue(kernel["runtime"]["sched_ext_interface"])
        self.assertIn("mshield", kernel["runtime"]["lsm"])
        text = self.engine.hardware_text(hardware)
        self.assertIn("Test Ryzen", text)
        self.assertIn("nvme0n1", text)

    def test_capability_matrix_tracks_active_verified_and_failed_states(self):
        self.write_kernel_config()
        self.assertFalse(self.matrix()["keys"]["vm.swappiness"]["verified"])
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        matrix = self.matrix()
        self.assertEqual(matrix["profile"], "gaming")
        for key in ("vm.swappiness", "cpu.epp", "pcie.aspm"):
            row = matrix["keys"][key]
            self.assertEqual(row["supported"], "supported", key)
            self.assertEqual(row["state"], "active", key)
            self.assertTrue(row["verified"], key)
            self.assertEqual(row["effective_owner"], "mulios-profile", key)
        self.assertIn(
            matrix["keys"]["zswap.enabled"]["state"],
            ("available_inactive", "active"),
        )
        self.write_file("proc/sys/vm/swappiness", "60\n")
        drifted = self.matrix()["keys"]["vm.swappiness"]
        self.assertEqual(drifted["state"], "failed")
        self.assertFalse(drifted["verified"])
        self.assertIn("differs", drifted["reason"])
        verification = self.engine.verification_data()
        self.assertEqual(verification["overall"], "drifted")
        self.assertIn("vm.swappiness", verification["drifting_keys"])
        self.assertIn(
            "Verification: drifted keys: vm.swappiness",
            self.engine.status_text(self.engine.status_data()),
        )

    def test_capability_matrix_reports_external_conflicts_and_power_owners(self):
        self.write_kernel_config()
        self.write_file("usr/lib/sysctl.d/10-vendor.conf", "vm.swappiness=30\n")
        self.write_file(
            "etc/systemd/system/multi-user.target.wants/"
            "power-profiles-daemon.service",
            "",
        )
        matrix = self.matrix()
        swappiness = matrix["keys"]["vm.swappiness"]
        self.assertTrue(swappiness["conflict"])
        self.assertEqual(
            swappiness["effective_owner"],
            "external-sysctl:/usr/lib/sysctl.d/10-vendor.conf",
        )
        self.assertEqual(
            matrix["keys"]["cpu.epp"]["effective_owner"],
            "power-profiles-daemon.service",
        )
        self.assertIn(
            "power-profiles-daemon.service",
            matrix["owners"]["power_management_daemons"],
        )

    def test_disabled_kernel_requirement_marks_key_unsupported_and_is_skipped(self):
        self.write_kernel_config({"CONFIG_CPU_FREQ": "n"})
        matrix = self.matrix()
        epp = matrix["keys"]["cpu.epp"]
        self.assertEqual(epp["supported"], "unsupported")
        self.assertEqual(epp["state"], "unsupported")
        self.assertEqual(epp["effective_owner"], "none")
        self.assertIn("required kernel capability", epp["reason"])
        self.assertEqual(epp["requirements"][0]["state"], "disabled")
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        self.assertEqual(self.runtime_value("cpu.epp"), "default")
        self.assertNotIn("cpu.epp", self.active()["applied"])
        self.assertIn("cpu.epp", self.engine.status_data()["unavailable_keys"])

    def test_missing_sysfs_interfaces_are_reported_unsupported(self):
        self.write_kernel_config()
        (self.root / "sys/module/pcie_aspm/parameters/policy").unlink()
        (self.root / "sys/module/zswap/parameters/enabled").unlink()
        matrix = self.matrix()
        self.assertEqual(matrix["keys"]["pcie.aspm"]["state"], "unsupported")
        self.assertIn("no matching sysfs", matrix["keys"]["pcie.aspm"]["reason"])
        self.assertEqual(matrix["keys"]["zswap.enabled"]["state"], "unsupported")
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        self.assertNotIn("pcie.aspm", self.active()["applied"])
        self.assertNotIn("pcie.aspm", self.config_keys())

    def test_scheduler_capability_disabled_by_config_skips_scxctl(self):
        self.write_kernel_config({"CONFIG_SCHED_CLASS_EXT": "n"})
        log = self.root / "scxctl.log"
        self.fake_bin(
            "scxctl",
            "printf '%s\\n' \"$*\" >> " + str(log) + "\nexit 0\n",
        )
        capability = self.matrix()["scheduler"]
        self.assertEqual(capability["kernel"], "disabled")
        self.assertEqual(capability["state"], "unsupported")
        self.assertFalse(capability["supported"])
        err = io.StringIO()
        out = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(out),
        ):
            self.engine.apply(
                "gaming",
                no_packages=True,
                no_services=True,
                no_scheduler=False,
            )
        self.assertIn("Scheduler change skipped", err.getvalue())
        self.assertFalse(log.exists())
        self.assertIsNone(self.active()["scheduler"])
        self.assertEqual(self.active()["scheduler_target"], "scx_lavd")

    def test_scheduler_capability_requires_btf(self):
        self.write_kernel_config({"CONFIG_DEBUG_INFO_BTF": "n"})
        capability = self.matrix()["scheduler"]
        self.assertEqual(capability["kernel"], "disabled")
        self.assertIn("DEBUG_INFO_BTF", capability["kernel_reason"])
        self.assertEqual(capability["state"], "unsupported")

    def test_scheduler_capability_available_inactive_and_failed(self):
        self.write_kernel_config()
        self.fake_bin("scxctl", "exit 0\n")
        capability = self.matrix()["scheduler"]
        self.assertEqual(capability["kernel"], "enabled")
        self.assertTrue(capability["scxctl_available"])
        self.assertEqual(capability["state"], "available_inactive")
        self.assertFalse(self.engine.load_active(write=False)["scheduler_attempted"])
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        self.assertEqual(self.matrix()["scheduler"]["state"], "available_inactive")
        self.fake_bin("scxctl", "exit 1\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.apply_quietly(
                "gaming",
                no_packages=True,
                no_services=True,
                no_scheduler=False,
            )
        active = self.active()
        self.assertTrue(active["scheduler_attempted"])
        self.assertIsNone(active["scheduler"])
        self.assertEqual(self.matrix()["scheduler"]["state"], "failed")

    def test_verification_failure_rolls_back_profile_switch(self):
        self.write_kernel_config()
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        active_before = self.active()
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        with (
            mock.patch.object(
                self.engine,
                "_verify_runtime",
                return_value={
                    "vm.swappiness": {
                        "expected": "10",
                        "observed": "9000",
                        "verified": False,
                        "reason": "read-back mismatch",
                    }
                },
            ),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(
                profile.ProfileError, "read-back verification failed"
            ),
        ):
            self.engine.apply(
                "casual",
                no_packages=True,
                no_services=True,
                no_scheduler=True,
            )
        self.assertEqual(self.active(), active_before)
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(self.runtime_value("vm.swappiness"), "10")
        self.assertEqual(self.runtime_value("cpu.epp"), "performance")
        self.assertFalse(self.engine.transaction_file.exists())

    def test_interrupted_apply_recovers_on_next_engine_start(self):
        self.write_kernel_config()
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        active_before = self.read_file("etc/mulios-profile/active.json")
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        with (
            mock.patch.object(
                self.engine, "_apply_services", side_effect=KeyboardInterrupt
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.engine.apply(
                "casual",
                no_packages=True,
                no_services=False,
                no_scheduler=True,
            )
        self.assertTrue(self.engine.transaction_file.exists())
        self.assertEqual(self.engine.recovery_status()["needed"], True)
        fresh = self.make_engine()
        status = fresh.status_data()
        self.assertTrue(status["recovery"]["needed"])
        self.assertTrue(fresh.transaction_file.exists())
        result = fresh.recover_pending()
        self.assertEqual(result["action"], "rolled_back")
        self.assertFalse(fresh.transaction_file.exists())
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(fresh.load_active()["profile"], "gaming")
        self.assertEqual(fresh.read_key("vm.swappiness"), "10")
        self.assertEqual(fresh.read_key("cpu.epp"), "performance")
        self.assertFalse(fresh.recover_pending()["needed"])

    def test_committed_journal_is_finalized_not_rolled_back(self):
        self.write_kernel_config()
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        snapshot = self.engine._snapshot_files(self.engine._state_snapshot_paths())
        self.engine._start_journal("apply", "casual", snapshot)
        self.write_file("etc/sysctl.d/90-mulios-profile.conf", "sentinel\n")
        digest = hashlib.sha256(self.engine.active_file.read_bytes()).hexdigest()
        self.engine._update_journal(post_active_sha256=digest)
        result = self.engine.recover_pending()
        self.assertEqual(result["action"], "finalized")
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), "sentinel\n"
        )
        self.assertFalse(self.engine.transaction_file.exists())

    def test_unsafe_journal_path_is_rejected_without_changes(self):
        self.write_file("etc/passwd", "sentinel-passwd\n")
        journal = {
            "schema_version": 1,
            "operation": "apply",
            "profile": "gaming",
            "started_at": "2026-01-01T00:00:00Z",
            "files": [{"path": "/etc/passwd", "content": None}],
            "runtime": {},
            "previous_scheduler": None,
            "scheduler_attempted": False,
            "post_active_sha256": None,
        }
        self.write_file("etc/mulios-profile/transaction.json", json.dumps(journal))
        status = self.engine.recovery_status()
        self.assertTrue(status["needed"])
        self.assertFalse(status["valid"])
        self.assertIn("unsafe path", status["error"])
        with self.assertRaisesRegex(profile.ProfileError, "unsafe path"):
            self.engine.recover_pending()
        self.assertEqual(self.read_file("etc/passwd"), "sentinel-passwd\n")
        self.assertTrue(self.engine.transaction_file.exists())

    def test_journal_rejects_unsafe_sysfs_runtime_path(self):
        journal = {
            "schema_version": 1,
            "operation": "apply",
            "profile": "gaming",
            "started_at": "2026-01-01T00:00:00Z",
            "files": [],
            "runtime": {
                "cpu.epp": {
                    "/sys/devices/system/cpu/cpu0/cpufreq/../../../../etc/passwd": "x"
                }
            },
            "previous_scheduler": None,
            "scheduler_attempted": False,
            "post_active_sha256": None,
        }
        self.write_file("etc/mulios-profile/transaction.json", json.dumps(journal))
        with self.assertRaises(profile.ProfileError):
            self.engine.recover_pending()

    def test_failed_rollback_keeps_journal_for_manual_recovery(self):
        self.write_kernel_config()
        self.apply_quietly(
            "gaming",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        with (
            mock.patch.object(
                self.engine, "_apply_services", side_effect=RuntimeError("boom")
            ),
            mock.patch.object(
                self.engine,
                "_restore_runtime_snapshot",
                side_effect=profile.ProfileError("rollback broken"),
            ),
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(
                profile.ProfileError, "cannot roll back failed apply"
            ),
        ):
            self.engine.apply(
                "casual",
                no_packages=True,
                no_services=False,
                no_scheduler=True,
            )
        self.assertTrue(self.engine.transaction_file.exists())
        fresh = self.make_engine()
        result = fresh.recover_pending()
        self.assertEqual(result["action"], "rolled_back")
        self.assertEqual(fresh.load_active()["profile"], "gaming")
        self.assertEqual(fresh.read_key("vm.swappiness"), "10")
        self.assertFalse(fresh.transaction_file.exists())

    def test_interrupted_reset_recovers_previous_applied_profile(self):
        self.write_kernel_config()
        self.fake_bin("systemctl", "exit 0\n")
        self.apply_quietly(
            "code",
            no_packages=True,
            no_services=True,
            no_scheduler=True,
        )
        active_before = self.read_file("etc/mulios-profile/active.json")
        config_before = self.read_file("etc/sysctl.d/90-mulios-profile.conf")
        with (
            mock.patch.object(
                self.engine, "_apply_services", side_effect=KeyboardInterrupt
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.engine.reset(no_services=False, no_scheduler=True)
        self.assertTrue(self.engine.transaction_file.exists())
        fresh = self.make_engine()
        result = fresh.recover_pending()
        self.assertEqual(result["action"], "rolled_back")
        self.assertEqual(
            self.read_file("etc/mulios-profile/active.json"), active_before
        )
        self.assertEqual(
            self.read_file("etc/sysctl.d/90-mulios-profile.conf"), config_before
        )
        self.assertEqual(fresh.load_active()["profile"], "code")
        expected_applied = json.loads(active_before)["applied"]
        for key, value in expected_applied.items():
            self.assertEqual(fresh.read_key(key), value)

    def test_preview_shows_objective_and_unverified_outcomes(self):
        self.write_kernel_config()
        data = self.engine.preview("gaming")
        text = self.engine.preview_text(data)
        self.assertIn("Objective:", text)
        self.assertIn("Priorities:", text)
        self.assertIn("Constraints:", text)
        self.assertIn("unverified", text)
        self.assertIn("Scheduler capability:", text)

    def test_status_and_preview_keep_settings_app_json_fields(self):
        status = self.engine.status_data()
        for field in (
            "schema_version",
            "generated_at",
            "active_profile",
            "kernel_release",
            "scheduler",
            "pending",
            "pending_actions",
            "active_source",
            "groups",
            "unavailable_keys",
            "conflicts",
        ):
            self.assertIn(field, status)
        for field in ("active", "profile", "scxctl_available"):
            self.assertIn(field, status["scheduler"])
        preview = self.engine.preview("gaming", groups=["streaming"])
        self.assertEqual(preview["groups"], ["streaming"])
        for field in (
            "profile",
            "name",
            "description",
            "settings",
            "packages",
            "groups",
            "services",
            "scheduler",
            "warnings",
        ):
            self.assertIn(field, preview)
        for field in ("repo", "aur", "optional_groups"):
            self.assertIn(field, preview["packages"])
        for field in ("enable", "disable"):
            self.assertIn(field, preview["services"])
        for field in ("profile", "command"):
            self.assertIn(field, preview["scheduler"])

    def test_preview_text_lists_profile_metadata_from_describe(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = profile.main(["describe", "gaming", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(output.getvalue())
        self.assertTrue(data["objective"])
        self.assertTrue(data["priorities"])
        self.assertTrue(data["constraints"])
        self.assertTrue(data["expected_outcomes"])
        with self.assertRaises(SystemExit):
            profile.main(["describe", "gaming", "--bogus"])


if __name__ == "__main__":
    unittest.main()
