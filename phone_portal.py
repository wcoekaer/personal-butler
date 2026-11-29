"""A minimal phone status projection for the encrypted household web portal."""

import time
import sensor_alerts


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS phone_presence(phone TEXT PRIMARY KEY, seen REAL,
        stream TEXT, motion TEXT, sound TEXT, sampled REAL)""")


def seen(store, phone, now):
    store.execute(
        """INSERT INTO phone_presence(phone,seen) VALUES(?,?)
        ON CONFLICT(phone) DO UPDATE SET seen=excluded.seen WHERE seen<excluded.seen-4""",
        (phone, now),
    )


def health(store, phone, data, now):
    modes = ("receiving", "unavailable", "starting", "paused", "off")
    motion, sound = data.get("motion"), data.get("sound")
    if motion not in modes or sound not in modes:
        raise ValueError("Unknown sensor state")
    store.execute(
        "UPDATE phone_presence SET motion=?,sound=?,sampled=? WHERE phone=?", (motion, sound, now, phone)
    )


def summary(store, now=None):
    now = time.time() if now is None else now
    if not store or not store.rows("SELECT 1 FROM sqlite_master WHERE name='phone_presence'"):
        return []
    cards = []
    with store.lock:
        phones = store.rows("""SELECT p.id,p.name,h.seen,h.stream,h.motion,h.sound,h.sampled FROM phones p
            LEFT JOIN phone_presence h ON h.phone=p.id ORDER BY h.seen DESC,p.name""")
        for p in phones:
            recent = p["seen"] is not None and now - 45 <= p["seen"] <= now + 5
            connected = bool(recent and p["stream"])
            card = {
                "name": p["name"],
                "seen": p["seen"],
                "connected": connected,
                "warnings": [],
                "alerts": [],
            }
            plans = store.rows(
                """SELECT c.due,c.status,e.red_after FROM checkins c
                LEFT JOIN escalation_policy e ON c.id=e.plan WHERE c.phone=? AND
                (c.status IN ('armed','muted') OR (c.due>? AND c.status IN ('submitted','accepted','failed','unknown','sending','acknowledged')))
                ORDER BY c.created DESC LIMIT 1""",
                (p["id"], now - 86400),
            )
            if plans:
                plan = plans[0]
                card["checkin"] = {k: plan[k] for k in ("status", "due", "red_after")}
                if plan["status"] == "armed" and plan["due"] <= now:
                    card["warnings"].append("Check-in overdue")
                if plan["status"] in ("failed", "unknown"):
                    card["warnings"].append("Check-in contact submission " + plan["status"])
            if connected and p["sampled"] and now - p["sampled"] <= 45:
                card["sensors"] = {"motion": p["motion"], "sound": p["sound"]}
                card["warnings"] += [
                    label + " unavailable"
                    for key, label in [("motion", "Motion"), ("sound", "Microphone")]
                    if p[key] == "unavailable"
                ]
            for a in store.rows(
                """SELECT kind,peak,observed,received,status FROM sensor_alerts
                WHERE phone=? AND received>? ORDER BY received DESC LIMIT 8""",
                (p["id"], now - 86400),
            ):
                card["alerts"].append({**a, "label": sensor_alerts.LABELS[a["kind"]]})
            fixes = store.rows(
                """SELECT lat,lon,accuracy,observed,received,confirmed,expires FROM trip_pings
                WHERE phone=? AND portal=1 AND expires>?""",
                (p["id"], now),
            )
            if fixes:
                card["ping"] = fixes[0]
            cards.append(card)
    return cards
