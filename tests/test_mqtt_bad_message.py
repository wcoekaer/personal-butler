import datetime as dt
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jarvis
from journal import timestamp

ROOT = Path(__file__).resolve().parent.parent
POWER, AIR = "test/powerpack/state", "homekit/Home/Living Room/Air/Air Quality"
NEVER_READ = "0001-01-01T00:00:00Z"     # what the HomeKit bridge writes for a value it has not read yet


class BadMessages(unittest.TestCase):
    """One message Jarvis cannot use must not stop the others.

    Regression (2026-12-20): the year 1 in UTC is the year 0 west of Greenwich, which datetime
    refuses. The ValueError ended paho's network thread: the home broker, with the Powerpack and
    every other topic on it, stayed silent until a restart, and the message was a retained one,
    so a restart met it again."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        zone = mock.patch.dict(os.environ, {"TZ": "America/Los_Angeles"})
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        cfg = jarvis.load_config(ROOT / "config.example.yaml")["mqtt"]
        off = {"enabled": False}
        self.m = jarvis.MqttState(dict(
            cfg, persist=False, discover=False, topics=[{"topic": POWER}, {"topic": "homekit/#"}],
            unifi=off, internet=off, energy=off,
            cache_file=str(Path(self.tmp.name) / "mqtt.json"), catalog_file=str(Path(self.tmp.name) / "topics.json")))

    def deliver(self, topic, payload, retain=False):
        self.m._on_message(None, None, SimpleNamespace(topic=topic, payload=payload.encode(), retain=retain))

    def test_timestamp_refuses_text_dates_this_time_zone_cannot_show(self):
        self.assertEqual(timestamp(NEVER_READ, 0), 0)
        self.assertIsNone(timestamp("9999-12-31T23:59:59-12:00"))
        self.assertEqual(timestamp("2026-12-20T20:00:00Z"), 1797796800.0)

    def test_a_value_never_read_is_kept_with_unknown_age(self):
        self.deliver(AIR, '{"value": 2, "observed_at": "%s"}' % NEVER_READ, retain=True)
        value, seen = self.m.values[AIR]
        self.assertIn('"value": 2', value)
        self.assertEqual(seen, dt.datetime.fromtimestamp(0))

    def test_an_error_in_one_message_is_logged_and_the_next_one_arrives(self):
        with mock.patch.object(self.m, "check_ranges", side_effect=[RuntimeError("bad reading"), []]):
            with self.assertLogs("jarvis", "ERROR") as logged:
                self.deliver(AIR, "1")
            self.deliver(POWER, '{"soc": 74}')
        self.assertIn(AIR, logged.output[0])
        self.assertEqual(self.m.values[POWER][0], '{"soc": 74}')


if __name__ == "__main__":
    unittest.main()
