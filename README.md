# Home Assistant Configuration

Personal Home Assistant configuration for the house. Covers solar/battery energy
management (dual Zendure SolarFlow 800 Pro batteries, EcoFlow microinverters, and
a Shelly Pro 3EM for grid metering), EV charging, and a set of smaller home
security/comfort automations (garage, gate sentinel/Blink, Zigbee device health,
attic AC, backyard lights).

## Repository Layout

- `config/configuration.yaml` — main entry point. Loads `automations/`,
  `sensors/`, and `templates/` directories, the three `helpers/*.yaml` files,
  and declares one inline MQTT sensor for the raw Shelly grid power reading.
- `config/automations/` — all automations (auto-loaded as a list). See
  [config/automations/README.md](config/automations/README.md) for detailed
  logic on the SolarFlow/EV energy automations.
- `config/sensors/` — REST, integration (energy), and filter sensors.
- `config/templates/` — template `sensor`/`binary_sensor` definitions (derived
  values, aggregations, safety flags).
- `config/helpers/` — `input_number`, `input_boolean` (file is named
  `input_bolean.yaml`), and `input_text` helper definitions used by the
  automations.

`configuration.yaml` also references `scripts.yaml`, `scenes.yaml`, and a
`themes/` directory; these are managed through the Home Assistant UI and are
not present in this repo.

## Energy Management (SolarFlow)

Two Zendure SolarFlow 800 Pro units are controlled as a single fleet: every
power limit is computed in **total watts** and split 50/50 across both
devices when written. Grid reference is `sensor.shelly_phase_a_power`, smoothed
with a 10‑second moving average into `sensor.shelly_phase_a_power_smoothed`
(`config/sensors/11_shelly.yaml`) — this smoothed sensor is what every control
loop and safety guard actually reads.

Full per-automation logic, tuning values, and the grid-safety architecture are
documented in [config/automations/README.md](config/automations/README.md).
Summary of the active pieces:

| File | Status | Purpose |
|---|---|---|
| `10_solarflow_force-idle.yaml` | Active | Master idle override: `input_boolean.solarflow_force_idle` blocks all other SolarFlow controls and zeros both batteries' AC input/output limits. |
| `11_solarflow_day-grid-zero.yaml` | Active | Core grid-zero controller. Runs 07:00–00:00 and continues overnight until 07:00 when the 22:00 plan selects high-PV discharge; overnight discharge stops per battery at 40% SoC. |
| `12_solarflow_night-charge-weather.yaml` | Active | At 22:00, decides from the next-day forecast whether to charge during the low tariff. If selected, it charges batteries below the forecast-based target until 08:00, and auto 11 does not discharge that night. |
| `14_solaflow_health.yaml` | Active | Sets the SoC charge cap (90 %, or 100 % once every 15 days). |
| `15_solarflow_grid-breaker-guard.yaml` | Active | Sheds SolarFlow AC charge within ~3 s when raw import > 4400 W (back to 4100 W; to 0 above 4600 W). Never touches the EV. |

**Master battery idle:** turn on `input_boolean.solarflow_force_idle` to stop
AC charging and discharging on both batteries, even during emergency charging.
It restores across HA restarts and retries returning/offline devices. Turn it
off to resume normal control, subject to the existing schedules and toggles.
This is an AC-control override, not a device power-off; device-managed DC solar
charging may continue.

## EV Charging

Both EV automations respect a master `input_boolean.ev_charge_enable` toggle;
turning it off immediately stops an in-progress charge
(`20_ev-charge.yaml`, first automation in the file). The overload
emergency stop applies regardless of the toggle. Enabling charging while
`binary_sensor.ev_charger_connectivity_2` is `unknown` or `unavailable`, or
`sensor.ev_charger_status` is not `charged`, sends an alert to your phone.

- **`20_ev-charge.yaml` — night schedule**: between 22:00 and 08:00, starts
  charging (13 A) only while `binary_sensor.grid_low_safe_for_ev` (grid draw
  < 2000 W, from `config/templates/13_grid_safety.yaml`) has been on for 5 s
  and the EV is connected with no charger fault. It stops immediately if
  `binary_sensor.grid_high_alert_ev` (grid draw > 4900 W) holds for 15 minutes
  (any time of day), or unconditionally at 08:00.
- **`21_ev-charge_sun.yaml` — solar-surplus charging**: starts when export
  reaches ≥ 2500 W for 1 minute; stops when import reaches ≥ 500 W for 5
  minutes, but only while inside the 08:00–22:00 window (outside it, the
  night-schedule automation above owns stop/start behaviour). Charges at 10 A.

Both rely on an EVSE integration exposing `switch.ev_charger`,
`sensor.ev_charger_status`, and `number.ev_charger_charging_current`. The
connectivity and problem binary sensors are derived from the status sensor in
`config/templates/18_ev_charger.yaml`.

## Home Security & Monitoring

- **`00_garage_trigger.yaml`** — notifies if the garage gate sensor is `on`
  (open) while no motion has been detected in the garage for 30 minutes.
- **`01_garage_water.yaml`** — notifies immediately on a garage water-leak
  sensor trigger.
- **`41_gate-sentinel.yaml`** — `input_boolean.gate_sentinel` arms/disarms a
  Blink alarm panel and, while armed, pushes a notification on gate opening or
  entrance/garage motion. Auto-arms 5 minutes after **both**
  `device_tracker.honor_2` and `device_tracker.sonia_s_a56_2` (phones, via
  AsusRouter) leave the home Wi-Fi, and auto-disarms as soon as **either**
  reconnects. Every arm/disarm (manual or automatic) sends a push
  notification. A watchdog re-arms Blink every 30 minutes if it was disarmed
  externally while the sentinel is still on.
- **`40_zigbee-status.yaml`** — notifies when any of a fixed list of ZHA
  Zigbee sensors goes unavailable/comes back, sends a daily 09:00 reminder for
  sensors still offline, and alerts when tracked device batteries drop below
  20%.
- **`60_entity-dependency-watch.yaml`** — watches entity IDs referenced by
  repo automations/templates for registry removals or renames, and alerts when
  a dependency remains missing or unavailable.

## Climate & Lighting

- **`50_ac-attic.yaml`** — sets the attic AC to cool at 26°C when the attic
  room temperature exceeds 30°C; notifies on both auto-on and manual-off.
- **`30_lights-backyard.yaml`** — turns a backyard switch on 30 minutes after
  sunset and off 1 hour before sunrise, resyncing on Home Assistant startup.

## Sensors & Templates

- **`sensors/10_zendure-rest.yaml`** + **`templates/10_zendure.yaml`** — polls
  the Zendure SolarFlow REST API (`properties`/`packData`) every 15 s and
  derives per-device power/SoC/status sensors, per-pack SoC, and fleet totals
  (`sensor.solarflow_total_output_home_power`, etc.); plus energy (kWh)
  integration sensors for battery charge/discharge and solar production.
- **`sensors/11_shelly.yaml`** + the inline MQTT sensor in
  `configuration.yaml` — raw Shelly Pro 3EM phase‑A power over MQTT, smoothed
  into `sensor.shelly_phase_a_power_smoothed` (10 s moving average). This is
  the primary signal for every SolarFlow and EV automation.
- **`sensors/12_ecoflow_total.yaml`** + **`templates/12_ecoflow.yaml`** —
  sums two microinverter AC power sensors and integrates to an energy sensor.
- **`templates/11_solar.yaml`** — captures the next-day forecast in
  `sensor.solar_production_estimate_today_total` from Open-Meteo at 22:00:30 for next-day accuracy
  checks, keeps a live current-day aggregate in
  `sensor.solar_production_estimate_today_live_total` for Forecast.Solar comparison,
  and combines Solax/microinverter/SolarFlow instantaneous power into
  `sensor.pv_power_total_aggregated`.
- **`templates/13_grid_safety.yaml`** — `binary_sensor.grid_low_safe_for_ev`
  (< 2000 W) and `binary_sensor.grid_high_alert_ev` (> 4900 W), gating the EV
  night-schedule automation.
- **`templates/15_solarflow_plan.yaml`** — dated Open-Meteo planning PV,
  temperature-derived expected
  consumption, `sensor.solarflow_night_target_soc`, and
  `binary_sensor.solarflow_low_pv_day`, the forecast-based plan used by autos
  11 and 12.
- **`templates/17_weather_forecast.yaml`** — caches today's and tomorrow's
  daily forecast for dashboards and SolarFlow planning.
- **`templates/14_solarflow-pv.yaml`** — sums the 4 solar-string power
  sensors on each of the two SolarFlow devices into
  `sensor.solarflow_pv_power_total`.
- **`templates/19_open_meteo_pv.yaml`** — independent Open-Meteo Advanced
  next-day PV forecast (`sensor.open_meteo_pv_forecast_tomorrow`) for the
  1.6 kWp flat, 0.9 kWp south, 1.9 kWp east and 1.9 kWp west arrays. The flat
  array is omitted for its first and last two daylight production hours.
  `sensor.open_meteo_pv_forecast_22h_snapshot` freezes the next-day estimate
  at 22:00:30, with the forecast date and capture time in its attributes.
  This snapshot now feeds battery charge targets, evening PV holds and
  overnight-discharge planning. Its actual kWh value is used without the old
  1/2 kWh replacement bands; planning counts 80% of predicted PV, with SoC limits unchanged.
  Forecast.Solar sensors remain for comparison. Compare the model against
  `sensor.pv_energy_daily` to calibrate its initial 0.82 performance factor.

### Open-Meteo PV forecast: adjust panel power

The four panel sizes can be changed **without editing YAML**. Set the following
`input_number` helpers to the **total installed watts for that group** (not a
percentage or an offset):

| Group | Tilt / direction | Installed power | Helper |
|---|---|---:|---|
| Flat | 0° | 1600 W | `input_number.pv_flat_power_override_w` |
| South | 15° / south | 900 W | `input_number.pv_south_power_override_w` |
| East | 30° / east | 1900 W | `input_number.pv_east_power_override_w` |
| West | 30° / west | 1900 W | `input_number.pv_west_power_override_w` |

**0 means “use installed power”** for that group, so the forecast keeps its
existing 6.3 kWp configuration until you enter an override. For example, to
model a 1700 W flat group, set `input_number.pv_flat_power_override_w` to
`1700`; set it back to `0` to return to 1600 W. Use an entity card on a
dashboard, or Developer Tools → Actions → `input_number.set_value`. These
YAML-defined helpers deliberately have no `initial`, so adjustments restore
after Home Assistant restarts. The live tomorrow sensor and its `*_power_w`
and `capacity_kwp` attributes update automatically; an already captured 22h
snapshot never changes. You cannot disable a group by setting 0: 0 resets it
to its installed value.

**How the estimate is made:** the Open-Meteo hourly shortwave (GHI), diffuse
(DHI) and direct horizontal radiation forecasts are combined with the
`zone.home` latitude/longitude. For each hour, the date and hour determine
the sun's seasonal angle, then direct and diffuse radiation are projected
onto each fixed panel orientation. The first and last **two hours with
nonzero GHI** contribute no output from the flat group, per its known shade.
The four hourly results are summed into tomorrow's kWh with a shared initial
loss factor of **0.82** (inverter, temperature and other losses). This factor
is fixed until calibrated against actual generation; panel temperature and
inverter clipping are not modelled separately. All three forecasts must be
fresh and contain 24 matching, numeric hours for tomorrow, or the live sensor
is unavailable rather than pretending the forecast is 0 kWh. The 22h snapshot
remains `unknown` until its first 22:00:30 trigger.

Before using this for night charging, compare several dated snapshots against
`sensor.pv_energy_daily` near the end of the corresponding day and check the
overall bias. The actual meter currently combines inverter AC power with
SolarFlow PV input, so account for that measurement difference when tuning.

## Helpers

- `helpers/input_number.yaml` — `solarflow_discharge_last` /
  `solarflow_charge_last` (last commanded total watts), `solarflow_soc_discharge_min`
  / `solarflow_soc_charge_max` (SoC floor/cap, managed by auto 14),
  `solarflow_daily_consumption_kwh` (manual fallback for the night target SoC
  when weather data is unavailable), plus four PV array power overrides above.
  `solarflow_min_delta`, `solarflow_deadband`, `solarflow_evening_soc_min`,
  `solarflow_low_pv_soc_limit` and `solarflow_pv_threshold_kwh` are defined
  but currently unused (auto 11 hard-codes its own `min_delta` of 30 W).
- `helpers/input_boolean.yaml` — night-plan / grid-zero override toggles,
  `solarflow_use_ac_power_feedback` (opt-in measured AC discharge feedback;
  off at restart), `gate_sentinel`, `ev_charge_enable`.
- `helpers/input_text.yaml` — `zendure_last_full_date`,
  `zendure_last_deep_discharge_date` (the first is read/written by auto 14;
  the second is currently unused), and `solarflow_grid_control_state` (restored
  command/reversal timing; leave this managed by automation 11).

The grid-zero controller uses quick same-mode reductions, fresh-data command
pacing and fast (~3–4 s) mode changes that only happen at confirmed zero
power, so an overshoot can never flip charge/discharge (stricter thresholds
apply only within 60 s of a previous flip). Restart Home Assistant when deploying its new YAML
helpers; initially leave measured AC feedback off until telemetry is verified.

## Prerequisites

- A running Home Assistant instance.
- Two Zendure SolarFlow 800 Pro units reachable via their local REST API
  (`http://<ip>/properties/report`).
- A Shelly Pro 3EM (or similar) publishing phase‑A power over MQTT.
- Microinverter/Solax PV sensors and 4 PV forecast sensors
  (`sensor.energy_production_today[_2/_3/_4]`) for the aggregation templates.
- An EV charger/EVSE integrated into Home Assistant (e.g. via Tuya) exposing
  `switch.ev_charger`, `sensor.ev_charger_status`, and
  `number.ev_charger_charging_current`. Template binary sensors derive
  connectivity and fault state from `sensor.ev_charger_status`.
- A Blink alarm panel (`alarm_control_panel.blink_queijas_home`) and the
  AsusRouter integration (`device_tracker.honor_2`,
  `device_tracker.sonia_s_a56_2`) for the gate sentinel automation.
- ZHA-integrated Zigbee sensors matching the entity list in
  `40_zigbee-status.yaml`.
- The `notify.mobile_app_v5` mobile app service, used by nearly every
  notification in this repo.
