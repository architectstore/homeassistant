"""Master idle priority, recovery and real template regression tests."""

from pathlib import Path
from types import SimpleNamespace
import unittest

import yaml
from jinja2.nativetypes import NativeEnvironment


CONFIG = Path(__file__).resolve().parents[1] / "config"
AUTOMATIONS = CONFIG / "automations"
IDLE_ENTITY = "input_boolean.solarflow_force_idle"
IDLE = yaml.safe_load((AUTOMATIONS / "10_solarflow_force-idle.yaml").read_text())[0]
VARIABLES = IDLE["action"][0]["variables"]
CONTROLLERS = {
    automation["id"]: automation
    for path in AUTOMATIONS.glob("*.yaml")
    for automation in yaml.safe_load(path.read_text())
    if automation.get("id") in VARIABLES["controller_ids"]
}


class ForceIdleTests(unittest.TestCase):
    def render(self, template, values=None, **variables):
        values = values or {}
        env = NativeEnvironment()
        env.globals.update(
            states=lambda entity: values.get(entity, "unknown"),
            has_value=lambda entity: values.get(entity, "unknown") not in ("unknown", "unavailable"),
        )
        env.tests["has_value"] = env.globals["has_value"]
        env.filters["states"] = env.globals["states"]
        return env.from_string(template).render(**variables)

    def test_all_solarflow_controls_are_blocked_by_master_idle(self):
        self.assertEqual(len(CONTROLLERS), 8)
        for controller in CONTROLLERS.values():
            with self.subTest(controller=controller["id"]):
                guards = [c for c in controller["condition"] if c.get("entity_id") == IDLE_ENTITY]
                self.assertEqual(guards, [{"condition": "state", "entity_id": IDLE_ENTITY, "state": "off"}])

    def test_every_inverter_writer_is_guarded(self):
        for path in AUTOMATIONS.glob("*.yaml"):
            for automation in yaml.safe_load(path.read_text()):
                actions = yaml.safe_dump(automation.get("action", []))
                if "number.solarflow_800_pro" in actions and "number.set_value" in actions:
                    self.assertIn(automation.get("id"), set(CONTROLLERS) | {IDLE["id"]})

    def test_toggle_restores_and_is_monitored(self):
        helper = yaml.safe_load((CONFIG / "helpers/input_boolean.yaml").read_text())["solarflow_force_idle"]
        self.assertNotIn("initial", helper)
        watch = yaml.safe_load((AUTOMATIONS / "60_entity-dependency-watch.yaml").read_text())[0]
        state_trigger = next(t for t in watch["trigger"] if t["platform"] == "state")
        for inventory in (watch["variables"]["watched_entity_ids"],
                          watch["variables"]["availability_entity_ids"], state_trigger["entity_id"]):
            self.assertIn(IDLE_ENTITY, inventory)

    def test_enabled_and_startup_always_zero_even_without_telemetry(self):
        for trigger in ("enabled", "startup"):
            self.assertTrue(self.render(VARIABLES["needs_idle"],
                                        trigger=SimpleNamespace(id=trigger),
                                        limit_entities=VARIABLES["limit_entities"]))

    def test_changed_limits_and_stale_helpers_require_idle(self):
        entities = VARIABLES["limit_entities"] + ["input_number.solarflow_charge_last",
                                                 "input_number.solarflow_discharge_last"]
        for entity in entities:
            with self.subTest(entity=entity):
                self.assertTrue(self.render(VARIABLES["needs_idle"], {entity: "1000"},
                                            trigger=SimpleNamespace(id="limit_changed"),
                                            limit_entities=VARIABLES["limit_entities"]))
        self.assertFalse(self.render(VARIABLES["needs_idle"], dict.fromkeys(entities, "0"),
                                     trigger=SimpleNamespace(id="recheck"),
                                     limit_entities=VARIABLES["limit_entities"]))

    def test_enabled_controller_resolution_preserves_disabled_and_unrelated(self):
        env = NativeEnvironment()
        env.globals["states"] = SimpleNamespace(automation=[
            SimpleNamespace(entity_id="automation.renamed", state="on",
                            attributes={"id": VARIABLES["controller_ids"][0]}),
            SimpleNamespace(entity_id="automation.disabled", state="off",
                            attributes={"id": VARIABLES["controller_ids"][1]}),
            SimpleNamespace(entity_id="automation.other", state="on", attributes={"id": "other"}),
            SimpleNamespace(entity_id="automation.no_id", state="on", attributes={}),
        ])
        result = env.from_string(VARIABLES["enabled_controllers"]).render(
            controller_ids=VARIABLES["controller_ids"])
        self.assertEqual(result, ["automation.renamed"])

    def test_running_actions_are_cancelled_before_independent_zero_writes(self):
        cancellation = IDLE["action"][2]["then"]
        self.assertEqual(cancellation[0]["service"], "automation.turn_off")
        self.assertEqual(cancellation[0]["data"], {"stop_actions": True})
        self.assertEqual(cancellation[1]["service"], "automation.turn_on")
        zero = IDLE["action"][3]["repeat"]["sequence"][0]
        self.assertEqual(zero["service"], "number.set_value")
        self.assertEqual(zero["data"]["value"], 0)
        self.assertTrue(zero["continue_on_error"])
        self.assertEqual(len(VARIABLES["limit_entities"]), 4)
        self.assertEqual(IDLE["action"][4]["data"]["value"], 0)
        self.assertEqual(IDLE["action"][5]["data"]["value"], "0|0|0|0|0|0|0|0")

    def test_release_retriggers_normal_controllers_without_clearing_intent(self):
        for controller_id in ("solarflow_day_grid_zero_step_100w", "solarflow_night_charge_low_pv_forecast",
                              "solarflow_emergency_charge", "battery_health_management",
                              "solarflow_overnight_discharge_plan"):
            triggers = CONTROLLERS[controller_id]["trigger"]
            self.assertTrue(any(t.get("platform") == "state" and
                                IDLE_ENTITY in ([t["entity_id"]] if isinstance(t["entity_id"], str)
                                                else t["entity_id"])
                                for t in triggers))
        actions = yaml.safe_dump(IDLE["action"])
        self.assertNotIn("input_boolean.turn_off", actions)
        self.assertNotIn("select.select_option", actions)


if __name__ == "__main__":
    unittest.main()
