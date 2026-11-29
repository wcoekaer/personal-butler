import asyncio
import json
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer
from companion import Companion
from journal import Journal
from hud import remote_snapshot
from operations import snapshot as local_status
import phone_portal
import sensor_alerts
import trip_pings


class SensorAlerts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Journal(Path(root.name) / "test.db")
        self.addCleanup(self.store.close)
        self.sms = AsyncMock()
        self.sms.send.return_value = []
        self.service = Companion(self.store, {"trusted_contacts": {"Sample": "+15555550123"}}, self.sms)
        self.phone, self.headers = self.pair("One")
        self.now = time.time()
        self.plan = str(uuid.uuid4())
        self.data = {
            "id": str(uuid.uuid4()),
            "kind": "drop",
            "action": "detect",
            "peak": 4.3,
            "observed": self.now,
            "plan": self.plan,
        }
        self.client = TestClient(TestServer(self.service.app(lambda: {"v": 1})))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def pair(self, name, read=False):
        token = self.service.pair(name, "localhost", read).split("#")[1].split(".")[0]
        return self.store.rows("SELECT id FROM phones WHERE name=?", (name,))[0]["id"], {
            "Authorization": "Bearer " + token
        }

    def arm(self, keys=("motion", "sound", "manual")):
        self.service.plan(
            self.phone,
            dict(
                id=self.plan,
                action="start",
                authorized=True,
                contact="Sample",
                due=self.now + 1800,
                red_after=600,
                sensors=list(keys),
            ),
            self.now,
        )

    def emit(self, **changes):
        return sensor_alerts.event(self.service, self.phone, {**self.data, **changes}, self.now)

    async def test_trip_recipient_switch_keeps_receipts_and_invalidates_old_drafts(self):
        self.arm()
        self.emit()
        self.service.contacts["Alternate"] = "+15555550124"
        change = dict(id=self.plan, action="recipient", contact="Alternate", revision=0, authorized=True)
        other, _ = self.pair("Other phone")
        with self.assertRaises(ValueError):
            self.service.plan(other, change, self.now)
        self.service.plan(self.phone, change, self.now)
        self.service.plan(self.phone, change, self.now)
        with self.assertRaises(ValueError):
            self.service.plan(self.phone, dict(change, contact=""), self.now)
        receipt = sensor_alerts.receipts(self.store, self.phone)[0]
        self.assertEqual((receipt["contact"], receipt["status"]), ("Sample", "cancelled"))
        with self.assertRaises(ValueError):
            self.emit(id=str(uuid.uuid4()))
        self.emit(id=str(uuid.uuid4()), revision=1)
        await sensor_alerts.dispatch(self.service, self.now + 31)
        self.assertEqual(self.sms.send.call_args.args[0], ["+15555550124"])
        await self.service.due(self.now + 2401)
        self.assertEqual(self.sms.send.await_count, 2)
        self.assertEqual(self.sms.send.call_args.args[0], ["+15555550124"])

    async def test_muted_trip_can_extend_resume_or_expire_without_submission(self):
        self.arm()
        change = dict(id=self.plan, action="recipient", contact="", revision=0, authorized=True)
        self.service.plan(self.phone, change, self.now)
        self.service.plan(self.phone, dict(id=self.plan, action="extend", due=self.now + 2400), self.now)
        self.assertEqual(self.service.plans(self.phone)[0]["status"], "muted")
        with self.assertRaises(ValueError):
            self.emit(id=str(uuid.uuid4()), revision=1)
        self.service.plan(self.phone, dict(change, revision=1, contact="Sample"), self.now)
        self.assertEqual(self.service.plans(self.phone)[0]["status"], "armed")
        self.service.plan(self.phone, dict(change, revision=2), self.now)
        await self.service.due(self.now + 3001)
        self.assertEqual(self.service.plans(self.phone)[0]["status"], "expired")
        self.sms.send.assert_not_called()

    async def test_contact_clock_retry_and_concurrent_workers(self):
        self.arm()
        received = self.emit()
        self.assertEqual(self.emit(), received)
        self.assertEqual(received["due"], self.now + 30)
        await sensor_alerts.dispatch(self.service, self.now + 29)
        self.sms.send.assert_not_called()
        await asyncio.gather(*(sensor_alerts.dispatch(self.service, self.now + 30) for _ in range(2)))
        self.sms.send.assert_awaited_once()
        self.assertIn("4.3 g", self.sms.send.call_args.args[1])
        self.assertEqual(self.emit(action="cancel")["status"], "submitted")
        self.assertEqual(
            local_status(self.store)["sensor_alerts"][0]["label"],
            "Drop-like motion followed by a phone impact",
        )

    async def test_manual_and_sounds_use_same_remote_flow(self):
        self.arm()
        for kind in ("glass", "bang", "voice", "other_sound", "visual"):
            self.emit(id=str(uuid.uuid4()), kind=kind, action="notify")
        await sensor_alerts.dispatch(self.service, self.now)
        self.assertEqual(self.sms.send.await_count, 5)
        self.assertEqual(
            {r["kind"] for r in sensor_alerts.receipts(self.store, self.phone)},
            {"glass", "bang", "voice", "other_sound", "visual"},
        )

    async def test_cancel_lost_reply_finish_and_stale(self):
        self.arm()
        self.assertEqual(self.emit(action="cancel")["status"], "cancelled")
        self.assertEqual(self.emit()["status"], "cancelled")
        self.emit(id=str(uuid.uuid4()), kind="voice")
        self.service.plan(self.phone, dict(id=self.plan, action="finish"), self.now + 10)
        await sensor_alerts.dispatch(self.service, self.now + 35)
        self.sms.send.assert_not_called()
        with self.assertRaises(ValueError):
            self.emit(id=str(uuid.uuid4()), kind="visual")

    async def test_revoked_swapped_recipient_and_dispatch_failure(self):
        self.arm()
        self.emit(action="notify")
        self.service.contacts["Sample"] = "+15555550124"
        await sensor_alerts.dispatch(self.service, self.now)
        self.sms.send.assert_not_called()
        self.assertEqual(self.emit()["status"], "failed")
        self.service.contacts["Sample"] = "+15555550123"
        self.sms.send.side_effect = TimeoutError()
        self.emit(id=str(uuid.uuid4()), kind="glass", action="notify")
        await sensor_alerts.dispatch(self.service, self.now)
        await sensor_alerts.dispatch(self.service, self.now + 200)
        self.assertEqual(self.sms.send.await_count, 1)
        self.assertIn("unknown", [r["status"] for r in sensor_alerts.receipts(self.store)])
        self.emit(id=str(uuid.uuid4()), kind="voice")
        self.service.revoke(self.phone)
        await sensor_alerts.dispatch(self.service, self.now + 40)
        self.assertEqual(self.sms.send.await_count, 1)
        self.assertFalse(phone_portal.summary(self.store))

    async def test_authorization_and_isolation(self):
        self.arm(("motion",))
        for changes in [dict(kind="glass"), dict(peak=-1), dict(observed=self.now - 180)]:
            with self.assertRaises(ValueError):
                self.emit(**changes)
        other, headers = self.pair("Two")
        _, read = self.pair("Viewer", True)
        for h, status in [(None, 401), (read, 403), (headers, 400), (self.headers, 200)]:
            r = await self.client.post("/v1/sensor-alert", json=self.data, headers=h)
            self.assertEqual(r.status, status)
        state = await (await self.client.get("/v1/state", headers=headers)).json()
        self.assertEqual(state["sensor_alerts"], [])
        self.assertNotIn(
            "sensor_alerts", await (await self.client.get("/status.json", headers=self.headers)).json()
        )

    async def test_portal_connection_expiration_and_location_scope(self):
        self.arm()
        self.emit()
        ws = await self.client.ws_connect("/ws", headers=self.headers)
        await ws.receive_json()
        await self.client.post(
            "/v1/device-health", headers=self.headers, json=dict(motion="receiving", sound="unavailable")
        )
        self.pair("Offline")
        g = dict(
            id=self.plan,
            action="start",
            place="Private label",
            expires=self.now + 1800,
            mode="trip",
            consent=True,
        )
        ping = dict(
            id=self.plan,
            action="ping",
            lat=37.771,
            lon=-122.41,
            observed=self.now,
            accuracy=12,
            confirmed=True,
        )
        trip_pings.update(self.store, self.phone, g, self.now)
        trip_pings.update(self.store, self.phone, ping, self.now)
        common = {"v": 1}
        result = remote_snapshot(SimpleNamespace(JOURNAL=self.store), {"mobile": {"enabled": True}}, common)
        self.assertNotIn("phones", common)
        card = next(p for p in result["phones"] if p["name"] == "One")
        self.assertTrue(card["connected"])
        self.assertNotIn("ping", card)
        self.assertIn("Microphone unavailable", card["warnings"])
        self.assertNotIn("Private label", str(result))
        self.assertNotIn("+15555550123", str(result))
        self.assertNotIn(self.phone, str(result))
        self.assertNotIn(self.plan, str(result))
        self.assertFalse(next(p for p in result["phones"] if p["name"] == "Offline")["connected"])
        trip_pings.update(self.store, self.phone, dict(id=self.plan, action="stop"), self.now)
        trip_pings.update(self.store, self.phone, dict(g, portal=True), self.now)
        trip_pings.update(self.store, self.phone, ping, self.now)
        card = phone_portal.summary(self.store, self.now + 3)[0]
        self.assertEqual(card["ping"]["accuracy"], 12)
        self.assertIsNotNone(card["ping"]["confirmed"])
        old = phone_portal.summary(self.store, self.now + 1810)[0]
        self.assertFalse(old["connected"])
        self.assertNotIn("ping", old)
        await ws.close()
        await asyncio.sleep(0.02)
        self.assertFalse(phone_portal.summary(self.store)[0]["connected"])
