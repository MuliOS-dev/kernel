import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SPEC_PATH = Path(__file__).resolve().parents[1] / "mulios-profile.py"
spec = importlib.util.spec_from_file_location("mulios_profile", SPEC_PATH)
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)

KERNEL_RELEASE = "7.2.3-MULIOS"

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
            dmesg_bin=str(self.root / "bin/dmesg"),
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

    def test_schema_targets_release_7_2_3_mulios(self):
        self.assertEqual(profile.SCHEMA["target_kernel"], "7.2.3-MULIOS")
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
                dmesg_bin=str(root2 / "bin/dmesg"),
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
        self.assertIn("Baseline: kernel 7.2.3-MULIOS", text)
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


if __name__ == "__main__":
    unittest.main()
