"""Takeover on the other two displays (scenes.py)."""
import json
import tempfile
import time
import unittest
from pathlib import Path

import scenes

ROOT = Path(__file__).resolve().parents[1]
CFG = {"hud": {"remote": {"path": "/srv/web/house/"}}}


class Sharing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.file = self.dir / "scene.json"

    def leave(self, until=60, **more):
        now = time.time()
        scenes.share(dict({"focus": {"kind": "drone", "since": now, "until": now + until}, "radar_map": {"file": "radar-1.jpg", "miles": 3},
                           "shots": [{"id": "abc", "camera": "Gate"}], "airspace": {"drones": [{"miles": 1}], "restrictions": ["not needed"]},
                           "energy": {"soc": 50}}, **more), self.file)

    def test_the_scene_and_nothing_else_is_left_for_the_other_displays(self):
        self.leave()
        d = json.loads(self.file.read_text())
        self.assertEqual(sorted(d), ["air", "at", "focus", "map", "shots"])
        self.assertEqual(sorted(d["air"]), ["aircraft", "drones", "nearby"])
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_it_is_over_when_its_time_is_over(self):
        self.leave()
        self.assertEqual(scenes.current(CFG, "/srv/web/network", self.file)["from"], "../house/")
        self.assertIsNone(scenes.current(CFG, None, self.file, now=time.time() + 61))
        self.file.write_text("{")
        self.assertIsNone(scenes.current(CFG, None, self.file))

    def test_only_the_pictures_of_the_scene_are_served(self):
        self.leave()
        (self.dir / "hud-shots").mkdir()
        for name in ("radar-1.jpg", "radar-2.jpg", "hud-shots/abc.jpg", "hud-shots/old.jpg", "context.json"):
            (self.dir / name).write_bytes(b"x")
        served = [n for n in ("radar-1.jpg", "radar-2.jpg", "abc.jpg", "old.jpg", "context.json", "../context.json", "scene.json")
                  if scenes.file_for(n, self.file)]
        self.assertEqual(served, ["radar-1.jpg", "abc.jpg"])
        self.assertIsNone(scenes.file_for("abc.jpg", self.file, now=time.time() + 100))

    def test_no_scene_nothing_left(self):
        scenes.share({"focus": None}, self.file)
        self.assertFalse(self.file.exists())


class Pages(unittest.TestCase):
    def test_every_display_carries_the_scene(self):
        for name in ("hud/index.html", "netwatch/page.html", "minions/page.html"):
            raw, page = (ROOT / name).read_text(), scenes.page(ROOT / name)
            self.assertEqual(raw.count(scenes.MARK), 1, name)
            self.assertNotIn(scenes.MARK, page)
            self.assertIn("window.Scene", page)
            self.assertIn("Scene.update(", raw)

    def test_the_other_services_report_the_scene(self):
        from minions import service as minions
        from netwatch import service as netwatch
        for module in (netwatch, minions):
            source = Path(module.__file__).read_text()
            self.assertIn('"scene": scenes.current(', source)
            self.assertIn("await scenes.pause(", source)


class Kinds(unittest.TestCase):
    def test_what_takes_over(self):
        on = lambda ev: bool(scenes.scene_for(ev, "x"))
        self.assertTrue(on({"kind": "drone"}))
        self.assertTrue(on({"kind": "homekit", "text": "DETECTED", "characteristic": "Smoke Detected"}))
        self.assertFalse(on({"kind": "homekit", "text": "detected", "characteristic": "Motion Detected"}))
        self.assertFalse(on({"kind": "detection", "camera_name": "Gate"}))
        self.assertTrue(on({"kind": "weather_alert", "severity": "Extreme"}))
        self.assertFalse(on({"kind": "weather_alert", "severity": "Severe"}))


if __name__ == "__main__":
    unittest.main()
