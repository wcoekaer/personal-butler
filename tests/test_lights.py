"""The way out during a smoke alarm, and a house that looks lived in (lights.py)."""
import asyncio
import datetime as dt
import unittest

import lights
from test_presence import Kept

SMOKE = {"kind": "alarm", "detail": "smoke alarm", "device_name": "Hall"}
NIGHT, DAY = dt.datetime(2026, 12, 2, 2, 0), dt.datetime(2026, 12, 2, 13, 0)
CFG = {"lights": {"way_out": {"lights": ["Hall/Steps", "Entry/Recessed"]},
                  "lived_in": {"enabled": True, "after_minutes": 60, "until": "22:45", "level": 60, "lights": ["Kitchen/Recessed", "Den/Lamp", "Office/Lamp", "Bedroom/Lamp"]}}}


class House:
    def __init__(self):
        self.levels = {n: 0.0 for part in CFG["lights"].values() for n in part["lights"]}
        self.broken, self.moves = set(), []

    async def put(self, name, level):
        if name in self.broken:
            raise RuntimeError("no answer")
        self.moves.append((name, level))
        self.levels[name] = 100.0 if name == "Den/Lamp" and level else float(level)      # that one can't be dimmed
        return self.levels[name]


class Base(unittest.TestCase):
    def setUp(self):
        self.house, self.kept = House(), Kept()
        self.lights = lights.Lights(CFG, self.kept, self.house.put, self.house.levels.get, lambda when: -20 if when.hour >= 17 or when.hour < 7 else 30)


class WayOut(Base):
    def alarm(self, ev, now=NIGHT):
        return asyncio.run(self.lights.alarm(ev, now))

    def test_a_smoke_alarm_at_night(self):
        self.assertEqual(self.alarm(SMOKE), ["Hall/Steps", "Entry/Recessed"])
        self.assertEqual(sorted(self.house.moves), [("Entry/Recessed", 100), ("Hall/Steps", 100)])

    def test_carbon_monoxide_and_apple_home(self):
        self.assertTrue(self.alarm({"kind": "alarm", "detail": "carbon monoxide alarm"}))
        self.assertTrue(self.alarm({"kind": "homekit", "characteristic": "Smoke Detected", "text": "DETECTED"}))

    def test_nothing_else(self):
        for ev in ({"kind": "alarm", "detail": "water leak"}, {"kind": "homekit", "characteristic": "Leak Detected", "text": "DETECTED"},
                   {"kind": "homekit", "characteristic": "Smoke Detected", "text": "clear"}, {"kind": "tamper", "detail": "smoke"}):
            self.assertEqual(self.alarm(ev), [])
        self.assertEqual(self.alarm(SMOKE, DAY), [])

    def test_one_that_fails_leaves_the_others(self):
        self.house.broken = {"Hall/Steps"}
        with self.assertLogs("jarvis.lights", "WARNING"):
            self.assertEqual(self.alarm(SMOKE), ["Entry/Recessed"])


class Welcome(Base):
    def setUp(self):
        super().setUp()
        self.lights.hello = ["Entry/Recessed", "Kitchen/Recessed"]

    def test_on_in_the_dark_and_off_again(self):
        self.house.levels["Kitchen/Recessed"] = 40.0                               # on already: left alone
        self.assertEqual(asyncio.run(self.lights.welcome(NIGHT)), ["Entry/Recessed"])
        asyncio.run(self.lights.goodnight(NIGHT + dt.timedelta(minutes=19)))
        self.assertEqual(self.house.levels["Entry/Recessed"], 80)
        asyncio.run(self.lights.goodnight(NIGHT + dt.timedelta(minutes=21)))
        self.assertEqual((self.house.levels["Entry/Recessed"], self.house.levels["Kitchen/Recessed"]), (0, 40.0))

    def test_a_light_somebody_changed_stays(self):
        asyncio.run(self.lights.welcome(NIGHT))
        self.house.levels["Entry/Recessed"] = 30.0
        asyncio.run(self.lights.goodnight(NIGHT + dt.timedelta(minutes=21)))
        self.assertEqual((self.house.levels["Entry/Recessed"], self.house.levels["Kitchen/Recessed"]), (30.0, 0))

    def test_not_by_day(self):
        self.assertEqual(asyncio.run(self.lights.welcome(DAY)), [])


class LivedIn(Base):
    def evening(self, away_minutes=120, start=(17, 0), end=(23, 59), day=2, each=None):
        """One evening, a look every minute. Returns how many lights were on at each look."""
        async def run():
            now, seen = dt.datetime(2026, 12, day, *start), []
            while now <= dt.datetime(2026, 12, day, *end):
                await self.lights.tick(60 * away_minutes, now)
                if each:
                    each(now)
                seen.append(sum(1 for v in self.house.levels.values() if v))
                now += dt.timedelta(minutes=1)
            return seen
        return asyncio.run(run())

    def test_an_evening(self):
        seen = self.evening()
        self.assertTrue(all(1 <= n <= 2 for n in seen[:300]))               # until 10 PM there is always something on
        self.assertEqual(seen[-1], 0)                                       # and at midnight everything is dark
        self.assertGreater(len({n for n, _ in self.house.moves}), 1)
        self.assertLess(len(self.house.moves), 40)                          # a person, not a disco
        first = list(self.house.moves)
        self.house.moves.clear()
        self.evening(day=3)
        self.assertNotEqual(first, self.house.moves)                        # every evening is another one

    def test_not_by_day_not_at_once_and_not_at_home(self):
        self.evening(start=(9, 0), end=(16, 0))
        self.evening(away_minutes=30)
        self.evening(away_minutes=0)
        self.assertEqual(self.house.moves, [])

    def test_a_light_that_was_on_is_left_alone(self):
        self.house.levels.update({n: 35.0 for n in self.house.levels})
        self.evening()
        self.assertEqual(self.house.moves, [])

    def test_a_light_somebody_changed_is_theirs(self):
        self.evening(end=(18, 0))
        mine = list(self.kept.get(lights.KEY))
        self.assertTrue(mine)
        self.house.levels[mine[0]] = 20.0
        self.evening(start=(18, 1))
        self.assertEqual(self.house.levels[mine[0]], 20.0)

    def test_back_home_the_lights_stay_on(self):
        self.evening(end=(18, 0))
        on = dict(self.house.levels)
        asyncio.run(self.lights.tick(0, dt.datetime(2026, 12, 2, 18, 1)))
        self.assertEqual((self.house.levels, self.kept.get(lights.KEY)), (on, {}))
        self.evening(away_minutes=0, start=(18, 2))
        self.assertEqual(self.house.levels, on)

    def test_a_restart_remembers_which_are_its_own(self):
        self.evening(end=(20, 0))
        self.lights = lights.Lights(CFG, self.kept, self.house.put, self.house.levels.get, self.lights.sun)
        self.evening(start=(23, 30))
        self.assertFalse(any(self.house.levels.values()))

    def test_switched_off(self):
        self.lights = lights.Lights({}, self.kept, self.house.put, self.house.levels.get, self.lights.sun)
        self.evening()
        self.assertEqual((self.house.moves, asyncio.run(self.lights.alarm(SMOKE, NIGHT))), ([], []))


if __name__ == "__main__":
    unittest.main()
