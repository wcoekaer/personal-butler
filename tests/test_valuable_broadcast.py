import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jarvis
from journal import Journal

ROOT = Path(__file__).resolve().parent.parent
DAY = dt.date(2026, 12, 2)


def at(hhmm):
    h, m = map(int, hhmm.split(":"))
    return dt.datetime.combine(DAY, dt.time(h, m))


class OptionalSlots(unittest.TestCase):
    """Hourly updates: 07:00 and 21:00 always play; other hours only when they bring news,
    and never more than max_silence_hours without one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Journal(Path(self.tmp.name) / "journal.db")
        self.old = (jarvis.JOURNAL, jarvis.synthesize)
        jarvis.JOURNAL = self.store
        self.spoken = []
        jarvis.synthesize = lambda text, cfg, workdir: self.spoken.append(text) or Path("/tmp/x.wav")
        self.cfg = {"location": "Home", "failure_message": "Apologies.", "llm": {"provider": "openai"}}
        self.b = {"name": "hourly", "homepods": ["Kitchen"], "prompt": "update", "only_if_valuable": True,
                  "speak_always": [dt.time(7), dt.time(21)], "max_silence_hours": 5.0}
        self.judged = []

    def tearDown(self):
        jarvis.JOURNAL, jarvis.synthesize = self.old
        self.store.close()
        self.tmp.cleanup()

    def heard(self, hhmm, text="Good morning. 52 degrees and clear.", name="hourly"):
        aid = self.store.announcement("briefing", name, text, ["Kitchen"], now=at(hhmm).timestamp() - 120)
        self.store.progress(aid, "delivered")

    def run_slot(self, hhmm, draft="It is 9 AM, 55 degrees.", verdict=None, scheduled=True):
        def judge(prompt, llm):
            self.judged.append(prompt)
            if isinstance(verdict, Exception):
                raise verdict
            return verdict
        with patch.object(jarvis, "briefing_facts", return_value=None), \
             patch.object(jarvis, "render_prompt", return_value="prompt"), \
             patch.object(jarvis, "generate_text", side_effect=draft if isinstance(draft, Exception) else None,
                          return_value=draft), \
             patch.object(jarvis, "ask_json", side_effect=judge):
            with tempfile.TemporaryDirectory() as tmp:
                return jarvis.prepare_broadcast(self.b, self.cfg, at(hhmm), Path(tmp), True, scheduled)

    def statuses(self):
        return [(r["status"], r["error"]) for r in reversed(self.store.announcements())]

    def test_seven_and_nine_pm_always_play_without_asking(self):
        self.heard("06:00")
        self.assertIsNotNone(self.run_slot("07:00")[1])
        self.assertIsNotNone(self.run_slot("21:00")[1])
        self.assertEqual(self.judged, [])

    def test_routine_hour_is_skipped_and_kept_in_the_journal(self):
        self.heard("07:00")
        text, audio, aid = self.run_slot("09:00", verdict='{"speak": false, "reason": "Only the temperature changed."}')
        self.assertIsNone(audio)
        self.assertEqual(self.spoken, [])
        self.assertEqual(self.statuses()[-1], ("skipped", "Only the temperature changed."))
        self.assertIn("Good morning. 52 degrees and clear.", self.judged[0])     # judged against what was heard
        self.assertIn("It is 9 AM, 55 degrees.", self.judged[0])
        self.assertNotIn("It is 9 AM", jarvis.recent_briefings(at("10:00"), {}))   # a skipped draft was not heard

    def test_news_plays(self):
        self.heard("07:00")
        verdict = '```json\n{"speak": true, "reason": "Rain starts within the hour."}\n```'
        self.assertIsNotNone(self.run_slot("10:00", draft="Rain is about to start.", verdict=verdict)[1])
        self.assertEqual(self.spoken, ["Rain is about to start."])

    def test_long_silence_plays_regardless(self):
        self.heard("07:00")
        self.assertIsNotNone(self.run_slot("12:00")[1])          # 5 hours without a briefing
        self.assertEqual(self.judged, [])
        self.heard("12:00")
        self.run_slot("13:00", verdict='{"speak": false, "reason": "nothing new"}')
        self.assertEqual(len(self.judged), 1)

    def test_nothing_heard_in_a_day_plays(self):
        self.assertIsNotNone(self.run_slot("10:00")[1])
        self.assertEqual(self.judged, [])

    def test_unclear_judgement_plays_and_failed_draft_is_silent(self):
        self.heard("07:00")
        self.assertIsNotNone(self.run_slot("09:00", verdict=RuntimeError("down"))[1])
        self.assertIsNotNone(self.run_slot("10:00", verdict="maybe")[1])
        self.spoken.clear()
        self.assertIsNone(self.run_slot("11:00", draft=RuntimeError("LLM down"))[1])   # no apology for an optional slot
        self.assertEqual(self.spoken, [])

    def test_manual_runs_and_other_broadcasts_are_never_judged(self):
        self.heard("07:00")
        self.assertIsNotNone(self.run_slot("09:00", scheduled=False)[1])
        self.b.pop("only_if_valuable")
        self.assertIsNotNone(self.run_slot("10:00")[1])
        self.assertEqual(self.judged, [])


class NightCheck(OptionalSlots):
    """22:00: silent when all clear, and silent when it would only repeat earlier reports."""

    def setUp(self):
        super().setUp()
        self.b = {"name": "security", "homepods": ["Kitchen"], "prompt": "check", "only_if_issues": True,
                  "only_if_valuable": True, "valuable_when": "- a door or lock open right now",
                  "all_clear": "All clear, sir."}

    def test_repeat_of_last_night_is_silent_and_new_issue_plays(self):
        self.heard("21:00", "Good evening. Basement smoke sensor is not reporting.", name="security")
        repeat = "The basement smoke sensor is not reporting. Good night."
        self.assertIsNone(self.run_slot("22:00", draft=repeat,
                                        verdict='{"speak": false, "reason": "Same standing fault as before."}')[1])
        self.assertIn("- a door or lock open right now", self.judged[0])      # the check's own criteria
        door = "The garage side door is unlocked. Good night."
        self.assertIsNotNone(self.run_slot("22:00", draft=door,
                                           verdict='{"speak": true, "reason": "Door unlocked tonight."}')[1])
        self.assertEqual(self.spoken, [door])

    def test_all_clear_stays_silent_without_asking(self):
        self.assertIsNone(self.run_slot("22:00", draft="ALL CLEAR")[1])
        self.assertEqual(self.judged, [])

    # the inherited hourly cases don't apply to the night check
    test_seven_and_nine_pm_always_play_without_asking = None
    test_long_silence_plays_regardless = None
    test_nothing_heard_in_a_day_plays = None
    test_routine_hour_is_skipped_and_kept_in_the_journal = None
    test_news_plays = None
    test_unclear_judgement_plays_and_failed_draft_is_silent = None
    test_manual_runs_and_other_broadcasts_are_never_judged = None


class MarketClose(unittest.TestCase):
    """Weekdays at 13:05 the market report always plays; the 13:00 hour yields to it."""

    def setUp(self):
        self.cfg = jarvis.load_config(ROOT / "config.example.yaml")
        self.b = {x["name"]: x for x in self.cfg["broadcasts"]}
        self.old = (jarvis.JOURNAL, jarvis.synthesize)
        jarvis.JOURNAL = None
        jarvis.synthesize = lambda text, cfg, workdir: Path("/tmp/x.wav")
        self.drafts = []

    def tearDown(self):
        jarvis.JOURNAL, jarvis.synthesize = self.old

    def run_slot(self, name, when, verdict='{"speak": false, "reason": "nothing new"}'):
        def draft(*a, **k):
            self.drafts.append(when)
            return "Update."
        with patch.object(jarvis, "generate_text", side_effect=draft), \
             patch.object(jarvis, "ask_json", return_value=verdict), \
             patch.object(jarvis, "heard_reports", return_value=[{"at": (when - dt.timedelta(hours=2)).timestamp(),
                                                                  "text": "Earlier update."}]):
            with tempfile.TemporaryDirectory() as tmp:
                return jarvis.prepare_broadcast(self.b[name], self.cfg, when, Path(tmp), False, True)

    def test_weekday_one_pm_goes_to_the_market_report(self):
        thursday = dt.datetime(2026, 12, 3, 13, 0)
        self.assertIsNone(self.run_slot("hourly", thursday)[1])
        self.assertEqual(self.drafts, [])                                   # not even drafted
        self.assertIsNotNone(self.run_slot("market", thursday.replace(minute=5), verdict=None)[1])
        self.assertIn("Market close", jarvis.segment_instructions(thursday.replace(minute=5), self.cfg))

    def test_weekend_one_pm_is_an_ordinary_hour(self):
        saturday = dt.datetime(2026, 12, 5, 13, 0)
        self.assertIsNone(jarvis.fixed_broadcast_soon(self.b["hourly"], saturday, self.cfg))
        self.run_slot("hourly", saturday)
        self.assertEqual(self.drafts, [saturday])                           # drafted and judged as usual

    def test_only_reports_that_always_play_are_yielded_to(self):
        night = dt.datetime(2026, 12, 3, 21, 45)                            # the 22:00 check may stay silent
        self.assertIsNone(jarvis.fixed_broadcast_soon(self.b["hourly"], night, self.cfg))
        sunday = dt.datetime(2026, 12, 6, 18, 0)                            # the weekly recap at 18:30 always plays
        self.assertEqual(jarvis.fixed_broadcast_soon(self.b["hourly"], sunday, self.cfg)[1]["name"], "weekly")


class Config(unittest.TestCase):
    def test_example_config(self):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        b = {x["name"]: x for x in cfg["broadcasts"]}
        self.assertEqual(b["hourly"]["speak_always"], [dt.time(7), dt.time(21)])
        self.assertTrue(b["hourly"]["only_if_valuable"])
        self.assertEqual(b["hourly"]["max_silence_hours"], 8.0)
        self.assertEqual((b["market"]["times"], b["market"]["days"]), ([dt.time(13, 5)], [0, 1, 2, 3, 4]))
        self.assertTrue(b["security"]["only_if_valuable"] and b["security"]["valuable_when"])

    def test_display_marks_slots_that_may_stay_silent(self):
        import hud
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        saved = (jarvis.FEEDS, jarvis.MQTT, jarvis.JOURNAL)
        jarvis.FEEDS, jarvis.MQTT, jarvis.JOURNAL = {}, None, None
        try:
            early = hud.build_status(jarvis, cfg, at("06:30"))["voice"]["next"]
            later = hud.build_status(jarvis, cfg, at("09:30"))["voice"]["next"]
        finally:
            jarvis.FEEDS, jarvis.MQTT, jarvis.JOURNAL = saved
        self.assertEqual((early["at"], early["optional"]), ("7:00 AM", False))
        self.assertEqual((later["at"], later["optional"]), ("10:00 AM", True))

    def test_bad_max_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.yaml"
            p.write_text(json.dumps({"homepods": ["A"], "broadcasts": [
                {"name": "h", "times": ["08:00"], "prompt": "x", "max_silence_hours": -1}]}))
            with self.assertRaises(ValueError):
                jarvis.load_config(p)


if __name__ == "__main__":
    unittest.main()
