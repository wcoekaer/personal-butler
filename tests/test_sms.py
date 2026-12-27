import asyncio
import base64
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import desk
import feeds
import jarvis
import sms
from conditions import ConditionEngine
from journal import Journal

ROOT = Path(__file__).resolve().parent.parent


class FakeClient:
    def __init__(self, problems=None):
        self.sent, self.problems = [], problems or []

    async def send(self, to, body):
        self.sent.append((list(to), body))
        return self.problems


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def relay(clock=None, **cfg):
    base = {"enabled": True, "to": ["+15555550123"]}
    base.update(cfg)
    return sms.SmsRelay(base, "Jarvis", client=FakeClient(), clock=clock or Clock())


class Policy(unittest.TestCase):
    def test_alerts_and_conditions_texted_briefing_kinds_never_reach_it(self):
        r = relay()
        self.assertEqual(r.decide("alert", "drone", "A drone is nearby."), "Jarvis: A drone is nearby.")
        self.assertIsNotNone(r.decide("condition", "garage-left-open", "The garage is open."))
        self.assertIsNotNone(r.decide("condition_resolved", "garage-left-open", "The garage is closed."))
        self.assertIsNone(r.decide("say", "say", "Dinner is ready."))           # say: false by default
        self.assertIsNotNone(relay(say=True).decide("say", "say", "Dinner is ready."))
        self.assertIsNone(relay(conditions=False).decide("condition", "co2", "CO2 is high."))

    def test_exclude_only_and_quiet(self):
        self.assertIsNone(relay(exclude=["detections"]).decide("alert", "detections", "Person at the door."))
        r = relay(only=["drone"])
        self.assertIsNone(r.decide("alert", "detections", "Person at the door."))
        self.assertIsNotNone(r.decide("alert", "drone", "A drone."))
        self.assertIsNone(relay().decide("alert", "drone", "A drone.", quiet=True))
        self.assertIsNotNone(relay(during_quiet=True).decide("alert", "drone", "A drone.", quiet=True))

    def test_disabled_without_numbers_or_credentials(self):
        self.assertIsNone(relay(to=[]).decide("alert", "drone", "A drone."))
        with mock.patch.dict(os.environ, {"CLICKSEND_USERNAME": "", "CLICKSEND_API_KEY": ""}):
            r = sms.SmsRelay({"enabled": True, "to": ["+15555550123"]}, "Jarvis")
        self.assertFalse(r.enabled)

    def test_dedupe_cooldown_and_hourly_cap(self):
        clock = Clock()
        r = relay(clock, max_per_hour=3)
        self.assertIsNotNone(r.decide("alert", "a", "Same text."))
        self.assertIsNone(r.decide("alert", "a", "Same text."))                # repeat within 10 min
        clock.t += 601
        self.assertIsNotNone(r.decide("alert", "a", "Same text."))
        self.assertIsNotNone(r.decide("alert", "b", "Other text.", key="b:cam", cooldown=300))
        self.assertIsNone(r.decide("alert", "c", "Third text."))               # cap: 3 per hour
        clock.t += 3601
        self.assertIsNone(r.decide("alert", "b", "Other text 2.", key="b:cam", cooldown=7200))  # key cooldown
        self.assertIsNotNone(r.decide("alert", "c", "Third text."))


class Formatting(unittest.TestCase):
    def test_gsm_safe_and_shortened(self):
        r = relay(max_chars=40)
        body = r.decide("alert", "x", "It’s 54° — a “quiet” night with more words to cut here")
        self.assertTrue(body.startswith("Jarvis: It's 54 deg - a \"quiet\""))
        self.assertLessEqual(len(body), 40)
        self.assertTrue(body.endswith("..."))
        self.assertTrue(all(ord(c) < 128 for c in body))

    def test_letters_a_text_message_does_not_have(self):
        """One of them would make ClickSend cut the message after 536 characters instead of 1224."""
        body = relay().decide("alert", "x", "K\u014dchi, at \u22125\u00b0, `code` \u2192 there")
        self.assertEqual(body, "Jarvis: Kochi, at -5 deg, 'code' ? there")

    def test_prefix_template_and_mask(self):
        self.assertEqual(relay(prefix="[{assistant}] ").decide("alert", "x", "Hi"), "[Jarvis] Hi")
        self.assertEqual(sms.mask("+15555550123"), "...0123")


class LongTexts(unittest.IsolatedAsyncioTestCase):
    """ClickSend cuts a message after 1224 characters and still answers SUCCESS."""

    async def sent(self, text):
        r = relay(max_chars=0)
        await r.deliver(text)
        return [body for _, body in r.client.sent]

    async def test_a_long_text_arrives_whole_in_numbered_messages(self):
        text = " ".join("This is sentence number %d of the briefing." % i for i in range(60))      # 2700 characters
        messages = await self.sent(text)
        self.assertEqual([m[:6] for m in messages], ["(1/3) ", "(2/3) ", "(3/3) "])
        self.assertLessEqual(max(map(len, messages)), 1224)
        self.assertEqual(" ".join(m[6:] for m in messages), text)
        self.assertTrue(all(m.endswith("briefing.") for m in messages))                          # never in the middle of a sentence

    async def test_one_endless_sentence(self):
        words = " ".join("word%d" % i for i in range(300))                                        # 2390 characters, no full stop
        self.assertEqual(" ".join(m[6:] for m in await self.sent(words)), words)
        self.assertEqual("".join(m[6:] for m in await self.sent("x" * 2000)), "x" * 2000)

    async def test_a_text_that_fits_is_not_numbered(self):
        self.assertEqual(await self.sent("Someone is at the gate."), ["Someone is at the gate."])


class ClickSendApi(unittest.TestCase):
    def test_request(self):
        c = sms.ClickSend("user@example.com", "KEY", sender="+15555550100")
        p = c.payload(["+15555550123", "+15555550124"], "Hello")
        self.assertEqual(p["messages"][0], {"source": "jarvis", "body": "Hello", "to": "+15555550123",
                                            "from": "+15555550100"})
        self.assertEqual(len(p["messages"]), 2)
        auth = c.headers()["Authorization"]
        self.assertEqual(base64.b64decode(auth.split()[1]).decode(), "user@example.com:KEY")

    def test_response_checks(self):
        ok = {"http_code": 200, "response_code": "SUCCESS",
              "data": {"messages": [{"to": "+15555550123", "status": "SUCCESS"}]}}
        self.assertEqual(sms.ClickSend.problems(200, ok), [])
        bad_number = {"http_code": 200, "response_code": "SUCCESS",
                      "data": {"messages": [{"to": "+15555550123", "status": "INVALID_RECIPIENT"}]}}
        self.assertEqual(sms.ClickSend.problems(200, bad_number), ["...0123: INVALID_RECIPIENT"])
        unauth = {"http_code": 401, "response_code": "UNAUTHORIZED", "response_msg": "Invalid credentials"}
        self.assertEqual(sms.ClickSend.problems(401, unauth), ["UNAUTHORIZED: Invalid credentials"])
        self.assertEqual(sms.ClickSend.problems(502, None), ["HTTP 502"])


class AlerterSendsTexts(unittest.TestCase):
    """End to end through Alerter.run: what gets texted, and quiet mode."""

    class Quiet:
        def __init__(self, on):
            self.on = on

        def active(self, now=None):
            return self.on

    def run_events(self, events, quiet=False):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        cfg["alerts"] = [
            {"name": "drone", "kind": "scanner_drone", "messages": ["A {model} drone is nearby."], "cooldown_minutes": 5},
            {"name": "smoke", "kind": "alarm", "urgent": True, "messages": ["Smoke: {device}."]},
            {"name": "door", "kind": "detection", "sms": False, "messages": ["Someone at the door."]},
        ]
        alerter = jarvis.Alerter(cfg)
        client = FakeClient()
        alerter.sms = sms.SmsRelay({"enabled": True, "to": ["+15555550123"]}, "Jarvis", client=client)

        async def nothing(*a, **k):
            return None
        alerter.prewarm = nothing
        alerter._speak = nothing

        async def scenario():
            task = asyncio.ensure_future(alerter.run())
            while not alerter.ready:
                await asyncio.sleep(0.01)
            for ev in events:
                alerter.submit(ev)
            await asyncio.sleep(0.1)
            task.cancel()

        saved = (jarvis.JOURNAL, jarvis.QUIET)
        jarvis.JOURNAL, jarvis.QUIET = None, self.Quiet(quiet)
        try:
            asyncio.run(scenario())
        finally:
            jarvis.JOURNAL, jarvis.QUIET = saved
        return [body for _, body in client.sent]

    EVENTS = [
        {"kind": "scanner_drone", "model": "DJI"},
        {"kind": "scanner_drone", "model": "DJI"},                     # rule cooldown: once
        {"kind": "detection", "camera_name": "Front Door"},             # rule has sms: false
        {"kind": "say", "text": "Dinner is ready."},                    # say: not texted by default
        {"kind": "condition", "rule": "garage-left-open", "text": "The garage has been open for 15 minutes."},
        {"kind": "alarm", "device_name": "Hallway"},
    ]

    def test_texts_alerts_and_conditions(self):
        self.assertEqual(self.run_events(self.EVENTS), [
            "Jarvis: A DJI drone is nearby.",
            "Jarvis: The garage has been open for 15 minutes.",
            "Jarvis: Smoke: Hallway.",
        ])

    def test_quiet_mode_texts_only_urgent(self):
        self.assertEqual(self.run_events(self.EVENTS, quiet=True), ["Jarvis: Smoke: Hallway."])


class EverythingSaid(unittest.IsolatedAsyncioTestCase):
    """`everything`: what goes to the speakers goes to the phone, once. Only the voice, the speakers and ClickSend are replaced."""

    RULES = [
        {"name": "drone", "kind": "scanner_drone", "messages": ["A drone is nearby."], "cooldown_minutes": 0},
        {"name": "wildlife", "kind": "wildlife", "sms": False, "messages": ["A {animal} at the {camera} camera."]},
        {"name": "car-open", "kind": "car_open", "sms": "away", "messages": ["The car is open."]},
        {"name": "smoke", "kind": "alarm", "urgent": True, "messages": ["Smoke: {device}."]},
    ]
    RABBIT = {"kind": "wildlife", "animal": "rabbit", "camera_name": "Gate"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.heard, self.quiet, self.away = Path(tmp.name), [], False, False
        self.journal = Journal(self.dir / "journal.sqlite3")
        self.addCleanup(self.journal.close)
        self.cfg = {"assistant_name": "Jarvis", "homepods": ["Den"], "playback": {}, "llm": {}, "tts": {}, "alerts": self.RULES,
                    "context_file": str(self.dir / "context.json")}

        def voice(text, cfg, workdir=None, chime=True):
            path = self.dir / ("%d.wav" % len(list(self.dir.glob("*.wav"))))
            path.write_text(text)
            return path

        async def speakers(audio, homepods, volume, results=None):
            self.heard.append(Path(audio).read_text())
            results.update({name: True for name in homepods})
            return True

        for name, value in {"JOURNAL": self.journal, "QUIET": mock.Mock(active=lambda now=None: self.quiet), "SHOTS": None, "MQTT": None, "DESK": None,
                            "TEXTS": None, "PLAY_LOCK": None, "synthesize": voice, "cached_speech": voice, "_play": speakers,
                            "ALERT_LOG": self.dir / "alerts.jsonl"}.items():
            patch = mock.patch.object(jarvis, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, **settings):
        self.alerter = jarvis.Alerter(self.cfg)
        self.alerter.sms = jarvis.TEXTS = sms.SmsRelay(dict({"enabled": True, "to": ["+15555550123"], "everything": True}, **settings), "Jarvis",
                                                       client=FakeClient(), journal=self.journal)
        self.alerter.prewarm = mock.AsyncMock()
        self.alerter.desk = jarvis.DESK = desk.Desk(jarvis, self.cfg, self.alerter)
        self.alerter.desk.presence = mock.Mock(away=lambda: self.away, speakers=lambda normal: normal)
        return self.alerter

    def texts(self):
        return [body for _, body in self.alerter.sms.client.sent]

    async def happen(self, *events, **settings):
        """The events, one after the other, through the real alerter. Returns the texts."""
        alerter = self.start(**settings)
        task = asyncio.ensure_future(alerter.run())
        while not alerter.ready:
            await asyncio.sleep(0.001)
        for ev in events:
            alerter.submit(ev)
            await self.quiet_again()
        task.cancel()
        return self.texts()

    async def quiet_again(self):
        await asyncio.sleep(0.05)
        while self.alerter.tasks or self.alerter.sms._tasks:
            await asyncio.sleep(0.005)

    async def briefing(self, text="Good morning.", homepods=("Den",), scheduled=True, **settings):
        self.start(**settings)
        b = {"name": "hourly", "homepods": list(homepods)}
        aid = self.journal.announcement("briefing", "hourly", text, b["homepods"])
        audio = jarvis.synthesize(text, self.cfg)
        with mock.patch.object(jarvis, "prepare_broadcast", lambda *a: (text, audio, aid)):
            await jarvis.run_broadcast(b, self.cfg, dt.datetime.now(), scheduled=scheduled)
        await self.quiet_again()
        return self.texts()

    async def test_a_rule_that_does_not_text(self):
        self.assertEqual(await self.happen(self.RABBIT), ["Jarvis: A rabbit at the Gate camera."])

    async def test_a_rule_that_texts_only_when_nobody_is_home(self):
        self.assertEqual(await self.happen({"kind": "car_open"}), ["Jarvis: The car is open."])

    async def test_a_message_of_another_system(self):
        self.assertEqual(await self.happen({"kind": "say", "text": "Dinner is ready."}), ["Jarvis: Dinner is ready."])

    async def test_an_alert_that_was_texted_anyway_is_not_texted_twice(self):
        both = [{"kind": "scanner_drone"}, {"kind": "condition", "rule": "garage", "text": "The garage is open."}]
        self.assertEqual(await self.happen(*both), ["Jarvis: A drone is nearby.", "Jarvis: The garage is open."])

    async def test_the_same_line_said_again_is_texted_again(self):
        await self.happen({"kind": "scanner_drone"}, {"kind": "scanner_drone"})
        self.assertEqual((len(self.heard), len(self.texts())), (2, 2))

    async def test_a_briefing(self):
        self.assertEqual(await self.briefing("Good morning. It is 7 AM."), ["Jarvis: Good morning. It is 7 AM."])

    async def test_an_answer_and_the_lockdown(self):
        the = self.start().desk
        await the.say("Nothing needs you.")
        await the.say("The house is locked.", tell=True)
        await self.quiet_again()
        self.assertEqual(self.texts(), ["Jarvis: Nothing needs you.", "Jarvis: The house is locked."])

    async def test_what_is_not_said_is_not_texted(self):
        self.quiet = True
        self.assertEqual(await self.happen(self.RABBIT, {"kind": "alarm", "device_name": "Hallway"}), ["Jarvis: Smoke: Hallway."])
        self.quiet, self.away = False, True
        self.assertEqual(await self.happen(self.RABBIT), [])
        self.assertEqual(await self.briefing(), [])
        self.away = False
        self.assertEqual(await self.briefing(homepods=()), [])                                  # the speakers are paused

    async def test_a_replay_was_texted_the_first_time(self):
        self.start()
        aid = self.journal.announcement("briefing", "hourly", "Good morning.", ["Den"])
        await jarvis.process_command({"id": "1", "at": dt.datetime.now().timestamp(), "action": "replay", "data": {"id": aid}}, self.alerter)
        await self.quiet_again()
        self.assertEqual((self.heard, self.texts()), (["Good morning."], []))

    async def test_exclude_still_keeps_a_name_off_the_phone(self):
        self.assertEqual(await self.happen(self.RABBIT, {"kind": "car_open"}, exclude=["wildlife"]), ["Jarvis: The car is open."])
        self.assertEqual(await self.briefing(exclude=["hourly"]), [])

    async def test_the_hourly_limit_holds_for_everything(self):
        self.assertEqual(len(await self.happen(self.RABBIT, {"kind": "car_open"}, {"kind": "scanner_drone"}, max_per_hour=2)), 2)
        self.assertEqual(len(self.heard), 3)

    async def test_without_it_nothing_more_is_texted(self):
        self.assertEqual(await self.happen(self.RABBIT, {"kind": "scanner_drone"}, everything=False), ["Jarvis: A drone is nearby."])
        self.assertEqual(await self.briefing(everything=False), [])

    async def test_the_daemon_itself(self):
        """All the way: a camera sees a rabbit, the scheduler's own alerter speaks, the phone gets it."""
        class Cameras:
            listeners = []

            async def run(self):
                self.listeners[0](dict(EverythingSaid.RABBIT))
                await asyncio.sleep(100)

        client, on = FakeClient(), {"enabled": True, "everything": True, "to": ["+15555550123"]}
        with mock.patch.multiple(jarvis, CONDITIONS=ConditionEngine(self.journal, []), FEEDS={}, INFRA=None, QuietMode=lambda cfg: jarvis.QUIET), \
                mock.patch.object(jarvis.Alerter, "prewarm", mock.AsyncMock()), mock.patch.object(feeds, "build_feeds", lambda cfg: {"cameras": Cameras()}), \
                mock.patch.object(sms, "ClickSend", lambda *a: client), mock.patch.dict(os.environ, {"CLICKSEND_USERNAME": "user", "CLICKSEND_API_KEY": "key"}):
            task = asyncio.ensure_future(jarvis.scheduler(dict(self.cfg, broadcasts=[], memory={}, sms=on)))
            for _ in range(400):
                await asyncio.sleep(0.005)
                if client.sent and self.heard:
                    break
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual([body for _, body in client.sent], ["Jarvis: A rabbit at the Gate camera."])

    async def test_trouble_with_the_texts_never_stops_the_voice(self):
        self.start()
        self.alerter.sms.client.send = mock.AsyncMock(side_effect=OSError("no network"))
        await self.alerter.desk.say("One.")
        self.alerter.sms.spoken = mock.Mock(side_effect=RuntimeError("a mistake"))
        with self.assertLogs("jarvis", "ERROR"):
            await self.alerter.desk.say("Two.")
        await self.quiet_again()
        self.assertEqual(self.heard, ["One.", "Two."])


class FromTheTerminal(unittest.TestCase):
    """`jarvis say` and `jarvis test` speak without the daemon, so they text by themselves."""

    def command(self, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Path(tmp.name) / "config.yaml"
        config.write_text("""
assistant_name: Jarvis
homepods: [Den]
memory: {database: %s/journal.sqlite3}
broadcasts: [{name: hourly, times: ["07:00"], prompt: Hello}]
sms: {enabled: true, everything: true, to: ["+15555550123"]}
""" % tmp.name)
        client = FakeClient()
        wav = Path(tmp.name) / "x.wav"
        wav.write_text("audio")

        async def speakers(audio, homepods, volume, results=None):
            await asyncio.sleep(0.05)                                                           # speaking takes longer than sending a text
            return True

        with mock.patch.multiple(jarvis, JOURNAL=None, CONDITIONS=None, PLANNER=None, TEXTS=None, PLAY_LOCK=None, _play=speakers,
                                 synthesize=lambda *a, **k: wav, setup_logging=mock.Mock(), BASE_DIR=Path(tmp.name),
                                 generate_text=lambda prompt, cfg, facts=None: ("Good morning.", [])), \
                mock.patch.object(sms, "ClickSend", lambda *a: client), mock.patch.object(sys, "argv", ["jarvis", "-c", str(config), *args]), \
                mock.patch.dict(os.environ, {"CLICKSEND_USERNAME": "user", "CLICKSEND_API_KEY": "key"}):
            code = jarvis.main()
            jarvis.JOURNAL.close()
        return code, [body for _, body in client.sent]

    def test_say(self):
        self.assertEqual(self.command("say", "Dinner is ready."), (0, ["Jarvis: Dinner is ready."]))

    def test_a_briefing_that_is_tried_out(self):
        self.assertEqual(self.command("test", "hourly"), (0, ["Jarvis: Good morning."]))
        self.assertEqual(self.command("test", "hourly", "--no-play"), (0, []))


if __name__ == "__main__":
    unittest.main()
