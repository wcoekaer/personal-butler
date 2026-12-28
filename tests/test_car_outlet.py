"""The outlets of a Cybertruck in Apple Home (car_outlet.py), with a pretend car."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import car_outlet


class Outlet(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from pyhap.accessory_driver import AccessoryDriver
        self.orders, self.kept, self.answer, self.hold = [], [], {"ok": True, "why": ""}, None

        async def order(on):
            self.orders.append(on)
            if self.hold:
                await self.hold.wait()
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch("pyhap.accessory_driver.AsyncZeroconf"):
            self.driver = AccessoryDriver(address="127.0.0.1", port=51999, loop=asyncio.get_running_loop(), persist_file=str(Path(folder.name) / "x.state"))
        self.acc = car_outlet.accessory(self.driver, "Cybertruck Outlet", order, False, self.kept.append)
        self.driver.add_accessory(self.acc)
        serv = self.acc.get_service("Outlet")
        self.on, self.in_use = serv.get_characteristic("On"), serv.get_characteristic("OutletInUse")

    async def tap(self, value, wait=.02):
        self.driver.set_characteristics({"characteristics": [{"aid": 1, "iid": self.acc.iid_manager.get_iid(self.on), "value": value}]}, ("127.0.0.1", 1))
        await asyncio.sleep(wait)

    async def test_on_and_off(self):
        await self.tap(True)
        self.assertEqual((self.orders, self.on.value, self.in_use.value), ([True], True, True))
        await self.tap(False)
        self.assertEqual((self.orders, self.on.value, self.in_use.value, self.kept), ([True, False], False, False, [True, False]))

    async def test_refused_goes_back(self):
        for answer in ({"ok": False, "why": "it is driving"}, RuntimeError("x")):
            self.answer = answer
            with self.assertLogs("jarvis", "WARNING"):
                await self.tap(True)
            self.assertEqual((self.on.value, self.in_use.value, self.kept), (False, False, []))

    async def test_a_change_of_mind_while_the_car_wakes(self):
        self.hold = asyncio.Event()
        await self.tap(True)
        await self.tap(False)
        self.assertEqual(self.orders, [True])                    # one at a time
        self.hold.set()
        await asyncio.sleep(.02)
        self.assertEqual((self.orders, self.on.value), ([True, False], False))

    async def test_off_is_sent_even_when_it_looks_off(self):
        """It may have been turned on in the car."""
        await self.tap(False)
        self.assertEqual(self.orders, [False])

    async def test_it_is_an_outlet_to_apple_home(self):
        from pyhap.const import CATEGORY_OUTLET
        self.assertEqual((self.acc.category, self.acc.display_name), (CATEGORY_OUTLET, "Cybertruck Outlet"))


class Settings(unittest.TestCase):
    def test_what_is_missing(self):
        def ask(c, act={"ssh": {"host": "tesla-host.example.com"}}):
            return car_outlet.problem({"homekit": {"car_outlet": c}, "cars": {"act": act}})
        self.assertIsNone(ask({"car": "Rover"}))
        self.assertIsNone(ask({"car": "Rover", "turns_on": "cabin_and_bed"}))
        self.assertIn("car_outlet.car", ask({}))
        self.assertIn("turns_on", ask({"car": "Rover", "turns_on": True}))
        self.assertIn("cars.act.ssh", ask({"car": "Rover"}, {}))


if __name__ == "__main__":
    unittest.main()
