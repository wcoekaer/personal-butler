"""Quiet for the people who live here, and never for anybody else (known.py)."""
import asyncio
import datetime as dt
import unittest
from unittest import mock

import known
from tap import TAP
from test_desk import Base as DeskBase
from test_presence import Kept

NOON = dt.datetime(2026, 6, 1, 12, 0).timestamp()
CFG = {"known": {"enabled": True, "people": [{"name": "Sam", "face": "Sam S", "phones": ["02:00:00:00:00:01"], "cars": ["Blue"]}],
                 "near": {"Gate": ["Street AP"], "Yard": ["Barn AP"]}, "wait_seconds": 0.3}}
POINTS = {"ap1": "Street AP", "ap2": "Den AP", "ap3": "Barn AP"}


def phone(point="ap2", mac="02:00:00:00:00:01", **more):
    return dict({"mac": mac, "hostname": "iPhone", "ap_mac": point, "is_wired": False}, **more)


class Clues(unittest.TestCase):
    def setUp(self):
        self.now, self.kept = NOON, Kept()
        self.k = self.make()

    def make(self, **more):
        return known.Known({"known": dict(CFG["known"], **more)}, self.kept, lambda: self.now)

    def poll(self, *clients, minutes=1.0):
        self.now += 60 * minutes
        self.k.on_clients(list(clients), self.now, POINTS)

    def away(self, minutes):
        for _ in range(int(minutes)):
            self.poll()

    def quiet(self, camera="Gate", people=1):
        return self.k.verdict(camera, people)[0]

    def test_nothing_is_known_at_first(self):
        self.assertEqual(self.k.verdict("Gate", 1), ("", ""))

    def test_being_home_is_no_clue(self):
        self.poll(phone("ap2"))
        self.poll(phone("ap2"))
        self.assertEqual(self.quiet(), "")

    def test_a_phone_next_to_the_camera(self):
        self.poll(phone("ap1"))
        self.assertEqual(self.k.verdict("gate", 1), ("quiet", "Sam (phone at Street AP)"))
        self.assertEqual(self.quiet("Yard"), "")                       # somebody else is over there
        self.assertEqual(self.quiet("Hall"), "")                       # a camera without neighbors
        self.now += 121
        self.assertEqual(self.quiet(), "")                             # that was two minutes ago

    def test_a_phone_that_the_gateway_saw_long_ago(self):
        self.poll(phone("ap1", last_seen=self.now - 400))
        self.assertEqual(self.quiet(), "")

    def test_not_at_night(self):
        for hour, expected in ((21, "quiet"), (22, ""), (2, ""), (5, ""), (6, "quiet")):
            self.now = dt.datetime(2026, 6, 1, hour, 30).timestamp()
            self.poll(phone("ap1"), minutes=0)
            self.assertEqual(self.quiet(), expected, hour)

    def test_coming_home(self):
        self.poll(phone())
        self.away(25)
        self.poll(phone("ap2"))
        self.assertEqual((self.quiet(), self.quiet("Yard"), self.quiet("Hall")), ("quiet",) * 3)
        self.now += 601
        self.assertEqual(self.quiet(), "")

    def test_a_phone_that_dozed_off(self):
        self.poll(phone())
        self.away(10)
        self.poll(phone())
        self.assertEqual(self.quiet(), "")

    def test_nobody_was_looking_while_it_was_gone(self):
        self.poll(phone())
        self.poll(phone(), minutes=90)                                  # the gateway did not answer
        self.assertEqual(self.quiet(), "")
        self.now += 5400
        self.k = self.make()                                           # or Jarvis was off
        self.poll(phone())
        self.assertEqual(self.quiet(), "")

    def test_a_name_that_fits_two_phones(self):
        self.k = self.make(people=[{"name": "Sam", "phones": ["iPhone"]}])
        self.poll(phone("ap1"), phone("ap1", mac="02:00:00:00:00:02"))
        self.assertEqual(self.quiet(), "")
        self.poll(phone("ap1"))
        self.assertEqual(self.quiet(), "quiet")

    def test_the_phone_of_a_guest(self):
        self.poll(phone("ap1", mac="02:00:00:00:00:02"))
        self.assertEqual(self.quiet(), "")

    def test_a_face(self):
        self.k.faces(["Alex"])
        self.assertEqual(self.quiet(), "")
        self.k.faces(["Sam S"])
        self.assertEqual(self.quiet(), "quiet")

    def test_cars(self):
        self.k.car("Alex", "Green")
        self.assertEqual(self.quiet(), "")
        self.k.car("Sam", "Blue")
        self.assertEqual(self.quiet(), "quiet")
        self.now += 700
        self.k.parked = lambda car: self.now - 60 if car == "Blue" else None
        self.assertEqual(self.k.verdict("Gate", 1), ("quiet", "Sam (Blue just parked)"))
        self.k.parked = lambda car: self.now - 700
        self.assertEqual(self.quiet(), "")

    def test_more_people_than_we_know(self):
        self.k.faces(["Sam S"])
        self.k.car("Sam", "Blue")                                      # two clues, still one person
        self.assertEqual([self.quiet(people=n) for n in (None, 0, 1, 2, 5)], ["quiet"] * 3 + ["with"] * 2)

    def test_where_a_phone_is(self):
        self.assertEqual(self.k.where(), "")
        self.poll(phone("ap2", signal=-54), phone("ap1", mac="02:00:00:00:00:02", signal=-40))        # and a guest's
        self.poll(phone("ap2", signal=-54))
        self.assertIn("\n- Sam's phone is on the Wi-Fi access point Den AP since Monday 12:01 PM, strong signal", self.k.where())
        self.assertNotIn("Street AP", self.k.where())
        self.poll(phone("ap3", signal=-75))
        self.assertIn("Barn AP since Monday 12:03 PM, weak signal", self.k.where())

    def test_where_after_a_restart(self):
        self.poll(phone("ap2"))
        self.now += 600
        self.k = self.make()
        self.poll(phone("ap2"))
        self.assertIn("Den AP since Monday 12:01 PM", self.k.where())

    def test_where_is_not_told_from_old_news(self):
        self.poll(phone("ap2"))
        self.away(5)
        self.assertIn("last seen 5 minutes ago", self.k.where())
        self.away(15)
        self.assertEqual(self.k.where(), "")                           # gone
        self.poll(phone("ap2"))
        self.now += known.BLIND_S + 1
        self.assertEqual(self.k.where(), "")                           # the gateway does not answer

    def test_off(self):
        for off in ({"enabled": False}, {"people": []}):
            self.k = self.make(**off)
            self.k.faces(["Sam S"])
            self.poll(phone("ap2"))
            self.assertEqual((self.quiet(), self.k.where()), ("", ""), off)


class Alerts(DeskBase):
    def setUp(self):
        super().setUp()
        self.cfg.update(CFG)
        self.cfg["alerts"][0]["known"] = "quiet"
        self.cfg["alerts"].append({"name": "delivery", "kind": "delivery", "messages": ["{company} is here."], "cooldown_minutes": 60})
        self.alerter = self.make()
        self.known, self.sight = self.alerter.desk.known, self.alerter.desk.sight
        self.known.is_night = lambda: False
        self.found = None

        async def look():
            return self.found
        self.sight.notice = lambda ev: asyncio.ensure_future(look()) if ev.get("kind") == "detection" else None

    async def fire(self, *steps, wait=0.5):
        task = asyncio.ensure_future(self.alerter.run())
        await asyncio.sleep(0.01)
        for step in steps:
            if callable(step):
                step()
            elif isinstance(step, dict):
                self.alerter.submit(step)
            else:
                await asyncio.sleep(step)
        await asyncio.sleep(wait)
        task.cancel()
        return self.spoken

    PERSON = {"kind": "detection", "types": ["person"], "camera_name": "Gate", "camera": "1"}

    async def test_a_stranger_is_announced(self):
        self.assertEqual(await self.fire(self.PERSON), ["Someone at the gate."])

    async def test_one_of_us_is_not(self):
        self.known.faces(["Sam S"])
        self.assertEqual(await self.fire(self.PERSON), [])
        self.assertIn("Sam (face)", [x["why"] for x in TAP.recent() if x["k"] == "hold"])

    async def test_no_text_message_either(self):
        self.known.faces(["Sam S"])
        with mock.patch.object(self.alerter.sms, "forward") as forward:
            await self.fire(self.PERSON)
        forward.assert_not_called()

    async def test_a_stranger_right_after_one_of_us(self):
        self.known.faces(["Sam S"])
        self.assertEqual(await self.fire(self.PERSON, 0.1, lambda: self.known.clues.clear(), dict(self.PERSON)), ["Someone at the gate."])

    async def test_a_face_that_comes_a_little_later(self):
        self.assertEqual(await self.fire(self.PERSON, 0.1, lambda: self.known.faces(["Sam S"])), [])

    async def test_at_night_there_is_no_waiting(self):
        self.known.is_night, self.known.wait_s = (lambda: True), 60
        self.assertEqual(await self.fire(self.PERSON, wait=0.15), ["Someone at the gate."])

    async def test_somebody_is_with_us(self):
        self.known.faces(["Sam S"])
        self.found = {"people": 2, "text": "Two people.", "company": ""}
        self.assertEqual(await self.fire(self.PERSON), ["Someone's with you at the Gate camera."])

    async def test_a_delivery_while_we_are_here(self):
        self.known.faces(["Sam S"])
        self.found = {"people": 1, "text": "A driver with a box.", "company": "UPS"}
        self.assertEqual(await self.fire(self.PERSON), ["Someone at the gate. It looks like UPS."])

    async def test_one_visit_is_one_line(self):
        truck = {"kind": "delivery", "camera_name": "Gate", "camera": "1", "device": "delivery:UPS", "company": "UPS", "text": "x"}

        def seen():
            self.sight.truck = ("UPS", self.sight.clock())
        self.assertEqual(await self.fire(seen, truck, 0.05, self.PERSON, 0.1, truck), ["UPS is here."])

    async def test_a_company_that_is_recognized_while_it_waits(self):
        def seen():
            self.sight.truck = ("FedEx", self.sight.clock())
        self.assertEqual(await self.fire(self.PERSON, 0.05, seen), ["Someone at the gate. It looks like FedEx."])

    async def test_a_rule_that_does_not_ask(self):
        self.cfg["alerts"][0].pop("known")
        self.known.faces(["Sam S"])
        self.assertEqual(await self.fire(self.PERSON), ["Someone at the gate."])

    async def test_a_gateway_that_fails_makes_it_speak(self):
        desk = self.alerter.desk
        desk.gateway, desk.presence.enabled = object(), True
        desk.presence.poll = mock.AsyncMock(side_effect=OSError())
        self.assertEqual(await self.fire(self.PERSON), ["Someone at the gate."])


if __name__ == "__main__":
    unittest.main()
