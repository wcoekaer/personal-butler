"""Verified school bulletins. Each revision is immutable and scoped to its institution."""

import hashlib
import json
import math
import re
import secrets
import time

from aiohttp import web

SCHOOL_ROLES = {"elementary", "middle", "high", "college", "teacher", "family"}
PHASES = {"emergency", "update", "reunification", "all_clear"}


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS school_feed(site TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS school_bulletins(
            site TEXT, incident TEXT, revision INTEGER, origin TEXT, issuer TEXT, phase TEXT,
            issued REAL, received REAL, review_at REAL, wording TEXT, audiences TEXT, drill INTEGER,
            PRIMARY KEY(site,incident,revision));
        CREATE INDEX IF NOT EXISTS school_bulletins_site ON school_bulletins(site,received);
    """)


def provision(db, site, label):
    if not db.execute("SELECT 1 FROM campus_sites WHERE id=?", (site,)).fetchone():
        raise ValueError("Unknown institution")
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 120:
        raise ValueError("Supply the district notification system’s display name")
    secret = secrets.token_urlsafe(40)
    db.execute(
        "INSERT OR REPLACE INTO school_feed VALUES(?,?,?)",
        (site, label.strip(), hashlib.sha256(secret.encode()).hexdigest()),
    )
    return secret


def publish(db, site, drill, payload, origin, issuer, now):
    fields = {"incident", "revision", "phase", "issued", "review_at", "wording", "audiences", "drill"}
    if not isinstance(payload, dict) or set(payload) - fields:
        raise ValueError("Use the documented school bulletin fields")
    incident, revision, phase = payload["incident"], payload["revision"], payload["phase"]
    if not isinstance(incident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", incident):
        raise ValueError("Invalid incident ID")
    if type(revision) is not int or not 1 <= revision <= 1000000 or phase not in PHASES:
        raise ValueError("Invalid incident revision or phase")
    if payload["drill"] is not drill:
        raise ValueError("Practice and live bulletins require matching institution modes")
    issued, review = payload["issued"], payload["review_at"]
    if any(type(t) not in (float, int) or not math.isfinite(t) for t in (issued, review)):
        raise ValueError("Issue and review times must be finite Unix timestamps")
    if not 0 < issued <= now + 60 or not issued < review <= issued + 7 * 86400:
        raise ValueError("Invalid issue time or review window")
    wording, audiences = payload["wording"], payload.get("audiences", {})
    if not isinstance(audiences, dict) or set(audiences) - SCHOOL_ROLES:
        raise ValueError("Unknown school audience")
    if any(not isinstance(s, str) or not s.strip() or len(s) > 2000 for s in (wording, *audiences.values())):
        raise ValueError("Supply exact official wording of up to 2000 characters")
    encoded = json.dumps(audiences, sort_keys=True)
    last = db.execute(
        "SELECT * FROM school_bulletins WHERE site=? AND incident=? ORDER BY revision DESC LIMIT 1",
        (site, incident),
    ).fetchone()
    old = db.execute(
        "SELECT * FROM school_bulletins WHERE site=? AND incident=? AND revision=?",
        (site, incident, revision),
    ).fetchone()
    if old:
        if tuple(
            old[k]
            for k in ("origin", "issuer", "phase", "issued", "review_at", "wording", "audiences", "drill")
        ) != (origin, issuer, phase, issued, review, wording, encoded, drill):
            raise web.HTTPConflict(reason="This revision already has different official content")
        return
    if last is None:
        valid = revision == 1 and phase == "emergency"
    else:
        cleared = db.execute(
            "SELECT 1 FROM school_bulletins WHERE site=? AND incident=? AND phase='all_clear'",
            (site, incident),
        ).fetchone()
        valid = (
            origin == last["origin"]
            and revision == last["revision"] + 1
            and issued >= last["issued"]
            and phase != "emergency"
            and (not cleared or phase == "reunification")
            and last["drill"] == drill
        )
    if not valid:
        raise web.HTTPConflict(
            reason="Check the incident, authorized source and previous revision before retrying"
        )
    db.execute(
        "INSERT INTO school_bulletins VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (site, incident, revision, origin, issuer, phase, issued, now, review, wording, encoded, drill),
    )


def visible(db, site, role, now, known=()):
    if role not in SCHOOL_ROLES:
        return []
    slots = ",".join("?" for _ in known) or "NULL"
    rows = db.execute(
        f"""
        WITH summary AS (
            SELECT incident, MAX(revision) AS latest, MAX(phase='all_clear') AS closed,
                   MAX(received) AS updated FROM school_bulletins WHERE site=? GROUP BY incident
        )
        SELECT b.*, s.closed, c.issuer AS clear_issuer, c.issued AS clear_issued, c.wording AS clear_text,
               c.audiences AS clear_audiences FROM school_bulletins b JOIN summary s
          ON s.incident=b.incident AND s.latest=b.revision
        LEFT JOIN school_bulletins c ON c.site=b.site AND c.incident=b.incident AND c.phase='all_clear'
        WHERE b.site=? AND (s.closed=0 OR s.updated>? OR b.incident IN ({slots})) ORDER BY s.closed, s.updated DESC
    """,
        (site, site, now - 7 * 86400, *known),
    )
    return [
        dict(
            id=r["incident"],
            revision=r["revision"],
            phase=r["phase"],
            issuer=r["issuer"],
            issued=r["issued"],
            received=r["received"],
            review_at=r["review_at"],
            drill=bool(r["drill"]),
            clear_issuer=r["clear_issuer"],
            clear_issued=r["clear_issued"],
            clear_wording=json.loads(r["clear_audiences"] or "{}").get(role, r["clear_text"]),
            active=not bool(r["closed"]),
            office=r["origin"] == "school office",
            wording=json.loads(r["audiences"]).get(role, r["wording"]),
        )
        for r in rows
    ]


def webhook(store):
    async def receive(request):
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(auth) > 160:
            raise web.HTTPUnauthorized()
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        limit = 96 * 1024
        if request.content_length is not None and request.content_length > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
        try:
            raw = bytearray()
            async for chunk in request.content.iter_chunked(8192):
                raw.extend(chunk)
                if len(raw) > limit:
                    raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(raw))
            payload = json.loads(raw)
            with store.lock, store.db:
                db = store.db
                db.execute("BEGIN IMMEDIATE")
                feed = db.execute(
                    """SELECT f.site,f.name,s.directory FROM school_feed f JOIN campus_sites s
                    ON s.id=f.site WHERE f.digest=?""",
                    (hashlib.sha256(auth[7:].encode()).hexdigest(),),
                ).fetchone()
                if not feed:
                    raise web.HTTPUnauthorized()
                publish(
                    db,
                    feed["site"],
                    json.loads(feed["directory"])["drill"],
                    payload,
                    "district",
                    feed["name"],
                    time.time(),
                )
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise web.HTTPBadRequest(reason=str(exc)) from exc
        return web.json_response(
            {"accepted": True, "incident": payload["incident"], "revision": payload["revision"]},
            headers={"Cache-Control": "no-store"},
        )

    return receive
