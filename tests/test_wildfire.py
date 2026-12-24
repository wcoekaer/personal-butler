"""One plan from the fires, the wind, the air, the roads and the cars (wildfire.py, desk.py)."""
import unittest
from unittest import mock

import wildfire
from test_desk import Base as DeskBase

NOW = 1_800_000_000.0


def facts(**more):
    return dict({"fires": [], "fires_known": True, "wind": "5 to 10 mph W", "aqi": {"value": 20, "band": "good"}, "closures": [], "roads_known": True,
                 "soc": 80, "cars": [{"name": "Blue", "range": 200, "battery": 70}, {"name": "Red", "range": 90, "battery": 30}]}, **more)


def fire(miles, where="northwest", **more):
    return dict({"name": "Example Fire", "miles": miles, "dir": where, "contained": 0}, **more)


def alert(text, hours=1, kind="county_alert_urgent"):
    return {"kind": kind, "at": NOW - hours * 3600, "data": {"kind": kind, "text": text}}


class Plan(unittest.TestCase):
    def level(self, **more):
        return wildfire.plan(facts(**more))["level"]

    def test_levels(self):
        self.assertEqual(self.level(), "")
        self.assertEqual(self.level(fires=[fire(31)]), "")
        self.assertEqual(self.level(fires=[fire(20)]), "watch")
        self.assertEqual(self.level(red_flag=True), "watch")
        self.assertEqual(self.level(fires=[fire(6)]), "ready")
        self.assertEqual(self.level(fires=[fire(12)], wind="15 to 25 mph NW"), "ready")            # the wind brings it here
        self.assertEqual(self.level(fires=[fire(12)], wind="15 to 25 mph SE"), "watch")
        self.assertEqual(self.level(fires=[fire(6, contained=100)]), "")
        self.assertEqual(self.level(hotspots=[{"miles": 3, "dir": "north"}]), "ready")
        self.assertEqual(self.level(orders=["Evacuation order for zone 1"]), "go")

    def test_the_wind(self):
        self.assertEqual(wildfire.wind_of("10 to 15 mph NW"), (15, "northwest", 315))
        self.assertEqual(wildfire.wind_of(""), (None, "", None))
        self.assertTrue(wildfire.toward_house("northwest", 292.5))
        self.assertTrue(wildfire.toward_house("north", 337.5))                                      # across the top of the compass
        self.assertFalse(wildfire.toward_house("south", 315))
        self.assertIsNone(wildfire.toward_house("", 315))

    def test_a_car_that_is_not_home_is_said(self):
        p = wildfire.plan(facts(fires=[fire(5)], cars=[{"name": "Blue", "range": 250, "battery": 80, "home": False}]))
        self.assertIn("isn't home", p["text"])

    def test_which_car(self):
        p = wildfire.plan(facts(fires=[fire(20)]))
        self.assertEqual(p["car"], "Blue")
        self.assertIn("Take Blue: 200 miles of range, 70%. Red has 90 miles and is not plugged in", p["text"])
        low = wildfire.plan(facts(fires=[fire(20)], cars=[{"name": "Red", "range": 50, "battery": 15}]))
        self.assertIn("charge it now", low["text"])
        self.assertIn("can't read the range", wildfire.plan(facts(cars=[]))["text"])

    def test_what_is_unknown_is_said(self):
        text = wildfire.plan(facts(fires_known=False, wind="", roads_known=False))["text"]
        for part in ("fires can't be read", "wind is unknown", "closures are unknown"):
            self.assertIn(part, text)
        self.assertNotIn("No wildfire", text)

    def test_roads_and_air(self):
        text = wildfire.plan(facts(aqi={"value": 160, "band": "unhealthy"}, closures=[{"text": "Hill Road closed", "miles": 2.2, "dir": "west"},
                                                                                       {"text": "Far Road closed", "miles": 25}]))["text"]
        self.assertIn("keep the windows closed", text)
        self.assertIn("Hill Road closed (2 miles west)", text)
        self.assertNotIn("Far Road", text)

    def test_it_never_says_that_it_is_safe(self):
        for more in ({}, {"fires": [fire(20)]}, {"fires": [fire(6)]}, {"orders": ["Evacuation order"]}):
            self.assertNotRegex(wildfire.plan(facts(**more))["text"].lower(), r"\bsafe\b|nothing to worry|no danger")

    def test_official_orders(self):
        order = "Evacuation order for zone 1 due to a fire"
        self.assertEqual(wildfire.orders([alert(order)], NOW), [order])
        self.assertEqual(wildfire.orders([alert(order, hours=13)], NOW), [])
        self.assertEqual(wildfire.orders([alert(order, kind="breaking_news")], NOW), [])
        self.assertEqual(wildfire.orders([alert(order, hours=3), alert("The evacuation order for zone 1 has been lifted")], NOW), [])
        self.assertEqual(wildfire.orders([alert("This is a test of the evacuation alert system")], NOW), [])
        self.assertEqual(len(wildfire.orders([alert("Evacuation order lifted for zone 2; the one for zone 1 remains")], NOW)), 1)

    def test_an_order_leads(self):
        p = wildfire.plan(facts(orders=["Evacuation order for zone 1"], fires=[fire(3)]))
        self.assertTrue(p["text"].startswith("There is an evacuation notice: Evacuation order for zone 1."))
        self.assertIn("If that covers our zone", p["text"])                                      # it doesn't know the zone

    def test_which_questions(self):
        for q in ("What's the wildfire plan?", "is there a fire near us", "which car should I take", "Do we need to evacuate?"):
            self.assertTrue(wildfire.about(q), q)
        for q in ("what happened with the wildfire yesterday?", "who is at the door?", "is the fireplace on?"):
            self.assertFalse(wildfire.about(q), q)


class InTheHouse(DeskBase):
    async def test_it_speaks_up_once_and_again_when_it_comes_nearer(self):
        self.cfg["wildfire"] = {"enabled": True}
        the = self.make().desk
        the.alerter.submit = mock.Mock()
        now = {"fires": [fire(20)]}
        the.fire_facts = lambda: facts(**now)
        self.assertIsNone(the.check_fire())
        now["fires"] = [fire(7)]
        self.assertTrue(the.check_fire())
        self.assertIsNone(the.check_fire())
        now["fires"] = [fire(3)]
        self.assertTrue(the.check_fire())
        now["fires"] = []
        self.assertIsNone(the.check_fire())
        now["fires"] = [fire(3)]                                                                 # it was over, and starts again
        self.assertTrue(the.check_fire())
        ev = the.alerter.submit.call_args.args[0]
        self.assertEqual((ev["kind"], ev["level"], ev["miles"], ev["title"]), ("wildfire_plan", "ready", 3, "Wildfire nearby"))

    async def test_a_question(self):
        the = self.make().desk
        the.fire_facts = lambda: facts(fires=[fire(20)])
        self.assertIn("Take Blue", (await the.ask("What is the wildfire plan?"))["text"])

    async def test_the_facts_without_any_feed(self):
        text = self.make().desk.fire_plan()["text"]
        for part in ("fires can't be read", "wind is unknown", "closures are unknown"):
            self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
