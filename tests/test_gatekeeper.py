"""Lockdown (gatekeeper.py)."""
import asyncio
import json
import unittest
from unittest import mock

import gatekeeper


class Store(dict):
    def put(self, key, value):
        self[key] = json.loads(json.dumps(value))


class Lockdown(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store, self.orders, self.said, self.scenes, self.doors, self.time = Store(), [], [], [], [], 1000.0
        self.seen = {"locks": [{"name": "Front Door", "state": "unlocked"}, {"name": "Side Door", "state": "locked"}], "open": ["Garden gate"]}
        self.bridge, self.reachable = True, True

    def make(self, **own):
        def publish(topic, payload):
            self.orders.append((topic, json.loads(payload)))
            if self.bridge:
                self.seen["locks"][0]["state"] = "locked"
                self.gate.heard(json.dumps({"id": self.orders[-1][1]["id"], "secured": ["Front Door"], "failed": []}))
            return self.reachable

        async def say(text, tell=False):
            self.said.append((text, tell))

        async def door(shut):
            self.doors.append(shut)
            return self.answers.pop(0) if self.answers else True
        self.answers = []
        self.gate = gatekeeper.Gatekeeper({"gatekeeper": dict({"enabled": True, "countdown_seconds": 0.02, "check_seconds": 0.05}, **own)}, self.store, publish,
                                          lambda: self.seen, say, lambda ev, text, s: self.scenes.append(ev), door)
        return self.gate

    async def test_it_locks_looks_and_says_what_is_still_open(self):
        gate, states = self.make(), []
        gate.on_change.append(states.append)
        gate.set(True)
        await gate.task
        topic, order = self.orders[0]
        self.assertEqual((topic, order["do"], order["skip"]), ("homekit/command", "secure", []))
        self.assertTrue(gate.on)
        self.assertEqual((self.doors, states), ([True], [True]))
        text, tell = self.said[-1]
        self.assertEqual((text, tell), ("Everything that locks is locked. Still open: Garden gate.", True))
        self.assertEqual([s["title"] for s in self.scenes], ["Locking down", "Locked down"])

    async def test_turning_it_off_during_the_countdown_stops_it(self):
        gate = self.make(countdown_seconds=5)
        gate.set(True)
        await asyncio.sleep(0.01)
        gate.set(False)
        await gate.task
        self.assertEqual((self.orders, gate.on), ([], False))
        self.assertEqual(self.doors, [])                                                # it was not shut yet, so it is not opened either
        self.assertEqual(self.said[-1][0], "Lockdown stopped.")

    async def test_the_outside_door_is_tried_again(self):
        for answers, words in (([False, False, True], "Everything that locks is locked. Still open: Garden gate."), ([False] * 99, "did not answer")):
            gate = self.make(check_seconds=4)
            self.answers, self.doors[:] = answers, []
            gate.clock = lambda: 1000.0 + len(self.doors)
            with mock.patch.object(gatekeeper.asyncio, "sleep", lambda s, sleep=asyncio.sleep: sleep(0)):
                gate.set(True)
                await gate.task
            self.assertIn(words, self.said[-1][0])
            self.assertTrue(1 < len(self.doors) < 7 and all(self.doors))
            gate._keep(False)

    async def test_ending_it_unlocks_nothing(self):
        gate = self.make()
        gate.set(True)
        await gate.task
        gate.set(False)
        await gate.task
        self.assertEqual(len(self.orders), 1)
        self.assertEqual((self.doors, gate.on), ([True, False], False))
        self.assertIn("haven't unlocked anything", self.said[-1][0])

    async def test_it_believes_the_sensors_not_the_order(self):
        self.bridge = False
        gate = self.make()
        gate.set(True)
        await gate.task
        self.assertIn("no answer from Apple Home", self.said[-1][0])
        self.assertIn("Front Door is not locked", self.said[-1][0])
        self.reachable = False
        gate.set(False)
        await gate.task
        gate.set(True)
        await gate.task
        self.assertIn("can't reach the home broker", self.said[-1][0])

    async def test_answers_to_somebody_else_do_not_count(self):
        self.bridge = False
        gate = self.make()
        gate.set(True)
        await asyncio.sleep(0.03)
        for payload in ('{"id": "other"}', "nonsense", "[]", '{"id": null}'):
            gate.heard(payload)
        await gate.task
        self.assertIsNone(gate.result)

    async def test_the_scene_goes_on_instead_of_starting_again(self):
        self.bridge = False
        gate = self.make(check_seconds=2.2)
        gate.set(True)
        await gate.task
        self.assertEqual([s["title"] for s in self.scenes], ["Locking down", "Locking", "Not everything is locked"])
        self.assertEqual(len({s["scene_id"] for s in self.scenes}), 1)

    async def test_off_unless_enabled_and_once_at_a_time(self):
        gate, states = self.make(enabled=False), []
        gate.on_change.append(states.append)
        gate.set(True)
        self.assertIsNone(gate.task)
        self.assertEqual(states, [False])
        gate = self.make()
        gate.set(True)
        first = gate.task
        gate.set(True)
        self.assertIs(gate.task, first)
        await first
        gate.set(True)
        self.assertIs(gate.task, first)

    async def test_what_breaks_a_lockdown(self):
        gate = self.make(may_be_open=["Cat door"])
        ev = {"kind": "homekit", "accessory": "Front Door", "room": "Hall", "characteristic": "Contact Sensor State", "text": "open"}
        self.assertIsNone(gate.breach(ev))
        gate.set(True)
        self.assertIsNone(gate.breach(ev))                       # still locking
        await gate.task
        self.assertEqual(gate.breach(ev)["kind"], "lockdown_breach")
        self.assertEqual(gate.breach(dict(ev, characteristic="Lock Mechanism Current State", text="unlocked"))["title"], "Unlocked during lockdown")
        for quiet in (dict(ev, text="closed"), dict(ev, accessory="Cat door"), dict(ev, characteristic="Motion Detected", text="detected"), {"kind": "detection"},
                      dict(ev, characteristic="Lock Mechanism Current State", text="locked")):
            self.assertIsNone(gate.breach(quiet), quiet)

    async def test_a_restart_keeps_it(self):
        gate = self.make()
        gate.set(True)
        await gate.task
        self.assertTrue(self.make().on)


if __name__ == "__main__":
    unittest.main()
