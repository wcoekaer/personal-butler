"""A static satellite picture under the airspace radar (hud.radar_map).

One north-up image centred on feeds.home whose edges are exactly the radar's
radius away, fetched once from a public imagery service and kept in
~/Library/Caches/jarvis. The display dims it and draws the radar on top.

Default source: USGS The National Map orthoimagery (public domain, no key, United
States only). Any service that exports an image for a Web Mercator bounding box
works: set `source` with {xmin} {ymin} {xmax} {ymax} {size}, and `credit` as its
terms require.

The request tells that service where the house is (the centre of the square), once
per location. The picture is centred on the house, so the remote page gets it
encrypted like everything else.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Tuple

log = logging.getLogger("jarvis.radarmap")

EARTH = 6378137.0        # radius of the Web Mercator sphere, metres
MILE = 1609.344


def radar_miles(cfg: dict) -> float:
    """How far the radar on the display reaches: the rings, the aircraft on it and the picture under it."""
    return float(((cfg.get("feeds") or {}).get("low_aircraft") or {}).get("display_radius_miles") or 3)
DIR = Path(os.path.expanduser("~/Library/Caches/jarvis"))
NAME = re.compile(r"^radar-[0-9a-f]{12}\.(jpg|png)$")
USGS = ("https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/export"
        "?bbox={xmin},{ymin},{xmax},{ymax}&bboxSR=3857&imageSR=3857&size={size},{size}&format=jpg&f=image")
USGS_CREDIT = "Imagery: USGS The National Map"


def mercator_box(lat: float, lon: float, radius_miles: float) -> Tuple[float, float, float, float]:
    """(xmin, ymin, xmax, ymax) in Web Mercator metres: the square whose edges are
    `radius_miles` on the ground from (lat, lon). Mercator stretches both axes by
    1/cos(latitude), so the square stays a square and north stays up."""
    x = EARTH * math.radians(lon)
    y = EARTH * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    half = radius_miles * MILE / math.cos(math.radians(lat))
    return (x - half, y - half, x + half, y + half)


def request_url(template: str, lat: float, lon: float, radius_miles: float, size: int) -> str:
    xmin, ymin, xmax, ymax = ("%.1f" % v for v in mercator_box(lat, lon, radius_miles))
    return template.format(xmin=xmin, ymin=ymin, xmax=xmax, ymax=ymax, size=int(size))


def download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "home-display/1.0"})
    with urllib.request.urlopen(req, timeout=45) as r:
        return r.read()


def image_kind(data: bytes) -> Optional[str]:
    """File extension for a JPEG or PNG, None for anything else (services answer
    errors with a JSON body and HTTP 200)."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    return None


class RadarMap:
    def __init__(self, cfg: dict, fetch: Optional[Callable[[str], bytes]] = None, directory=None,
                 clock: Callable[[], float] = time.time):
        mcfg = (cfg.get("hud") or {}).get("radar_map") or {}
        home = (cfg.get("feeds") or {}).get("home") or (cfg.get("traffic") or {}).get("home") or {}
        self.lat, self.lon = float(home.get("lat") or 0), float(home.get("lng") or 0)
        self.enabled = bool(mcfg.get("enabled")) and bool(self.lat or self.lon)
        self.miles = radar_miles(cfg)
        # a takeover shows only the middle of a wide picture, so that one has more detail
        self.size = int(mcfg.get("size", 768 if self.miles <= 4 else 1536))
        self.source = mcfg.get("source") or USGS
        self.credit = mcfg.get("credit", USGS_CREDIT if self.source == USGS else "")
        self.opacity = max(0.0, min(1.0, float(mcfg.get("opacity", 0.65))))
        self.fetch = fetch or download
        self.clock = clock
        self.dir = Path(directory) if directory else DIR
        self.url = request_url(self.source, self.lat, self.lon, self.miles, self.size) if self.enabled else ""
        self.id = hashlib.sha1(self.url.encode()).hexdigest()[:12]
        self.path: Optional[Path] = None
        self.failed_at: Optional[float] = None
        if self.enabled:
            self.path = next((p for p in (self.dir / ("radar-%s.%s" % (self.id, ext)) for ext in ("jpg", "png"))
                              if p.is_file()), None)

    def ready(self) -> bool:
        return bool(self.path and self.path.is_file())

    def ensure(self, retry_s: float = 600) -> bool:
        """Fetch the picture when it isn't there yet (blocking). True when it is available."""
        if not self.enabled:
            return False
        if self.ready():
            return True
        now = self.clock()
        if self.failed_at is not None and now - self.failed_at < retry_s:
            return False
        try:
            data = self.fetch(self.url)
            kind = image_kind(data or b"")
            if not kind:
                raise ValueError("the imagery service did not answer with a picture: %r" % (data or b"")[:120])
            self.dir.mkdir(parents=True, exist_ok=True)
            path = self.dir / ("radar-%s.%s" % (self.id, kind))
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except Exception as e:
            self.failed_at = now
            log.warning("radar map not fetched (%s); trying again in %d minutes", e, retry_s // 60)
            return False
        for old in self.dir.glob("radar-*.*"):               # a picture for an earlier home or source
            if old != path and NAME.match(old.name):
                try:
                    old.unlink()
                except OSError:
                    pass
        self.path, self.failed_at = path, None
        log.info("radar map: %d KB kept as %s", len(data) // 1024, path.name)
        return True

    def info(self) -> Optional[dict]:
        """What the display needs: which file, the ground radius it covers, how strongly to show it."""
        if not self.ready():
            return None
        return {"file": self.path.name, "miles": self.miles, "opacity": self.opacity, "credit": self.credit}

    def file(self, name: str) -> Optional[Path]:
        """The path for /map/<name>: only the current picture."""
        return self.path if self.ready() and name == self.path.name else None
