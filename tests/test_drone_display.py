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


class OtherTraffic(unittest.TestCase):
    """What meets no alert rule: on the radar, in its own color."""

    def setUp(self):
        self.cfg = jarvis.load_config(ROOT / "config.example.yaml")
        self.cfg["feeds"]["low_aircraft"]["display_radius_miles"] = 8
        for name in ("AIRSPACE", "FEEDS", "SCANNER"):
            self.addCleanup(setattr, jarvis, name, getattr(jarvis, name, None))
        jarvis.AIRSPACE, jarvis.FEEDS, jarvis.SCANNER = None, {}, None

    def air(self, *nearby):
        state = {"nearby": list(nearby), "nearby_at": NOW.isoformat()}
        jarvis.FEEDS = {"low_aircraft": SimpleNamespace(interval=30, cfg=self.cfg["feeds"]["low_aircraft"], state=state, lines=lambda now: [])}
        return hud.build_status(jarvis, self.cfg, NOW)["airspace"]

    def test_radius_and_exact_direction(self):
        air = self.air({"id": "a1", "label": "N1", "miles": 7.2, "dir": "north", "deg": 11, "agl": 30000})
        self.assertEqual(air["radius"], 8)
        self.assertEqual([(n["miles"], n["deg"]) for n in air["nearby"]], [(7.2, 11)])

    def test_the_owners_drone_and_an_announced_one_are_not_repeated(self):
        self.cfg["airspace"]["ignore_serials"] = ["1668EXAMPLE0001"]
        jarvis.AIRSPACE = SimpleNamespace(sensor_state="online", sightings=[sighting(5)])
        drone = {"miles": 0.4, "dir": "south", "deg": 180, "agl": 200, "drone": True}
        air = self.air(dict(drone, id="rid-1668example0001"), dict(drone, id="rid-1581F4XFC23400D1"), dict(drone, id="rid-OTHER", miles=6.0))
        self.assertEqual([n["miles"] for n in air["nearby"]], [6.0])
        self.assertEqual(len(air["drones"]), 1)

    def test_a_drone_the_scanner_hears_beyond_the_alert_radius(self):
        jarvis.SCANNER = SimpleNamespace(hud_state=lambda: {}, connected=True, last_seen=lambda key: None, beyond=lambda: [{"id": "X1", "miles": 3.1, "dir": "west", "deg": 270, "drone": True}])
        self.assertEqual([(n["miles"], n["drone"]) for n in self.air()["nearby"]], [(3.1, True)])


if __name__ == "__main__":
    unittest.main()
