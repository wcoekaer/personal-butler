"""What happens after an earthquake that was strong at the house (quake.py)."""
import asyncio
import tempfile
import unittest
from pathlib import Path

import quake
from journal import Journal
from test_carcare import NOON, Care as CarBase
from test_desk import Base as DeskBase

NOW = 1_800_000_000.0
FINE = {"security": {"locks": [{"name": "Front Door", "state": "locked"}], "alarms": [], "safety": [], "cameras_offline": ["Old Camera"]},
        "network": {"internet": "up", "wan": [{"label": "WAN", "state": "online"}], "feeds_down": ["Weather station"]}, "energy": {"soc": 67.3, "solar_kw": 0.0}}


def event(mag=5.4, miles=20.0, qid="q1", ago=95, kind="earthquake_urgent"):
    return {"kind": kind, "mag": mag, "miles": miles, "device": qid, "struck": NOW - ago, "direction": "north", "place": "near Example Town", "advice": ""}


class Quake(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.journal = Journal(Path(self.dir.name) / "j.sqlite3")
        self.addCleanup(self.journal.db.close)
        self.house, self.lit, self.saved, self.said = FINE, [], [], []
        self.facts = {"closures": [{"text": "Hill Road closed", "miles": 4}, {"text": "Far Road closed", "miles": 40}], "roads_known": True, "tsunami": []}
        self.make()

    def make(self, **c):
        async def light():
            self.lit.append(1)
        self.q = quake.Quake({"quake": dict({"enabled": True}, **c)}, self.journal, lambda: self.house, lambda: self.facts, light, self.saved.append,
                             asyncio.ensure_future, self.said.append)

    async def after(self, minutes, seen=None):
        self.q.look(NOW + 60 * minutes, seen or {})
        await asyncio.sleep(0)

    def test_how_strong_it_was_here(self):
        for mag, miles, level in ((4.9, 5, ""), (5.0, 50, "strong"), (5.9, 51, ""), (6.0, 50, "major"), (6.0, 150, "strong"), (6.9, 151, ""), (7.0, 150, "major")):
            self.assertEqual(self.q.level(mag, miles), level, (mag, miles))

    async def test_strong_lights_the_way_out_and_looks_at_the_house_twice(self):
        await self.after(-10)                                                       # how it was before
        ev = event()
        self.q.notice(ev, NOW)
        await asyncio.sleep(0)
        self.assertIn("aftershocks", ev["advice"])
        self.assertEqual((self.lit, self.saved, self.said), ([1], [], []))
        await self.after(1)
        self.assertEqual(self.said[0]["kind"], "quake_check")
        self.assertEqual(self.said[0]["text"], "I checked the house after the earthquake. No leak or smoke alarm, and nothing stopped working that I can see. "
                                               "The house battery is at 67%.")
        for m in (2, 10, 40, 41, 90):
            await self.after(m)
        self.assertEqual(len(self.said), 1)                                        # the second look found nothing
        self.assertEqual(self.q.hud_items(NOW + 300), [])

    async def test_only_what_is_new_is_wrong_and_the_worst_comes_first(self):
        await self.after(-10)
        self.q.notice(event(), NOW)
        self.house = {"security": {"alarms": [{"what": "Water leak", "device": "Laundry", "level": "crit"}, {"what": "Sensor tampering", "device": "Gate", "level": "warn"}],
                                   "cameras_offline": ["Old Camera", "Yard", "Pool"]}, "network": {"internet": "down", "feeds_down": ["Weather station"]}, "energy": {}}
        await self.after(1)
        text = self.said[0]["text"]
        self.assertTrue(text.startswith("I checked the house after the earthquake. Alarm: Water leak, Laundry. The internet is down. 2 cameras stopped working: Yard and Pool."), text)
        self.assertIn("I can't read the house battery", text)
        for word in ("Old Camera", "Weather", "tampering", "No leak"):
            self.assertNotIn(word, text)
        self.house["security"]["cameras_offline"].append("Barn")
        await self.after(31)
        self.assertIn("something new in the house. A camera stopped working: Barn.", self.said[1]["text"])
        self.assertNotIn("Laundry", self.said[1]["text"])

    async def test_sensors_that_cannot_be_read_are_not_fine(self):
        self.house = {}
        self.q.notice(event(), NOW)
        await self.after(1)
        self.assertNotIn("No leak", self.said[0]["text"])
        self.assertIn("I can't read the leak and smoke sensors", self.said[0]["text"])

    async def test_major_has_a_plan_for_the_screens_and_spares_the_battery(self):
        self.q.notice(event(6.4, 12), NOW)
        await self.after(1)
        d = self.said[0]
        self.assertEqual((d["kind"], self.saved), ("quake_plan", [NOW + 86400]))
        for part in ("smell gas", "touch no switch", "Closed within ten miles: Hill Road closed", "No tsunami notice so far"):
            self.assertIn(part, d["text"])
        self.assertNotIn("Far Road", d["text"])
        self.assertEqual(d["steps"][0]["text"].split(", at")[0], "Magnitude 6.4, 12 miles north of here")
        self.assertEqual(self.q.scene(NOW + 600)["scene_id"], d["scene_id"])
        self.assertIsNone(self.q.scene(NOW + 1900))
        self.assertEqual(len(self.q.hud_items(NOW + 80000)), 3)
        self.assertEqual(self.q.hud_items(NOW + 90000), [])

    async def test_small_aftershocks_are_only_written_down(self):
        before, small, loud, big = event(3.4, 20, "a"), event(3.4, 20, "b"), event(4.6, 20, "c"), event(5.1, 20, "d")
        self.q.notice(before, NOW - 100)
        self.q.notice(event(6.4, 12), NOW)
        for ev in (small, loud, big):
            self.q.notice(ev, NOW + 600)
        self.assertEqual(["hold" in e for e in (before, small, loud, big)], [False, True, False, False])
        self.assertEqual(len(self.q.hud_items(NOW + 700)), 3)                        # a strong aftershock doesn't end the plan
        late = event(3.4, 20, "e")
        self.q.notice(late, NOW + 90000)
        self.assertNotIn("hold", late)

    async def test_a_corrected_magnitude_and_a_restart(self):
        seen = {"q1": {"mag": 4.9, "miles": 20, "time": 1000 * (NOW - 95), "dir": "north", "place": "near Example Town"}}
        await self.after(0, seen)
        self.assertEqual(self.lit, [])
        seen["q1"]["mag"] = 5.4
        await self.after(1, seen)
        self.assertEqual((self.lit, self.saved), ([1], []))
        self.make()                                                                 # Jarvis starts again
        seen["q1"]["mag"] = 6.1
        await self.after(3, seen)
        self.assertEqual((self.lit, len(self.saved)), ([1], 1))                      # not the lights again
        await self.after(5, seen)
        await self.after(6, seen)
        self.assertEqual([e["kind"] for e in self.said], ["quake_plan"])

    async def test_two_quakes_do_not_take_turns(self):
        seen = {k: {"mag": 5.2, "miles": 20, "time": 1000 * (NOW - n), "dir": "north", "place": ""} for k, n in (("a", 200), ("b", 100))}
        for m in range(5):
            await self.after(m, seen)
        self.assertEqual((len(self.lit), len(self.said)), (2, 1))

    async def test_yesterday_and_switched_off(self):
        seen = {"q1": {"mag": 6.4, "miles": 12, "time": 1000 * (NOW - 20000), "dir": "north", "place": ""}}
        await self.after(0, seen)
        self.make(enabled=False)
        self.q.notice(event(6.4), NOW)
        await self.after(1, {"q1": dict(seen["q1"], time=1000 * NOW)})
        self.assertEqual((self.lit, self.said, self.q.hud_items(NOW)), ([], [], []))


class InTheHouse(DeskBase):
    async def test_the_alert_carries_the_advice_and_an_aftershock_is_not_said(self):
        import time
        self.cfg.update(quake={"enabled": True}, alerts=[{"name": "quake", "kind": "earthquake_urgent", "urgent": True, "cooldown_minutes": 0, "messages": ["Magnitude {magnitude}.{advice}"]}])
        alerter = self.make()
        task = asyncio.ensure_future(alerter.run())
        while not alerter.ready:
            await asyncio.sleep(0.01)
        for mag, qid in ((5.5, "a"), (4.1, "b"), (4.7, "c")):
            alerter.submit(dict(event(mag, 20, qid), struck=time.time() - 90, magnitude="%.1f" % mag))
        await asyncio.sleep(0.2)
        task.cancel()
        self.assertEqual([t.split(".")[0] + "." + t.split(".")[1] for t in self.spoken], ["Magnitude 5.5", "Magnitude 4.7"])
        self.assertIn("drop, cover and hold on", self.spoken[0])
        alerter.desk.check_quake()


class Cars(CarBase):
    SUNNY = {"soc": 90}

    async def charging(self, at, **k):
        await self.look(at, soc=k.pop("soc", 70), state="Charging", kw=11, around=self.SUNNY, **k)

    async def test_charging_at_home_stops_for_a_day(self):
        await self.charging(NOON)
        self.care.save_power(NOON.timestamp() + 86400)
        import datetime as dt
        await self.charging(NOON + dt.timedelta(minutes=1))
        self.assertEqual((self.orders, self.kinds()), (["charge_stop"], ["car_done"]))
        await self.look(NOON + dt.timedelta(hours=5), soc=70, state="Stopped", around=self.SUNNY)
        self.assertEqual(self.orders, ["charge_stop"])                              # the house battery is full enough, and still
        await self.look(NOON + dt.timedelta(hours=25), soc=70, state="Stopped", around=self.SUNNY)
        self.assertEqual(self.orders, ["charge_stop", "charge_start"])

    async def test_not_on_the_road_not_when_it_is_needed_and_not_later(self):
        import datetime as dt
        await self.charging(NOON, soc=30)
        self.care.save_power(NOON.timestamp() + 86400)
        await self.charging(NOON + dt.timedelta(minutes=1), soc=30)                 # it has too little
        await self.look(NOON + dt.timedelta(minutes=20), 130.0, soc=70, state="Charging", kw=150, around=self.SUNNY, home=False)
        self.assertEqual(self.orders, [])                                           # a charger on the way
        await self.look(NOON + dt.timedelta(minutes=70), 160.0, soc=70, around=self.SUNNY)
        await self.charging(NOON + dt.timedelta(minutes=80), odo=160.0)              # plugged in afterward: somebody's wish
        self.assertEqual(self.orders, [])


for name in dir(CarBase):                            # those of test_carcare.py run there
    if name.startswith("test"):
        setattr(Cars, name, None)
del CarBase, DeskBase


if __name__ == "__main__":
    unittest.main()
