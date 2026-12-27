import asyncio
import tempfile
import datetime as dt
import time
import unittest
from pathlib import Path

import feeds

HOME = (37.0, -122.0)                    # placeholder home (as in the other tests)
URGENT = [{"magnitude": 4.0, "miles": 75}, {"magnitude": 5.0, "region": "California"}]


def quake(qid, mag, lat, lng, place):
    return {"id": qid, "properties": {"type": "earthquake", "mag": mag, "place": place, "time": time.time() * 1000},
            "geometry": {"coordinates": [lng, lat, 8.0]}}


class EarthquakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old, feeds.STATE_DIR = feeds.STATE_DIR, Path(self.tmp.name)
        self.f = feeds.Earthquakes({"tiers": [[3.0, 50], [4.5, 150], [6.0, 500]], "urgent": URGENT}, HOME)
        self.f.primed, self.events = True, []
        self.f.listeners.append(self.events.append)

    def tearDown(self):
        feeds.STATE_DIR = self.old
        self.tmp.cleanup()

    def poll(self, *quakes):
        async def js(session, url, **kw):
            return {"features": list(quakes)}
        self.f.get_json = js
        asyncio.run(self.f.poll(None))
        return [(e["kind"], e["magnitude"]) for e in self.events]

    def test_a_bay_area_four_is_urgent(self):
        """M4.2 about 60 miles away: outside the ordinary tiers (3.0 within 50, 4.5 within 150), urgent by rule."""
        self.assertEqual(self.poll(quake("a", 4.2, 37.85, -122.2, "5 km NE of Example City, CA")),
                         [("earthquake_urgent", "4.2")])

    def test_a_small_bay_quake_is_ordinary_and_a_big_far_one_in_california_is_urgent(self):
        self.assertEqual(self.poll(quake("b", 3.4, 37.1, -122.1, "3 km W of Example Town, CA"),
                                   quake("c", 5.3, 35.6, -117.6, "10 km N of Example Desert, CA")),
                         [("earthquake", "3.4"), ("earthquake_urgent", "5.3")])

    def test_outside_california_or_too_small_is_not_urgent(self):
        self.assertEqual(self.poll(quake("d", 5.6, 32.3, -115.3, "20 km S of Example, B.C., MX"),
                                   quake("e", 5.4, 31.9, -116.0, "offshore Baja California, Mexico"),
                                   quake("f", 4.6, 35.6, -117.6, "10 km N of Example Desert, CA")), [])

    def test_offshore_and_spelled_out_california_count(self):
        self.assertEqual(self.poll(quake("g", 5.1, 40.4, -125.6, "offshore Northern California")),
                         [("earthquake_urgent", "5.1")])

    def test_an_upgraded_magnitude_is_announced_again_as_urgent(self):
        """USGS often revises the first magnitude: 3.8 within 50 miles is ordinary, 4.1 an hour later is urgent."""
        self.poll(quake("h", 3.8, 37.1, -122.1, "3 km W of Example Town, CA"))
        self.assertEqual(self.poll(quake("h", 4.1, 37.1, -122.1, "3 km W of Example Town, CA")),
                         [("earthquake", "3.8"), ("earthquake_urgent", "4.1")])
        self.assertEqual(self.poll(quake("h", 4.1, 37.1, -122.1, "3 km W of Example Town, CA")),
                         [("earthquake", "3.8"), ("earthquake_urgent", "4.1")])      # once

    def live(self, mag="5.2", source="nc", code="1", ago=95, kind="origin", lat="37.1", lng="-122.1", **more):
        when = time.time() - ago
        p = dict({"eventsource": source, "eventsourcecode": code, "latitude": lat, "longitude": lng, "title": "3 km W of Example Town, CA", "event-type": "earthquake",
                  "eventtime": dt.datetime.fromtimestamp(when, dt.timezone.utc).isoformat().replace("+00:00", "Z")}, **more)
        if mag:
            p["magnitude"] = mag
        self.f.heard({"action": "broadcast", "notification": {"product": {"id": {"type": kind, "source": source, "code": source + code}, "properties": p, "status": "UPDATE"}}}, time.time())
        return [(e["kind"], e["magnitude"]) for e in self.events]

    def test_the_live_feed_is_sooner_and_the_list_does_not_say_it_again(self):
        self.assertEqual(self.live(), [("earthquake_urgent", "5.2")])
        self.assertAlmostEqual(self.events[0]["struck"], time.time() - 95, delta=2)
        q = quake("nc1", 5.4, 37.1, -122.1, "3 km W of Example Town, CA")
        q["properties"]["time"] -= 95000
        self.assertEqual(len(self.poll(q)), 1)
        self.assertEqual(self.f.state["seen"]["nc1"]["mag"], 5.4)                    # the correction is kept
        q["id"] = "us77"                                                            # the list now prefers another network's id
        self.assertEqual(len(self.poll(q)), 1)
        self.assertEqual(len(self.live(source="us", code="77", mag="5.0", ago=90)), 1)

    def test_the_live_feed_has_much_that_is_no_news(self):
        for more in (dict(kind="phase-data"), dict(kind="dyfi"), dict(mag=None), dict(ago=9000), {"event-type": "quarry blast"}, dict(mag="1.4"), dict(lat="12.0", title="Somewhere far")):
            self.assertEqual(self.live(**more), [], more)
        self.f.heard({}, time.time())


if __name__ == "__main__":
    unittest.main()
