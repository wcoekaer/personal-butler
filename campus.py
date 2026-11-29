"""Institution-scoped support. Household pairing and household snapshots never carry these records."""

import hashlib
import json
import re
import secrets
import socket
import time
import uuid
from pathlib import Path

from aiohttp import web

import school_incidents as school

ROOT = Path(__file__).parent
ROLES = json.loads((ROOT / "ios/Jarvis/CampusRoles.json").read_text())
ACTIONS = {r["id"]: set(r["actions"]) for r in ROLES}
ASSETS = {"": "campus.html", "portal.js": "portal.js", "portal.css": "portal.css"}


def setup(db):
    school.setup(db)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS campus_sites(id TEXT PRIMARY KEY, directory TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS campus_access(id TEXT PRIMARY KEY, site TEXT, secret TEXT UNIQUE,
            name TEXT, role TEXT, teams TEXT, groups_json TEXT, publisher INTEGER, shared INTEGER, expires REAL);
        CREATE TABLE IF NOT EXISTS campus_notices(id TEXT PRIMARY KEY, site TEXT, issuer TEXT, kind TEXT,
            roles TEXT, wording TEXT, issued REAL, expires REAL);
        CREATE TABLE IF NOT EXISTS campus_requests(id TEXT PRIMARY KEY, site TEXT, actor TEXT, receipt TEXT,
            role TEXT, service TEXT, recipient TEXT, team TEXT, message TEXT, place TEXT, created REAL,
            status TEXT, owner TEXT, responder TEXT, reply TEXT, updated REAL, fallback TEXT);
        CREATE INDEX IF NOT EXISTS campus_queue ON campus_requests(site,team,status,updated);
        CREATE TABLE IF NOT EXISTS campus_editors(actor TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS campus_duty(actor TEXT PRIMARY KEY, until REAL);
        CREATE TABLE IF NOT EXISTS campus_rolls(id TEXT PRIMARY KEY, site TEXT, group_id TEXT,
            name TEXT, created REAL, closed REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS campus_open_roll ON campus_rolls(site,group_id) WHERE closed IS NULL;
        CREATE TABLE IF NOT EXISTS campus_marks(roll TEXT, student TEXT, name TEXT, state TEXT,
            actor TEXT, receiver TEXT, revision INTEGER, PRIMARY KEY(roll,student));
    """)

    if "assistance" not in {row[1] for row in db.execute("PRAGMA table_info(campus_marks)")}:
        db.execute("ALTER TABLE campus_marks ADD COLUMN assistance INTEGER NOT NULL DEFAULT 0")


def string(value, limit=160, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValueError("A required text field is missing or too long")
    return value.strip()


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value):
        raise ValueError("Invalid directory identifier")
    return value


def phone(value):
    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9]{3,15}", value):
        raise ValueError("Supply a dialable fallback number")
    return value


def unique(items, allowed=None):
    if (
        not isinstance(items, list)
        or len(set(items)) != len(items)
        or (allowed is not None and set(items) - set(allowed))
    ):
        raise ValueError("Invalid or duplicate assignment")
    return items


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def validate_directory(raw, now):
    site = key(raw["id"])
    until, reviewed = int(raw["valid_until"]), int(raw["reviewed"])
    if not 0 < reviewed <= now < until or until - reviewed > 366 * 86400:
        raise ValueError("Supply a current verification date and expiry within one year")
    data = {
        "id": site,
        "name": string(raw["name"]),
        "verifier": string(raw["verifier"]),
        "reviewed": reviewed,
        "valid_until": until,
        "emergency": phone(raw["emergency"]),
        "drill": raw.get("drill") is True,
        "instructions": string(raw["instructions"], 2500),
        "services": [],
        "groups": [],
    }
    for s in raw["services"]:
        roles = unique(s["roles"], ACTIONS)
        if not roles or any(s["action"] not in ACTIONS[r] for r in roles):
            raise ValueError("Service does not match its audience")
        staffed_until = int(s.get("staffed_until", 0))
        if staffed_until and (not s.get("waiting_place") or staffed_until > until):
            raise ValueError(
                "A confirmed staffed place needs a name and expiry within the directory verification period"
            )
        data["services"].append(
            {
                "id": key(s["id"]),
                "name": string(s["name"]),
                "team": key(s["team"]),
                "action": s["action"],
                "roles": roles,
                "hours": string(s["hours"]),
                "accessibility": string(s["accessibility"], 400),
                "fallback": phone(s["fallback"]),
                "mode": s["mode"],
                "instructions": string(s["instructions"], 600),
                "waiting_place": string(s.get("waiting_place", ""), 120, True),
                "staffed_until": staffed_until,
            }
        )
        if s["mode"] not in ("queue", "call"):
            raise ValueError("Use queue or call for the service mode")
    unique([s["id"] for s in data["services"]])
    for g in raw.get("groups", []):
        members = [{"id": key(m["id"]), "name": string(m["name"])} for m in g["members"]]
        if not members:
            raise ValueError("An accountability group needs at least one member")
        unique([m["id"] for m in members])
        data["groups"].append({"id": key(g["id"]), "name": string(g["name"]), "members": members})
    unique([g["id"] for g in data["groups"]])
    return data


def load_directory(store, raw, now):
    data = validate_directory(raw, now)
    store.execute("INSERT OR REPLACE INTO campus_sites VALUES(?,?)", (data["id"], json.dumps(data)))


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True))


def directory(db, site):
    row = db.execute("SELECT directory FROM campus_sites WHERE id=?", (site,)).fetchone()
    if not row:
        raise ValueError("Unknown institution")
    return json.loads(row[0])


def issue(store, site, name, role, teams=(), groups=(), publisher=False, shared=False, days=30, editor=False):
    if role not in ACTIONS or not 1 <= days <= 90:
        raise ValueError("Choose an existing role and an access period of 1–90 days")
    if (teams or groups or publisher or editor) and (shared or role not in ("teacher", "hospital_staff")):
        raise ValueError("Staff privileges require a personal staff identity")
    with store.lock, store.db:
        d = directory(store.db, site)
        unique(list(teams), {s["team"] for s in d["services"]})
        unique(list(groups), {g["id"] for g in d["groups"]})
        aid, secret = uuid.uuid4().hex, secrets.token_urlsafe(32)
        store.db.execute(
            "INSERT INTO campus_access VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                aid,
                site,
                digest(secret),
                string(name),
                role,
                json.dumps(list(teams)),
                json.dumps(list(groups)),
                bool(publisher),
                bool(shared),
                time.time() + days * 86400,
            ),
        )
        if editor:
            store.db.execute("INSERT INTO campus_editors VALUES(?)", (aid,))
        return aid, secret


def authenticate(db, token, now):
    row = db.execute(
        "SELECT * FROM campus_access WHERE secret=? AND expires>?", (digest(token), now)
    ).fetchone()
    if not row:
        raise web.HTTPUnauthorized(reason="Institution access expired or unavailable")
    return row


def snapshot(db, a, d, now, receipt="", known=()):
    roles = [r for r in ROLES if r["id"] == a["role"]]
    teams, groups = json.loads(a["teams"]), json.loads(a["groups_json"])
    site = a["site"]
    notices = [
        {
            "id": n["id"],
            "issuer": n["issuer"],
            "kind": n["kind"],
            "wording": n["wording"],
            "issued": n["issued"],
            "expires": n["expires"],
        }
        for n in db.execute(
            "SELECT * FROM campus_notices WHERE site=? AND expires>? ORDER BY issued DESC", (site, now)
        )
        if a["role"] in json.loads(n["roles"])
    ]
    available_groups = [g for g in d["groups"] if g["id"] in groups]
    rolls = []
    for g in available_groups:
        roll = db.execute(
            "SELECT id,name FROM campus_rolls WHERE site=? AND group_id=? AND closed IS NULL",
            (site, g["id"]),
        ).fetchone()
        people = [
            {"id": p["id"], "name": p["name"]}
            for p in db.execute(
                "SELECT id,name,groups_json FROM campus_access WHERE site=? AND id!=? AND shared=0 AND expires>?",
                (site, a["id"], now),
            )
            if g["id"] in json.loads(p["groups_json"])
        ]
        marks = (
            []
            if not roll
            else [
                dict(m)
                for m in db.execute(
                    "SELECT student,name,state,receiver,revision,assistance FROM campus_marks WHERE roll=? ORDER BY name",
                    (roll["id"],),
                )
            ]
        )
        rolls.append(
            {
                "id": g["id"],
                "name": g["name"],
                "roll": roll["id"] if roll else None,
                "people": people,
                "marks": marks,
            }
        )
    columns = "id,recipient,message,place,created,status,responder,reply,updated,fallback"
    mine = "actor=? AND receipt=?" if a["shared"] else "actor=?"
    params = (a["id"], digest(receipt)) if a["shared"] else (a["id"],)
    history = db.execute(
        f"SELECT {columns} FROM campus_requests WHERE site=? AND {mine} ORDER BY updated DESC LIMIT 50",
        (site, *params),
    )
    queue = []
    if teams:
        slots = ",".join("?" for _ in teams)
        queue = [
            dict(r)
            for r in db.execute(
                f"""SELECT {columns},owner,role FROM campus_requests
            WHERE site=? AND team IN ({slots}) AND (status!='closed' OR updated>?)
            ORDER BY status='closed',created""",
                (site, *teams, now - 86400),
            )
        ]
        for r in queue:
            r["reassignable"] = (
                r["status"] == "accepted"
                and not db.execute(
                    "SELECT 1 FROM campus_access WHERE id=? AND expires>?", (r["owner"], now)
                ).fetchone()
            )
    services = [s.copy() for s in d["services"] if a["role"] in s["roles"]]
    active = [
        json.loads(r[0])
        for r in db.execute(
            """SELECT teams FROM campus_access a
        JOIN campus_duty d ON d.actor=a.id WHERE a.site=? AND a.expires>? AND d.until>?""",
            (site, now, now),
        )
    ]
    for s in services:
        s["routing"] = fingerprint(s)
        s["responders_online"] = sum(s["team"] in available for available in active)
    return {
        "site": {k: v for k, v in d.items() if k not in ("groups", "services")},
        "maintenance": {"revision": fingerprint(d), "services": d["services"]}
        if db.execute("SELECT 1 FROM campus_editors WHERE actor=?", (a["id"],)).fetchone()
        else None,
        "actor": a["id"],
        "role": roles[0],
        "shared": bool(a["shared"]),
        "publisher": bool(a["publisher"]),
        "staff": bool(teams),
        "on_duty": bool(
            db.execute("SELECT 1 FROM campus_duty WHERE actor=? AND until>?", (a["id"], now)).fetchone()
        ),
        "expires": a["expires"],
        "now": now,
        "services": services,
        "notices": notices,
        "incidents": school.visible(db, site, a["role"], now, known),
        "requests": [dict(r) for r in history],
        "queue": queue,
        "groups": rolls,
    }


def mutate(db, a, d, data, now, receipt):
    op, site = data["op"], a["site"]
    if op == "directory":
        if not db.execute("SELECT 1 FROM campus_editors WHERE actor=?", (a["id"],)).fetchone():
            raise web.HTTPForbidden()
        if data.get("revision") != fingerprint(d):
            raise web.HTTPConflict(reason="Directory changed; reopen the current directory before saving")
        days = data["days"]
        if data.get("confirmed") is not True or type(days) is not int or not 1 <= days <= 365:
            raise ValueError("Confirm the review and choose a validity of 1–365 days")
        entries = data["services"]
        if not isinstance(entries, list) or len(entries) != len(d["services"]):
            raise ValueError("Review all directory services")
        edits = {entry["id"]: entry for entry in entries}
        fields = {
            "name",
            "hours",
            "accessibility",
            "fallback",
            "instructions",
            "waiting_place",
            "staffed_until",
        }
        for service in d["services"]:
            edit = edits[service["id"]]
            if set(edit) != fields | {"id"}:
                raise ValueError("Supply the reviewed service fields")
            service.update({field: edit[field] for field in fields})
        d.update(
            emergency=data["emergency"],
            instructions=data["instructions"],
            reviewed=int(now),
            valid_until=int(now) + days * 86400,
            verifier=a["name"],
        )
        d.update(validate_directory(d, now))
        db.execute("UPDATE campus_sites SET directory=? WHERE id=?", (json.dumps(d), site))
    elif op == "duty":
        if not json.loads(a["teams"]) or type(data.get("available")) is not bool:
            raise web.HTTPForbidden()
        db.execute(
            "INSERT OR REPLACE INTO campus_duty VALUES(?,?)",
            (a["id"], now + 45 if data["available"] else 0),
        )
    elif op == "request":
        if set(data) - {"op", "id", "service", "message", "place", "confirmed", "routing"}:
            raise ValueError("Requests accept only the previewed text and meeting point")
        rid = str(uuid.UUID(data["id"]))
        service = next(
            (s for s in d["services"] if s["id"] == data["service"] and a["role"] in s["roles"]), None
        )
        if not service or service["mode"] != "queue" or data.get("confirmed") is not True:
            raise ValueError("Review a service assigned to your role before sending")
        if d["valid_until"] <= now:
            raise ValueError("Directory verification has expired; contact the institution directly")
        msg, place = string(data.get("message", ""), 600, True), string(data.get("place", ""), 120, True)
        if not re.fullmatch(r"[A-Za-z0-9_-]{30,100}", receipt):
            raise ValueError("Missing session receipt")
        old = db.execute("SELECT * FROM campus_requests WHERE id=?", (rid,)).fetchone()
        if old:
            if (
                old["site"],
                old["actor"],
                old["receipt"],
                old["service"],
                old["message"],
                old["place"],
            ) != (site, a["id"], digest(receipt), service["id"], msg, place):
                raise web.HTTPConflict(reason="Use a new request ID")
            return
        if data.get("routing") != fingerprint(service):
            raise web.HTTPConflict(
                reason="Service details changed. Refresh and preview the current recipient."
            )
        db.execute(
            "INSERT INTO campus_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                site,
                a["id"],
                digest(receipt),
                a["role"],
                service["id"],
                service["name"],
                service["team"],
                msg,
                place,
                now,
                "sent",
                "",
                "",
                "",
                now,
                service["fallback"],
            ),
        )
    elif op in ("accept", "close", "reply"):
        r = db.execute("SELECT * FROM campus_requests WHERE site=? AND id=?", (site, data["id"])).fetchone()
        if not r or r["team"] not in json.loads(a["teams"]):
            raise web.HTTPForbidden()
        reply = string(data.get("reply", ""), 400, True)
        abandoned = (
            r["status"] == "accepted"
            and not db.execute(
                "SELECT 1 FROM campus_access WHERE id=? AND expires>?", (r["owner"], now)
            ).fetchone()
        )
        if op == "accept" and (r["status"] == "sent" or abandoned):
            db.execute(
                "UPDATE campus_requests SET status='accepted',owner=?,responder=?,reply=?,updated=? WHERE id=?",
                (a["id"], a["name"], reply, now, r["id"]),
            )
        elif r["owner"] != a["id"]:
            raise web.HTTPConflict(reason="Another responder owns this request")
        elif op in ("reply", "close") and r["status"] == "accepted":
            db.execute(
                "UPDATE campus_requests SET status=?,reply=?,updated=? WHERE id=?",
                ("closed" if op == "close" else "accepted", reply or r["reply"], now, r["id"]),
            )
        elif op == "reply" or (op == "accept" and r["status"] != "accepted"):
            raise web.HTTPConflict(reason="Request is closed")
    elif op == "school_incident":
        if not a["publisher"] or a["role"] != "teacher":
            raise web.HTTPForbidden()
        school.publish(db, site, d["drill"], data["bulletin"], "school office", a["name"], now)
    elif op == "notice":
        if not a["publisher"]:
            raise web.HTTPForbidden()
        roles = unique(data["roles"], ACTIONS)
        kind = data["kind"]
        if set(roles) & school.SCHOOL_ROLES and kind in ("All clear", "Emergency"):
            raise ValueError("Publish a linked school incident for a school emergency or all-clear")
        minutes = data["minutes"]
        if (
            not roles
            or kind not in ("Notice", "Emergency", "All clear", "Drill", "Reunification")
            or type(minutes) is not int
            or not 1 <= minutes <= 1440
        ):
            raise ValueError("Choose a notice type, audience and expiry")
        nid = str(uuid.UUID(data["id"]))
        wording = data["wording"]
        string(wording, 2000)
        old = db.execute("SELECT * FROM campus_notices WHERE id=?", (nid,)).fetchone()
        if old:
            if (old["site"], old["issuer"], old["wording"], old["kind"], old["roles"]) != (
                site,
                a["name"],
                wording,
                kind,
                json.dumps(roles),
            ):
                raise web.HTTPConflict()
            return
        db.execute(
            "INSERT INTO campus_notices VALUES(?,?,?,?,?,?,?,?)",
            (nid, site, a["name"], kind, json.dumps(roles), wording, now, now + minutes * 60),
        )
    elif op in ("open_roll", "mark", "close_roll"):
        group = next(
            (g for g in d["groups"] if g["id"] == data["group"] and g["id"] in json.loads(a["groups_json"])),
            None,
        )
        if not group:
            raise web.HTTPForbidden()
        roll = db.execute(
            "SELECT id FROM campus_rolls WHERE site=? AND group_id=? AND closed IS NULL",
            (site, group["id"]),
        ).fetchone()
        if op == "open_roll":
            if not roll:
                rid = str(uuid.uuid4())
                db.execute(
                    "INSERT INTO campus_rolls VALUES(?,?,?,?,?,NULL)",
                    (rid, site, group["id"], group["name"], now),
                )
                db.executemany(
                    "INSERT INTO campus_marks(roll,student,name,state,actor,receiver,revision) VALUES(?,?,?,?,?,?,?)",
                    [(rid, m["id"], m["name"], "unchecked", "", "", 0) for m in group["members"]],
                )
            return
        if not roll or roll["id"] != data["roll"]:
            raise web.HTTPConflict(reason="This roll call is no longer active")
        if op == "close_roll":
            if db.execute(
                "SELECT 1 FROM campus_marks WHERE roll=? AND (state NOT IN ('present','confirmed') OR assistance=1)",
                (roll["id"],),
            ).fetchone():
                raise ValueError("Resolve outstanding observations before closing the roll call")
            db.execute("UPDATE campus_rolls SET closed=? WHERE id=?", (now, roll["id"]))
            return
        m = db.execute(
            "SELECT * FROM campus_marks WHERE roll=? AND student=?", (roll["id"], data["student"])
        ).fetchone()
        if m and data["state"] in ("needs_assistance", "assistance_resolved"):
            flag = int(data["state"] == "needs_assistance")
            if type(data["revision"]) is not int:
                raise ValueError("Supply the current observation revision")
            if data["revision"] != m["revision"]:
                if data["revision"] + 1 == m["revision"] and m["assistance"] == flag:
                    return
                raise web.HTTPConflict(reason="Review the updated observation")
            db.execute(
                "UPDATE campus_marks SET assistance=?,revision=revision+1 WHERE roll=? AND student=?",
                (flag, roll["id"], m["student"]),
            )
            return
        state, receiver = data["state"], ""
        if not m or state not in ("present", "unaccounted", "handoff", "confirmed"):
            raise ValueError("Invalid roll-call observation")
        expected_receiver = (
            a["id"] if state == "confirmed" else data.get("receiver", "") if state == "handoff" else ""
        )
        if (
            type(data["revision"]) is int
            and m["revision"] == data["revision"] + 1
            and (m["actor"], m["state"], m["receiver"]) == (a["id"], state, expected_receiver)
        ):
            return
        if type(data["revision"]) is not int or data["revision"] != m["revision"]:
            raise web.HTTPConflict(reason="The observation changed; review its current state")
        if state == "handoff":
            receiver = data["receiver"]
            other = db.execute(
                "SELECT groups_json FROM campus_access WHERE id=? AND site=? AND expires>?",
                (receiver, site, now),
            ).fetchone()
            if not other or receiver == a["id"] or group["id"] not in json.loads(other[0]):
                raise ValueError("Choose another authorized adult")
        if state == "confirmed":
            if m["state"] != "handoff" or m["receiver"] != a["id"] or m["actor"] == a["id"]:
                raise web.HTTPForbidden()
            receiver = a["id"]
        db.execute(
            "UPDATE campus_marks SET state=?,receiver=?,actor=?,revision=revision+1 WHERE roll=? AND student=?",
            (state, receiver, a["id"], roll["id"], m["student"]),
        )
    else:
        raise ValueError("Unknown institution action")


def routes(store):
    async def asset(request):
        name = ASSETS[request.path.removeprefix("/campus/")]
        path = ROOT / "campus_portal" / name
        return web.Response(
            body=path.read_bytes(),
            content_type={".js": "application/javascript", ".css": "text/css", ".html": "text/html"}[
                path.suffix
            ],
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Robots-Tag": "noindex, nofollow",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def api(request):
        token = request.headers.get("Authorization", "")
        if not token.startswith("Bearer ") or len(token) > 180:
            raise web.HTTPUnauthorized()
        if request.content_length is not None and request.content_length > 96 * 1024:
            raise web.HTTPRequestEntityTooLarge(max_size=96 * 1024, actual_size=request.content_length)
        if request.method == "POST" and request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        body = await request.json() if request.method == "POST" else None
        if request.method == "POST" and not isinstance(body, dict):
            raise web.HTTPBadRequest(reason="Expected an action object")
        receipt = request.headers.get("X-Campus-Session", "")
        now = time.time()
        try:
            with store.lock, store.db:
                db = store.db
                db.execute(
                    "BEGIN IMMEDIATE"
                    if body is not None or request.headers.get("X-Campus-On-Duty") == "1"
                    else "BEGIN"
                )
                a = authenticate(db, token[7:], now)
                d = directory(db, a["site"])
                if body is not None:
                    mutate(db, a, d, body, now, receipt)
                if request.headers.get("X-Campus-On-Duty") == "1" and json.loads(a["teams"]):
                    db.execute(
                        "UPDATE campus_duty SET until=? WHERE actor=? AND until>?", (now + 45, a["id"], now)
                    )
                known = tuple(filter(None, request.headers.get("X-School-Active", "").split(",")))
                if len(known) > 64 or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", k) for k in known):
                    raise ValueError("Invalid school incident references")
                value = snapshot(db, a, d, now, receipt, known)
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            return web.json_response({"error": str(exc)}, status=400, headers={"Cache-Control": "no-store"})
        return web.json_response(
            value, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        )

    return [
        *(web.get("/campus/" + path, asset) for path in ASSETS),
        web.post("/campus/district-alerts", school.webhook(store)),
        web.get("/campus/api", api),
        web.post("/campus/api", api),
    ]


def prune(store, now):
    with store.lock, store.db:
        db = store.db
        db.execute("DELETE FROM campus_notices WHERE expires<=?", (now,))
        db.execute("DELETE FROM campus_requests WHERE updated<?", (now - 30 * 86400,))
        db.execute(
            "DELETE FROM campus_marks WHERE roll IN (SELECT id FROM campus_rolls WHERE closed<?)",
            (now - 7 * 86400,),
        )
        db.execute("DELETE FROM campus_rolls WHERE closed<?", (now - 7 * 86400,))
        db.execute("DELETE FROM campus_access WHERE expires<=?", (now,))
        db.execute("DELETE FROM campus_duty WHERE until<=?", (now,))
        db.execute("DELETE FROM campus_editors WHERE actor NOT IN (SELECT id FROM campus_access)")


def arguments(sub):
    p = sub.add_parser("campus-config", help="import an institution-reviewed directory JSON")
    p.add_argument("file", type=Path)
    p = sub.add_parser("campus-access", help="issue an institution-only access link")
    p.add_argument("site")
    p.add_argument("role", choices=list(ACTIONS))
    p.add_argument("name")
    p.add_argument("--team", action="append", default=[])
    p.add_argument("--group", action="append", default=[])
    p.add_argument(
        "--directory-editor",
        action="store_true",
        help="review and maintain operating contacts and instructions",
    )
    p.add_argument("--publisher", action="store_true")
    p.add_argument("--shared", action="store_true")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--host")
    p = sub.add_parser("campus-feed", help="issue or rotate a school district webhook credential")
    p.add_argument("site")
    p.add_argument("--name", default="District notification system")
    p.add_argument("--revoke", action="store_true")
    p = sub.add_parser("campus-revoke", help="revoke an institution access ID")
    p.add_argument("id")


def cli(args, store, cfg):
    from companion import identity

    with store.lock, store.db:
        setup(store.db)
    if args.cmd == "campus-config":
        load_directory(store, json.loads(args.file.read_text()), time.time())
        print("Directory imported.")
    elif args.cmd == "campus-feed":
        with store.lock, store.db:
            if args.revoke:
                store.db.execute("DELETE FROM school_feed WHERE site=?", (args.site,))
                print("District feed disabled.")
            else:
                print(school.provision(store.db, args.site, args.name))
    elif args.cmd == "campus-revoke":
        store.execute("DELETE FROM campus_access WHERE id=?", (args.id,))
        print("Access revoked.")
    else:
        host = args.host or socket.gethostname().split(".")[0] + ".local"
        if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
            raise ValueError("Use an institution hostname")
        aid, secret = issue(
            store,
            args.site,
            args.name,
            args.role,
            args.team,
            args.group,
            args.publisher,
            args.shared,
            args.days,
            args.directory_editor,
        )
        _, pin = identity(store, cfg)
        print("Revocation ID:", aid)
        print(f"https://{host}:{cfg.get('port', 8791)}/campus/#{secret}.{pin}")
