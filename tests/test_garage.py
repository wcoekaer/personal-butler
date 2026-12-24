"""The garage door in Apple Home, with a pretend door: it moves only when its position is certain."""
import asyncio
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import garage

OPEN, CLOSED = True, False


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now, self.sensor, self.presses, self.shown = 1000.0, CLOSED, 0, []

        async def look():
            if isinstance(self.sensor, Exception):
                raise self.sensor
            return self.sensor

        async def press():
            self.presses += 1
        self.door = garage.Door(look, press, travel_seconds=20, clock=lambda: self.now)
        self.door.on_change = lambda: self.shown.append(self.door.state())

    async def see(self, sensor, seconds=0):
        self.sensor, self.now = sensor, self.now + seconds
        await self.door.look()


class Moving(Base):
    async def test_open_then_close(self):
        await self.see(CLOSED)
        self.assertEqual(self.door.state(), ("closed", "closed"))
        await self.door.want("open")
        self.assertEqual((self.presses, self.door.state()), (1, ("opening", "open")))
        await self.see(OPEN, 3)                                        # the sensor lets go at once; the door still moves
        self.assertEqual(self.door.state(), ("opening", "open"))
        await self.see(OPEN, 18)
        self.assertEqual(self.door.state(), ("open", "open"))
        await self.door.want("closed")
        self.assertEqual((self.presses, self.door.state()), (2, ("closing", "closed")))
        await self.see(OPEN, 10)
        self.assertEqual(self.door.state(), ("closing", "closed"))
        await self.see(CLOSED, 8)
        self.assertEqual(self.door.state(), ("closed", "closed"))

    async def test_closing_a_closed_door_does_nothing(self):
        """The opener has one button: pressing it here would open the garage. Lockdown asks exactly this."""
        await self.see(CLOSED)
        await self.door.want("closed")
        await self.see(OPEN)
        await self.door.want("open")
        self.assertEqual(self.presses, 0)

    async def test_the_sensor_is_read_again_just_before(self):
        await self.see(OPEN)
        self.sensor = CLOSED                                           # somebody closed it a second ago
        await self.door.want("closed")
        self.assertEqual((self.presses, self.door.state()), (0, ("closed", "closed")))

    async def test_a_second_press_while_it_moves_is_refused(self):
        await self.see(CLOSED)
        await self.door.want("open")
        await self.door.want("open")                                   # the same wish again: fine, no second press
        with self.assertRaises(garage.Refused):
            await self.door.want("closed")
        await self.see(OPEN, 3)
        with self.assertRaises(garage.Refused):
            await self.door.want("closed")
        self.assertEqual(self.presses, 1)

    async def test_two_wishes_at_once_press_once(self):
        await self.see(CLOSED)
        await asyncio.gather(self.door.want("open"), self.door.want("open"))
        self.assertEqual(self.presses, 1)

    async def test_a_door_that_does_not_move_shows_what_the_sensor_says(self):
        await self.see(OPEN)
        await self.door.want("closed")
        with self.assertLogs("jarvis", "WARNING"):
            await self.see(OPEN, 60)
        self.assertEqual(self.door.state(), ("open", "open"))

    async def test_moved_by_hand(self):
        await self.see(CLOSED)
        await self.see(OPEN)
        self.assertEqual(self.door.state(), ("open", "open"))
        self.assertEqual(self.shown, [("closed", "closed"), ("open", "open")])

    async def test_a_press_that_fails_is_not_a_moving_door(self):
        await self.see(CLOSED)

        async def broken():
            raise RuntimeError("no connection")
        self.door.press = broken
        with self.assertRaises(RuntimeError):
            await self.door.want("open")
        self.assertEqual(self.door.state(), ("closed", "closed"))


class NotCertain(Base):
    async def test_it_never_moves(self):
        for sensor in (None, RuntimeError("recorder away")):
            self.sensor = sensor
            await self.door.look()
            self.assertIsNone(self.door.state())
            for wish in ("open", "closed"):
                with self.assertRaises(garage.Refused):
                    await self.door.want(wish)
        self.assertEqual(self.presses, 0)

    async def test_an_old_reading_is_not_certain(self):
        await self.see(CLOSED)
        self.now += 120
        self.assertIsNone(self.door.state())


class Sensor(unittest.IsolatedAsyncioTestCase):
    async def read(self, *sensors):
        async def fetch(session, kind):
            self.assertEqual(kind, "sensors")
            return list(sensors)
        return await garage.nvr_sensor(types.SimpleNamespace(fetch=fetch), "Garage Door Entry")(None)

    async def test_what_counts_as_certain(self):
        good = {"name": "Garage Door Entry", "state": "CONNECTED", "isOpened": True, "openStatusChangedAt": 1798000000000}
        other = dict(good, name="Mudroom Entry", isOpened=False)
        self.assertIs(await self.read(other, good), OPEN)
        self.assertIs(await self.read(dict(good, isOpened=False)), CLOSED)
        for bad in (dict(good, state="DISCONNECTED"), dict(good, isOpened=None),
                    dict(good, openStatusChangedAt=None)):                    # it has never reported a change
            self.assertIsNone(await self.read(bad), bad)
        self.assertIsNone(await self.read(other))
        self.assertIsNone(await self.read(good, good))                        # two with one name


class AppleHome(Base):
    async def asyncSetUp(self):
        from pyhap.accessory_driver import AccessoryDriver
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch("pyhap.accessory_driver.AsyncZeroconf", create=True):
            self.driver = AccessoryDriver(address="127.0.0.1", port=0, loop=asyncio.get_running_loop(),
                                          persist_file=str(Path(tmp.name) / "s"))
        self.acc = garage.accessory(self.driver, "Garage Door", self.door)
        self.driver.add_accessory(self.acc)
        serv = self.acc.get_service("GarageDoorOpener")
        self.current, self.target = serv.get_characteristic("CurrentDoorState"), serv.get_characteristic("TargetDoorState")

    def home(self, value=None):
        """What Apple Home gets back: reading, or writing the wished state."""
        iid = self.acc.iid_manager.get_iid(self.target)
        if value is None:
            return self.driver.get_characteristics(["1.%d" % self.acc.iid_manager.get_iid(self.current), "1.%d" % iid])
        return self.driver.set_characteristics({"characteristics": [{"aid": 1, "iid": iid, "value": value}]}, ("127.0.0.1", 1))

    async def test_open_from_the_home_app(self):
        await self.see(CLOSED)
        self.assertEqual([c["value"] for c in self.home()["characteristics"]], [1, 1])
        self.home(0)
        await asyncio.sleep(.05)
        self.assertEqual((self.presses, self.current.value, self.target.value), (1, 2, 0))
        await self.see(OPEN, 25)
        self.assertEqual((self.current.value, self.target.value), (0, 0))

    async def test_no_position_is_no_response(self):
        await self.see(None)
        self.assertTrue(all(c["status"] != 0 for c in self.home()["characteristics"]))
        self.assertNotEqual(self.home(1)["characteristics"][0]["status"], 0)
        await asyncio.sleep(.05)
        self.assertEqual(self.presses, 0)

    async def test_a_wish_that_fails_later_goes_back(self):
        await self.see(CLOSED)

        async def broken():
            raise RuntimeError("no connection")
        self.door.press = broken
        with self.assertLogs("jarvis", "WARNING"):
            self.home(0)
            await asyncio.sleep(.05)
        self.assertEqual((self.current.value, self.target.value), (1, 1))

    def test_it_is_a_garage_door_to_apple_home(self):
        from pyhap.const import CATEGORY_GARAGE_DOOR_OPENER
        self.assertEqual(self.acc.category, CATEGORY_GARAGE_DOOR_OPENER)      # opening asks for an unlocked phone


class Button(unittest.IsolatedAsyncioTestCase):
    """Without a sensor: one press for one "unlock", and never a claim about where the door is."""
    async def asyncSetUp(self):
        from pyhap.accessory_driver import AccessoryDriver
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch("pyhap.accessory_driver.AsyncZeroconf", create=True), mock.patch.object(garage, "BACK_S", .05)):
            p.start()
            self.addCleanup(p.stop)
        self.now, self.up, self.presses, self.fail = 1000.0, True, 0, False

        async def press():
            if self.fail:
                raise RuntimeError("refused")
            self.presses += 1
        driver = AccessoryDriver(address="127.0.0.1", port=0, loop=asyncio.get_running_loop(), persist_file=str(Path(tmp.name) / "s"))
        self.driver, self.acc = driver, garage.button(driver, "Garage Button", press, lambda: self.up, clock=lambda: self.now)
        driver.add_accessory(self.acc)
        serv = self.acc.get_service("LockMechanism")
        self.current, self.target = serv.get_characteristic("LockCurrentState"), serv.get_characteristic("LockTargetState")

    async def ask(self, value, wait=.02):
        r = self.driver.set_characteristics({"characteristics": [
            {"aid": 1, "iid": self.acc.iid_manager.get_iid(self.target), "value": value}]}, ("127.0.0.1", 1))
        await asyncio.sleep(wait)
        return r is None or r["characteristics"][0]["status"] == 0

    async def test_one_press_and_back(self):
        self.assertTrue(await self.ask(0))
        self.assertEqual((self.presses, self.current.value), (1, 0))
        await asyncio.sleep(.1)
        self.assertEqual((self.presses, self.current.value, self.target.value), (1, 1, 1))

    async def test_lockdown_never_presses(self):
        """Lockdown locks every lock in Apple Home."""
        for _ in range(3):
            self.assertTrue(await self.ask(1))
        self.assertEqual(self.presses, 0)

    async def test_the_same_tap_twice_is_one_press(self):
        await self.ask(0)
        self.now += 2
        self.assertFalse(await self.ask(0))
        self.now += 10
        self.assertTrue(await self.ask(0))
        self.assertEqual(self.presses, 2)

    async def test_no_connection_is_no_response(self):
        self.up = False
        self.assertFalse(self.acc.available)
        self.assertFalse(await self.ask(0))
        self.assertEqual(self.presses, 0)

    async def test_a_press_that_fails_goes_back(self):
        self.fail = True
        with self.assertLogs("jarvis", "WARNING"):
            await self.ask(0, .1)
        self.assertEqual((self.presses, self.current.value, self.target.value), (0, 1, 1))

    def test_apple_home_asks_for_an_unlocked_phone(self):
        from pyhap.const import CATEGORY_DOOR_LOCK
        self.assertEqual(self.acc.category, CATEGORY_DOOR_LOCK)


class SetUp(unittest.TestCase):
    def test_without_a_sensor_it_needs_only_lutron(self):
        cfg = {"homekit": {"garage_door": {"output": "Garage/Garage Door"}}}
        self.assertIsNone(garage.problem(cfg, {"lutron": object()}))
        self.assertIn("feeds.lutron", garage.problem(cfg, {}))
        self.assertIn("output", garage.problem({"homekit": {"garage_door": {}}}, {"lutron": object()}))

    def test_with_a_sensor_it_needs_the_recorder_too(self):
        cfg = {"homekit": {"garage_door": {"output": "Garage/Garage Door", "sensor": "Garage Door Entry"}}}
        both = {"lutron": object(), "protect_nvr": object()}
        self.assertIsNone(garage.problem(cfg, both))
        self.assertIn("feeds.lutron", garage.problem(cfg, {"protect_nvr": object()}))
        self.assertIn("feeds.protect_nvr", garage.problem(cfg, {"lutron": object()}))


if __name__ == "__main__":
    unittest.main()
