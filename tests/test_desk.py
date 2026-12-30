"""What can be asked of Jarvis, and the hidden console (desk.py, hud.py)."""
import asyncio
import datetime as dt
import json
import socket
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import aiohttp

import desk
import hud
import jarvis
import reconstruct
from journal import Journal
from tap import TAP


class Sms:
    enabled = True

    def __init__(self):
        self.sent, self.forwarded = [], []

    def forward(self, *a, **k):
        self.forwarded.append(a)

    async def deliver(self, body, name):
        self.sent.append(body)


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.journal = Journal(self.dir / "journal.sqlite3")
        self.cfg = {"assistant_name": "Hearth", "homepods": ["Den"], "playback": {}, "llm": {}, "sms": {}, "alerts": [
            {"name": "gate", "kind": "detection", "types": ["person"], "cameras": ["Gate"], "messages": ["Someone at the gate."], "cooldown_minutes": 5},
            {"name": "late", "kind": "detection", "types": ["person"], "cameras": ["Yard"], "hours": {"from": "00:00", "to": "00:00"}, "messages": ["x"]}],
            "context_file": str(self.dir / "context.json"), "gatekeeper": {"enabled": True, "countdown_seconds": 0, "check_seconds": 0}}
        self.reply = '{"answer": "All quiet.", "lines": []}'
        for name, value in {"JOURNAL": self.journal, "QUIET": None, "SHOTS": None, "MQTT": None, "DESK": None, "ask_json": lambda *a, **k: self.reply}.items():
            patch = mock.patch.object(jarvis, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for target, value in ((hud, {"build_status": lambda j, cfg, now=None: {"security": self.security}}), (reconstruct, {"NETWORK_LOG": self.dir / "network.sqlite3"})):
            for name, v in value.items():
                patch = mock.patch.object(target, name, v)
                patch.start()
                self.addCleanup(patch.stop)
        self.security = {"locks": [{"name": "Front Door", "state": "locked"}], "open": []}
        TAP.lines.clear()

    def make(self):
        alerter = jarvis.Alerter(self.cfg)
        alerter.sms, self.spoken = Sms(), []

        async def speak(text, homepods, volume, aid=None, legacy=None, once=False):
            self.spoken.append(text)
        alerter._speak = speak
        alerter.prewarm = lambda: asyncio.sleep(0)
        alerter.desk = jarvis.DESK = desk.Desk(jarvis, self.cfg, alerter)
        return alerter


class Asking(Base):
    async def test_a_question(self):
        d = await self.make().desk.ask("  What happened at 2 pm? ")
        self.assertEqual((d["text"], d["rows"]), ("All quiet.", []))
        self.assertIn("Ask me something", (await jarvis.DESK.ask(""))["text"])

    async def test_where_am_i(self):
        self.cfg["known"] = {"enabled": True, "people": [{"name": "Sam", "phones": ["02:00:00:00:00:01"]}]}
        the, asked = self.make().desk, []
        the.ask_model = lambda prompt: asked.append(prompt) or '{"answer": "Probably in the den.", "lines": []}'
        the.known.on_clients([{"mac": "02:00:00:00:00:01", "ap_mac": "ap2"}], the.known.clock(), {"ap2": "Den AP"})
        self.assertEqual((await the.ask("Where am I?"))["text"], "Probably in the den.")
        self.assertIn("Sam's phone is on the Wi-Fi access point Den AP", asked[0])

    async def test_a_question_about_the_agents_goes_to_pandemonium(self):
        the = self.make().desk
        the.link = types.SimpleNamespace(enabled=True, needs=lambda: asyncio.sleep(0, ("Nothing needs you.", None)))
        for q in ("What needs me?", "do my agents need anything", "which sessions are waiting for me?", "does Codex want something?"):
            self.assertEqual((await the.ask(q))["text"], "Nothing needs you.", q)
        self.assertEqual((await the.ask("What happened with the gate at 2 pm?"))["text"], "All quiet.")

    def test_how_things_are(self):
        text = desk.state_text({"security": {"locks": [{"name": "Front Door", "state": "locked"}], "open": ["Shed"]}, "energy": {"soc": 80, "solar_kw": 2, "house_kw": 1},
                                "airspace": {"drones": [{"model": "Mini", "recent": True}, {"model": "Old", "recent": False}]}}, True)
        for part in ("lockdown", "Front Door locked", "Shed", "80%", "Mini"):
            self.assertIn(part, text)
        self.assertNotIn("Old", text)
        desk.state_text({})


class LookingAhead(Base):
    def test_old_calendar_data_is_no_calendar_data(self):
        async def run():
            the = self.make().desk
            for minutes, n in ((1, 1), (45, 0)):
                at = dt.datetime.now().astimezone() - dt.timedelta(minutes=minutes)
                (self.dir / "context.json").write_text(json.dumps({"generated": at.isoformat(), "events": [{}]}))
                self.assertEqual(len(the.context().get("events") or []), n)
            self.journal.event({"kind": "package_today", "text": "a box"})
            self.assertEqual(the.packages(dt.datetime.now()), 1)
            self.assertEqual(await the.look_ahead(), {"why": "switched off"})
        asyncio.run(run())


class Alerts(Base):
    async def drain(self, alerter, *events):
        task = asyncio.ensure_future(alerter.run())
        await asyncio.sleep(0.01)
        for ev in events:
            alerter.submit(ev)
        await asyncio.sleep(0.1)
        task.cancel()

    async def test_it_says_why_it_kept_something_back(self):
        person = {"kind": "detection", "types": ["person"], "camera_name": "Gate", "camera": "1"}
        await self.drain(self.make(), person, person, dict(person, camera_name="Yard", camera="2"), dict(person, types=["animal"]), {"kind": "odd", "text": "?"})
        held = [x["why"] for x in TAP.recent() if x["k"] == "hold"]
        self.assertEqual(self.spoken, ["Someone at the gate."])
        self.assertEqual(held[0], "said 0 minutes ago")
        self.assertIn("late: only from 00:00 to 00:00", held[1])
        self.assertIn("gate: only for person", held[2])
        self.assertEqual(held[3], "no rule asks for this")

    async def test_a_door_that_opens_during_a_lockdown_is_said_at_once(self):
        alerter = self.make()
        self.journal.put("lockdown", {"on": True})
        opened = {"kind": "homekit", "accessory": "Front Door", "room": "Hall", "characteristic": "Contact Sensor State", "text": "open"}
        await self.drain(alerter, opened, opened)
        self.assertEqual(self.spoken, ["Front Door was just opened during the lockdown."])

    async def test_the_lockdown_from_the_command_line(self):
        alerter = self.make()
        self.journal.put("runtime", {"at": __import__("time").time()})
        await jarvis.process_command({"id": "1", "at": __import__("time").time(), "action": "lockdown", "data": {"on": True}}, alerter)
        await alerter.desk.gate.task
        self.assertTrue(alerter.desk.gate.on)
        self.assertIn("can't reach the home broker", self.spoken[-1])


class Console(Base):
    async def serve(self, token):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.make()
        self.cfg["hud"] = {"enabled": True, "bind": "127.0.0.1", "port": port}
        env = mock.patch.dict("os.environ", {"HUD_TOKEN": token})
        env.start()
        self.addCleanup(env.stop)
        for name, value in {"write_status_file": lambda s: None, "prepare_music": lambda c: None}.items():
            patch = mock.patch.object(hud, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        task = asyncio.ensure_future(hud.serve(jarvis, self.cfg))
        self.addAsyncCleanup(asyncio.gather, task, return_exceptions=True)
        self.addCleanup(task.cancel)
        for _ in range(100):
            try:
                (await asyncio.open_connection("127.0.0.1", port))[1].close()
                break
            except OSError:
                await asyncio.sleep(0.02)
        self.stop = task.cancel
        return "http://127.0.0.1:%d" % port

    async def test_only_with_the_token(self):
        url = await self.serve("secret")
        async with aiohttp.ClientSession() as s:
            for path in ("/ask?q=hi", "/ask?q=hi&token=wrong", "/pi", "/pi?token=wrong"):
                self.assertEqual((await s.get(url + path)).status, 401, path)
            r = await s.get(url + "/ask?q=what+happened+today&token=secret")
            self.assertEqual((r.status, await r.text()), (200, "All quiet."))
            async with s.ws_connect(url + "/pi?token=secret") as ws:
                self.assertIn("gate", (await ws.receive_json(timeout=5))["rules"])
                TAP.add("hear", "a/topic", "1")
                TAP.add("hold", "gate", "a car", "no rule asks for this")
                got = []
                while len(got) < 2:
                    got += (await ws.receive_json(timeout=5)).get("lines", [])
                self.assertEqual([x["k"] for x in got], ["hear", "hold"])
                await ws.send_str("nonsense")
                await ws.send_json({"ask": "what happened today"})
                self.assertEqual((await ws.receive_json(timeout=5))["answer"]["text"], "All quiet.")
            await asyncio.sleep(0.05)
        self.assertEqual(TAP.listeners, [])
        self.stop()

    async def test_without_a_token_on_the_display_there_is_no_console(self):
        url = await self.serve("")
        async with aiohttp.ClientSession() as s:
            self.assertEqual((await s.get(url + "/")).status, 200)
            for path in ("/ask?q=hi", "/pi", "/ask?q=hi&token="):
                self.assertEqual((await s.get(url + path)).status, 401)
        self.stop()


if __name__ == "__main__":
    unittest.main()
