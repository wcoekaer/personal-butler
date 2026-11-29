"""One private, expiring last-known position per paired phone. No location trail."""

import math
import time
import uuid

from guardian import coordinate, field


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS trip_pings(phone TEXT PRIMARY KEY, trip TEXT, place TEXT,
        expires REAL, mode TEXT, lat REAL, lon REAL, accuracy REAL, observed REAL, received REAL, confirmed REAL)""")
    if "portal" not in {row[1] for row in db.execute("PRAGMA table_info(trip_pings)")}:
        db.execute("ALTER TABLE trip_pings ADD COLUMN portal INTEGER NOT NULL DEFAULT 0")


def latest(store, phone, now=None):
    now = time.time() if now is None else now
    rows = store.rows(
        "SELECT trip,place,expires,mode,lat,lon,accuracy,observed,received,confirmed FROM trip_pings WHERE phone=? AND expires>?",
        (phone, now),
    )
    return rows[0] if rows else None


def update(store, phone, data, now):
    tid = str(uuid.UUID(data["id"]))
    action = data["action"]
    with store.lock, store.db:
        db = store.db
        if action == "stop":
            db.execute("DELETE FROM trip_pings WHERE phone=? AND trip=?", (phone, tid))
            return
        if action == "start":
            expires = float(data["expires"])
            mode = data["mode"]
            if (
                mode not in ("manual", "trip")
                or data.get("consent") is not True
                or not now < expires <= now + 25 * 3600
            ):
                raise ValueError("Confirm a time-limited sharing session")
            place = field(data, "place", 220, False)
            prior = latest(store, phone, now)
            if prior and prior["trip"] == tid:
                return
            db.execute(
                "INSERT OR REPLACE INTO trip_pings(phone,trip,place,expires,mode,portal) VALUES(?,?,?,?,?,?)",
                (phone, tid, place, expires, mode, int(data.get("portal") is True)),
            )
            return
        prior = latest(store, phone, now)
        if not prior or prior["trip"] != tid:
            raise ValueError("Location sharing has ended")
        if action == "deadline":
            expires = float(data["expires"])
            if not now < expires <= now + 25 * 3600:
                raise ValueError("Invalid sharing deadline")
            db.execute("UPDATE trip_pings SET expires=? WHERE phone=?", (expires, phone))
            return
        lat, lon = coordinate(data)
        accuracy, at = float(data["accuracy"]), float(data["observed"])
        if action != "ping" or not 0 <= accuracy <= 50000 or not now - 120 <= at <= now + 10:
            raise ValueError("A fresh location with an accuracy estimate is required")
        manual = data.get("confirmed") is True
        if not manual and prior["mode"] != "trip":
            raise ValueError("This session accepts manual pings only")
        if prior["observed"] is not None and at < prior["observed"]:
            raise ValueError("An older location arrived after a newer one")
        db.execute(
            "UPDATE trip_pings SET lat=?,lon=?,accuracy=?,observed=?,received=?,confirmed=? WHERE phone=?",
            (lat, lon, accuracy, at, now, now if manual else prior["confirmed"], phone),
        )
