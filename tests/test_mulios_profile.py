import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "mulios_profile", Path(__file__).resolve().parents[1] / "mulios-profile.py"
)
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


class ProfileTests(unittest.TestCase):
    def test_seven_profiles_exist(self):
        self.assertEqual(
            set(profile.PROFILES),
            {"gaming", "code", "ai", "study", "privacy", "casual", "custom"},
        )

    def test_all_presets_validate(self):
        for settings in profile.PROFILES.values():
            profile.validate(settings)

    def test_every_supported_profile_has_a_description(self):
        self.assertEqual(set(profile.PROFILE_DESCRIPTIONS), set(profile.PROFILES))
        self.assertTrue(all(text.strip() for text in profile.PROFILE_DESCRIPTIONS.values()))

    def test_unknown_setting_is_rejected(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate({"kernel.unknown": "1"})

    def test_out_of_range_value_is_rejected(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate({"vm.swappiness": "201"})

    def test_background_dirty_ratio_cannot_exceed_dirty_ratio(self):
        with self.assertRaises(profile.ProfileError):
            profile.validate({
                "vm.dirty_background_ratio": "30",
                "vm.dirty_ratio": "20",
            })

    def test_switching_profiles_restores_unmodified_baseline_values(self):
        baseline = {"kernel.dmesg_restrict": "0", "vm.swappiness": "60"}
        settings = profile.effective_settings("casual", baseline)
        self.assertEqual(settings["kernel.dmesg_restrict"], "0")


if __name__ == "__main__":
    unittest.main()
