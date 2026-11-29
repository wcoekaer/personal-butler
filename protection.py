"""Household evidence, shared by the HUD and phone. Personal notes live on the phone."""

from __future__ import annotations

from datetime import datetime
import uuid

from journal import timestamp


def record(store, key, title, phase, at, source, kind, text, version, event_id=None):
    """Append a meaningful change atomically. Ignore duplicate and older observations."""
    with store.lock, store.db:
        db = store.db
        last = db.execute(
            "SELECT * FROM incidents WHERE topic=? ORDER BY started DESC LIMIT 1", (key,)
        ).fetchone()
        if last and at < last["started"]:
            return
        if not last or last["resolved"]:
            if phase != "open" or (last and at <= last["updated"]):
                return
            iid = uuid.uuid4().hex
            db.execute("INSERT INTO incidents VALUES(?,?,?,?,?,0)", (iid, key, title, at, at))
        else:
            iid = last["id"]
        prior = db.execute(
            "SELECT version,at FROM incident_entries WHERE incident=? AND source=? ORDER BY seq DESC LIMIT 1",
            (iid, source),
        ).fetchone()
        if prior and (at < prior["at"] or (phase != "close" and prior["version"] == version)):
            return
        db.execute(
            "INSERT INTO incident_entries(incident,at,source,kind,text,version,event_id) VALUES(?,?,?,?,?,?,?)",
            (iid, at, source, kind, text, version, event_id),
        )
        db.execute(
            "UPDATE incidents SET updated=MAX(updated,?),resolved=? WHERE id=?", (at, phase == "close", iid)
        )


def power_sample(store, sample, forecast, cfg, now):
    if not sample or not 0 <= now - sample["at"] <= 900 or sample["capacity_kwh"] <= 0:
        return
    percent = 100 * sample["remaining_kwh"] / sample["capacity_kwh"]
    reserve = float(cfg.get("energy_planning", {}).get("reserve_percent", 20))
    phase = "open" if percent <= reserve else "close" if percent >= min(100, reserve + 3) else "update"
    source = cfg.get("mqtt", {}).get("energy", {}).get("topic", "/tesla/powerpack/state")
    text = "Battery %.0f%% · house %.1f kW · solar %.1f kW" % (
        percent,
        sample["load_kw"],
        sample["solar_kw"],
    )
    if phase == "close":
        text += " · charge recovered above reserve"
    # An old reading repeated at the next forecast tick cannot reopen an incident.
    record(
        store,
        "power",
        "Home battery reserve",
        phase,
        sample["at"],
        source,
        "measurement",
        text,
        str(round(percent)),
    )
    if forecast.get("status") == "ok" and phase != "close":
        morning = forecast["morning"]
        target = datetime.fromtimestamp(morning["at"]).strftime("%a %H:%M")
        record(
            store,
            "power",
            "Home battery reserve",
            "update",
            now,
            "Energy planner",
            "estimate",
            "Projected charge %.0f%% by %s (%.0f–%.0f%%, %s confidence)."
            % (
                morning["percent"],
                target,
                morning["low_percent"],
                morning["high_percent"],
                forecast["confidence"],
            ),
            str((round(morning["percent"]), forecast["confidence"])),
        )


def incidents(store, limit=30):
    rows = store.rows("SELECT * FROM incidents ORDER BY resolved,updated DESC LIMIT ?", (limit,))
    for row in rows:
        row["resolved"] = bool(row["resolved"])
        row["entries"] = store.rows(
            """SELECT at,source,kind,text,event_id FROM
            (SELECT * FROM incident_entries WHERE incident=? ORDER BY seq DESC LIMIT 100)
            ORDER BY at,seq""",
            (row["id"],),
        )
    return rows


def coverage(j, cfg, now):
    """Per-source coverage. Epochs mean the last observation or successful poll."""
    groups = {}

    def add(panel, name, at, state):
        groups.setdefault(panel, []).append({"name": name, "at": at or None, "state": state})

    store = getattr(j, "JOURNAL", None)
    health = {r["name"]: r for r in store.health_rows(now)} if store else {}

    def health_source(panel, key, name):
        r = health.get(key, {})
        add(
            panel,
            name,
            r.get("last_ok", r.get("at") if r.get("status") == "ok" else None),
            {"ok": "current", "error": "offline", "stale": "stale"}.get(r.get("status"), "unknown"),
        )

    feeds = getattr(j, "FEEDS", {}) or {}
    feed_groups = {
        "weather": ("weather_alerts", "outdoor_air", "forecast", "rain_nowcast"),
        "airspace": ("low_aircraft", "flight_restrictions"),
        "outside": (
            "earthquakes",
            "wildfires",
            "satellite_fires",
            "tsunami",
            "gdacs",
            "world_quakes",
            "space_weather",
            "airports",
            "launches",
            "breaking_news",
            "cloud_status",
        ),
        "energy": ("ecoflow",),
    }
    for panel, keys in feed_groups.items():
        for key in keys:
            feed = feeds.get(key)
            if feed is None:
                continue
            at = timestamp(getattr(feed, "ok_at", None))
            state = "current" if at and 0 <= now - at <= 3 * feed.interval else "stale" if at else "unknown"
            if health.get(key, {}).get("status") == "error":
                state = "offline"
            add(panel, key.replace("_", " "), at, state)
    if getattr(j, "AIRSPACE", None):
        health_source("airspace", "airspace", "Remote ID")
        if j.AIRSPACE.sensor_state != "online":
            groups["airspace"][-1]["state"] = (
                "offline" if j.AIRSPACE.sensor_state == "offline" else "unknown"
            )
    if getattr(j, "SCANNER", None):
        sc = j.SCANNER
        at = sc.last_seen("rf")
        add(
            "airspace",
            "RF scanner",
            at,
            "offline"
            if not sc.connected
            else "current"
            if at and 0 <= now - at < 300
            else "stale"
            if at
            else "unknown",
        )
    if getattr(j, "TRAFFIC", None):
        health_source("outside", "traffic", "Traffic")
    health_source("voice", "daemon", "Jarvis")
    groups["alerts"] = groups["voice"]
    m = getattr(j, "MQTT", None)
    if m:
        with m.lock:
            values = dict(m.values)
        connected = m.client and m.client.is_connected()
        for spec in m.cfg.get("topics", []):
            topic, label = spec["topic"], spec.get("label", spec["topic"])
            panel = spec.get("coverage_panel") or (
                "vehicles"
                if topic.startswith("teslaapi/vehicle_data")
                else "energy"
                if topic == m.energy_topic or topic.startswith("teslaapi/energy/")
                else "security"
                if any(s in topic.lower() for s in ("homekit", "unifi", "protect"))
                else "weather"
                if any(
                    s in label.lower() for s in ("temp", "humidity", "weather", "rain", "wind", "uv", "air")
                )
                else None
            )
            if not panel:
                continue
            matches = [
                (t, p, seen)
                for t, (p, seen) in values.items()
                if j.topic_matches(topic, t)
                and not t.endswith(j.STATUS_SUFFIX)
                and (not spec.get("include") or any(x in t for x in spec["include"]))
                and not any(x in t for x in spec.get("exclude", []))
            ]
            good = []
            current = 0
            for t, p, seen in matches:
                if (
                    not m.observation(p, seen)[2]
                    or seen.timestamp() <= 0
                    or (spec.get("field") and j.extract_field(p, spec["field"]) is None)
                ):
                    continue
                good.append(seen.timestamp())
                if (
                    m.publisher_alive(t, values)
                    if spec.get("stateful")
                    else 0
                    <= now - seen.timestamp()
                    <= 60 * spec.get("max_age_minutes", m.cfg.get("max_age_minutes", 720))
                ):
                    current += 1
            state = (
                "offline"
                if not connected
                else "unknown"
                if not matches or not good
                else "current"
                if current == len(matches)
                else "partial"
                if current
                else "stale"
            )
            add(panel, label, max(good, default=None), state)
        internet = getattr(m, "internet", None)
        if internet:
            at = internet.last_seen
            add(
                "network",
                "Internet probe",
                at,
                "offline"
                if not connected
                else "current"
                if at and 0 <= now - at <= internet.cfg.get("stale_seconds", 180)
                else "stale"
                if at
                else "unknown",
            )
    return groups
