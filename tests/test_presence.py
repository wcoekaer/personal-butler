"""Is somebody home, and what that changes (presence.py, jarvis.Alerter, desk.py)."""
import asyncio
import datetime as dt
import types
import unittest
from unittest import mock

import desk
import jarvis
import presence
from test_desk import Base as DeskBase

CFG = {"presence": {"enabled": True, "phones": ["iPhone"], "away_minutes": 15, "rooms": {"Living AP": ["Den"], "Bedroom": ["Bedside"]}}}
MINE = dict(CFG, known={"enabled": True, "people": [{"name": "Sam", "phones": ["02:00:00:00:00:01"]}]})
PHONE = {"hostname": "iPhone", "ap_mac": "aa:bb:cc:00:00:01"}


class Kept:
    def __init__(self):
        self.d = {}

    def get(self, k, default=None):
        return self.d.get(k, default)

    def put(self, k, v):
        self.d[k] = v


class Home(unittest.TestCase):
    def setUp(self):
        self.now, self.kept, self.changes = 1_000_000.0, Kept(), []
        self.p = self.make()

    def make(self, cfg=CFG):
        p = presence.Presence(cfg, self.kept, lambda: self.now)
        p.points = {"aa:bb:cc:00:00:01": "Living AP", "aa:bb:cc:00:00:02": "Bedroom"}
        p.on_change.append(lambda home, began: self.changes.append((home, began)))
        return p

    def later(self, minutes, *clients):
        self.now += 60 * minutes
        self.p.seen([dict(c, last_seen=self.now) for c in clients])

    def test_a_phone_on_the_wifi_is_somebody_home(self):
        self.assertEqual(self.p.state(), "unknown")
        self.later(1, PHONE)
        self.assertEqual((self.p.state(), self.p.place, self.changes), ("home", "Living AP", []))     # the first look is no news

    def test_other_devices_are_not(self):
        self.later(1, {"hostname": "printer"}, {"hostname": "iPhone", "is_wired": True})
        self.assertEqual(self.p.state(), "unknown")

    def test_gone_only_after_a_while(self):
        self.later(1, PHONE)
        left = self.now
        self.later(10)
        self.assertEqual(self.p.state(), "home")                     # a phone that sleeps for a moment
        self.later(6)
        self.assertEqual(self.p.state(), "away")
        self.assertEqual(self.p.away_for(), self.now - left)          # counted from when it was last here
        self.later(60, PHONE)
        self.assertEqual(self.changes, [(False, 1_000_060.0), (True, left)])
        self.assertEqual(self.p.away_for(), 0)

    def test_a_car_on_the_road_makes_it_quicker(self):
        self.p.driving = lambda: True
        self.later(1, PHONE)
        self.later(3)
        self.assertEqual(self.p.state(), "home")
        self.later(2)
        self.assertEqual(self.p.state(), "away")

    def test_a_gateway_that_does_not_answer_means_unknown(self):
        self.later(1, PHONE)
        self.later(20)
        self.assertTrue(self.p.away())
        self.now += presence.BLIND_S + 1
        self.assertEqual((self.p.state(), self.p.away(), self.p.away_for()), ("unknown", False, 0.0))

    def test_a_light_button_is_somebody_home(self):
        self.later(1, PHONE)
        self.later(20)
        self.p.button("Bedroom")
        self.assertEqual(self.p.state(), "home")
        self.assertEqual(self.p.speakers(["Den", "Bedside"]), ["Bedside"])       # and says where
        self.later(31, PHONE)
        self.assertEqual(self.p.speakers(["Den", "Bedside"]), ["Den"])           # for half an hour; then the phone does

    def test_speakers_when_the_place_says_nothing(self):
        self.assertEqual(self.p.speakers(["Den", "Bedside"]), ["Den", "Bedside"])
        self.later(1, PHONE)
        self.assertEqual(self.p.speakers(["Bedside"]), ["Bedside"])              # never silent because of it

    def test_near_my_own_phone_and_not_a_guests(self):
        self.p = self.make(MINE)
        self.later(1, dict(PHONE, mac="02:00:00:00:00:01"), dict(PHONE, mac="02:00:00:00:00:02", ap_mac="aa:bb:cc:00:00:02"))
        self.assertEqual((self.p.place, self.p.speakers(["Den", "Bedside"])), ("Living AP", ["Den"]))
        guest = dict(PHONE, mac="02:00:00:00:00:02", ap_mac="aa:bb:cc:00:00:02")
        self.later(5, guest)
        self.assertEqual(self.p.speakers(["Den", "Bedside"]), ["Den"])            # my phone sleeps for a moment
        self.later(11, guest)
        self.assertEqual(self.p.state(), "home")                                 # the guest is still there
        self.assertEqual(self.p.speakers(["Den", "Bedside"]), ["Den", "Bedside"])

    def test_one_phone_by_its_address(self):
        self.p = self.make({"presence": dict(CFG["presence"], phones=["02:00:00:00:00:01"])})
        mine, guest = dict(PHONE, mac="02:00:00:00:00:01"), dict(PHONE, mac="02:00:00:00:00:02")
        self.later(1, mine, guest)
        self.assertEqual(self.p.state(), "home")
        self.later(16, guest)
        self.assertEqual(self.p.state(), "away")                                 # the guest's iPhone does not count
        self.later(1, mine)
        self.assertEqual(self.p.state(), "home")

    def test_the_last_light_button_is_told(self):
        self.later(1, PHONE)
        self.assertNotIn("button", self.p.line())
        self.p.button("Bedroom")
        self.assertIn("\n- the last light button pressed on a wall: Bedroom, at ", self.p.line())
        self.later(31, PHONE)
        self.assertNotIn("button", self.p.line())

    def test_a_restart_does_not_empty_the_house(self):
        self.later(1, PHONE)
        self.now += 8 * 3600
        self.p = self.make()
        self.later(1)
        self.assertEqual(self.p.state(), "home")
        self.assertEqual(self.changes, [])

    def test_switched_off_without_phones(self):
        p = presence.Presence({"presence": {"enabled": True}}, self.kept)
        self.assertFalse(p.enabled)
        self.assertEqual((p.state(), p.line()), ("unknown", ""))

    def test_the_gateway_is_read_and_a_failure_is_said_once(self):
        async def run():
            answers = {presence.DEVICES: {"data": [{"mac": "aa:bb:cc:00:00:01", "name": "Living AP"}]}, presence.CLIENTS: {"data": [PHONE]}}
            self.p.points = {}
            await self.p.poll(types.SimpleNamespace(get=lambda path: asyncio.sleep(0, answers[path])))
            self.assertEqual(self.p.place, "Living AP")
            self.p.every = 0
            broken = types.SimpleNamespace(get=mock.AsyncMock(side_effect=OSError))
            with self.assertLogs("jarvis.presence", "WARNING") as seen:
                task = asyncio.ensure_future(self.p.run(broken))
                await asyncio.sleep(.02)
                task.cancel()
            self.assertEqual(len(seen.output), 1)
        asyncio.run(run())


class Meantime(unittest.TestCase):
    def test_what_is_told(self):
        at = dt.datetime(2026, 12, 1, 13, 0).timestamp()
        person = {"kind": "detection", "camera": "c1", "camera_name": "Gate", "types": ["person"]}
        events = [{"id": "1", "at": at, "kind": "detection", "data": person}, {"id": "2", "at": at + 600, "kind": "detection", "data": person},
                  {"id": "3", "at": at + 60, "kind": "delivery", "data": {"kind": "delivery", "device": "delivery:UPS", "text": "UPS is here (Gate camera)"}},
                  {"id": "4", "at": at, "kind": "road_closure", "data": {"kind": "road_closure", "text": "far away"}}]
        said = [{"id": "a", "at": at + 700, "status": "suppressed", "error": "nobody is home", "kind": "alert", "event_id": "9", "name": "drone", "text": "A drone."},
                {"id": "b", "at": at + 700, "status": "suppressed", "error": "nobody is home", "kind": "alert", "event_id": "3", "name": "delivery", "text": "UPS twice."},
                {"id": "c", "at": at + 700, "status": "delivered", "error": None, "kind": "alert", "event_id": "8", "name": "x", "text": "Heard."}]
        self.assertEqual(presence.meantime(events, said, "nobody is home"), [
            "1:01 PM: UPS is here (Gate camera)", "1:10 PM: person on the Gate camera (2 times since 1:00 PM)", "1:11 PM: A drone."])
        self.assertEqual([presence.gone_for(s) for s in (3000, 3 * 3600, 3 * 86400)], ["50 minutes", "3 hours", "3 days"])


class Alerts(DeskBase):
    """What the alerts do with it."""

    async def fire(self, state, **rule):
        self.cfg["alerts"][0].update(rule)
        alerter = self.make()
        alerter.desk.presence = mock.Mock(away=lambda: state == "away", speakers=lambda normal: ["Bedside"], place="")
        task = asyncio.ensure_future(alerter.run())
        await asyncio.sleep(0.01)
        alerter.submit({"kind": "detection", "types": ["person"], "camera": "c1", "camera_name": "Gate"})
        for _ in range(100):
            await asyncio.sleep(0.01)
            if alerter.sms.forwarded:
                break
        await asyncio.sleep(0.02)
        task.cancel()
        return alerter

    async def test_nobody_home_gets_a_text_and_no_voice(self):
        a = await self.fire("away")
        self.assertEqual((self.spoken, len(a.sms.forwarded)), ([], 1))
        self.assertEqual([(r["status"], r["error"]) for r in self.journal.announcements(0)], [("suppressed", jarvis.NOBODY_HOME)])

    async def test_a_text_only_when_nobody_is_home(self):
        self.assertEqual(len((await self.fire("away", sms="away")).sms.forwarded), 1)
        self.journal.db.execute("DELETE FROM announcements")
        self.assertEqual((await self.fire("home", sms="away")).sms.forwarded, [])

    async def test_the_lights_need_more_than_a_sleeping_phone(self):
        the = self.make().desk
        evening, night = dt.datetime(2026, 6, 10, 21, 0), dt.datetime(2026, 6, 10, 2, 0)
        ago = lambda when, minutes: when.timestamp() - 60 * minutes
        self.assertFalse(the.really_back(ago(evening, 16), evening))
        self.assertTrue(the.really_back(ago(evening, 45), evening))
        self.assertFalse(the.really_back(ago(night, 45), night))
        the.cars.state["Rover"] = {"stopped": ago(night, 5)}
        self.assertTrue(the.really_back(ago(night, 45), night))

    async def test_urgent_is_always_spoken(self):
        await self.fire("away", urgent=True)
        self.assertEqual(self.spoken, ["Someone at the gate."])

    async def test_somebody_home_hears_it_nearby(self):
        await self.fire("home")
        self.assertEqual(self.spoken, ["Someone at the gate."])
        self.assertEqual(self.journal.announcements(0)[0]["targets"], ["Den"])

    async def test_back_home(self):
        self.cfg["presence"] = {"enabled": True, "phones": ["iPhone"], "catch_up_wait_seconds": 0, "catch_up_from": "00:00", "catch_up_to": "23:59"}
        the = self.make().desk
        the.presence = mock.Mock(state=lambda: "home", speakers=lambda normal: normal)
        now = dt.datetime.now().timestamp()
        self.reply = '{"say": "UPS came by."}'
        self.assertFalse(await the.welcome(now - 7200))                             # nothing happened: nothing is said
        self.journal.event({"kind": "delivery", "device": "delivery:UPS", "text": "UPS is here (Gate camera)"}, now=now - 600)
        self.assertFalse(await the.welcome(now - 900))                              # only a moment away
        the.say = mock.AsyncMock(return_value=True)
        self.assertTrue(await the.welcome(now - 7200))
        self.assertEqual(the.say.await_args.args, ("UPS came by.",))
        self.reply = '{"say": ""}'
        self.assertFalse(await the.welcome(now - 7200))

    async def test_a_briefing_is_not_played_to_an_empty_house(self):
        self.make().desk.presence = mock.Mock(away=lambda: True)
        aid = self.journal.announcement("briefing", "hourly", "Hello.", ["Den"])
        b, played = {"name": "hourly", "homepods": ["Den"]}, mock.AsyncMock(return_value=True)
        with mock.patch.object(jarvis, "prepare_broadcast", lambda *a: ("Hello.", desk.Path("x.wav"), aid)), mock.patch.object(jarvis, "deliver", played):
            await jarvis.run_broadcast(b, self.cfg, dt.datetime.now(), scheduled=True)
            self.assertEqual((played.await_count, self.journal.announcements(aid=aid)[0]["status"]), (0, "suppressed"))
            await jarvis.run_broadcast(b, self.cfg, dt.datetime.now())               # somebody asked for it: they are there
            self.assertEqual(played.await_count, 1)


if __name__ == "__main__":
    unittest.main()
