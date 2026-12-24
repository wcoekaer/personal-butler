"""A display that reacts: while an alert about a drone is spoken, the radar fills the screen."""
import asyncio
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import hud
import jarvis

DRONE = {"kind": "drone", "serial": "1581F0000000TEST", "model": "DJI Mini 3", "miles": 0.8, "dir": "northeast"}
TEXT = "A DJI Mini 3 is flying about 0.8 miles to the northeast."


class Screen:
    """A connected display: keeps the focus of every status it is sent."""

    def __init__(self, broken=False):
        self.seen, self.broken = [], broken

    async def send_str(self, payload):
        if self.broken:
            raise ConnectionError("gone")
        self.seen.append(json.loads(payload).get("focus"))


class Base(unittest.TestCase):
    def setUp(self):
        self.now, self.screen, self.remote = 1_000_000.0, Screen(), []
        self.cfg = {"hud": {"enabled": True, "focus": {"enabled": True}}, "playback": {}, "tts": {}}
        saved = dict(hud.LIVE)
        self.addCleanup(lambda: (hud.LIVE.clear(), hud.LIVE.update(saved)))
        hud.LIVE.update(clients={self.screen}, focus=None, audio=None, map=None)

        async def refresh(j, cfg):
            self.remote.append((hud.current_focus() or {}).get("text"))
        for target, name, value in ((jarvis, "JOURNAL", None), (jarvis, "DESK", None), (hud, "clock", lambda: self.now), (hud, "refresh_remote", refresh),
                                    (hud, "build_status", lambda j, cfg, now=None: {"v": 1})):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def speak(self, ev=DRONE, seconds=5.0, text=TEXT):
        """One alert that takes this long to say; returns what the display had while it was spoken."""
        async def run():
            with hud.focus(jarvis, self.cfg, ev, text):
                await asyncio.sleep(0.01)
                during = hud._augment({}).get("focus")
                self.now += seconds
            await asyncio.sleep(0.01)
            return during
        return asyncio.run(run())

    def shown(self):
        return hud._augment({}).get("focus")


class Focus(Base):
    def test_a_scene_that_goes_on_keeps_its_place(self):
        async def run():
            seen = []
            for title in ("Locking down", "Locked down"):
                self.now += 5
                seen.append(hud.take_over(jarvis, self.cfg, {"kind": "lockdown", "title": title, "scene_id": "a"}, "x", 60))
            return seen
        first, second = asyncio.run(run())
        self.assertEqual((first["id"], first["since"]), (second["id"], second["since"]))
        self.assertEqual((second["title"], second["until"]), ("Locked down", self.now + 60))

    def test_the_radar_is_up_while_the_alert_is_spoken(self):
        during = self.speak()
        self.assertEqual((during["panel"], during["text"]), ("airspace", TEXT))
        self.assertEqual(self.screen.seen[0], during)                    # sent at once, not at the next refresh
        self.assertEqual(self.remote[0], TEXT)                           # and to the remote page

    def test_it_stays_a_moment_and_then_goes(self):
        self.speak(seconds=20)
        self.assertEqual(self.shown()["until"], self.now + 8)
        self.now += 7.9
        self.assertIsNotNone(self.shown())
        self.now += 0.2
        self.assertIsNone(self.shown())

    def test_a_very_short_alert_still_leaves_time_to_look(self):
        self.speak(seconds=1)                                             # e.g. the speakers are paused
        self.assertEqual(self.shown()["until"], 1_000_000.0 + 15)

    def test_a_playback_that_hangs_does_not_keep_the_screen(self):
        self.assertEqual(self.speak()["until"], 1_000_000.0 + 120)

    def test_other_alerts_leave_the_display_alone(self):
        self.assertIsNone(self.speak({"kind": "low_aircraft", "miles": 1.0}))
        self.assertEqual(self.screen.seen, [])
        self.cfg["hud"]["focus"]["kinds"] = ["low_aircraft"]
        self.assertIsNotNone(self.speak({"kind": "low_aircraft", "miles": 1.0}))

    def test_switched_off(self):
        for hcfg in ({"enabled": True}, {"enabled": True, "focus": {"enabled": False}},
                     {"enabled": False, "focus": {"enabled": True}}):
            self.cfg["hud"] = hcfg
            self.assertIsNone(self.speak())

    def test_the_end_of_one_alert_does_not_hide_the_next(self):
        async def run():
            first = hud.focus(jarvis, self.cfg, DRONE, "first")
            first.__enter__()
            with hud.focus(jarvis, self.cfg, DRONE, "second"):
                first.__exit__(None, None, None)
                self.now += 60
                return self.shown()
        self.assertEqual(asyncio.run(run())["text"], "second")

    def test_a_display_that_is_gone_does_not_matter(self):
        hud.LIVE["clients"] = {Screen(broken=True)}
        self.assertIsNotNone(self.speak())

    def test_an_error_in_the_display_never_stops_the_alert(self):
        said = []
        with mock.patch.object(hud, "clock", side_effect=RuntimeError("no clock")), self.assertLogs("jarvis.hud", "WARNING"):
            with hud.focus(jarvis, self.cfg, DRONE, TEXT):
                said.append(TEXT)
        self.assertEqual(said, [TEXT])


class WhileItIsSpoken(Base):
    """Through the real Alerter and the real playback queue; only voice and speakers are replaced."""

    def test_the_radar_waits_for_its_turn_to_speak(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        seen = []

        async def speakers(audio, homepods, volume, result_map=None):
            seen.append((audio.name, (self.shown() or {}).get("text")))
            await asyncio.sleep(0.02)
            result_map is not None and result_map.update({h: True for h in homepods})
            return True

        async def run():
            alerter = SimpleNamespace(cfg=self.cfg, audio_for=lambda text: Path("alert.wav"))
            briefing = asyncio.create_task(jarvis.play(Path("briefing.wav"), ["Kitchen"], 40))
            await asyncio.sleep(0.005)
            alert = asyncio.create_task(jarvis.Alerter._speak(alerter, TEXT, ["Kitchen"], 40, None, ("drone", DRONE)))
            await asyncio.sleep(0.01)
            waiting = self.shown()
            await asyncio.gather(briefing, alert)
            return waiting

        with mock.patch.object(jarvis, "_play", speakers), mock.patch.object(jarvis, "PLAY_LOCK", None), \
                mock.patch.object(jarvis, "JOURNAL", None), \
                mock.patch.object(jarvis, "ALERT_LOG", Path(tmp.name) / "alerts.jsonl"):
            waiting = asyncio.run(run())
        self.assertIsNone(waiting)                                        # a briefing was still playing
        self.assertEqual(seen, [("briefing.wav", None), ("alert.wav", TEXT)])


if __name__ == "__main__":
    unittest.main()
