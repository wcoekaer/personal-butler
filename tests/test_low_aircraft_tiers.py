import asyncio
import unittest

import feeds
import scenes

HOME = (37.0, -122.0)


def target(vid, miles_north, msl_ft, **kw):
    return dict({"vehicle_id": vid, "latitude": HOME[0] + miles_north / 69.0, "longitude": HOME[1],
                 "altitude_ft": msl_ft, "source_protocol": "adsb_1090", "callsign": vid}, **kw)


class LowAircraftTiers(unittest.TestCase):
    """Red tier (announced) is unchanged; a display-only orange tier lists other aircraft
    within display_radius_miles below display_max_altitude_ft_agl, never announced."""

    def poll(self, targets, **cfg):
        f = feeds.LowAircraft.__new__(feeds.LowAircraft)
        f.cfg = {"radius_miles": 2, "max_altitude_ft_agl": 1200, "home_elevation_ft": 800,
                 "display_radius_miles": 3, "display_max_altitude_ft_agl": 4000, **cfg}
        f.home, f.interval, f.primed, f.journal, f.state, f.events = HOME, 30, True, None, {}, []
        f.terrain = None   # the house's elevation is the ground (terrain is in test_low_aircraft_altitude)
        f.listeners = [f.events.append]

        async def get_json(session, url, **kw):
            return {"targets": targets}
        f.get_json = get_json
        import os
        os.environ.setdefault("AIRSPACE_URL", "http://x")
        os.environ.setdefault("AIRSPACE_API_KEY", "k")
        asyncio.run(f.poll(None))
        return f

    def test_tiers(self):
        f = self.poll([
            target("LOW1", 1.0, 1800),            # 1000 ft AGL, 1 mi: red, announced
            target("MID1", 1.5, 3500),            # 2700 ft AGL, 1.5 mi: orange
            target("MID2", 2.5, 1500),            # 700 ft AGL but 2.5 mi: orange (outside the red radius)
            target("HIGH", 1.0, 6000),            # 5200 ft AGL: neither
            target("FAR", 4.0, 2000),             # 4 mi: neither
            target("GND", 2.8, 0, on_ground=True),
        ])
        self.assertEqual([e["callsign"] for e in f.events if e["kind"] == "low_aircraft"], ["LOW1"])
        self.assertEqual(sorted(n["label"] for n in f.state["nearby"]), ["MID1", "MID2"])
        self.assertTrue(all(n["dir"] == "north" for n in f.state["nearby"]))

    def wide(self, targets):
        """The radar to 8 miles, at any height."""
        f = self.poll(targets, display_radius_miles=8, display_max_altitude_ft_agl=None)
        return f, sorted(n["label"] for n in f.state["nearby"]), [e["callsign"] for e in f.events]

    def test_everything_in_the_air_is_shown_at_any_height(self):
        f, shown, announced = self.wide([target("LOW1", 1.0, 1800), target("JET", 1.0, 38000), target("EDGE", 7.9, 9000),
                                         target("FAR", 8.3, 2000), target("NOALT", 5.0, None, speed_kts=240)])
        self.assertEqual(shown, ["EDGE", "JET", "NOALT"])
        self.assertEqual(announced, ["LOW1"])                    # the alert rule is the same as before
        self.assertIsNone(next(n for n in f.state["nearby"] if n["label"] == "NOALT")["agl"])

    def test_what_is_not_flying_is_not_shown(self):
        _, shown, announced = self.wide([
            target("PARKED", 6.0, 10, speed_kts=0), target("TAXI", 6.0, None, speed_kts=12), target("FLAG", 6.0, 10, on_ground=True),
            target("CAM", 3.0, 900, vehicle_type="bodycam"), target("CAR", 3.0, 900, vehicle_type="ground_vehicle"),
            target("LANDING", 6.0, 60, speed_kts=70), target("HOVER", 6.0, 2500, speed_kts=0, vehicle_type="helicopter")])
        self.assertEqual((shown, announced), (["HOVER", "LANDING"], []))

    def test_a_drone_farther_away_is_shown_but_not_announced_here(self):
        f, shown, announced = self.wide([target("rid-1581F4XFC23400D1", 5.0, 400, source_protocol="remote_id", vehicle_type="drone",
                                                speed_kts=0)])                       # hovering is flying
        self.assertEqual((len(shown), announced), (1, []))
        self.assertTrue(f.state["nearby"][0]["drone"])

    def test_a_busy_sky_is_shown_whole(self):
        self.assertEqual(len(self.wide([target("A%d" % i, 7.0, 9000) for i in range(45)])[1]), 45)

    def test_the_direction_is_exact(self):
        east = dict(target("NNE", 4.0, 9000), longitude=HOME[1] + 2.0 / (69.0 * 0.7986))
        f, _, _ = self.wide([east, target("LOW1", 1.0, 1800)])
        self.assertAlmostEqual(next(n for n in f.state["nearby"] if n["label"] == "NNE")["deg"], 26.5, delta=1)
        self.assertEqual(f.state["tracks"]["LOW1"]["deg"], 0)
        self.assertEqual(scenes.scene_for(f.events[0], "Low aircraft.", ["low_aircraft"])["deg"], 0)       # a takeover marks the same spot


if __name__ == "__main__":
    unittest.main()
