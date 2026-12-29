#!/usr/bin/env python3
"""Benchmark MuliOS workload profiles with repeated, comparable runs."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path


def _load_profile_module():
    path = Path(__file__).resolve().with_name("mulios-profile.py")
    spec = importlib.util.spec_from_file_location("mulios_profile", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


profile = _load_profile_module()
ProfileError = profile.ProfileError

PROBE_NAMES = ("cpu", "memory", "wakeup", "io", "idle", "psi")

METRIC_META = {
    "cpu_throughput": {
        "better": "higher",
        "description": "Fixed-work CPU throughput measured for a short interval.",
    },
    "memory_throughput": {
        "better": "higher",
        "description": "User-space memory copy throughput.",
    },
    "wakeup_latency_us": {
        "better": "lower",
        "description": "Median pipe wake-up latency between two processes.",
    },
    "io_throughput_mb_s": {
        "better": "higher",
        "description": "Buffered write and fsync throughput to one temporary file.",
    },
    "idle_cpu_percent": {
        "better": "lower",
        "description": "System-wide CPU busy percentage sampled while idle.",
    },
    "idle_ram_used_mib": {
        "better": "lower",
        "description": "RAM in use from MemTotal minus MemAvailable.",
    },
    "psi_cpu_some_avg10": {
        "better": "lower",
        "description": "CPU pressure stall information, some avg10.",
    },
    "psi_memory_some_avg10": {
        "better": "lower",
        "description": "Memory pressure stall information, some avg10.",
    },
    "psi_io_some_avg10": {
        "better": "lower",
        "description": "I/O pressure stall information, some avg10.",
    },
}

TOOL_NAMES = (
    "sysbench",
    "stress-ng",
    "fio",
    "cyclictest",
    "perf",
    "turbostat",
    "powertop",
    "sensors",
    "cpupower",
    "nvidia-smi",
    "rocm-smi",
)

T_CRITICAL_95 = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
    11: 2.201,
    12: 2.179,
    13: 2.160,
    14: 2.145,
    15: 2.131,
    16: 2.120,
    17: 2.110,
    18: 2.101,
    19: 2.093,
    20: 2.086,
    21: 2.080,
    22: 2.074,
    23: 2.069,
    24: 2.064,
    25: 2.060,
    26: 2.056,
    27: 2.052,
    28: 2.048,
    29: 2.045,
    30: 2.042,
}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _t_critical(df: int) -> float:
    if df <= 0:
        return 1.96
    if df >= 60:
        return 1.96
    if df >= 30:
        return T_CRITICAL_95[30]
    return T_CRITICAL_95[df]


def detect_tools(find=None) -> dict[str, str | None]:
    find = find or shutil.which
    return {name: find(name) for name in TOOL_NAMES}


def summarize(values) -> dict:
    cleaned = [float(value) for value in values if value is not None]
    n = len(cleaned)
    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "median": None,
            "stdev": None,
            "stderr": None,
            "ci95_half_width": None,
            "min": None,
            "max": None,
            "raw": [],
            "relative_stdev_percent": None,
        }
    mean = statistics.fmean(cleaned)
    median = statistics.median(cleaned)
    stdev = statistics.stdev(cleaned) if n > 1 else None
    stderr = stdev / math.sqrt(n) if stdev is not None else None
    t_value = _t_critical(n - 1)
    ci95 = t_value * stderr if stderr is not None else None
    return {
        "n": n,
        "mean": mean,
        "median": median,
        "stdev": stdev,
        "stderr": stderr,
        "ci95_half_width": ci95,
        "min": min(cleaned),
        "max": max(cleaned),
        "raw": cleaned,
        "relative_stdev_percent": (
            stdev / abs(mean) * 100.0 if stdev is not None and mean else None
        ),
    }


def compare_measurements(
    baseline_values,
    profile_values,
    baseline_after_values,
    better: str,
    min_effect_pct: float,
) -> dict:
    baseline = summarize(baseline_values)
    optimized = summarize(profile_values)
    after = summarize(baseline_after_values)
    result = {
        "baseline": baseline,
        "profile": optimized,
        "baseline_after": after,
        "better": better,
        "statistically_meaningful": None,
        "practically_meaningful": None,
        "percent_difference": None,
        "absolute_difference": None,
        "ci95_difference": None,
        "classification": "unverified",
        "baseline_drift": False,
        "notes": [],
    }
    if baseline["n"] == 0 or optimized["n"] == 0:
        result["notes"].append("no measurements for one or more conditions")
        return result
    difference = optimized["mean"] - baseline["mean"]
    percent = difference / abs(baseline["mean"]) * 100.0 if baseline["mean"] else None
    result["absolute_difference"] = difference
    result["percent_difference"] = percent
    if baseline["n"] >= 2 and optimized["n"] >= 2:
        s1 = baseline["stdev"]
        s2 = optimized["stdev"]
        se_sq = (s1 * s1) / baseline["n"] + (s2 * s2) / optimized["n"]
        se = math.sqrt(se_sq)
        denominator = 0.0
        if s1 and baseline["n"] > 1:
            denominator += ((s1 * s1) / baseline["n"]) ** 2 / (baseline["n"] - 1)
        if s2 and optimized["n"] > 1:
            denominator += ((s2 * s2) / optimized["n"]) ** 2 / (optimized["n"] - 1)
        if se_sq == 0:
            result["ci95_difference"] = {
                "low": difference,
                "high": difference,
                "df": None,
            }
            result["statistically_meaningful"] = difference != 0
        elif denominator > 0:
            df = int((se_sq * se_sq) / denominator)
            t_value = _t_critical(df)
            low = difference - t_value * se
            high = difference + t_value * se
            result["ci95_difference"] = {"low": low, "high": high, "df": df}
            result["statistically_meaningful"] = high < 0 or low > 0
    if percent is not None:
        result["practically_meaningful"] = abs(percent) >= min_effect_pct
    if after["n"] >= 2 and baseline["n"] >= 2:
        drift = compare_measurements(
            baseline["raw"],
            after["raw"],
            [],
            better,
            min_effect_pct,
        )
        if drift["statistically_meaningful"] and drift["practically_meaningful"]:
            result["baseline_drift"] = True
            result["notes"].append(
                "baseline changed after disabling the profile; investigate drift"
            )
    if result["baseline_drift"]:
        result["classification"] = "unverified"
        result["notes"].append("no benefit claim while baseline drift is meaningful")
        return result
    better_direction = difference < 0 if better == "lower" else difference > 0
    if (
        result["statistically_meaningful"] is True
        and result["practically_meaningful"] is True
    ):
        result["classification"] = "improvement" if better_direction else "regression"
    elif (
        result["statistically_meaningful"] is False
        or result["practically_meaningful"] is False
    ):
        result["classification"] = "no_meaningful_change"
    else:
        result["classification"] = "unverified"
        result["notes"].append("insufficient runs or variance for a 95% decision")
    return result


class BenchmarkProbes:
    def __init__(
        self, root: Path = Path("/"), which=None, cpu_count: int | None = None
    ):
        self.root = Path(root)
        self.which = which or shutil.which
        self.cpu_count = cpu_count or (os.cpu_count() or 1)

    def _read_root(self, relative: str) -> str | None:
        try:
            return (
                (self.root / relative.lstrip("/"))
                .read_text(encoding="utf-8", errors="replace")
                .strip()
            )
        except OSError:
            return None

    def _probe_cpu(self) -> dict:
        sysbench = self.which("sysbench")
        if sysbench:
            command = [
                sysbench,
                "cpu",
                "--cpu-max-prime=20000",
                f"--threads={min(4, self.cpu_count)}",
                "--time=2",
                "run",
            ]
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                result = None
            if result is not None:
                match = re.search(r"events per second:\s*([0-9.]+)", result.stdout)
                if match:
                    return {
                        "cpu_throughput": {
                            "value": float(match.group(1)),
                            "unit": "events/s",
                            "detail": {"tool": "sysbench", "command": command},
                        }
                    }
        payload = b"mulios-profile-benchmark" * 4096
        iterations = 0
        started = time.perf_counter()
        deadline = started + 0.35
        digest = hashlib.sha256()
        while time.perf_counter() < deadline:
            digest.update(payload)
            digest.update(digest.digest())
            iterations += 1
        elapsed = max(time.perf_counter() - started, 1e-9)
        megabytes = iterations * len(payload) / 1_000_000.0
        return {
            "cpu_throughput": {
                "value": megabytes / elapsed,
                "unit": "MB/s",
                "detail": {
                    "tool": "python-sha256",
                    "bytes_hashed": iterations * len(payload),
                    "seconds": elapsed,
                    "digest_prefix": digest.hexdigest()[:16],
                },
            }
        }

    def _probe_memory(self) -> dict | None:
        size = 32 * 1024 * 1024
        source = bytearray(b"m" * size)
        target = bytearray(size)
        started = time.perf_counter()
        deadline = started + 0.35
        iterations = 0
        while time.perf_counter() < deadline:
            target[:] = source
            iterations += 1
        elapsed = max(time.perf_counter() - started, 1e-9)
        if iterations == 0:
            return None
        throughput = (iterations * size / (1024.0 * 1024.0)) / elapsed
        return {
            "memory_throughput": {
                "value": throughput,
                "unit": "MiB/s",
                "detail": {
                    "tool": "python-bytearray-copy",
                    "bytes_per_iteration": size,
                    "iterations": iterations,
                    "seconds": elapsed,
                },
            }
        }

    def _probe_wakeup(self) -> dict | None:
        try:
            read_ready, write_ready = os.pipe()
            read_reply, write_reply = os.pipe()
            pid = os.fork()
        except (AttributeError, OSError):
            return None
        if pid == 0:
            try:
                os.close(write_ready)
                os.close(read_reply)
                while True:
                    data = os.read(read_ready, 1)
                    if not data:
                        break
                    os.write(write_reply, b"x")
            finally:
                os._exit(0)
        os.close(read_ready)
        os.close(write_reply)
        samples = []
        try:
            for index in range(220):
                started = time.perf_counter_ns()
                os.write(write_ready, b"x")
                os.read(read_reply, 1)
                elapsed_us = (time.perf_counter_ns() - started) / 1000.0
                if index >= 20:
                    samples.append(elapsed_us / 2.0)
        except OSError:
            samples = []
        finally:
            os.close(write_ready)
            os.close(read_reply)
            try:
                os.waitpid(pid, 0)
            except OSError:
                pass
        if not samples:
            return None
        return {
            "wakeup_latency_us": {
                "value": statistics.median(samples),
                "unit": "us",
                "detail": {"tool": "python-pipe-ipc", "samples": len(samples)},
            }
        }

    def _probe_io(self) -> dict | None:
        block = b"m" * (1024 * 1024)
        count = 32
        path = None
        try:
            started = time.perf_counter()
            with tempfile.NamedTemporaryFile(delete=False) as handle:
                path = Path(handle.name)
                for _ in range(count):
                    handle.write(block)
                handle.flush()
                os.fsync(handle.fileno())
            elapsed = max(time.perf_counter() - started, 1e-9)
        except OSError:
            return None
        finally:
            if path is not None:
                try:
                    path.unlink()
                except OSError:
                    pass
        return {
            "io_throughput_mb_s": {
                "value": (count * len(block) / (1024.0 * 1024.0)) / elapsed,
                "unit": "MB/s",
                "detail": {
                    "tool": "python-write-fsync",
                    "bytes": count * len(block),
                    "seconds": elapsed,
                },
            }
        }

    def _probe_idle(self) -> dict | None:
        first = self._read_root("/proc/stat")
        if not first:
            return None
        time.sleep(0.25)
        second = self._read_root("/proc/stat")
        if not second:
            return None

        def parse(text: str):
            for line in text.splitlines():
                if line.startswith("cpu "):
                    return [int(value) for value in line.split()[1:]]
            return None

        first_values = parse(first)
        second_values = parse(second)
        if not first_values or not second_values:
            return None
        deltas = [
            max(0, second_values[i] - first_values[i])
            for i in range(min(len(first_values), len(second_values)))
        ]
        total = sum(deltas)
        if total <= 0:
            return None
        idle = deltas[3] + (deltas[4] if len(deltas) > 4 else 0)
        result = {
            "idle_cpu_percent": {
                "value": max(0.0, (1.0 - idle / total) * 100.0),
                "unit": "percent",
                "detail": {"tool": "proc-stat", "ticks": total},
            }
        }
        meminfo = self._read_root("/proc/meminfo")
        if meminfo:
            values = {}
            for line in meminfo.splitlines():
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                parts = rest.split()
                if parts:
                    try:
                        values[name.strip()] = int(parts[0])
                    except ValueError:
                        continue
            if "MemTotal" in values and "MemAvailable" in values:
                used_mib = (values["MemTotal"] - values["MemAvailable"]) / 1024.0
                result["idle_ram_used_mib"] = {
                    "value": used_mib,
                    "unit": "MiB",
                    "detail": {"tool": "proc-meminfo"},
                }
        return result

    def _probe_psi(self) -> dict:
        result = {}
        for resource in ("cpu", "memory", "io"):
            text = self._read_root(f"/proc/pressure/{resource}")
            if not text:
                continue
            for line in text.splitlines():
                if not line.startswith("some "):
                    continue
                match = re.search(r"avg10=([0-9.]+)", line)
                if match:
                    result[f"psi_{resource}_some_avg10"] = {
                        "value": float(match.group(1)),
                        "unit": "percent",
                        "detail": {"tool": "proc-pressure", "resource": resource},
                    }
                break
        return result

    def measure(self, metrics) -> dict[str, dict]:
        selected = set(metrics)
        result: dict[str, dict] = {}
        if "idle" in selected:
            idle = self._probe_idle()
            if idle:
                result.update(idle)
        if "psi" in selected:
            result.update(self._probe_psi())
        if "cpu" in selected:
            result.update(self._probe_cpu())
        if "memory" in selected:
            memory = self._probe_memory()
            if memory:
                result.update(memory)
        if "wakeup" in selected:
            wakeup = self._probe_wakeup()
            if wakeup:
                result.update(wakeup)
        if "io" in selected:
            io_result = self._probe_io()
            if io_result:
                result.update(io_result)
        return result


def parse_metrics(value: str) -> list[str]:
    aliases = {name: name for name in PROBE_NAMES}
    aliases["latency"] = "wakeup"
    aliases["throughput"] = "cpu"
    result = []
    for token in value.split(","):
        name = token.strip().lower()
        if not name:
            continue
        if name == "all":
            for probe_name in PROBE_NAMES:
                if probe_name not in result:
                    result.append(probe_name)
            continue
        if name not in aliases:
            raise ProfileError(
                f"unknown benchmark metric {token!r}; choose from "
                + ", ".join((*PROBE_NAMES, "all"))
            )
        probe_name = aliases[name]
        if probe_name not in result:
            result.append(probe_name)
    if not result:
        raise ProfileError("at least one benchmark metric is required")
    return result


class BenchmarkRunner:
    def __init__(self, engine, probes=None, tools=None):
        self.engine = engine
        self.probes = probes or BenchmarkProbes(root=getattr(engine, "root", Path("/")))
        self.tools = tools if tools is not None else detect_tools()

    def _quiet(self, callback, *args, **kwargs):
        output = io.StringIO()
        errors = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(errors),
        ):
            return callback(*args, **kwargs)

    def run_compare(
        self,
        profile_name: str,
        runs: int = 3,
        metrics=("cpu", "memory", "wakeup", "idle"),
        min_effect_pct: float = 1.0,
    ) -> dict:
        if profile_name not in self.engine.profiles:
            raise ProfileError(f"unknown profile: {profile_name}")
        if runs < 1:
            raise ProfileError("runs must be at least 1")
        if min_effect_pct < 0:
            raise ProfileError("min-effect-percent must not be negative")
        root = getattr(self.engine, "root", Path("/"))
        if root == Path("/") and os.geteuid() != 0:
            raise ProfileError("benchmarking a profile requires root")
        metrics = list(metrics)
        for metric in metrics:
            if metric not in PROBE_NAMES:
                raise ProfileError(f"unknown benchmark metric: {metric}")
        original_profile = self.engine.load_active(write=False).get(
            "profile", profile.PROFILE_NONE
        )
        observations = {
            "baseline": {},
            "profile": {},
            "baseline_after": {},
        }

        def measure(condition: str, index: int) -> None:
            readings = self._quiet(self.probes.measure, metrics)
            for metric_name, reading in readings.items():
                if reading.get("value") is None:
                    continue
                observations[condition].setdefault(metric_name, []).append(
                    {
                        "run": index + 1,
                        "value": float(reading["value"]),
                        "unit": reading.get("unit"),
                        "detail": reading.get("detail", {}),
                    }
                )

        def reset() -> None:
            self._quiet(
                self.engine.reset,
                no_services=True,
                no_scheduler=True,
            )

        def apply_target() -> None:
            self._quiet(
                self.engine.apply,
                profile_name,
                boot=False,
                no_packages=True,
                no_services=True,
                no_scheduler=True,
            )

        try:
            for index in range(runs):
                reset()
                measure("baseline", index)
                apply_target()
                measure("profile", index)
                reset()
                measure("baseline_after", index)
        finally:
            try:
                if original_profile not in (None, profile.PROFILE_NONE):
                    self._quiet(
                        self.engine.apply,
                        original_profile,
                        boot=False,
                        no_packages=True,
                        no_services=True,
                        no_scheduler=True,
                    )
                else:
                    reset()
            except (ProfileError, OSError, subprocess.SubprocessError) as exc:
                print(
                    f"Warning: could not restore original profile state: {exc}",
                    file=sys.stderr,
                )
        results = {}
        warnings = []
        metric_names = sorted(
            {name for condition in observations.values() for name in condition}
        )
        for metric_name in metric_names:
            baseline_rows = observations["baseline"].get(metric_name, [])
            profile_rows = observations["profile"].get(metric_name, [])
            after_rows = observations["baseline_after"].get(metric_name, [])
            meta = METRIC_META.get(metric_name, {})
            better = meta.get("better", "lower")
            comparison = compare_measurements(
                [row["value"] for row in baseline_rows],
                [row["value"] for row in profile_rows],
                [row["value"] for row in after_rows],
                better,
                min_effect_pct,
            )
            unit = (profile_rows or baseline_rows or after_rows or [{}])[0].get(
                "unit"
            ) or meta.get("unit")
            comparison["unit"] = unit
            comparison["description"] = meta.get("description", "")
            comparison["observations"] = {
                "baseline": baseline_rows,
                "profile": profile_rows,
                "baseline_after": after_rows,
            }
            if comparison["baseline_drift"]:
                warnings.append(
                    f"{metric_name}: baseline changed after disabling the profile"
                )
            results[metric_name] = comparison
        if not results:
            warnings.append("no benchmark metric produced a measurement")
        return {
            "schema_version": 1,
            "generated_at": _now(),
            "profile": profile_name,
            "runs": runs,
            "min_effect_percent": min_effect_pct,
            "metrics_requested": metrics,
            "tools": self.tools,
            "conditions": {
                "kernel_release": getattr(self.engine, "kernel_release", None),
                "root": str(root),
                "original_profile": original_profile,
                "runtime_only": True,
                "packages_changed": False,
                "services_changed": False,
                "scheduler_changed": False,
            },
            "results": results,
            "warnings": warnings,
        }


def format_report(report: dict) -> str:
    lines = [
        f"Benchmark profile: {report['profile']}",
        (
            f"Runs per condition: {report['runs']}; minimum practical effect: "
            f"{report['min_effect_percent']}%"
        ),
        f"Kernel: {report['conditions'].get('kernel_release')}",
        "Conditions: baseline -> profile -> baseline after; runtime settings only",
    ]
    if not report["results"]:
        lines.append("No measurements were produced.")
    for metric_name, result in sorted(report["results"].items()):
        baseline = result["baseline"]
        optimized = result["profile"]
        after = result["baseline_after"]
        unit = result.get("unit") or ""

        def mean_text(stats, unit=unit):
            if stats["mean"] is None:
                return "unavailable"
            return f"{stats['mean']:.3f} {unit}".strip()

        lines.append(
            f"{metric_name}: baseline {mean_text(baseline)}, "
            f"profile {mean_text(optimized)}, "
            f"baseline after {mean_text(after)}; "
            f"difference {result['percent_difference'] if result['percent_difference'] is not None else 'n/a'}% "
            f"-> {result['classification']}"
        )
        if result["ci95_difference"]:
            ci = result["ci95_difference"]
            lines.append(
                f"  95% CI of difference: {ci['low']:.4f} .. {ci['high']:.4f} {unit}"
            )
        if baseline["n"] > 1 and baseline["relative_stdev_percent"] is not None:
            lines.append(
                f"  baseline relative stdev: "
                f"{baseline['relative_stdev_percent']:.2f}% (n={baseline['n']})"
            )
        for note in result["notes"]:
            lines.append(f"  note: {note}")
    for warning in report["warnings"]:
        lines.append(f"Warning: {warning}")
    lines.append(
        "No performance claim is valid unless classification is improvement or "
        "regression with stable baselines."
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("profile", choices=profile.PROFILES)
    compare.add_argument("--runs", type=int, default=3)
    compare.add_argument(
        "--metrics",
        default="cpu,memory,wakeup,idle",
        help="Comma list of: cpu,memory,wakeup,io,idle,psi,all",
    )
    compare.add_argument("--min-effect-percent", type=float, default=1.0)
    compare.add_argument("--output", type=Path)
    compare.add_argument("--json", action="store_true")
    detect = commands.add_parser("detect")
    detect.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "detect":
            data = {
                "tools": detect_tools(),
                "metrics": METRIC_META,
                "probes": list(PROBE_NAMES),
            }
            if args.json:
                print(json.dumps(data, indent=2, sort_keys=True))
            else:
                for name, path in sorted(data["tools"].items()):
                    print(f"{name}: {path or 'not installed'}")
                print("Probes: " + ", ".join(data["probes"]))
            return 0
        metrics = parse_metrics(args.metrics)
        engine = profile.Engine()
        runner = BenchmarkRunner(engine)
        report = runner.run_compare(
            args.profile,
            runs=args.runs,
            metrics=metrics,
            min_effect_pct=args.min_effect_percent,
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print(format_report(report))
        return 0
    except (ProfileError, OSError, subprocess.SubprocessError) as exc:
        print(f"mulios-benchmark: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
