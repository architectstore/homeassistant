"""Regression tests for dated Open-Meteo snapshot-based battery planning."""

from ast import literal_eval
from datetime import datetime, timedelta
from pathlib import Path
import unittest

import yaml
from jinja2.nativetypes import NativeEnvironment


CONFIG = Path(__file__).resolve().parents[1] / "config"
SENSORS = yaml.safe_load((CONFIG / "templates/15_solarflow_plan.yaml").read_text())[0]["sensor"]
PV = next(s for s in SENSORS if s["unique_id"] == "solarflow_planning_pv_forecast")
TARGET = next(s for s in SENSORS if s["unique_id"] == "solarflow_night_target_soc")
CONSUMPTION = next(s for s in SENSORS if s["unique_id"] == "solarflow_planned_high_tariff_consumption_kwh")
SNAPSHOT = "sensor.open_meteo_pv_forecast_22h_snapshot"
PLANNING = "sensor.solarflow_planning_pv_forecast"


class OpenMeteoPlanningTests(unittest.TestCase):
    def setup_scenario(self, now, date, pv="4.3"):
        self.values = {
            SNAPSHOT: pv, PLANNING: pv,
            "sensor.solarflow_planned_high_tariff_consumption": "6",
            "input_number.solarflow_soc_discharge_min": "25",
            "input_number.solarflow_soc_charge_max": "90",
            # Conflicting old forecasts must not influence the decision.
            "sensor.solar_production_estimate_today_live_total": "99",
            "sensor.solar_production_estimate_tomorrow_total": "99",
        }
        self.env = NativeEnvironment()
        self.env.globals.update(
            now=lambda: now,
            timedelta=timedelta,
            states=lambda entity: self.values.get(entity, "unknown"),
            state_attr=lambda entity, attr: date if entity == SNAPSHOT else None,
            is_number=lambda value: self.is_number(value),
            has_value=lambda entity: self.is_number(self.values.get(entity)),
        )

    @staticmethod
    def is_number(value):
        try:
            return float(value) == float(value)
        except (TypeError, ValueError):
            return False

    def render(self, template, **variables):
        result = self.env.from_string(template).render(**variables)
        if isinstance(result, str):
            result = result.strip()
            try:
                return literal_eval(result)
            except (ValueError, SyntaxError):
                pass
        return result

    def test_consumption_temperature_bands_for_same_planning_day(self):
        for hour, weather_entity in ((22, "sensor.tomorrow_weather_forecast"),
                                     (7, "sensor.today_weather_forecast")):
            for temperature, expected in ((18, 6), (20, 6), (17.99, 10), (16, 10),
                                          (15.99, 13), (14, 13), (13.99, 15),
                                          (13, 15), (12.99, 17), (0, 17)):
                with self.subTest(hour=hour, temperature=temperature):
                    self.setup_scenario(datetime(2026, 12, 20, hour), "2026-12-20")
                    self.env.globals["state_attr"] = lambda entity, attr: (
                        temperature if entity == weather_entity and attr == "temperature" else None)
                    self.assertTrue(self.render(CONSUMPTION["availability"]))
                    self.assertEqual(self.render(CONSUMPTION["state"]), expected)

    def test_consumption_keeps_manual_fallback_without_weather(self):
        self.setup_scenario(datetime(2026, 12, 20, 22), "2026-12-21")
        self.values["input_number.solarflow_daily_consumption_kwh"] = "8.5"
        self.assertTrue(self.render(CONSUMPTION["availability"]))
        self.assertEqual(self.render(CONSUMPTION["state"]), 8.5)

    def test_new_snapshot_is_valid_at_night_and_through_following_day(self):
        for now in (datetime(2026, 12, 19, 22, 0, 30),
                    datetime(2026, 12, 20, 0), datetime(2026, 12, 20, 7),
                    datetime(2026, 12, 20, 21, 59)):
            with self.subTest(now=now):
                self.setup_scenario(now, "2026-12-20")
                self.assertTrue(self.render(PV["availability"]))
                self.assertEqual(self.render(PV["state"]), 4.3)
                self.assertEqual(self.render(TARGET["state"]), 47)

    def test_old_snapshot_is_rejected_before_new_capture_at_22h(self):
        self.setup_scenario(datetime(2026, 12, 20, 22), "2026-12-20")
        self.assertFalse(self.render(PV["availability"]))

    def test_missing_snapshot_or_date_prevents_planning(self):
        for value, day in (("unavailable", "2026-12-20"), ("4.3", None)):
            self.setup_scenario(datetime(2026, 12, 19, 22, 1), day, value)
            self.assertFalse(self.render(PV["availability"]))
        self.values[PLANNING] = "unavailable"
        self.assertFalse(self.render(TARGET["availability"]))

    def test_actual_snapshot_value_is_used_without_bands_and_soc_limits_remain(self):
        for pv, target in (("0", 77), ("4.3", 47), ("5", 42), ("6", 35),
                           ("7", 28), ("8", 25), ("30", 25)):
            with self.subTest(pv=pv):
                self.setup_scenario(datetime(2026, 12, 19, 22, 1), "2026-12-20", pv)
                self.assertEqual(self.render(TARGET["state"]), target)
        self.values["sensor.solarflow_planned_high_tariff_consumption"] = "20"
        self.values[PLANNING] = "0"
        self.assertEqual(self.render(TARGET["state"]), 90)

    def test_open_meteo_target_drives_existing_night_charge_rule(self):
        self.setup_scenario(datetime(2026, 12, 19, 22, 1), "2026-12-20")
        night = yaml.safe_load((CONFIG / "automations/12_solarflow_night-charge-weather.yaml").read_text())[0]
        variables = next(a["variables"] for a in night["action"] if "variables" in a)
        self.assertTrue(self.render(variables["want_1"], owner=True,
                                   decision_pending=True, planned=False, low_pv_day=True,
                                    target_ok=True, avail_1=True, soc_1=35,
                                   target_soc=self.render(TARGET["state"]), start_hysteresis=8))

    def test_alert_scenario_counts_eighty_percent_of_pv(self):
        self.setup_scenario(datetime(2026, 12, 20, 22, 1), "2026-12-21", "8.2")
        self.values["sensor.solarflow_planned_high_tariff_consumption"] = "15"
        self.values["input_number.solarflow_soc_charge_max"] = "100"
        target = self.render(TARGET["state"])
        self.assertEqual(target, 98)
        night = yaml.safe_load((CONFIG / "automations/12_solarflow_night-charge-weather.yaml").read_text())[1]
        variables = night["action"][0]["variables"]
        self.assertEqual(self.render(variables["estimated_charge_kwh"], target_soc=target,
                                     soc_1=75, soc_2=68, avail_1=True, avail_2=True), 3.05)
        self.values["input_number.solarflow_soc_charge_max"] = "90"
        self.assertEqual(self.render(TARGET["state"]), 90)

    def test_night_charge_rejects_old_snapshot_or_target_at_22h(self):
        self.setup_scenario(datetime(2026, 12, 19, 22), "2026-12-20")
        night = yaml.safe_load((CONFIG / "automations/12_solarflow_night-charge-weather.yaml").read_text())[0]
        variables = next(a["variables"] for a in night["action"] if "variables" in a)
        self.values["sensor.solarflow_night_target_soc"] = "55"
        for snapshot_date, target_date, valid in (
                ("2026-12-19", "2026-12-19", False),
                ("2026-12-20", "2026-12-19", False),
                ("2026-12-19", "2026-12-20", False),
                ("2026-12-20", "2026-12-20", True)):
            with self.subTest(snapshot=snapshot_date, target=target_date):
                self.env.globals["state_attr"] = lambda entity, attr: (
                    snapshot_date if entity == SNAPSHOT else target_date)
                self.assertEqual(self.render(variables["target_ok"], t="22:00"), valid)
        self.values[SNAPSHOT] = "unavailable"
        self.assertFalse(self.render(variables["target_ok"], t="22:00"))

    def test_night_charge_date_guard_keeps_same_snapshot_after_midnight(self):
        self.setup_scenario(datetime(2026, 12, 20, 7), "2026-12-20")
        self.values["sensor.solarflow_night_target_soc"] = "55"
        self.env.globals["state_attr"] = lambda entity, attr: "2026-12-20"
        night = yaml.safe_load((CONFIG / "automations/12_solarflow_night-charge-weather.yaml").read_text())[0]
        variables = next(a["variables"] for a in night["action"] if "variables" in a)
        self.assertTrue(self.render(variables["target_ok"], t="07:00"))

    def test_new_dependencies_are_monitored_in_all_inventories(self):
        watch = yaml.safe_load((CONFIG / "automations/60_entity-dependency-watch.yaml").read_text())[0]
        state_trigger = next(t for t in watch["trigger"] if t["platform"] == "state")
        for inventory in (watch["variables"]["watched_entity_ids"],
                          watch["variables"]["availability_entity_ids"],
                          state_trigger["entity_id"]):
            self.assertIn(SNAPSHOT, inventory)
            self.assertIn(PLANNING, inventory)
            self.assertIn("input_boolean.solarflow_use_ac_power_feedback", inventory)
            self.assertIn("input_text.solarflow_grid_control_state", inventory)

    def test_all_pv_policies_use_same_snapshot_and_allow_capture_handoff(self):
        day = (CONFIG / "automations/11_solarflow_day-grid-zero.yaml").read_text()
        overnight = yaml.safe_load((CONFIG / "automations/18_solarflow_overnight-discharge-plan.yaml").read_text())[0]
        sequence = overnight["action"][1]["choose"][1]["sequence"]
        self.assertEqual(sequence[1]["delay"], "00:00:40")
        self.assertEqual(sequence[2]["variables"]["pv_entity"], PLANNING)
        self.assertIn(PLANNING, day)
        self.assertNotIn("sensor.solar_production_estimate_tomorrow_total", day)


if __name__ == "__main__":
    unittest.main()
