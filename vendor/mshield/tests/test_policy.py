import tempfile
import unittest
from pathlib import Path

from tools.mshield_policy import PolicyError, parse_policy


class PolicyParserTests(unittest.TestCase):
    def parse_text(self, text):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "policy.conf"
            path.write_text(text, encoding="utf-8")
            return parse_policy(path)

    def test_default_policy(self):
        self.assertEqual(
            parse_policy(Path(__file__).parents[1] / "policies/default.conf"),
            {"ptrace_scope": 1, "ptrace_read_scope": 0},
        )

    def test_all_shipped_policies(self):
        for path in (Path(__file__).parents[1] / "policies").glob("*.conf"):
            with self.subTest(path=path.name):
                policy = parse_policy(path)
                self.assertIn(policy["ptrace_scope"], range(4))
                self.assertIn(policy["ptrace_read_scope"], range(4))

    def test_comments_and_whitespace(self):
        self.assertEqual(
            self.parse_text(" # comment\n ptrace_scope = 2 # strict\nptrace_read_scope=1\n"),
            {"ptrace_scope": 2, "ptrace_read_scope": 1},
        )

    def test_old_policy_defaults_read_scope_to_off(self):
        self.assertEqual(
            self.parse_text("ptrace_scope=1\n"),
            {"ptrace_scope": 1, "ptrace_read_scope": 0},
        )

    def test_missing_required_setting(self):
        with self.assertRaises(PolicyError):
            self.parse_text("# empty\nptrace_read_scope=1\n")

    def test_unknown_setting(self):
        with self.assertRaises(PolicyError):
            self.parse_text("ptrace_scope=1\nnetwork=deny\n")

    def test_duplicate_setting(self):
        with self.assertRaises(PolicyError):
            self.parse_text("ptrace_scope=1\nptrace_scope=2\n")

    def test_out_of_range_or_noninteger(self):
        for key in ("ptrace_scope", "ptrace_read_scope"):
            for value in ("-1", "4", "false", "1.5"):
                text = (
                    f"{key}={value}\n"
                    if key == "ptrace_scope"
                    else f"ptrace_scope=1\n{key}={value}\n"
                )
                with self.subTest(key=key, value=value), self.assertRaises(PolicyError):
                    self.parse_text(text)

    def test_malformed_line(self):
        with self.assertRaises(PolicyError):
            self.parse_text("ptrace_scope 1\n")


if __name__ == "__main__":
    unittest.main()
