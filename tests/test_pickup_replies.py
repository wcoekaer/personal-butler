import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

from companion import Companion
from guardian import Guardian
from journal import Journal


class PickupReplies(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Journal(Path(folder.name) / "synthetic.sqlite")
        self.addCleanup(self.store.close)
        self.service = Companion(self.store, {"pickup_reply_origin": "https://practice.example"})
        self.client = TestClient(TestServer(self.service.app(lambda: {})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.owner = self.pair()
        self.visit = str(uuid.uuid4())
        self.secret = uuid.uuid4().hex + uuid.uuid4().hex
        self.until = time.time() + 7200

    def pair(self, read_only=False):
        key = (
            self.service.pair("Practice phone", "localhost", read_only=read_only).split("#")[1].split(".")[0]
        )
        return {"Authorization": "Bearer " + key}

    async def manage(self, action="offer", revision=1, key=None, headers=None):
        return await self.client.post(
            "/v1/pickup",
            headers=headers or self.owner,
            json=dict(
                visit=self.visit, revision=revision, key=key or self.secret, action=action, until=self.until
            ),
        )

    async def accept(self, key):
        return await self.client.post("/pickup/reply", headers={"Authorization": "Bearer " + key})

    async def test_agreement_is_explicit_idempotent_and_private(self):
        initial = await (await self.manage()).json()
        self.assertEqual(initial["url"], "https://practice.example/pickup/#" + self.secret)
        self.assertEqual((await self.client.get("/pickup/")).status, 200)
        self.assertEqual((await self.client.get("/pickup/reply.js")).status, 200)
        self.assertEqual((await self.manage("status", headers=self.pair())).status, 200)
        self.assertEqual(
            (await (await self.manage("status", headers=self.pair())).json())["status"], "unavailable"
        )
        self.assertEqual((await (await self.manage("status")).json())["status"], "waiting")
        self.assertEqual((await self.accept(self.secret)).status, 204)
        receipt = await (await self.manage("status")).json()
        self.assertEqual(receipt["status"], "confirmed")
        self.assertEqual((await self.accept(self.secret)).status, 204)
        self.assertEqual(await (await self.manage()).json(), receipt)
        self.assertNotIn(self.secret, str(self.store.rows("SELECT * FROM pickup_proposals")))
        self.assertEqual((await self.manage(headers=self.pair(True))).status, 403)
        self.assertEqual((await self.manage(headers={"Authorization": "Bearer " + self.secret})).status, 401)

    async def test_supersession_expiration_withdrawal_and_revocation(self):
        self.assertEqual((await self.manage()).status, 200)
        self.assertEqual((await (await self.manage()).json())["status"], "waiting")
        new = uuid.uuid4().hex + uuid.uuid4().hex
        self.assertEqual((await self.manage(revision=2, key=new)).status, 200)
        self.assertEqual((await self.accept(self.secret)).status, 410)
        self.assertEqual((await self.manage()).status, 409)
        await self.manage("withdraw", revision=1)
        self.assertEqual((await (await self.manage("status", revision=2)).json())["status"], "waiting")
        await self.manage("withdraw", revision=3)
        self.assertEqual((await self.manage(revision=3, key=new)).status, 409)
        self.assertEqual((await self.accept(new)).status, 410)
        self.assertEqual((await self.manage(revision=4)).status, 200)
        self.store.execute("UPDATE pickup_proposals SET expires=?", (time.time() - 1,))
        self.assertEqual((await self.accept(self.secret)).status, 410)
        self.assertEqual((await (await self.manage("status", revision=4)).json())["status"], "expired")
        await self.manage(revision=5)
        phone = self.store.rows("SELECT id FROM phones")[0]["id"]
        self.service.revoke(phone)
        self.assertEqual((await self.accept(self.secret)).status, 410)

    async def test_offline_mac_guard_change_and_one_step(self):
        guard = Guardian({})
        for question, expected in (
            ("The lobby where my ride was meeting me closed.", "agree"),
            ("I need an accessible exit.", "reception"),
            ("I feel overwhelmed", "stay with me"),
        ):
            reply = await guard.respond({"question": question})
            self.assertTrue(reply["local"])
            self.assertIn(expected, reply["text"])

    async def test_visit_guidance_survives_a_provider_outage(self):
        guard = Guardian({"provider": "fixture"})
        guard._model = AsyncMock(side_effect=TimeoutError)
        answer = await guard.respond({"question": "My pickup moved.", "response_style": "one_step"})
        self.assertTrue(answer["local"])
        self.assertIn("exact new pickup point", answer["text"])
        urgent = await guard.respond({"question": "I need help now.", "response_style": "one_step"})
        self.assertIn("emergency number", urgent["text"])
