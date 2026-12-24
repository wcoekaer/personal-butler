"""What is usual at this time of day, learned from the journal (normal.py)."""
import asyncio
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import normal
from journal import Journal
from test_desk import Base as DeskBase

NOW = dt.datetime(2026, 12, 2, 10, 0)                # a Wednesday


def person(camera="Gate", kind="person"):
    return {"kind": "detection", "camera": "c-" + camera, "camera_name": camera, "types": [kind]}


class Normal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.journal = Journal(Path(tmp.name) / "journal.sqlite3")
        self.normal = normal.Normal({"normal": {"enabled": True}}, self.journal, lambda: NOW)

    def days(self, n, hour, camera="Gate", every=1, minute=0):
        for i in range(1, n + 1, every):
            at = (NOW - dt.timedelta(days=i)).replace(hour=hour, minute=minute)
            self.journal.event(person(camera), now=at.timestamp())

    def at(self, hour, minute=0, ev=None):
        return self.normal.verdict(ev or person(), NOW.replace(hour=hour, minute=minute))[0]

    def test_the_usual_and_the_exception(self):
        self.days(30, 10)
        self.assertEqual(self.at(10, 45), "usual")
        self.assertEqual(self.at(3), "unusual")
        what, why = self.normal.verdict(person(), NOW.replace(hour=3))
        self.assertIn("Gate camera at 3:00 AM", why)
        self.assertIn("never happened around this time", why)

    def test_now_and_then_is_neither(self):
        self.days(30, 10)
        self.days(30, 15, every=4)
        self.assertEqual(self.at(15), "")

    def test_midnight_is_no_border(self):
        self.days(30, 23, minute=50)
        self.assertEqual(self.at(0, 20), "usual")

    def test_not_enough_days_is_no_judgment(self):
        self.days(9, 10)
        self.assertEqual((self.at(10), self.at(3)), ("", ""))
        self.assertEqual(self.at(3, ev=person("New camera")), "")

    def test_other_things_and_switched_off(self):
        self.days(30, 10)
        self.assertEqual(self.at(3, ev={"kind": "drone"}), "")
        self.assertEqual(self.at(3, ev=person(kind="animal")), "")
        self.assertEqual(self.at(3, ev=person(kind="vehicle")), "")                  # vehicles were never written down: unknown, not unusual
        for i in range(1, 31):
            self.journal.event(person("Street", "vehicle"), now=(NOW - dt.timedelta(days=i)).timestamp())
        self.normal.learn()
        self.assertEqual(self.at(3, ev=person(kind="vehicle")), "unusual")          # now it means that this camera saw none
        self.assertEqual(normal.Normal({}, self.journal).verdict(person(), NOW), ("", ""))


class Alerts(DeskBase):
    async def fire(self, verdict, camera="Gate", away=False):
        self.cfg["alerts"][0]["usual"] = "hold"
        self.cfg["alerts"].append({"name": "unusual", "kind": "unusual", "messages": ["{text}."]})
        alerter = self.make()
        alerter.desk.normal = mock.Mock(verdict=lambda ev, now: verdict)
        alerter.desk.presence = mock.Mock(away=lambda: away, speakers=lambda normal: normal)
        task = asyncio.ensure_future(alerter.run())
        await asyncio.sleep(0.01)
        alerter.submit(person(camera))
        await asyncio.sleep(0.15)
        task.cancel()
        return alerter

    async def test_the_routine_stays_quiet(self):
        a = await self.fire(("usual", "on most days"))
        self.assertEqual((self.spoken, a.sms.forwarded), ([], []))

    async def test_not_when_nobody_is_home(self):
        a = await self.fire(("usual", "on most days"), away=True)
        self.assertEqual((self.spoken, len(a.sms.forwarded)), ([], 1))

    async def test_the_exception_is_said_once(self):
        await self.fire(("unusual", "Somebody at the Gate camera at 3:00 AM"))
        self.assertEqual(self.spoken, ["Someone at the gate. That's unusual for this hour."])

    async def test_also_for_a_camera_without_a_rule(self):
        await self.fire(("unusual", "Somebody at the Pond camera at 3:00 AM"), camera="Pond")
        self.assertEqual(self.spoken, ["Somebody at the Pond camera at 3:00 AM."])


if __name__ == "__main__":
    unittest.main()
