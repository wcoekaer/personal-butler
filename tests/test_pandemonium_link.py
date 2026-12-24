"""Jarvis speaks for the coding agents (pandemonium_link.py)."""
import asyncio
import os
import unittest
from unittest import mock

from pandemonium_link import AWAY, Link

CFG = {"pandemonium": {"enabled": True, "url": "https://studio.example:8796/"}}


class Speaking(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.time, self.calls, self.fail = 0.0, [], False
        self.answer = {"text": "Two sessions need you.", "question": {"id": "q1", "text": "Shop asks: may it run the tests?", "yes": True}}

    def make(self, cfg=CFG, key="k"):
        async def call(body=None):
            self.calls.append(body)
            if self.fail:
                raise OSError("down")
            return {"ok": True, "text": "I said yes to Shop."} if body else self.answer
        with mock.patch.dict(os.environ, {"PANDEMONIUM_KEY": key}):
            return Link(cfg, lambda: self.time, call)

    async def read(self, link, played=True, takes=0.0):
        """What is said when somebody asks for the agents."""
        said = []

        async def say(text):
            await asyncio.sleep(takes)
            said.append(text)
            return played
        await link.aloud(say)
        return said[0]

    async def test_a_question_and_a_spoken_yes(self):
        link = self.make()
        self.assertIn("may it run the tests? For yes, turn on Hearth Approve. For no, turn on Hearth Refuse.", await self.read(link))
        self.assertEqual(await link.answer(True), "I said yes to Shop.")
        self.assertEqual(self.calls[-1], {"do": "answer", "id": "q1", "answer": "yes"})
        self.assertIn("haven't read you a question", await link.answer(True))          # once
        self.assertEqual(len(self.calls), 2)

    async def test_no_yes_out_of_the_blue_or_too_late(self):
        link = self.make()
        self.assertIn("haven't read you", await link.answer(True))
        await self.read(link)
        self.time = 171
        self.assertIn("haven't read you", await link.answer(True))
        self.assertEqual(self.calls, [None])

    async def test_a_risky_one_takes_a_screen_but_a_no_is_fine(self):
        self.answer["question"].update(yes=False, why="It deletes files, so it needs you at a screen.")
        link = self.make()
        self.assertIn("deletes files", await self.read(link))
        self.assertIn("at a screen", await link.answer(True))
        self.assertEqual(self.calls, [None])
        await link.answer(False)
        self.assertEqual(self.calls[-1], {"do": "answer", "id": "q1", "answer": "no"})

    async def test_only_what_was_really_read_aloud(self):
        link = self.make()
        await self.read(link, played=False)                                             # no speaker answered
        self.assertIn("haven't read you", await link.answer(True))
        text, question = await link.needs()                                             # it was read on a screen
        self.assertEqual((question, "run the tests" in text), ({"id": "q1", "yes": True}, True))
        self.assertIn("haven't read you", await link.answer(True))
        await self.read(link)
        self.answer["question"] = {"id": "q2", "text": "Shop asks: may it delete everything?", "yes": True}
        await link.needs()                                                              # another question on a screen changes nothing
        await link.answer(True)
        self.assertEqual(self.calls[-1]["id"], "q1")

    async def test_an_answer_during_the_reading_waits_for_its_end(self):
        link = self.make()
        reading = asyncio.ensure_future(self.read(link, takes=0.05))
        await asyncio.sleep(0.01)
        self.assertEqual(await link.answer(True), "I said yes to Shop.")
        self.assertTrue(reading.done())

    async def test_the_time_counts_from_when_it_was_fetched(self):
        link = self.make()

        async def slowly(text):
            self.time += 100
        await link.aloud(slowly)
        self.time += 71
        self.assertIn("haven't read you", await link.answer(True))

    async def test_nothing_waiting(self):
        self.answer = {"text": "Nothing needs you.", "question": None}
        self.assertEqual(await self.read(self.make()), "Nothing needs you.")

    async def test_when_it_cannot_be_reached(self):
        link = self.make()
        self.fail = True
        self.assertEqual(await self.read(link), AWAY)
        self.assertFalse(await link.door(True))

    async def test_only_with_a_key_and_over_tls(self):
        for link in (self.make(key=""), self.make({"pandemonium": {"enabled": True, "url": "http://studio.example"}}), self.make({})):
            self.assertFalse(link.enabled)
            self.assertIn("not connected", await self.read(link))
            self.assertFalse(await link.door(True))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
