#!/usr/bin/env python3
"""Benchmark for the Thermostat Protocol simulation.

Runs every scenario x controller x seeds 42..46 against the real core
(``thermostat.core.simulate``) and writes ``bench/results.json`` with the
mean of each numeric metric per (controller, scenario).

Honesty rule (CONTRACT.md / SPEC.md section 10): if the core is absent
this script refuses -- exit 2, no results file written, no numbers
fabricated, estimated, or carried forward.

Exit codes: 0 ok, 2 refusal (core absent), 1 error.
Python stdlib only, 3.10+.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS_PATH = Path(__file__).resolve().parent / "results.json"
SEEDS = (42, 43, 44, 45, 46)

# Fallback names from CONTRACT.md, used only for the refusal message.
# The authoritative lists always come from the core when it is present.
_CONTRACT_CONTROLLERS = ("bang_bang", "hysteresis", "anticipator", "pid", "pid_windup")
_CONTRACT_SCENARIOS = (
    "mild",
    "cold_snap",
    "door_open",
    "noisy_sensor",
    "laggy_sensor",
    "setback_recovery",
)


def _load_core():
    """Import the real core, or return None if it is absent.

    Only a missing ``thermostat`` package/module counts as absent; a core
    that exists but fails to import for another reason is an error and
    must not be disguised as a refusal.
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        from thermostat import core
    except ModuleNotFoundError as exc:
        if exc.name is not None and (
            exc.name == "thermostat" or exc.name.startswith("thermostat.")
        ):
            return None
        raise
    return core


def _means(runs: list[dict]) -> dict:
    """Mean of every numeric metric across runs (bools excluded)."""
    keys: list[str] = []
    for run in runs:
        for key, value in run.items():
            if key == "seed" or isinstance(value, bool):
                continue
            if isinstance(value, (int, float)) and key not in keys:
                keys.append(key)
    means = {}
    for key in keys:
        values = [
            run[key]
            for run in runs
            if isinstance(run.get(key), (int, float))
            and not isinstance(run.get(key), bool)
        ]
        if values:
            means[key] = sum(values) / len(values)
    return means


def run_bench(core, results_path: Path = RESULTS_PATH) -> dict:
    """Run the full grid against ``core`` and write ``results_path``."""
    controllers = tuple(core.CONTROLLERS)
    scenarios = tuple(core.SCENARIOS)
    results = []
    for scenario in scenarios:
        for controller in controllers:
            runs = [
                core.simulate(controller, scenario, seed=seed) for seed in SEEDS
            ]
            results.append(
                {
                    "controller": controller,
                    "scenario": scenario,
                    "seeds": list(SEEDS),
                    "runs": len(runs),
                    "means": _means(runs),
                }
            )
    payload = {
        "simulation": True,
        "note": (
            "Simulation only. Means over seeds 42..46 per "
            "(controller, scenario), identical noise/disturbance trace "
            "per (scenario, seed) across controllers. See SPEC.md "
            "section 10 (measurement rules)."
        ),
        "seeds": list(SEEDS),
        "controllers": list(controllers),
        "scenarios": list(scenarios),
        "results": results,
    }
    results_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return payload


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        print(
            "usage: python3 bench/bench.py  (no arguments; "
            f"grid is fixed: {len(_CONTRACT_SCENARIOS)} scenarios x "
            f"{len(_CONTRACT_CONTROLLERS)} controllers x seeds 42..46)",
            file=sys.stderr,
        )
        return 2
    try:
        core = _load_core()
    except Exception as exc:  # core present but broken: an error, not a refusal
        print(f"error: thermostat core failed to import: {exc!r}", file=sys.stderr)
        return 1
    if core is None:
        print(
            "refusing to benchmark: thermostat core "
            "(thermostat/core.py, Slice A) is absent. "
            "No results written; numbers are never fabricated.",
            file=sys.stderr,
        )
        return 2
    try:
        payload = run_bench(core)
    except Exception as exc:
        print(f"error: benchmark failed: {exc!r}", file=sys.stderr)
        return 1
    print(
        f"wrote {RESULTS_PATH} "
        f"({len(payload['results'])} controller/scenario pairs, "
        f"seeds {SEEDS[0]}..{SEEDS[-1]}, simulation only)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
