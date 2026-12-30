"""External feeds for Jarvis: weather alerts, earthquakes, wildfires, outdoor
air quality, flight restrictions and low aircraft near home.

Each feed polls on its own interval, keeps a little state on disk (so restarts
don't re-announce old items), emits real-time events to listeners (the
Alerter) and offers summary lines for the briefing prompt.

Sources and their terms:
  - NWS api.weather.gov: public; requests carry a User-Agent identifying the app.
  - USGS earthquake GeoJSON feeds: public domain, updated every minute.
  - NIFC WFIGS current incidents (ArcGIS): public; includes CAL FIRE incidents.
    (CAL FIRE's own incident API blocks automated clients.)
  - IQAir AirVisual (free Community plan, IQAIR_API_KEY): 10,000 calls/month,
    5/minute; credited as IQAir when spoken.
  - OSP airspace server (AIRSPACE_URL / AIRSPACE_API_KEY): NOTAMs and live targets.
  - aviationweather.gov METAR API (NOAA, public, no key): the altimeter setting that
    corrects aircraft pressure altitudes; requested by airport id only.
  - SRTM 1-arc-second terrain (NASA, public domain) from AWS Open Data
    (elevation-tiles-prod): one 1x1 degree tile, downloaded once and read locally.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import math
import os
import re
import struct
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

log = logging.getLogger("jarvis")

USER_AGENT = "jarvis-home-briefings/1.0 (personal, non-commercial)"
STATE_DIR = Path(os.path.expanduser("~/Library/Caches/jarvis/feeds"))


def miles_between(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 3958.8 * math.asin(math.sqrt(a))


def bearing_deg(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Degrees clockwise from north, 0 to 360."""
    y = math.sin(math.radians(lng2 - lng1)) * math.cos(math.radians(lat2))
    x = (math.cos(math.radians(lat1)) * math.sin(math.radians(lat2))
         - math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(math.radians(lng2 - lng1)))
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def bearing_word(lat1: float, lng1: float, lat2: float, lng2: float) -> str:
    deg = bearing_deg(lat1, lng1, lat2, lng2)
    return ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"][int((deg + 22.5) // 45) % 8]


def parse_time(value) -> Optional[dt.datetime]:
    """ISO string or epoch milliseconds -> aware datetime."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc)
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def local_hm(t: Optional[dt.datetime]) -> str:
    return t.astimezone().strftime("%-I:%M %p") if t else "?"


def true_altitude_ft(pressure_alt_ft: float, altimeter_hpa: Optional[float]) -> float:
    """ADS-B/UAT altitudes are pressure altitudes (referenced to 29.92 inHg / 1013.25 hPa).
    With the local altimeter setting this gives the altitude above sea level, as a
    cockpit altimeter would show it (standard atmosphere). High pressure makes the
    pressure altitude read low: at 30.18 inHg by about 240 ft."""
    if not altimeter_hpa:
        return pressure_alt_ft
    static_hpa = 1013.25 * (1 - pressure_alt_ft / 145366.45) ** (1 / 0.190284)
    return 145366.45 * (1 - (static_hpa / altimeter_hpa) ** 0.190284)


class Terrain:
    """Ground elevation under a point, from SRTM 1-arc-second tiles (NASA, public domain)
    as AWS Open Data serves them (elevation-tiles-prod, "skadi" layout). Each 1x1 degree
    tile (about 6.5 MB) is downloaded once into the cache and read locally: only the
    tile's name leaves the house, never a position."""

    URL = "https://s3.amazonaws.com/elevation-tiles-prod/skadi/{folder}/{name}.hgt.gz"
    RETRY_SECONDS = 3600

    def __init__(self, folder: Path):
        self.folder = folder
        self.tiles: Dict[str, bytes] = {}
        self.failed_at: Dict[str, float] = {}

    @staticmethod
    def tile_name(lat: float, lng: float) -> str:
        la, lo = math.floor(lat), math.floor(lng)
        return "%s%02d%s%03d" % ("N" if la >= 0 else "S", abs(la), "E" if lo >= 0 else "W", abs(lo))

    async def ensure(self, session, lat: float, lng: float) -> None:
        """Load the tile under (lat, lng), downloading it first if it isn't cached."""
        import gzip

        name = self.tile_name(lat, lng)
        if name in self.tiles or time.time() - self.failed_at.get(name, 0) < self.RETRY_SECONDS:
            return
        path = self.folder / (name + ".hgt.gz")
        try:
            if not path.exists():
                import aiohttp

                url = self.URL.format(folder=name[:3], name=name)
                async with session.get(url, headers={"User-Agent": USER_AGENT},
                                       timeout=aiohttp.ClientTimeout(total=180)) as r:
                    if r.status != 200:
                        raise RuntimeError("terrain tile %s HTTP %s" % (name, r.status))
                    body = await r.read()
                self.folder.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(body)
                tmp.replace(path)
            data = gzip.decompress(path.read_bytes())
            n = math.isqrt(len(data) // 2)
            if n < 2 or n * n * 2 != len(data):
                raise ValueError("terrain tile %s has an unexpected size" % name)
            self.tiles[name] = data
        except Exception as e:
            self.failed_at[name] = time.time()
            log.warning("terrain tile %s unavailable (%s); using the house elevation", name, str(e)[:100])

    def elevation_ft(self, lat: float, lng: float) -> Optional[float]:
        """Ground elevation in feet (bilinear between the four posts around the point);
        None when the tile isn't loaded or the point is in a void."""
        data = self.tiles.get(self.tile_name(lat, lng))
        if not data:
            return None
        n = math.isqrt(len(data) // 2)
        row = (math.floor(lat) + 1 - lat) * (n - 1)     # rows run north to south
        col = (lng - math.floor(lng)) * (n - 1)
        r0, c0 = min(int(row), n - 2), min(int(col), n - 2)
        fr, fc = row - r0, col - c0

        def post(r: int, c: int) -> int:
            i = 2 * (r * n + c)
            return struct.unpack(">h", data[i:i + 2])[0]

        corners = [post(r0, c0), post(r0, c0 + 1), post(r0 + 1, c0), post(r0 + 1, c0 + 1)]
        if -32768 in corners:
            return None
        meters = (corners[0] * (1 - fr) * (1 - fc) + corners[1] * (1 - fr) * fc
                  + corners[2] * fr * (1 - fc) + corners[3] * fr * fc)
        return meters * 3.28084


class Feed:
    """Base class: interval polling, persistent state, listeners."""

    name = "feed"

    def __init__(self, cfg: dict, home: Tuple[float, float]):
        self.cfg = cfg
        self.home = home
        self.interval = float(cfg.get("poll_seconds", 300))
        self.listeners: List = []
        self.path = STATE_DIR / (self.name + ".json")
        try:
            self.state = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.primed = bool(self.state.get("primed"))
        self.ok_at = dt.datetime.fromtimestamp(self.state['ok_at']) if self.state.get('ok_at') else None
        self.journal = None

    def save(self) -> None:
        self.state["primed"] = self.primed
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        tmp.replace(self.path)

    def emit(self, ev: dict) -> None:
        if not self.primed:
            return  # first poll after install: record, don't announce
        log.info("event: %s", ev)
        for listener in self.listeners:
            listener(ev)

    def distance(self, lat: float, lng: float) -> float:
        return miles_between(self.home[0], self.home[1], lat, lng)

    def direction(self, lat: float, lng: float) -> str:
        return bearing_word(self.home[0], self.home[1], lat, lng)

    def bearing(self, lat: float, lng: float) -> int:
        return round(bearing_deg(self.home[0], self.home[1], lat, lng)) % 360

    async def poll(self, session) -> None:
        raise NotImplementedError

    def lines(self, now: dt.datetime) -> List[str]:
        return []

    async def get_json(self, session, url: str, **kw):
        headers = dict(kw.pop("headers", {}), **{"User-Agent": USER_AGENT})
        async with session.get(url, headers=headers, **kw) as r:
            if r.status != 200:
                raise RuntimeError("%s HTTP %s" % (self.name, r.status))
            return json.loads(await r.text())

    async def run(self) -> None:
        import aiohttp

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            while True:
                try:
                    await self.poll(session)
                    self.primed = True
                    self.ok_at = dt.datetime.now()
                    self.state['ok_at'] = self.ok_at.timestamp()
                    if self.journal:
                        self.journal.health(self.name, 'ok', 'last poll succeeded', self.interval * 3)
                    self.save()
                except Exception as e:  # never log URLs: some carry API keys
                    log.warning("%s poll failed: %s", self.name, str(e)[:120] if "key=" not in str(e) else type(e).__name__)
                    if self.journal:
                        self.journal.health(self.name, 'error', type(e).__name__, self.interval * 3)
                await asyncio.sleep(self.interval)


# --------------------------------------------------------------------------- NWS


class WeatherAlerts(Feed):
    """Active NWS watches/warnings/advisories for the house's exact point."""

    name = "weather_alerts"

    async def poll(self, session) -> None:
        url = "https://api.weather.gov/alerts/active?point=%.4f,%.4f" % self.home
        data = await self.get_json(session, url, headers={"Accept": "application/geo+json"})
        active = {}
        for f in data.get("features", []):
            p = f.get("properties") or {}
            if p.get("status") != "Actual" or p.get("messageType") == "Cancel":
                continue
            # Updates reference the original; key by event + onset so an update isn't "new".
            key = "%s|%s" % (p.get("event"), (p.get("onset") or p.get("effective") or "")[:13])
            active[key] = {"event": p.get("event", "Weather alert"), "severity": p.get("severity", "Unknown"),
                           "headline": p.get("headline", ""), "ends": p.get("ends") or p.get("expires"),
                           "instruction": (p.get("instruction") or "")[:300],
                           "description": (p.get("description") or "")[:600]}
        known = self.state.get("active", {})
        for key, a in active.items():
            if key not in known:
                ends = parse_time(a["ends"])
                # what officials actually said (non-weather emergency messages carry it in the description)
                text = " ".join((a.get("description") or a.get("instruction") or "").split())
                sentences = re.split(r"(?<=[.!?])\s+", text)
                self.emit({"kind": "weather_alert", "event": a["event"], "severity": a["severity"],
                           "until": ends.astimezone().strftime("%A %-I %p") if ends else "further notice",
                           "headline": a.get("headline", ""), "details": " ".join(sentences[:2])[:300]})
        self.state["active"] = active

    def lines(self, now):
        out = []
        for a in self.state.get("active", {}).values():
            ends = parse_time(a["ends"])
            if ends and ends.timestamp() <= now.timestamp():
                continue
            out.append("- %s (%s) until %s" % (a["event"], a["severity"],
                                               ends.astimezone().strftime("%a %-I %p") if ends else "further notice"))
        return out


# --------------------------------------------------------------------------- USGS


def spoken_place(place: str) -> str:
    """USGS '4 km NW of Portola Valley, CA' -> 'near Portola Valley'."""
    import re

    near = re.match(r"^\d+(\.\d+)? km [NSEW]{1,3} of ", place or "")
    place = re.sub(r", (CA|California)$", "", (place or "")[near.end() if near else 0:])
    return ("near " + place if near else place) or "location unknown"


class Earthquakes(Feed):
    """USGS real-time feed; announce quakes by magnitude/distance tiers.

    `urgent` rules make a quake `earthquake_urgent` (an alert rule that speaks day and night):
    {magnitude, miles} within that distance of home, or {magnitude, region: California} anywhere
    USGS places it in that state ("..., CA", "Northern California"; not Baja California).

    The list is read every `poll_seconds`. With `live` (the default) the USGS's own product feed is listened to as well: it has the first
    automatic solution a minute or two sooner. Neither is an early warning."""

    name = "earthquakes"
    LIVE = "wss://earthquake.usgs.gov/pdl/east/products/notifications/subscribe"

    def __init__(self, cfg, home):
        super().__init__(cfg, home)
        # (min magnitude, max miles): small and close, or big and far
        self.tiers = [tuple(t) for t in cfg.get("tiers", [[3.0, 50], [4.5, 150], [6.0, 500]])]
        self.urgent_rules = list(cfg.get("urgent") or [])

    def notable(self, mag: float, miles: float) -> bool:
        return any(mag >= m and miles <= d for m, d in self.tiers)

    @staticmethod
    def in_region(place: str, region: str) -> bool:
        place = place or ""
        if region.lower() in ("california", "ca"):
            return bool(re.search(r",\s*CA$|\bCalifornia\b", place)) and not re.search(r"Baja California", place, re.I)
        return region.lower() in place.lower()

    def urgent(self, mag: float, miles: float, place: str) -> bool:
        for r in self.urgent_rules:
            if mag < float(r.get("magnitude", 99)):
                continue
            if "miles" in r and miles <= float(r["miles"]):
                return True
            if r.get("region") and self.in_region(place, r["region"]):
                return True
        return False

    async def poll(self, session) -> None:
        feed = "all_hour" if self.primed else "all_day"
        data = await self.get_json(session, "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/%s.geojson" % feed)
        for f in sorted(data.get("features", []), key=lambda f: (f.get("properties") or {}).get("time") or 0):       # the quake before its aftershocks
            p, g = f.get("properties") or {}, (f.get("geometry") or {}).get("coordinates") or []
            if p.get("type") == "earthquake" and p.get("mag") is not None and len(g) >= 2:
                self.evaluate(f.get("id"), float(p["mag"]), g[1], g[0], p.get("place", ""), p.get("time"), p.get("felt"))
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=8)).timestamp() * 1000
        self.state["seen"] = {k: v for k, v in self.state.get("seen", {}).items() if (v.get("time") or 0) >= cutoff}

    def evaluate(self, qid: str, mag: float, lat: float, lng: float, place: str, when: Optional[float], felt=None, live: bool = False) -> bool:
        """One quake, from the list or from the live feed. True when it was passed on."""
        seen: Dict[str, dict] = self.state.setdefault("seen", {})
        miles = self.distance(lat, lng)
        urgent = self.urgent(mag, miles, place)
        if qid not in seen:                              # another network has its own id for the same quake
            twin = next((k for k, v in seen.items() if when and abs((v.get("time") or 0) - when) < 20000 and abs(v["miles"] - miles) < 60), None)
            if twin and live:
                return False                             # the list says which of them is right
            qid = twin or qid
        if qid not in seen and not urgent and not self.notable(mag, miles):
            return False
        # already announced; again only if a revised magnitude now makes it urgent
        if qid in seen and (seen[qid].get("urgent") or not urgent):
            seen[qid].update(mag=round(mag, 1), miles=round(miles))         # corrected: quake.py looks at it again
            return False
        q = {"mag": round(mag, 1), "place": spoken_place(place), "miles": round(miles),
             "dir": self.direction(lat, lng), "time": when, "felt": felt, "urgent": urgent}
        seen[qid] = q
        self.emit({"kind": "earthquake_urgent" if urgent else "earthquake", "magnitude": "%.1f" % q["mag"],
                   "distance": "%d miles" % q["miles"], "direction": q["dir"], "place": q["place"],
                   "miles": miles, "mag": q["mag"], "device": qid, "struck": (when or 0) / 1000, "advice": ""})
        return True

    def heard(self, msg: dict, now: float) -> bool:
        """One message of the live feed; it carries every product for the whole world. True when it was passed on."""
        product = (msg.get("notification") or {}).get("product") or {}
        p, kind = product.get("properties") or {}, (product.get("id") or {}).get("type")
        if kind != "origin" or product.get("status") == "DELETE" or p.get("event-type", "earthquake") != "earthquake":
            return False
        try:
            when = dt.datetime.fromisoformat(p["eventtime"].replace("Z", "+00:00")).timestamp()
            mag, lat, lng, qid = float(p["magnitude"]), float(p["latitude"]), float(p["longitude"]), p["eventsource"] + p["eventsourcecode"]
        except (KeyError, TypeError, ValueError, AttributeError):
            return False                                 # no magnitude yet
        if not -60 <= now - when <= 3600:
            return False                                 # somebody went over an old one
        return self.evaluate(qid, mag, lat, lng, p.get("title") or "", when * 1000, live=True)

    async def listen(self) -> None:
        """Stay on the live feed; a lost connection is opened again, ever more slowly while that fails."""
        import aiohttp

        wait, up = 5.0, False
        while True:
            try:
                async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT}) as session:
                    async with session.ws_connect(self.LIVE, heartbeat=30) as ws:
                        if not up:
                            log.info("earthquakes: listening to the live feed of the USGS")
                        up, wait = True, 5.0
                        while True:                      # the world is never quiet for this long
                            m = await asyncio.wait_for(ws.receive(), 900)
                            if m.type != aiohttp.WSMsgType.TEXT:
                                break
                            try:
                                if self.heard(json.loads(m.data), dt.datetime.now().timestamp()):
                                    self.save()
                            except (ValueError, AttributeError, TypeError) as e:
                                log.warning("earthquakes: a message could not be read (%s)", type(e).__name__)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if up:
                    log.warning("earthquakes: the live feed stopped (%s); trying again, and the list is read as before", type(e).__name__)
                up = False
            await asyncio.sleep(wait)
            wait = min(300.0, wait * 2)

    async def run(self) -> None:
        await asyncio.gather(super().run(), *([self.listen()] if self.cfg.get("live", True) else []))

    def recent(self, since: dt.datetime) -> List[dict]:
        ts = since.timestamp() * 1000
        return sorted((q for q in self.state.get("seen", {}).values() if (q.get("time") or 0) >= ts),
                      key=lambda q: q["time"])

    def lines(self, now):
        return ["- M%.1f %s, %d miles %s of home, at %s" % (q["mag"], q["place"], q["miles"], q["dir"],
                                                           local_hm(parse_time(q["time"])))
                for q in self.recent(now - dt.timedelta(hours=24))]


# --------------------------------------------------------------------------- wildfires


def acres_text(acres) -> str:
    if acres is None:
        return "size unknown"
    if acres < 1:
        return "under an acre"
    return "{:,.0f} acres".format(acres)


class Wildfires(Feed):
    """Current wildfire incidents near home from NIFC WFIGS (includes CAL FIRE)."""

    name = "wildfires"
    URL = ("https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
           "WFIGS_Incident_Locations_Current/FeatureServer/0/query")

    async def poll(self, session) -> None:
        radius = float(self.cfg.get("watch_miles", 60))
        params = {"where": "IncidentTypeCategory='WF'", "geometry": "%f,%f" % (self.home[1], self.home[0]),
                  "geometryType": "esriGeometryPoint", "inSR": "4326", "distance": str(radius),
                  "units": "esriSRUnit_StatuteMile", "spatialRel": "esriSpatialRelIntersects",
                  "outFields": "IncidentName,IncidentSize,PercentContained,FireDiscoveryDateTime,POOCounty,IrwinID",
                  "f": "geojson"}
        data = await self.get_json(session, self.URL, params=params)
        alert_miles = float(self.cfg.get("alert_miles", 25))
        fires = {}
        known = self.state.get("fires", {})
        for f in data.get("features", []):
            p, g = f.get("properties") or {}, (f.get("geometry") or {}).get("coordinates") or []
            if len(g) < 2:
                continue
            fid = p.get("IrwinID") or p.get("IncidentName")
            miles = self.distance(g[1], g[0])
            name = re.sub(r"^[A-Z]{2}[ -]?[A-Z0-9]{2,5}[ -]\d+ +(?=\w)", "", str(p.get("IncidentName") or "").strip())     # "CA GNP 12008 TENNESSEE"
            fire = {"name": (name or "Unnamed").title() + " Fire", "acres": p.get("IncidentSize"),
                    "contained": p.get("PercentContained"), "county": p.get("POOCounty"), "miles": round(miles),
                    "dir": self.direction(g[1], g[0]), "discovered": p.get("FireDiscoveryDateTime")}
            fires[fid] = fire
            if fid not in known and miles <= alert_miles:
                self.emit({"kind": "wildfire", "fire": fire["name"], "distance": "%d miles" % fire["miles"],
                           "direction": fire["dir"], "county": fire.get("county") or "", "miles": miles,
                           "acres": acres_text(fire["acres"])})
        self.state["fires"] = fires

    def lines(self, now):
        out = []
        for fire in sorted(self.state.get("fires", {}).values(), key=lambda f: f["miles"]):
            acres = acres_text(fire.get("acres"))
            cont = "%d%% contained" % fire["contained"] if fire.get("contained") is not None else "containment unknown"
            out.append("- %s, %s County: %s, %s, %d miles %s" % (fire["name"], fire.get("county") or "?", acres,
                                                                cont, fire["miles"], fire["dir"]))
        return out


# --------------------------------------------------------------------------- outdoor air (IQAir)


AQI_BANDS = [(50, "good"), (100, "moderate"), (150, "unhealthy for sensitive groups"),
             (200, "unhealthy"), (300, "very unhealthy"), (10_000, "hazardous")]
POLLUTANTS = {"p2": "PM2.5", "p1": "PM10", "o3": "ozone", "n2": "nitrogen dioxide", "s2": "sulfur dioxide",
              "co": "carbon monoxide"}


def aqi_band(aqi: int) -> str:
    return next(name for top, name in AQI_BANDS if aqi <= top)


class OutdoorAir(Feed):
    """US AQI for the nearest IQAir city; announces threshold crossings."""

    name = "outdoor_air"

    async def poll(self, session) -> None:
        key = os.environ.get("IQAIR_API_KEY")
        if not key:
            return
        data = await self.get_json(session, "https://api.airvisual.com/v2/nearest_city",
                                   params={"lat": "%.4f" % self.home[0], "lon": "%.4f" % self.home[1], "key": key})
        d = data.get("data") or {}
        pol = (d.get("current") or {}).get("pollution") or {}
        if pol.get("aqius") is None:
            raise ValueError('IQAir response has no air quality observation')
        aqi = int(pol["aqius"])
        self.state["current"] = {"aqi": aqi, "band": aqi_band(aqi), "main": POLLUTANTS.get(pol.get("mainus"), pol.get("mainus")),
                                 "city": d.get("city"), "ts": pol.get("ts")}
        # announce each threshold once per crossing; re-arm 10 points below
        fired = self.state.setdefault("fired", [])
        for th in sorted(self.cfg.get("thresholds", [100, 150]), reverse=True):
            if aqi > th and th not in fired:
                fired.append(th)
                self.emit({"kind": "air_quality", "aqi": str(aqi), "band": aqi_band(aqi), "threshold": th,
                           "pollutant": self.state["current"]["main"] or "particulates"})
                break
        self.state["fired"] = [th for th in fired if aqi > th - 10]

    def lines(self, now):
        c = self.state.get("current")
        if not c:
            return []
        return ["- Outdoor air (IQAir, %s): US AQI %d, %s, mainly %s" % (c["city"], c["aqi"], c["band"], c["main"])]


# --------------------------------------------------------------------------- airspace: TFRs / NOTAMs


def polygon_contains(lng: float, lat: float, ring: List[List[float]]) -> bool:
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


class FlightRestrictions(Feed):
    """TFRs and drone-relevant NOTAMs within a radius of home (airspace server)."""

    name = "flight_restrictions"
    TYPES = {"tfr", "uas", "sua", "disaster"}

    async def poll(self, session) -> None:
        url = (os.environ.get("AIRSPACE_URL") or "").rstrip("/")
        key = os.environ.get("AIRSPACE_API_KEY")
        if not url or not key:
            return
        data = await self.get_json(session, url + "/api/notams", params={"status": "active", "limit": "1000"},
                                   headers={"X-API-Key": key})
        radius = float(self.cfg.get("watch_miles", 10))
        now = dt.datetime.now(dt.timezone.utc)
        found = {}
        for n in data.get("notams", []):
            subject = n.get("subject") or ""
            relevant = (n.get("notam_type") in self.TYPES or n.get("affects_uas")
                        or "TEMPORARY FLIGHT RESTRICTION" in subject.upper())
            geom = n.get("geometry") or {}
            if not relevant or geom.get("type") not in ("Polygon", "MultiPolygon"):
                continue
            rings = geom["coordinates"] if geom["type"] == "Polygon" else [p[0] for p in geom["coordinates"]]
            inside = any(polygon_contains(self.home[1], self.home[0], r) for r in rings)
            nearest = min(self.distance(pt[1], pt[0]) for r in rings for pt in r)
            if not inside and nearest > radius:
                continue
            start, until = parse_time(n.get("effective_from")), parse_time(n.get("effective_until"))
            if (start and start > now + dt.timedelta(hours=24)) or (until and until < now):
                continue
            found[n["notam_id"]] = {"type": n.get("notam_type"), "uas": bool(n.get("affects_uas")),
                                    "inside": inside, "miles": round(nearest, 1),
                                    "subject": " ".join(subject.split())[:220],
                                    "from": n.get("effective_from"), "until": n.get("effective_until"),
                                    "floor_m": n.get("floor_m"), "ceiling_m": n.get("ceiling_m")}
        known = self.state.get("active", {})
        for nid, f in found.items():
            if nid not in known:
                where = "over the house" if f["inside"] else "%.0f miles from home" % f["miles"]
                self.emit({"kind": "flight_restriction", "where": where,
                           "restriction": "temporary flight restriction" if f["type"] == "tfr" or "TEMPORARY FLIGHT" in f["subject"].upper()
                           else "airspace notice affecting drones" if f["uas"] else "airspace restriction",
                           "until": local_hm(parse_time(f["until"])) if f["until"] else "further notice",
                           "subject": f["subject"]})
        self.state["active"] = found

    def lines(self, now):
        out = []
        for f in self.state.get("active", {}).values():
            where = "covers the house" if f["inside"] else "%.0f mi away" % f["miles"]
            until = parse_time(f["until"])
            out.append("- %s%s (%s, until %s): %s" % (f["type"].upper(), ", affects drones" if f["uas"] else "",
                                                      where, until.astimezone().strftime("%a %-I:%M %p") if until else "further notice",
                                                      f["subject"][:160]))
        return out


# --------------------------------------------------------------------------- airspace: low aircraft


class LowAircraft(Feed):
    """Manned aircraft low and close to the house (ADS-B/UAT via the airspace
    server); notes helicopters that linger (circling) nearby.

    Height above ground is measured over the ground under the aircraft (SRTM terrain),
    from its pressure altitude corrected with the altimeter setting of a nearby airport
    (aviationweather.gov METAR). Without them, the house's elevation is the ground and
    the pressure altitude is used as reported."""

    name = "low_aircraft"
    NOT_FLYING = ("ground_vehicle", "bodycam", "dashcam")        # also in the airspace server's list of targets
    METAR_URL = "https://aviationweather.gov/api/data/metar?ids=%s&format=json"

    def __init__(self, cfg: dict, home: Tuple[float, float]):
        super().__init__(cfg, home)
        self.terrain = Terrain(STATE_DIR / "terrain") if cfg.get("terrain", True) else None

    def flying(self, t: dict, agl: Optional[float]) -> bool:
        """For the display only. The server's list does not say what is on the ground, so slow and low (or slow without a height) is."""
        if t.get("on_ground") or (t.get("vehicle_type") or "").lower() in self.NOT_FLYING:
            return False
        speed = t.get("speed_kts")
        return speed is None or float(speed) >= 35 or (agl is not None and agl >= 150)

    async def altimeter_hpa(self, session) -> Optional[float]:
        """The newest altimeter setting among `altimeter_stations`, refreshed every 10 minutes;
        None when none is configured or the newest report is over 3 hours old."""
        stations = [str(s).strip().upper() for s in self.cfg.get("altimeter_stations") or [] if str(s).strip()]
        if not stations:
            return None
        alt = self.state.get("altimeter") or {}
        if time.time() - alt.get("fetched", 0) >= 600:
            alt["fetched"] = time.time()
            try:
                reports = await self.get_json(session, self.METAR_URL % ",".join(stations))
                usable = [m for m in reports or [] if m.get("icaoId") in stations
                          and isinstance(m.get("altim"), (int, float)) and 900 <= m["altim"] <= 1100
                          and isinstance(m.get("obsTime"), (int, float))]
                if usable:
                    m = max(usable, key=lambda x: x["obsTime"])
                    alt.update(hpa=float(m["altim"]), station=m["icaoId"], observed=float(m["obsTime"]))
            except Exception as e:
                log.warning("low_aircraft: altimeter setting unavailable (%s)", str(e)[:100])
            self.state["altimeter"] = alt
        if alt.get("hpa") and time.time() - alt.get("observed", 0) <= 3 * 3600:
            return alt["hpa"]
        return None

    async def poll(self, session) -> None:
        url = (os.environ.get("AIRSPACE_URL") or "").rstrip("/")
        key = os.environ.get("AIRSPACE_API_KEY")
        if not url or not key:
            return
        data = await self.get_json(session, url + "/api/targets", headers={"X-API-Key": key})
        radius = float(self.cfg.get("radius_miles", 2))
        ceiling = float(self.cfg.get("max_altitude_ft_agl", 1500))
        home_ground = float(self.cfg.get("home_elevation_ft", 820))   # used where terrain is unknown
        linger = float(self.cfg.get("linger_minutes", 5))
        # display-only tier: shown on the HUD radar (green), never announced; at any height unless a ceiling is set
        show_radius = float(self.cfg.get("display_radius_miles", 3))
        show_ceiling = float(self.cfg.get("display_max_altitude_ft_agl") or math.inf)
        altimeter = await self.altimeter_hpa(session)
        if self.terrain:
            # the tiles under the area where the height decides something
            reach = (radius if math.isinf(show_ceiling) else max(radius, show_radius)) / 69.0
            for dlat in (-reach, reach):
                for dlng in (-reach, reach):
                    await self.terrain.ensure(session, self.home[0] + dlat,
                                              self.home[1] + dlng / math.cos(math.radians(self.home[0])))
        now = dt.datetime.now()
        tracks: Dict[str, dict] = self.state.get("tracks", {})
        seen_now = set()
        nearby = []

        def show(t, miles, agl, label, heli=False, drone=False):
            if miles <= show_radius and (agl is None or agl <= show_ceiling) and (drone or self.flying(t, agl)):
                nearby.append({"id": str(t.get("vehicle_id")), "label": label, "heli": heli, "drone": drone, "miles": round(miles, 1),
                               "agl": None if agl is None else int(agl), "dir": self.direction(t["latitude"], t["longitude"]),
                               "deg": self.bearing(t["latitude"], t["longitude"])})

        for t in data.get("targets", []):
            proto = (t.get("source_protocol") or "").lower()
            if t.get("latitude") is None or t.get("longitude") is None:
                continue
            miles = self.distance(t["latitude"], t["longitude"])
            if "remote" in proto or t.get("altitude_ft") is None:
                # announcing drones is up to the airspace drone monitor, and without a height nothing is low
                drone = "remote" in proto
                show(t, miles, None, t.get("callsign") or ("drone" if drone else "aircraft"), drone=drone)
                continue
            ground = self.terrain.elevation_ft(t["latitude"], t["longitude"]) if self.terrain else None
            agl = true_altitude_ft(float(t["altitude_ft"]), altimeter) - (home_ground if ground is None else ground)
            vtype = (t.get("vehicle_type") or "aircraft").lower()
            heli = "heli" in vtype or "rotor" in vtype
            label = t.get("callsign") or ("helicopter" if heli else "aircraft")
            if miles > radius or agl > ceiling:
                show(t, miles, agl, label, heli, drone=vtype == "drone")
                continue
            vid = str(t.get("vehicle_id"))
            seen_now.add(vid)
            tr = tracks.get(vid) or {"first": now.isoformat(), "announced": None, "loiter_announced": None}
            tr.update(last=now.isoformat(), label=label, heli=heli, miles=round(miles, 1), agl=int(agl),
                      dir=self.direction(t["latitude"], t["longitude"]), deg=self.bearing(t["latitude"], t["longitude"]))
            tracks[vid] = tr
            kind_word = "helicopter" if heli else "aircraft"
            if not tr["announced"]:
                tr["announced"] = now.isoformat()
                self.state.setdefault("history", []).append(
                    {"at": now.isoformat(), "label": label, "heli": heli, "agl": int(agl),
                     "miles": round(miles, 1), "dir": tr["dir"]})
                self.emit({"kind": "low_aircraft", "aircraft": kind_word, "callsign": str(t.get("callsign") or ""),
                           "altitude": "%d feet" % max(0, round(agl, -2)), "distance": "%.1f miles" % miles,
                           "direction": tr["dir"], "miles": miles, "deg": tr["deg"]})
            elif (heli and not tr["loiter_announced"]
                  and now - dt.datetime.fromisoformat(tr["first"]) >= dt.timedelta(minutes=linger)):
                tr["loiter_announced"] = now.isoformat()
                self.emit({"kind": "aircraft_loiter", "aircraft": kind_word, "callsign": str(t.get("callsign") or ""),
                           "minutes": str(int(linger)), "direction": tr["dir"]})
        self.state["nearby"] = sorted(nearby, key=lambda x: x["miles"])[:150]
        self.state["nearby_at"] = now.isoformat()
        # forget aircraft that left 30+ minutes ago (a later return is a new sighting)
        cutoff = now - dt.timedelta(minutes=30)
        self.state["tracks"] = {k: v for k, v in tracks.items()
                                if k in seen_now or dt.datetime.fromisoformat(v["last"]) > cutoff}
        self.state["history"] = [h for h in self.state.get("history", [])
                                 if h["at"] >= (now - dt.timedelta(days=8)).isoformat()]

    def lines(self, now):
        since = (now - dt.timedelta(hours=2)).isoformat()
        return ["- %s: %s, about %d ft above ground, within %s miles" % (
                    local_hm(dt.datetime.fromisoformat(h["at"])),
                    "helicopter" if h["heli"] else "aircraft " + h["label"], h["agl"], self.cfg.get("radius_miles", 2))
                for h in self.state.get("history", []) if h["at"] >= since]


class SolarWeather(Feed):
    """NWS hourly cloud cover intervals for the optional energy planner."""
    name = 'solar_weather'

    async def poll(self, session):
        url = self.state.get('grid_url')
        if not url:
            point = await self.get_json(session, 'https://api.weather.gov/points/%.4f,%.4f' % self.home)
            url = point['properties']['forecastGridData']
        if not url.startswith('https://api.weather.gov/'):
            raise ValueError('unexpected NWS grid URL')
        grid = await self.get_json(session, url)
        hours = []
        for item in grid['properties']['skyCover']['values']:
            start, duration = item['validTime'].split('/')
            match = re.fullmatch(r'P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?', duration)
            at = parse_time(start)
            value = item.get('value')
            if not match or not at or value is None:
                continue
            d, h, m, s = [int(v or 0) for v in match.groups()]
            end = at.timestamp() + d * 86400 + h * 3600 + m * 60 + s
            if end > time.time():
                hours.append({'start': at.timestamp(), 'end': end, 'cloud': max(0, min(100, float(value)))})
        if not hours:
            raise ValueError('NWS returned no usable cloud forecast')
        self.state.update(grid_url=url, hours=hours)


class WeatherForecast(Feed):
    """NWS forecast for the house's exact point, in 12-hour periods
    (Today, Tonight, Friday, ...): temperature, conditions, rain chance, wind.
    The /points lookup (which forecast office and grid cell) is cached."""

    name = "forecast"

    async def poll(self, session) -> None:
        url = self.state.get("forecast_url")
        if not url:
            point = await self.get_json(session, "https://api.weather.gov/points/%.4f,%.4f" % self.home,
                                        headers={"Accept": "application/geo+json"})
            url = point["properties"]["forecast"]
        if not url.startswith("https://api.weather.gov/"):
            raise ValueError("unexpected NWS forecast URL")
        data = await self.get_json(session, url, headers={"Accept": "application/geo+json"})
        periods = []
        for p in (data.get("properties") or {}).get("periods", [])[:14]:
            rain = (p.get("probabilityOfPrecipitation") or {}).get("value")
            periods.append({"name": p.get("name"), "day": bool(p.get("isDaytime")),
                            "temp": p.get("temperature"), "unit": p.get("temperatureUnit", "F"),
                            "short": p.get("shortForecast", ""), "detail": p.get("detailedForecast", "")[:400],
                            "rain": rain, "wind": ("%s %s" % (p.get("windSpeed", ""), p.get("windDirection", ""))).strip(),
                            "start": p.get("startTime")})
        if not periods:
            raise ValueError("NWS returned no forecast periods")
        self.state.update(forecast_url=url, periods=periods,
                          updated=(data.get("properties") or {}).get("updated") or dt.datetime.now().isoformat())

    def lines(self, now, count: int = 6):
        out = []
        for p in self.state.get("periods", [])[:count]:
            rain = ", %d%% chance of rain" % p["rain"] if p.get("rain") else ""
            out.append("- %s: %s %s%s; %s, wind %s. %s" % (
                p["name"], "high" if p["day"] else "low", "%s°%s" % (p["temp"], p["unit"]), rain,
                p["short"], p["wind"] or "calm", p["detail"]))
        return out


class RainNowcast(Feed):
    """OpenWeather One Call 3.0 minute-by-minute precipitation for the next hour:
    announces rain about to start ("in about 12 minutes"). Needs OPENWEATHER_API_KEY
    with the "One Call by Call" subscription (1,000 free calls/day; ~144 used at
    the default 10-minute interval). While the key is rejected it retries hourly."""

    name = "rain_nowcast"

    async def poll(self, session) -> None:
        import time as _time

        key = os.environ.get("OPENWEATHER_API_KEY")
        if not key or _time.time() < self.state.get("blocked_until", 0):
            return
        params = {"lat": "%.4f" % self.home[0], "lon": "%.4f" % self.home[1], "units": "imperial",
                  "exclude": "daily,alerts", "appid": key}
        async with session.get("https://api.openweathermap.org/data/3.0/onecall", params=params,
                               headers={"User-Agent": USER_AGENT}) as r:
            if r.status == 401:
                if not self.state.get("blocked_until"):
                    log.warning("rain nowcast: OpenWeather rejected the key (not active yet, or no One Call "
                                "by Call subscription); retrying hourly")
                self.state["blocked_until"] = _time.time() + 3600
                return
            if r.status != 200:
                raise RuntimeError("rain_nowcast HTTP %s" % r.status)
            data = json.loads(await r.text())
        self.state.pop("blocked_until", None)
        self.evaluate(data, dt.datetime.now(dt.timezone.utc))

    def evaluate(self, data: dict, now: dt.datetime) -> None:
        threshold = float(self.cfg.get("threshold_mm_per_hour", 0.1))
        lead = float(self.cfg.get("lead_minutes", 30))
        minutely = data.get("minutely") or []
        current = data.get("current") or {}
        raining_now = bool((current.get("rain") or {}).get("1h")) or (
            bool(minutely) and float(minutely[0].get("precipitation") or 0) >= threshold)
        start = None
        for m in minutely:
            t = dt.datetime.fromtimestamp(m["dt"], dt.timezone.utc)
            if float(m.get("precipitation") or 0) >= threshold and t > now:
                start = t
                break
        mins = round((start - now).total_seconds() / 60) if start else None
        self.state["now"] = {"raining": raining_now, "starts_in_min": mins,
                             "desc": ((current.get("weather") or [{}])[0]).get("description", ""),
                             "at": now.isoformat(timespec="minutes")}
        last = self.state.get("announced")
        quiet = dt.timedelta(minutes=float(self.cfg.get("repeat_minutes", 120)))
        recently = last and now - dt.datetime.fromisoformat(last) < quiet
        if not raining_now and mins is not None and 0 < mins <= lead and not recently:
            self.state["announced"] = now.isoformat()
            self.emit({"kind": "rain_soon", "minutes": str(max(1, mins)),
                       "when": "in about %d minute%s" % (max(1, mins), "" if mins == 1 else "s")})

    def lines(self, now):
        n = self.state.get("now")
        if not n:
            return []
        if n["raining"]:
            return ["- Raining at the house now (OpenWeather nowcast)"]
        if n["starts_in_min"] is not None:
            return ["- Rain expected to start in about %d minutes (OpenWeather nowcast)" % n["starts_in_min"]]
        return ["- No rain expected in the next hour (OpenWeather nowcast)"]


# --------------------------------------------------------------------------- EcoFlow portable power


class EcoFlow(Feed):
    """An EcoFlow power station (e.g. DELTA Pro + extra batteries) via the
    EcoFlow Developer API (ECOFLOW_ACCESS_KEY / ECOFLOW_SECRET_KEY): one signed
    GET of all values per poll. The device's own MQTT push is ~5 messages a
    second; a once-a-minute poll is plenty for briefings and alerts.

    Events: AC input lost / restored (e.g. the outlet's breaker tripped), any
    fault code, system charge crossing the low thresholds."""

    name = "ecoflow"
    BASE = "https://api.ecoflow.com"
    ERROR_KEYS = ("pd.errCode", "inv.errCode", "bmsMaster.errCode", "mppt.faultCode",
                  "bmsSlave1.errCode", "bmsSlave2.errCode")

    def _signed_headers(self, params: dict) -> dict:
        import hashlib
        import hmac
        import random
        import time as _time

        ak, sk = os.environ["ECOFLOW_ACCESS_KEY"], os.environ["ECOFLOW_SECRET_KEY"]
        nonce, ts = str(random.randint(100000, 999999)), str(int(_time.time() * 1000))
        query = "&".join("%s=%s" % (k, params[k]) for k in sorted(params))
        msg = (query + "&" if query else "") + "accessKey=%s&nonce=%s&timestamp=%s" % (ak, nonce, ts)
        return {"accessKey": ak, "nonce": nonce, "timestamp": ts,
                "sign": hmac.new(sk.encode(), msg.encode(), hashlib.sha256).hexdigest()}

    async def poll(self, session) -> None:
        sn = self.cfg["sn"]
        params = {"sn": sn}
        data = await self.get_json(session, self.BASE + "/iot-open/sign/device/quota/all", params=params,
                                   headers=self._signed_headers(params))
        if str(data.get("code")) != "0":
            raise RuntimeError("EcoFlow API code %s: %s" % (data.get("code"), data.get("message")))
        q = data.get("data") or {}
        name = self.cfg.get("name", "the EcoFlow")
        extras = [x for x in (q.get("kit.productInfoDetails") or []) if x.get("sn")]
        watts_in, watts_out = int(q.get("pd.wattsInSum") or 0), int(q.get("pd.wattsOutSum") or 0)
        ac_volts = (q.get("inv.acInVol") or 0) / 1000.0
        # pd.watts*Sum include pass-through; battery charge power = AC in - AC out + solar
        ac_in_w, ac_out_w = int(q.get("inv.inputWatts") or 0), int(q.get("inv.outputWatts") or 0)
        charge_w = max(0, ac_in_w - ac_out_w) + int(q.get("mppt.inWatts") or 0)
        charging = bool(q.get("inv.chargerType")) or charge_w > 50
        cur = {
            "soc": q.get("ems.lcdShowSoc", q.get("pd.soc")), "main_soc": q.get("bmsMaster.soc"),
            "extra_socs": [round(x.get("f32Soc", x.get("soc", 0))) for x in extras],
            "watts_in": watts_in, "watts_out": watts_out,
            "ac_in_w": q.get("inv.inputWatts"), "ac_out_w": q.get("inv.outputWatts"),
            "ac_volts": round(ac_volts, 1), "solar_w": q.get("mppt.inWatts"),
            "charging": charging, "charge_w": charge_w,
            "chg_min": q.get("ems.chgRemainTime"), "dsg_min": q.get("ems.dsgRemainTime"),
            "limit": q.get("ems.maxChargeSoc"), "ac_charge_w": q.get("inv.cfgSlowChgWatts"),
            "temp": q.get("bmsMaster.temp"),
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
        }
        prev = self.state.get("current") or {}
        errors, acked = self._faults(q, prev)
        cur["errors"], cur["acknowledged"] = errors, acked
        # AC input lost while plugged in (breaker trip, unplugged) / restored
        was_ac = (prev.get("ac_volts") or 0) > 80
        if prev and was_ac and ac_volts < 20:
            self.emit({"kind": "ecoflow_ac_lost", "device_name": name, "soc": str(cur["soc"])})
        elif prev and not was_ac and ac_volts > 80:
            self.emit({"kind": "ecoflow_ac_restored", "device_name": name, "soc": str(cur["soc"])})
        # fault codes: announced once per (field, code); re-armed once the field reads 0 again
        alerted = self.state.get("fault_alerted")
        if alerted is None:  # first run with this state: don't re-announce what was already reported
            alerted = dict(prev.get("errors") or {})
        new_faults = {k: v for k, v in errors.items() if alerted.get(k) != v}
        if new_faults:
            self.emit({"kind": "ecoflow_fault", "device_name": name,
                       "detail": ", ".join("%s %s" % kv for kv in sorted(new_faults.items()))})
        active = dict(errors, **acked)
        self.state["fault_alerted"] = {k: v for k, v in dict(alerted, **new_faults).items() if k in active}
        # system charge thresholds, once per crossing, re-armed 3 points above
        fired = self.state.setdefault("fired", [])
        soc = cur["soc"] or 0
        for th in sorted(self.cfg.get("thresholds", [30, 15]), reverse=True):
            if soc <= th and th not in fired:
                fired.append(th)
                self.emit({"kind": "ecoflow_low", "device_name": name, "soc": str(soc), "threshold": th})
                break
        self.state["fired"] = [th for th in fired if soc <= th + 3]
        self.state["current"] = cur

    FAULT_HOLD_SECONDS = 1800

    def _faults(self, q: dict, prev: dict):
        """Current fault codes as (unacknowledged, acknowledged) dicts of field -> code.

        The extra batteries' fields drop in and out of quota/all from one poll to the
        next, so a missing/null field keeps its last code for FAULT_HOLD_SECONDS; only
        an explicit 0 clears a fault. Codes listed under feeds.ecoflow.acknowledged_faults
        (field: code) are kept out of alerts, briefings and the HUD."""
        now = dt.datetime.now().timestamp()
        seen = self.state.setdefault("fault_seen", {})
        last = dict(prev.get("errors") or {}, **(prev.get("acknowledged") or {}))
        codes = {}
        for k in self.ERROR_KEYS:
            v = q.get(k)
            if v is None:
                if last.get(k) and now - seen.get(k, 0) <= self.FAULT_HOLD_SECONDS:
                    codes[k] = last[k]
                continue
            seen[k] = now
            if v:
                codes[k] = v
        for k in list(seen):
            if k not in codes:
                seen.pop(k, None)
        ack = {str(k): v for k, v in (self.cfg.get("acknowledged_faults") or {}).items()}
        acked = {k: v for k, v in codes.items() if str(ack.get(k)) == str(v)}
        return {k: v for k, v in codes.items() if k not in acked}, acked

    def lines(self, now):
        c = self.state.get("current")
        if not c:
            return []
        age = (now - dt.datetime.fromisoformat(c["ts"])).total_seconds()
        if age > max(self.interval * 5, 600):
            return ["- %s: UNKNOWN (no data for %d min)" % (self.cfg.get("name", "EcoFlow"), age // 60)]
        parts = ["%s%%" % c["soc"]]
        if c.get("extra_socs"):
            parts.append("main %s%%, extra batteries %s" % (c["main_soc"], ", ".join("%s%%" % s for s in c["extra_socs"])))
        if c["charging"]:
            flow = "charging, %d W into the batteries" % c.get("charge_w", 0)
            if c.get("chg_min") and c["chg_min"] < 6000:
                flow += ", about %.1f h to the %s%% limit" % (c["chg_min"] / 60.0, c["limit"])
        elif (c.get("ac_out_w") or 0) > 20 or c["watts_out"] > 20:
            flow = "on battery, %d W out" % max(c.get("ac_out_w") or 0, c["watts_out"])
            if c.get("dsg_min") and c["dsg_min"] < 6000:
                flow += ", about %.1f h of runtime" % (c["dsg_min"] / 60.0)
        else:
            flow = "idle"
        ac = ("plugged in (%.0f V), passing %s W through" % (c["ac_volts"], c["ac_out_w"])
              if c["ac_volts"] > 80 else "not on AC power")
        faults = "FAULT: " + ", ".join("%s %s" % kv for kv in c["errors"].items()) if c["errors"] else "no faults"
        return ["- %s: %s; %s; %s; %s C; %s" % (self.cfg.get("name", "EcoFlow"), ", ".join(parts), flow, ac,
                                              c.get("temp"), faults)]


FEEDS = {"weather_alerts": WeatherAlerts, "earthquakes": Earthquakes, "wildfires": Wildfires,
         "outdoor_air": OutdoorAir, "flight_restrictions": FlightRestrictions, "low_aircraft": LowAircraft}
FEEDS['solar_weather'] = SolarWeather
FEEDS['forecast'] = WeatherForecast
FEEDS['rain_nowcast'] = RainNowcast
FEEDS['ecoflow'] = EcoFlow


def build_feeds(cfg: dict) -> Dict[str, Feed]:
    fcfg = cfg.get("feeds") or {}
    if not fcfg or fcfg.get('enabled') is False:
        return {}
    home = fcfg.get("home")
    if not home:
        raise ValueError("config: set feeds.home: {lat: ..., lng: ...}")
    home_t = (float(home["lat"]), float(home["lng"]))
    out = {}
    for name, cls in FEEDS.items():
        c = fcfg.get(name) or {}
        if getattr(cls, 'opt_in', False) and name not in fcfg:
            continue  # outside.py feeds run only when configured
        if any(not os.environ.get(k) for k in getattr(cls, 'requires_env', ())):
            continue
        if name == 'solar_weather' and not c.get('enabled', False):
            continue
        if name == 'outdoor_air' and not os.environ.get('IQAIR_API_KEY'):
            continue
        if name == 'rain_nowcast' and not os.environ.get('OPENWEATHER_API_KEY'):
            continue
        if name == 'ecoflow' and not (c.get('sn') and os.environ.get('ECOFLOW_ACCESS_KEY')
                                      and os.environ.get('ECOFLOW_SECRET_KEY')):
            continue
        if name in ('flight_restrictions', 'low_aircraft') and not (os.environ.get('AIRSPACE_URL') and os.environ.get('AIRSPACE_API_KEY')):
            continue
        if c.get("enabled", True):
            out[name] = cls(c, home_t)
    return out
