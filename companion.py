"""Device-paired TLS service. Its private records never enter household snapshots or prompts."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import math
import os
import re
import secrets
import socket
import ssl
import tempfile
import time
import uuid

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import pickup_replies
import guardian
import campus
import trip_pings
import sensor_alerts
import phone_portal
import operations
from sms import mask


def identity(store, cfg=None):
    """Keep the cert and key together; concurrent first launches choose one identity."""
    cfg = cfg or {}
    if cfg.get("tls_certificate") or cfg.get("tls_private_key"):
        if not (cfg.get("tls_certificate") and cfg.get("tls_private_key")):
            raise ValueError("Configure both the TLS certificate chain and private key")
        from pathlib import Path
        path = Path(cfg["tls_certificate"]).expanduser()
        cert = x509.load_pem_x509_certificates(path.read_bytes())[0]
        return path, cert.fingerprint(hashes.SHA256()).hex()
    path = store.path.with_name(store.path.name + ".mobile.pem")
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Jarvis Companion")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=3650))
            .sign(key, hashes.SHA256())
        )
        with tempfile.NamedTemporaryFile(dir=path.parent) as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
            f.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            f.flush()
            try:
                os.link(f.name, path)
            except FileExistsError:
                pass
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    return path, cert.fingerprint(hashes.SHA256()).hex()


def digest(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


class Companion:
    def __init__(self, store, cfg, sms_client=None, llm=None, travel=None):
        self.store, self.cfg, self.sms_client = store, cfg, sms_client
        self.guardian = guardian.Guardian(llm)
        self.travel = travel or (lambda: {})
        self.pickup_origin = pickup_replies.origin(cfg)
        self.contacts = cfg.get("trusted_contacts") or {}
        with store.lock, store.db:
            trip_pings.setup(store.db)
            store.db.executescript("""
                CREATE TABLE IF NOT EXISTS escalation_policy(plan TEXT PRIMARY KEY, red_after INTEGER);
                CREATE TABLE IF NOT EXISTS recipient_revision(plan TEXT PRIMARY KEY, revision INTEGER NOT NULL);

                CREATE TABLE IF NOT EXISTS phones(id TEXT PRIMARY KEY, name TEXT, token_hash TEXT UNIQUE, created REAL);
                CREATE TABLE IF NOT EXISTS view_only_phones(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS checkins(id TEXT PRIMARY KEY, phone TEXT, contact TEXT, number TEXT,
                    created REAL, due REAL, status TEXT, updated REAL, receipt TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS phone_plan ON checkins(phone) WHERE status='armed';
                CREATE TRIGGER IF NOT EXISTS forget_recipient AFTER DELETE ON checkins BEGIN
                    DELETE FROM recipient_revision WHERE plan=old.id;
                END;
                CREATE INDEX IF NOT EXISTS checkin_due ON checkins(status,due);
                CREATE TABLE IF NOT EXISTS checkin_history(plan TEXT, at REAL, status TEXT, due REAL);
                CREATE INDEX IF NOT EXISTS checkin_history_id ON checkin_history(plan,at);
                CREATE TRIGGER IF NOT EXISTS checkin_started AFTER INSERT ON checkins BEGIN
                    INSERT INTO checkin_history VALUES(new.id,new.created,new.status,new.due);
                END;
                CREATE TRIGGER IF NOT EXISTS checkin_changed AFTER UPDATE ON checkins
                WHEN old.status != new.status OR old.due != new.due BEGIN
                    INSERT INTO checkin_history VALUES(new.id,new.updated,new.status,new.due);
                END;
                CREATE TRIGGER IF NOT EXISTS checkin_removed AFTER DELETE ON checkins BEGIN
                    DELETE FROM checkin_history WHERE plan=old.id;
                    DELETE FROM escalation_policy WHERE plan=old.id;
                END;
            """)
            sensor_alerts.setup(store.db)
            phone_portal.setup(store.db)
            campus.setup(store.db)
            pickup_replies.setup(store.db)

    def pair(self, name, host, read_only=False):
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", host) or not name.strip():
            raise ValueError("Use a hostname or IPv4 address and a device name")
        _, pin = identity(self.store, self.cfg)
        token = secrets.token_urlsafe(32)
        phone = uuid.uuid4().hex
        with self.store.lock, self.store.db:
            self.store.db.execute(
                "INSERT INTO phones VALUES(?,?,?,?)", (phone, name, digest(token), time.time())
            )
            if read_only:
                self.store.db.execute("INSERT INTO view_only_phones VALUES(?)", (phone,))
        return "https://%s:%d/#%s.%s" % (host, self.cfg.get("port", 8791), token, pin)

    def revoke(self, phone):
        with self.store.lock, self.store.db:
            db = self.store.db
            db.execute("DELETE FROM phone_presence WHERE phone=?", (phone,))
            db.execute("DELETE FROM trip_pings WHERE phone=?", (phone,))
            db.execute(
                "UPDATE sensor_alerts SET status='cancelled',updated=? WHERE phone=? AND status='waiting'",
                (time.time(), phone),
            )
            db.execute("DELETE FROM view_only_phones WHERE id=?", (phone,))
            if not db.execute("DELETE FROM phones WHERE id=?", (phone,)).rowcount:
                raise ValueError("Unknown device ID")
            db.execute(
                "UPDATE checkins SET status='cancelled',updated=? WHERE phone=? AND status IN ('armed','muted')",
                (time.time(), phone),
            )

    def device(self, request):
        method, _, token = request.headers.get("Authorization", "").partition(" ")
        if method == "Bearer" and token:
            rows = self.store.rows("SELECT id FROM phones WHERE token_hash=?", (digest(token),))
            if rows:
                return rows[0]["id"]
        raise web.HTTPUnauthorized()

    def plans(self, phone):
        plans = self.store.rows(
            """SELECT id,contact,created,due,status,updated,COALESCE(revision,0) AS recipient_revision
               FROM checkins LEFT JOIN recipient_revision ON plan=id WHERE phone=? ORDER BY created DESC LIMIT 20""",
            (phone,),
        )
        for plan in plans:
            policy = self.store.rows(
                "SELECT motion,sound,manual FROM sensor_consent WHERE plan=?", (plan["id"],)
            )
            plan["sensors"] = [k for k, v in policy[0].items() if v] if policy else []
            plan["history"] = self.store.rows(
                "SELECT at,status,due FROM checkin_history WHERE plan=? ORDER BY rowid", (plan["id"],)
            )
        return plans

    def plan(self, phone, data, now):
        pid = str(uuid.UUID(data["id"]))
        action = data["action"]
        with self.store.lock, self.store.db:
            db = self.store.db
            # Serialize recipient consent with the timer and sensor workers, including other connections.
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM checkins WHERE phone=? AND id=?", (phone, pid)).fetchone()
            if action == "start" and prior:
                return  # device retries the same authorized plan after losing the response
            if action in ("start", "extend"):
                due = float(data["due"])
                if not math.isfinite(due) or not now + 10 <= due <= now + 86400:
                    raise ValueError("Choose a deadline within the next 24 hours")
            if action == "start":
                grace = data.get("red_after", 300)
                if grace not in (300, 600):
                    raise ValueError("Unsupported overdue interval")
                contact = data["contact"]
                number = self.contacts.get(contact)
                if (
                    not self.sms_client
                    or not re.fullmatch(r"\+[1-9][0-9]{6,14}", str(number))
                    or data.get("authorized") is not True
                ):
                    raise ValueError("Select and authorize an available contact")
                if db.execute(
                    "SELECT 1 FROM checkins WHERE phone=? AND status IN ('armed','sending','muted')", (phone,)
                ).fetchone():
                    raise ValueError("Finish the current check-in first")
                if db.execute("SELECT 1 FROM checkins WHERE id=?", (pid,)).fetchone():
                    raise ValueError("Choose a new plan ID")
                db.execute(
                    "INSERT INTO checkins VALUES(?,?,?,?,?,?,?,?,?)",
                    (pid, phone, contact, number, now, due, "armed", now, secrets.token_hex(4)),
                )
                db.execute("INSERT INTO escalation_policy VALUES(?,?)", (pid, grace))
                sensor_alerts.authorize(db, pid, data.get("sensors"))
            elif not prior:
                raise ValueError("Unknown plan")
            elif action == "recipient":
                contact = data.get("contact")
                revision = data.get("revision")
                if (prior["status"] not in ("armed", "muted") or data.get("authorized") is not True
                    or not isinstance(contact, str) or type(revision) is not int):
                    raise ValueError("Review and authorize the current trip recipient")
                number = self.contacts.get(contact) if contact else ""
                if contact and (not self.sms_client or not re.fullmatch(r"\+[1-9][0-9]{6,14}", str(number))):
                    raise ValueError("Select an available contact")
                current = db.execute("SELECT revision FROM recipient_revision WHERE plan=?", (pid,)).fetchone()
                current = current[0] if current else 0
                if prior["contact"] == contact and number == prior["number"] and revision in (current, current - 1):
                    return
                if current != revision:
                    raise ValueError("The trip recipient changed. Refresh before choosing again.")
                grace = db.execute("SELECT red_after FROM escalation_policy WHERE plan=?", (pid,)).fetchone()
                if contact and now >= prior["due"] + (grace[0] if grace else 300):
                    raise ValueError("The red-alert deadline has passed")
                db.execute("UPDATE sensor_alerts SET status='cancelled',updated=? WHERE plan=? AND status='waiting'", (now, pid))
                db.execute("UPDATE checkins SET contact=?,number=?,status=?,updated=? WHERE id=?",
                           (contact, number, "armed" if contact else "muted", now, pid))
                db.execute("INSERT OR REPLACE INTO recipient_revision VALUES(?,?)", (pid, current + 1))
            elif action == "confirm":
                if prior["status"] not in (
                    "accepted",
                    "unknown",
                    "acknowledged",
                ) or not secrets.compare_digest(
                    str(data.get("code", "")).lower().encode(), prior["receipt"].encode()
                ):
                    raise ValueError("Receipt code does not match an outstanding message")
                db.execute("UPDATE checkins SET status='acknowledged',updated=? WHERE id=?", (now, pid))
            elif action in ("finish", "cancel", "extend"):
                target = {"finish": "finished", "cancel": "cancelled", "extend": prior["status"]}[action]
                if prior["status"] not in ("armed", "muted") and (action == "extend" or prior["status"] != target):
                    raise ValueError("Plan already processed; refresh its receipt")
                db.execute(
                    "UPDATE checkins SET status=?,due=?,updated=? WHERE id=?",
                    (target, due if action == "extend" else prior["due"], now, pid),
                )
            else:
                raise ValueError("Unknown plan action")

    async def due(self, now):
        self.store.execute(
            """UPDATE checkins SET status='expired',updated=? WHERE status='muted'
               AND due+COALESCE((SELECT red_after FROM escalation_policy WHERE plan=checkins.id),300)<=?""",
            (now, now),
        )
        rows = self.store.rows(
            "SELECT * FROM checkins WHERE status='armed' AND due+COALESCE((SELECT red_after FROM escalation_policy WHERE plan=checkins.id),300)<=? ORDER BY due",
            (now,),
        )
        for row in rows:
            # Claim before sending. A crash after submission has an unknown outcome.
            state = "sending"
            if now - row["due"] > 3600:
                state = "expired"
            elif self.contacts.get(row["contact"]) != row["number"] or not self.sms_client:
                state = "failed"
            with self.store.lock, self.store.db:
                claimed = self.store.db.execute(
                    """UPDATE checkins SET status=?,updated=?
                    WHERE id=? AND status='armed' AND due=? AND contact=? AND number=?""",
                    (state, now, row["id"], row["due"], row["contact"], row["number"]),
                ).rowcount
            if not claimed or state != "sending":
                continue
            try:
                errors = await self.sms_client.send(
                    [row["number"]],
                    "A planned Jarvis check-in is overdue. Please contact the person who arranged it. Receipt code "
                    + row["receipt"],
                )
                state = "failed" if errors else "accepted"
            except Exception:
                state = "unknown"
            self.store.execute(
                "UPDATE checkins SET status=?,updated=? WHERE id=?", (state, time.time(), row["id"])
            )

    def app(self, snapshot):
        @web.middleware
        async def guard(request, handler):
            if request.path in ("/campus/", "/campus/portal.js", "/campus/portal.css", "/campus/api", "/campus/district-alerts", "/pickup/", "/pickup/reply.js", "/pickup/reply.css", "/pickup/reply"):
                return await handler(request)
            request["phone"] = self.device(request)
            phone_portal.seen(self.store, request["phone"], time.time())
            request["read_only"] = bool(
                self.store.rows("SELECT 1 FROM view_only_phones WHERE id=?", (request["phone"],))
            )
            if request.method == "POST" and request["read_only"]:
                raise web.HTTPForbidden()
            try:
                response = await handler(request)
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                return web.json_response({"error": str(exc)}, status=400)
            response.headers["Cache-Control"] = "no-store"
            return response

        async def status(request):
            return web.json_response(snapshot())

        async def live(request):
            ws = web.WebSocketResponse(heartbeat=15)
            await ws.prepare(request)
            stream_id = uuid.uuid4().hex
            self.store.execute(
                "UPDATE phone_presence SET stream=? WHERE phone=?", (stream_id, request["phone"])
            )
            try:
                while not ws.closed:
                    if not self.store.rows("SELECT 1 FROM phones WHERE id=?", (request["phone"],)):
                        break
                    await ws.send_json(snapshot())
                    try:
                        msg = await ws.receive(timeout=5)
                        if msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED, web.WSMsgType.ERROR):
                            break
                    except asyncio.TimeoutError:
                        pass
            finally:
                self.store.execute(
                    "UPDATE phone_presence SET stream=NULL WHERE phone=? AND stream=?",
                    (request["phone"], stream_id),
                )
                await ws.close()
            return ws

        def private_state(phone, read_only):
            store = self.store
            return {
                "read_only": read_only,
                "travel": self.travel(),
                "position": trip_pings.latest(store, phone),
                "portal_capable": True,
                "sensor_capable": True,
                "recipient_capable": True,
                "pickup_replies": bool(self.pickup_origin) and not read_only,
                "sensor_alerts": sensor_alerts.receipts(store, phone),
                "plans": self.plans(phone),
                "contacts": [
                    {"name": k, "masked": mask(str(v))}
                    for k, v in self.contacts.items()
                    if not read_only and self.sms_client and re.fullmatch(r"\+[1-9][0-9]{6,14}", str(v))
                ],
                "conditions": [
                    {"key": k, "name": v["name"], "status": v.get("status", "unknown")}
                    for k, v in store.entries("condition:").items()
                    if v.get("status") in ("active", "clearing")
                ],
                "announcements": [
                    {"id": r["id"], "name": r["name"], "at": r["at"]} for r in store.announcements(limit=10)
                ],
                "commands": store.rows(
                    "SELECT id,action,status,error FROM commands WHERE id LIKE ? ORDER BY at DESC LIMIT 8",
                    (phone + ".%",),
                ),
            }

        async def state(request):
            return web.json_response(private_state(request["phone"], request["read_only"]))

        async def plan(request):
            self.plan(request["phone"], await request.json(), time.time())
            return await state(request)

        async def command(request):
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError("Expected a command object")
            cid = request["phone"] + "." + str(uuid.UUID(data["id"]))
            if data.get("action") == "lockdown":
                raise ValueError("Lockdown is not available from phones")
            if not self.store.rows("SELECT 1 FROM commands WHERE id=?", (cid,)):
                operations.enqueue(self.store, data["action"], data.get("data", {}), cid)
            return await state(request)

        async def advice(request):
            data = await request.json()
            return web.json_response(await self.guardian.respond(data, request.path.endswith("research")))

        async def nearby(request):
            return web.json_response(await guardian.incident_lookup(await request.json()))

        async def weather(request):
            return web.json_response(await guardian.route_weather(await request.json()))

        async def position(request):
            trip_pings.update(self.store, request["phone"], await request.json(), time.time())
            return web.json_response({"position": trip_pings.latest(self.store, request["phone"])})

        async def health(request):
            phone_portal.health(self.store, request["phone"], await request.json(), time.time())
            return web.json_response({"received": True})

        async def sensor(request):
            result = sensor_alerts.event(self, request["phone"], await request.json(), time.time())
            return web.json_response(result)

        app = web.Application(middlewares=[guard], client_max_size=1_500_000)
        app.add_routes(campus.routes(self.store))
        app.add_routes(pickup_replies.routes(self, self.pickup_origin))
        app.add_routes(
            [
                web.post("/v1/device-health", health),
                web.post("/v1/sensor-alert", sensor),
                web.post("/v1/guard", advice),
                web.post("/v1/research", advice),
                web.post("/v1/incidents-near", nearby),
                web.post("/v1/route-weather", weather),
                web.post("/v1/position", position),
                web.get("/status.json", status),
                web.get("/ws", live),
                web.get("/v1/state", state),
                web.post("/v1/check-in", plan),
                web.post("/v1/command", command),
            ]
        )
        return app

    async def serve(self, snapshot):
        path, _ = identity(self.store, self.cfg)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        keyfile = self.cfg.get("tls_private_key")
        tls.load_cert_chain(str(path), os.path.expanduser(keyfile) if keyfile else None)
        runner = web.AppRunner(self.app(snapshot), access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(
                runner, self.cfg.get("bind", "0.0.0.0"), int(self.cfg.get("port", 8791)), ssl_context=tls
            ).start()
            self.store.execute(
                "UPDATE checkins SET status='unknown',updated=? WHERE status='sending'", (time.time(),)
            )
            self.store.execute(
                "UPDATE sensor_alerts SET status='unknown',updated=? WHERE status='sending'", (time.time(),)
            )
            self.store.execute("UPDATE phone_presence SET stream=NULL")
            last_pruned = 0
            while True:
                await asyncio.gather(self.due(time.time()), sensor_alerts.dispatch(self, time.time()))
                self.store.execute("DELETE FROM trip_pings WHERE expires<=?", (time.time(),))
                if time.time() - last_pruned > 86400:
                    last_pruned = time.time()
                    campus.prune(self.store, last_pruned)
                    self.store.execute("DELETE FROM pickup_proposals WHERE expires<?", (last_pruned - 86400,))
                    self.store.execute(
                        "DELETE FROM checkins WHERE status!='armed' AND updated<?",
                        (last_pruned - 30 * 86400,),
                    )
                await asyncio.sleep(3)
        finally:
            await runner.cleanup()


def cli(args, store, cfg):
    service = Companion(store, cfg)
    if args.cmd == "mobile-pair":
        print(
            service.pair(
                args.name, args.host or socket.gethostname().split(".")[0] + ".local", args.read_only
            )
        )
    elif args.cmd == "mobile-position":
        import json

        print(json.dumps(trip_pings.latest(store, args.id), indent=2))
    elif args.cmd == "mobile-revoke":
        service.revoke(args.id)
    else:
        for row in store.rows("SELECT id,name FROM phones ORDER BY created"):
            print(row["id"], row["name"])
