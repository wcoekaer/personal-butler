"""The gate on the server between Jarvis and the cars (tools/car-gate/jarvis_car.py)."""
import importlib.util
import json
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("jarvis_car", Path(__file__).parent.parent / "tools/car-gate/jarvis_car.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

PARKED = {"at": 1.0, "gear": "P", "speed": False, "inside": False, "locked": False, "sentry": False, "windows": True, "doors": False, "trunks": False, "keeper": "off",
          "climate": False, "inside_c": 10.0, "charge": "Stopped", "soc": 60, "limit": 80, "amps": 48, "amps_max": 48}
EFFECT = {"lock": {"locked": True}, "close_windows": {"windows": False}, "sentry_on": {"sentry": True}, "sentry_off": {"sentry": False}, "charge_start": {"charge": "Charging"},
          "charge_stop": {"charge": "Stopped"}, "climate_on": {"climate": True}, "climate_off": {"climate": False}}


class Fake:
    """A car that does what it is told, unless `deaf`."""
    def __init__(self, asleep=False, deaf=False, wakes=True, **state):
        self.state, self.asleep, self.deaf, self.wakes, self.orders, self.woken = dict(PARKED, **state), asleep, deaf, wakes, [], 0

    def sleep(self, s):
        pass

    def look(self):
        return None if self.asleep else dict(self.state)

    def wake(self):
        self.woken += 1
        self.asleep = not self.wakes
        return self.wakes

    def order(self, do, args):
        self.orders.append((do, args.get("value")))
        if not self.deaf:
            self.state.update(EFFECT.get(do) or {do: args.get("value")})


class Gate(unittest.TestCase):
    def ask(self, fake, do, mine=None, conf=None, **args):
        return gate.serve(fake, dict(args, do=do), {} if mine is None else mine, conf or {}, "2026-06-10")

    def test_it_locks_and_looks_whether_it_is_so(self):
        car = Fake()
        self.assertEqual((self.ask(car, "lock")["ok"], car.orders), (True, [("lock", None)]))
        out = self.ask(Fake(deaf=True), "lock")
        self.assertEqual((out["ok"], out["why"]), (False, "it took the order, but it doesn't show"))

    def test_nothing_that_opens_unlocks_or_starts_a_car(self):
        for do in ("unlock", "door_unlock", "vent", "remote_start_drive", "actuate_trunk", "open_tonneau", "set_valet_mode", "erase_user_data", None, ["lock"], ""):
            car = Fake()
            with self.assertRaises((gate.Refused, TypeError)):
                self.ask(car, do)
            self.assertEqual(car.orders, [])
        sent = {name for name, _ in gate.ACTIONS.values()}
        self.assertFalse({x for x in sent if "unlock" in x or "trunk" in x or "tonneau" in x or "start_drive" in x or "homelink" in x})
        self.assertEqual(gate.ACTIONS["close_windows"][1]({"command": "vent", "value": "vent"}), {"command": "close"})

    def test_never_while_driving(self):
        for state in ({"gear": "D"}, {"gear": "R"}, {"gear": "N"}, {"gear": None, "speed": True}):
            for do in gate.ACTIONS:
                car = Fake(**state)
                out = self.ask(car, do, conf={"outlets": ["Rover"]}, car="Rover", value={"route": "1 Main Street, Springfield", "limit": 60, "outlets": "off"}.get(do, 10))
                self.assertEqual((out["ok"], out["why"], car.orders), (False, "it is driving", []))

    def test_not_with_somebody_or_an_animal_in_it(self):
        for do in ("lock", "close_windows", "sentry_on", "climate_on"):
            car = Fake(inside=True)
            self.assertEqual((self.ask(car, do)["why"], car.orders), ("somebody is in it", []))
        for mode in ("dog", "camp", "on"):
            car = Fake(keeper=mode)
            self.assertEqual((self.ask(car, "close_windows")["ok"], car.orders), (False, []))

    def test_what_is_so_already_is_not_ordered_again(self):
        car = Fake(locked=True, windows=False)
        self.assertEqual([self.ask(car, do)["why"] for do in ("lock", "close_windows")], ["already", "already"])
        self.assertEqual(car.orders, [])

    def test_a_look_does_not_wake_a_car_by_itself(self):
        car = Fake(asleep=True)
        self.assertEqual((self.ask(car, "look")["why"], car.woken), ("asleep", 0))
        self.assertTrue(self.ask(car, "look", wake=True)["ok"])
        self.assertEqual(car.woken, 1)

    def test_it_wakes_a_car_to_do_something_but_not_all_day(self):
        car, mine = Fake(asleep=True), {}
        self.assertTrue(self.ask(car, "lock", mine)["ok"])
        self.assertEqual((car.woken, mine["wakes"]), (1, 1))
        with self.assertRaises(gate.Refused):
            self.ask(Fake(asleep=True), "lock", mine, {"wakes_per_day": 1})
        with self.assertRaises(gate.Refused):
            self.ask(Fake(asleep=True, wakes=False), "lock")

    def test_a_limit_for_the_day(self):
        mine = {}
        self.ask(Fake(), "lock", mine, {"orders_per_day": 1})
        car = Fake()
        with self.assertRaises(gate.Refused):
            self.ask(car, "lock", mine, {"orders_per_day": 1})
        self.assertEqual(car.orders, [])
        self.assertTrue(gate.serve(Fake(), {"do": "lock"}, mine, {"orders_per_day": 1}, "2026-06-11")["ok"])

    def test_numbers_have_bounds(self):
        for do, value in (("limit", 101), ("limit", 49), ("limit", "80"), ("limit", True), ("limit", 80.5), ("amps", 4), ("amps", 500), ("amps", None)):
            with self.assertRaises(gate.Refused):
                self.ask(Fake(), do, value=value)
        self.assertEqual(self.ask(Fake(amps_max=16), "amps", value=20)["why"], "more than this plug gives")
        self.assertTrue(self.ask(Fake(), "limit", value=100)["ok"])

    def test_an_address_is_only_an_address(self):
        for value in ("https://example.com/x", "", "a\nb c d e", "x" * 201, 5):
            with self.assertRaises(gate.Refused):
                self.ask(Fake(), "route", value=value)
        car = Fake()
        self.assertTrue(self.ask(car, "route", value="1 Main Street, Springfield")["ok"])
        self.assertEqual(car.orders, [("route", "1 Main Street, Springfield")])

    def test_outlets_only_for_the_cars_that_have_them(self):
        conf = {"outlets": ["Rover"]}
        for value in ("off", "cabin", "cabin_and_bed"):
            car = Fake(inside=True)
            self.assertTrue(self.ask(car, "outlets", conf=conf, car="Rover", value=value)["ok"])
            self.assertEqual(car.orders, [("outlets", value)])
            self.assertEqual(gate.ACTIONS["outlets"][1]({"value": value}), {"outlet_request": value})
        for conf_, name, value in ((conf, "Other", "off"), (conf, None, "off"), ({}, "Rover", "off"), (conf, "Rover", "on"), (conf, "Rover", None), (conf, "Rover", ["off"])):
            car = Fake()
            with self.assertRaises(gate.Refused):
                self.ask(car, "outlets", conf=conf_, car=name, value=value)
            self.assertEqual(car.orders, [])

    def test_outlets_stay_off_on_a_low_battery(self):
        conf = {"outlets": ["Rover"]}
        self.assertEqual(self.ask(Fake(soc=20), "outlets", conf=conf, car="Rover", value="cabin")["why"], "the battery is too low")
        self.assertTrue(self.ask(Fake(soc=20), "outlets", conf=conf, car="Rover", value="off")["ok"])
        self.assertTrue(self.ask(Fake(soc=20, charge="Charging"), "outlets", conf=conf, car="Rover", value="cabin")["ok"])

    def test_sentry_goes_off_only_when_it_was_turned_on_from_here(self):
        car, mine = Fake(sentry=True), {}
        self.assertEqual((self.ask(car, "sentry_on", mine)["why"], self.ask(car, "sentry_off", mine)["ok"]), ("already", False))
        car = Fake()
        self.assertTrue(self.ask(car, "sentry_on", mine)["ok"])
        self.assertTrue(self.ask(car, "sentry_off", mine)["ok"])
        self.assertFalse(self.ask(Fake(sentry=True), "sentry_off", mine)["ok"])

    def test_what_it_tells_has_no_place_and_no_vin(self):
        raw = {"vin": "SECRETVIN", "display_name": "Rover", "drive_state": {"latitude": 1.25, "longitude": 2.5, "shift_state": None, "timestamp": 5000},
               "vehicle_state": {"locked": True, "fd_window": 2, "vehicle_name": "Rover"}, "charge_state": {"battery_level": 50}, "climate_state": {"climate_keeper_mode": "dog"}}
        s = gate.compact(raw)
        self.assertEqual((s["at"], s["windows"], s["keeper"], s["locked"]), (5.0, True, "dog", True))
        self.assertFalse(any(x in json.dumps(s) for x in ("SECRETVIN", "1.25", "2.5", "Rover")))


if __name__ == "__main__":
    unittest.main()
