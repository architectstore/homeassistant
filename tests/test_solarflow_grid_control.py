"""Exercise the actual grid-control templates and action sequences with HA fakes.

No live inverter is contacted. Run: python -m unittest discover -s tests
"""

from datetime import timedelta
from math import exp
from types import SimpleNamespace
import unittest

import test_solarflow_grid_zero_bypass as harness


class StopRun(Exception):
    pass


class GridControlTests(unittest.TestCase):
    def scenario(self, mode="output", power=600, grid=20, age=10, feedback=False):
        self.h = harness.GridZeroBypassTests()
        self.h.setup_scenario(hour=12, helper_charge=max(-power, 0))
        self.h.trigger_id = "heartbeat"
        self.h.values[harness.PLAN] = "off"
        self.h.values["sensor.shelly_phase_a_power"] = str(grid)
        self.h.values["input_number.solarflow_discharge_last"] = str(max(power, 0))
        self.h.values["input_boolean.solarflow_use_ac_power_feedback"] = "on" if feedback else "off"
        self.h.env.globals["state_attr"] = lambda entity, attr: 20 if entity == "sun.sun" else None
        at = self.h.now - timedelta(seconds=age)
        self.h.values["input_text.solarflow_grid_control_state"] = f"{at.timestamp()}|0|0|0"
        for name in ("solarflow_charge_last", "solarflow_discharge_last"):
            getattr(self.h.states.input_number, name).last_changed = at
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            self.h.values[f"select.{device}_ac_mode"] = mode
            self.h.values[f"number.{device}_input_limit"] = str(max(-power, 0) // 2)
            self.h.values[f"number.{device}_output_limit"] = str(max(power, 0) // 2)
            self.h.values[f"sensor.{device}_output_home_power"] = str(max(power, 0) // 2)
            self.h.reports[f"sensor.{device}_output_home_power"] = SimpleNamespace(
                last_reported=self.h.now - timedelta(milliseconds=100))
        self.commands = []
        self.fail_modes = False

    def advance(self, seconds):
        self.h.now += timedelta(seconds=seconds)
        self.h.states.sensor.shelly_phase_a_power.last_reported = self.h.now - timedelta(milliseconds=100)
        for report in self.h.reports.values():
            report.last_reported = self.h.now - timedelta(milliseconds=100)

    def condition(self, condition, variables):
        if condition["condition"] == "template":
            return self.h.render(condition["value_template"], variables)
        if condition["condition"] == "state":
            return self.h.values.get(condition["entity_id"]) == condition["state"]
        raise AssertionError(condition)

    def actions(self, actions, variables):
        for action in actions:
            if "if" in action:
                branch = "then" if all(self.condition(c, variables) for c in action["if"]) else "else"
                self.actions(action.get(branch, []), variables)
            elif "choose" in action:
                for choice in action["choose"]:
                    if all(self.condition(c, variables) for c in choice["conditions"]):
                        self.actions(choice["sequence"], variables)
                        break
                else:
                    self.actions(action.get("default", []), variables)
            elif "condition" in action:
                if not self.condition(action, variables):
                    raise StopRun()
            elif "repeat" in action:
                for item in self.h.render(action["repeat"]["for_each"], variables):
                    self.actions(action["repeat"]["sequence"], dict(variables, repeat=SimpleNamespace(item=item)))
            elif "wait_template" in action:
                variables["wait"] = SimpleNamespace(
                    completed=bool(self.h.render(action["wait_template"], variables)))
            elif "stop" in action:
                raise StopRun()
            elif "service" in action:
                service = action["service"]
                if service == "system_log.write":
                    continue
                entity = self.h.render(action["target"]["entity_id"], variables)
                data = action["data"]
                value = self.h.render(data.get("value", data.get("option")), variables)
                entities = entity if isinstance(entity, list) else [entity]
                for entity in entities:
                    old = self.h.values.get(entity)
                    if not (service == "select.select_option" and self.fail_modes):
                        self.h.values[entity] = str(value)
                    if service in ("number.set_value", "select.select_option"):
                        self.commands.append((service, entity, value))
                    if service == "input_number.set_value" and str(value) != old:
                        getattr(self.h.states.input_number, entity.split(".")[1]).last_changed = self.h.now
                    if service == "select.select_option" and str(value) != old and not self.fail_modes:
                        getattr(self.h.states.select, entity.split(".")[1]).last_changed = self.h.now
            else:
                raise AssertionError(action)

    def run_controller(self):
        variables = self.h.day_variables()
        try:
            self.actions(harness.DAY["action"][1:], variables)
        except StopRun:
            pass
        return variables

    def test_large_export_quickly_reduces_discharge_without_reversal(self):
        self.scenario(power=1000, grid=-800, age=2)
        v = self.run_controller()
        self.assertFalse(v["settled"])
        self.assertTrue(v["fast_reduce"])
        self.assertEqual(v["p_target"], 180)
        self.assertTrue(self.commands)
        self.assertTrue(all(service == "number.set_value" for service, _, _ in self.commands))

    def test_large_import_quickly_reduces_charge_without_reversal(self):
        self.scenario(mode="input", power=-1800, grid=1000, age=2)
        v = self.run_controller()
        self.assertEqual(v["p_target"], -820)
        self.assertTrue(v["act"])
        self.assertTrue(all(service == "number.set_value" for service, _, _ in self.commands))

    def test_large_settled_increase_uses_larger_damped_step(self):
        self.scenario(power=0, grid=1620)
        v = self.run_controller()
        self.assertEqual(v["p_target"], 1440)
        self.assertEqual(v["step_limit"], 1600)

    def test_noisy_opposite_demand_does_not_switch_modes(self):
        self.scenario(power=0, grid=-100)
        v = self.run_controller()
        self.assertEqual(v["pending_direction"], 0)
        self.assertEqual(v["p_target"], 0)
        self.assertEqual(self.commands, [])

    def test_reversal_stops_confirms_zero_then_switches_and_applies_power_in_one_run(self):
        self.scenario(power=1000, grid=-1200, age=2)
        v = self.run_controller()
        self.assertEqual(v["p_target"], 0)
        self.assertTrue(all(value == 0 for _, _, value in self.commands))
        self.commands.clear()
        # t+2 s: zero confirmed, first trusted post-zero reading -> no command yet
        self.advance(2)
        v = self.run_controller()
        self.assertTrue(v["zero_confirmed"])
        self.assertEqual(v["pending_direction"], -1)
        self.assertFalse(v["reversal_ready"])
        self.assertEqual(self.commands, [])
        # t+4 s: demand still there and agreeing for 2 s -> mode, ack, power
        self.advance(2)
        v = self.run_controller()
        self.assertTrue(v["reversal_ready"])
        self.assertLess(v["p_target"], 0)
        services = [service for service, _, _ in self.commands]
        self.assertEqual(services[:2], ["select.select_option"] * 2)
        self.assertTrue(all(service == "number.set_value" for service in services[2:]))
        self.assertTrue(any(value > 0 for _, _, value in self.commands[2:]))
        self.assertEqual(self.h.values["input_text.solarflow_grid_control_state"].split("|")[1], "0")

    def test_inverter_still_ramping_down_is_not_mistaken_for_opposite_demand(self):
        # Overshoot: after the zero command the grid keeps moving while the
        # inverter ramps down. Readings that disagree never trigger a flip.
        self.scenario(power=0, grid=-900)
        for grid in (-900, -650, -400, -150):
            self.h.values["sensor.shelly_phase_a_power"] = str(grid)
            v = self.run_controller()
            self.assertFalse(v["reversal_ready"])
            self.advance(1)
        self.h.values["sensor.shelly_phase_a_power"] = "20"
        v = self.run_controller()
        self.assertEqual(v["pending_direction"], 0)
        self.assertEqual(self.commands, [])

    def test_short_dip_at_zero_does_not_flip_direction(self):
        # A ~2 s export dip right after stopping is real but too short to be
        # worth a relay/mode cycle: it must not switch to charging.
        self.scenario(power=0, grid=-300)
        self.run_controller()
        self.advance(1)
        self.run_controller()
        self.advance(1)
        self.h.values["sensor.shelly_phase_a_power"] = "20"
        self.run_controller()
        self.assertFalse(any(c[0] == "select.select_option" for c in self.commands))

    def test_mode_change_without_acknowledgement_writes_no_power(self):
        self.scenario(power=0, grid=-600)
        self.fail_modes = True
        self.run_controller()
        self.advance(2)
        self.run_controller()
        self.assertTrue(self.commands)
        self.assertTrue(all(service == "select.select_option" for service, _, _ in self.commands))
        self.assertEqual(self.h.values["input_text.solarflow_grid_control_state"].split("|")[-1], "1")

    def test_recent_flip_requires_larger_and_longer_demand(self):
        self.scenario(mode="input", power=0, grid=250)
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            getattr(self.h.states.select, f"{device}_ac_mode").last_changed = self.h.now - timedelta(seconds=20)
        v = self.run_controller()
        self.assertTrue(v["recent_flip"])
        self.assertEqual(v["pending_direction"], 0)   # 230 W < 300 W after a recent flip
        self.h.values["sensor.shelly_phase_a_power"] = "520"
        for _ in range(4):   # first qualifying sample + 3 s: still holding
            self.advance(1)
            self.assertFalse(self.run_controller()["reversal_ready"])
        self.advance(1)
        self.assertTrue(self.run_controller()["reversal_ready"])

    def test_follow_up_fast_reduction_is_damped_without_feedback(self):
        self.scenario(power=1200, grid=-800, age=4)
        v = self.run_controller()
        self.assertFalse(v["fast_followup"])
        self.assertEqual(v["p_target"], 380)
        # 2 s later the inverter has not finished ramping down: the same export
        # is partly old news, so only half of it is taken off.
        self.advance(2)
        self.h.values["sensor.shelly_phase_a_power"] = "-400"
        v = self.run_controller()
        self.assertTrue(v["fast_followup"])
        self.assertEqual(v["p_target"], 170)

    def test_short_opposite_demand_resets_sustained_demand_timer(self):
        self.scenario(power=0, grid=-600)
        self.run_controller()
        self.advance(2)
        self.h.values["sensor.shelly_phase_a_power"] = "20"
        self.run_controller()
        self.advance(2)
        self.h.values["sensor.shelly_phase_a_power"] = "-600"
        v = self.run_controller()
        self.assertEqual(v["pending_since"], self.h.now.timestamp())
        self.assertFalse(v["reversal_ready"])
        self.assertEqual(self.commands, [])

    def test_recent_flip_does_not_block_stopping_and_delays_flip_back(self):
        self.scenario(mode="input", power=-1800, grid=2500, age=2)
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            getattr(self.h.states.select, f"{device}_ac_mode").last_changed = self.h.now - timedelta(seconds=2)
        v = self.run_controller()
        self.assertEqual(v["p_target"], 0)
        self.assertTrue(self.commands)
        self.commands.clear()
        self.advance(4)
        self.run_controller()
        self.advance(2)
        v = self.run_controller()
        self.assertTrue(v["recent_flip"])
        self.assertFalse(v["reversal_ready"])   # 2 s < 4 s recent-flip hold
        self.assertEqual(self.commands, [])
        self.advance(2)
        self.assertTrue(self.run_controller()["reversal_ready"])

    def test_stale_grid_and_too_short_interval_do_not_repeat_normal_commands(self):
        self.scenario(power=600, grid=-600, age=1)
        self.assertFalse(self.run_controller()["act"])
        self.assertEqual(self.commands, [])
        self.scenario(power=600, grid=800)
        self.h.states.sensor.shelly_phase_a_power.last_reported = self.h.now - timedelta(seconds=6)
        self.assertFalse(self.run_controller()["act"])
        self.assertEqual(self.commands, [])

    def test_mismatch_repair_updates_timestamp_even_when_helpers_are_unchanged(self):
        self.scenario(power=600)
        self.h.values["number.solarflow_800_pro_output_limit"] = "0"
        self.run_controller()
        at = float(self.h.values["input_text.solarflow_grid_control_state"].split("|")[0])
        self.assertEqual(at, self.h.now.timestamp())
        self.commands.clear()
        self.advance(1)
        self.h.values["number.solarflow_800_pro_output_limit"] = "0"
        self.assertFalse(self.run_controller()["act"])
        self.assertEqual(self.commands, [])

    def test_unchanged_limits_and_modes_are_not_rewritten(self):
        self.scenario()
        self.assertFalse(self.run_controller()["act"])
        self.assertEqual(self.commands, [])

    def test_fresh_matching_actual_discharge_allows_early_settling(self):
        self.scenario(grid=220, age=2, feedback=True)
        v = self.run_controller()
        self.assertTrue(v["feedback_ready"])
        self.assertTrue(v["settled"])
        self.assertTrue(v["act"])
        self.assertEqual(v["p_target"], 760)

    def test_actual_discharge_replaces_requested_power_when_feedback_is_valid(self):
        self.scenario(grid=520, age=4, feedback=True)
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            self.h.values[f"sensor.{device}_output_home_power"] = "200"
        v = self.run_controller()
        self.assertTrue(v["ac_feedback_valid"])
        self.assertEqual(v["p_base"], 400)
        self.assertEqual(v["p_target"], 800)

    def test_stale_or_missing_actual_feedback_uses_conservative_fallback(self):
        for bad in ("unavailable", "-1", "10000"):
            with self.subTest(bad=bad):
                self.scenario(grid=220, age=2, feedback=True)
                self.h.values["sensor.solarflow_800_pro_output_home_power"] = bad
                v = self.run_controller()
                self.assertFalse(v["ac_feedback_valid"])
                self.assertFalse(v["settled"])
                self.assertEqual(self.commands, [])
        self.scenario(grid=220, age=2, feedback=True)
        self.h.reports["sensor.solarflow_800_pro_output_home_power"].last_reported = self.h.now - timedelta(seconds=6)
        self.assertFalse(self.run_controller()["settled"])

    def test_mode_change_is_blocked_when_measured_ac_output_has_not_stopped(self):
        self.scenario(power=0, grid=-600, feedback=True)
        self.h.values["input_text.solarflow_grid_control_state"] = (
            f"{(self.h.now - timedelta(seconds=10)).timestamp()}|-1|"
            f"{(self.h.now - timedelta(seconds=10)).timestamp()}|0")
        self.h.values["sensor.solarflow_800_pro_output_home_power"] = "200"
        v = self.run_controller()
        self.assertFalse(v["zero_confirmed"])
        self.assertEqual(self.commands, [])

    def test_unacknowledged_zero_limits_block_mode_change(self):
        self.scenario(power=0, grid=-600)
        self.h.values["number.solarflow_800_pro_output_limit"] = "10"
        self.h.values["input_text.solarflow_grid_control_state"] = (
            f"{(self.h.now - timedelta(seconds=10)).timestamp()}|-1|"
            f"{(self.h.now - timedelta(seconds=10)).timestamp()}|0")
        v = self.run_controller()
        self.assertFalse(v["zero_confirmed"])
        self.assertEqual(self.commands, [("number.set_value", "number.solarflow_800_pro_output_limit", 0)])

    def test_only_inverter_needing_mode_change_is_switched(self):
        self.scenario(power=0, grid=600)
        self.h.values["select.solarflow_800_pro_ac_mode"] = "input"
        self.run_controller()
        self.advance(2)
        self.run_controller()
        modes = [c for c in self.commands if c[0] == "select.select_option"]
        self.assertEqual(modes, [("select.select_option", "select.solarflow_800_pro_ac_mode", "output")])

    def test_ev_reservation_absorbs_small_surplus_and_steps_aside_above_reserve(self):
        self.scenario(mode="input", power=0, grid=-500)
        self.h.values.update({
            "binary_sensor.ev_charger_connectivity_2": "on",
            "input_boolean.ev_charge_enable": "on", "switch.ev_charger": "off",
        })
        self.assertEqual(self.h.day_variables()["ch_limit"], 2000)
        self.h.values["sensor.shelly_phase_a_power"] = "-2600"
        self.assertEqual(self.h.day_variables()["ch_limit"], 300)

    def test_soc_floor_stops_discharge_without_waiting_for_pacing_or_dwell(self):
        self.scenario(power=600, grid=220, age=0.2)
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            self.h.values[f"sensor.{device}_electric_level"] = "25"
        v = self.run_controller()
        self.assertTrue(v["floor_cutoff_pending"])
        self.assertEqual(v["p_target"], 0)
        self.assertEqual(len(self.commands), 2)
        self.assertTrue(all(value == 0 for _, _, value in self.commands))

    def test_full_batteries_stop_charge_immediately_even_without_bypass(self):
        self.scenario(mode="input", power=-600, grid=-620, age=0.2)
        self.h.values[harness.BYPASS] = "off"
        for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
            self.h.values[f"sensor.{device}_electric_level"] = "90"
        v = self.run_controller()
        self.assertTrue(v["charge_cutoff_pending"])
        self.assertEqual(v["p_target"], 0)
        self.assertEqual(len(self.commands), 2)
        self.assertTrue(all(value == 0 for _, _, value in self.commands))

    def test_offline_device_is_not_given_power_or_mode_commands(self):
        self.scenario(power=0, grid=1600)
        self.h.values["sensor.solarflow_800_pro_2_electric_level"] = "unavailable"
        v = self.run_controller()
        self.assertEqual(v["dis_limit"], 800)
        self.assertEqual(v["d2"], 0)
        self.assertTrue(all("solarflow_800_pro_2" not in entity for _, entity, _ in self.commands))

    def test_idle_does_not_change_the_selected_mode(self):
        self.scenario(mode="input", power=-600, grid=900, age=2)
        self.run_controller()
        self.assertEqual(self.h.values["select.solarflow_800_pro_ac_mode"], "input")
        self.assertTrue(all(service == "number.set_value" for service, _, _ in self.commands))

    def test_new_owner_is_rechecked_before_device_writes(self):
        for owner in ("input_boolean.solarflow_emergency_charge", harness.PLAN):
            with self.subTest(owner=owner):
                self.scenario(grid=600)
                self.h.values[harness.BYPASS] = "off"
                variables = self.h.day_variables()
                self.h.values[owner] = "on"
                with self.assertRaises(StopRun):
                    self.actions(harness.DAY["action"][1:], variables)
                self.assertEqual(self.commands, [])

    def test_zero_limits_are_rechecked_immediately_before_mode_command(self):
        self.scenario(power=0, grid=-600)
        self.run_controller()
        self.advance(4)
        variables = self.h.day_variables()
        self.assertTrue(variables["reversal_ready"])
        self.h.values["number.solarflow_800_pro_input_limit"] = "10"
        with self.assertRaises(StopRun):
            self.actions(harness.DAY["action"][1:], variables)
        self.assertEqual(self.commands, [])

    def test_restart_restarts_sustained_demand_timer(self):
        self.scenario(power=0, grid=-600)
        self.h.values["input_text.solarflow_grid_control_state"] = (
            f"{(self.h.now - timedelta(seconds=10)).timestamp()}|-1|"
            f"{(self.h.now - timedelta(seconds=10)).timestamp()}|0")
        self.h.trigger_id = "ha_startup"
        v = self.run_controller()
        self.assertEqual(v["pending_since"], self.h.now.timestamp())
        self.assertEqual(self.commands, [])

    def test_failed_mode_commands_are_not_retried_rapidly(self):
        self.scenario(power=0, grid=-600)
        self.fail_modes = True
        self.run_controller()
        self.advance(4)
        self.run_controller()
        self.assertEqual(len(self.commands), 2)
        self.commands.clear()
        self.advance(4)
        self.run_controller()
        self.assertEqual(self.commands, [])
        for _ in range(8):
            self.advance(2)
            self.run_controller()
        self.assertEqual(len(self.commands), 2)
        self.assertTrue(all(service == "select.select_option" for service, _, _ in self.commands))

    def test_missing_observations_reset_the_sustained_demand_timer(self):
        self.scenario(power=0, grid=-600)
        self.run_controller()
        self.advance(10)
        v = self.run_controller()
        self.assertEqual(v["pending_since"], self.h.now.timestamp())
        self.assertFalse(v["reversal_ready"])
        self.assertEqual(self.commands, [])

    def test_load_steps_with_simulated_inverter_lag_converge_without_mode_chatter(self):
        # Illustrative 1.5 s first-order AC response, not a hardware prediction.
        for feedback in (False, True):
            with self.subTest(feedback=feedback):
                self.scenario(power=0, feedback=feedback)
                actual = 0
                command = 0
                for second in range(0, 122, 2):
                    if second:
                        self.advance(2)
                        actual += (command - actual) * (1 - exp(-2 / 1.5))
                    load = 1200 if second < 24 else 400 if second < 48 else -800 if second < 80 else 200
                    grid = load - actual
                    self.h.values["sensor.shelly_phase_a_power"] = str(grid)
                    for device in ("solarflow_800_pro", "solarflow_800_pro_2"):
                        self.h.values[f"sensor.{device}_output_home_power"] = str(max(actual, 0) / 2)
                    self.run_controller()
                    command = sum(float(self.h.values[f"number.{d}_output_limit"])
                                  - float(self.h.values[f"number.{d}_input_limit"])
                                  for d in ("solarflow_800_pro", "solarflow_800_pro_2"))
                    self.assertGreaterEqual(command, -2000)
                    self.assertLessEqual(command, 1600)
                    if second in (22, 46, 78, 120):
                        self.assertLess(abs(grid), 100)
                self.assertLessEqual(sum(service == "select.select_option"
                                         for service, _, _ in self.commands), 4)


if __name__ == "__main__":
    unittest.main()
