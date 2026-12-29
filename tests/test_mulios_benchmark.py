import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SPEC_PATH = Path(__file__).resolve().parents[1] / "mulios-benchmark.py"
spec = importlib.util.spec_from_file_location("mulios_benchmark", SPEC_PATH)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class StatisticsTests(unittest.TestCase):
    def test_summarize_reports_mean_variance_and_confidence_width(self):
        stats = benchmark.summarize([1.0, 2.0, 3.0])
        self.assertEqual(stats["n"], 3)
        self.assertAlmostEqual(stats["mean"], 2.0)
        self.assertAlmostEqual(stats["median"], 2.0)
        self.assertAlmostEqual(stats["stdev"], 1.0)
        self.assertAlmostEqual(stats["ci95_half_width"], 4.303 / (3**0.5), places=3)
        self.assertAlmostEqual(stats["relative_stdev_percent"], 50.0)

    def test_summarize_handles_empty_input(self):
        stats = benchmark.summarize([])
        self.assertEqual(stats["n"], 0)
        self.assertIsNone(stats["mean"])

    def test_constant_zero_variance_improvement_is_detected(self):
        result = benchmark.compare_measurements(
            [100.0, 100.0, 100.0],
            [120.0, 120.0, 120.0],
            [100.0, 100.0, 100.0],
            "higher",
            1.0,
        )
        self.assertEqual(result["classification"], "improvement")
        self.assertTrue(result["statistically_meaningful"])
        self.assertTrue(result["practically_meaningful"])
        self.assertFalse(result["baseline_drift"])

    def test_regression_is_classified_separately(self):
        result = benchmark.compare_measurements(
            [100.0, 100.0, 100.0],
            [90.0, 90.0, 90.0],
            [100.0, 100.0, 100.0],
            "higher",
            1.0,
        )
        self.assertEqual(result["classification"], "regression")

    def test_lower_is_better_metric_improves_with_lower_values(self):
        result = benchmark.compare_measurements(
            [10.0, 10.0, 10.0],
            [8.0, 8.0, 8.0],
            [10.0, 10.0, 10.0],
            "lower",
            1.0,
        )
        self.assertEqual(result["classification"], "improvement")

    def test_small_difference_below_threshold_is_not_practical(self):
        result = benchmark.compare_measurements(
            [100.0, 100.0, 100.0],
            [100.2, 100.2, 100.2],
            [100.0, 100.0, 100.0],
            "higher",
            1.0,
        )
        self.assertEqual(result["classification"], "no_meaningful_change")
        self.assertTrue(result["statistically_meaningful"])
        self.assertFalse(result["practically_meaningful"])

    def test_noisy_difference_is_not_claimed(self):
        result = benchmark.compare_measurements(
            [90.0, 110.0, 100.0],
            [92.0, 108.0, 102.0],
            [88.0, 112.0, 100.0],
            "higher",
            1.0,
        )
        self.assertNotEqual(result["classification"], "improvement")

    def test_drifting_baseline_blocks_benefit_claim(self):
        result = benchmark.compare_measurements(
            [100.0, 100.0, 100.0],
            [120.0, 120.0, 120.0],
            [130.0, 130.0, 130.0],
            "higher",
            1.0,
        )
        self.assertTrue(result["baseline_drift"])
        self.assertEqual(result["classification"], "unverified")

    def test_single_run_is_unverified_not_a_claim(self):
        result = benchmark.compare_measurements(
            [100.0],
            [120.0],
            [100.0],
            "higher",
            1.0,
        )
        self.assertEqual(result["classification"], "unverified")


class ToolAndMetricTests(unittest.TestCase):
    def test_detect_tools_uses_injected_lookup(self):
        def fake_which(name):
            return f"/usr/bin/{name}" if name in ("sysbench", "fio") else None

        tools = benchmark.detect_tools(fake_which)
        self.assertEqual(tools["sysbench"], "/usr/bin/sysbench")
        self.assertEqual(tools["fio"], "/usr/bin/fio")
        self.assertIsNone(tools["stress-ng"])

    def test_parse_metrics_aliases_and_validation(self):
        self.assertEqual(
            benchmark.parse_metrics("cpu,latency,throughput"),
            ["cpu", "wakeup"],
        )
        self.assertIn("io", benchmark.parse_metrics("all"))
        with self.assertRaises(benchmark.ProfileError):
            benchmark.parse_metrics("not-a-metric")

    def test_from_root_probes_read_psi_from_alternate_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            psi = root / "proc/pressure/memory"
            psi.parent.mkdir(parents=True)
            psi.write_text(
                "some avg10=1.25 avg60=0.00 avg300=0.00 total=0\n"
                "full avg10=0.25 avg60=0.00 avg300=0.00 total=0\n",
                encoding="utf-8",
            )
            probes = benchmark.BenchmarkProbes(root=root)
            readings = probes._probe_psi()
            self.assertEqual(readings["psi_memory_some_avg10"]["value"], 1.25)

    def test_python_cpu_probe_falls_back_without_sysbench(self):
        probes = benchmark.BenchmarkProbes(which=lambda name: None)
        reading = probes._probe_cpu()["cpu_throughput"]
        self.assertEqual(reading["detail"]["tool"], "python-sha256")
        self.assertGreater(reading["value"], 0)


class FakeEngine:
    def __init__(self, active_profile="casual"):
        self.root = Path("/tmp/mulios-benchmark-test-root")
        self.profiles = {"gaming": {}, "casual": {}}
        self.kernel_release = "7.3.10-MULIOS"
        self.active = active_profile
        self.calls = []

    def load_active(self, write=False):
        return {"profile": self.active}

    def apply(self, profile, **kwargs):
        self.calls.append(("apply", profile, kwargs))
        self.active = profile

    def reset(self, **kwargs):
        self.calls.append(("reset", kwargs))
        self.active = "none"


class FakeProbes:
    def __init__(self, values):
        self.values = list(values)
        self.calls = 0

    def measure(self, metrics):
        if not self.values:
            raise RuntimeError("no more probe values")
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        self.calls += 1
        return {
            "cpu_throughput": {
                "value": value,
                "unit": "MB/s",
                "detail": {"tool": "fake"},
            }
        }


class RunnerTests(unittest.TestCase):
    def test_compare_sequence_applies_profile_then_restores_original(self):
        engine = FakeEngine(active_profile="casual")
        probes = FakeProbes([100, 120, 100, 100, 121, 100])
        runner = benchmark.BenchmarkRunner(engine, probes=probes, tools={})
        report = runner.run_compare("gaming", runs=2, metrics=["cpu"])
        result = report["results"]["cpu_throughput"]
        self.assertEqual(result["classification"], "improvement")
        self.assertEqual(result["baseline"]["n"], 2)
        self.assertEqual(result["profile"]["n"], 2)
        self.assertEqual(result["baseline_after"]["n"], 2)
        apply_calls = [call for call in engine.calls if call[0] == "apply"]
        self.assertEqual(apply_calls[0][1], "gaming")
        self.assertTrue(apply_calls[0][2]["no_packages"])
        self.assertTrue(apply_calls[0][2]["no_services"])
        self.assertTrue(apply_calls[0][2]["no_scheduler"])
        self.assertEqual(apply_calls[-1][1], "casual")
        reset_calls = [call for call in engine.calls if call[0] == "reset"]
        self.assertEqual(len(reset_calls), 4)
        self.assertTrue(all(call[1]["no_services"] for call in reset_calls))
        self.assertTrue(all(call[1]["no_scheduler"] for call in reset_calls))

    def test_compare_restores_original_profile_when_probe_fails(self):
        engine = FakeEngine(active_profile="casual")
        probes = FakeProbes([100, RuntimeError("probe failed")])
        runner = benchmark.BenchmarkRunner(engine, probes=probes, tools={})
        with self.assertRaisesRegex(RuntimeError, "probe failed"):
            runner.run_compare("gaming", runs=1, metrics=["cpu"])
        apply_calls = [call for call in engine.calls if call[0] == "apply"]
        self.assertEqual(apply_calls[-1][1], "casual")

    def test_unknown_profile_is_rejected_before_touching_engine(self):
        engine = FakeEngine()
        runner = benchmark.BenchmarkRunner(engine, probes=FakeProbes([]), tools={})
        with self.assertRaises(benchmark.ProfileError):
            runner.run_compare("unknown", runs=1)
        self.assertEqual(engine.calls, [])

    def test_report_is_strict_json(self):
        engine = FakeEngine(active_profile="casual")
        probes = FakeProbes([100, 120, 100])
        runner = benchmark.BenchmarkRunner(engine, probes=probes, tools={})
        report = runner.run_compare("gaming", runs=1, metrics=["cpu"])
        parsed = json.loads(json.dumps(report))
        self.assertEqual(parsed["profile"], "gaming")
        self.assertEqual(parsed["conditions"]["kernel_release"], "7.3.10-MULIOS")


class CliTests(unittest.TestCase):
    def test_detect_json_lists_probes_and_tools(self):
        output = io.StringIO()
        with (
            mock.patch.object(benchmark, "detect_tools", return_value={"fio": None}),
            contextlib.redirect_stdout(output),
        ):
            code = benchmark.main(["detect", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(output.getvalue())
        self.assertIn("cpu", data["probes"])
        self.assertIn("cpu_throughput", data["metrics"])
        self.assertEqual(data["tools"]["fio"], None)


if __name__ == "__main__":
    unittest.main()
