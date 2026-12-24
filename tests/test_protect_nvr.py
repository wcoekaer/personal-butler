import datetime as dt
import tempfile
import unittest
from pathlib import Path

import feeds
import jarvis
import protect_nvr

ROOT = Path(__file__).resolve().parent.parent
T0 = dt.datetime(2026, 11, 30, 10, 0)


def camera(state="CONNECTED", name="Driveway"):
    return ("camera", {"id": "cam1", "name": name, "type": "UVC G4 Pro", "mac": "AABBCC000030", "state": state})


def sensor(state="CONNECTED", low=False, temperature=18.5):
    return ("sensor", {"id": "sen1", "name": "Wine Room Sensor", "type": "USL-Environmental-US",
                       "mac": "AA:BB:CC:00:00:10", "state": state,
                       "batteryStatus": {"percentage": 9 if low else 95, "isLow": low},
                       "stats": {"temperature": {"value": temperature, "status": "neutral"},
                                 "humidity": {"value": 59, "status": "neutral"},
                                 "light": {"value": None, "status": "unknown"}}})


class NvrDevices(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir, feeds.STATE_DIR = feeds.STATE_DIR, Path(self.tmp.name)   # not the real saved state
        self.feed = protect_nvr.ProtectNvr({"host": "192.168.1.20", "poll_seconds": 60, "offline_minutes": 5}, (0.0, 0.0))
        self.feed.primed = True
        self.events, self.readings = [], []
        self.feed.listeners.append(self.events.append)
        self.feed.sink = lambda topic, payload: self.readings.append((topic, payload))

    def tearDown(self):
        feeds.STATE_DIR = self.state_dir
        self.tmp.cleanup()

    def poll(self, minutes, *devices):
        now = T0 + dt.timedelta(minutes=minutes)
        self.feed.evaluate({"name": "Example NVR"}, list(devices), now)
        self.feed.ok_at = now
        return now

    def test_all_connected(self):
        now = self.poll(0, camera(), sensor())
        self.assertEqual(self.events, [])
        self.assertEqual(self.feed.lines(now), ["- UniFi Protect devices offline on the Example NVR (separate NVR): 0 of 2"])

    def test_offline_is_announced_after_the_grace_period_and_once(self):
        self.poll(0, camera(), sensor())
        self.poll(1, camera("DISCONNECTED"), sensor())
        self.poll(4, camera("DISCONNECTED"), sensor())
        self.assertEqual(self.events, [])                          # a short drop is not announced
        self.poll(7, camera("DISCONNECTED"), sensor())
        now = self.poll(8, camera("DISCONNECTED"), sensor())
        self.assertEqual([(e["kind"], e["device_name"], e["minutes"]) for e in self.events],
                         [("nvr_device_offline", "Driveway", "6")])
        self.assertEqual(self.feed.lines(now)[:2], [
            "- UniFi Protect devices offline on the Example NVR (separate NVR): 1 of 2",
            "- NVR camera offline: Driveway (UVC G4 Pro) since 10:01 AM"])
        self.poll(9, camera(), sensor())
        self.assertEqual([e["kind"] for e in self.events], ["nvr_device_offline", "nvr_device_online"])

    def test_a_short_drop_is_never_announced_back(self):
        self.poll(0, camera("DISCONNECTED"), sensor())
        self.poll(2, camera(), sensor())
        self.assertEqual(self.events, [])

    def test_sensor_readings_reach_the_mqtt_topics_the_bridge_used(self):
        self.poll(0, camera(), sensor())
        self.assertEqual(self.readings, [("/unifi/protect/AABBCC000010/temperature", "18.5"),
                                         ("/unifi/protect/AABBCC000010/humidity", "59")])
        self.readings.clear()
        self.poll(1, sensor("DISCONNECTED"))
        self.assertEqual(self.readings, [])                        # no stale reading from a disconnected sensor
        self.feed.cfg["readings"] = False
        self.poll(2, sensor())
        self.assertEqual(self.readings, [])

    def test_low_battery_and_unreachable_nvr(self):
        now = self.poll(0, sensor(low=True))
        self.assertIn("- Low sensor battery (NVR): Wine Room Sensor, 9%", self.feed.lines(now))
        later = now + dt.timedelta(minutes=10)
        self.assertEqual(self.feed.lines(later),
                         ["- UniFi Protect devices on the Example NVR (separate NVR): UNKNOWN (NVR not reachable)"])

    def test_a_removed_device_is_forgotten(self):
        self.poll(0, camera(), sensor())
        now = self.poll(1, sensor())
        self.assertEqual(self.feed.lines(now)[0], "- UniFi Protect devices offline on the Example NVR (separate NVR): 0 of 1")


class NvrInJarvis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.state_dir, feeds.STATE_DIR = feeds.STATE_DIR, tmp
        self.cfg = jarvis.load_config(ROOT / "config.example.yaml")
        self.feed = protect_nvr.ProtectNvr(self.cfg["feeds"]["protect_nvr"], (0.0, 0.0))
        self.feed.primed = True

    def tearDown(self):
        feeds.STATE_DIR = self.state_dir
        self.tmp.cleanup()

    def test_alerts_are_daytime_only(self):
        alerter = jarvis.Alerter(self.cfg)
        events = []
        self.feed.listeners.append(events.append)
        self.feed.evaluate({}, [camera("DISCONNECTED")], T0)
        self.feed.evaluate({}, [camera("DISCONNECTED")], T0 + dt.timedelta(minutes=6))
        ev = events[0]
        rules = [r for r in alerter.rules if alerter.matches(r, ev, T0)]
        self.assertEqual([r["name"] for r in rules], ["nvr-device-offline"])
        self.assertEqual(alerter.render(rules[0]["messages"][0], ev),
                         "A note from the NVR, sir: Driveway has been offline for 6 minutes.")
        self.assertEqual([r for r in alerter.rules if alerter.matches(r, ev, dt.datetime(2026, 11, 30, 2, 0))], [])

    def test_readings_drive_the_mqtt_range_alerts(self):
        m = jarvis.MqttState(dict(self.cfg["mqtt"], persist=False, discover=False,
                                  cache_file=str(Path(self.tmp.name) / "mqtt.json"),
                                  catalog_file=str(Path(self.tmp.name) / "topics.json")))
        events = []
        m.listeners.append(events.append)
        self.feed.sink = m.inject
        self.feed.evaluate({}, [sensor(temperature=19.7)], T0)     # 67.5 F: above the example's 67 F
        self.assertIn("/unifi/protect/AABBCC000010/temperature", m.values)
        self.assertEqual([(e["kind"], e["text"]) for e in events], [("reading_alert", "high")])

    def test_hud_counts_the_nvr_devices(self):
        import hud
        self.feed.evaluate({"name": "Example NVR"}, [camera("DISCONNECTED"), sensor(low=True)], T0)
        self.feed.evaluate({"name": "Example NVR"}, [camera("DISCONNECTED"), sensor(low=True)], T0 + dt.timedelta(minutes=6))
        self.feed.ok_at = T0 + dt.timedelta(minutes=6)
        saved_feeds, saved_mqtt = jarvis.FEEDS, jarvis.MQTT
        jarvis.FEEDS, jarvis.MQTT = {"protect_nvr": self.feed}, None
        try:
            sec = hud.build_status(jarvis, self.cfg, T0 + dt.timedelta(minutes=7))["security"]
        finally:
            jarvis.FEEDS, jarvis.MQTT = saved_feeds, saved_mqtt
        self.assertEqual(sec["devices_offline"], "1 of 2")
        self.assertEqual(sec["cameras_offline"], ["Driveway"])
        self.assertIn("Wine Room Sensor", sec["low_batteries"])


class WhatItsCamerasNotice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        before, feeds.STATE_DIR = feeds.STATE_DIR, Path(tmp.name)
        self.addCleanup(setattr, feeds, "STATE_DIR", before)
        self.feed = protect_nvr.ProtectNvr({"host": "192.168.1.20", "detections": {"cameras": ["Meadow"], "types": ["person", "animal"]}}, (0.0, 0.0))
        self.feed.primed, self.events = True, []
        self.feed.listeners.append(self.events.append)
        self.feed.evaluate({"name": "Example NVR"}, [camera(name="Meadow"), ("camera", dict(camera(name="Bedroom")[1], id="cam2"))], T0)

    def hear(self, types, eid="ev1", device="cam1", start=T0, kind="smartDetectZone", what="add"):
        self.feed.noticed({"type": what, "item": {"id": eid, "modelKey": "event", "type": kind, "device": device, "start": start.timestamp() * 1000,
                                                  "smartDetectTypes": types}}, T0 + dt.timedelta(seconds=2))

    def test_a_detection_once(self):
        self.hear(["animal"])
        self.hear(["animal"], what="update")
        self.hear(["animal", "person", "vehicle"], what="update")          # only what is new, and asked for
        self.assertEqual([(e["kind"], e["camera_name"], e["types"], e["recorder"]) for e in self.events],
                         [("detection", "Meadow", ["animal"], True), ("detection", "Meadow", ["person"], True)])

    def test_what_is_not_passed_on(self):
        self.hear(["person"], device="cam2")                               # a camera nobody named: a bedroom, say
        self.hear(["person"], start=T0 - dt.timedelta(minutes=10))          # an old event that ended
        self.hear([], kind="motion")
        self.feed.noticed({"type": "update", "item": {"modelKey": "camera", "id": "cam1"}}, T0)
        self.feed.noticed({}, T0)
        self.assertEqual(self.events, [])

    def test_only_with_cameras_named(self):
        self.assertFalse(protect_nvr.ProtectNvr({"host": "192.168.1.20"}, (0.0, 0.0)).watched)
        self.assertEqual((self.feed.camera("meadow"), self.feed.camera("Pond")), ("cam1", ""))

if __name__ == "__main__":
    unittest.main()
