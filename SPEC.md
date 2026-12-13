# Thermostat Protocol — Specification

```
Status:       Experimental simulation study. Not a standard.
Not IETF:     This document is written in an RFC-like style for
              readability only. It is NOT an IETF RFC, was not produced
              by the IETF, has no RFC number, and claims no
              interoperability with anything.
Simulation:   Everything here is a simulation. No real room, heater,
              replica fleet, or production system was measured.
```

## Abstract

The Thermostat Protocol borrows control loops from the humble thermostat
and applies them to autoscaling. "Temperature" is the controlled variable
(read: utilisation, queue pressure, or latency headroom); the "heater" is
capacity you add; the setpoint is your SLO target; ambient weather is load
you do not control. Five controllers — bang-bang, hysteresis,
heat-anticipator, PID, and PID with anti-windup disabled — fight sensor
lag, sensor noise, overshoot, and short-cycling damage across six
scenarios. This specification defines the plant and sensor model, the
controllers, the mapping to autoscaling, tuning guidance, abuse and
failure modes, and the measurement rules under which benchmark numbers
may be reported.

The key words "must", "must not", and "should" in this document describe
requirements for implementations and reports *of this simulation study*
only. They carry no standards-track meaning.

## 1. Terminology

- **Plant** — the thing being controlled: a room in the simulation, a
  service in the autoscaling mapping.
- **Temperature `T`** — the true controlled variable. The controller
  never sees `T` directly.
- **Sensed temperature `T_sensed`** — what the controller sees: `T`
  delayed and corrupted by noise (Section 3).
- **Setpoint** — the target value of `T` (21.0 by default).
- **Ambient** — the uncontrolled environment pulling `T` toward itself:
  outdoor weather in the simulation, offered load in the mapping.
- **Heater output `u`** — control effort in `[0, 1]`. Bang-bang,
  hysteresis, and anticipator controllers output only 0 or 1; PID
  controllers output a continuous value, clamped to `[0, 1]`.
- **Tick** — one discrete time step: 1 minute of room time, or 1
  autoscaler period in the mapping. The default horizon is 720 ticks.
- **Short cycle** — an on-period shorter than 5 ticks. Short cycling is
  the simulation's model of churn damage (Section 8).

## 2. Plant model

The plant is a first-order lag toward ambient, plus heater input:

```
T += (ambient(t) - T) / tau + heater_power * u
```

Defaults:

| Parameter      | Default | Meaning                                             |
| -------------- | ------- | --------------------------------------------------- |
| `tau`          | 60      | Thermal time constant, in ticks. Larger is slower.  |
| `heater_power` | 0.12    | Degrees per tick at full output (`u = 1`).          |
| setpoint       | 21.0    | Target temperature.                                 |
| initial `T`    | setpoint| The room starts exactly at target.                  |
| horizon        | 720     | Ticks per run, unless a scenario states otherwise.  |

Two consequences are worth stating plainly, because they drive every
result:

1. The heater can only push `T` **up**. There is no cooler. If ambient
   exceeds the setpoint, no controller in this study can hold the
   setpoint; the best it can do is switch off and wait.
2. At full output the heater adds 0.12 deg/tick, while the pull toward
   ambient grows with the gap. There are ambient temperatures so cold
   that even `u = 1` forever cannot reach the setpoint (saturation).
   Controllers differ in how they behave *while* saturated and in how
   they recover afterwards — that difference is the point of the
   `setback_recovery` scenario and of the windup ablation.

## 3. Sensor model

The controller sees only:

```
T_sensed = T delayed by sensor_lag ticks + noise
```

- `sensor_lag` is a whole number of ticks (default 1; 12 in the
  `laggy_sensor` scenario).
- Noise is Gaussian with standard deviation `noise_sd` (default 0.05;
  0.4 in the `noisy_sensor` scenario).
- The noise and disturbance trace is **pre-generated per
  (scenario, seed)**, so every controller faces the identical trace.
  A comparison in which each controller gets its own weather is not a
  comparison; see the measurement rules in Section 10.
- Runs are deterministic per seed: the same
  `(controller, scenario, seed)` must always produce the same metrics.

The sensor is the whole game. Lag means the controller is always
steering by where the room *was*; noise means it may react to weather
that never happened. Every controller below is, in the end, a different
strategy for not being fooled by its own sensor.

## 4. Controllers

`CONTROLLERS = ("bang_bang", "hysteresis", "anticipator", "pid",
"pid_windup")`

### 4.1 `bang_bang`

`u = 1` if and only if `T_sensed < setpoint`. No deadband. This is the
naive autoscaler: scale up the instant the metric dips below target,
scale down the instant it recovers. It holds temperature tightly and
pays for it in switching — with sensor noise, it can toggle on noise
alone. It is the baseline every other controller must justify itself
against, including on wear, not only on comfort.

### 4.2 `hysteresis`

On below `setpoint - deadband`, off above `setpoint + deadband`, with
`deadband = 0.5`; inside the band it holds its previous state. The
deadband trades a wider temperature swing for far fewer switches. This
is the classic thermostat, and the classic autoscaler cooldown /
threshold-pair design.

### 4.3 `anticipator`

Hysteresis plus a heat anticipator: while the heater is on, the sensor
reading is biased upward by `anticipator_bias = 0.4` degrees. This is
the classic bimetal trick — a small resistor warms the thermostat
itself, fooling the sensor so it cuts off early and the room coasts the
rest of the way to setpoint on stored heat. In autoscaling terms it is
acting on a *predicted* metric ("capacity already launched will land
soon, so stop launching") rather than the measured one. It can reduce
overshoot; miscalibrated, it causes chronic undershoot (Section 9.4).

### 4.4 `pid`

```
e = setpoint - T_sensed
u = clamp(Kp*e + Ki*integral + Kd*de/dt, 0, 1)
```

with **conditional-integration anti-windup**: the integral does not
accumulate while the output is saturated in the direction of saturation.
Suggested starting gains are `Kp = 0.8`, `Ki = 0.02`, `Kd = 2.0`; the
reference implementation tunes once, if needed for stability, and
records its final gains in code and in the README. Gains quoted anywhere
else are starting points, not results.

PID is the only controller here that modulates effort instead of
toggling it — in the mapping, fractional replica counts, weighted
routing, or concurrency limits rather than whole instances.

### 4.5 `pid_windup`

The same PID with anti-windup **disabled**. This is an ablation, not a
proposal: it exists to make integral windup visible. While the heater
is saturated (for example during morning warm-up from a setback), the
integral keeps growing; when the room finally reaches setpoint, the
stored integral holds the heater on and the temperature overshoots
before it can unwind. Any report that shows `pid` without `pid_windup`
in `setback_recovery` is hiding the mechanism it claims to demonstrate.

## 5. Scenarios

`SCENARIOS = ("mild", "cold_snap", "door_open", "noisy_sensor",
"laggy_sensor", "setback_recovery")`, horizon 720 ticks unless stated.

| Scenario           | Ambient / setpoint profile                        | Sensor            |
| ------------------ | ------------------------------------------------- | ----------------- |
| `mild`             | Ambient 16 constant                               | lag 1, sd 0.05    |
| `cold_snap`        | Ambient 16, drops to 6 at tick 180, back at 540   | lag 1, sd 0.05    |
| `door_open`        | Ambient 16; pulse to 2 for ticks 300..330         | lag 1, sd 0.05    |
| `noisy_sensor`     | Ambient 16 constant                               | lag 1, sd 0.4     |
| `laggy_sensor`     | Ambient 16 constant                               | lag 12, sd 0.05   |
| `setback_recovery` | Ambient 10; setpoint 17 until tick 180, then 21   | lag 1, sd 0.05    |

Each scenario isolates one insult: steady load, a sustained load step, a
short disturbance pulse, a lying sensor, a late sensor, and a setpoint
step into saturation. A controller that wins `mild` and loses
`laggy_sensor` has told you something real about itself; reports must
not average that away (Section 10).

## 6. Metrics

`simulate(controller, scenario, seed=42, ticks=720)` returns a dict with
at least:

| Metric           | Definition                                                        |
| ---------------- | ----------------------------------------------------------------- |
| `controller`     | Controller name, echoed.                                          |
| `scenario`       | Scenario name, echoed.                                            |
| `seed`           | Seed, echoed.                                                     |
| `rmse`           | Root-mean-square of `T - setpoint` over the run.                  |
| `mean_abs_error` | Mean of `|T - setpoint|`.                                         |
| `comfort_pct`    | Share of ticks with `T` within +/-0.5 of setpoint, in `[0, 1]`.   |
| `overshoot`      | `max(T - setpoint)`, floored at 0.                                |
| `undershoot`     | `setpoint - min(T)`, floored at 0.                                |
| `max_deviation`  | Largest `|T - setpoint|` in either direction.                     |
| `energy`         | Sum of `u` over ticks, in full-power ticks, in `[0, ticks]`.      |
| `switches`       | Transitions of `u` across 0.5.                                    |
| `short_cycles`   | On-periods shorter than 5 ticks.                                  |
| `wear`           | `switches + 4 * short_cycles`, arbitrary damage units.            |
| `final_temp`     | `T` at the end of the horizon.                                    |

An optional `trace=True` adds per-tick lists (`temp`, `sensed`, `u`,
`ambient`, `setpoint`) for demos and plots; it is off by default so
benchmark JSON stays small. An invalid controller or scenario raises
`ValueError`.

Note what the metrics refuse to collapse into one number: comfort,
energy, and wear are separate axes. A controller can buy comfort with
energy, or with wear, or with both. Any single "score" that hides the
exchange rate is marketing, not measurement.

## 7. Mapping to autoscaling

| Thermostat            | Autoscaling analogue                                            |
| --------------------- | --------------------------------------------------------------- |
| Setpoint              | SLO target (e.g. target utilisation / latency headroom).        |
| Temperature `T`       | The controlled variable: utilisation, queue pressure, latency.  |
| Heater output `u`     | Capacity added: replicas, concurrency, throughput budget.       |
| Ambient               | Offered load you do not control.                                |
| `tau`                 | How fast the system drifts toward overload/underload unaided.   |
| `heater_power`        | How much one unit of capacity moves the metric per period.      |
| Sensor lag            | Metrics pipeline delay: scrape interval, aggregation, smoothing.|
| Sensor noise          | Metric jitter: sampling, partial windows, noisy neighbours.     |
| Deadband              | Scale-up / scale-down threshold pair plus cooldown.             |
| Heat anticipator      | Predictive scaling: discount capacity already launched.         |
| Short-cycling         | Instance churn: launches and terminations that serve nothing.   |
| Wear                  | Churn damage: cold starts, cache loss, connection draining,     |
|                       | quota burn, control-plane load — in arbitrary units here.       |
| Energy                | Replica-ticks: what the capacity actually cost.                 |
| Setback recovery      | Morning ramp / post-deploy warm-up from a scaled-down floor.    |
| Cold snap             | A sustained traffic step (launch, incident elsewhere, retry     |
|                       | storm upstream).                                                |
| Door open             | A short disturbance pulse (batch job, cache flush, failover).   |
| Integral windup       | The autoscaler that keeps launching because the metric has not  |
|                       | moved *yet*, then overshoots into a fleet it must drain.        |

The mapping is an analogy with a shared control structure, not an
equivalence. Section 11 lists where it breaks.

## 8. Tuning guidance

Guidance, not gospel — every claim below should be checked against the
benchmark for the scenario mix you actually face.

- **Start with hysteresis, not bang-bang.** A deadband is the cheapest
  wear reduction available. Widen it until the comfort cost is visible,
  then back off; if you cannot see a comfort cost, your deadband was
  too narrow to matter. In autoscaling terms: separate scale-up and
  scale-down thresholds, and a cooldown at least as long as your
  metrics delay.
- **Size the deadband against sensor noise.** If `noise_sd` is a large
  fraction of the deadband, noise alone will cross thresholds and the
  deadband stops protecting you. Either filter the sensor (accepting
  more lag) or widen the band (accepting more swing). There is no
  third option; pretending otherwise is how flapping fleets happen.
- **Respect lag before adding gain.** With a laggy sensor, aggressive
  controllers oscillate: they act on stale readings, overshoot, then
  correct against an equally stale picture of the overshoot. If
  `laggy_sensor` oscillates, reduce gain / widen the band before
  reaching for derivative action — derivative on a lagged, noisy
  signal amplifies exactly what you least trust.
- **PID: tune Kp for response, Ki for steady-state error, Kd last.**
  Proportional alone leaves a standing offset (the room sits below
  setpoint because `u` must stay positive to hold it there); integral
  removes the offset and introduces windup risk; derivative damps
  approach but is noise-sensitive. Keep anti-windup on. The
  `pid_windup` ablation exists so you never have to learn this in
  production.
- **Anticipator bias should match stored heat, not hope.** The bias
  (0.4 deg here) should approximate how far the room coasts after
  cut-off. Too small and it does nothing; too large and every cycle
  undershoots and re-fires, trading overshoot for short cycles. In
  autoscaling: discount in-flight capacity by what it will actually
  deliver when it lands, measured, not assumed.
- **Watch wear, not only comfort.** Two controllers with equal
  `comfort_pct` can differ by an order of magnitude in `wear`. If your
  real churn cost is high (slow cold starts, expensive draining), a
  slightly uncomfortable controller that rarely switches is the
  correct engineering choice, and the benchmark should be read that
  way.
- **Saturation is a regime, not an error.** When ambient is beyond the
  heater's reach, all controllers saturate and comfort is decided by
  physics. Judge controllers there on recovery behaviour — overshoot
  and settling after the insult ends — not on comfort during it.

## 9. Abuse and failure modes

A control loop is an attack surface and a failure amplifier. The modes
below must be considered by anyone mapping this study onto a real
system; several are visible in the simulation itself.

### 9.1 Sensor spoofing and stuck sensor

The controller believes `T_sensed` completely. A sensor stuck low
("always cold") pins the heater on: maximum energy, maximum overshoot,
and in the mapping a fleet scaled to its ceiling burning quota — a
cost-amplification attack if an adversary can influence the metric
(e.g. synthetic load against a utilisation-based scaler). A sensor
stuck high ("always warm") pins the heater off: the room freezes while
the dashboard shows comfort — in the mapping, an SLO breach that is
invisible to the very system meant to prevent it. Spoofed or drifting
sensors are worse than dead ones because nothing looks broken.

Mitigations a real system needs and this simulation does not provide:
sensor sanity bounds and rate-of-change limits, disagreement detection
across redundant sensors, a hard capacity ceiling independent of the
loop, and alerting on "output saturated while sensed value never
moves", which is the signature of a stuck sensor.

### 9.2 Setpoint gaming

Whoever controls the setpoint controls the fleet. Setpoint gaming
includes: raising the setpoint to hoard capacity ahead of a launch
without going through capacity review; lowering it to make comfort /
SLO numbers look good while users freeze; and, in multi-tenant
systems, one tenant moving a shared setpoint so the loop spends shared
capacity on their workload. A subtler form is metric gaming: choosing
a controlled variable that is easy to hold at setpoint (average
utilisation) while the variable users feel (tail latency) drifts.
The simulation takes the setpoint as given and honest; a real system
must treat setpoint changes as privileged, audited configuration, and
must choose the controlled variable as if someone will optimise
against it — because someone will.

### 9.3 Integral windup as self-DoS

Windup needs no attacker: the loop does it to itself. During any
sustained saturation — cold snap, setback recovery, a dependency outage
that makes capacity useless — an unprotected integral accumulates a
debt that must be repaid as overshoot after recovery: excess capacity
launched, held, then drained, with the churn and cost that implies.
Worse, the overshoot can trigger the opposite correction and set up a
limit cycle, so a single insult becomes self-sustaining oscillation.
That is a denial of service the system inflicts on its own budget and
control plane. Conditional integration (Section 4.4) is the minimum
defence; integral clamping and back-calculation are alternatives.
Running PID without anti-windup in production should be treated as a
bug, which is why `pid_windup` is labelled an ablation everywhere it
appears.

### 9.4 Anticipator miscalibration

The anticipator deliberately lies to its own sensor. If the bias is
larger than the true coast, the heater cuts off early every cycle, the
room undershoots, re-fires, and short-cycles — the cure becomes the
disease. If the bias is too small, it is decoration. The calibration
also rots: change the plant (bigger room, slower instances, warmer
caches) and yesterday's correct bias is today's miscalibration, with
no alarm, because the loop still "works". In autoscaling terms, a
predictive scaler whose in-flight discount is stale will chronically
under- or over-launch. Any anticipator-style mechanism needs periodic
recalibration against measured coast, and a bound on how large the lie
is allowed to be.

### 9.5 Further failure modes

- **Oscillation from lag + gain.** A laggy sensor with an aggressive
  controller produces a limit cycle: overshoot, undershoot, repeat,
  paying wear every period. Detected by high `switches` with poor
  `comfort_pct`; fixed by less gain, wider deadband, or a faster
  sensor — in that order of preference.
- **Noise-chasing.** A noisy sensor with no deadband (bang-bang in
  `noisy_sensor`) switches on noise. In a fleet this is churn with
  zero load behind it.
- **Short-cycling damage.** On-periods under 5 ticks model launches
  that terminate before serving: cold-start cost paid, cache never
  warmed, connections drained. `wear` weights these 4x because the
  damage is real even when the energy is small.
- **Heater-only asymmetry.** No controller here can cool. A real
  autoscaler can scale in, but scale-in is usually slower and more
  dangerous than scale-out (draining, state loss), so the asymmetry
  is a feature of the analogy, not only a limitation.
- **Common-mode sensor failure.** All five controllers share one
  sensor model. Redundant controllers on a single lying sensor are
  not redundancy.

## 10. Measurement rules

Benchmark numbers from this study are only meaningful under these
rules; reports that break them must say so.

1. **Identical traces.** Every controller faces the identical
   pre-generated noise/disturbance trace per (scenario, seed). No
   re-rolling weather per controller.
2. **Fixed seed set.** The benchmark runs seeds 42..46 for every
   (scenario, controller) pair and reports means. Cherry-picked seeds
   are prohibited; if a seed is excluded, the exclusion and its reason
   must be reported.
3. **Real core or refusal.** `bench/bench.py` runs against the real
   simulation core. If the core is absent it must refuse (exit 2) and
   must never fabricate, estimate, or carry forward stale numbers as
   if they were measured.
4. **Per-scenario reporting.** Results are reported per
   (controller, scenario), not collapsed into a single average across
   scenarios. Averages across insults hide exactly the failures the
   scenarios exist to expose.
5. **All axes.** Comfort, energy, and wear are reported together.
   Quoting comfort without energy and wear is prohibited.
6. **Losses included.** Where a controller loses — including the
   favoured one — the loss is reported in the same table, at the same
   prominence, as its wins.
7. **Determinism check.** Re-running the benchmark with the same code
   and seeds must reproduce the same `bench/results.json` means.
   Non-determinism is a bug, not a rounding choice.
8. **Simulation labelled.** Every table, chart, and demo derived from
   this study must be labelled as simulation. No number here is a
   measurement of a real room or a real fleet.

## 11. Honest limits

- **One room, one heater, one sensor.** Real systems have many coupled
  loops (per-AZ, per-service, per-tenant) that interfere. Nothing here
  models loop interaction, and coupled loops can oscillate in ways no
  single loop does.
- **First-order plant.** Real thermal and load dynamics have higher
  order, transport delays, and nonlinearities (queueing delay explodes
  near saturation; room temperature does not). The plant here is the
  simplest model that still exhibits lag, overshoot, and windup.
- **Heater-only, fractional PID.** PID output is continuous; real
  capacity is integer replicas with launch latency. Rounding `u` to
  whole instances reintroduces a form of bang-bang at small fleet
  sizes, which this study does not model.
- **Wear units are arbitrary.** `wear = switches + 4 * short_cycles`
  is a ranking device, not a cost model. Your churn cost may weight
  short cycles far more, or far less.
- **Gaussian, independent noise.** Real metric noise is correlated,
  heavy-tailed, and load-dependent. `noisy_sensor` is a gentle version
  of the truth.
- **No economics.** Energy is counted in full-power ticks, not money;
  there are no spot prices, quotas, or rate limits, all of which bend
  real autoscaler design.
- **Tuned once, on these scenarios.** PID gains and the anticipator
  bias are calibrated against this scenario set. That is a mild form
  of overfitting, disclosed here rather than hidden: expect different
  optima under different weather.
- **The analogy is structural.** Thermostats and autoscalers share a
  control structure; they do not share failure costs. A cold room is
  uncomfortable; a flapping fleet can page people at 3 a.m. Read the
  mapping in Section 7 with that difference in mind.

## 12. Security considerations

This is a simulation with no network surface, no credentials, and no
persistent state beyond benchmark output. The security content of this
document is Section 9: sensor spoofing and stuck sensors, setpoint
gaming, windup as self-DoS, and anticipator miscalibration are the
ways a loop like this is abused or fails in a real deployment, and any
production mapping must address them with ceilings, auditing, and
sensor validation that this study deliberately does not implement.

## 13. References

- The binding contract for this study: `CONTRACT.md` in this
  repository. Where this specification and the contract disagree, the
  contract wins and this document is the bug.
- Classical thermostat practice: deadband (hysteresis) control and the
  bimetal heat anticipator, as implemented in Section 4.2 and 4.3.
- Classical PID control with conditional-integration anti-windup, as
  implemented in Section 4.4 and ablated in Section 4.5.

No external document is required to implement or interpret this
specification, and none is incorporated by reference.
