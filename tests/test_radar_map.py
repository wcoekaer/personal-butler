import base64
import hashlib
import json
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hud
import jarvis
import radarmap

ROOT = Path(__file__).resolve().parent.parent
HOME = {"lat": 37.7694, "lng": -122.4862}          # Golden Gate Park: a public place for the tests
JPEG = b"\xff\xd8\xff\xe0" + b"picture" * 40 + b"\xff\xd9"
PNG = b"\x89PNG\r\n\x1a\n" + b"picture" * 40


def config(home=HOME, **settings):
    return {"feeds": {"home": home}, "hud": {"radar_map": dict({"enabled": True}, **settings)}}


def ground_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance on a 6371 km sphere."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a)) / 1.609344


def unmercator(x, y):
    return math.degrees(2 * math.atan(math.exp(y / radarmap.EARTH)) - math.pi / 2), math.degrees(x / radarmap.EARTH)


class Web:
    """Stands in for the imagery service."""

    def __init__(self, answer=JPEG):
        self.answer, self.urls = answer, []

    def __call__(self, url):
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


class WithDirectory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def make(self, cfg=None, web=None, clock=None):
        web = web or Web()
        return radarmap.RadarMap(config() if cfg is None else cfg, fetch=web, directory=self.dir,
                                 clock=clock or Clock()), web


class TheSquare(unittest.TestCase):
    """The picture must cover exactly the radar: 3 miles from the house to each edge, north up."""

    def test_each_edge_is_the_radius_away_on_the_ground(self):
        for lat, lon in ((37.7694, -122.4862), (60.17, 24.94), (-33.86, 151.21), (0.0, 0.0)):
            xmin, ymin, xmax, ymax = radarmap.mercator_box(lat, lon, 3)
            cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
            centre = unmercator(cx, cy)
            self.assertAlmostEqual(centre[0], lat, places=6)
            self.assertAlmostEqual(centre[1], lon, places=6)
            for edge in ((cx, ymax), (cx, ymin), (xmax, cy), (xmin, cy)):
                miles = ground_miles(lat, lon, *unmercator(*edge))
                self.assertAlmostEqual(miles, 3.0, delta=0.02, msg="%s at %s,%s" % (edge, lat, lon))

    def test_it_is_square_so_north_up_needs_no_stretching(self):
        xmin, ymin, xmax, ymax = radarmap.mercator_box(37.7694, -122.4862, 3)
        self.assertAlmostEqual(xmax - xmin, ymax - ymin, places=6)

    def test_request_asks_for_that_square_at_the_wanted_size(self):
        url = radarmap.request_url("https://maps.example/export?bbox={xmin},{ymin},{xmax},{ymax}&size={size},{size}",
                                   0.0, 0.0, 1, 640)
        self.assertEqual(url, "https://maps.example/export?bbox=-1609.3,-1609.3,1609.3,1609.3&size=640,640")


class GettingThePicture(WithDirectory):
    def test_fetched_once_and_kept(self):
        m, web = self.make()
        self.assertFalse(m.ready())
        self.assertTrue(m.ensure())
        self.assertTrue(m.ready())
        self.assertEqual(m.path.read_bytes(), JPEG)
        self.assertTrue(m.ensure())
        again, web2 = self.make()                      # after a restart
        self.assertTrue(again.ensure())
        self.assertEqual((len(web.urls), len(web2.urls)), (1, 0))

    def test_asks_the_usgs_for_the_square_around_home(self):
        m, web = self.make()
        m.ensure()
        box = radarmap.mercator_box(HOME["lat"], HOME["lng"], 3)
        self.assertTrue(web.urls[0].startswith("https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/"))
        self.assertIn("bbox=%.1f,%.1f,%.1f,%.1f&bboxSR=3857&imageSR=3857" % box, web.urls[0])
        self.assertIn("size=768,768", web.urls[0])

    def test_it_reaches_as_far_as_the_radar(self):
        """One setting: the aircraft on the display, the rings and the picture."""
        cfg = config()
        cfg["feeds"]["low_aircraft"] = {"display_radius_miles": 8}
        m, web = self.make(cfg)
        m.ensure()
        self.assertIn("bbox=%.1f,%.1f,%.1f,%.1f&" % radarmap.mercator_box(HOME["lat"], HOME["lng"], 8), web.urls[0])
        self.assertIn("size=1536,1536", web.urls[0])                 # a takeover shows only the middle of it
        self.assertEqual(m.info()["miles"], 8)

    def test_tells_the_display_what_it_shows(self):
        m, _ = self.make()
        self.assertIsNone(m.info())                    # nothing to show yet
        m.ensure()
        info = m.info()
        self.assertEqual((info["file"], info["miles"], info["opacity"]), (m.path.name, 3, 0.65))
        self.assertEqual(info["credit"], "Imagery: USGS The National Map")
        self.assertRegex(info["file"], r"^radar-[0-9a-f]{12}\.jpg$")

    def test_another_source_needs_its_own_credit(self):
        m, web = self.make(config(source="https://maps.example/x?bbox={xmin},{ymin},{xmax},{ymax}&s={size}",
                                  credit="Imagery: Example", opacity=0.3, size=512), Web(PNG))
        m.ensure()
        self.assertTrue(web.urls[0].startswith("https://maps.example/x?bbox="))
        self.assertTrue(web.urls[0].endswith("&s=512"))
        info = m.info()
        self.assertEqual((info["credit"], info["opacity"]), ("Imagery: Example", 0.3))
        self.assertTrue(info["file"].endswith(".png"))
        uncredited, _ = self.make(config(source="https://maps.example/y?bbox={xmin},{ymin},{xmax},{ymax}"))
        uncredited.ensure()
        self.assertEqual(uncredited.info()["credit"], "")      # never credit the USGS for someone else's picture

    def test_a_new_home_gets_a_new_picture_and_the_old_one_goes(self):
        first, _ = self.make()
        first.ensure()
        moved, web = self.make(config(home={"lat": 40.7829, "lng": -73.9654}))
        self.assertFalse(moved.ready())
        moved.ensure()
        self.assertNotEqual(first.path.name, moved.path.name)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [moved.path.name])

    def test_an_error_answer_is_not_kept(self):
        for answer in (b'{"error":{"code":400,"message":"Invalid bbox"}}', b"", OSError("network down")):
            m, web = self.make(web=Web(answer))
            self.assertFalse(m.ensure())
            self.assertFalse(m.ready())
            self.assertIsNone(m.info())
            self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_failure_is_retried_but_not_every_minute(self):
        clock = Clock()
        m, web = self.make(web=Web(OSError("network down")), clock=clock)
        m.ensure()
        clock.t += 60
        m.ensure()
        self.assertEqual(len(web.urls), 1)
        clock.t += 600
        web.answer = JPEG
        self.assertTrue(m.ensure())
        self.assertEqual(len(web.urls), 2)

    def test_off_unless_switched_on_with_a_home(self):
        for cfg in ({}, {"feeds": {"home": HOME}}, config(enabled=False), config(home={"lat": 0.0, "lng": 0.0}),
                    config(home=None)):
            m, web = self.make(cfg)
            self.assertFalse(m.enabled)
            self.assertFalse(m.ensure())
            self.assertEqual(web.urls, [])

    def test_only_its_own_file_can_be_served(self):
        m, _ = self.make()
        m.ensure()
        self.assertEqual(m.file(m.path.name), m.path)
        self.assertIsNone(m.file("../" + m.path.name))
        self.assertIsNone(m.file("radar-000000000000.jpg"))


class OnTheDisplay(WithDirectory):
    KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")

    def setUp(self):
        super().setUp()
        saved = hud.LIVE.get("map")
        self.addCleanup(lambda: hud.LIVE.__setitem__("map", saved))

    def test_status_names_the_picture_once_there_is_one(self):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        m, _ = self.make()
        hud.LIVE["map"] = m
        self.assertNotIn("radar_map", hud._augment(hud.build_status(jarvis, cfg)))
        m.ensure()
        self.assertEqual(hud._augment(hud.build_status(jarvis, cfg))["radar_map"], m.info())

    def test_web_host_gets_it_encrypted_once(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        m, _ = self.make()
        m.ensure()
        hud.LIVE["map"] = m
        sent, page_hash = [], {"page": hashlib.sha1(hud.scenes.page(hud.PAGE).encode()).hexdigest()}
        with mock.patch.object(hud, "ssh_put", lambda rcfg, name, data: sent.append((name, data))), \
                mock.patch.dict(os.environ, {"HUD_REMOTE_KEY": self.KEY}):
            hud.push_remote({"host": "www.example.com", "path": "/x"}, {"v": 1}, page_hash)
            hud.push_remote({"host": "www.example.com", "path": "/x"}, {"v": 1}, page_hash)
        self.assertEqual([name for name, _ in sent], ["map.enc", "status.enc", "status.enc"])
        box = json.loads(sent[0][1])
        unb64 = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        self.assertEqual(AESGCM(bytes(range(32))).decrypt(unb64(box["iv"]), unb64(box["ct"]), None), JPEG)

    def test_nothing_is_uploaded_before_there_is_a_picture(self):
        m, _ = self.make()
        hud.LIVE["map"] = m
        sent, page_hash = [], {"page": hashlib.sha1(hud.scenes.page(hud.PAGE).encode()).hexdigest()}
        with mock.patch.object(hud, "ssh_put", lambda rcfg, name, data: sent.append(name)), \
                mock.patch.dict(os.environ, {"HUD_REMOTE_KEY": self.KEY}):
            hud.push_remote({"host": "www.example.com", "path": "/x"}, {"v": 1}, page_hash)
        self.assertEqual(sent, ["status.enc"])


if __name__ == "__main__":
    unittest.main()
