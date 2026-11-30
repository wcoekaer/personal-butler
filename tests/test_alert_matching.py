import datetime as dt
import unittest
from pathlib import Path

import jarvis

ROOT = Path(__file__).resolve().parent.parent


def homekit(accessory, characteristic, text):
    return {"kind": "homekit", "accessory": accessory, "room": "Room",
            "characteristic": characteristic, "text": text}


class HomeKitRuleMatching(unittest.TestCase):
    """Plural filter keys (accessories, rooms, characteristics, texts) must apply.

    Regression: `accessories` was read as "accessorys", so the Starlink outage
    rule matched every open door or gate contact sensor."""

    def setUp(self):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        self.alerter = jarvis.Alerter(cfg)
        self.now = dt.datetime(2026, 11, 11, 12, 0)

    def matching(self, ev):
        return [r["name"] for r in self.alerter.rules if self.alerter.matches(r, ev, self.now)]

    def test_open_door_is_not_a_starlink_outage(self):
        self.assertEqual(self.matching(homekit("USL Entry", "Mudroom Entry Contact Sensor State", "open")), [])
        self.assertEqual(self.matching(homekit("Meadow Gate Main Lock", "Contact Sensor State", "open")), [])

    def test_starlink_outage_flag(self):
        self.assertEqual(self.matching(homekit("Starlink Outage", "Contact Sensor State", "open")), ["starlink-outage"])
        self.assertEqual(self.matching(homekit("Starlink Outage", "Contact Sensor State", "closed")), [])

    def test_rain_is_not_spoken_at_night(self):
        ev = {"kind": "rain_soon", "minutes": "12", "when": "in about 12 minutes"}
        at = lambda h, m: [r["name"] for r in self.alerter.rules
                           if self.alerter.matches(r, ev, dt.datetime(2026, 11, 30, h, m))]
        self.assertEqual(at(12, 0), ["rain-soon"])
        for h, m in ((2, 20), (4, 20), (6, 59), (21, 1), (23, 30)):
            self.assertEqual(at(h, m), [], "%02d:%02d" % (h, m))


class ReadingRanges(unittest.TestCase):
    def test_wine_room_alerts_once_per_crossing(self):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        m = jarvis.MqttState(dict(cfg["mqtt"], persist=False, discover=False))
        topic = "/unifi/protect/AABBCC000010/temperature"
        states = [[e["text"] for e in m.check_ranges(topic, c)] for c in ("19.7", "19.0", "17.5", "9.5", "11.0")]
        self.assertEqual(states, [["high"], [], ["ok"], ["low"], ["ok"]])


class ProtectDevicesOnAnotherConsole(unittest.TestCase):
    """The Protect bridge holds "offline" for devices another console runs (a separate NVR):
    cameras the gateway sees but another console adopted, and sensors it never sees at all.
    Regression: briefings and the HUD counted every one of them as offline."""

    def setUp(self):
        import json
        import tempfile
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        self.tmp = Path(tempfile.mkdtemp())   # not this Mac's own cached MQTT and UniFi state
        self.mcfg = dict(cfg["mqtt"], persist=False, discover=False,
                         cache_file=str(self.tmp / "mqtt.json"), catalog_file=str(self.tmp / "topics.json"))
        self.m = jarvis.MqttState(self.mcfg)
        self.now = dt.datetime(2026, 11, 30, 9, 0)
        self.telemetry = lambda mac, other: self.m.unifi.handle("/unifi/protect/x/telemetry", json.dumps(
            {"header": {"modelKey": "camera", "action": "update", "id": "c-" + mac},
             "payload": {"mac": mac, "isAdoptedByOther": other, "canAdopt": False}}), self.now)
        self.m.values["/unifi/protect/availability"] = ("online", self.now)
        self.avail("AABBCC000001", "online")                               # ours: Battery Pad
        self.avail("AABBCC000002", "online", "offline")                    # ours, gone offline: Entry
        self.avail("AABBCC000020", "offline")                              # a SuperLink sensor on the NVR
        self.avail("AABBCC000021", "online", "offline")                    # a camera since moved to the NVR

    def avail(self, mac, *states):
        topic = "/unifi/protect/%s/availability" % mac
        for state in states:
            self.m.values[topic] = (state, self.now)
            self.m.unifi.availability(topic, state, self.now)

    def offline_line(self):
        return [l for l in self.m.summary(self.now).splitlines() if "Protect devices offline" in l]

    def test_only_this_consoles_devices_count(self):
        self.assertEqual(self.offline_line(), ["- UniFi Protect devices offline: 2 of 3"])   # never-online sensor left out
        self.telemetry("AA:BB:CC:00:00:21", True)
        self.assertEqual(self.offline_line(), ["- UniFi Protect devices offline: 1 of 2"])
        self.assertIn("- Camera Entry: OFFLINE", self.m.summary(self.now))   # ours, really offline
        import hud
        saved, jarvis.MQTT = jarvis.MQTT, self.m
        try:
            self.assertEqual(hud.readings(jarvis, self.now)["UniFi Protect devices offline"][0][2], "1 of 2")
        finally:
            jarvis.MQTT = saved

    def test_a_device_adopted_back_counts_again(self):
        self.telemetry("AABBCC000021", True)
        self.telemetry("AABBCC000021", False)
        self.assertEqual(self.offline_line(), ["- UniFi Protect devices offline: 2 of 3"])
        self.avail("AABBCC000020", "online", "offline")    # the sensor joins this console, then drops
        self.assertEqual(self.offline_line(), ["- UniFi Protect devices offline: 3 of 4"])

    def test_named_camera_on_another_console_is_not_reported_offline(self):
        self.telemetry("AABBCC000002", True)
        summary = self.m.summary(self.now)
        self.assertNotIn("Camera Entry", summary)
        self.assertIn("- UniFi Protect devices offline: 1 of 2", summary)

    def test_survives_a_restart(self):
        import json
        self.telemetry("AABBCC000021", True)
        (self.tmp / "unifi.json").write_text(json.dumps(self.m.unifi.state()))
        (self.tmp / "mqtt.json").write_text(json.dumps({t: [v, s.isoformat()] for t, (v, s) in self.m.values.items()}))
        again = jarvis.MqttState(self.mcfg)
        lines = [l for l in again.summary(self.now).splitlines() if "Protect devices offline" in l]
        self.assertEqual(lines, ["- UniFi Protect devices offline: 1 of 2"])

    def test_first_start_learns_from_the_cached_values(self):
        import json
        (self.tmp / "mqtt.json").write_text(json.dumps({
            "/unifi/protect/availability": ["online", self.now.isoformat()],
            "/unifi/protect/AABBCC000001/availability": ["online", self.now.isoformat()],
            "/unifi/protect/AABBCC000020/availability": ["offline", self.now.isoformat()]}))
        fresh = jarvis.MqttState(self.mcfg)
        lines = [l for l in fresh.summary(self.now).splitlines() if "Protect devices offline" in l]
        self.assertEqual(lines, ["- UniFi Protect devices offline: 0 of 1"])


class UnifiAlarmTimestamps(unittest.TestCase):
    """UniFi sensors keep sending the time of their LAST tampering/alarm.
    Regression: an old, cleared tampering re-alerted (urgently) every time it was re-seen."""

    def test_only_fresh_timestamps_alert(self):
        import json
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        u = jarvis.UnifiTracker(cfg["mqtt"]["unifi"])
        now = dt.datetime(2026, 11, 11, 15, 0)
        msg = lambda when: json.dumps({"header": {"modelKey": "sensor", "id": "s1"},
                                       "payload": {"tamperingDetectedAt": int(when.timestamp() * 1000)}})
        topic = "/unifi/protect/x/telemetry"
        old, fresh = now - dt.timedelta(hours=5), now - dt.timedelta(seconds=30)
        self.assertEqual(u.handle(topic, msg(old), now), [])
        self.assertEqual(u.handle(topic, msg(old), now), [])
        self.assertEqual([e["kind"] for e in u.handle(topic, msg(fresh), now)], ["tamper"])
        self.assertEqual(u.handle(topic, msg(fresh), now), [])
        self.assertTrue(any("tampering" in l for l in u.summary(now)))
        self.assertFalse(any("tampering" in l for l in u.summary(now + dt.timedelta(hours=2))))


class TextNumbers(unittest.TestCase):
    """Regression: a sensor publishing its reading as plain text ("19.74", Celsius)
    skipped the C -> F conversion, so briefings called a 67 F wine room "19 degrees"."""

    def test_text_numbers_are_converted(self):
        spec = {"scale": 1.8, "offset": 32, "decimals": 0, "unit": "F"}
        self.assertEqual(jarvis.format_value("19.74", spec), "68 F")
        self.assertEqual(jarvis.format_value(19.74, spec), "68 F")
        self.assertEqual(jarvis.format_value("online", {}), "online")


class RainNowcastAlerts(unittest.TestCase):
    def payload(self, now, rain_from_min=None, raining=False):
        base = int(now.timestamp())
        minutely = [{"dt": base + 60 * i, "precipitation": (0.8 if (raining or (rain_from_min is not None and i >= rain_from_min)) else 0)}
                    for i in range(61)]
        return {"current": {"weather": [{"description": "clouds"}], **({"rain": {"1h": 0.5}} if raining else {})},
                "minutely": minutely}

    def test_announces_rain_once(self):
        import feeds
        now = dt.datetime(2026, 11, 13, 9, 0, tzinfo=dt.timezone.utc)
        f = feeds.RainNowcast({}, (0.0, 0.0)); f.state = {}; f.primed = True
        events = []; f.listeners.append(events.append)
        f.evaluate(self.payload(now, rain_from_min=12), now)
        self.assertEqual([e["minutes"] for e in events], ["12"])
        f.evaluate(self.payload(now + dt.timedelta(minutes=10), rain_from_min=2), now + dt.timedelta(minutes=10))
        self.assertEqual(len(events), 1)                       # no repeat within 2 hours
        f.evaluate(self.payload(now, raining=True), now)
        self.assertEqual(len(events), 1)                       # already raining: nothing new
        g = feeds.RainNowcast({}, (0.0, 0.0)); g.state = {}; g.primed = True
        g.listeners.append(events.append)
        g.evaluate(self.payload(now), now)
        self.assertEqual(len(events), 1)                       # dry hour
        self.assertIn("No rain expected", g.lines(now)[0])


class BroadcastSlotsSurviveRestart(unittest.TestCase):
    """Regression: a restart during the 7 PM briefing made the new process play it
    again (slots up to 2 minutes overdue still fire, and 'started' was in memory only)."""

    def test_started_slots_round_trip(self):
        import tempfile
        old = jarvis.STARTED_FILE
        with tempfile.TemporaryDirectory() as d:
            jarvis.STARTED_FILE = Path(d) / "started.json"
            try:
                slot = ("hourly", dt.datetime.now().replace(second=0, microsecond=0))
                self.assertEqual(jarvis.load_started_slots(), set())
                jarvis.save_started_slots({slot})
                self.assertIn(slot, jarvis.load_started_slots())        # the restarted process skips it
                stale = ("hourly", dt.datetime.now() - dt.timedelta(days=2))
                jarvis.save_started_slots({slot, stale})
                self.assertNotIn(stale, jarvis.load_started_slots())    # old slots are forgotten
            finally:
                jarvis.STARTED_FILE = old


if __name__ == "__main__":
    unittest.main()
