# Thermostat Protocol — binding contract

Control loops for autoscaling, borrowed from the humble thermostat.
"Temperature" is the controlled variable (read: utilisation / queue pressure /
latency headroom); the "heater" is capacity you add; the setpoint is your SLO
target; ambient weather is load you do not control. Bang-bang, hysteresis,
heat-anticipator and PID controllers fight sensor lag, noise, overshoot and
short-cycling damage. Simulation only, labelled as such everywhere.

## Model (Slice A implements exactly this)

Discrete ticks (1 tick = 1 minute of room time, or 1 autoscaler period).
Plant: true temperature `T` evolves as
`T += (ambient(t) - T)/tau + heater_power * u` where `u in [0,1]` is heater
output (bang-bang/hysteresis/anticipator: u is 0 or 1; PID: continuous,
clamped). Defaults: `tau=60`, `heater_power=0.12` deg/tick at full output,
setpoint `21.0`, initial `T = setpoint`.
Sensor: controller sees `T_sensed = T delayed by sensor_lag ticks + noise`,
noise Gaussian `noise_sd`, pre-generated per (scenario, seed) so every
controller faces the identical noise/disturbance trace. Deterministic per seed.

Controllers (`CONTROLLERS = ("bang_bang", "hysteresis", "anticipator", "pid", "pid_windup")`):
- `bang_bang`: u=1 iff sensed < setpoint. No deadband. (The naive autoscaler.)
- `hysteresis`: on below `setpoint - deadband`, off above `setpoint + deadband`,
  `deadband=0.5`, holds state inside the band.
- `anticipator`: hysteresis plus a heat anticipator — while the heater is on,
  the sensor reading is biased upward by `anticipator_bias=0.4` deg (the classic
  bimetal trick: fool the sensor so it cuts off early and coasts to setpoint).
- `pid`: `u = clamp(Kp*e + Ki*integral + Kd*de/dt, 0, 1)`, e = setpoint -
  sensed, gains tuned once and documented (suggest Kp=0.8, Ki=0.02, Kd=2.0;
  tune if unstable, record final gains in code + README), conditional-integration
  anti-windup (do not integrate while saturated in the direction of saturation).
- `pid_windup`: same PID with anti-windup disabled (ablation: integral windup
  overshoot after saturation).

Scenarios (`SCENARIOS = ("mild", "cold_snap", "door_open", "noisy_sensor", "laggy_sensor", "setback_recovery")`),
horizon 720 ticks unless stated:
- `mild`: ambient 16 constant, lag 1, noise_sd 0.05.
- `cold_snap`: ambient 16, drops to 6 at tick 180, recovers to 16 at 540.
- `door_open`: ambient 16, disturbance pulse ambient 2 for ticks 300..330.
- `noisy_sensor`: ambient 16, noise_sd 0.4.
- `laggy_sensor`: ambient 16, sensor_lag 12.
- `setback_recovery`: ambient 10, setpoint 17 until tick 180 then 21
  (morning warm-up; saturation + windup country).

Metrics dict from `simulate(controller, scenario, seed=42, ticks=720) -> dict`:
controller, scenario, seed, rmse, mean_abs_error, comfort_pct (share of ticks
within +/-0.5 of setpoint), overshoot (max T - setpoint, >=0), undershoot
(setpoint - min T, >=0), max_deviation, energy (sum of u over ticks, full-power
ticks), switches (u crossing 0.5 transitions), short_cycles (on-periods
shorter than 5 ticks), wear (switches + 4*short_cycles, arbitrary damage units),
final_temp. Optional `trace=True` adds per-tick lists (temp, sensed, u, ambient,
setpoint) for the demo/plots; default off so bench JSON stays small.
Invalid controller/scenario raises ValueError.

Files: `thermostat/__init__.py`, `thermostat/core.py`, `tests/test_core.py`
(unittest, stdlib only, Python 3.10+). Tests must cover: determinism,
identical trace across controllers, bang-bang switches more than hysteresis in
mild, hysteresis stays in/near band in mild, anticipator overshoot <= hysteresis
overshoot in at least the mild/cold_snap aggregate, pid_windup overshoot >= pid
in setback_recovery, energy within [0, ticks], comfort in [0,1], ValueError paths.

## Slice B — SPEC + bench + CLI

`SPEC.md` RFC-style (explicitly not IETF): plant/sensor model, the five
controllers, mapping to autoscaling (setpoint=SLO, heater=replicas, ambient=load,
sensor lag=metrics delay, short-cycling=instance churn damage), tuning guidance,
abuse/failure modes (sensor spoofing/stuck sensor, setpoint gaming, integral
windup as self-DoS, anticipator miscalibration), measurement rules, honest limits.
`bench/bench.py` runs all scenarios x controllers x seeds 42..46 against the real
core, writes `bench/results.json` (means per controller/scenario); if core is
absent it must refuse (exit 2), never fabricate. `bin/thermostat` CLI:
`demo|bench|sim [--scenario X] [--controller Y] [--seed N]`, exit 0 ok /
2 usage-or-refusal / 1 error. `sim` prints metrics JSON. Tests
`tests/test_bench_cli.py` must pass without core present (skip/refusal paths)
and with it.

## Slice C — demo

`web/index.html` + `web/thermostat.js` (+ inline CSS ok), root `index.html`
redirect to `web/`. Self-contained, zero external resources. Thermostat dial
(setpoint adjustable), live temperature curve vs setpoint with heater on/off
shading, controller toggle (all five), scenario buttons, counters in words
(comfort, energy, switches, short cycles), honest "in-browser simulation"
label, loading state, keyboard + reduced-motion support. The JS mirrors the
core rules in miniature; bench numbers are authoritative.
Tests `tests/test_demo.py`: files exist, no external URLs, label present.

## Integration (coordinator)

Merge PRs only after green CI (3.10 + 3.12). Run real benchmark, commit
results.json, screenshots/GIF via headless Chromium + ffmpeg, full README with
honest losses, exec-bit fix if API push drops it, fresh-clone verification,
Pages 200. No backdating, no credentials, Geltrax69 untouched.
