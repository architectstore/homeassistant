"""Grid-import protection: automation 15 (charge shed) and the immediate
back-off in automations 12/13. Renders the real YAML templates; no live HA.

Run: python -m unittest discover -s tests
"""

from ast import literal_eval
from pathlib import Path
from types import SimpleNamespace
import unittest

import yaml
from jinja2.nativetypes import NativeEnvironment

AUTOMATIONS = Path(__file__).resolve().parents[1] / "config" / "automations"
GUARD = yaml.safe_load((AUTOMATIONS / "15_solarflow_grid-breaker-guard.yaml").read_text())[0]
NIGHT = yaml.safe_load((AUTOMATIONS / "12_solarflow_night-charge-weather.yaml").read_text())[0]
EMERGENCY = yaml.safe_load((AUTOMATIONS / "13_solarflow_emergency-charge.yaml").read_text())[0]


class Env:
    def __init__(self, values):
        self.values = values
        self.env = NativeEnvironment()
        self.env.globals.update(
            states=lambda e: self.values.get(e, "unknown"),
            has_value=lambda e: self.values.get(e, "unknown") not in ("unknown", "unavailable"),
            is_state=lambda e, v: self.values.get(e) == v,
        )
        self.env.filters["has_value"] = self.env.globals["has_value"]
        self.env.tests["has_value"] = self.env.globals["has_value"]

    def render(self, template, variables):
        if not isinstance(template, str):
            return template
        result = self.env.from_string(template).render(**variables)
        if isinstance(result, str):
            result = result.strip()
            try:
                return literal_eval(result)
            except (ValueError, SyntaxError):
                return result
        return result


def values(raw, smoothed, in1, in2):
    return {
        "sensor.shelly_phase_a_power": str(raw),
        "sensor.shelly_phase_a_power_smoothed": str(smoothed),
        "number.solarflow_800_pro_input_limit": str(in1),
        "number.solarflow_800_pro_2_input_limit": str(in2),
        "input_boolean.solarflow_force_idle": "off",
    }


class BreakerGuardTests(unittest.TestCase):
    def guard(self, raw, smoothed, in1, in2, trigger="overload"):
        env = Env(values(raw, smoothed, in1, in2))
        v = {"trigger": SimpleNamespace(id=trigger)}
        allowed = all(env.values.get(c["entity_id"]) == c["state"]
                      if c["condition"] == "state" else env.render(c["value_template"], v)
                      for c in GUARD["condition"])
        if not allowed:
            return None
        for name, template in GUARD["action"][0]["variables"].items():
            v[name] = env.render(template, v)
        return v

    def test_triggers_on_raw_reading_quickly(self):
        trig = next(t for t in GUARD["trigger"] if t["id"] == "overload")
        self.assertEqual(trig["entity_id"], "sensor.shelly_phase_a_power")
        self.assertEqual(trig["above"], 4400)
        self.assertEqual(trig["for"], "00:00:03")

    def test_sheds_only_the_excess_back_to_4100(self):
        v = self.guard(raw=4700 - 200, smoothed=4300, in1=1000, in2=1000)  # 4500 W
        self.assertEqual(v["new_total"], 1600)                            # 400 W shed
        self.assertEqual((v["c1"], v["c2"]), (800, 800))

    def test_above_contract_cuts_charging_to_zero(self):
        v = self.guard(raw=4650, smoothed=4500, in1=1000, in2=1000)
        self.assertEqual((v["c1"], v["c2"]), (0, 0))

    def test_excess_larger_than_charge_cuts_to_zero(self):
        v = self.guard(raw=4550, smoothed=4500, in1=200, in2=200)
        self.assertEqual(v["c1"] + v["c2"], 0)

    def test_keeps_each_battery_share(self):
        v = self.guard(raw=4500, smoothed=4400, in1=1000, in2=0)
        self.assertEqual((v["c1"], v["c2"]), (600, 0))

    def test_does_nothing_when_not_charging_or_below_threshold(self):
        self.assertIsNone(self.guard(raw=5200, smoothed=5000, in1=0, in2=0))
        self.assertIsNone(self.guard(raw=4300, smoothed=4300, in1=1000, in2=1000))

    def test_recheck_ignores_single_spike_but_follows_sustained_overload(self):
        self.assertIsNone(self.guard(raw=4500, smoothed=3800, in1=800, in2=800, trigger="recheck"))
        self.assertIsNotNone(self.guard(raw=4500, smoothed=4300, in1=800, in2=800, trigger="recheck"))


class HeadroomBackoffTests(unittest.TestCase):
    """12/13 must cut straight to the allowed headroom when over the ceiling,
    and use the higher of raw/smoothed so a fresh spike is not under-read."""

    def charge_vars(self, automation, raw, smoothed, last_charge):
        env = Env(values(raw, smoothed, 1000, 1000))
        env.values["input_number.solarflow_charge_last"] = str(last_charge)
        block = next(a for a in automation["action"] if "variables" in a)["variables"]
        v = {}
        wanted = ("grid_ceiling", "max_total_charge", "max_per_device", "ramp_up_step",
                  "ramp_down_step", "last_charge", "grid", "grid_valid", "grid_headroom",
                  "desired_total", "target_total")
        v["n_want"] = 2
        for name in wanted:
            v[name] = env.render(block[name], v)
        return v

    def test_overload_trigger_uses_raw_sensor(self):
        for automation in (NIGHT, EMERGENCY):
            trig = next(t for t in automation["trigger"] if t.get("id") == "overload")
            self.assertEqual(trig["entity_id"], "sensor.shelly_phase_a_power")

    def test_over_ceiling_cuts_to_headroom_in_one_step(self):
        for automation in (NIGHT, EMERGENCY):
            with self.subTest(automation=automation["id"]):
                # 2000 W charging, a 1800 W kettle pushes import to 5300 W
                v = self.charge_vars(automation, raw=5300, smoothed=4200, last_charge=2000)
                self.assertEqual(v["grid"], 5300)          # raw, not the lagging average
                self.assertEqual(v["target_total"], 800)   # 2000 - (5300 - 4100), not 1000

    def test_under_ceiling_still_ramps_up_gradually(self):
        v = self.charge_vars(NIGHT, raw=2000, smoothed=2000, last_charge=1000)
        self.assertEqual(v["target_total"], 1500)


if __name__ == "__main__":
    unittest.main()
