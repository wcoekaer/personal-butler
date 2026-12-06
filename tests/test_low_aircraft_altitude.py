"""Low aircraft heights: ADS-B/UAT altitudes are pressure altitudes (29.92 inHg), so they are
corrected with the local altimeter setting, and height above ground is measured over the
ground under the aircraft (SRTM terrain), not the house's elevation."""

import asyncio
import gzip
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path

import feeds

HOME = (37.0, -122.0)   # placeholder home: the south-west corner of tile N37W122
N = 1201                # a 3-arc-second tile keeps the fixture small


def write_tile(folder: Path, name: str, meters_at) -> None:
    """A synthetic SRTM tile: meters_at(row, col) -> elevation in meters (int)."""
    rows = bytearray()
    for r in range(N):
        rows += struct.pack(">%dh" % N, *[meters_at(r, c) for c in range(N)])
    (folder / (name + ".hgt.gz")).write_bytes(gzip.compress(bytes(rows), compresslevel=1))


def hillside(r, c):
    """The house on a ridge (244 m = 800 ft) along the tile's south edge, flats (61 m = 200 ft)
    to the north; one void cell."""
    if (r, c) == (600, 600):
        return -32768
    return 244 if r >= 1190 else 61


class BrokenSession:
    def get(self, *a, **kw):
        raise OSError("offline")


class AltitudeCorrection(unittest.TestCase):
    def test_pressure_altitude_to_altitude_above_sea_level(self):
        # 650 ft pressure altitude with the altimeter at 30.18 inHg is about 889 ft above sea level
        self.assertAlmostEqual(feeds.true_altitude_ft(650, 1022.1), 889, delta=3)
        self.assertAlmostEqual(feeds.true_altitude_ft(650, 1013.25), 650, delta=1)
        self.assertLess(feeds.true_altitude_ft(650, 1000.0), 650)      # low pressure: reads high
        self.assertEqual(feeds.true_altitude_ft(650, None), 650)        # no setting: unchanged


class TerrainTiles(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        write_tile(self.dir, "N37W122", hillside)
        self.terrain = feeds.Terrain(self.dir)
        asyncio.run(self.terrain.ensure(BrokenSession(), *HOME))   # cached on disk: no download

    def test_tile_names(self):
        self.assertEqual(feeds.Terrain.tile_name(37.4, -122.3), "N37W123")
        self.assertEqual(feeds.Terrain.tile_name(37.0, -122.0), "N37W122")
        self.assertEqual(feeds.Terrain.tile_name(-33.9, 151.2), "S34E151")

    def test_ground_under_points(self):
        self.assertAlmostEqual(self.terrain.elevation_ft(*HOME), 800.5, delta=1)          # the ridge
        self.assertAlmostEqual(self.terrain.elevation_ft(HOME[0] + 1 / 69.0, HOME[1]), 200.1, delta=1)
        self.assertIsNone(self.terrain.elevation_ft(37.5, -121.5))    # the void cell
        self.assertIsNone(self.terrain.elevation_ft(36.5, -122.5))    # a tile not loaded

    def test_missing_tile_and_failed_download(self):
        empty = feeds.Terrain(Path(tempfile.mkdtemp()))
        asyncio.run(empty.ensure(BrokenSession(), *HOME))
        self.assertIsNone(empty.elevation_ft(*HOME))


def target(vid, miles_north, pressure_alt_ft):
    return {"vehicle_id": vid, "latitude": HOME[0] + miles_north / 69.0, "longitude": HOME[1],
            "altitude_ft": pressure_alt_ft, "source_protocol": "adsb_1090", "callsign": vid}


class LowAircraftHeights(unittest.TestCase):
    def poll(self, targets, terrain, metar_age_s=600, stations=("KXYZ",)):
        f = feeds.LowAircraft.__new__(feeds.LowAircraft)
        f.cfg = {"radius_miles": 2, "max_altitude_ft_agl": 1200, "home_elevation_ft": 800,
                 "display_radius_miles": 3, "display_max_altitude_ft_agl": 4000,
                 "altimeter_stations": list(stations)}
        f.home, f.interval, f.primed, f.journal, f.state, f.events = HOME, 30, True, None, {}, []
        f.terrain = terrain
        f.listeners = [f.events.append]

        async def get_json(session, url, **kw):
            if "aviationweather.gov" in url:
                return [{"icaoId": "KXYZ", "obsTime": int(time.time() - metar_age_s), "altim": 1022.1}]
            return {"targets": targets}
        f.get_json = get_json
        os.environ.setdefault("AIRSPACE_URL", "http://x")
        os.environ.setdefault("AIRSPACE_API_KEY", "k")
        asyncio.run(f.poll(BrokenSession()))
        return f

    def terrain(self):
        d = Path(tempfile.mkdtemp())
        write_tile(d, "N37W122", hillside)
        return feeds.Terrain(d)

    def test_height_over_the_ground_under_the_aircraft(self):
        # pressure altitude 650 ft, 1 mile north over the flats: ~889 ft above sea level, ~690 ft
        # above the ground there. Measured from the house's 800 ft with no correction this was
        # "-150", spoken as "0 feet".
        f = self.poll([target("LOW", 1.0, 650), target("MID", 1.5, 2000)], self.terrain())
        low = [e for e in f.events if e["kind"] == "low_aircraft"]
        self.assertEqual([e["callsign"] for e in low], ["LOW"])
        self.assertEqual(low[0]["altitude"], "700 feet")
        self.assertAlmostEqual(f.state["tracks"]["LOW"]["agl"], 689, delta=5)
        mid = [n for n in f.state["nearby"] if n["label"] == "MID"]
        self.assertAlmostEqual(mid[0]["agl"], 2040, delta=10)
        self.assertEqual(f.state["altimeter"]["station"], "KXYZ")

    def test_stale_altimeter_is_not_used(self):
        f = self.poll([target("LOW", 1.0, 650)], self.terrain(), metar_age_s=4 * 3600)
        self.assertAlmostEqual(f.state["tracks"]["LOW"]["agl"], 450, delta=5)   # 650 - 200, uncorrected

    def test_without_terrain_the_house_elevation_is_the_ground(self):
        f = self.poll([target("LOW", 1.0, 650)], None, stations=())
        self.assertEqual(f.state["tracks"]["LOW"]["agl"], -150)                # previous behavior


if __name__ == "__main__":
    unittest.main()
