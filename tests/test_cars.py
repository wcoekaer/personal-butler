import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import cars
from journal import Journal

TOPIC = "teslaapi/vehicle_data_car1"
NOW = dt.datetime(2026, 6, 10, 14, 0)          # a Wednesday
HOUSE = {"soc": 80, "solar_kw": 0, "house_kw": 1, "rain": "", "phones_home": True}


def reading(at, odo, soc=70, shift="P", locked=True, user=False, state="Disconnected", kw=0, range_=200, amps=48, **open_):
    ms = at.timestamp() * 1000
    return {TOPIC: (json.dumps({"response": {
        "vehicle_state": dict({"timestamp": ms, "odometer": odo, "locked": locked, "is_user_present": user}, **open_),
        "charge_state": {"timestamp": ms, "battery_level": soc, "battery_range": range_, "charging_state": state,
                         "charge_limit_soc": 80, "charger_power": kw, "charge_energy_added": 12.5, "charge_current_request": amps,
                         "charge_current_request_max": 48},
        "drive_state": {"timestamp": ms, "shift_state": shift, "speed": 30 if shift == "D" else 0}}}), at)}


class Cars(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.journal = Journal(Path(self.dir.name) / "j.sqlite3")
        self.addCleanup(self.journal.db.close)
        self.cars = cars.CarLog({"cars": {"enabled": True, "wifi": {"Rover": "rover-wifi"}}}, self.journal, {TOPIC: "Rover"})

    def look(self, at, odo, around=None, **k):
        return self.cars.check(reading(at, odo, **k), at.timestamp(), dict(HOUSE, **(around or {})))

    def wifi(self, at, **k):
        self.cars.on_wifi([dict({"hostname": "Rover-WiFi"}, **k)], at.timestamp())

    def kinds(self, events):
        return [e["kind"] for e in events]

    def test_a_trip_with_miles_and_battery(self):
        self.wifi(NOW)
        self.look(NOW, 100.0, soc=70)
        self.assertEqual(self.look(NOW + dt.timedelta(minutes=5), 100.0, shift="D", soc=70), [])
        self.assertTrue(self.cars.driving())
        self.look(NOW + dt.timedelta(minutes=10), 106.0, shift="D", soc=68)
        ev = self.look(NOW + dt.timedelta(minutes=20), 112.4, soc=66)
        self.assertEqual([(e["kind"], e["miles"], e["used"], e["from_home"]) for e in ev], [("car_trip", 12.4, 4, True)])
        self.assertEqual(ev[0]["text"], "Rover drove 12 miles, 2:05 PM to 2:20 PM, using 4%")
        self.assertFalse(self.cars.driving())

    def test_a_trip_between_two_readings_is_seen_from_the_odometer(self):
        self.look(NOW, 100.0)
        ev = self.look(NOW + dt.timedelta(minutes=40), 108.0, soc=67)
        self.assertEqual([(e["kind"], e["miles"]) for e in ev], [("car_trip", 8.0)])

    def test_the_first_reading_is_not_a_trip(self):
        self.assertEqual(self.look(NOW, 7231.4), [])

    def test_the_same_reading_twice_counts_once(self):
        self.look(NOW, 100.0)
        r = reading(NOW, 100.0)
        self.assertEqual(self.cars.check(r, (NOW + dt.timedelta(minutes=9)).timestamp(), HOUSE), [])

    def test_home_needs_the_wifi_after_it_stopped(self):
        home = lambda minutes: self.cars.home("Rover", (NOW + dt.timedelta(minutes=minutes)).timestamp())
        self.assertIsNone(home(0))
        self.wifi(NOW)
        self.look(NOW, 100.0)
        self.assertIs(home(1), True)
        self.look(NOW + dt.timedelta(minutes=5), 100.0, shift="D")
        self.assertIs(home(6), False)
        self.look(NOW + dt.timedelta(minutes=30), 115.0)
        self.look(NOW + dt.timedelta(minutes=50), 115.0)
        self.assertIsNone(home(50))                                                # its rhythm is not known yet: no guess
        self.assertIs(home(30 + 37 * 60), False)                                   # a day and a half without a sign
        self.wifi(NOW + dt.timedelta(minutes=51), is_wired=True)                 # something else with that name on a cable
        self.assertIsNone(home(52))
        self.wifi(NOW + dt.timedelta(minutes=52))
        self.assertIs(home(53), True)

    def test_every_car_has_its_own_rhythm(self):
        start = NOW - dt.timedelta(days=9)
        for name, hours in (("Awake", 0.25), ("Sleeper", 24)):
            self.cars.wifi = {name: "rover-wifi"}
            t = start
            while t <= NOW:
                self.wifi(t)
                t += dt.timedelta(hours=hours)
            self.cars.state[name]["stopped"] = (NOW + dt.timedelta(hours=1)).timestamp()        # it drove, and parked somewhere
        self.cars.wifi = {"Awake": "x", "Sleeper": "y"}
        later = (NOW + dt.timedelta(hours=2)).timestamp()
        self.assertEqual((self.cars.home("Awake", later), self.cars.home("Sleeper", later)), (False, None))

    def test_an_open_door_after_a_while_and_at_once_with_rain(self):
        self.assertEqual(self.look(NOW, 100.0, df=1), [])
        self.assertEqual(self.look(NOW + dt.timedelta(minutes=5), 100.0, df=1), [])
        later = NOW + dt.timedelta(minutes=16)
        self.assertEqual([e["text"] for e in self.look(later, 100.0, df=1)], ["Rover is parked with a door open"])
        self.assertEqual(self.look(later + dt.timedelta(minutes=5), 100.0, df=1), [])
        ev = self.look(later + dt.timedelta(minutes=6), 100.0, {"rain": "rain is on its way"}, df=1)
        self.assertEqual([e["text"] for e in ev], ["Rover is parked with a door open, and rain is on its way"])

    def test_nobody_is_told_about_a_door_while_somebody_sits_in_it(self):
        self.look(NOW, 100.0, df=1, user=True)
        self.assertEqual(self.look(NOW + dt.timedelta(minutes=30), 100.0, df=1, user=True), [])

    def test_unlocked_matters_only_away_from_home(self):
        self.wifi(NOW)
        self.cars.state["Rover"].update(wifi_since=(NOW - dt.timedelta(days=9)).timestamp(), unseen=600)        # always on the Wi-Fi at home
        self.look(NOW, 100.0, locked=False)
        self.assertEqual(self.look(NOW + dt.timedelta(minutes=40), 100.0, locked=False), [])
        self.look(NOW + dt.timedelta(minutes=60), 120.0, locked=False)
        ev = self.look(NOW + dt.timedelta(minutes=95), 120.0, locked=False)
        self.assertEqual([e["text"] for e in ev], ["Rover is not locked, and it's not at home"])

    def test_not_plugged_in_in_the_evening(self):
        evening = NOW.replace(hour=20, minute=5)
        self.wifi(NOW)
        self.look(NOW, 100.0, soc=30)
        self.assertEqual(self.kinds(self.look(evening, 100.0, soc=30)), ["car_charge"])
        self.assertEqual(self.look(evening + dt.timedelta(minutes=5), 100.0, soc=30), [])                 # once an evening
        self.assertEqual(self.kinds(self.look(evening + dt.timedelta(days=1), 100.0, soc=30)), ["car_charge"])
        self.assertEqual(self.look(evening + dt.timedelta(days=2), 100.0, soc=30, state="Stopped"), [])    # plugged in

    def test_enough_for_tomorrow_is_learned(self):
        self.cars.state["Rover"] = {"since": (NOW - dt.timedelta(days=40)).timestamp()}
        for i in range(1, 36):
            day = (NOW - dt.timedelta(days=i)).replace(hour=8, minute=10)
            if day.weekday() == 3:                                                 # 90 miles every Thursday
                self.journal.event({"kind": "car_trip", "vehicle": "Rover", "miles": 90, "began": day.timestamp()}, now=day.timestamp())
        habit = self.cars.habit("Rover", (NOW + dt.timedelta(days=1)).date(), NOW.timestamp())
        self.assertEqual(habit, {"share": 1.0, "miles": 90, "leaves": 490})
        self.wifi(NOW)
        self.look(NOW, 100.0, soc=50, range_=140)
        ev = self.look(NOW.replace(hour=20, minute=5), 100.0, soc=50, range_=140)
        self.assertEqual([e["text"] for e in ev], ["Rover is at 50% and not plugged in. You usually drive about 90 miles with it on a Thursday"])

    def test_no_habit_from_a_few_days(self):
        self.look(NOW, 100.0)
        self.assertIsNone(self.cars.habit("Rover", NOW.date(), (NOW + dt.timedelta(days=5)).timestamp()))

    def test_charging_against_the_house_battery_and_with_spare_sun(self):
        self.wifi(NOW)
        ev = self.look(NOW, 100.0, {"soc": 35}, state="Charging", kw=11)
        self.assertEqual([e["text"] for e in ev], ["Rover is charging with 11 kilowatts, and the house battery is down to 35%"])
        ev = self.look(NOW + dt.timedelta(minutes=30), 100.0, {"soc": 99, "solar_kw": 9, "house_kw": 2}, soc=55)
        self.assertEqual(self.kinds(ev), ["car_sun"])
        self.assertIn("7 kilowatts of sun to spare", ev[0]["text"])

    def test_a_charge_is_logged(self):
        self.look(NOW, 100.0, soc=50, state="Charging", kw=11)
        ev = self.look(NOW + dt.timedelta(hours=2), 100.0, soc=79, state="Complete")
        self.assertEqual([(e["kind"], e["text"], e["kwh"]) for e in ev], [("car_charged", "Rover charged from 50% to 79%", 12.5)])

    def test_driving_at_night_while_the_phones_are_home(self):
        night = NOW.replace(hour=2)
        self.wifi(night)
        self.look(night, 100.0)
        self.assertEqual(self.kinds(self.look(night + dt.timedelta(minutes=5), 100.2, shift="D")), ["car_moving"])
        self.assertEqual(self.look(night + dt.timedelta(minutes=10), 103.0, shift="D"), [])

    def test_driving_home_at_night_wakes_nobody(self):
        night = NOW.replace(hour=2)
        self.look(night, 100.0)                                                    # not known to be home
        self.assertEqual(self.look(night + dt.timedelta(minutes=5), 100.2, shift="D"), [])

    def test_two_cars_with_one_name_are_told_apart_by_address(self):
        self.cars.wifi = {"Rover": "02:00:00:00:00:01"}
        self.cars.on_wifi([{"hostname": "Rover", "mac": "02:00:00:00:00:02"}], NOW.timestamp())
        self.assertIsNone(self.cars.home("Rover", NOW.timestamp()))
        self.cars.on_wifi([{"hostname": "Rover", "mac": "02:00:00:00:00:01", "is_wired": True}], NOW.timestamp())
        self.assertTrue(self.cars.home("Rover"))

    def test_no_alarm_when_the_phones_are_out_too(self):
        night = NOW.replace(hour=2)
        self.wifi(night)
        self.look(night, 100.0)
        self.assertEqual(self.look(night + dt.timedelta(minutes=5), 100.2, {"phones_home": False}, shift="D"), [])

    def test_state_survives_a_restart_and_words_for_questions(self):
        self.wifi(NOW)
        self.look(NOW, 100.0, soc=71)
        again = cars.CarLog({"cars": {"enabled": True, "wifi": {"Rover": "rover-wifi"}}}, self.journal, {TOPIC: "Rover"})
        self.assertEqual(again.lines(), "\n- Rover: at home, 71%, not plugged in (as of 2:00 PM)")

    def test_off_unless_enabled(self):
        off = cars.CarLog({}, self.journal, {TOPIC: "Rover"})
        self.assertEqual((off.check(reading(NOW, 1.0), NOW.timestamp()), off.lines(), off.week(NOW.timestamp())), ([], "", []))


if __name__ == "__main__":
    unittest.main()
