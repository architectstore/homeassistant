# Open-Meteo PV forecast setup

This guide explains how to configure [`config/templates/19_open_meteo_pv.yaml`](config/templates/19_open_meteo_pv.yaml), how its dated snapshot is created, and which sensors a battery planner can use.

## How the forecast reaches the battery system

```text
Open-Meteo hourly radiation + Home Assistant location
                    ↓
sensor.open_meteo_pv_forecast_tomorrow
                    ↓ at 22:00:30
sensor.open_meteo_pv_forecast_22h_snapshot
                    ↓
battery planning logic
```

### 1. Live PV estimate

The template creates `sensor.open_meteo_pv_forecast_tomorrow`, an estimate of tomorrow's total PV production in **kWh**.

It reads three hourly Open-Meteo radiation forecasts:

- `sensor.garden_open_meteo_shortwave_radiation_hourly` — global horizontal radiation
- `sensor.garden_open_meteo_diffuse_radiation_hourly` — diffuse radiation
- `sensor.garden_open_meteo_direct_radiation_hourly` — direct radiation on the horizontal plane

The template uses the latitude and longitude of `zone.home`. It calculates the sun's position during each hour, estimates the radiation received by each configured panel orientation, applies the array capacities and a performance factor, and sums the hourly energy estimates. It assumes flat, south, east, and west groups, with 15° tilt for flat panels and 30° tilt for east/west panels. Its loss/performance factor is `0.82`.

The template only reports a valid estimate when the location coordinates are available, all three forecast sensors have recent data, and each sensor has a complete, matching set of 24 numeric hourly forecast entries for tomorrow. If any of those checks fail, the estimate is unavailable.

### 2. How the snapshot is taken

At **22:00:30** Home Assistant time, a second template sensor copies the current live estimate into `sensor.open_meteo_pv_forecast_22h_snapshot`.

It only takes a valid snapshot when the live estimate is available and its `forecast_date` is tomorrow's date. The snapshot records:

- the estimated production in kWh
- `forecast_for`, the date the estimate applies to
- `captured_at`, when it was saved
- `forecast_source`, which points to the live estimate

The snapshot stays fixed through the following day and is refreshed at the next nightly capture. This gives the battery planner one stable, dated forecast for its decision instead of a value that can shift as the weather forecast changes. If Home Assistant misses the capture, or the live forecast is invalid or for the wrong date, the snapshot may be unavailable. Battery planning should check that the sensor has a value and that `forecast_for` matches the day being planned.

### 3. Configure the panel groups

The template supports four groups: **flat, south, east, and west**. For each group, enter the combined capacity of all arrays facing that direction.

The four Home Assistant helpers are defined in [`config/helpers/input_number.yaml`](config/helpers/input_number.yaml). Enter each capacity in watts; for example, `2400` means 2.4 kWp. A helper value of `0` tells the template to use its built-in default:

| Group | Built-in capacity |
| --- | ---: |
| Flat | 1600 W |
| South | 900 W |
| East | 1900 W |
| West | 1900 W |

Alternatively, change the defaults in the template. The same defaults appear in the calculation and in the capacity attributes, so update both places if editing the file.

If the arrays have substantially different tilts, or face a direction other than those four, the orientation calculation may need changes too. Changing capacity alone will not account for a new orientation.

### 4. Add, remove, or change panel groups and orientations

The four groups are built into the template; they are not discovered automatically. Each group has a capacity input and a radiation calculation. Adding a group means adding both parts. A group can represent all arrays that share a similar direction and tilt; arrays with meaningfully different orientations should be modelled separately if the forecast needs to distinguish their output.

**To add an orientation:**

1. Add an `input_number` helper for the new group's capacity in watts in [`config/helpers/input_number.yaml`](config/helpers/input_number.yaml). Follow the existing `pv_*_power_override_w` pattern, including a zero default/override convention if desired.
2. In `19_open_meteo_pv.yaml`, read the new helper and define the group's installed-capacity fallback, as the existing `flat_kwp`, `south_kwp`, `east_kwp`, and `west_kwp` values do.
3. Add a plane-of-array radiation calculation for the new tilt and compass direction. The current south/east/west formulas use different projections of the sun vector; changing only the capacity or copying one of those groups does not model a different azimuth correctly.
4. Include the new capacity multiplied by its estimated radiation in the hourly energy sum. Also add it to the `capacity_kwp` attribute and expose a corresponding `*_power_w` attribute, keeping their fallback values consistent with the calculation.
5. Add the helper to [`config/automations/60_entity-dependency-watch.yaml`](config/automations/60_entity-dependency-watch.yaml) where the existing PV override helpers are listed, so the repository's dependency watcher knows about it.

**To remove a group:**

- If you only want to stop using it for your installation, set its built-in installed-capacity fallback to `0` in the calculation and in the capacity/power attributes. The helper's value `0` means “use the fallback,” so setting the UI helper to `0` by itself does **not** disable a group while its fallback is positive.
- If you want to remove the group from the template entirely, remove its helper read, capacity variable, radiation calculation, contribution to the energy sum, and capacity/power attributes. Remove the helper definition and its dependency-watcher entries too if they are no longer used elsewhere.

If the group is staying but its compass direction or tilt is changing, update its radiation calculation to use that actual orientation. The existing flat, south, east, and west formulas have different assumptions, so renaming a group or changing only its capacity does not rotate the model.

### 5. Connect it to a battery planner

For a nightly battery decision, the main input is usually **`sensor.open_meteo_pv_forecast_22h_snapshot`**. Use its kWh state as the forecast energy and verify that `forecast_for` matches the day the battery plan is for.

The live sensor, **`sensor.open_meteo_pv_forecast_tomorrow`**, is useful for dashboards or a planner that intentionally wants the forecast to update during the day.

This repository's SolarFlow setup adds another layer in [`config/templates/15_solarflow_plan.yaml`](config/templates/15_solarflow_plan.yaml):

- `sensor.solarflow_planning_pv_forecast` selects the dated snapshot for the planning day.
- `sensor.solarflow_night_target_soc` turns forecast PV and expected high-tariff consumption into a target battery state of charge.

The SolarFlow automation uses that target to make its charging decisions. Its battery capacity, consumption, and SoC assumptions are specific to this setup. Another battery system should use the snapshot as its PV input and adapt the planning logic to its own battery sensors and limits.
