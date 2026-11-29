import asyncio
import json
import ssl
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import campus
from companion import Companion, identity
from drills import institution_drill
from journal import Journal


class InstitutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Journal(Path(tmp.name) / "journal.db")
        self.addCleanup(self.store.close)
        self.service = Companion(self.store, {})
        self.links = institution_drill(self.store, 18721)
        self.phone = self.service.pair("Household", "localhost").split("#")[1].split(".")[0]
        self.client = TestClient(TestServer(self.service.app(lambda: {"household": "example"})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.receipt = uuid.uuid4().hex

    def token(self, who):
        return self.links[who].split("#")[1].split(".")[0]

    def test_institution_browser_certificate_matches_the_native_pin(self):
        combined, expected = identity(self.store)
        cert, marker, private = combined.read_bytes().partition(b"-----BEGIN PRIVATE KEY-----")
        chain = combined.with_suffix(".certificate.pem")
        keyfile = combined.with_suffix(".private.pem")
        chain.write_bytes(cert)
        keyfile.write_bytes(marker + private)
        config = {"tls_certificate": str(chain), "tls_private_key": str(keyfile)}
        path, pin = identity(self.store, config)
        self.assertEqual((path, pin), (chain, expected))
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(path), str(keyfile))
        with self.assertRaises(ValueError):
            identity(self.store, {"tls_certificate": str(chain)})

    async def api(self, who, body=None, *, receipt=None, status=200, heartbeat=False):
        headers = {
            "Authorization": "Bearer " + self.token(who),
            "X-Campus-Session": receipt or self.receipt,
            "X-Campus-On-Duty": "1" if heartbeat else "0",
        }
        if body is None:
            result = await self.client.get("/campus/api", headers=headers)
        else:
            result = await self.client.post("/campus/api", json=body, headers=headers)
        self.assertEqual(result.status, status, await result.text())
        if status == 200:
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            return await result.json()

    def request(self, service="escort"):
        raw = json.loads(
            self.store.rows("SELECT directory FROM campus_sites WHERE id='harbor'")[0]["directory"]
        )
        routing = campus.fingerprint(next(s for s in raw["services"] if s["id"] == service))
        return {
            "op": "request",
            "id": str(uuid.uuid4()),
            "service": service,
            "routing": routing,
            "message": "Please meet me",
            "place": "Reception",
            "confirmed": True,
        }

    def bulletin(self, revision=1, phase="emergency"):
        now = int(time.time())
        return {
            "incident": "fictional-school",
            "revision": revision,
            "phase": phase,
            "issued": now,
            "review_at": now + 60,
            "drill": True,
            "wording": "Follow the practice announcement.",
            "audiences": {
                "elementary": "Listen to your practice teacher.",
                "family": "Wait for the practice pickup notice.",
            },
        }

    async def test_guard_school_report_is_local_and_cannot_publish(self):
        from guardian import Guardian

        guard = Guardian({})
        for question in ("I heard shots at school", "There is gunfire on campus"):
            reply = await guard.respond({"question": question})
            self.assertTrue(reply["available"])
            self.assertIn("911", reply["text"])
        ordinary = await guard.respond({"question": "Are flu shots available at school?"})
        self.assertFalse(ordinary["available"])
        self.assertEqual((await self.api("family"))["incidents"], [])

    async def test_district_feed_retries_privacy_and_explicit_resolution(self):
        from school_incidents import provision, visible

        with self.store.lock, self.store.db:
            secret = provision(self.store.db, "harbor", "Practice district")

        async def post(b, credential=secret, status=200):
            r = await self.client.post(
                "/campus/district-alerts", json=b, headers={"Authorization": "Bearer " + credential}
            )
            self.assertEqual(r.status, status, await r.text())

        first = self.bulletin()
        await post(first, self.phone, 401)
        await post(first, self.token("responder"), 401)
        await post(dict(first, drill=False), status=400)
        await post(self.bulletin(2, "update"), status=409)
        await post(first)
        await post(first)
        await post(dict(first, wording="Changed"), status=409)
        student = (await self.api("elementary"))["incidents"][0]
        self.assertEqual(student["wording"], first["audiences"]["elementary"])
        self.assertNotIn(first["audiences"]["family"], str(student))
        self.assertEqual((await self.api("patient"))["incidents"], [])
        await self.api(
            "responder", {"op": "school_incident", "bulletin": self.bulletin(2, "all_clear")}, status=409
        )
        campus.prune(self.store, first["review_at"] + 1)
        self.assertTrue((await self.api("teacher"))["incidents"][0]["active"])
        await post(self.bulletin(2, "reunification"))
        self.assertTrue((await self.api("family"))["incidents"][0]["active"])
        cleared = self.bulletin(3, "all_clear")
        await post(cleared)
        await post(first)
        await post(self.bulletin(4, "update"), status=409)
        await post(self.bulletin(4, "reunification"))
        after = first["issued"] + 30 * 86400
        with self.store.lock:
            self.assertEqual(
                visible(self.store.db, "another-school", "family", after, [first["incident"]]), []
            )
            resumed = visible(self.store.db, "harbor", "family", after, [first["incident"]])[0]
            self.assertFalse(resumed["active"])
            self.assertEqual(resumed["clear_wording"], cleared["audiences"]["family"])
        with self.store.lock, self.store.db:
            rotated = provision(self.store.db, "harbor", "Practice district")
        await post(self.bulletin(5, "reunification"), status=401)
        await post(self.bulletin(5, "reunification"), rotated)

    async def test_school_office_roles_and_assistance_independent_of_presence(self):
        cmd = {"op": "school_incident", "bulletin": self.bulletin()}
        await self.api("elementary", cmd, status=403)
        await self.api("teacher", cmd, status=403)
        await self.api("responder", cmd)
        self.assertEqual((await self.api("family"))["groups"], [])
        group = (await self.api("responder", {"op": "open_roll", "group": "class_b"}))["groups"][0]
        m = group["marks"][0]
        base = {
            "op": "mark",
            "group": group["id"],
            "roll": group["roll"],
            "student": m["student"],
            "revision": 0,
        }
        payload = dict(base, state="needs_assistance")
        await self.api("responder", payload)
        replay = (await self.api("responder", payload))["groups"][0]["marks"][0]
        self.assertEqual((replay["state"], replay["revision"], replay["assistance"]), ("unchecked", 1, 1))
        observed = (await self.api("responder", dict(base, state="present", revision=1)))["groups"][0][
            "marks"
        ][0]
        self.assertEqual((observed["state"], observed["assistance"]), ("present", 1))
        await self.api("family", payload, status=403)
        await self.api("responder", dict(base, state="assistance_resolved", revision=2))

    async def test_all_roles_directory_modes_and_separate_authentication(self):
        for role in campus.ACTIONS:
            state = await self.api(role)
            self.assertEqual(state["role"]["id"], role)
            self.assertEqual({s["action"] for s in state["services"]}, campus.ACTIONS[role])
            self.assertNotIn("groups", state["site"])
        self.assertEqual((await self.client.get("/campus/api")).status, 401)
        self.assertEqual(
            (await self.client.get("/campus/api", headers={"Authorization": "Bearer " + self.phone})).status,
            401,
        )
        for path in ("/v1/state", "/status.json", "/ws"):
            self.assertEqual(
                (
                    await self.client.get(path, headers={"Authorization": "Bearer " + self.token("patient")})
                ).status,
                401,
            )
        for asset in ("", "portal.js", "portal.css"):
            self.assertEqual((await self.client.get("/campus/" + asset)).status, 200)
        await self.api("patient", self.request("clinical"), status=400)
        await self.api("elementary", self.request("bedside"), status=400)
        with self.assertRaises(ValueError):
            campus.issue(self.store, "harbor", "Kiosk", "teacher", teams=["school"], shared=True)
        with self.assertRaises(ValueError):
            campus.issue(self.store, "harbor", "Pupil", "middle", publisher=True)

    async def test_receipt_preview_ownership_team_races_and_recovery(self):
        await self.api("responder", {"op": "duty", "available": True})
        self.assertEqual(
            next(x for x in (await self.api("college"))["services"] if x["id"] == "escort")[
                "responders_online"
            ],
            1,
        )
        body = self.request()
        await self.api("college", dict(body, confirmed=False), status=400)
        state = await self.api("college", body)
        self.assertEqual(state["requests"][0]["status"], "sent")
        self.assertEqual(len((await self.api("college", body))["requests"]), 1)
        self.assertEqual((await self.api("high"))["requests"], [])
        self.assertEqual((await self.api("nurse"))["queue"], [])
        _, token = campus.issue(self.store, "harbor", "Relief staff", "teacher", teams=["escort"])
        self.links["relief"] = "https://localhost/#" + token + ".unused"
        cmd = {"op": "accept", "id": body["id"], "reply": "Meet at reception."}
        await self.api("nurse", cmd, status=403)
        outcomes = await asyncio.gather(
            *(
                self.client.post(
                    "/campus/api", json=cmd, headers={"Authorization": "Bearer " + self.token(w)}
                )
                for w in ("responder", "relief")
            )
        )
        self.assertEqual(sorted(r.status for r in outcomes), [200, 409])
        mine = (await self.api("college"))["requests"][0]
        self.assertEqual(mine["status"], "accepted")
        self.assertEqual(mine["reply"], cmd["reply"])
        owner, other = (
            ("responder", "relief") if mine["responder"] == "Morgan Reed" else ("relief", "responder")
        )
        await self.api(other, dict(cmd, op="close"), status=409)
        self.store.execute("DELETE FROM campus_access WHERE secret=?", (campus.digest(self.token(owner)),))
        self.assertTrue((await self.api(other))["queue"][0]["reassignable"])
        await self.api(other, cmd)
        await self.api(other, dict(cmd, op="close", reply="Completed"))
        self.assertEqual((await self.api("college"))["requests"][0]["status"], "closed")
        await self.api(owner, status=401)

    async def test_shared_device_tenant_and_notice_isolation(self):
        body = self.request("pickup")
        self.assertEqual(len((await self.api("kiosk", body))["requests"]), 1)
        self.assertEqual((await self.api("kiosk", receipt=uuid.uuid4().hex))["requests"], [])
        self.assertEqual((await self.api("elementary"))["requests"], [])
        notice = {
            "op": "notice",
            "id": str(uuid.uuid4()),
            "roles": ["elementary"],
            "wording": "Use the announced reception desk.",
            "kind": "Reunification",
            "minutes": 15,
        }
        await self.api("teacher", notice, status=403)
        await self.api("responder", notice)
        self.assertEqual((await self.api("kiosk"))["notices"][0]["wording"], notice["wording"])
        self.assertEqual((await self.api("college"))["notices"], [])
        other = json.loads(self.store.rows("SELECT directory FROM campus_sites")[0]["directory"])
        other["id"] = "other"
        campus.load_directory(self.store, other, time.time())
        _, tok = campus.issue(self.store, "other", "Other campus", "teacher", teams=["school"])
        self.links["other"] = "https://localhost/#" + tok + ".unused"
        self.assertEqual((await self.api("other"))["queue"], [])
        await self.api("other", {"op": "accept", "id": body["id"]}, status=403)
        campus.prune(self.store, time.time() + 3600)
        self.assertFalse((await self.api("kiosk"))["notices"])

    async def test_independent_handoff_conflicts_and_roll_closure(self):
        group = "class_b"
        start = {"op": "open_roll", "group": group}
        await self.api("elementary", start, status=403)
        state = await self.api("responder", start)
        g = state["groups"][0]
        nurse = (await self.api("nurse"))["actor"]
        mark = {
            "op": "mark",
            "group": group,
            "roll": g["roll"],
            "student": "pupil_a",
            "revision": 0,
            "state": "handoff",
            "receiver": nurse,
        }
        await self.api("responder", mark)
        await self.api("responder", mark)
        await self.api("responder", dict(mark, state="confirmed", revision=1), status=403)
        await self.api("nurse", dict(mark, state="confirmed", revision=1))
        await self.api("responder", dict(mark, state="present"), status=409)
        close = {"op": "close_roll", "group": group, "roll": g["roll"]}
        await self.api("responder", close, status=400)
        await self.api("responder", dict(mark, student="pupil_b", state="present"))
        state = await self.api("responder", close)
        self.assertIsNone(state["groups"][0]["roll"])
        self.assertEqual((await self.api("college"))["groups"], [])

    async def test_scoped_directory_review_invalidates_old_previews(self):
        regular = await self.api("college")
        self.assertIsNone(regular["maintenance"])
        editor = await self.api("responder")
        before = self.request()
        admin = editor["maintenance"]
        keys = {
            "id",
            "name",
            "hours",
            "accessibility",
            "fallback",
            "instructions",
            "waiting_place",
            "staffed_until",
        }
        entries = [{k: v for k, v in item.items() if k in keys} for item in admin["services"]]
        next(s for s in entries if s["id"] == "escort")["name"] = "Evening reception"
        body = {
            "op": "directory",
            "revision": admin["revision"],
            "confirmed": True,
            "days": 7,
            "emergency": "911",
            "instructions": "Use the posted directions.",
            "services": entries,
        }
        await self.api("college", body, status=403)
        after = await self.api("responder", body)
        self.assertEqual(after["site"]["verifier"], "Morgan Reed")
        await self.api("responder", body, status=409)
        await self.api("college", before, status=409)
        self.assertEqual(
            (await self.api("college", self.request()))["requests"][0]["recipient"], "Evening reception"
        )

    async def test_directory_expiry_duty_expiry_and_household_privacy(self):
        body = self.request()
        await self.api("college", body)
        await self.api("responder", {"op": "duty", "available": True})
        self.store.execute("UPDATE campus_duty SET until=0")
        self.assertFalse((await self.api("responder", heartbeat=True))["on_duty"])
        d = json.loads(self.store.rows("SELECT directory FROM campus_sites")[0]["directory"])
        d["valid_until"] = time.time() - 1
        self.store.execute("UPDATE campus_sites SET directory=?", (json.dumps(d),))
        await self.api("college", self.request(), status=400)
        for path in ("/v1/state", "/status.json"):
            r = await self.client.get(path, headers={"Authorization": "Bearer " + self.phone})
            self.assertNotIn(body["message"], await r.text())
            self.assertNotIn("Alex Example", await r.text())
