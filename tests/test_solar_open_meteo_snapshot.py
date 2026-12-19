"""Validate the legacy 22:00 snapshot's Open-Meteo source and date guard.

Run with: python -m unittest discover -s tests
Requires PyYAML and Jinja2.
"""

from datetime import datetime, timedelta
from pathlib import Path
import unittest

import yaml
from jinja2.nativetypes import NativeEnvironment


PATH = Path(__file__).resolve().parents[1] / "config/templates/11_solar.yaml"
SNAPSHOT = yaml.safe_load(PATH.read_text())[0]
SOURCE = "sensor.open_meteo_pv_forecast_tomorrow"


class OpenMeteoSnapshotTests(unittest.TestCase):
    def render(self, template, value="12.34", forecast_date="2026-12-20"):
        env = NativeEnvironment()
        env.globals.update(
            now=lambda: datetime(2026, 12, 19, 22),
            timedelta=timedelta,
            states=lambda entity: value if entity == SOURCE else "99",
            state_attr=lambda entity, attr: forecast_date if entity == SOURCE else None,
            is_number=lambda value: self.is_number(value),
        )
        return env.from_string(template).render()

    @staticmethod
    def is_number(value):
        try:
            return float(value) == float(value)
        except (TypeError, ValueError):
            return False

    def test_entity_is_preserved_and_capture_matches_planning_snapshot(self):
        self.assertEqual(SNAPSHOT["trigger"][0]["at"], "22:00:30")
        self.assertEqual(SNAPSHOT["sensor"][0]["unique_id"],
                         "solar_production_estimate_today_total")

    def test_reads_live_open_meteo_not_forecast_solar_or_later_snapshot(self):
        sensor = SNAPSHOT["sensor"][0]
        self.assertEqual(self.render(sensor["state"]), 12.34)
        self.assertEqual(sensor["attributes"]["forecast_source"], SOURCE)
        self.assertTrue(self.render(sensor["availability"]))

    def test_invalid_or_wrongly_dated_forecast_is_unavailable(self):
        availability = SNAPSHOT["sensor"][0]["availability"]
        for value in ("unknown", "unavailable", "not a number"):
            with self.subTest(value=value):
                self.assertFalse(self.render(availability, value=value))
        for day in (None, "2026-12-19", "2026-12-21"):
            with self.subTest(day=day):
                self.assertFalse(self.render(availability, forecast_date=day))

    def test_zero_forecast_is_valid(self):
        self.assertTrue(self.render(SNAPSHOT["sensor"][0]["availability"], value="0"))

    def test_snapshot_records_target_date(self):
        self.assertEqual(str(self.render(SNAPSHOT["sensor"][0]["attributes"]["forecast_for"])),
                         "2026-12-20")


if __name__ == "__main__":
    unittest.main()
