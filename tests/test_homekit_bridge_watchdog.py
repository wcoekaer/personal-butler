import argparse
import datetime as dt
import importlib.util
import json
import os
import unittest

_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "helpers", "homekit_watchdog.py")
_spec = importlib.util.spec_from_file_location("homekit_watchdog", _PATH)
hw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hw)

NOW = 1_800_000_000.0
MIN = 60.0
HOUR = 3600.0


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cfg(**kw):
    base = dict(heartbeat_minutes=5, stall_hours=6, quiet_minutes=40, missing_minutes=2,
                grace_minutes=10, max_per_hour=3)
    base.update(kw)
    return argparse.Namespace(**base)


def state(connected_ago=HOUR, heartbeat_ago=1 * MIN, started_ago=2 * HOUR, notified_ago=10 * MIN):
    st = hw.State()
    st.connected_since = None if connected_ago is None else NOW - connected_ago
    if heartbeat_ago is not None:
        body = {"ts": iso(NOW - heartbeat_ago), "started_at": iso(NOW - started_ago), "pid": 1}
        if notified_ago is not None:
            body["last_notification_at"] = iso(NOW - notified_ago)
        st.on_message(hw.HEARTBEAT_TOPIC, json.dumps(body).encode())
    return st


class Decide(unittest.TestCase):
    def test_healthy_bridge_is_left_alone(self):
        self.assertIsNone(hw.decide(state(), NOW, True, cfg()))

    def test_stopped_heartbeat_restarts(self):
        self.assertIn("no heartbeat", hw.decide(state(heartbeat_ago=7 * MIN), NOW, True, cfg()))

    def test_no_judgement_without_a_settled_broker_connection(self):
        self.assertIsNone(hw.decide(state(connected_ago=None, heartbeat_ago=HOUR), NOW, True, cfg()))
        # just reconnected after a broker outage: the retained heartbeat is old, the bridge is not at fault yet
        self.assertIsNone(hw.decide(state(connected_ago=1 * MIN, heartbeat_ago=HOUR), NOW, True, cfg()))

    def test_missing_process(self):
        st = state()
        st.missing_since = NOW - 1 * MIN
        self.assertIsNone(hw.decide(st, NOW, False, cfg()))
        st.missing_since = NOW - 3 * MIN
        self.assertIn("not running", hw.decide(st, NOW, False, cfg()))
        st.connected_since = None  # the process check does not need the broker
        self.assertIn("not running", hw.decide(st, NOW, False, cfg()))

    def test_notification_stall(self):
        stalled = state(started_ago=20 * HOUR, notified_ago=7 * HOUR)
        self.assertIn("no HomeKit notification", hw.decide(stalled, NOW, True, cfg()))
        self.assertIsNone(hw.decide(stalled, NOW, True, cfg(stall_hours=0)))  # off
        self.assertIsNone(hw.decide(state(started_ago=20 * HOUR, notified_ago=1 * HOUR), NOW, True, cfg()))
        # a young bridge that has had no notification yet is not stalled
        self.assertIsNone(hw.decide(state(started_ago=2 * HOUR, notified_ago=None), NOW, True, cfg()))
        self.assertIn("no HomeKit notification",
                      hw.decide(state(started_ago=7 * HOUR, notified_ago=None), NOW, True, cfg()))

    def test_grace_and_backoff(self):
        st = state(heartbeat_ago=30 * MIN)
        st.restarts = [NOW - 5 * MIN]
        self.assertIsNone(hw.decide(st, NOW, True, cfg()))  # still in the grace period
        st.restarts = [NOW - 50 * MIN, NOW - 35 * MIN, NOW - 20 * MIN]
        self.assertIsNone(hw.decide(st, NOW, True, cfg()))  # three this hour: back off
        st.restarts = [NOW - 3 * HOUR]
        self.assertIn("no heartbeat", hw.decide(st, NOW, True, cfg()))

    def test_bridge_without_heartbeat_is_judged_by_its_snapshot(self):
        st = state(heartbeat_ago=None)
        st.on_message("homekit/Home/Room/Door/Contact Sensor State", json.dumps({"ts": iso(NOW - 20 * MIN)}).encode())
        self.assertIsNone(hw.decide(st, NOW, True, cfg()))
        st = state(heartbeat_ago=None)
        st.on_message("homekit/Home/Room/Door/Contact Sensor State", json.dumps({"ts": iso(NOW - 45 * MIN)}).encode())
        self.assertIn("nothing published", hw.decide(st, NOW, True, cfg()))


class Messages(unittest.TestCase):
    def test_older_retained_heartbeat_does_not_win(self):
        st = state(heartbeat_ago=1 * MIN)
        st.on_message(hw.HEARTBEAT_TOPIC, json.dumps({"ts": iso(NOW - HOUR), "started_at": iso(NOW - 2 * HOUR)}).encode())
        self.assertAlmostEqual(st.heartbeat_at, NOW - 1 * MIN, delta=1)

    def test_junk_and_deletions_are_ignored(self):
        st = hw.State()
        for payload in (b"", b"not json", b"[1, 2]", json.dumps({"ts": "yesterday"}).encode()):
            st.on_message(hw.HEARTBEAT_TOPIC, payload)
        self.assertIsNone(st.heartbeat_at)
        self.assertIsNone(st.bridge_msg_at)

    def test_parse_ts(self):
        self.assertEqual(hw.parse_ts("2026-01-01T00:00:00Z"),
                         dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc).timestamp())
        self.assertIsNone(hw.parse_ts(None))
        self.assertIsNone(hw.parse_ts("soon"))


if __name__ == "__main__":
    unittest.main()
