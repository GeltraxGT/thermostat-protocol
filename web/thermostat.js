"use strict";
/* Thermostat Protocol demo: in-browser simulation mirroring CONTRACT.md core
   rules in miniature. Bench numbers are authoritative. Zero external resources. */

const TAU = 60;
const HEATER_POWER = 0.12;
const DEADBAND = 0.5;
const ANTICIPATOR_BIAS = 0.4;
const KP = 0.8, KI = 0.02, KD = 2.0;
const HORIZON = 720;
const SEED = 42;

const SCENARIOS = {
  mild:            { ambient: () => 16, lag: 1,  noiseSd: 0.05,
                     note: "Mild: ambient 16 °C constant, sensor lag 1 tick, light noise." },
  cold_snap:       { ambient: (t) => (t >= 180 && t < 540 ? 6 : 16), lag: 1, noiseSd: 0.05,
                     note: "Cold snap: ambient drops to 6 °C at tick 180, recovers at tick 540." },
  door_open:       { ambient: (t) => (t >= 300 && t < 330 ? 2 : 16), lag: 1, noiseSd: 0.05,
                     note: "Door open: ambient plunges to 2 °C for ticks 300–330." },
  noisy_sensor:    { ambient: () => 16, lag: 1,  noiseSd: 0.4,
                     note: "Noisy sensor: ambient 16 °C, sensor noise standard deviation 0.4 °C." },
  laggy_sensor:    { ambient: () => 16, lag: 12, noiseSd: 0.05,
                     note: "Laggy sensor: ambient 16 °C, the controller sees temperature 12 ticks late." },
  setback_recovery:{ ambient: () => 10, lag: 1,  noiseSd: 0.05,
                     note: "Setback recovery: ambient 10 °C, setpoint 17 °C until tick 180, then 21 °C. Saturation and integral-windup country." },
};

const CONTROLLER_NOTES = {
  bang_bang: "Bang-bang: heater fully on below setpoint, fully off at or above it. No deadband — expect short-cycling.",
  hysteresis: "Hysteresis: on below setpoint − 0.5 °C, off above setpoint + 0.5 °C, holds state inside the band.",
  anticipator: "Anticipator: hysteresis, but while heating the sensor is biased +0.4 °C so it cuts off early and coasts to setpoint.",
  pid: "PID: continuous output from error, integral and derivative, with conditional-integration anti-windup.",
  pid_windup: "PID with anti-windup disabled: the integral keeps winding up while saturated, so expect overshoot after recovery.",
};

/* Deterministic seeded noise, pre-generated per run so every controller
   faces the identical trace after a reset (mirrors the core rule). */
function mulberry32(seed) {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function gaussianTrace(seed, sd, n) {
  const rand = mulberry32(seed);
  const out = [];
  while (out.length < n) {
    const u1 = Math.max(rand(), 1e-12), u2 = rand();
    const r = Math.sqrt(-2 * Math.log(u1));
    out.push(r * Math.cos(2 * Math.PI * u2) * sd);
    if (out.length < n) out.push(r * Math.sin(2 * Math.PI * u2) * sd);
  }
  return out;
}

const $ = (id) => document.getElementById(id);
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

const state = {
  controller: "hysteresis",
  scenario: "mild",
  manualSetpoint: 21,
  manualOverride: false,
  running: !reducedMotion.matches,
  timer: null,
};

let sim = null;

function scheduledSetpoint(tick) {
  if (state.scenario === "setback_recovery" && !state.manualOverride) {
    return tick < 180 ? 17 : 21;
  }
  return state.manualSetpoint;
}

function resetSim() {
  const sc = SCENARIOS[state.scenario];
  const startSetpoint = scheduledSetpoint(0);
  sim = {
    tick: 0,
    temp: startSetpoint,
    sensed: startSetpoint,
    u: 0,
    on: false,               // hysteresis/anticipator held state
    integral: 0,
    prevError: null,
    buffer: [],              // true-temperature history for sensor lag
    noise: gaussianTrace(SEED, sc.noiseSd, HORIZON),
    history: [],             // {temp, setpoint, u}
    comfortTicks: 0,
    energy: 0,
    switches: 0,
    shortCycles: 0,
    onSince: null,
    wasOn: false,
    done: false,
  };
  render();
}

function controllerOutput(sensed, setpoint) {
  switch (state.controller) {
    case "bang_bang":
      return sensed < setpoint ? 1 : 0;
    case "hysteresis":
    case "anticipator": {
      const effective = state.controller === "anticipator" && sim.on
        ? sensed + ANTICIPATOR_BIAS : sensed;
      if (effective < setpoint - DEADBAND) sim.on = true;
      else if (effective > setpoint + DEADBAND) sim.on = false;
      return sim.on ? 1 : 0;
    }
    case "pid":
    case "pid_windup": {
      const e = setpoint - sensed;
      const derivative = sim.prevError === null ? 0 : e - sim.prevError;
      const candidateIntegral = sim.integral + e;
      let u = KP * e + KI * candidateIntegral + KD * derivative;
      const saturatedHigh = u > 1, saturatedLow = u < 0;
      if (state.controller === "pid" &&
          ((saturatedHigh && e > 0) || (saturatedLow && e < 0))) {
        /* Conditional integration: do not integrate while saturated in the
           direction of saturation; recompute with the old integral. */
        u = KP * e + KI * sim.integral + KD * derivative;
      } else {
        sim.integral = candidateIntegral;
      }
      sim.prevError = e;
      return Math.min(1, Math.max(0, u));
    }
    default:
      return 0;
  }
}

function step() {
  if (!sim || sim.done) return;
  const sc = SCENARIOS[state.scenario];
  const tick = sim.tick;
  const setpoint = scheduledSetpoint(tick);
  const ambient = sc.ambient(tick);

  sim.buffer.push(sim.temp);
  const delayed = sim.buffer[Math.max(0, sim.buffer.length - 1 - sc.lag)];
  sim.sensed = delayed + sim.noise[tick];

  const u = controllerOutput(sim.sensed, setpoint);
  sim.u = u;

  const isOn = u > 0.5;
  if (isOn !== sim.wasOn) {
    sim.switches += 1;
    if (isOn) {
      sim.onSince = tick;
    } else if (sim.onSince !== null && tick - sim.onSince < 5) {
      sim.shortCycles += 1;
      sim.onSince = null;
    }
  }
  sim.wasOn = isOn;
  sim.energy += u;
  if (Math.abs(sim.temp - setpoint) <= 0.5) sim.comfortTicks += 1;
  sim.history.push({ temp: sim.temp, setpoint, u });

  sim.temp += (ambient - sim.temp) / TAU + HEATER_POWER * u;
  sim.tick += 1;
  if (sim.tick >= HORIZON) {
    sim.done = true;
    stopTimer();
  }
  render();
}

function fmt(n, digits) { return n.toFixed(digits === undefined ? 1 : digits); }

function render() {
  if (!sim) return;
  const setpoint = scheduledSetpoint(Math.min(sim.tick, HORIZON - 1));
  $("setpoint-value").textContent = fmt(setpoint);
  $("temp-value").textContent = fmt(sim.temp) + " °C";
  $("sensed-value").textContent = fmt(sim.sensed) + " °C";
  $("tick-value").textContent = String(sim.tick);

  /* Dial: 15–26 °C mapped onto a 270° arc starting at 135°. */
  const frac = Math.min(1, Math.max(0, (setpoint - 15) / 11));
  const circumference = 2 * Math.PI * 82;
  $("dial-arc").setAttribute("stroke-dasharray",
    (frac * 0.75 * circumference).toFixed(1) + " " + circumference.toFixed(1));
  const angle = (135 + frac * 270) * Math.PI / 180;
  const needle = $("dial-needle");
  needle.setAttribute("x2", (100 + 58 * Math.cos(angle)).toFixed(1));
  needle.setAttribute("y2", (100 + 58 * Math.sin(angle)).toFixed(1));
  if (document.activeElement !== $("setpoint")) {
    $("setpoint").value = String(setpoint);
  }

  const heaterPct = Math.round(sim.u * 100);
  $("heater-status").textContent = sim.u > 0.5
    ? "Heater: ON at " + heaterPct + "% output"
    : (sim.u > 0 ? "Heater: partly on at " + heaterPct + "% output" : "Heater: OFF");
  const delta = sim.temp - setpoint;
  $("comfort-status").textContent = Math.abs(delta) <= 0.5
    ? "Comfort: within half a degree of setpoint"
    : (delta < 0
        ? "Comfort: " + fmt(-delta) + " °C below setpoint (too cold)"
        : "Comfort: " + fmt(delta) + " °C above setpoint (too warm)");

  const ticks = Math.max(1, sim.history.length);
  $("comfort-value").textContent = Math.round(100 * sim.comfortTicks / ticks) + "%";
  $("energy-value").textContent = fmt(sim.energy, 0);
  $("switches-value").textContent = String(sim.switches);
  $("short-value").textContent = String(sim.shortCycles);

  $("run-status").textContent = sim.done
    ? "Simulation complete: 720 ticks run. Press Reset to run it again, or pick another controller or scenario."
    : (state.running ? "Simulation running." : "Simulation paused. Press Play or Step one tick.");
  $("play-pause").textContent = state.running && !sim.done ? "Pause" : "Play";

  drawChart();
}

function drawChart() {
  const canvas = $("chart");
  const dpr = window.devicePixelRatio || 1;
  const cssWidth = canvas.clientWidth || 900;
  const cssHeight = 340;
  if (canvas.width !== Math.round(cssWidth * dpr)) {
    canvas.width = Math.round(cssWidth * dpr);
    canvas.height = Math.round(cssHeight * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const W = cssWidth, H = cssHeight;
  const padL = 44, padR = 12, padT = 14, padB = 30;
  const plotW = W - padL - padR, plotH = H - padT - padB;

  let lo = 14, hi = 24;
  for (const p of sim.history) {
    lo = Math.min(lo, p.temp, p.setpoint);
    hi = Math.max(hi, p.temp, p.setpoint);
  }
  lo = Math.floor(lo - 0.5); hi = Math.ceil(hi + 0.5);
  const x = (i) => padL + (i / (HORIZON - 1)) * plotW;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * plotH;

  ctx.clearRect(0, 0, W, H);

  /* Heater-on shading first, under the lines. */
  ctx.fillStyle = "rgba(180, 95, 6, 0.18)";
  let runStart = null;
  for (let i = 0; i <= sim.history.length; i++) {
    const on = i < sim.history.length && sim.history[i].u > 0.5;
    if (on && runStart === null) runStart = i;
    if (!on && runStart !== null) {
      ctx.fillRect(x(runStart), padT, Math.max(1.5, x(i) - x(runStart)), plotH);
      runStart = null;
    }
  }

  /* Gridlines + y labels in degrees. */
  ctx.strokeStyle = "#d8d0bf"; ctx.fillStyle = "#5c665f";
  ctx.font = "12px ui-sans-serif, system-ui, sans-serif"; ctx.lineWidth = 1;
  for (let v = lo; v <= hi; v += 2) {
    ctx.beginPath(); ctx.moveTo(padL, y(v)); ctx.lineTo(W - padR, y(v)); ctx.stroke();
    ctx.fillText(v + "°", 10, y(v) + 4);
  }
  ctx.fillText("tick 0", padL, H - 10);
  ctx.fillText("tick 720", W - padR - 48, H - 10);

  if (sim.history.length > 1) {
    /* Setpoint: dashed ink line. */
    ctx.strokeStyle = "#1d2421"; ctx.lineWidth = 1.6; ctx.setLineDash([6, 4]);
    ctx.beginPath();
    sim.history.forEach((p, i) => { i ? ctx.lineTo(x(i), y(p.setpoint)) : ctx.moveTo(x(i), y(p.setpoint)); });
    ctx.stroke();
    ctx.setLineDash([]);
    /* Temperature: solid teal line. */
    ctx.strokeStyle = "#14665a"; ctx.lineWidth = 2.2;
    ctx.beginPath();
    sim.history.forEach((p, i) => { i ? ctx.lineTo(x(i), y(p.temp)) : ctx.moveTo(x(i), y(p.temp)); });
    ctx.stroke();
  }
}

function startTimer() {
  stopTimer();
  state.timer = window.setInterval(step, 40);
}
function stopTimer() {
  if (state.timer !== null) { window.clearInterval(state.timer); state.timer = null; }
}
function setRunning(running) {
  state.running = running && !(sim && sim.done);
  if (state.running) startTimer(); else stopTimer();
  render();
}

function syncNotes() {
  $("controller-note").textContent = CONTROLLER_NOTES[state.controller];
  $("scenario-note").textContent = SCENARIOS[state.scenario].note;
  document.querySelectorAll("#scenarios button").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.scenario === state.scenario));
  });
}

function init() {
  document.querySelectorAll('input[name="controller"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      state.controller = radio.value;
      syncNotes();
      resetSim();
      if (state.running) startTimer();
    });
  });
  document.querySelectorAll("#scenarios button").forEach((button) => {
    button.addEventListener("click", () => {
      state.scenario = button.dataset.scenario;
      state.manualOverride = false;
      syncNotes();
      resetSim();
      if (state.running) startTimer();
    });
  });

  const slider = $("setpoint");
  const applySetpoint = (value) => {
    state.manualSetpoint = Math.min(26, Math.max(15, value));
    state.manualOverride = true;
    slider.value = String(state.manualSetpoint);
    render();
  };
  slider.addEventListener("input", () => applySetpoint(parseFloat(slider.value)));
  const currentSetpoint = () => scheduledSetpoint(Math.min(sim.tick, HORIZON - 1));
  $("setpoint-down").addEventListener("click", () => applySetpoint(currentSetpoint() - 0.5));
  $("setpoint-up").addEventListener("click", () => applySetpoint(currentSetpoint() + 0.5));

  $("play-pause").addEventListener("click", () => {
    if (sim && sim.done) { resetSim(); setRunning(true); return; }
    setRunning(!state.running);
  });
  $("step").addEventListener("click", () => { setRunning(false); step(); });
  $("reset").addEventListener("click", () => {
    state.manualOverride = false;
    resetSim();
    if (state.running) startTimer();
  });
  window.addEventListener("resize", drawChart);

  if (reducedMotion.matches) {
    $("motion-note").textContent =
      "Reduced motion is on, so the simulation starts paused. Use Play or Step one tick when you are ready.";
  }

  syncNotes();
  resetSim();
  $("loading").hidden = true;
  $("app").hidden = false;
  drawChart();
  if (state.running) startTimer();
  render();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
