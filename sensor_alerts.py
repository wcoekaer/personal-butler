"""Private, trip-authorized sensor receipts and at-most-once contact submissions."""

import math
import time
import uuid

LABELS = {
    "impact": "Strong phone impact",
    "drop": "Drop-like motion followed by a phone impact",
    "glass": "Possible breaking-glass sound",
    "bang": "Possible gunfire-like sound",
    "voice": "Possible screaming or yelling",
    "visual": "User-reported visual concern",
    "other_sound": "User-reported sound concern",
}
GRACE = 30
MAX_AGE = 120


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sensor_consent(plan TEXT PRIMARY KEY,motion INTEGER,sound INTEGER,manual INTEGER);
        CREATE TABLE IF NOT EXISTS sensor_alerts(id TEXT PRIMARY KEY, phone TEXT, plan TEXT, kind TEXT,
          peak REAL, observed REAL, received REAL, due REAL, status TEXT, updated REAL);
        CREATE INDEX IF NOT EXISTS sensor_due ON sensor_alerts(status,due);
        CREATE TRIGGER IF NOT EXISTS close_sensor_alerts AFTER UPDATE OF status ON checkins
          WHEN new.status IN ('cancelled','finished') BEGIN
            UPDATE sensor_alerts SET status='cancelled',updated=new.updated WHERE plan=new.id AND status='waiting';
          END;
        CREATE TRIGGER IF NOT EXISTS forget_sensor_alerts AFTER DELETE ON checkins BEGIN
            DELETE FROM sensor_alerts WHERE plan=old.id;
            DELETE FROM sensor_consent WHERE plan=old.id;
          END;
    """)
    if "recipient" not in {r[1] for r in db.execute("PRAGMA table_info(sensor_alerts)")}:
        db.execute("ALTER TABLE sensor_alerts ADD COLUMN recipient TEXT")
        db.execute("UPDATE sensor_alerts SET recipient=(SELECT contact FROM checkins WHERE id=sensor_alerts.plan)")


def authorize(db, plan, options):
    if options is None:
        return
    if (
        not isinstance(options, list)
        or not options
        or not all(isinstance(s, str) and s in ("motion", "sound", "manual") for s in options)
    ):
        raise ValueError("Choose valid sensor alert types")
    db.execute(
        "INSERT INTO sensor_consent VALUES(?,?,?,?)",
        (plan, "motion" in options, "sound" in options, "manual" in options),
    )


def receipts(store, phone=None):
    columns = store.rows("PRAGMA table_info(sensor_alerts)")
    if not columns:
        return []
    # A dashboard can read an older database even when the companion service is disabled.
    recipient = "a.recipient" if any(r["name"] == "recipient" for r in columns) else "c.contact"
    where, args = ("WHERE a.phone=?", (phone,)) if phone is not None else ("", ())
    rows = store.rows(
        f"""SELECT a.id,a.plan,a.kind,a.peak,a.observed,a.received,a.due,a.status,a.updated,
        {recipient} AS contact,p.name AS device FROM sensor_alerts a JOIN checkins c ON c.id=a.plan
        JOIN phones p ON p.id=a.phone {where} ORDER BY a.received DESC LIMIT 30""",
        args,
    )
    for row in rows:
        row["label"] = LABELS[row["kind"]]
    return rows


def event(service, phone, data, now):
    eid = str(uuid.UUID(data["id"]))
    plan = str(uuid.UUID(data["plan"]))
    action = data["action"]
    if action not in ("detect", "cancel", "notify"):
        raise ValueError("Unknown sensor alert action")
    with service.store.lock, service.store.db:
        db = service.store.db
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT * FROM sensor_alerts WHERE id=?", (eid,)).fetchone()
        if prior and (prior["phone"] != phone or prior["plan"] != plan):
            raise ValueError("Unknown alert")
        if not prior:
            policy = db.execute(
                """SELECT c.status,c.contact,c.created,c.due+e.red_after AS expires,s.motion,s.sound,s.manual,
                COALESCE((SELECT revision FROM recipient_revision WHERE plan=c.id),0) AS revision
                FROM checkins c JOIN escalation_policy e ON e.plan=c.id JOIN sensor_consent s ON s.plan=c.id
                WHERE c.id=? AND c.phone=?""",
                (plan, phone),
            ).fetchone()
            if not policy or policy["status"] != "armed" or now > policy["expires"]:
                raise ValueError("Sensor alerts require a current, authorized trip")
            if data.get("revision", 0) != policy["revision"]:
                raise ValueError("The recipient changed after this detection")
            kind = data["kind"]
            if (
                kind not in LABELS
                or not policy[
                    "motion"
                    if kind in ("drop", "impact")
                    else "manual"
                    if kind in ("visual", "other_sound")
                    else "sound"
                ]
            ):
                raise ValueError("This detection was not authorized")
            observed = float(data["observed"])
            if not max(now - MAX_AGE, policy["created"] - 10) <= observed <= now + 10:
                raise ValueError("Detection outside the current reporting window")
            peak = None
            if kind in ("drop", "impact"):
                peak = float(data["peak"])
                if not math.isfinite(peak) or not 0 < peak <= 256:
                    raise ValueError("Invalid peak acceleration")
            db.execute(
                "INSERT INTO sensor_alerts(id,phone,plan,kind,peak,observed,received,due,status,updated,recipient) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (eid, phone, plan, kind, peak, observed, now, now + GRACE, "waiting", now, policy["contact"]),
            )
        if action == "cancel":
            db.execute(
                "UPDATE sensor_alerts SET status='cancelled',updated=? WHERE id=? AND status='waiting'",
                (now, eid),
            )
        elif action == "notify":
            db.execute(
                "UPDATE sensor_alerts SET due=MIN(due,?),updated=? WHERE id=? AND status='waiting'",
                (now, now, eid),
            )
        return dict(db.execute("SELECT id,status,due FROM sensor_alerts WHERE id=?", (eid,)).fetchone())


async def dispatch(service, now):
    rows = service.store.rows(
        """SELECT a.*,c.contact,c.number,p.name AS device FROM sensor_alerts a
        JOIN checkins c ON c.id=a.plan JOIN phones p ON p.id=a.phone WHERE a.status='waiting' AND a.due<=? ORDER BY a.due""",
        (now,),
    )
    for row in rows:
        status = "sending"
        if now - row["due"] > 300:
            status = "expired"
        elif service.contacts.get(row["contact"]) != row["number"] or not service.sms_client:
            status = "failed"
        with service.store.lock, service.store.db:
            claimed = service.store.db.execute(
                "UPDATE sensor_alerts SET status=?,updated=? WHERE id=? AND status='waiting' AND due<=?",
                (status, now, row["id"], now),
            ).rowcount
        if not claimed or status != "sending":
            continue
        label = LABELS[row["kind"]]
        if row["peak"] is not None:
            label += f" ({row['peak']:.1f} g)"
        text = f"Jarvis alert from {row['device'][:45]}: {label}. Please check in with the person. Their condition is unconfirmed."
        try:
            errors = await service.sms_client.send([row["number"]], text)
            result = "failed" if errors else "submitted"
        except Exception:
            result = "unknown"
        service.store.execute(
            "UPDATE sensor_alerts SET status=?,updated=? WHERE id=?", (result, time.time(), row["id"])
        )
