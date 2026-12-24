"""Judgment: before an alert is spoken, one model call looks at what else happened (and, for the
cameras that allow it, at the picture) and words the line. Whatever goes wrong, the plain line is said."""
import asyncio
import datetime as dt
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jarvis
import judgment
from journal import Journal

NOW = dt.datetime(2026, 12, 1, 14, 36)
DRIVEWAY = {"kind": "detection", "camera": "0000000000000000000000a1", "camera_name": "Driveway", "types": ["person"]}
ENTRY = {"kind": "detection", "camera": "0000000000000000000000a3", "camera_name": "Entry", "types": ["person"]}
HALLWAY = {"kind": "detection", "camera": "0000000000000000000000a0", "camera_name": "Hallway", "types": ["person"]}
PACKAGE = {"kind": "package_today", "device": "UPS", "source": "UPS", "subject": "UPS Update: Package Scheduled for "
           "Delivery Today", "detail": "Your package is arriving today.", "window": ", between 2:15 PM and 4:15 PM"}
PERSON = {"name": "person", "kind": "detection", "types": ["person"], "messages": ["Someone is at the {camera} camera."]}
PLAIN = "Someone is at the Driveway camera."


class Model:
    """Answers like the language model; keeps what it was asked."""

    def __init__(self, answer="Someone's in the driveway, probably the UPS delivery due today.", delay=0.0):
        self.answer, self.delay, self.prompts, self.pictures = answer, delay, [], []

    def __call__(self, prompt, picture=None):
        self.prompts.append(prompt)
        self.pictures.append(picture)
        if self.delay:
            time.sleep(self.delay)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer if self.answer.startswith(("{", "`", "not")) else json.dumps({"say": self.answer})


class WithJournal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.journal = Journal(self.dir / "journal.sqlite3")
        self.addCleanup(self.journal.close)

    def happened(self, ev, minutes_ago, **more):
        return self.journal.event(dict(ev, **more), now=NOW.timestamp() - 60 * minutes_ago)

    def judge(self, model=None, calendar=None, **settings):
        context = self.dir / "context.json"
        if calendar is not None:
            context.write_text(json.dumps({"generated": NOW.astimezone().isoformat(), "events": calendar}))
        settings = dict({"enabled": True, "rules": ["person"], "pictures": ["Driveway", "Entry"]}, **settings)
        return judgment.Judge({"judgment": settings, "context_file": str(context)}, model or Model(), self.journal,
                              clock=lambda: NOW)

    def line(self, judge, ev=DRIVEWAY, plain=PLAIN, picture=None):
        async def run():
            waiting = None
            if picture is not None:
                waiting = asyncio.get_running_loop().create_future()
                waiting.set_result(picture)
            return await judge.line(PERSON, ev, plain, waiting)
        return asyncio.run(run())


class WhatElseIsKnown(WithJournal):
    def test_the_last_hour_is_listed_with_repeats_counted(self):
        self.happened(DRIVEWAY, 90)                                     # over an hour ago
        self.happened(DRIVEWAY, 20)
        self.happened(DRIVEWAY, 5)
        self.happened({"kind": "homekit", "accessory": "Front Door", "room": "Entry",
                       "characteristic": "Contact Sensor State", "text": "open"}, 3)
        self.assertEqual(self.judge().recent(DRIVEWAY, NOW),
                         ["2:31 PM: person on the Driveway camera (2 times since 2:16 PM)",
                          "2:33 PM: Front Door (Entry): open"])

    def test_the_alert_itself_is_not_its_own_context(self):
        eid = self.happened(DRIVEWAY, 0)
        self.assertEqual(self.judge().recent(dict(DRIVEWAY, _event_id=eid), NOW), [])

    def test_a_package_due_today_counts_all_day_but_not_the_next(self):
        self.happened(PACKAGE, 60 * 30, window="")                      # yesterday's
        self.happened(PACKAGE, 60 * 4)
        self.assertEqual(self.judge().today(NOW), ["10:36 AM: UPS Update: Package Scheduled for Delivery Today, "
                                                   "between 2:15 PM and 4:15 PM. Your package is arriving today."])

    def test_the_calendar_around_now(self):
        def event(title, start, end, **more):
            at = lambda h, m: NOW.replace(hour=h, minute=m).astimezone().isoformat()
            return dict({"title": title, "start": at(*start), "end": at(*end), "all_day": False}, **more)
        judge = self.judge(calendar=[event("Piano tuner", (14, 30), (15, 30)), event("Dinner", (19, 0), (21, 0)),
                                     event("Breakfast", (8, 0), (9, 0))])
        self.assertEqual(judge.calendar(NOW), ["2:30 PM to 3:30 PM: Piano tuner"])

    def test_an_old_calendar_snapshot_is_not_used(self):
        judge = self.judge(calendar=[])
        (self.dir / "context.json").write_text(json.dumps({
            "generated": (NOW - dt.timedelta(hours=3)).astimezone().isoformat(),
            "events": [{"title": "Piano tuner", "start": NOW.astimezone().isoformat(),
                        "end": (NOW + dt.timedelta(hours=1)).astimezone().isoformat(), "all_day": False}]}))
        self.assertEqual(judge.calendar(NOW), [])

    def test_how_often_the_same_thing_happened_in_a_day(self):
        alarm = {"kind": "oci_alert_urgent", "device": "oci|x|machine not reporting|web-1",
                 "subject": "the machine web-1 has stopped reporting"}
        for hours in (30, 20, 9, 3):
            self.happened(alarm, 60 * hours)
        self.happened(dict(alarm, device="oci|x|machine not reporting|web-2"), 60)
        self.assertEqual(self.judge().repeats(alarm, NOW), 3)


class TheLine(WithJournal):
    def test_says_what_the_events_point_to(self):
        self.happened(PACKAGE, 240)
        model = Model()
        self.assertEqual(self.line(self.judge(model)), "Someone's in the driveway, probably the UPS delivery due today.")
        self.assertIn(PLAIN, model.prompts[0])
        self.assertIn("between 2:15 PM and 4:15 PM", model.prompts[0])

    def test_the_picture_goes_along_when_there_is_one(self):
        model = Model("A driver with two boxes is at the Entry.")
        self.assertEqual(self.line(self.judge(model), ENTRY, "Someone is at the Entry camera.", b"jpeg"),
                         "A driver with two boxes is at the Entry.")
        self.assertEqual(model.pictures, [b"jpeg"])

    def test_every_failure_says_the_plain_line(self):
        for answer in (RuntimeError("model down"), "not json", '{"say": 5}', '{"other": "x"}', '{"say": ""}',
                       "Someone's in the driveway. " * 20,               # a speech
                       "All quiet at home."):                            # no longer says where
            with self.subTest(answer=str(answer)[:40]), self.assertLogs("jarvis.judgment", "WARNING"):
                self.assertEqual(self.line(self.judge(Model(answer))), PLAIN)

    def test_a_slow_model_does_not_hold_up_the_alert(self):
        judge = self.judge(Model(delay=0.6), max_wait_seconds=0.1)
        began = time.monotonic()

        async def run():
            line = await judge.line(PERSON, DRIVEWAY, PLAIN, None)
            return line, time.monotonic() - began
        with self.assertLogs("jarvis.judgment", "WARNING"):
            line, waited = asyncio.run(run())
        self.assertEqual(line, PLAIN)
        self.assertLess(waited, 0.5)

    def test_a_picture_that_never_comes_costs_only_the_picture(self):
        model = Model()
        judge = self.judge(model, picture_wait_seconds=0.05)

        async def run():
            return await judge.line(PERSON, DRIVEWAY, PLAIN, asyncio.get_running_loop().create_future())
        self.assertIn("UPS", asyncio.run(run()))
        self.assertEqual(model.pictures, [None])

    def test_a_fenced_answer_is_read(self):
        self.assertEqual(self.line(self.judge(Model('```json\n{"say": "A car is in the driveway."}\n```'))),
                         "A car is in the driveway.")


class WhatIsJudged(WithJournal):
    def test_only_the_listed_rules_and_never_an_urgent_one(self):
        judge = self.judge(rules=["person", "alarm"])
        self.assertTrue(judge.wants(PERSON))
        self.assertFalse(judge.wants({"name": "drone", "kind": "drone"}))
        self.assertFalse(judge.wants({"name": "alarm", "kind": "alarm", "urgent": True}))
        self.assertFalse(self.judge(enabled=False).wants(PERSON))

    def test_only_pictures_of_the_listed_cameras_may_leave_the_house(self):
        judge = self.judge(pictures=["driveway"])
        self.assertTrue(judge.may_look(DRIVEWAY))
        self.assertFalse(judge.may_look(HALLWAY))
        self.assertFalse(judge.may_look({"kind": "detection", "camera": "0000000000000000000000a1"}))   # unnamed
        self.assertFalse(self.judge(pictures=[]).may_look(DRIVEWAY))
        self.assertFalse(self.judge(enabled=False).may_look(DRIVEWAY))


class Shots:
    """Records which alerts ask for a picture to look at."""

    def __init__(self, picture=b"jpeg"):
        self.picture, self.looks = picture, []

    def wants(self, ev, rule=None):
        return ev["kind"] == "detection"

    def request(self, ev, rule=None, look=False):
        self.looks.append((ev["camera_name"], look))
        if look:
            waiting = asyncio.get_running_loop().create_future()
            waiting.set_result(self.picture)
            return waiting


class SpokenAlerts(WithJournal):
    """Through the real Alerter: only the model, the voice and the speakers are replaced."""

    def alert(self, ev, model, quiet=False, **settings):
        cfg = {"homepods": ["Kitchen"], "alert_homepods": ["Kitchen"], "playback": {}, "tts": {}, "alerts": [PERSON],
               "llm": {}, "judgment": dict({"enabled": True, "rules": ["person"], "pictures": ["Driveway"]}, **settings)}
        played, texted, shots = [], [], Shots()

        async def prewarm(self):
            pass

        async def play(audio, homepods, volume, results=None, announcement_id=None, **kw):
            played.append(Path(audio).read_text())
            results.update({name: True for name in homepods})
            return True

        def synthesize(text, cfg, workdir, chime=True):
            path = Path(workdir) / "speech.wav"
            path.write_text(text)
            return path

        async def run():
            alerter = jarvis.Alerter(cfg)
            alerter.judge.ask = model
            alerter.sms.forward = lambda kind, name, text, **kw: texted.append(text)
            task = asyncio.create_task(alerter.run())
            while not alerter.ready:
                await asyncio.sleep(0)
            alerter.submit(ev)
            for _ in range(200):
                await asyncio.sleep(0.005)
                if played or (quiet and shots.looks):
                    break
            await asyncio.sleep(0.02)
            task.cancel()

        with mock.patch.object(jarvis, "JOURNAL", self.journal), mock.patch.object(jarvis, "SHOTS", shots), \
                mock.patch.object(jarvis, "QUIET", SimpleNamespace(active=lambda now=None: quiet)), \
                mock.patch.object(jarvis, "ALERT_LOG", self.dir / "alerts.jsonl"), \
                mock.patch.object(jarvis, "play", play), mock.patch.object(jarvis, "synthesize", synthesize), \
                mock.patch.object(jarvis, "cached_speech", lambda text, cfg: synthesize(text, cfg, self.dir)), \
                mock.patch.object(jarvis.Alerter, "prewarm", prewarm):
            asyncio.run(run())
        return played, texted, shots

    def test_the_judged_line_is_what_is_spoken_texted_and_kept(self):
        played, texted, shots = self.alert(DRIVEWAY, Model("A driver with two boxes is in the driveway."))
        self.assertEqual(played, ["A driver with two boxes is in the driveway."])
        self.assertEqual(texted, played)
        self.assertEqual([(a["text"], a["status"]) for a in self.journal.announcements()],
                         [("A driver with two boxes is in the driveway.", "delivered")])
        self.assertIn("two boxes", (self.dir / "alerts.jsonl").read_text())
        self.assertEqual(shots.looks, [("Driveway", True)])

    def test_a_camera_that_is_not_listed_is_judged_without_its_picture(self):
        model = Model("Someone is in the hallway.")
        played, _, shots = self.alert(HALLWAY, model)
        self.assertEqual(played, ["Someone is in the hallway."])
        self.assertEqual((shots.looks, model.pictures), ([("Hallway", False)], [None]))

    def test_nothing_is_sent_to_the_model_in_quiet_mode(self):
        model = Model()
        played, _, shots = self.alert(DRIVEWAY, model, quiet=True)
        self.assertEqual((played, model.prompts, shots.looks), ([], [], [("Driveway", False)]))

    def test_switched_off_it_speaks_the_plain_line(self):
        model = Model()
        played, _, _ = self.alert(DRIVEWAY, model, enabled=False)
        self.assertEqual((played, model.prompts), ([PLAIN], []))


class AskingWithAPicture(unittest.TestCase):
    def test_the_picture_is_sent_once_and_not_stored(self):
        sent = {}

        class OpenAI:
            def __init__(self, **options):
                sent["options"] = options
                self.responses = SimpleNamespace(create=self.create)

            def create(self, **request):
                sent["request"] = request
                return SimpleNamespace(output_text=' {"say": "hello"} ')

        with mock.patch.dict(sys.modules, {"openai": SimpleNamespace(OpenAI=OpenAI)}):
            answer = jarvis.ask_json("What is this?", {"provider": "openai", "model": "gpt-5.5"}, picture=b"\xff\xd8x",
                                     timeout=7)
        self.assertEqual(answer, '{"say": "hello"}')
        content = sent["request"]["input"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["input_text", "input_image"])
        self.assertEqual(content[1]["image_url"], "data:image/jpeg;base64,/9h4")
        self.assertIs(sent["request"]["store"], False)
        self.assertEqual(sent["options"], {"max_retries": 0, "timeout": 7})


if __name__ == "__main__":
    unittest.main()
