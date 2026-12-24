# Automation Logic

This directory contains the core logic for the SolarFlow energy management system,
EV charging, and the house's smaller security/comfort automations.
Files are numbered by operational lifecycle. Two Zendure SolarFlow 800 Pro devices
are managed as a fleet: all power limits are tracked in **total watts** and split
50/50 per device on write.

---

## File Overview

| File | Status | Description |
|------|--------|-------------|
| `00_garage_trigger.yaml` | Active | Notifies if the garage gate is open with no garage motion for 30 min. |
| `01_garage_water.yaml` | Active | Notifies immediately on a garage water-leak detection. |
| `11_solarflow_day-grid-zero.yaml` | **Active** | Core grid-zero controller. Runs 07:00–00:00; follows the 22:00 plan to idle after midnight or continue discharging through 07:00. The grid-zero bypass toggle extends control overnight and keeps charging solar-only. |
| `12_solarflow_night-charge-weather.yaml` | **Active** | At 22:00, decides from the next-day forecast whether low-tariff grid charging is needed. If so, charges each battery below its forecast-based target until 08:00 unless the grid-zero bypass is on. |
| `18_solarflow_overnight-discharge-plan.yaml` | **Active** | At 22:00, after auto 12 has had time to save a charge plan, saves whether high-PV forecast and SoC allow overnight discharge through 07:00. The decision remains fixed until 08:00. |
| `13_solarflow_emergency-charge.yaml` | **Active** | Manual override: while `input_boolean.solarflow_emergency_charge` is on, charges both batteries to 100 % with the same headroom/ramp logic as 12 (4100 W grid ceiling). Automations 11 and 12 are blocked while it is on. Toggle auto-switches off once all batteries are full, or after a 6 h timeout (with a notification). |
| `14_solarflow_health.yaml` | **Active** | Battery health management: sets `soc_charge_max` (90 % normally, 100 % once every 15 days). |
| `15_solarflow_grid-breaker-guard.yaml` | **Active** | Safety: raw grid import > 4400 W for 3 s sheds SolarFlow AC charging back to 4100 W (to 0 above 4600 W); rechecks every 5 s. Never touches the EV or discharge. |
| `16_solarflow_grid-sensor-failsafe.yaml` | **Active** | Failsafe: if the Shelly reading is unavailable for 30 s (MQTT sensor has `expire_after: 60`), zeroes all SolarFlow charge/discharge limits and helpers (idle) and notifies. Re-checks every minute; 11/12/13 resume on their own when the reading returns. |
| `17_solarflow_offline-alert.yaml` | **Active** | Notifies when either SolarFlow battery's SoC sensor is `unavailable` for 2 min, and again when it comes back. |
| `19_solarflow_floor-recovery.yaml` | **Active** | If a battery falls at least 5 percentage points below the configured discharge floor, takes temporary ownership and grid-charges it back to the floor (up to 1,000 W per battery, capped by the 4,100 W grid ceiling). |
| `20_ev-charge.yaml` | **Active** | Alerts if charging is enabled while connectivity is unknown/unavailable or charger status is not `charged`; stops when master enable is turned off; night schedule 22:00–08:00 (13 A) is gated on grid headroom. |
| `21_ev-charge_sun.yaml` | **Active** | Solar-surplus EV charging (10 A): starts on sustained export, stops on sustained import (daytime only). |
| `30_lights-backyard.yaml` | Active | Backyard light on sun schedule (sunset+30 / sunrise‑60), resyncs on HA start. |
| `40_zigbee-status.yaml` | Active | ZHA sensor offline/online/daily-reminder and battery-low notifications. |
| `41_gate-sentinel.yaml` | Active | Arms/disarms Blink alarm with `input_boolean.gate_sentinel`; alerts on gate/motion and on every arm/disarm; auto-arms 5 min after both tracked phones leave Wi-Fi, auto-disarms when either returns; re-arm watchdog. |
| `50_ac-attic.yaml` | Active | Attic AC auto-cool at 26°C when attic temp > 30°C. |
| `60_entity-dependency-watch.yaml` | Active | Alerts on registry removal/rename for entity IDs referenced by repo automations/templates; alerts when dependencies remain missing or unavailable for 15 min, with startup and daily checks. Excludes entities with dedicated offline alerts from generic availability notifications. |

The remainder of this document covers the SolarFlow/EV energy automations
(`11`–`21`) in detail.

## Entity Dependency Watch

`60_entity-dependency-watch.yaml` keeps an explicit inventory of entity IDs
referenced by the automation and template YAML in this repository. It sends a
phone alert when a watched entity is removed or renamed in the entity registry,
and includes both IDs for a rename. It also alerts when a dependency stays
`unknown` or `unavailable` for 15 minutes, checks again after Home Assistant
starts, and sends a daily reminder for dependencies that remain in that state.
Entities already covered by the Zigbee, SolarFlow, or Shelly offline automations
are omitted from the generic availability check to avoid duplicate alerts; the
matching Zigbee battery entities are omitted too. EV charger entities are also
omitted from availability alerts because the charger is intentionally unplugged
when you travel. Registry removal and rename alerts still cover those EV IDs.

Update the inventory in that file when adding or changing entity references in
automation or template YAML. No tracked automation currently calls a script;
if an automation later starts depending on an entity through `scripts.yaml`,
add that dependency to the inventory as well because `scripts.yaml` is not
tracked in this repository.

---

## Device Fleet

Both devices are always commanded together. Helpers store **total watts**; each
device receives `value / 2`.

| Entity pattern | Device 1 | Device 2 |
|---|---|---|
| Output limit | `number.solarflow_800_pro_output_limit` | `number.solarflow_800_pro_2_output_limit` |
| Input limit | `number.solarflow_800_pro_input_limit` | `number.solarflow_800_pro_2_input_limit` |
| AC mode | `select.solarflow_800_pro_ac_mode` | `select.solarflow_800_pro_2_ac_mode` |
| SoC | `sensor.solarflow_800_pro_electric_level` | `sensor.solarflow_800_pro_2_electric_level` |

Automation 11 treats each device separately: a device without a readable SoC
and limits is skipped (never assumed to be at 50 %) and the other takes the
full load. Automations 12 and 13 likewise only charge a battery that is
available. Device 2 calls use `continue_on_error: true` so a temporary offline
device does not block control.

---

## Grid Safety Architecture

Layered protection for the utility contract. The SolarFlow charge guards use
the **raw** `sensor.shelly_phase_a_power` (or the higher of raw and the 10 s
`_smoothed` average) so a load spike is seen within seconds; negative =
export, positive = import. By design only SolarFlow **charging** is shed —
the EV and battery discharge are never used for overload protection, so
house + EV load above 4.6 kVA is not prevented by these guards:

| Layer | Where | Threshold | Behaviour |
|---|---|---|---|
| Proactive (headroom) | Autos 12 / 13 | **4100 W** | Caps charge power to `min(2000, last_charge + 4100 − import)`, import = max(raw, smoothed). Ramps up +500 W per ~1-min tick; when import is **above** 4100 W it cuts straight to the allowed headroom in one step (fast re-evaluation on raw import > 4100 W for 3 s). Charge below 100 W is not started. |
| Reactive (breaker guard) | Auto 15 | raw **4400 W × 3 s**, **4600 W** hard | Sheds the excess from both devices' `input_limit` (proportionally, back to 4100 W); above 4600 W cuts charging to 0. Rechecks every 5 s while above 4400 W (confirmed by smoothed > 4100 W). Phone notification on the first trigger. Does not touch discharge or the EV. |
| Sensor loss (failsafe) | Auto 16 | Shelly unavailable **30 s** (MQTT sensor `expire_after: 60`) | Zeroes all SolarFlow charge/discharge limits and helpers (idle) and notifies; rechecks every minute. 11/12/13 resume once the reading returns. |
| EV-specific | Auto 20 (via `templates/13_grid_safety.yaml`) | start < **2000 W**, stop > **4900 W** × 15 min | Independent of the SolarFlow guards above — gates whether the EV charger is allowed to run at night. The long 15-min sustain is deliberate: short excursions up to ~5 kVA are tolerated, and it gives auto 12 plenty of time to back off first. It watches total grid import, so it also catches loads that are not the battery. |

---

## Detailed Logic

### 11 — Grid-Zero Controller (active)

**Window**: 07:00 → 00:00. At 22:00, automation 18 can save a plan that
extends discharge through 07:00. It requires a fresh next-day PV forecast of
at least 17 kWh, a forecast maximum temperature of at least 18 °C, and at
least one battery above 40% SoC. During the overnight
extension, each battery stops discharging at 40% SoC. A charge plan from auto
12 takes priority and keeps auto 11 out through 08:00, unless the grid-zero
bypass toggle is on. The bypass cancels the saved charge plan and gives auto
11 control at any hour, including after 08:00 with a stale charge plan.
Inherited night charging is stopped without waiting for the settle gate.
Forecast-based evening holds and the planned overnight 40% floor are bypassed;
the configured per-battery discharge floor and solar-only charging still apply.
Manual emergency charging (auto 13) remains a separate, higher-priority override.

**Control law (rewritten)**: one signed battery command `p` (+ discharge,
− charge) is moved each cycle by `gain × (grid − target_import)` from the
previous command (damped integrator), using the **raw** `sensor.shelly_phase_a_power`
(not the smoothed one — the filter's 10 s lag was feeding stale error back
into the loop and causing the oscillation).

- **Triggers**: every raw Shelly update, a 2 s heartbeat, time edges, HA start.
  No `for:` delays.
- **Freshness / pacing**: normal commands require a Shelly report newer than
  the last command, no older than 5 s, and at least 2 s between writes.
  Every device-command attempt (including repairs and mode-only writes) gets
  a dedicated timestamp in `input_text.solarflow_grid_control_state`.
  SoC cutoffs and forced overnight-charge cancellation bypass normal pacing.
- **Adaptive settle gate**: increases normally wait 4 s. With verified AC
  feedback enabled, fresh measured discharge within 100 W of the command can
  release the gate after 2 s. Charging retains the conservative 4 s fallback.
- **Fast reductions**: adverse import/export errors above 150 W reduce existing
  charge/discharge directly, without the usual 800 W ramp cap or 4 s wait.
  They still require fresh grid data and the 2 s command interval, and never
  jump into the opposite direction. A repeat reduction within 4 s of the last
  one (inverter still ramping) uses half the error, unless valid AC feedback
  makes the base exact — this prevents double-counting the lag.
- **Deadband**: |grid − 20 W| < 40 W → hold. Normal gain 0.8 / step 800 W;
  settled errors ≥800 W use gain 0.9 / step up to 1600 W, still capacity-capped.
- **Fast, overshoot-proof mode changes** (~3–4 s from load change to the new
  direction): first the existing power is cut to 0. Opposite demand only
  counts once zero is *confirmed* — all limits read 0, the zero command is
  ≥2 s old, measured AC output ≈0 when feedback is on — and then only when two
  fresh grid readings ≥1 s apart agree within 100 W (a still-ramping inverter
  moves the grid, so it can't pass). At that point the grid shows pure house
  load minus PV, so an overshoot of our own command can never cause a flip.
  The mode is switched and, in the same run, power is applied as soon as each
  switched inverter reports the new mode (≤5 s wait; no ack → stays at 0 W,
  retry after 20 s). Only devices needing a change are switched.
  Anti-chatter instead of a fixed dwell: within 60 s of the last flip, the
  opposite demand must exceed 300 W (instead of 150 W) for 5 s (instead of
  1 s); a single inverter never switches twice within 5 s. Stopping is never
  delayed. Startup/time-edge events, stale grid data and gaps over 4 s in
  observations restart the check.
- **SoC floors**: per battery, at `solarflow_soc_discharge_min`; a floored
  battery's share goes to the other.
- **Floor recovery**: if a battery reaches floor −5 percentage points,
  automation 19 latches recovery and grid-charges each battery below the floor
  until it reaches the floor. Recovery is headroom-capped and yields to force
  idle, emergency charge, and grid-zero bypass.
- **Evening hold (from 22:00)**: a battery under 40 % SoC is not discharged
  when tomorrow's PV forecast is under 10 kWh (treated like the floor).
- **High-PV overnight discharge**: at 22:00, a fresh next-day PV forecast of
  at least 17 kWh, a forecast maximum temperature of at least 18 °C, and an
  available battery above 40 % SoC save a decision for
  auto 11 to supply load until 07:00. Each battery stops at 40 % SoC.
- **Offline / full batteries**: a device without a readable SoC or limits is
  skipped (never assumed to be at 50 %); a battery at `soc_charge_max` stops
  charging while the other continues.
- **Charge**: only when sun elevation > 3° and SoC < `soc_charge_max`,
  capped by the EV reservation.
- **Self-repair / deduplication**: only readable limits differing by ≥30 W,
  transitions from zero, or exact zero cutoffs are written. Unchanged modes
  and limits are not rewritten. Zero-limit writes precede positive writes.
- **Optional AC feedback**: `input_boolean.solarflow_use_ac_power_feedback` is
  off (and resets off at restart). Enable only after verifying each available
  inverter's `output_home_power` is positive AC discharge and updates promptly.
  Samples must be fresh, newer than the command and within 2 s of the Shelly
  report. Stale/invalid measurements fall back to command-based control.
  DC `output_pack_power` is never used as AC feedback. No per-device measured
  AC input has been identified, so charging remains command-based.
- Tuning knobs are the first variables in the action block.

**EV export priority**: while `binary_sensor.ev_charger_connectivity_2` and
`input_boolean.ev_charge_enable` are both on and `switch.ev_charger` is off
(the EV is a candidate to start solar-charging but hasn't yet — see auto 21),
the battery's charge target is capped at `raw_surplus - ev_reserve_w` once
raw pre-battery surplus (`last_charge - grid`) exceeds 2300 W, leaving that
headroom visible as export so the EV can reach its own -2000 W start
threshold (the 300 W margin keeps the grid clearly below it) instead of the battery claiming it first. Once the EV actually
starts drawing, the cap lifts and the battery is free to use any leftover
surplus.

**Night**: auto 12 evaluates the next-day Open-Meteo snapshot when it is saved
at 22:00:30 and starts charging if its existing low-PV/target conditions require
it. Auto 18 waits until 22:00:40 to save the overnight-discharge choice from
the same snapshot, but only when auto 12 did not plan to charge. If neither
plan is selected, auto 11 discharges until midnight and then idles. The dated
PV snapshot remains the same across midnight; temperature forecasting rules
are unchanged. Yesterday's snapshot cannot start a new plan at 22:00.

---

### 10 — Master force idle (highest priority)

`input_boolean.solarflow_force_idle` overrides all SolarFlow controls (11–16
and 18), including emergency charge and the night-plan notification. Turning
it on stops running controller actions before independently setting all four
AC input/output limits to 0 W and resetting command/timing helpers. Every
other SolarFlow automation requires the toggle to be off. Previously disabled
automations remain disabled; enabled automations retain their enabled state.

The toggle restores across HA restarts. Changed limits and a 5-second retry
keep returning devices at zero without requiring grid or SoC data. Turning it
off resumes the normal controllers and lets an unsaved overnight plan recover;
saved plans and emergency-charge intent are preserved. Device-managed DC solar
charging is not disabled by the AC limits, and offline devices can only be
stopped once communication returns. This override does not disable EV control.

### 12 — Low-tariff night charge (active)

**Purpose**: decide at 22:00, using the next day's PV and temperature forecasts,
whether to fill each battery during the low tariff (22:00–08:00) to a
forecast-based target so the high-tariff day is served by the batteries.

**Shared signals** (`templates/15_solarflow_plan.yaml`):
- `sensor.solarflow_night_target_soc` = floor + (daily consumption − 80 % of the
  planning PV) / 11.52 kWh, clamped to floor..`soc_charge_max`.
- `sensor.solarflow_planning_pv_forecast` reads the dated
  `sensor.open_meteo_pv_forecast_22h_snapshot`. It requires today's forecast date
  from 00:00–21:59 and tomorrow's from 22:00–23:59. The Open-Meteo calculation
  validates source freshness before capture; the frozen snapshot does not
  expire six hours into the night. No Forecast.Solar fallback is used.
- **Actual forecast value**: use the Open-Meteo snapshot's kWh directly;
  the old below-5 / 5–7 kWh replacement bands have been removed. Planning counts
  80 % of predicted PV, with SoC clamps unchanged. Missing or wrongly dated snapshots
  still prevent new charging decisions. Example: with 6 kWh consumption,
  a 4.3 kWh snapshot, and a 25 % discharge floor, the target is
  `25 + (6 − 0.8 × 4.3) / 11.52 × 100 ≈ 47 %`.
- `binary_sensor.solarflow_low_pv_day` = target > floor + 10 %.
- `sensor.solarflow_planned_high_tariff_consumption` selects the maximum
  forecast temperature for the same planning day: ≥18 °C = 6 kWh, 16–<18 °C =
  10 kWh, 14–<16 °C = 13 kWh, 13–<14 °C = 15 kWh, and <13 °C = 17 kWh. It uses tomorrow's forecast
  from 22:00–23:59 and today's from 00:00–21:59, keeping the planning day
  aligned across midnight.
- `input_number.solarflow_daily_consumption_kwh` remains the manual fallback
  when the selected weather forecast has no numeric maximum temperature.
  Numeric template defaults are 6 kWh; an existing manual helper value is preserved.

For forecast accuracy checks, `sensor.solar_production_estimate_today_total`
now captures `sensor.open_meteo_pv_forecast_tomorrow` at 22:00:30 and retains
that reading, with a dated `forecast_for` and `captured_at` timestamp, until
the next nightly snapshot. Its entity ID is unchanged for existing dashboards.
It captures alongside the planning snapshot and reads the live Open-Meteo
calculation to avoid same-time trigger ordering issues. Invalid or wrongly dated forecasts
make the snapshot unavailable. Battery charge targets, the evening PV hold,
and the overnight-discharge decision use the shared Open-Meteo planning
snapshot instead of the live Forecast.Solar totals. Forecast.Solar sensors
remain available for comparison.

**Ownership with auto 11**: 12 acts on its 22:00 charge decision and owns the
inverters through 08:00 if it saved a charge plan. If neither a charge plan nor
an overnight-discharge plan was selected, 12 keeps retrying during 22:00–08:00
so late forecast data or temporary device unavailability cannot permanently
lock out charging. An explicitly selected overnight-discharge plan is preserved.
Auto 11 continues until midnight when no
charge plan is saved, and extends through 07:00 when auto 18 selects
high-PV overnight discharge.

**Behaviour**: at 22:00, each battery below target (start hysteresis 8 %, latched by
`solarflow_night_charge_planned`) is charged,
split per battery, max 2000 W total / 1000 W per device. Charge power =
`last_charge + (4100 − grid)` capped, ramp +500 W per tick up, straight to the headroom when over 4100 W (the grid
reading already contains the charge, so headroom is added to it). The saved
PV snapshot stays unchanged at midnight, covering the same calendar day.
At the 08:00 hand-over, limits and helpers are zeroed.
The charge plan remains latched throughout 22:00–08:00, even after reaching
the target or restarting Home Assistant during the night.

**Phone notification**: when `solarflow_night_charge_planned` changes from off to
on during 22:00–08:00, a separate automation sends `notify.mobile_app_v5` the
target SoC, current battery levels, predicted consumption, and estimated stored
energy to add (5.76 kWh per battery, excluding charging losses), and the
frozen 22:00 PV snapshot (`sensor.open_meteo_pv_forecast_22h_snapshot`, with
its `forecast_for` date) the decision was based on. It does not
notify on every charging tick or when no charge plan is selected. A selected
plan may wait for grid headroom before actual charging starts.
If the initial decision was missed, the notification is sent when a later retry
selects the charge plan.

The old helpers `solarflow_pv_threshold_kwh`, `solarflow_low_pv_soc_limit` and
`solarflow_evening_soc_min` (plus `solarflow_min_delta`, `solarflow_deadband`)
were removed because nothing used them.

---

### 14 — Battery Health (active)

Sets `solarflow_soc_charge_max` (it does not touch the discharge floor):
- Full cycle interval (`full_interval_days = 15`): allows 100% charge every 15
  days (the date is recorded when SoC ≥ 98.9% for 20 min), otherwise caps at 90%

Recomputed hourly and at 00:05 daily in addition to the full-cycle trigger.
Timestamp stored in `input_text.zendure_last_full_date`. Note this automation reads
`sensor.zendure_battery_soc` (single-device template sensor), not the
two-device average used elsewhere.

---

### 15 — Grid Breaker Guard (active)

**Trigger**: raw `sensor.shelly_phase_a_power > 4400 W` for **3 s**, plus a
5 s recheck while it stays above 4400 W (the recheck also needs the smoothed
value > 4100 W, so a single-sample spike is ignored). Only acts while some
SolarFlow input limit is > 0.

**Action**: new charge = current input limits − (import − 4100 W), split in
the same proportion per device; 0 if import > 4600 W or the result is under
100 W. Updates `solarflow_charge_last`. Does **not** touch `output_limit` or
the EV. A phone notification is sent on the first trigger.

**Recovery**: autos 12/13 keep their 4100 W headroom ceiling, so they do not
ramp back into the overload.

---

### EV Automations

Both are gated by the master `input_boolean.ev_charge_enable` for starting
and routine stopping, and both target `switch.ev_charger` /
`number.ev_charger_charging_current`. The overload emergency stop (grid > 4900 W
for 15 min) ignores the toggle.

#### 20 — Scheduled Night Charging (`20_ev-charge.yaml`)

This file has **three** automations:

1. `notify_ev_charge_enable_connectivity_unavailable` — when `ev_charge_enable`
   is switched on while `binary_sensor.ev_charger_connectivity_2` is `unknown`
   or `unavailable`, or `sensor.ev_charger_status` is not `charged`, sends a
   phone alert showing both states.
2. `ev_charge_stop_on_enable_off` — if `ev_charge_enable` is switched off while
   the charger is on, stops it immediately and notifies.
3. `ev_charger_night_schedule` — the actual night schedule:
   - **Start** (22:00–08:00): checks at 22:00 and when a relevant grid or
     charger state changes, including when `ev_charge_enable` turns on. It requires `ev_charge_enable = on`,
     `binary_sensor.grid_low_safe_for_ev = on` for 5 s (grid draw < 2000 W,
     from `templates/13_grid_safety.yaml`), charger currently off, EV
     connected, no charger fault. Sets current to 13 A, waits 5 s, then turns
     the charger on.
   - **Emergency stop** (any time of day, ignores the enable toggle): a
     dedicated trigger fires when `binary_sensor.grid_high_alert_ev` (grid
     draw > 4900 W) has been on for 15 minutes; if the charger is on, it is
     turned off.
   - **Scheduled stop**: turns the charger off at 08:00 (if still on and
     enabled), **unless** the session was started by auto 21 on solar
     (`input_boolean.ev_session_solar` on); auto 21 then stops it on import.
     The flag is cleared at 22:00 (the session becomes a normal night
     session), on any stop, and when a night session starts.

#### 21 — Solar Surplus Charging (`21_ev-charge_sun.yaml`)

- **Start**: a template trigger that is true while grid export ≥ 2000 W, EV
  connected, enable on and charger off, held for 1 minute → sets current to
  10 A (the night schedule uses 13 A), waits 5 s, turns the charger on. Because
  it is a template trigger, plugging in or enabling the EV while export is
  already high also starts the timer.
- **Stop**: grid import ≥ 500 W sustained for 5 minutes, **or** battery discharge
  command (`input_number.solarflow_discharge_last`, excludes PV pass-through) > 1200 W
  sustained for 15 minutes (the session is running on stored energy; the -2000 W start
  threshold is below the EV's ~2300 W draw, so the battery may bridge the
  ramp-up briefly) → turns the charger off, **but only while inside 08:00–22:00**. Outside that window, stopping
  the charger on import is left to auto 20's grid-safety emergency stop.

---

## Key Helpers

| Helper | Default | Purpose |
|---|---|---|
| `input_number.solarflow_discharge_last` | 0 (max 1600) | Total discharge limit last set (both devices) |
| `input_number.solarflow_charge_last` | 0 (max 2000) | Total charge limit last set (both devices) |
| `input_number.solarflow_soc_discharge_min` | 25 | Configurable minimum SoC floor for discharge, set directly in the helper |
| `input_number.solarflow_soc_charge_max` | 100 | Max SoC for solar charge absorption (managed by auto 14) |
| `input_number.solarflow_daily_consumption_kwh` | User-set (numeric fallback: 6) | Manual fallback consumption when the selected weather forecast has no numeric maximum temperature |
| `input_boolean.solarflow_night_charge_planned` | off | Saved 22:00 night-charge decision; keeps auto 12 charging and auto 11 from discharging through the night |
| `input_boolean.solarflow_overnight_discharge_planned` | off | Saved 22:00 decision that grants auto 11 overnight discharge until 07:00 |
| `input_boolean.solarflow_overnight_plan_ready` | off | Marks the 22:00 charge/discharge decision complete until 08:00 |
| `input_boolean.solarflow_grid_zero_bypass` | off | Lets automation 11 keep grid-zero control overnight; suppresses automation 12 night charging while on. Charging in automation 11 remains solar-only. |
| `input_boolean.solarflow_floor_recovery` | off | Temporary ownership latch while auto 19 charges batteries back to the configured discharge floor. |
| `input_boolean.solarflow_use_ac_power_feedback` | off at restart | Opt-in verified actual AC discharge feedback / early settling; never substitutes DC battery power for AC flow. |
| `input_text.solarflow_grid_control_state` | empty | Restored controller timing: last command, pending reversal direction/time/grid sample, mode-attempt time/failure, last reduction; do not edit manually. |
| `input_boolean.ev_charge_enable` | — | Master EV charging kill switch, read by autos 20 and 21 |
| `input_boolean.ev_session_solar` | off | Set by auto 21 when it starts a solar session; makes auto 20's 08:00 stop skip it |

---

## Common Pitfalls

- **Deploying the grid-controller update**: restart Home Assistant to load the
  new YAML helpers before using the updated automation. A template/automation
  reload alone does not guarantee the new helpers exist. Leave AC feedback off
  initially and inspect traces for `fast_reduce`, `fast_followup`, `settled`,
  `zero_confirmed`, `recent_flip` and `reversal_ready` before tuning. These defaults are conservative starting
  points, not manufacturer-certified timings or a guarantee of inverter life.
- **Check traces**: Developer Tools → Traces → `solarflow_day_grid_zero_step_100w`
  for IDLE / branch-taken reasons.
- **Night plan handoff**: the night policy is decided at 22:00 from tomorrow's
  forecast. A night-charge plan starts charging then and keeps auto 11 from
  discharging through 08:00. If no charge is needed, a fresh ≥17 kWh forecast
  plus a maximum temperature forecast of ≥18 °C can let auto 11 discharge
  through 07:00; otherwise it discharges only until
  midnight, then idles.
- **EV + SolarFlow overlap (daytime, export)**: automation 11 reserves 2300 W
  of export for the EV before charging the battery (see "EV export priority"
  above), so the battery no longer races the EV for solar surplus.
- **EV + SolarFlow overlap (nighttime, import)**: if both EV and SolarFlow
  charge simultaneously at night, the headroom logic in auto 12 backs off the
  SolarFlow charge as soon as raw import exceeds 4100 W (3 s, cut straight to
  headroom), and auto 15 sheds the rest above 4400 W within ~3–5 s. The
  battery can remove at most its own ≤2000 W of charging: if house + EV alone
  exceed 4.6 kVA, only auto 20's 4900 W × 15 min EV stop applies (by choice,
  the EV is not load-shed by the SolarFlow guards).
- **Shelly sign convention**: negative = export, positive = import. If
  inverted, reverse all thresholds in autos 11, 12, 15, 20, and 21.
- **Device 2 offline**: autos 11, 12 and 13 skip the unavailable device and run
  on the other one alone. Service calls use `continue_on_error: true` so the
  controllers keep running.
- **`planned` flag timing**: auto 12 evaluates the next-day charge decision at
  22:00, then keeps the flag on through 08:00 even if target SoC is reached.
  It re-evaluates charge power every minute and on SoC changes, while the
  saved decision prevents later forecast changes from starting a new charge.
- **10 and 13 were removed (2026-10-11)**: both were long-disabled legacy
  night-idle/night-charge automations, superseded by auto 11's own window and
  auto 12's handoff-idle branch. If you see references to them in old traces
  or notes, they no longer exist.
