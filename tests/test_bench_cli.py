"""Slice B tests: SPEC + bench + CLI.

These must pass with the simulation core (Slice A) absent -- refusal
paths, exit 2, nothing fabricated -- and with it present. Core-dependent
runs happen in a temporary copy of the tree so the tests never write
bench/results.json into the repository and never depend on whether a
committed results.json exists.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "bin" / "thermostat"
BENCH = ROOT / "bench" / "bench.py"
SPEC = ROOT / "SPEC.md"

CONTROLLERS = ("bang_bang", "hysteresis", "anticipator", "pid", "pid_windup")
SCENARIOS = (
    "mild",
    "cold_snap",
    "door_open",
    "noisy_sensor",
    "laggy_sensor",
    "setback_recovery",
)


def core_present() -> bool:
    return (ROOT / "thermostat" / "core.py").is_file()


def run(args, cwd=None):
    return subprocess.run(
        [sys.executable, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
    )


def make_tree(tmp: Path, with_core: bool) -> Path:
    """Copy bench/ + bin/ (and thermostat/ if requested) into tmp."""
    (tmp / "bench").mkdir(parents=True)
    (tmp / "bin").mkdir(parents=True)
    shutil.copy(BENCH, tmp / "bench" / "bench.py")
    shutil.copy(CLI, tmp / "bin" / "thermostat")
    if with_core:
        shutil.copytree(
            ROOT / "thermostat",
            tmp / "thermostat",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    return tmp


class SpecTest(unittest.TestCase):
    def test_spec_exists_and_is_honest(self):
        text = SPEC.read_text()
        # RFC-style, explicitly not IETF.
        self.assertIn("NOT an IETF", text)
        self.assertIn("Simulation", text)
        # Plant / sensor model.
        for phrase in ("tau", "heater_power", "sensor_lag", "noise_sd"):
            self.assertIn(phrase, text)
        # All five controllers and six scenarios.
        for name in CONTROLLERS + SCENARIOS:
            self.assertIn(name, text)
        # Autoscaling mapping.
        for phrase in ("setpoint", "SLO", "replicas", "metrics delay", "churn"):
            self.assertIn(phrase.lower(), text.lower())
        # Abuse / failure modes named in the contract.
        for phrase in (
            "stuck sensor",
            "spoofing",
            "setpoint gaming",
            "windup",
            "self-DoS",
            "anticipator miscalibration",
        ):
            self.assertIn(phrase.lower(), text.lower())
        # Tuning, measurement rules, honest limits.
        for phrase in ("Tuning", "Measurement rules", "Honest limits"):
            self.assertIn(phrase, text)


class CliUsageTest(unittest.TestCase):
    """Usage errors are exit 2 whether or not the core exists."""

    def test_no_subcommand_is_usage_error(self):
        proc = run([str(CLI)])
        self.assertEqual(proc.returncode, 2)

    def test_unknown_subcommand_is_usage_error(self):
        proc = run([str(CLI), "frobnicate"])
        self.assertEqual(proc.returncode, 2)

    def test_invalid_controller_is_usage_error(self):
        proc = run([str(CLI), "sim", "--controller", "nope"])
        self.assertEqual(proc.returncode, 2)

    def test_invalid_scenario_is_usage_error(self):
        proc = run([str(CLI), "sim", "--scenario", "nope"])
        self.assertEqual(proc.returncode, 2)

    def test_non_integer_seed_is_usage_error(self):
        proc = run([str(CLI), "sim", "--seed", "warm"])
        self.assertEqual(proc.returncode, 2)

    def test_help_exits_zero(self):
        proc = run([str(CLI), "--help"])
        self.assertEqual(proc.returncode, 0)
        for word in ("demo", "bench", "sim"):
            self.assertIn(word, proc.stdout)

    def test_cli_is_executable(self):
        self.assertTrue(os.access(CLI, os.X_OK), "bin/thermostat must be chmod +x")


class RefusalWithoutCoreTest(unittest.TestCase):
    """In a tree with no core, bench and CLI refuse: exit 2, no numbers."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tree = make_tree(Path(self._tmp.name), with_core=False)

    def tearDown(self):
        self._tmp.cleanup()

    def test_bench_refuses_and_writes_nothing(self):
        proc = run([str(self.tree / "bench" / "bench.py")])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("refusing", proc.stderr.lower())
        self.assertFalse(
            (self.tree / "bench" / "results.json").exists(),
            "bench must never fabricate results.json without the core",
        )

    def test_bench_rejects_arguments(self):
        proc = run([str(self.tree / "bench" / "bench.py"), "--fast"])
        self.assertEqual(proc.returncode, 2)

    def test_sim_refuses_without_metrics(self):
        proc = run([str(self.tree / "bin" / "thermostat"), "sim"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("refusing", proc.stderr.lower())
        self.assertNotIn("comfort_pct", proc.stdout)

    def test_demo_refuses(self):
        proc = run([str(self.tree / "bin" / "thermostat"), "demo"])
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_cli_bench_refuses(self):
        proc = run([str(self.tree / "bin" / "thermostat"), "bench"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertFalse((self.tree / "bench" / "results.json").exists())


@unittest.skipUnless(core_present(), "core (Slice A) not present")
class WithCoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tree = make_tree(Path(self._tmp.name), with_core=True)
        self.cli = str(self.tree / "bin" / "thermostat")

    def tearDown(self):
        self._tmp.cleanup()

    def test_sim_prints_metrics_json(self):
        proc = run(
            [
                self.cli,
                "sim",
                "--scenario",
                "cold_snap",
                "--controller",
                "pid",
                "--seed",
                "43",
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        metrics = json.loads(proc.stdout)
        self.assertEqual(metrics["controller"], "pid")
        self.assertEqual(metrics["scenario"], "cold_snap")
        self.assertEqual(metrics["seed"], 43)
        for key in (
            "rmse",
            "mean_abs_error",
            "comfort_pct",
            "overshoot",
            "undershoot",
            "max_deviation",
            "energy",
            "switches",
            "short_cycles",
            "wear",
            "final_temp",
        ):
            self.assertIn(key, metrics)
        self.assertGreaterEqual(metrics["comfort_pct"], 0.0)
        self.assertLessEqual(metrics["comfort_pct"], 1.0)
        self.assertGreaterEqual(metrics["energy"], 0.0)
        self.assertLessEqual(metrics["energy"], 720)

    def test_sim_defaults(self):
        proc = run([self.cli, "sim"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        metrics = json.loads(proc.stdout)
        self.assertEqual(metrics["scenario"], "mild")
        self.assertEqual(metrics["seed"], 42)
        self.assertIn(metrics["controller"], CONTROLLERS)

    def test_demo_lists_all_controllers(self):
        proc = run([self.cli, "demo", "--scenario", "mild", "--seed", "42"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in CONTROLLERS:
            self.assertIn(name, proc.stdout)
        self.assertIn("simulation", proc.stdout.lower())

    def test_bench_writes_means_for_full_grid(self):
        proc = run([str(self.tree / "bench" / "bench.py")])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads((self.tree / "bench" / "results.json").read_text())
        self.assertEqual(payload["seeds"], [42, 43, 44, 45, 46])
        results = payload["results"]
        self.assertEqual(len(results), len(CONTROLLERS) * len(SCENARIOS))
        seen = {(r["controller"], r["scenario"]) for r in results}
        self.assertEqual(
            seen, {(c, s) for c in CONTROLLERS for s in SCENARIOS}
        )
        for entry in results:
            self.assertEqual(entry["seeds"], [42, 43, 44, 45, 46])
            self.assertEqual(entry["runs"], 5)
            means = entry["means"]
            for key in ("comfort_pct", "energy", "switches", "wear", "rmse"):
                self.assertIn(key, means)
                self.assertIsInstance(means[key], (int, float))
            self.assertGreaterEqual(means["comfort_pct"], 0.0)
            self.assertLessEqual(means["comfort_pct"], 1.0)
            self.assertGreaterEqual(means["energy"], 0.0)
            self.assertLessEqual(means["energy"], 720)

    def test_cli_bench_delegates(self):
        proc = run([self.cli, "bench"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.tree / "bench" / "results.json").is_file())


if __name__ == "__main__":
    unittest.main()
