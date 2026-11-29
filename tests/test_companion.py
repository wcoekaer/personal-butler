import asyncio
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from companion import Companion, identity
from drills import replay
from journal import Journal


class CompanionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Journal(Path(temp.name) / "journal.sqlite")
        self.addCleanup(self.store.close)
        self.service = Companion(self.store, {"trusted_contacts": {"Sam": "+15555550123"}}, object())
        self.url = self.service.pair("My phone", "localhost")
        self.token = self.url.split("#")[1].split(".")[0]
        self.headers = {"Authorization": "Bearer " + self.token}
        self.client = TestClient(TestServer(self.service.app(lambda: {"v": 1})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_permissions_privacy_and_cancel(self):
        self.assertEqual((await self.client.get("/status.json")).status, 401)
        pid = str(uuid.uuid4())
        data = dict(action="start", id=pid, due=time.time() + 90, contact="Sam", authorized=True)

        async def send(d, headers=None):
            return await self.client.post("/v1/check-in", json=d, headers=headers or self.headers)

        self.assertEqual((await send(dict(data, authorized=False))).status, 400)
        for _ in range(2):
            self.assertEqual((await send(data)).status, 200)
        data["action"] = "cancel"
        other = self.service.pair("Other phone", "localhost").split("#")[1].split(".")[0]
        self.assertEqual((await send(data, {"Authorization": "Bearer " + other})).status, 400)
        self.assertEqual((await (await send(data)).json())["plans"][0]["status"], "cancelled")
        self.assertFalse(self.store.events(0))
        did = self.store.rows("SELECT id FROM phones WHERE name='My phone'")[0]["id"]
        self.service.revoke(did)
        self.assertEqual((await self.client.get("/v1/state", headers=self.headers)).status, 401)

    async def test_drill(self):
        result = await replay()
        self.assertTrue(result["incident"]["resolved"])
        self.assertEqual(result["observations_in_timeline"], 2)
        self.assertEqual(result["checkin_outcome"], "failed")
        self.assertEqual(result["sms_submissions"], 1)

    async def test_stream_and_pin(self):
        self.assertEqual(identity(self.store)[1], self.url.split(".")[-1])
        ws = await self.client.ws_connect("/ws", headers=self.headers)
        self.assertEqual(await ws.receive_json(), {"v": 1})
        await ws.close()

    async def test_deadline_ownership_and_receipt_audit(self):
        class Accept:
            def __init__(self):
                self.calls = []

            async def send(self, numbers, body):
                self.calls.append((numbers, body))
                await asyncio.sleep(0)
                return []

        client = Accept()
        self.service.sms_client = client
        now = time.time()
        pid = str(uuid.uuid4())
        phone = "phone"
        data = dict(id=pid, action="start", due=now + 60, contact="Sam", authorized=True)
        self.service.plan(phone, data, now)
        self.service.plan(phone, dict(id=pid, action="extend", due=now + 120), now + 30)
        await self.service.due(now + 365)
        self.assertFalse(client.calls)
        await asyncio.gather(self.service.due(now + 420), self.service.due(now + 420))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(self.service.plans(phone)[0]["status"], "accepted")
        code = client.calls[0][1].split()[-1]
        self.service.plan(phone, dict(action="confirm", id=pid, code=code), now + 430)
        plan = self.service.plans(phone)[0]
        self.assertEqual(plan["status"], "acknowledged")
        self.assertEqual(
            [e["status"] for e in plan["history"]],
            ["armed", "armed", "sending", "accepted", "acknowledged"],
        )
        self.assertNotIn(code, str(plan))
        self.assertFalse(self.store.events(0))

    async def test_stale_service_and_changed_contact(self):
        now = time.time()
        for age, expected in ((3900, "expired"), (361, "failed")):
            pid = str(uuid.uuid4())
            self.service.contacts["Sam"] = "+15555550123"
            self.service.plan(
                "A", dict(id=pid, action="start", due=now + 60, contact="Sam", authorized=True), now
            )
            self.service.contacts["Sam"] = "+15555550199"
            await self.service.due(now + age)
            row = next(p for p in self.service.plans("A") if p["id"] == pid)
            self.assertEqual(row["status"], expected)

    async def test_retried_device_command_runs_once(self):
        self.store.health("daemon", "ok")
        cid = str(uuid.uuid4())
        cmd = {"action": "quiet", "id": cid, "data": {"on": True}}
        for _ in range(2):
            reply = await self.client.post("/v1/command", json=cmd, headers=self.headers)
            self.assertEqual(reply.status, 200)
            self.assertEqual(len((await reply.json())["commands"]), 1)
        self.assertEqual(len(self.store.pending_commands()), 1)
        reply = await self.client.post(
            "/v1/command", json=dict(cmd, id=str(uuid.uuid4()), action="invalid"), headers=self.headers
        )
        self.assertEqual(reply.status, 400)

    async def test_offline_sensor_with_empty_observations(self):
        from types import SimpleNamespace
        import protection

        now = time.time()
        self.store.health("airspace", "ok", now=now - 45)
        self.store.health("airspace", "error", now=now)
        j = SimpleNamespace(JOURNAL=self.store, AIRSPACE=SimpleNamespace(sensor_state="online"))
        rows = protection.coverage(j, {}, now)["airspace"]
        self.assertEqual(rows, [{"name": "Remote ID", "state": "offline", "at": now - 45}])

    async def test_viewer_can_read_without_contacts_or_controls(self):
        token = self.service.pair("Reader", "localhost", read_only=True).split("#")[1].split(".")[0]
        headers = {"Authorization": "Bearer " + token}
        result = await self.client.get("/v1/state", headers=headers)
        state = await result.json()
        self.assertTrue(state["read_only"])
        self.assertEqual(state["contacts"], [])
        for path in ("/v1/command", "/v1/check-in"):
            self.assertEqual((await self.client.post(path, json={}, headers=headers)).status, 403)
