"""Jarvis HUD: a wall display of the house's state.

build_status(j, now) turns everything the running daemon knows (module `j`,
the jarvis module) into one JSON snapshot. serve() publishes it on the local
network: GET / (the display), GET /status.json, and a WebSocket /ws that
pushes a new snapshot whenever something changes. A copy is also written to
~/Library/Caches/jarvis/hud-status.json once a minute (used to feed the
remote view).

Access: if HUD_TOKEN is set in .env, every request needs ?token=<HUD_TOKEN>
(the page remembers it in a cookie).
"""

from __future__ import annotations

import protection
import asyncio
import datetime as dt
import hashlib
import json
import logging
import os
from contextlib import contextmanager
from pathlib import Path
import time
from typing import Dict, List, Optional

import radarmap
import scenes
from tap import TAP

log = logging.getLogger("jarvis")

HERE = Path(__file__).resolve().parent
PAGE = HERE / "hud" / "index.html"
ROBOT_PAGE, ROBOT_MODEL = HERE / "hud" / "robot.html", HERE / "hud" / "robot-arm.json"      # the 3D arm (robot.py)
STATUS_FILE = Path(os.path.expanduser("~/Library/Caches/jarvis/hud-status.json"))


def _safe(fn, default=None):
    try:
        return fn()
    except Exception as e:  # one broken section must never blank the display
        log.debug("hud section failed: %s", e)
        return default


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def readings(j, now: dt.datetime) -> Dict[str, list]:
    """label -> [(name, raw value, formatted)] for every configured MQTT topic spec."""
    m = j.MQTT
    out: Dict[str, list] = {}
    if not m:
        return out
    with m.lock:
        values = dict(m.values)
    default_age = int(m.cfg.get("max_age_minutes", 720))
    for spec in m.cfg.get("topics", []):
        max_age = dt.timedelta(minutes=int(spec.get("max_age_minutes", default_age)))
        if spec.get("stateful"):
            # retained on/off state, sent only on change: valid while its publisher is alive
            topics = sorted(t for t in values
                            if j.topic_matches(spec["topic"], t) and m.publisher_alive(t, values))
        else:
            topics = sorted(t for t, (_, seen) in values.items()
                            if now - seen <= max_age and j.topic_matches(spec["topic"], t))
        if spec.get("include"):
            topics = [t for t in topics if any(s in t for s in spec["include"])]
        if spec.get("exclude"):
            topics = [t for t in topics if not any(s in t for s in spec["exclude"])]
        label = spec.get("label", spec["topic"])
        if "count_value" in spec:
            topics = [t for t in topics if not m.not_this_console(t, values)]
            n = sum(1 for t in topics if values[t][0] == str(spec["count_value"]))
            out.setdefault(label, []).append((label, n, "%d of %d" % (n, len(topics))))
            continue
        for t in topics:
            raw = j.extract_field(values[t][0], spec.get("field"))
            if raw is None:
                continue
            fmt = j.format_value(raw, spec)
            raw = j.numeric(raw)  # numbers sent as text, e.g. "19.74"
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                # same unit conversion as the briefing text (e.g. W -> kW, C -> F)
                raw = raw * float(spec.get("scale", 1)) + float(spec.get("offset", 0))
            if spec.get("only_values") and fmt not in spec["only_values"]:
                continue
            parts = int(spec.get("topic_label_parts") or 0)
            name = " / ".join(t.split("/")[-parts:]) if parts else label
            out.setdefault(label, []).append((name, raw, fmt))
    return out


def first(r: Dict[str, list], label: str):
    v = r.get(label)
    return v[0][1] if v else None


def lights(j, now: dt.datetime) -> dict:
    feed = (getattr(j, "FEEDS", {}) or {}).get("lutron")
    return feed.status(now) if feed is not None else {}


def build_status(j, cfg: dict, now: Optional[dt.datetime] = None) -> dict:
    now = now or dt.datetime.now()
    r = _safe(lambda: readings(j, now), {})
    s: dict = {"v": 1, "assistant": cfg.get("assistant_name", "Hearth"), "generated": now.isoformat(timespec="seconds"),
               "location": cfg.get("location", "")}

    # --- voice -------------------------------------------------------------
    def voice():
        lock = getattr(j, "PLAY_LOCK", None)
        out = {"speaking": bool(lock and lock.locked()),
               "quiet": bool(getattr(j, "QUIET", None) and j.QUIET.active(now))}
        nxt = [(w, b) for w, b in j.upcoming(cfg, now) if not b.get("on_demand")]
        if nxt:
            w, nb = nxt[0]
            out["next"] = {"at": w.strftime("%-I:%M %p"), "name": nb["name"],
                           # this slot plays only if it has news (or issues, for the night check)
                           "optional": bool(nb.get("only_if_issues") or nb.get("only_if_valuable")
                                            and w.time() not in nb.get("speak_always", []))}
        archive = cfg.get("archive_dir")
        if archive:
            files = sorted(Path(os.path.expanduser(archive)).glob("*.txt"))
            if files:
                import re
                f = files[-1]  # names: YYYYMMDD-HHMM[SS]-<broadcast>.txt
                m = re.match(r"(\d{8})-(\d{4})(\d{2})?-(.+)$", f.stem)
                if m:
                    at = dt.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
                    out["last_briefing"] = {"at": at.strftime("%-I:%M %p"), "name": m.group(4),
                                            "text": f.read_text().strip()[:900]}
        alerts = j.read_alerts(now - dt.timedelta(hours=24))
        out["alerts"] = [{"at": dt.datetime.fromisoformat(a["at"]).strftime("%-I:%M %p"),
                          "kind": a.get("kind") or a.get("rule"), "text": a["text"][:220]}
                         for a in alerts[-10:]][::-1]
        return out
    s["voice"] = _safe(voice, {})

    # --- energy ------------------------------------------------------------
    def energy():
        e = getattr(j.MQTT, "energy", None) if j.MQTT else None
        out = {"soc": _num(first(r, "Powerpack charge")),
               "solar_kw": _num(first(r, "Solar production")),
               "house_kw": _num(first(r, "House load")),
               "battery_kw": _num(first(r, "Battery power (negative = charging)")),
               "charging": first(r, "Powerpack charging") in (True, "True", "true")}
        if e is not None:
            rem, full = getattr(e, "remaining_wh", None), getattr(e, "full_wh", None)
            if rem:
                out["remaining_kwh"] = round(rem / 1000.0)
            if out["soc"] is None and rem and full:
                out["soc"] = round(100.0 * rem / full)
            if out["solar_kw"] is None and getattr(e, "solar_w", None) is not None:
                out["solar_kw"] = round(e.solar_w / 1000.0, 1)
            loads = getattr(e, "loads", [])
            if loads and rem and full:
                avg = sum(w for _, w in loads) / len(loads) / 1000.0
                if avg > 0.05:
                    reserve = float(e.cfg.get("runway_reserve_percent", 20)) / 100.0
                    out["runway_h"] = round(max(0.0, rem / 1000.0 - reserve * full / 1000.0) / avg)
                    out["avg_load_kw"] = round(avg, 1)
            st = e.state
            if st.get("last") and st.get("date") == now.date().isoformat():
                t = e.totals(st["start"], st["last"])
                out["today"] = {"solar": round(t["solar"]), "house": round(t["house"])}
            if st.get("yesterday"):
                out["yesterday"] = {"solar": round(st["yesterday"]["solar"]),
                                    "house": round(st["yesterday"]["house"])}
        return out
    s["energy"] = _safe(energy, {})

    # --- weather, air, hazards --------------------------------------------
    def weather():
        out = {"temp": first(r, "Home weather station temperature"), "feels": first(r, "Feels like"),
               "humidity": first(r, "Humidity"), "wind": first(r, "Wind"), "gust": first(r, "Wind gusts"),
               "rain": first(r, "Rain today"), "uv": first(r, "UV index")}
        out = {k: (round(_num(v)) if k in ("temp", "feels", "humidity", "wind", "gust") and _num(v) is not None
                   else v) for k, v in out.items()}
        wine_t = _num(first(r, "Wine room temperature"))
        if wine_t is not None:
            spec = next((x for x in (j.MQTT.cfg.get("topics", []) if j.MQTT else [])
                         if x.get("label") == "Wine room temperature"), {})
            out["wine"] = {"temp": round(wine_t), "humidity": _num(first(r, "Wine room humidity")),
                           "low": spec.get("alert_below"), "high": spec.get("alert_above")}
        feeds = getattr(j, "FEEDS", {}) or {}
        air = feeds.get("outdoor_air")
        if air and air.state.get("current"):
            c = air.state["current"]
            out["aqi"] = {"value": c["aqi"], "band": c["band"], "main": c.get("main")}
        fc = feeds.get("forecast")
        if fc:
            out["forecast"] = [{"name": x["name"], "temp": x["temp"], "day": x["day"], "short": x["short"],
                                "rain": x.get("rain")} for x in fc.state.get("periods", [])[:4]]
        rn = feeds.get("rain_nowcast")
        n = (rn.state.get("now") if rn else None) or {}
        at = dt.datetime.fromisoformat(n["at"]) if n else None
        if at is not None and at.tzinfo is None:
            at = at.astimezone()  # naive = local time
        if at is not None and dt.datetime.now(dt.timezone.utc) - at < dt.timedelta(minutes=30):
            if n.get("raining"):
                out["rain_now"] = True
            elif n.get("starts_in_min") is not None:
                out["rain_in_min"] = n["starts_in_min"]
        wa = feeds.get("weather_alerts")
        out["alerts"] = [{"event": a["event"], "severity": a["severity"]}
                         for a in (wa.state.get("active", {}).values() if wa else [])]
        return out
    s["weather"] = _safe(weather, {})

    def hazards():
        feeds = getattr(j, "FEEDS", {}) or {}
        out = {"quakes": [], "fires": []}
        q = feeds.get("earthquakes")
        if q:
            for e in q.recent(now - dt.timedelta(hours=24))[-5:][::-1]:
                out["quakes"].append({"mag": e["mag"], "place": e["place"], "miles": e["miles"], "dir": e["dir"]})
        w = feeds.get("wildfires")
        if w:
            for f in sorted(w.state.get("fires", {}).values(), key=lambda f: f["miles"])[:5]:
                out["fires"].append({"name": f["name"], "miles": f["miles"], "dir": f["dir"],
                                     "acres": f.get("acres"), "contained": f.get("contained")})
        # outside.py feeds: satellite heat, geomagnetic storm, airport programs, visible launches
        after = getattr(getattr(j, "DESK", None), "quake", None)
        out["notices"] = after.hud_items(now.timestamp()) if after else []
        for name in ("tsunami", "breaking_news", "gdacs", "world_quakes", "cloud_status",
                     "satellite_fires", "space_weather", "airports", "launches", "mail_watch"):   # mail: firing OCI alarms
            f = feeds.get(name)
            if f is not None and hasattr(f, "hud_items"):
                out["notices"].extend(f.hud_items(now))
        return out
    s["hazards"] = _safe(hazards, {})

    # --- network -------------------------------------------------------------
    def network():
        out = {}
        inet = getattr(j.MQTT, "internet", None) if j.MQTT else None
        if inet and inet.last_seen:
            stale = now.timestamp() - inet.last_seen > float(inet.cfg.get("stale_seconds", 180))
            loss, rtt = inet.stats()
            out["internet"] = "stale" if stale else inet.state
            out["loss"] = round(loss, 1)
            out["rtt_ms"] = round(rtt) if rtt is not None else None
            today = now.date().isoformat()
            out["outages_today"] = sum(1 for h in inet.history if h[2] == "outage" and h[0][:10] == today)
        u = getattr(j.MQTT, "unifi", None) if j.MQTT else None
        if u:
            with j.MQTT.lock:
                out["wan"] = [{"label": label, "state": state}
                              for _, (label, state) in sorted(u.wan_states().items(), key=lambda kv: kv[1][0])]
        if j.MQTT:
            with j.MQTT.lock:
                reach = [(t, v[0]) for t, v in j.MQTT.values.items() if t.startswith("homekit/") and t.endswith("/Reachable")]
            down = []
            for t, payload in reach:
                try:
                    if json.loads(payload).get("value") is False:
                        down.append(t.split("/")[3])
                except ValueError:
                    pass
            out["homekit_down"] = {"count": len(down), "total": len(reach), "names": sorted(down)[:4]}
        jr = getattr(j, "JOURNAL", None)
        if jr is not None:
            # data sources only: speakers go "stale" whenever nothing has played on them lately
            out["feeds_down"] = [h["name"] for h in jr.health_rows()
                                 if h.get("status") in ("error", "stale") and not h["name"].startswith("speaker:")]
        flags = [(n, f) for n, _, f in r.get("HomeKit sensor", []) if "starlink" in n.lower()]
        out["starlink"] = [{"name": n.split(" / ")[-2] if " / " in n else n, "on": f == "open"} for n, f in flags]
        return out
    s["network"] = _safe(network, {})

    # --- security --------------------------------------------------------------
    def security():
        out = {"detections": [], "locks": [], "open": [], "low_batteries": [], "alarms": [], "safety": []}
        u = getattr(j.MQTT, "unifi", None) if j.MQTT else None
        if u:
            with j.MQTT.lock:
                cutoff = now - dt.timedelta(hours=12)
                dets = sorted(((dt.datetime.fromisoformat(w), types, cam) for w, types, cam in u.detections.values()
                               if dt.datetime.fromisoformat(w) >= cutoff), reverse=True)[:10]
                out["detections"] = [{"at": t.strftime("%-I:%M %p"), "camera": u.names.get(cam) or "camera " + cam[-4:],
                                      "types": types} for t, types, cam in dets]
                # Same rule as the briefings: the sensor keeps reporting the time of its
                # LAST occurrence, so only show ones that happened recently.
                show = dt.timedelta(minutes=float(u.cfg.get("alarm_show_minutes", 60)))
                names = getattr(j, "ALARM_NAMES", {})
                for k, v in u.alarms.items():
                    t = dt.datetime.fromisoformat(v)
                    if now - t > show:
                        continue
                    dev, kind = k.split(" ", 1)
                    tamper = kind == "tamperingDetectedAt"
                    out["alarms"].append({"what": "Sensor tampering" if tamper else names.get(kind, kind),
                                          "device": u.names.get(dev, "sensor"), "at": t.strftime("%-I:%M %p"),
                                          "level": "warn" if tamper else "crit"})
                out["low_batteries"] += [u.names.get(dev, "UniFi sensor") for dev in u.low_batt]
                out["storage"] = [prob for probs in u.storage.values() for prob in probs][:3]
                values = dict(j.MQTT.values)
                for mac, name in sorted(u.camera_macs.items(), key=lambda kv: kv[1]):
                    t = "/unifi/protect/%s/availability" % mac
                    if (t in values and values[t][0] == "offline" and j.MQTT.publisher_alive(t, values)
                            and not j.MQTT.not_this_console(t, values)):
                        out.setdefault("cameras_offline", []).append(name)
                raid = [{"progress": round(rs["progress"] * 100), "eta_h": round((rs.get("eta_ms") or 0) / 3.6e6)}
                        for rs in u.raid_sync.values()
                        if now - dt.datetime.fromisoformat(rs["seen"]) < dt.timedelta(minutes=30)]
                if raid:
                    out["raid"] = raid[0]
        off = r.get("UniFi Protect devices offline")
        n, total = (off[0][1], int(off[0][2].rsplit(" ", 1)[-1])) if off else (0, 0)
        nvr = (getattr(j, "FEEDS", {}) or {}).get("protect_nvr")
        if nvr is not None and nvr.fresh(now):   # devices on the separate NVR, from its own API
            down = nvr.offline()
            n, total = n + len(down), total + len(nvr.state.get("devices") or {})
            out["low_batteries"] += sorted(e["name"] for e in (nvr.state.get("devices") or {}).values()
                                           if e.get("battery_low"))
            cams = [e["name"] for e in down if e["kind"] == "camera"]
            if cams:
                out["cameras_offline"] = out.get("cameras_offline", []) + cams
        if off or total:
            out["devices_offline"] = "%d of %d" % (n, total)
        for name, _, f in r.get("HomeKit lock", []):
            out["locks"].append({"name": name.split(" / ")[0], "state": f})
        for name, _, f in r.get("HomeKit sensor", []):
            if f == "open" and "starlink" not in name.lower():
                out["open"].append(name.split(" / ")[-2] if name.count(" / ") >= 1 else name)
        for name, _, f in r.get("HomeKit low battery", []):
            out["low_batteries"].append(name.split(" / ")[0])
        for name, _, f in r.get("HomeKit SAFETY", []):
            out["safety"].append(name)
        return out
    s["security"] = _safe(security, {})
    s["lights"] = _safe(lambda: lights(j, now), {})

    # --- indoor air ---------------------------------------------------------------
    def indoor():
        items = []
        for name, raw, f in r.get("Indoor air", []):
            parts = name.split(" / ")
            items.append({"room": parts[0], "what": parts[-1].replace(" Density", "").replace("Carbon dioxide Level", "CO2"),
                          "value": f})
        return items[:12]
    s["indoor_air"] = _safe(indoor, [])

    # --- airspace ----------------------------------------------------------------------
    def airspace():
        radius = radarmap.radar_miles(cfg)
        out = {"drones": [], "aircraft": [], "tfrs": [], "radius": int(radius) if radius == int(radius) else radius}
        a = getattr(j, "AIRSPACE", None)
        known = [str(x).upper() for x in (cfg.get("airspace") or {}).get("ignore_serials") or []]     # not shown as other traffic
        if a:
            out["sensor"] = a.sensor_state
            # A sighting is on show as long as the other alerts (camera pictures: 30
            # minutes). Older ones stay in the alert log, briefings and the weekly recap.
            keep = float((cfg.get("airspace") or {}).get("display_minutes", 30))
            cutoff = now - dt.timedelta(minutes=keep)
            for x in a.sightings[::-1]:
                t = dt.datetime.fromisoformat(x["at"]).astimezone().replace(tzinfo=None)
                if t >= cutoff:
                    known.append(str(x.get("serial") or "").upper())
                    out["drones"].append({"at": t.strftime("%-I:%M %p"), "model": x["model"],
                                          "distance": x["distance"], "near": x["near"],
                                          "miles": x.get("miles"), "dir": x.get("dir"), "deg": x.get("deg"),
                                          # radar dot only while the sighting is recent
                                          "recent": now - t <= dt.timedelta(minutes=15)})
            out["drones"] = out["drones"][:6]
        feeds = getattr(j, "FEEDS", {}) or {}
        la = feeds.get("low_aircraft")
        if la:
            # Only aircraft in the zone right now, at their current position: a track
            # is refreshed each poll while the aircraft is low and close, so it drops
            # off ~3 polls after it leaves or stops transmitting. (Past alerts stay in
            # the alert log.)
            live_for = dt.timedelta(seconds=max(90, 3 * float(getattr(la, "interval", 30))))
            live = []
            for tr in la.state.get("tracks", {}).values():
                if now - dt.datetime.fromisoformat(tr["last"]) <= live_for:
                    live.append({"at": dt.datetime.fromisoformat(tr["first"]).strftime("%-I:%M %p"),
                                 "what": "helicopter" if tr.get("heli") else tr.get("label", "aircraft"),
                                 "agl": tr.get("agl"), "miles": tr.get("miles"), "dir": tr.get("dir"), "deg": tr.get("deg")})
            out["aircraft"] = sorted(live, key=lambda x: x["miles"] if x["miles"] is not None else 99)[:5]
            # display-only tier (green radar dots, never announced): current snapshot only
            at = la.state.get("nearby_at")
            if at and now - dt.datetime.fromisoformat(at) <= live_for:
                out["nearby"] = list(la.state.get("nearby", []))
        sc = getattr(j, "SCANNER", None)
        if sc:
            out["nearby"] = out.get("nearby", []) + sc.beyond()
        known = [k for k in known if k]
        out["nearby"] = [{"miles": round(n["miles"], 1), "dir": n["dir"], "deg": n.get("deg"), "agl": n.get("agl"), "drone": bool(n.get("drone"))}
                         for n in out.get("nearby", [])
                         if n["miles"] <= radius and not any(k in str(n.get("id") or "").upper() for k in known)]
        fr = feeds.get("flight_restrictions")
        if fr:
            out["tfrs"] = [{"type": f["type"].upper(), "inside": f["inside"], "miles": f["miles"], "uas": f["uas"]}
                           for f in fr.state.get("active", {}).values()][:4]
        return out
    s["airspace"] = _safe(airspace, {})

    # --- traffic -------------------------------------------------------------------------
    def traffic():
        t = getattr(j, "TRAFFIC", None)
        if not t or t.updated is None:
            return {}
        def item(i):
            return {"text": i["text"][:160], "miles": round(i["miles"]) if i.get("miles") is not None else None,
                    "severity": i.get("severity")}
        acc = sorted((i for i in t.incidents if i["accident"]), key=lambda i: i.get("miles") or 999)
        clo = sorted(t.closures, key=lambda i: i.get("miles") or 999)
        return {"updated": t.updated, "accidents": [item(i) for i in acc[:5]],
                "closures": [item(i) for i in clo[:5]], "credit": "Data provided by 511.org"}
    s["traffic"] = _safe(traffic, {})

    # --- stock price (any configured "... share price" topic) ------------------------
    def stock():
        # Last price even outside market hours (the briefing spec only accepts fresh ones)
        spec = next((x for x in (j.MQTT.cfg.get("topics", []) if j.MQTT else [])
                     if "share price" in str(x.get("label", "")).lower()), None)
        if not spec:
            return {}
        with j.MQTT.lock:
            hit = next(((t, v) for t, v in j.MQTT.values.items() if j.topic_matches(spec["topic"], t)), None)
        if not hit:
            return {}
        price = _num(j.extract_field(hit[1][0], spec.get("field")))
        label = spec["label"]
        sym = label[label.index("(") + 1:label.index(")")] if "(" in label and ")" in label else label
        old = now - hit[1][1] > dt.timedelta(minutes=int(spec.get("max_age_minutes", 60)))
        return {"symbol": sym, "price": price, "closed": old} if price is not None else {}
    s["stock"] = _safe(stock, {})

    # --- portable power station (EcoFlow feed) ---------------------------------------
    def portable():
        f = (getattr(j, "FEEDS", {}) or {}).get("ecoflow")
        c = (f.state.get("current") if f else None) or {}
        if not c:
            return {}
        age = (now - dt.datetime.fromisoformat(c["ts"])).total_seconds()
        return {"name": f.cfg.get("name", "EcoFlow"), "soc": c.get("soc"), "main": c.get("main_soc"),
                "extras": c.get("extra_socs") or [], "charging": bool(c.get("charging")),
                "charge_w": c.get("charge_w"), "out_w": c.get("ac_out_w"), "ac_volts": c.get("ac_volts"),
                "limit": c.get("limit"), "temp": c.get("temp"), "faults": c.get("errors") or {},
                "stale": age > max(f.interval * 5, 600)}
    s["portable"] = _safe(portable, {})

    # --- RF scanner box (scanner.py): emitter count, Remote ID, last drone-like detection ---
    def rf():
        sc = getattr(j, "SCANNER", None)
        return sc.hud_state() if sc else {}
    s["rf"] = _safe(rf, {})

    # --- vehicle -----------------------------------------------------------------------
    def vehicles():
        # one entry per car configured as "<Name> battery" on a teslaapi/vehicle_data_* topic
        cars = []
        for spec in (j.MQTT.cfg.get("topics", []) if j.MQTT else []):
            if (str(spec.get("topic", "")).startswith("teslaapi/vehicle_data_")
                    and str(spec.get("field", "")).endswith("battery_level")):
                name = str(spec.get("label", "Vehicle battery")).rsplit(" battery", 1)[0]
                car = {"name": name, "battery": _num(first(r, name + " battery")),
                       "range": _num(first(r, name + " range")), "charging": first(r, name + " charging state"),
                       "locked": first(r, name + " locked"), "status": first(r, name + " status")}
                veh = getattr(j, "VEHICLES", None)
                if veh:
                    car.update(veh.flags(spec["topic"]))   # update (version), tires_low
                cars.append({k: v for k, v in car.items() if v is not None})
        return cars
    s["vehicles"] = _safe(vehicles, [])
    s["vehicle"] = s["vehicles"][0] if s["vehicles"] else {}  # older page versions
    # --- camera pictures of person alerts (camshots.py), newest first ------------------
    shots = getattr(j, "SHOTS", None)
    s["shots"] = _safe(lambda: shots.listing(now.timestamp()), []) if shots else []
    # --- servers: the daily patch check (infra.py), worst first ------------------------
    servers = getattr(j, "INFRA", None)
    if servers is not None and servers.enabled:
        s["infra"] = _safe(lambda: servers.status(now), {})
    s["generated_at"] = now.timestamp()
    s["coverage"] = protection.coverage(j, cfg, now.timestamp())
    store = getattr(j, 'JOURNAL', None)
    s["incidents"] = protection.incidents(store) if store else []
    return s


def encrypt_status(status: dict, key_b64: str) -> str:
    """AES-256-GCM; the page decrypts with the key from its #fragment."""
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    def b64d(x: str) -> bytes:
        return base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))

    def b64e(x: bytes) -> str:
        return base64.urlsafe_b64encode(x).decode().rstrip("=")

    nonce = os.urandom(12)
    ct = AESGCM(b64d(key_b64)).encrypt(nonce, json.dumps(status, default=str).encode(), None)
    return json.dumps({"v": 1, "iv": b64e(nonce), "ct": b64e(ct)})


def ssh_put(rcfg: dict, name: str, data: bytes) -> None:
    """Write `data` to <path>/<name> on the remote host atomically (tmp + mv)."""
    import shlex
    import subprocess
    import uuid

    path = rcfg["path"].rstrip("/") + "/" + name
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "LogLevel=ERROR"]
    if rcfg.get("identity"):
        cmd += ["-i", os.path.expanduser(rcfg["identity"])]
    if rcfg.get("user"):
        cmd += ["-l", rcfg["user"]]
    # A name of its own per upload: the status, a new picture and the audio upload from different
    # threads, and two uploads of one file would move each other's .tmp away.
    q, tmp = shlex.quote(path), shlex.quote("%s.%s.tmp" % (path, uuid.uuid4().hex[:8]))
    cmd += [rcfg["host"], "cat > %s && chmod 644 %s && mv %s %s || { rm -f %s; exit 1; }" % (tmp, tmp, tmp, q, tmp)]
    r = subprocess.run(cmd, input=data, capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("ssh put %s failed: %s" % (name, r.stderr.decode(errors="replace").strip()[:200]))


def remote_snapshot(j, cfg, status):
    import phone_portal
    if not (cfg.get("mobile") or {}).get("enabled"):
        return status
    return dict(status, phones=phone_portal.summary(getattr(j,"JOURNAL",None)),
                portal_refresh_seconds=float((cfg.get("hud") or {}).get("file_seconds",60)))


def page() -> str:
    """The display. The drawing of the robot arm is only in it when there is one."""
    html = scenes.page(PAGE)
    if LIVE.get("robot"):
        html = html.replace("<!--ROBOT-->", ROBOT_PAGE.read_text().replace("ROBOT_MODEL", ROBOT_MODEL.read_text().strip()))
    return html


def page_changed_at() -> float:
    return max([scenes.changed_at(PAGE)] + [p.stat().st_mtime for p in (ROBOT_PAGE, ROBOT_MODEL) if LIVE.get("robot") and p.exists()])


def push_remote(rcfg: dict, status: dict, page_hash: Dict[str, str]) -> None:
    """Upload the encrypted snapshot, and the page itself when it changed."""
    key = os.environ.get("HUD_REMOTE_KEY", "")
    if not key:
        raise RuntimeError("HUD_REMOTE_KEY not set in .env")
    html = page().encode()
    digest = hashlib.sha1(html).hexdigest()
    if page_hash.get("page") != digest:
        ssh_put(rcfg, "index.html", html)
        ssh_put(rcfg, "version.txt", digest.encode())   # open pages reload when this changes
        page_hash["page"] = digest
    if MUSIC.get("id") and MUSIC.get("publish"):
        if page_hash.get("music") != MUSIC["id"]:        # once per track version
            ssh_put(rcfg, "music.enc", encrypt_bytes(Path(MUSIC["path"]).read_bytes(), key).encode())
            page_hash["music"] = MUSIC["id"]
    elif "music" in status:
        status = {k: v for k, v in status.items() if k != "music"}
    radar = LIVE.get("map")
    if radar and radar.ready() and page_hash.get("map") != radar.path.name:   # once per picture
        ssh_put(rcfg, "map.enc", encrypt_bytes(radar.path.read_bytes(), key).encode())
        page_hash["map"] = radar.path.name
    ssh_put(rcfg, "status.enc", encrypt_status(status, key).encode())


def shot_uploader(cfg: dict):
    """put(name, data) for camera pictures on the web host, or None without one.
    Pictures are encrypted like the status; empty data empties the file."""
    rcfg = (cfg.get("hud") or {}).get("remote") or {}
    key = os.environ.get("HUD_REMOTE_KEY", "")
    if not rcfg.get("enabled") or not key:
        return None

    def put(name: str, data: bytes) -> None:
        ssh_put(rcfg, name, encrypt_bytes(data, key).encode() if data else b"")
    return put


async def refresh_remote(j, cfg: dict) -> None:
    """Push the status to the web host now instead of at the next minute (a new picture)."""
    rcfg = (cfg.get("hud") or {}).get("remote") or {}
    if rcfg.get("enabled") and os.environ.get("HUD_REMOTE_KEY"):
        status = _augment(build_status(j, cfg))
        await asyncio.to_thread(push_remote, rcfg, remote_snapshot(j, cfg, status), LIVE["page_hash"])


def write_status_file(status: dict) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, indent=1))
    tmp.replace(STATUS_FILE)


# --------------------------------------------------------------------------- live state

HISTORY_FILE = STATUS_FILE.with_name("hud-history.json")
AUDIO_DIR = STATUS_FILE.with_name("hud-audio")
LIVE: dict = {"clients": set(), "audio": None, "cfg": None, "page_hash": {}, "focus": None, "wake": None, "tasks": set()}


def _load_history() -> list:
    try:
        return json.loads(HISTORY_FILE.read_text())
    except (OSError, ValueError):
        return []


HISTORY: list = _load_history()   # [[iso, soc, solar_kw, house_kw], ...] every 5 min, 24 h


def sample_history(status: dict, now: dt.datetime) -> None:
    e = status.get("energy") or {}
    if e.get("soc") is None:
        return
    if HISTORY and (now - dt.datetime.fromisoformat(HISTORY[-1][0])).total_seconds() < 290:
        return
    HISTORY.append([now.isoformat(timespec="minutes"), round(e["soc"], 1),
                    round(e.get("solar_kw") or 0, 2), round(e.get("house_kw") or 0, 2)])
    cutoff = (now - dt.timedelta(hours=24)).isoformat()
    HISTORY[:] = [h for h in HISTORY if h[0] >= cutoff]
    try:
        HISTORY_FILE.write_text(json.dumps(HISTORY))
    except OSError:
        pass


# Background music (hud.music): one looping track, converted to AAC (Safari plays AAC in
# MP4 reliably, Opus-in-MP4 not), served by the local HUD and, encrypted like the
# voice audio, to the remote page.
MUSIC: Dict[str, object] = {"path": None, "id": None, "volume": 0.15, "duck": 0.25, "publish": True}


def prepare_music(cfg: dict) -> None:
    """(Re)convert hud.music.file when it changed; clears MUSIC when unset or missing."""
    import shutil
    import subprocess

    mcfg = (cfg.get("hud") or {}).get("music") or {}
    src = Path(os.path.expanduser(str(mcfg.get("file") or ""))) if mcfg.get("file") else None
    if not src or not src.is_file() or mcfg.get("enabled") is False:
        MUSIC.update(path=None, id=None)
        return
    st = src.stat()
    xfade = max(0.0, float(mcfg.get("crossfade_seconds", 2.0)))
    mid = hashlib.sha1(("%s:%d:%d:%g" % (src, st.st_size, int(st.st_mtime), xfade)).encode()).hexdigest()[:12]
    MUSIC.update(volume=max(0.0, min(1.0, float(mcfg.get("volume", 0.15)))),
                 duck=max(0.0, min(1.0, float(mcfg.get("duck", 0.25)))),
                 publish=bool(mcfg.get("publish", True)))
    out, marker = AUDIO_DIR / "music.m4a", AUDIO_DIR / "music.id"
    if MUSIC.get("id") == mid and out.exists():
        return
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    if not (out.exists() and marker.exists() and marker.read_text().strip() == mid):
        ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
        ffprobe = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"
        tmp = AUDIO_DIR / "music.tmp.m4a"
        try:
            length = float(subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                                           "-of", "csv=p=0", str(src)], capture_output=True, text=True,
                                          check=True, timeout=60).stdout.strip())
        except (ValueError, subprocess.SubprocessError):
            length = 0.0
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(src), "-vn"]
        if xfade and length > 4 * xfade:
            # Seamless loop: the last `xfade` seconds fade out over the first `xfade` fading in
            # (equal power), then the middle follows; played on repeat, the end runs into the start.
            c, end = "%.3f" % xfade, "%.3f" % (length - xfade)
            cmd += ["-filter_complex",
                    "[0:a]asplit=3[a][b][m];"
                    "[a]atrim=0:%s,asetpts=PTS-STARTPTS,afade=t=in:d=%s:curve=qsin[h];" % (c, c) +
                    "[b]atrim=start=%s,asetpts=PTS-STARTPTS,afade=t=out:d=%s:curve=qsin[t];" % (end, c) +
                    "[m]atrim=%s:%s,asetpts=PTS-STARTPTS[mid];" % (c, end) +
                    "[t][h]amix=inputs=2:normalize=0:duration=shortest[x];[x][mid]concat=n=2:v=0:a=1[out]",
                    "-map", "[out]"]
        subprocess.run(cmd + ["-c:a", "aac", "-b:a", "160k", str(tmp)], check=True, timeout=300)
        tmp.replace(out)
        marker.write_text(mid)
        log.info("HUD music: %s converted (%d KB)", src.name, out.stat().st_size // 1024)
    MUSIC.update(path=out, id=mid)


def _augment(status: dict) -> dict:
    if MUSIC.get("id"):
        status["music"] = {"id": MUSIC["id"], "volume": MUSIC["volume"], "duck": MUSIC["duck"]}
    status.setdefault("energy", {})["history"] = HISTORY
    if LIVE["audio"]:
        status.setdefault("voice", {})["audio"] = {k: LIVE["audio"][k] for k in ("id", "name", "at")}
    radar = LIVE.get("map")          # satellite picture under the airspace radar (radarmap.py)
    if radar and radar.ready():
        status["radar_map"] = radar.info()
    if LIVE.get("robot"):            # the robot arm (robot.py)
        status["robot"] = LIVE["robot"].status()
    scene = current_focus()          # what has taken over the screens (scenes.py)
    if scene:
        status["focus"] = scene
    return status


# --------------------------------------------------------------------------- takeover

def clock() -> float:
    return time.time()


def current_focus() -> Optional[dict]:
    scene = LIVE.get("focus")
    return scene if scene and scene["until"] > clock() else None


def _show_now(j, cfg: dict) -> None:
    """Hand the displays the scene at once instead of at the next refresh."""
    async def show():
        await _broadcast(_augment(build_status(j, cfg)))

    async def remote():
        await refresh_remote(j, cfg)

    for job in (show, remote):
        task = asyncio.get_running_loop().create_task(job())
        LIVE.setdefault("tasks", set()).add(task)

        def done(t):
            LIVE["tasks"].discard(t)
            if not t.cancelled() and t.exception():
                logging.getLogger("jarvis.hud").warning("could not show the scene: %s", t.exception())
        task.add_done_callback(done)
    if LIVE.get("wake"):
        LIVE["wake"].set()               # serve() leaves it for the other displays


def take_over(j, cfg: dict, ev: dict, text: str, seconds: float = scenes.LONGEST_S) -> Optional[dict]:
    """Put a scene on the screens. Returns it, or None when this event doesn't get one."""
    hcfg = cfg.get("hud") or {}
    fcfg = hcfg.get("focus") or {}
    if not (hcfg.get("enabled") and fcfg.get("enabled")):
        return None
    kinds = fcfg.get("kinds")
    desk = getattr(j, "DESK", None)
    if desk and desk.gate.on:                    # a lockdown: a person on a camera takes over as well
        kinds = list(scenes.KINDS if kinds is None else kinds) + ["detection", "lockdown", "lockdown_breach"]
    scene = scenes.scene_for(ev, text, kinds)
    if scene:
        now = clock()
        scene.update(id="%x" % int(now * 1000), since=now, until=now + seconds)
        last = current_focus()
        if ev.get("scene_id"):                   # a scene that goes on: the same one with new words, not another entrance
            scene["id"] = ev["scene_id"]
            if last and last["id"] == scene["id"]:
                scene["since"] = last["since"]
        LIVE["focus"] = scene
        _show_now(j, cfg)
    return scene


@contextmanager
def focus(j, cfg: dict, ev: dict, text: str):
    """The screens show what an alert is about, for as long as it is spoken and a moment longer.
    Whatever goes wrong here, the alert is spoken."""
    warn = logging.getLogger("jarvis.hud").warning
    scene = None
    try:
        scene = take_over(j, cfg, ev or {}, text)
    except Exception as e:
        warn("no scene for this alert: %s", e)
    try:
        yield
    finally:
        if scene is not None:
            try:
                if LIVE.get("focus") is scene:      # not when the next one has taken over
                    LIVE["focus"] = dict(scene, until=max(clock() + scenes.AFTER_S, scene["since"] + scenes.SHORTEST_S))
                    _show_now(j, cfg)
            except Exception as e:
                warn("the scene stays until its time is over: %s", e)


async def _broadcast(msg: dict) -> None:
    payload = json.dumps(msg, default=str)
    for ws in list(LIVE["clients"]):
        try:
            await ws.send_str(payload)
        except Exception:
            LIVE["clients"].discard(ws)


async def announce(j, cfg: dict, wav: Path, name: str, text: str) -> None:
    """A briefing is starting on the HomePods: hand its audio to the displays.
    Called just before playback; converts quickly, then pushes in the background."""
    import subprocess
    import shutil

    hcfg = cfg.get("hud") or {}
    plays = hcfg.get("play_broadcasts")
    if not hcfg.get("enabled") or (plays is not None and name not in plays):
        return
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    aid = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = AUDIO_DIR / "latest.m4a"
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    await asyncio.to_thread(subprocess.run, [ffmpeg, "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "aac",
                                             "-b:a", "64k", "-ac", "1", str(out)], check=True)
    LIVE["audio"] = {"id": aid, "name": name, "at": dt.datetime.now().strftime("%-I:%M %p"), "path": out}
    await _broadcast({"type": "audio", "id": aid, "name": name})

    rcfg = hcfg.get("remote") or {}
    if rcfg.get("enabled") and os.environ.get("HUD_REMOTE_KEY"):
        async def push():
            try:
                data = out.read_bytes()
                await asyncio.to_thread(ssh_put, rcfg, "audio.enc", encrypt_bytes(data, os.environ["HUD_REMOTE_KEY"]).encode())
                status = _augment(build_status(j, cfg))
                await asyncio.to_thread(push_remote, rcfg, remote_snapshot(j,cfg,status), LIVE["page_hash"])
            except Exception as e:
                log.warning("HUD audio push failed: %s", e)
        asyncio.create_task(push())


def encrypt_bytes(data: bytes, key_b64: str) -> str:
    import base64
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    d = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))
    e = lambda x: base64.urlsafe_b64encode(x).decode().rstrip("=")
    nonce = os.urandom(12)
    return json.dumps({"v": 1, "iv": e(nonce), "ct": e(AESGCM(d(key_b64)).encrypt(nonce, data, None))})


def mobile_snapshot(j, cfg):
    # All paired clients can share one recent household snapshot.
    now = dt.datetime.now()
    cached = LIVE.get("snapshot") or {}
    if 0 <= now.timestamp() - cached.get("generated_at", 0) < 3:
        return cached
    status = _augment(build_status(j, cfg, now))
    LIVE["snapshot"] = status
    return status


async def serve(j, cfg: dict) -> None:
    """Local HUD server, status file and remote push."""
    from aiohttp import web, WSMsgType

    hcfg = cfg.get("hud") or {}
    LIVE["cfg"] = cfg
    token = os.environ.get("HUD_TOKEN", "")
    clients = LIVE["clients"]
    current = {"status": _augment(build_status(j, cfg)), "hash": ""}

    def authorized(request) -> bool:
        if not token:
            return True
        return request.query.get("token") == token or request.cookies.get("jarvis_hud") == token

    async def index(request):
        if not authorized(request):
            return web.Response(status=401, text="Add ?token=... to the address (HUD_TOKEN in .env).")
        html = page().replace("<!--JARVIS_SOURCE-->",
                              '<script>window.JARVIS_SOURCE = "ws";</script>')
        resp = web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})
        if token and request.query.get("token") == token:
            resp.set_cookie("jarvis_hud", token, max_age=365 * 86400, httponly=True, samesite="Strict")
        return resp

    async def status_json(request):
        if not authorized(request):
            return web.Response(status=401)
        return web.json_response(current["status"], dumps=lambda o: json.dumps(o, default=str))

    async def audio(request):
        if not authorized(request) or not LIVE["audio"]:
            return web.Response(status=404)
        return web.FileResponse(LIVE["audio"]["path"], headers={"Cache-Control": "no-store"})

    async def music(request):
        if not authorized(request) or not MUSIC.get("path"):
            return web.Response(status=404)
        # the URL carries the track id, so a new track is a new URL
        return web.FileResponse(MUSIC["path"], headers={"Cache-Control": "private, max-age=86400"})

    async def shot(request):
        shots = getattr(j, "SHOTS", None)
        path = shots.path(request.match_info["name"]) if shots and authorized(request) else None
        if not path:
            return web.Response(status=404)
        return web.FileResponse(path, headers={"Cache-Control": "private, max-age=1800"})

    async def radar_map(request):
        radar = LIVE.get("map")
        path = radar.file(request.match_info["name"]) if radar and authorized(request) else None
        if not path:
            return web.Response(status=404)
        # the file name changes with the picture, so it can be cached for good
        return web.FileResponse(path, headers={"Cache-Control": "private, max-age=31536000, immutable"})

    def insider(request) -> bool:
        """For what says more than the display does: only with a token, also when the display itself has none."""
        return bool(token) and authorized(request)

    async def ask(request):
        """GET /ask?q=What+happened+at+2+pm&token=... -> the answer as plain text, e.g. for a Siri Shortcut."""
        if not insider(request):
            return web.Response(status=401, text="This needs HUD_TOKEN in .env, and ?token=... in the address.")
        desk = getattr(j, "DESK", None)
        if not desk:
            return web.Response(status=503, text="I'm still starting.")
        answer = await desk.ask(request.query.get("q", ""))
        return web.Response(text=answer["text"], headers={"Cache-Control": "no-store"})

    async def console(request):
        """The hidden console (the π in the corner): what Jarvis hears, says and keeps to itself, live."""
        if not insider(request):
            return web.Response(status=401)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        loop, lines, desk = asyncio.get_running_loop(), asyncio.Queue(maxsize=400), getattr(j, "DESK", None)

        def put(line):
            if not lines.full():              # a flood is not worth falling behind for
                lines.put_nowait(line)
        stop = TAP.listen(lambda line: loop.call_soon_threadsafe(put, line))

        async def pump():
            while True:
                batch = [await lines.get()]
                await asyncio.sleep(.15)
                while not lines.empty() and len(batch) < 60:
                    batch.append(lines.get_nowait())
                await ws.send_str(json.dumps({"lines": batch, "heard": TAP.heard}))
        await ws.send_str(json.dumps({"lines": TAP.recent()[-250:], "heard": TAP.heard,
                                      "rules": [r.get("name", r["kind"]) for r in cfg.get("alerts") or [] if r.get("enabled", True)]}))
        sending = asyncio.ensure_future(pump())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                try:
                    question = str(json.loads(msg.data)["ask"])
                except (ValueError, KeyError, TypeError):
                    continue
                answer = await desk.ask(question) if desk else {"text": "I'm still starting.", "rows": []}
                await ws.send_str(json.dumps({"answer": answer}))
        finally:
            stop()
            sending.cancel()
        return ws

    async def ws_handler(request):
        if not authorized(request):
            return web.Response(status=401)
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        clients.add(ws)
        await ws.send_str(json.dumps(current["status"], default=str))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
        finally:
            clients.discard(ws)
        return ws

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/status.json", status_json)
    app.router.add_get("/audio/latest.m4a", audio)
    app.router.add_get("/audio/music.m4a", music)
    app.router.add_get("/shots/{name}", shot)
    app.router.add_get("/map/{name}", radar_map)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/pi", console)
    app.router.add_get("/ask", ask)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    host, port = hcfg.get("bind", "0.0.0.0"), int(hcfg.get("port", 8790))
    await web.TCPSite(runner, host, port).start()
    log.info("HUD at http://<this-mac>:%d/%s", port, "?token=…" if token else "")
    shots = getattr(j, "SHOTS", None)
    if shots and shots.enabled:       # camera pictures: web host copy, prompt refresh, timely removal
        shots.remote = shot_uploader(cfg)
        shots.changed = lambda: refresh_remote(j, cfg)
        LIVE["shots_task"] = asyncio.create_task(shots.run())

    import robot
    arm = robot.Robot(cfg)
    if arm.enabled:                   # its pose, read only; more often while a display is open
        LIVE["robot"] = arm
        LIVE["robot_task"] = asyncio.create_task(arm.run(lambda: bool(clients)))

    LIVE["map"] = radarmap.RadarMap(cfg)
    last_file = 0.0
    page_mtime = page_changed_at()
    LIVE["wake"] = asyncio.Event()
    every = float(hcfg.get("push_seconds", 3))
    while True:
        try:
            now = dt.datetime.now()
            status = build_status(j, cfg, now)
            sample_history(status, now)
            status = _augment(status)
            # compare without the timestamp so idle seconds don't count as changes
            digest = hashlib.sha1(json.dumps({k: v for k, v in status.items() if k not in ("generated", "generated_at")},
                                             sort_keys=True, default=str).encode()).hexdigest()
            current["status"] = status
            LIVE["snapshot"] = status
            if digest != current["hash"]:
                current["hash"] = digest
                await _broadcast(status)
            if status.get("focus"):
                await asyncio.to_thread(scenes.share, status)
            mtime = page_changed_at()
            if mtime != page_mtime:          # page edited: tell open displays to reload
                page_mtime = mtime
                await _broadcast({"type": "reload"})
            loop_now = asyncio.get_running_loop().time()
            if loop_now - last_file >= float(hcfg.get("file_seconds", 60)):
                last_file = loop_now
                try:
                    await asyncio.to_thread(prepare_music, cfg)   # picks up a replaced track file
                except Exception as e:
                    log.warning("HUD music: %s", e)
                await asyncio.to_thread(write_status_file, status)
                if LIVE["map"].enabled and not LIVE["map"].ready() and not LIVE.get("map_task"):
                    # fetched once, in the background (a slow imagery service must not hold up the display);
                    # retried while it fails
                    LIVE["map_task"] = asyncio.ensure_future(asyncio.to_thread(LIVE["map"].ensure))
                    LIVE["map_task"].add_done_callback(lambda t: LIVE.__setitem__("map_task", None))
                rcfg = hcfg.get("remote") or {}
                if rcfg.get("enabled"):
                    try:
                        await asyncio.to_thread(push_remote, rcfg, remote_snapshot(j,cfg,status), LIVE["page_hash"])
                    except Exception as e:
                        log.warning("HUD remote push failed: %s", e)
        except Exception as e:
            log.warning("HUD update failed: %s", e)
        try:
            await asyncio.wait_for(LIVE["wake"].wait(), every)
        except asyncio.TimeoutError:
            pass
        LIVE["wake"].clear()
