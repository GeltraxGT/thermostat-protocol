"""Core simulation for the Thermostat Protocol.

Simulation only.  This module implements the binding model in
``CONTRACT.md`` exactly, using only the Python standard library.

Model summary
-------------
Discrete ticks (1 tick = 1 minute of room time, or 1 autoscaler period).
The true temperature ``T`` evolves as::

    T += (ambient(t) - T) / tau + heater_power * u

with ``u`` in ``[0, 1]`` (0/1 for bang-bang, hysteresis and anticipator;
continuous and clamped for PID).  Defaults: ``tau = 60``,
``heater_power = 0.12`` deg/tick at full output, setpoint ``21.0`` and
initial ``T`` equal to the scenario's initial setpoint (21.0 everywhere
except ``setback_recovery``, which starts at its 17.0 setback setpoint).

The controller never sees ``T`` directly.  It sees
``T_sensed = T delayed by sensor_lag ticks + noise`` where the noise is
Gaussian with standard deviation ``noise_sd``.  The noise trace is
pre-generated per ``(scenario, seed)`` -- independently of the
controller -- so every controller faces the identical noise/disturbance
trace for a given scenario and seed.  Runs are deterministic per seed.

PID gains (tuned once, documented here as the contract requires):
``Kp = 0.8``, ``Ki = 0.02``, ``Kd = 2.0`` -- the contract's suggested
gains proved stable in every scenario, so they are kept unchanged.
``pid`` uses conditional-integration anti-windup (the integral is not
accumulated while the output is saturated in the direction of the
error); ``pid_windup`` is the same controller with anti-windup disabled,
as an ablation.

Metric conventions
------------------
Metrics are computed over the post-update temperature of each tick,
compared against that tick's setpoint (relevant for
``setback_recovery``, whose setpoint steps at tick 180).
``comfort_pct`` is a share in ``[0, 1]`` (fraction of ticks within
+/-0.5 deg of setpoint), per the contract's test requirement.
``switches`` counts transitions of ``u`` across the 0.5 threshold
between consecutive ticks.  ``short_cycles`` counts *completed*
on-periods (``u >= 0.5`` runs that end with an off tick) shorter than
5 ticks; a run still in progress at the horizon is not counted, since
its true length is unknown.  ``wear = switches + 4 * short_cycles``.

Honest limit worth knowing: at ambient 10 (``setback_recovery``) the
heater's maximum equilibrium temperature is
``10 + tau * heater_power = 17.2`` deg, so the 21.0 recovery setpoint
is physically unreachable in that scenario; both PID variants saturate
and overshoot is 0 for both.  The contract's
``pid_windup overshoot >= pid overshoot`` property therefore holds as
an equality there -- it is not evidence that windup is harmless in
general, only that this plant cannot overshoot a setpoint it cannot
reach.
"""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass
from typing import Callable

__all__ = ["CONTROLLERS", "SCENARIOS", "simulate"]

CONTROLLERS = ("bang_bang", "hysteresis", "anticipator", "pid", "pid_windup")
SCENARIOS = (
    "mild",
    "cold_snap",
    "door_open",
    "noisy_sensor",
    "laggy_sensor",
    "setback_recovery",
)

# Plant defaults (contract).
TAU = 60.0
HEATER_POWER = 0.12  # deg/tick at full output
SETPOINT = 21.0

# Controller parameters (contract).
DEADBAND = 0.5
ANTICIPATOR_BIAS = 0.4

# PID gains: the contract's suggested values, verified stable in all six
# scenarios (see tests); kept unchanged and documented here.
PID_KP = 0.8
PID_KI = 0.02
PID_KD = 2.0


@dataclass(frozen=True)
class _Scenario:
    ambient: Callable[[int], float]
    setpoint: Callable[[int], float]
    sensor_lag: int = 1
    noise_sd: float = 0.05


def _const(value: float) -> Callable[[int], float]:
    return lambda _tick: value


_SCENARIO_DEFS: dict[str, _Scenario] = {
    "mild": _Scenario(ambient=_const(16.0), setpoint=_const(SETPOINT)),
    "cold_snap": _Scenario(
        ambient=lambda t: 6.0 if 180 <= t < 540 else 16.0,
        setpoint=_const(SETPOINT),
    ),
    "door_open": _Scenario(
        ambient=lambda t: 2.0 if 300 <= t <= 330 else 16.0,
        setpoint=_const(SETPOINT),
    ),
    "noisy_sensor": _Scenario(
        ambient=_const(16.0), setpoint=_const(SETPOINT), noise_sd=0.4
    ),
    "laggy_sensor": _Scenario(
        ambient=_const(16.0), setpoint=_const(SETPOINT), sensor_lag=12
    ),
    "setback_recovery": _Scenario(
        ambient=_const(10.0),
        setpoint=lambda t: 17.0 if t < 180 else SETPOINT,
    ),
}


def _noise_trace(scenario: str, seed: int, ticks: int, noise_sd: float) -> list[float]:
    """Pre-generate the Gaussian noise trace for (scenario, seed).

    Seeded via SHA-256 of ``"<scenario>:<seed>"`` so the trace is stable
    across runs, platforms and Python versions' string hashing, and --
    crucially -- independent of which controller is being simulated.
    """
    digest = hashlib.sha256(f"{scenario}:{seed}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))
    return [rng.gauss(0.0, noise_sd) for _ in range(ticks)]


class _BangBang:
    """u = 1 iff sensed < setpoint.  No deadband."""

    def step(self, sensed: float, setpoint: float) -> float:
        return 1.0 if sensed < setpoint else 0.0


class _Hysteresis:
    """On below setpoint - deadband, off above setpoint + deadband.

    Holds its state inside the band.  Starts off.  With
    ``anticipator_bias > 0`` this becomes the heat-anticipator variant:
    while the heater is on, the sensor reading is biased upward by that
    many degrees, so the controller cuts off early and coasts.
    """

    def __init__(self, anticipator_bias: float = 0.0) -> None:
        self._on = False
        self._bias = anticipator_bias

    def step(self, sensed: float, setpoint: float) -> float:
        effective = sensed + (self._bias if self._on else 0.0)
        if effective < setpoint - DEADBAND:
            self._on = True
        elif effective > setpoint + DEADBAND:
            self._on = False
        return 1.0 if self._on else 0.0


class _Pid:
    """u = clamp(Kp*e + Ki*integral + Kd*de/dt, 0, 1), dt = 1 tick.

    With ``anti_windup`` enabled, conditional integration is used: the
    integral is not accumulated on ticks where the (tentative) output
    is saturated in the direction of the error.  With it disabled, the
    integral always accumulates (the windup ablation).
    """

    def __init__(self, anti_windup: bool) -> None:
        self._anti_windup = anti_windup
        self._integral = 0.0
        self._prev_error: float | None = None

    def step(self, sensed: float, setpoint: float) -> float:
        error = setpoint - sensed
        derivative = 0.0 if self._prev_error is None else error - self._prev_error
        self._prev_error = error

        tentative_integral = self._integral + error
        u_unsat = (
            PID_KP * error + PID_KI * tentative_integral + PID_KD * derivative
        )
        saturated_with_error = (u_unsat > 1.0 and error > 0.0) or (
            u_unsat < 0.0 and error < 0.0
        )
        if self._anti_windup and saturated_with_error:
            # Do not integrate; recompute with the held integral.
            u_unsat = (
                PID_KP * error + PID_KI * self._integral + PID_KD * derivative
            )
        else:
            self._integral = tentative_integral
        return min(1.0, max(0.0, u_unsat))


def _make_controller(name: str):
    if name == "bang_bang":
        return _BangBang()
    if name == "hysteresis":
        return _Hysteresis()
    if name == "anticipator":
        return _Hysteresis(anticipator_bias=ANTICIPATOR_BIAS)
    if name == "pid":
        return _Pid(anti_windup=True)
    if name == "pid_windup":
        return _Pid(anti_windup=False)
    raise ValueError(f"unknown controller: {name!r}")  # pragma: no cover


def simulate(
    controller: str,
    scenario: str,
    seed: int = 42,
    ticks: int = 720,
    trace: bool = False,
) -> dict:
    """Simulate one controller in one scenario; return the metrics dict.

    Raises ``ValueError`` for an unknown controller or scenario, or for
    a non-positive ``ticks``.  With ``trace=True`` the result also
    carries per-tick lists under ``"trace"``: ``temp`` (post-update true
    temperature), ``sensed``, ``u``, ``ambient``, ``setpoint`` and
    ``noise`` (the pre-generated noise sample applied that tick, so
    callers can verify every controller faced the identical trace).
    """
    if controller not in CONTROLLERS:
        raise ValueError(
            f"unknown controller: {controller!r} (expected one of {CONTROLLERS})"
        )
    if scenario not in SCENARIOS:
        raise ValueError(
            f"unknown scenario: {scenario!r} (expected one of {SCENARIOS})"
        )
    if not isinstance(ticks, int) or ticks <= 0:
        raise ValueError(f"ticks must be a positive integer, got {ticks!r}")

    spec = _SCENARIO_DEFS[scenario]
    noise = _noise_trace(scenario, seed, ticks, spec.noise_sd)
    ctrl = _make_controller(controller)

    temp = spec.setpoint(0)  # initial T = (initial) setpoint
    # History of true temperatures for the sensor delay; the sensor
    # reads history[tick - lag], with pre-start ticks reading initial T.
    history: list[float] = []

    temps: list[float] = []
    setpoints: list[float] = []
    outputs: list[float] = []
    trace_data: dict[str, list[float]] = {
        "temp": [],
        "sensed": [],
        "u": [],
        "ambient": [],
        "setpoint": [],
        "noise": [],
    }

    for tick in range(ticks):
        ambient = spec.ambient(tick)
        setpoint = spec.setpoint(tick)
        delayed_index = tick - spec.sensor_lag
        delayed_temp = history[delayed_index] if delayed_index >= 0 else temp
        sensed = delayed_temp + noise[tick]

        u = ctrl.step(sensed, setpoint)

        history.append(temp)
        temp = temp + (ambient - temp) / TAU + HEATER_POWER * u

        temps.append(temp)
        setpoints.append(setpoint)
        outputs.append(u)
        if trace:
            trace_data["temp"].append(temp)
            trace_data["sensed"].append(sensed)
            trace_data["u"].append(u)
            trace_data["ambient"].append(ambient)
            trace_data["setpoint"].append(setpoint)
            trace_data["noise"].append(noise[tick])

    errors = [sp - t for sp, t in zip(setpoints, temps)]
    rmse = math.sqrt(sum(e * e for e in errors) / ticks)
    mean_abs_error = sum(abs(e) for e in errors) / ticks
    comfort_pct = sum(1 for e in errors if abs(e) <= 0.5) / ticks
    overshoot = max(0.0, max(t - sp for t, sp in zip(temps, setpoints)))
    undershoot = max(0.0, max(sp - t for t, sp in zip(temps, setpoints)))
    max_deviation = max(abs(e) for e in errors)
    energy = sum(outputs)

    on = [u >= 0.5 for u in outputs]
    switches = sum(1 for prev, cur in zip(on, on[1:]) if cur != prev)
    short_cycles = 0
    run_length = 0
    for is_on in on:
        if is_on:
            run_length += 1
        else:
            if 0 < run_length < 5:
                short_cycles += 1
            run_length = 0
    # A trailing on-run is still in progress at the horizon; not counted.

    result: dict = {
        "controller": controller,
        "scenario": scenario,
        "seed": seed,
        "rmse": rmse,
        "mean_abs_error": mean_abs_error,
        "comfort_pct": comfort_pct,
        "overshoot": overshoot,
        "undershoot": undershoot,
        "max_deviation": max_deviation,
        "energy": energy,
        "switches": switches,
        "short_cycles": short_cycles,
        "wear": switches + 4 * short_cycles,
        "final_temp": temps[-1],
    }
    if trace:
        result["trace"] = trace_data
    return result
