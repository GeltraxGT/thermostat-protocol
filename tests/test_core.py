"""Tests for the Thermostat Protocol core (Slice A, issue #1).

Covers every property the contract lists: determinism, identical
noise/disturbance trace across controllers, bang-bang switching more
than hysteresis in mild, hysteresis staying in/near its band in mild,
anticipator overshoot <= hysteresis overshoot in the mild/cold_snap
aggregate, pid_windup overshoot >= pid in setback_recovery, energy in
[0, ticks], comfort in [0, 1], and the ValueError paths.
"""

import math
import unittest

from thermostat import CONTROLLERS, SCENARIOS, simulate

EXPECTED_KEYS = {
    "controller",
    "scenario",
    "seed",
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
}


class ContractSurfaceTest(unittest.TestCase):
    def test_controllers_and_scenarios(self):
        self.assertEqual(
            CONTROLLERS,
            ("bang_bang", "hysteresis", "anticipator", "pid", "pid_windup"),
        )
        self.assertEqual(
            SCENARIOS,
            (
                "mild",
                "cold_snap",
                "door_open",
                "noisy_sensor",
                "laggy_sensor",
                "setback_recovery",
            ),
        )

    def test_metrics_dict_shape(self):
        result = simulate("pid", "mild")
        self.assertEqual(set(result), EXPECTED_KEYS)
        self.assertEqual(result["controller"], "pid")
        self.assertEqual(result["scenario"], "mild")
        self.assertEqual(result["seed"], 42)
        self.assertNotIn("trace", result)

    def test_trace_shape(self):
        result = simulate("hysteresis", "cold_snap", ticks=100, trace=True)
        trace = result["trace"]
        for key in ("temp", "sensed", "u", "ambient", "setpoint", "noise"):
            self.assertEqual(len(trace[key]), 100, key)
        self.assertEqual(result["final_temp"], trace["temp"][-1])
        # Cold snap starts at tick 180, so a 100-tick run is all mild.
        self.assertTrue(all(a == 16.0 for a in trace["ambient"]))

    def test_scenario_schedules(self):
        cold = simulate("bang_bang", "cold_snap", trace=True)["trace"]
        self.assertEqual(cold["ambient"][179], 16.0)
        self.assertEqual(cold["ambient"][180], 6.0)
        self.assertEqual(cold["ambient"][539], 6.0)
        self.assertEqual(cold["ambient"][540], 16.0)

        door = simulate("bang_bang", "door_open", trace=True)["trace"]
        self.assertEqual(door["ambient"][299], 16.0)
        self.assertEqual(door["ambient"][300], 2.0)
        self.assertEqual(door["ambient"][330], 2.0)
        self.assertEqual(door["ambient"][331], 16.0)

        setback = simulate("bang_bang", "setback_recovery", trace=True)["trace"]
        self.assertTrue(all(a == 10.0 for a in setback["ambient"]))
        self.assertEqual(setback["setpoint"][179], 17.0)
        self.assertEqual(setback["setpoint"][180], 21.0)


class DeterminismTest(unittest.TestCase):
    def test_deterministic_per_seed(self):
        for controller in CONTROLLERS:
            for scenario in SCENARIOS:
                first = simulate(controller, scenario, seed=42, trace=True)
                second = simulate(controller, scenario, seed=42, trace=True)
                self.assertEqual(first, second, (controller, scenario))

    def test_different_seed_differs(self):
        a = simulate("bang_bang", "noisy_sensor", seed=42, trace=True)
        b = simulate("bang_bang", "noisy_sensor", seed=43, trace=True)
        self.assertNotEqual(a["trace"]["noise"], b["trace"]["noise"])

    def test_identical_trace_across_controllers(self):
        # Every controller faces the identical noise/disturbance trace
        # for a given (scenario, seed): ambient, setpoint schedule and
        # noise samples must match exactly, even though the resulting
        # temperatures and outputs differ.
        for scenario in SCENARIOS:
            traces = [
                simulate(c, scenario, seed=42, trace=True)["trace"]
                for c in CONTROLLERS
            ]
            for key in ("ambient", "setpoint", "noise"):
                for other in traces[1:]:
                    self.assertEqual(traces[0][key], other[key], (scenario, key))


class ControllerPropertyTest(unittest.TestCase):
    def test_bang_bang_switches_more_than_hysteresis_in_mild(self):
        for seed in range(42, 47):
            bang = simulate("bang_bang", "mild", seed=seed)
            hyst = simulate("hysteresis", "mild", seed=seed)
            self.assertGreater(bang["switches"], hyst["switches"], seed)
            self.assertGreater(bang["wear"], hyst["wear"], seed)

    def test_hysteresis_stays_in_or_near_band_in_mild(self):
        # Deadband is +/-0.5 around 21.0.  Sensor lag (1 tick, during
        # which the room falls ~0.08 deg with the heater off) plus
        # sensor noise (sd 0.05) legitimately push the true temperature
        # a little past the band edges; "near" allows 0.25 deg of slack
        # beyond the band, i.e. within 0.75 of setpoint at all times.
        for seed in range(42, 47):
            result = simulate("hysteresis", "mild", seed=seed, trace=True)
            self.assertLessEqual(result["max_deviation"], 0.75, seed)
            for temp in result["trace"]["temp"]:
                self.assertGreaterEqual(temp, 21.0 - 0.75, seed)
                self.assertLessEqual(temp, 21.0 + 0.75, seed)

    def test_anticipator_overshoot_not_worse_than_hysteresis_aggregate(self):
        # Aggregate (summed overshoot over seeds 42..46) across the
        # mild and cold_snap scenarios, per the contract.
        for scenario in ("mild", "cold_snap"):
            hyst = sum(
                simulate("hysteresis", scenario, seed=s)["overshoot"]
                for s in range(42, 47)
            )
            antic = sum(
                simulate("anticipator", scenario, seed=s)["overshoot"]
                for s in range(42, 47)
            )
            self.assertLessEqual(antic, hyst, scenario)
        combined_hyst = sum(
            simulate("hysteresis", sc, seed=s)["overshoot"]
            for sc in ("mild", "cold_snap")
            for s in range(42, 47)
        )
        combined_antic = sum(
            simulate("anticipator", sc, seed=s)["overshoot"]
            for sc in ("mild", "cold_snap")
            for s in range(42, 47)
        )
        self.assertLessEqual(combined_antic, combined_hyst)

    def test_pid_windup_overshoot_at_least_pid_in_setback_recovery(self):
        # Honest note: at ambient 10 the plant's maximum equilibrium is
        # 10 + 60 * 0.12 = 17.2 deg, so the 21.0 recovery setpoint is
        # unreachable and both overshoots are 0 -- the property holds
        # as an equality.  (Windup overshoot does show up where the
        # setpoint is reachable again after saturation; see the
        # cold_snap check below.)
        for seed in range(42, 47):
            pid = simulate("pid", "setback_recovery", seed=seed)
            windup = simulate("pid_windup", "setback_recovery", seed=seed)
            self.assertGreaterEqual(windup["overshoot"], pid["overshoot"], seed)

    def test_pid_windup_overshoots_after_cold_snap_saturation(self):
        # Where recovery is physically possible, disabling anti-windup
        # really does cost overshoot: the integral accumulated during
        # the saturated cold snap keeps the heater pinned after ambient
        # recovers.
        pid = simulate("pid", "cold_snap", seed=42)
        windup = simulate("pid_windup", "cold_snap", seed=42)
        self.assertGreater(windup["overshoot"], pid["overshoot"])

    def test_pid_is_stable_and_bounded(self):
        for scenario in SCENARIOS:
            for seed in range(42, 47):
                result = simulate("pid", scenario, seed=seed, trace=True)
                self.assertTrue(math.isfinite(result["final_temp"]))
                self.assertTrue(
                    all(math.isfinite(t) for t in result["trace"]["temp"])
                )
                self.assertTrue(
                    all(0.0 <= u <= 1.0 for u in result["trace"]["u"])
                )
        # In mild weather the PID holds the room close to setpoint.
        mild = simulate("pid", "mild", seed=42)
        self.assertLess(mild["rmse"], 0.5)
        self.assertGreater(mild["comfort_pct"], 0.9)


class MetricRangeTest(unittest.TestCase):
    def test_energy_and_comfort_ranges_everywhere(self):
        ticks = 720
        for controller in CONTROLLERS:
            for scenario in SCENARIOS:
                for seed in (42, 43):
                    result = simulate(controller, scenario, seed=seed, ticks=ticks)
                    self.assertGreaterEqual(result["energy"], 0.0)
                    self.assertLessEqual(result["energy"], ticks)
                    self.assertGreaterEqual(result["comfort_pct"], 0.0)
                    self.assertLessEqual(result["comfort_pct"], 1.0)
                    self.assertGreaterEqual(result["overshoot"], 0.0)
                    self.assertGreaterEqual(result["undershoot"], 0.0)
                    self.assertGreaterEqual(result["rmse"], 0.0)
                    self.assertGreaterEqual(result["mean_abs_error"], 0.0)
                    self.assertEqual(
                        result["wear"],
                        result["switches"] + 4 * result["short_cycles"],
                    )

    def test_binary_controllers_output_only_0_or_1(self):
        for controller in ("bang_bang", "hysteresis", "anticipator"):
            trace = simulate(controller, "mild", trace=True)["trace"]
            self.assertTrue(all(u in (0.0, 1.0) for u in trace["u"]), controller)


class InvalidInputTest(unittest.TestCase):
    def test_unknown_controller_raises(self):
        with self.assertRaises(ValueError):
            simulate("thermostat_9000", "mild")

    def test_unknown_scenario_raises(self):
        with self.assertRaises(ValueError):
            simulate("pid", "heatwave")

    def test_non_positive_ticks_raises(self):
        with self.assertRaises(ValueError):
            simulate("pid", "mild", ticks=0)
        with self.assertRaises(ValueError):
            simulate("pid", "mild", ticks=-10)


if __name__ == "__main__":
    unittest.main()
