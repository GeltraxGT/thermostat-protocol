# Thermostat Protocol

Control loops for autoscaling, borrowed from the humble thermostat.
"Temperature" is the controlled variable (read: utilisation / queue pressure /
latency headroom), the "heater" is capacity you add, the setpoint is your SLO
target, and ambient weather is load you do not control. Five controllers —
bang-bang, hysteresis, heat anticipator, PID, and PID with its anti-windup
removed — fight sensor lag, noise, overshoot and short-cycling damage
(instance churn).

**Live demo:** https://geltraxgt.github.io/thermostat-protocol/
**Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not an IETF standard)
**Contract:** [CONTRACT.md](CONTRACT.md)

![Demo](docs/screenshots/demo.png)
![Laggy sensor, PID](docs/screenshots/thermostat.gif)

Simulation only, labelled as such everywhere. No real room, heater, or
autoscaler was measured.

## The controllers

- **bang_bang** — on below setpoint, off above. No deadband. The naive autoscaler.
- **hysteresis** — on below setpoint − 0.5°, off above setpoint + 0.5°, holds
  state inside the band.
- **anticipator** — hysteresis plus the classic bimetal trick: while the heater
  is on, the sensor is biased +0.4° so it cuts off early and coasts.
- **pid** — Kp=0.8, Ki=0.02, Kd=2.0, output clamped 0–1, conditional-integration
  anti-windup.
- **pid_windup** — same PID, anti-windup disabled (ablation).

Plant: `T += (ambient − T)/60 + 0.12·u` per tick. Sensor: true temperature
delayed by lag ticks plus Gaussian noise, pre-generated per (scenario, seed) so
every controller faces the identical trace. Horizon 720 ticks, seeds 42–46,
means below; full data in [bench/results.json](bench/results.json).

## Benchmark (real run, seeds 42–46 means)

Comfort = share of ticks within ±0.5° of setpoint. Energy = full-power ticks.
Wear = switches + 4·short-cycles (arbitrary damage units).

| scenario | controller | RMSE | comfort | energy | switches | wear | overshoot |
|---|---|---:|---:|---:|---:|---:|---:|
| mild | bang_bang | **0.079** | **1.000** | 496 | 231 | 481 | 0.13 |
| mild | hysteresis | 0.331 | 0.885 | 496 | **33** | **33** | 0.59 |
| mild | anticipator | 0.317 | 0.864 | **476** | 51 | 51 | 0.22 |
| mild | pid | 0.139 | 0.968 | 495 | 186 | 361 | **0.05** |
| cold_snap | bang_bang | **4.969** | **0.396** | 635 | 89 | 192 | 0.11 |
| cold_snap | hysteresis | 4.994 | 0.352 | 634 | **13** | **13** | 0.56 |
| cold_snap | pid | 4.968 | 0.367 | 632 | 71 | 145 | **0.07** |
| cold_snap | pid_windup | 4.985 | 0.263 | 659 | 50 | 107 | 1.72 |
| noisy_sensor | bang_bang | **0.220** | **0.996** | 480 | 305 | 782 | 0.17 |
| noisy_sensor | hysteresis | 0.258 | 0.952 | 487 | **84** | 112 | 0.46 |
| noisy_sensor | pid | 0.378 | 0.801 | 467 | 404 | 1148 | **0.09** |
| laggy_sensor | bang_bang | 0.452 | 0.711 | 476 | 53 | 101 | 0.45 |
| laggy_sensor | hysteresis | 0.644 | 0.494 | 483 | **18** | **18** | 0.84 |
| laggy_sensor | pid | **0.154** | **0.966** | 494 | 199 | 413 | **0.08** |
| setback_recovery | hysteresis | **3.297** | 0.232 | 714 | **1** | **1** | 0.15 |
| setback_recovery | pid | 3.342 | 0.144 | 701 | 6 | 14 | 0.00 |

(door_open and remaining rows in results.json; door_open mirrors cold_snap —
pid_windup overshoots 1.84° after the door closes.)

## Honest reading

- **Nobody wins; the trade is comfort against wear.** In mild weather bang-bang
  is the most comfortable controller measured (RMSE 0.079, comfort 1.000) and
  also destroys the plant: 231 switches, wear 481 vs hysteresis' 33 — roughly
  **14× the damage for the last half-degree**. The deadband is not sloppiness;
  it is the wear budget.
- **Energy is physics, not control.** Mild-weather energy is ~496 full-power
  ticks for bang-bang, hysteresis and PID alike. No controller repeals the heat
  loss; they only choose *when* to pay it. The anticipator's lower energy (476)
  is bought by running cooler on average (comfort 0.864, undershoot 0.71) —
  it saves by under-delivering, stated plainly.
- **PID's derivative is a lag cure and a noise poison.** With a 12-tick sensor
  lag, PID is in a different league (RMSE 0.154, comfort 0.966 vs hysteresis
  0.644 / 0.494). With a noisy sensor (sd 0.4°) the same derivative term chases
  noise: worst RMSE (0.378), worst comfort (0.801), worst wear (1148) of any
  controller. Which PID you get depends on which sensor you have.
- **Anti-windup earns its keep exactly once — after saturation.** pid_windup
  overshoots 1.72° after the cold snap and 1.84° after the door closes, ending
  the cold snap at 22.7°; plain PID overshoots 0.07–0.09°. In mild weather the
  two are indistinguishable, which is why windup survives code review.
- **Some setpoints are unreachable and no controller fixes that.** In
  setback_recovery the heater ceiling is ambient 10 + 60·0.12 = 17.2°, so the
  21° setpoint is physically impossible; every controller saturates at ~710/720
  energy and ends at 17.2°. Read: max-replicas too low. The cheapest controller
  there is hysteresis (wear 1) because there is nothing to decide.
- **Cold snap undershoot is identical for everyone** (7.78°): when ambient
  drops to 6°, the ceiling is 13.2° and control law is irrelevant until the
  weather relents. Capacity headroom beats cleverness, again.

## Run it

```sh
./bin/thermostat demo                                  # all controllers, mild
./bin/thermostat sim --scenario laggy_sensor --controller pid
./bin/thermostat bench                                 # rewrites bench/results.json
python3 -m unittest discover -s tests                  # 43 tests
```

Python 3.10+, standard library only. Bench and CLI refuse (exit 2) rather than
fabricate if the core is absent.

## Honest limits

Toy plant with chosen constants (tau, heater power, deadband, bias, PID gains
tuned once, not per scenario); scalar temperature; no actuator rate limits,
minimum on/off times enforced by the plant, multi-zone coupling, or real
metrics pipelines; wear units invented; sensor noise Gaussian and independent;
demo mirrors the rules in miniature and its numbers will not match the bench
exactly. Real autoscalers (HPA, target tracking) already ship deadbands,
stabilisation windows and rate limits — this models why those knobs exist.

Future work: enforced minimum on/off times, filtered derivative (PID-noisy
rematch), gain scheduling, feedforward from ambient forecast, second
implementation against SPEC.md.

MIT licensed.
