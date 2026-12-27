"""What Jarvis does to a car by itself (carcare.py)."""
import asyncio
import datetime as dt
import tempfile
import unittest
from pathlib import Path

import carcare
import cars
import gatekeeper
from journal import Journal
from test_cars import HOUSE, TOPIC, reading

NOON = dt.datetime(2026, 6, 10, 12, 0)          # a Wednesday
RAIN = {"rain": "rain is on its way"}


class Care(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.journal = Journal(Path(self.dir.name) / "j.sqlite3")
        self.addCleanup(self.journal.db.close)
        self.orders, self.told, self.answers, self.events, self.jobs = [], [], {}, [], []
        self.make()

    def make(self, act=None, **cfg):
        c = dict({"cars": {"enabled": True, "wifi": {"Rover": "rover-wifi"}, "act": dict({"enabled": True, "cars": ["Rover"]}, **(act or {}))}}, **cfg)
        self.cars = cars.CarLog(c, self.journal, {TOPIC: "Rover"})

        async def hand(car, do, **args):
            self.orders.append((do, args["value"]) if "value" in args else do)
            return dict({"ok": True, "why": ""}, **self.answers.get(do, {}))
        self.care = carcare.Care(c, self.journal, self.cars, hand, lambda job: self.jobs.append(asyncio.ensure_future(job)), self.told.append,
                                 lambda: {"events": self.events})

    async def look(self, at, odo=100.0, around=None, asleep=False, home=True, **k):
        """One minute of the desk: what was said the old way."""
        if home:
            self.cars.on_wifi([{"hostname": "rover-wifi"}], at.timestamp())
        around, now = dict(HOUSE, **(around or {})), at.timestamp()
        self.care.now = now
        said = [e for e in self.cars.check({} if asleep else reading(at, odo, **k), now, around) if not self.care.takes(e)]
        self.care.look(now, around)
        while self.jobs:
            await self.jobs.pop()
        return [e["kind"] for e in said]

    def kinds(self):
        return [e["kind"] for e in self.told]

    # --- rain ---
    async def test_windows_are_closed_when_it_rains_or_will(self):
        await self.look(NOON, fd_window=2)
        self.assertEqual(self.orders, [])                                                   # dry: leave them
        self.assertEqual(await self.look(NOON + dt.timedelta(minutes=1), around=RAIN, fd_window=2), [])
        self.assertEqual((self.orders, self.told[0]["text"]), (["close_windows"], "I closed the windows of Rover, because rain is on its way"))

    async def test_also_of_a_car_that_sleeps_since_hours(self):
        await self.look(NOON, rp_window=1)
        await self.look(NOON + dt.timedelta(hours=9), around=RAIN, asleep=True)
        self.assertEqual(self.orders, ["close_windows"])

    async def test_somebody_in_it_is_left_alone_and_it_tries_again(self):
        self.answers["close_windows"] = {"ok": False, "why": "somebody is in it"}
        await self.look(NOON, around=RAIN, fd_window=2)
        await self.look(NOON + dt.timedelta(minutes=5), around=RAIN, fd_window=2)
        self.assertEqual((self.orders, self.told), (["close_windows"], []))
        self.answers.clear()
        await self.look(NOON + dt.timedelta(minutes=11), around=RAIN, fd_window=2)
        self.assertEqual((len(self.orders), self.kinds()), (2, ["car_done"]))

    async def test_what_it_cannot_close_is_said_once(self):
        self.answers["close_windows"] = {"ok": False, "why": "it can't be reached"}
        for m in (0, 11, 22):
            await self.look(NOON + dt.timedelta(minutes=m), around=RAIN, fd_window=2)
        self.assertEqual((len(self.orders), self.kinds()), (3, ["car_open"]))

    async def test_an_open_door_in_the_rain_is_still_said(self):
        await self.look(NOON, df=1, fd_window=2)
        self.assertEqual(await self.look(NOON + dt.timedelta(minutes=1), around=RAIN, df=1, fd_window=2), ["car_open"])
        self.assertEqual(self.orders, ["close_windows"])

    # --- night ---
    async def test_at_night_it_locks_and_closes_after_a_few_minutes(self):
        ten = NOON.replace(hour=21, minute=50)
        await self.look(ten, locked=False, fd_window=2)
        await self.look(ten + dt.timedelta(minutes=9), locked=False, fd_window=2)
        self.assertEqual(self.orders, [])
        await self.look(ten + dt.timedelta(minutes=10), locked=False, fd_window=2)
        self.assertEqual((self.orders, self.kinds()), (["close_windows", "lock"], ["car_care"]))     # not said aloud

    async def test_a_car_that_was_last_heard_before_an_update_of_jarvis(self):
        await self.look(NOON, locked=False)
        self.cars.state["Rover"].pop("locked")                                                # what an older version kept
        await self.look(NOON.replace(hour=22), asleep=True)
        self.assertEqual(self.orders, ["lock"])

    async def test_a_car_that_comes_home_late_gets_time_to_unload(self):
        late = NOON.replace(hour=23, minute=30)
        await self.look(late, shift="D", locked=False)
        await self.look(late + dt.timedelta(minutes=5), 103.0, locked=False)
        await self.look(late + dt.timedelta(minutes=8), 103.0, locked=False)
        self.assertEqual(self.orders, [])
        await self.look(late + dt.timedelta(minutes=11), 103.0, locked=False)
        self.assertEqual(self.orders, ["lock"])

    async def test_not_by_day_not_with_somebody_in_it_and_not_all_night(self):
        for t in (NOON, NOON.replace(hour=7)):
            await self.look(t, locked=False)
            await self.look(t + dt.timedelta(minutes=30), locked=False)
        eleven = NOON.replace(hour=23)
        await self.look(eleven, locked=False, user=True)
        await self.look(eleven + dt.timedelta(minutes=30), locked=False, user=True)
        self.assertEqual(self.orders, [])
        for i in range(12):                                                                  # unlocked again and again: past midnight it is the same night
            await self.look(eleven + dt.timedelta(minutes=40 + 10 * i), locked=False)
        self.assertEqual(self.orders, ["lock"] * 3)

    async def test_locked_and_shut_is_not_touched(self):
        await self.look(NOON.replace(hour=22, minute=30))
        await self.look(NOON.replace(hour=23, minute=30), asleep=True)
        self.assertEqual(self.orders, [])

    # --- away ---
    async def away(self):
        self.cars.on_wifi([{"hostname": "rover-wifi"}], (NOON - dt.timedelta(minutes=5)).timestamp())
        self.cars.state["Rover"].update(wifi_since=(NOON - dt.timedelta(days=9)).timestamp(), unseen=600)
        await self.look(NOON, locked=False)
        await self.look(NOON + dt.timedelta(minutes=20), 120.0, locked=False, home=False)
        return await self.look(NOON + dt.timedelta(minutes=55), 120.0, locked=False, home=False)

    async def test_unlocked_away_from_home_is_locked_and_told(self):
        self.assertEqual(await self.away(), [])
        self.assertEqual((self.orders, self.told[0]["text"]), (["lock"], "Rover was not locked, and it's not at home. I locked it"))

    async def test_when_that_fails_the_reminder_comes_after_all(self):
        self.answers["lock"] = {"ok": False, "why": "a door is open"}
        await self.away()
        self.assertEqual([e["text"] for e in self.told], ["Rover is not locked, and it's not at home"])

    # --- the house battery ---
    async def test_charging_waits_for_a_low_house_battery_and_goes_on(self):
        self.assertEqual(await self.look(NOON, around={"soc": 35}, soc=60, state="Charging", kw=11), [])
        self.assertEqual((self.orders, self.kinds()), (["charge_stop"], ["car_done"]))
        await self.look(NOON + dt.timedelta(minutes=30), around={"soc": 50}, soc=60, state="Stopped")
        self.assertEqual(self.orders, ["charge_stop"])
        await self.look(NOON + dt.timedelta(minutes=60), around={"soc": 56}, soc=60, state="Stopped")
        self.assertEqual(self.orders, ["charge_stop", "charge_start"])

    async def test_a_car_that_needs_it_keeps_charging(self):
        self.assertEqual(await self.look(NOON, around={"soc": 35}, soc=45, state="Charging", kw=11), ["car_house"])
        self.assertEqual(self.orders, [])

    async def test_somebody_who_starts_it_again_has_the_last_word(self):
        await self.look(NOON, around={"soc": 35}, soc=60, state="Charging", kw=11)
        await self.look(NOON + dt.timedelta(minutes=10), around={"soc": 35}, soc=60, state="Stopped")
        self.assertEqual(await self.look(NOON + dt.timedelta(minutes=20), around={"soc": 35}, soc=61, state="Charging", kw=11), ["car_house"])
        self.assertEqual(self.orders, ["charge_stop"])

    # --- sun ---
    SUN = {"soc": 98, "solar_kw": 9, "house_kw": 2}

    async def test_spare_sun_goes_into_the_car_and_the_current_is_put_back(self):
        self.cars.state["Rover"] = {}
        await self.look(NOON, around=self.SUN, soc=60, state="Stopped", amps=32)
        self.assertEqual(self.orders, [("amps", 29), "charge_start"])                          # 7 kW at 240 volts
        await self.look(NOON + dt.timedelta(minutes=11), around={"soc": 98, "solar_kw": 6, "house_kw": 9}, soc=62, state="Charging", kw=7, amps=29)
        self.assertEqual(self.orders[2:], [("amps", 16)])                                      # 4 kW left, with the car in the house's use
        await self.look(NOON + dt.timedelta(minutes=25), around={"soc": 97, "solar_kw": 2, "house_kw": 6}, soc=64, state="Charging", kw=4, amps=16)
        self.assertEqual(self.orders[3:], ["charge_stop"])
        await self.look(NOON + dt.timedelta(minutes=26), around={"soc": 97, "solar_kw": 2, "house_kw": 2}, soc=64, state="Stopped", amps=16)
        self.assertEqual(self.orders[4:], [("amps", 32)])
        self.assertEqual(self.kinds(), ["car_care"])

    async def test_no_sun_charging_when_it_would_not_be_spare(self):
        for around in ({"soc": 80, "solar_kw": 9, "house_kw": 2}, {"soc": 98, "solar_kw": 4, "house_kw": 2}):
            await self.look(NOON, around=around, soc=60, state="Stopped", amps=32)
        for k in ({"soc": 79, "state": "Stopped"}, {"soc": 80, "state": "Complete"}):
            await self.look(NOON + dt.timedelta(minutes=5), around=self.SUN, **k)
        self.assertEqual(self.orders, [])

    # --- leaving ---
    def appointment(self, at, **k):
        self.events.append(dict({"title": "Dentist", "start": at.isoformat(), "all_day": False}, **k))

    async def test_a_cold_cabin_is_warmed_before_the_first_appointment_with_a_place(self):
        self.appointment(NOON.replace(hour=9), location="1 Main Street")
        self.answers["look"] = {"state": {"inside_c": 5.0}}
        await self.look(NOON.replace(hour=8, minute=10))
        self.assertEqual(self.orders, [])
        await self.look(NOON.replace(hour=8, minute=21))
        self.assertEqual((self.orders, self.told[0]["text"]), (["look", "climate_on"], "It's 41 degrees in Rover, so I'm warming it before Dentist"))
        await self.look(NOON.replace(hour=8, minute=25))
        self.assertEqual(len(self.orders), 2)
        await self.look(NOON.replace(hour=9, minute=22))                                     # nobody left with it
        self.assertEqual(self.orders[2:], ["climate_off"])

    async def test_a_call_a_mild_cabin_and_an_empty_house_need_nothing(self):
        self.appointment(NOON.replace(hour=9))
        self.appointment(NOON.replace(hour=10), location="https://example.com/meeting")
        await self.look(NOON.replace(hour=8, minute=21))
        await self.look(NOON.replace(hour=9, minute=21))
        self.assertEqual(self.orders, [])
        self.appointment(NOON.replace(hour=11), location="1 Main Street")
        await self.look(NOON.replace(hour=10, minute=21), around={"phones_home": False})
        self.assertEqual(self.orders, [])
        self.answers["look"] = {"state": {"inside_c": 20.0}}
        await self.look(NOON.replace(hour=10, minute=22))
        self.assertEqual((self.orders, self.told), (["look"], []))

    # --- wildfire ---
    async def fire(self, level, at, car="Rover"):
        self.care.fire({"level": level, "car": car}, at.timestamp())
        while self.jobs:
            await self.jobs.pop()

    async def test_a_fire_nearby_charges_its_car_to_full_once_and_puts_the_limit_back(self):
        self.make(wildfire={"go_to": "1 Main Street, Springfield"})
        await self.look(NOON, state="Stopped")
        await self.fire("watch", NOON)
        self.assertEqual(self.orders, [])
        for m in (1, 2, 3):
            await self.fire("ready", NOON + dt.timedelta(minutes=m))
        self.assertEqual(self.orders, [("limit", 100), "charge_start", ("route", "1 Main Street, Springfield")])
        self.assertEqual((self.kinds(), self.told[0]["text"]), (["car_fire"], "Rover is charging to full and the way out is on its screen"))
        await self.look(NOON + dt.timedelta(hours=7), state="Complete")
        self.assertEqual(len(self.orders), 3)                                                # the fire is still there
        await self.fire("", NOON + dt.timedelta(hours=8))
        await self.look(NOON + dt.timedelta(hours=8), state="Complete")
        self.assertEqual(self.orders[3:], [("limit", 80)])

    async def test_a_restart_during_a_fire_does_not_end_it(self):
        await self.look(NOON, state="Stopped")
        await self.fire("ready", NOON)
        self.make()
        await self.look(NOON + dt.timedelta(hours=9), state="Complete")
        self.assertEqual(self.orders, [("limit", 100), "charge_start"])

    async def test_not_a_car_that_is_not_ours(self):
        await self.look(NOON)
        await self.fire("go", NOON, car="Somebody else's")
        self.assertEqual(self.orders, [])

    # --- all of it ---
    async def test_switched_off_it_only_reminds(self):
        for act in ({"enabled": False}, {"cars": []}, {"cars": ["Another"]}, {"not": ["rain"]}):
            self.make(act)
            self.cars.state.clear()
            self.assertEqual(await self.look(NOON, around=RAIN, fd_window=2), ["car_open"], act)
        self.assertEqual(self.orders, [])

    async def test_lockdown_locks_closes_and_watches(self):
        self.assertEqual(await self.care.lockdown(), {"Rover": ""})
        self.assertEqual(self.orders, ["lock", "close_windows", "sentry_on"])
        await self.care.lifted()
        self.assertEqual(self.orders[3:], ["sentry_off"])
        self.orders.clear()
        self.answers["lock"] = {"ok": False, "why": "it is driving"}
        self.assertEqual((await self.care.lockdown(), self.orders), ({"Rover": "it is driving"}, ["lock"]))


class LockdownWithCars(unittest.IsolatedAsyncioTestCase):
    async def run_gate(self, answer):
        said, calls, store = [], [], {}

        class Store(dict):
            put = dict.__setitem__

        async def say(text, tell=False):
            said.append((text, tell))

        async def lock(on):
            calls.append(on)
            return answer if on else {}
        gate = gatekeeper.Gatekeeper({"gatekeeper": {"enabled": True, "countdown_seconds": 0, "check_seconds": 0.02}}, Store(store), lambda t, p: True,
                                     lambda: {"locks": [{"name": "Front Door", "state": "locked"}], "open": []}, say, lambda *a: None, cars=lock)
        gate.set(True)
        await gate.task
        await gate.cars_task
        gate.set(False)
        await gate.task
        await gate.cars_task
        return said, calls

    async def test_the_cars_are_part_of_it(self):
        said, calls = await self.run_gate({"Rover": "", "Comet": ""})
        self.assertEqual(calls, [True, False])
        self.assertIn(("Rover and Comet are locked too, with Sentry Mode on.", False), said)

    async def test_a_car_that_is_not_locked_is_said_and_texted(self):
        said, _ = await self.run_gate({"Rover": "", "Comet": "somebody is in it"})
        self.assertIn(("Comet is not locked: somebody is in it.", True), said)


if __name__ == "__main__":
    unittest.main()
