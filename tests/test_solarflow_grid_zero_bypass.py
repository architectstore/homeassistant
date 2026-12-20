"""Regression tests for the manual takeover of an active night charge.

Run with: python -m unittest discover -s tests
Requires PyYAML and Jinja2. These exercise the actual automation templates,
not a live Home Assistant instance or inverter.
"""

from ast import literal_eval
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import unittest

import yaml
from jinja2.nativetypes import NativeEnvironment


AUTOMATIONS = Path(__file__).resolve().parents[1] / "config" / "automations"
DAY = yaml.safe_load((AUTOMATIONS / "11_solarflow_day-grid-zero.yaml").read_text())[0]
NIGHT = yaml.safe_load((AUTOMATIONS / "12_solarflow_night-charge-weather.yaml").read_text())[0]
BYPASS = "input_boolean.solarflow_grid_zero_bypass"
PLAN = "input_boolean.solarflow_night_charge_planned"


class GridZeroBypassTests(unittest.TestCase):
    def setup_scenario(self, hour=1, minute=0, bypass=True, soc=50, helper_charge=2000):
        self.now = datetime(2026, 12, 19, hour, minute)
        self.values = {
            BYPASS: "on" if bypass else "off",
            PLAN: "on",
            "input_boolean.solarflow_emergency_charge": "off",
            "input_boolean.solarflow_force_idle": "off",
            "input_boolean.solarflow_overnight_discharge_planned": "off",
            "sensor.shelly_phase_a_power": "2300",
            "input_number.solarflow_charge_last": str(helper_charge),
            "input_number.solarflow_discharge_last": "0",
            "input_number.solarflow_soc_discharge_min": "25",
            "input_number.solarflow_soc_charge_max": "90",
            "sensor.solarflow_planning_pv_forecast": "2",
            "input_text.solarflow_grid_control_state": "{}",
            "input_boolean.solarflow_use_ac_power_feedback": "off",
        }
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            self.values[f"sensor.{device}_electric_level"] = str(soc)
            self.values[f"number.{device}_input_limit"] = "1000"
            self.values[f"number.{device}_output_limit"] = "0"
            self.values[f"select.{device}_ac_mode"] = "input"

        class States:
            def __call__(_, entity):
                return self.values.get(entity, "unknown")

            def __getitem__(_, entity):
                return self.reports.get(entity)

        states = States()
        # The previous charge command is only one second old: not settled.
        states.input_number = SimpleNamespace(**{
            name: SimpleNamespace(last_changed=self.now - timedelta(seconds=1))
            for name in ("solarflow_charge_last", "solarflow_discharge_last")
        })
        states.sensor = SimpleNamespace(shelly_phase_a_power=SimpleNamespace(
            last_reported=self.now - timedelta(milliseconds=100)))
        states.select = SimpleNamespace(**{
            f"{device}_ac_mode": SimpleNamespace(last_changed=self.now - timedelta(seconds=60))
            for device in ("solarflow_800_pro", "solarflow_800_pro_2")
        })
        self.reports = {}
        self.states = states
        self.env = NativeEnvironment()
        self.env.globals.update(
            states=states,
            is_state=lambda entity, value: states(entity) == value,
            has_value=lambda entity: states(entity) not in ("unknown", "unavailable"),
            state_attr=lambda entity, attr: -10 if entity == "sun.sun" else None,
            now=lambda: self.now,
            as_timestamp=lambda value: value.timestamp(),
        )

    def render(self, value, variables=None):
        if not isinstance(value, str):
            return value
        result = self.env.from_string(value).render(**(variables or {}))
        # Home Assistant strips rendered whitespace before parsing native values.
        if isinstance(result, str):
            result = result.strip()
            try:
                return literal_eval(result)
            except (ValueError, SyntaxError):
                pass
        return result

    def day_variables(self):
        variables = {"trigger": SimpleNamespace(id=getattr(self, "trigger_id", "overnight_plan_update"))}
        for name, value in DAY["action"][0]["variables"].items():
            variables[name] = self.render(value, variables)
        return variables

    def test_takeover_after_charge_started_at_all_night_time_edges(self):
        for hour, minute in ((22, 30), (1, 0), (7, 30), (8, 0), (9, 0)):
            with self.subTest(hour=hour, minute=minute):
                self.setup_scenario(hour, minute)
                variables = self.day_variables()
                for condition in DAY["condition"]:
                    if condition["condition"] == "template":
                        self.assertTrue(self.render(condition["value_template"], variables))
                self.assertFalse(variables["settled"])
                self.assertTrue(variables["charge_cutoff_pending"])
                self.assertTrue(variables["act"])
                self.assertEqual((variables["c1"], variables["c2"]), (0, 0))

    def test_device_charge_is_stopped_even_when_helpers_were_reset(self):
        self.setup_scenario(helper_charge=0)
        variables = self.day_variables()
        self.assertTrue(variables["charge_cutoff_pending"])
        self.assertTrue(variables["act"])
        self.assertEqual(variables["ch_total"], 0)

    def test_bypass_ignores_forecast_hold_but_keeps_configured_soc_floor(self):
        self.setup_scenario(hour=23, soc=35)
        self.values["input_boolean.solarflow_overnight_discharge_planned"] = "on"
        variables = self.day_variables()
        self.assertFalse(variables["evening_hold"])
        self.assertFalse(variables["overnight_discharge_planned"])
        self.assertFalse(variables["floor_1"])
        self.values["sensor.solarflow_800_pro_electric_level"] = "25"
        self.assertTrue(self.day_variables()["floor_1"])

    def test_without_bypass_night_plan_still_blocks_grid_zero(self):
        self.setup_scenario(bypass=False)
        self.assertFalse(self.render(DAY["condition"][3]["value_template"]))
        self.setup_scenario(hour=23, bypass=False, soc=35)
        self.assertTrue(self.day_variables()["evening_hold"])

    def test_night_override_cancels_latch_before_data_checks_without_limit_writes(self):
        self.setup_scenario()
        # The first action must handle bypass even if all battery data is offline.
        first = NIGHT["action"][0]
        self.assertEqual(first["if"][0], {
            "condition": "state", "entity_id": BYPASS, "state": "on",
        })
        self.assertEqual(first["then"][0]["if"][0]["entity_id"], PLAN)
        self.assertEqual(first["then"][0]["then"], [{
            "service": "input_boolean.turn_off", "target": {"entity_id": PLAN},
        }])
        self.assertIn("stop", first["then"][1])
        self.assertEqual(NIGHT["action"][1]["condition"], "template")
        self.assertEqual(len(NIGHT["condition"]), 2)  # Emergency and master idle.


if __name__ == "__main__":
    unittest.main()
