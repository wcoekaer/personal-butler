"""How long a drone sighting stays in the Airspace panel of the display."""

import datetime as dt
import unittest
from pathlib import Path
from types import SimpleNamespace

import hud
import jarvis

ROOT = Path(__file__).resolve().parent.parent
NOW = dt.datetime(2026, 3, 14, 9, 30)


def sighting(minutes_ago, model="DJI Mini 3"):
    at = (NOW - dt.timedelta(minutes=minutes_ago)).astimezone(dt.timezone.utc)
    return {"kind": "drone", "serial": "1581F4XFC23400D1", "model": model, "miles": 0.3, "dir": "south",
            "distance": "0.3 miles", "near": "Main St, Springfield", "at": at.isoformat()}


class DroneSightings(unittest.TestCase):
    def setUp(self):
        self.cfg = jarvis.load_config(ROOT / "config.example.yaml")
        saved = getattr(jarvis, "AIRSPACE", None)
        self.addCleanup(setattr, jarvis, "AIRSPACE", saved)

    def shown(self, *sightings):
        jarvis.AIRSPACE = SimpleNamespace(sensor_state="online", sightings=list(sightings))
        return hud.build_status(jarvis, self.cfg, NOW)["airspace"]["drones"]

    def test_yesterdays_drone_is_no_longer_shown(self):
        self.assertEqual(self.shown(sighting(17.5 * 60)), [])

    def test_sighting_is_shown_for_thirty_minutes(self):
        drones = self.shown(sighting(45, "Autel Evo"), sighting(29))
        self.assertEqual([d["model"] for d in drones], ["DJI Mini 3"])
        self.assertEqual((drones[0]["at"], drones[0]["distance"], drones[0]["dir"]), ("9:01 AM", "0.3 miles", "south"))

    def test_how_long_is_configurable(self):
        self.cfg["airspace"]["display_minutes"] = 5
        self.assertEqual(self.shown(sighting(10)), [])
        self.assertEqual(len(self.shown(sighting(4))), 1)


if __name__ == "__main__":
    unittest.main()
