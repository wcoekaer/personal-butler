import datetime as dt
import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from companion import Companion
from guardian import Guardian, incident_lookup
from journal import Journal


class PersonalSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Journal(Path(temp.name) / "safety.sqlite")
        self.addCleanup(self.store.close)
        self.service = Companion(self.store, {"trusted_contacts": {"Sam": "+15555550123"}}, AsyncMock())
        self.service.sms_client.send.return_value = []
        self.client = TestClient(TestServer(self.service.app(lambda: {"v": 1})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.headers = self.pair("Test")
        self.trip = str(uuid.uuid4())
        self.start = dict(
            action="start",
            id=self.trip,
            mode="trip",
            expires=time.time() + 900,
            consent=True,
            place="Test venue",
        )

    def pair(self, name, read_only=False):
        token = self.service.pair(name, "localhost", read_only=read_only).split("#")[1].split(".")[0]
        return {"Authorization": "Bearer " + token}

    async def send(self, data, headers=None):
        return await self.client.post("/v1/position", json=data, headers=headers or self.headers)

    async def test_trip_requires_consent_and_distinguishes_confirmation(self):
        self.assertEqual((await self.send(dict(self.start, consent=False))).status, 400)
        self.assertEqual((await self.send(self.start)).status, 200)
        ping = dict(action="ping", id=self.trip, lat=37, lon=-122, accuracy=12, observed=time.time())
        self.assertEqual((await self.send(dict(ping, observed=time.time() - 200))).status, 400)
        self.assertIsNone((await (await self.send(ping)).json())["position"]["confirmed"])
        manual = (await (await self.send(dict(ping, confirmed=True))).json())["position"]
        self.assertIsNotNone(manual["confirmed"])
        follow = (await (await self.send(dict(ping, lat=37.1))).json())["position"]
        self.assertEqual(manual["confirmed"], follow["confirmed"])
        self.assertEqual(self.store.rows("SELECT count(*) n FROM trip_pings")[0]["n"], 1)
        other = self.pair("Other")
        self.assertIsNone((await (await self.client.get("/v1/state", headers=other)).json())["position"])
        self.assertEqual((await self.send(ping, other)).status, 400)
        self.assertEqual((await self.send(dict(action="stop", id=self.trip))).status, 200)
        self.assertEqual((await self.send(ping)).status, 400)
        self.assertEqual(self.store.events(0), [])

    async def test_expiry_and_revocation(self):
        await self.send(dict(self.start, mode="manual"))
        ping = dict(action="ping", id=self.trip, lat=37, lon=-122, accuracy=12, observed=time.time())
        self.assertEqual((await self.send(ping)).status, 400)
        self.store.execute("UPDATE trip_pings SET expires=0")
        self.assertEqual((await self.send(dict(ping, confirmed=True))).status, 400)
        await self.send(self.start)
        phone = self.store.rows("SELECT id FROM phones WHERE name='Test'")[0]["id"]
        self.service.revoke(phone)
        self.assertEqual(self.store.rows("SELECT * FROM trip_pings"), [])

    async def test_protected_routes(self):
        viewer = self.pair("Viewer", True)
        for path in ("guard", "research", "incidents-near", "route-weather", "position"):
            self.assertEqual((await self.client.post("/v1/" + path, json={})).status, 401)
            self.assertEqual((await self.client.post("/v1/" + path, json={}, headers=viewer)).status, 403)

    async def test_red_alert_submits_once(self):
        now = time.time()
        self.service.plan(
            "phone", dict(self.start, due=now + 60, authorized=True, contact="Sam", red_after=600), now
        )
        await self.service.due(now + 659)
        self.service.sms_client.send.assert_not_called()
        await self.service.due(now + 660)
        await self.service.due(now + 662)
        self.service.sms_client.send.assert_awaited_once()

    async def test_research_needs_citation_and_photo_is_separate(self):
        agent = Guardian({"model": "offline-test"})
        with patch.object(agent, "_model", new=AsyncMock(return_value=("Unverified place", []))):
            self.assertFalse((await agent.respond({"question": "Test"}, True))["available"])
            self.assertTrue((await agent.respond({"question": "Test"}))["available"])
        with self.assertRaises(ValueError):
            await agent.respond({"question": "Test", "photo": "SGVsbG8="})
        self.assertFalse(
            (await Guardian({"web_search": False}).respond({"question": "Test"}, True))["available"]
        )

    async def test_incident_window_missing_coverage_and_source_delay(self):
        class Response:
            def __init__(self, data):
                self.data = data

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def raise_for_status(self):
                pass

            async def json(self, **kwargs):
                return self.data

        class Session(Response):
            def get(self, url, params):
                if "$where" in params:
                    self.data.append(params)
                    return Response([{"category": "Example", "n": "3"}])
                return Response([{"latest": "2026-11-23T13:00:00"}])

        logs = []
        sample = dict(city="San Francisco", region="CA", country="US", lat=37.771, lon=-122.413)
        with patch("guardian.aiohttp.ClientSession", return_value=Session(logs)):
            report = await incident_lookup(sample, today=dt.date(2026, 11, 24))
            self.assertEqual(report["window"], "2026-10-24 through 2026-11-22")
            self.assertEqual(report["categories"], [{"name": "Example", "count": 3}])
            self.assertIn("count(distinct incident_id)", logs[0]["$select"])
            self.assertFalse((await incident_lookup(sample, today=dt.date(2026, 12, 1)))["available"])
            chicago = dict(sample, city="Chicago", region="IL", lat=41.8, lon=-87.7)
            self.assertEqual(
                (await incident_lookup(chicago, today=dt.date(2026, 11, 24)))["window"],
                "2026-10-18 through 2026-11-16",
            )
        self.assertFalse((await incident_lookup(dict(sample, city="Unknown")))["available"])
