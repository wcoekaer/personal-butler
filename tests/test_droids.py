"""The droids display (droids/): reading both robots, the snapshot, the upload and the page. All readings are made up."""

import asyncio
import base64
import gzip
import hashlib
import json
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

from droids import service

PAGE = service.PAGE.read_text()


def r1(turn=10.0, **more):
    return dict({"v": 1, "age": 20, "tick": 600000, "mode": 1, "angle": [turn] * 26, "torque": [0.5] * 26, "heat": [30] * 26, "fault": [0] * 26,
                 "tilt": [1, 2, 3], "accel": [0, 0, 9.8], "battery": {"charge": 60, "health": 99, "cycles": 5, "voltage": [36000, 0, 0], "current": -2000, "heat": [20, 21, 22, 23, 0]}}, **more)


def crx(now, joints=(0, 10, 20, 30, 40, 50), **more):
    return dict({"now": now, "host": "192.0.2.7", "pose": {"at": now - 0.1, "data": {"joints": list(joints), "world": [1, 2, 3, 4, 5, 6], "frame": 0, "tool": 1}},
                 "gripper": {"at": now, "host": "192.0.2.8", "data": {"width": 50, "force": 4, "busy": False, "grip": False, "status": 0}},
                 "signals": {"at": now, "data": [["DIN", 81, True, "Part here"], ["DIN", 82, False, ""], ["SO", 7, True, "TP enabled"]]},
                 "alarms": {"at": now, "data": []}, "history": {"at": 1, "data": [{"date": "01-JAN-26 10:00:00", "name": "HOST-222 DHCP: server 192.0.2.1", "detail": "x"}]},
                 "dcs": {"at": 1, "data": {"collaborative": "ENABLE", "speed": 250.0, "force": 150.0, "signature": "424242424"}}, "version": {"at": 1, "data": {"edition": "V9"}},
                 "arm": {"active": False}, "joint": {"active": False, "reach": {"1": {"low": -10, "high": 10, "below": None, "above": "too close"}},
                                                     "objects": [{"name": "cube", "x": 1, "y": 2, "width": 5, "thick": 5, "tall": 5, "seen": 99, "by": "x"}]}}, **more)


class Base(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.board = service.Board({"assistant_name": "Hearth", "droids": {"r1": {"name": "Rob"}, "arm": {"name": "Arm"}}}, clock=lambda: self.now, memory=None)

    def news(self):
        return [e["text"] for e in self.board.events]


class Humanoid(Base):
    def test_a_reading_becomes_the_snapshot(self):
        self.assertTrue(self.board.r1.take(r1()))
        s = self.board.status()["r1"]
        self.assertTrue(s["live"])
        self.assertEqual((s["battery"]["charge"], s["battery"]["watts"], s["uptime"], len(s["heat"])), (60, 72, 600, 26))
        self.assertEqual(len(s["limits"]), 26)
        self.assertEqual(len(self.board.status()["frames"]["r1"][0]), 1 + 26 + 2)

    def test_old_or_broken_answers_are_refused(self):
        self.assertFalse(self.board.r1.take(r1(age=5000)))
        self.assertFalse(self.board.r1.take({"v": 1, "waiting": True}))
        for bad in (dict(angle=[1] * 25), dict(angle=[float("nan")] * 26), dict(tilt=[1, 2, 9999])):
            with self.assertRaises(ValueError):
                self.board.r1.take(r1(**bad))
        self.assertFalse(self.board.r1.live())

    def test_moves_and_silence_are_news(self):
        for i in range(12):
            self.board.r1.take(r1(10 + 2 * i))
            self.board.tick()
            self.now += 0.5
        self.assertTrue(self.board.r1.moving())
        self.assertAlmostEqual(self.board.r1.speed, 4, places=1)
        for _ in range(12):
            self.board.r1.take(r1(32))
            self.board.tick()
            self.now += 0.5
        self.assertFalse(self.board.r1.moving())
        self.now += 60
        self.board.tick()
        self.assertEqual(self.news(), ["Rob is on", "Rob moved for 5 s", "Rob no longer answers"])

    def test_a_flickering_reading_is_no_move(self):
        for i in range(10):
            self.board.r1.take(r1(10 + 0.1 * (i % 2)))
            self.now += 0.2
        self.assertFalse(self.board.r1.moving())

    def test_the_battery_says_how_long_it_lasts(self):
        for i in range(20):
            r = r1()
            r["battery"]["charge"] = 60 - i
            self.board.r1.take(r)
            self.board.tick()
            self.now += 60
        self.now -= 60
        self.assertEqual(self.board.left(), 41)
        self.assertIn("Rob's battery is at 50%", self.news())


class Arm(Base):
    def test_a_reading_becomes_the_snapshot_without_addresses_or_the_signature(self):
        self.board.arm.take(crx(self.now))
        text = json.dumps(self.board.status())
        for private in ("192.0.2", "424242424", "signature", "host"):
            self.assertNotIn(private, text)
        s = self.board.status()["arm"]
        self.assertEqual(s["past"], [["01-JAN-26 10:00:00", "HOST-222 DHCP"]])
        self.assertEqual((s["signals"][0]["on"], s["signals"][0]["label"], s["control"]), ("10", {"0": "Part here"}, "Teach pendant"))
        self.assertEqual((s["grip"]["width"], s["world"][2], s["reach"][0]), (50, 3, [-10, 10, None, "too close"]))
        self.assertNotIn("by", s["things"][0])

    def test_an_alarm_and_a_grip_are_news(self):
        self.board.arm.take(crx(self.now))
        self.now += 1
        s = crx(self.now, alarms={"at": self.now, "data": [{"name": "SRVO-001 Stop"}]})
        s["gripper"]["data"]["grip"] = True
        self.board.arm.take(s)
        self.assertEqual(self.news(), ["Arm: SRVO-001 Stop", "Arm took hold of something"])

    def test_an_old_pose_is_not_live(self):
        s = crx(self.now)
        s["pose"]["at"] = self.now - 100
        self.board.arm.take(s)
        self.assertFalse(self.board.arm.live())


class Snapshot(Base):
    def test_poses_travel_with_their_time(self):
        for i in range(5):
            self.board.r1.take(r1(i, age=0))
            self.now += 0.2
        f = self.board.frames(0.7)
        self.assertEqual([round(p[0], 1) for p in f["r1"]], [-0.6, -0.4, -0.2])
        self.now += 100
        self.assertEqual(len(self.board.frames(0.7)["r1"]), 1)

    def test_links_only_lead_to_displays_that_are_on(self):
        remote = lambda name: {"enabled": True, "host": "h", "path": "/srv/" + name}
        self.board.cfg = {"hud": {"enabled": True, "remote": remote("house")}, "minions": {"enabled": True, "port": 9}, "netwatch": {"enabled": False}}
        self.board.own = {"remote": remote("droids")}
        self.assertEqual(self.board.links(), [{"name": "House", "port": 8790, "path": "../house/"}, {"name": "Minions", "port": 9, "path": None}])

    def test_the_last_reading_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            make = lambda: service.Board({"droids": {}}, clock=lambda: self.now, memory=Path(d) / "droids.json")
            one = make()
            one.r1.take(r1(33))
            one.tick()
            one.remember()
            self.now += 3600
            two = make()
            self.assertFalse(two.status()["r1"]["live"])
            self.assertEqual(two.status()["frames"]["r1"][0][1], 33)
            self.assertIn(60, two.status()["trace"]["charge"])

    def test_a_restart_of_the_service_is_no_news_about_the_robot(self):
        with tempfile.TemporaryDirectory() as d:
            make = lambda: service.Board({"droids": {}}, clock=lambda: self.now, memory=Path(d) / "droids.json")
            for away, news in ((20, 1), (3600, 2)):         # back at once, and back after an hour
                one = make()
                one.r1.take(r1())
                one.tick()
                one.remember()
                self.now += away
                two = make()
                two.tick()
                two.r1.take(r1())
                two.tick()
                self.assertEqual([e["text"] for e in two.events], ["R1 is on"] * news)


def jpeg(n=0, size=2000):
    return b"\xff\xd8" + bytes([n]) * size + b"\xff\xd9"


class Sight(Base):
    def setUp(self):
        super().setUp()
        self.eye = service.Eye({"camera": ["x"]}, clock=lambda: self.now)

    def see(self, picture, at=None):
        self.eye.take({"v": 1, "size": len(picture)}, picture, self.now if at is None else at)

    def test_a_picture_is_live_and_then_old(self):
        self.assertEqual(self.eye.status(), {"state": "wait"})
        self.see(jpeg())
        self.assertEqual((self.eye.now(), self.eye.status()), (jpeg(), {"state": "ok", "at": self.now}))
        self.now += service.SIGHT_OLD_S + 0.1
        self.assertEqual((self.eye.now(), self.eye.status()), (None, {"state": "none"}))

    def test_a_camera_that_repeats_itself_is_not_live(self):
        for _ in range(8):
            self.see(jpeg(1))
            self.now += 1
        self.assertEqual((self.eye.now(), self.eye.status()["state"]), (None, "none"))
        self.see(jpeg(2))
        self.assertEqual(self.eye.status()["state"], "ok")

    def test_a_greeting_takes_the_picture_away(self):
        self.see(jpeg())
        self.eye.take({"v": 1, "size": 0, "why": "busy"}, b"", self.now)
        self.assertEqual((self.eye.now(), self.eye.status()), (None, {"state": "busy"}))
        self.eye.take({"v": 1, "size": 0, "why": "<script>"}, b"", self.now)
        self.assertEqual(self.eye.status(), {"state": "none"})

    def test_one_missed_picture_does_not_blank_the_page(self):
        self.see(jpeg())
        self.now += 1
        self.eye.take({"v": 1, "size": 0, "why": "none"}, b"", self.now)
        self.assertEqual((self.eye.now(), self.eye.status()["state"]), (jpeg(), "ok"))
        self.now += service.SIGHT_OLD_S
        self.assertEqual((self.eye.now(), self.eye.status()), (None, {"state": "none"}))

    def test_the_picture_leaves_the_house_only_for_a_remote_viewer(self):
        class Far:
            read_at, shown = 0.0, []

            async def show(self, picture):
                self.shown.append(picture)

            async def push(self, status):
                pass

            async def say(self, line):
                pass

            def close(self):
                pass

        async def go(read_at):
            self.board.remote = far = Far()
            far.shown, far.read_at = [], read_at
            self.board.own["watched_seconds"] = 0.01
            task = asyncio.ensure_future(service.publish_remote(self.board))
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return set(far.shown)
        self.board.eye = self.eye
        self.board.r1.take(r1())
        self.board.local_clients.add("somebody at home")
        self.see(jpeg())
        self.assertTrue(self.board.looking())
        self.assertEqual(asyncio.run(go(0.0)), {None})
        self.assertEqual(asyncio.run(go(self.now - 5)), {jpeg()})

    def test_anything_but_a_picture_is_refused(self):
        for bad in (b"hello", b"\xff\xd8 cut off", b"<html>" * 100):
            with self.assertRaises(ValueError):
                self.see(bad)
        self.assertIsNone(self.eye.now())

    def test_the_snapshot_says_how_the_camera_is_but_carries_no_picture(self):
        self.assertIsNone(self.board.status()["r1"]["sight"])               # not set up
        self.board.eye = self.eye
        self.see(jpeg(7))
        self.assertEqual(self.board.status()["r1"]["sight"], {"state": "ok", "at": self.now})

    def camera(self, folder, body):
        path = Path(folder) / "camera.py"
        path.write_text("import sys\nn = 0\nwhile sys.stdin.buffer.read(1) == b'?':\n    n += 1\n" + body + "    sys.stdout.buffer.flush()\n")
        return service.Eye({"camera": [sys.executable, str(path)]}, clock=lambda: self.now)

    def test_it_looks_only_while_somebody_watches(self):
        async def go(eye):
            wanted = [False]
            task = asyncio.ensure_future(eye.run(lambda: wanted[0]))
            await asyncio.sleep(0.3)
            before = eye.process
            wanted[0] = True
            for _ in range(100):
                await asyncio.sleep(0.05)
                if eye.now():
                    break
            during, process = eye.now(), eye.process
            wanted[0] = False
            for _ in range(60):
                await asyncio.sleep(0.05)
                if eye.process is None:
                    break
            after = (eye.now(), eye.process, process.returncode is not None)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return before, during, after
        with tempfile.TemporaryDirectory() as d:
            before, during, after = asyncio.run(go(self.camera(d, "    p = b'\\xff\\xd8' + bytes([n]) * 90000 + b'\\xff\\xd9'\n    sys.stdout.buffer.write(b'{\"v\":1,\"size\":%d}\\n' % len(p) + p)\n")))
        self.assertIsNone(before)
        self.assertEqual((during[:3], len(during)), (b"\xff\xd8\x01", 90004))
        self.assertEqual(after, (None, None, True))

    def test_an_absurd_size_ends_the_session(self):
        async def go(eye):
            with self.assertRaises(ValueError):
                await asyncio.wait_for(eye.session(lambda: True), 10)
        with tempfile.TemporaryDirectory() as d:
            asyncio.run(go(self.camera(d, "    sys.stdout.buffer.write(b'{\"v\":1,\"size\":999999999}\\n')\n")))

    def test_the_local_picture_needs_the_token(self):
        async def go():
            from aiohttp.test_utils import TestClient, TestServer
            self.board.eye = self.eye
            self.see(jpeg(3))
            async with TestClient(TestServer(service.make_droids_app(self.board, "secret"))) as c:
                out = []
                for query in ("", "?token=wrong", "?token=secret"):
                    r = await c.get("/sight.jpg" + query)
                    out.append((r.status, await r.read() if r.status == 200 else None))
                keep = r.headers["Cache-Control"], r.content_type
                self.eye.drop()
                return out, keep, (await c.get("/sight.jpg?token=secret")).status
        out, keep, gone = asyncio.run(go())
        self.assertEqual([s for s, _ in out], [401, 401, 200])
        self.assertEqual((out[2][1], keep, gone), (jpeg(3), ("no-store", "image/jpeg"), 404))


class Upload(unittest.TestCase):
    KEY = "A" * 43

    def stream(self, folder):
        s = service.Stream({"path": folder, "host": "x"}, self.KEY)
        s.command = lambda script: ["/bin/sh", "-c", script.replace('stat -c "%.6X %.6Y"', 'stat -f "%Fa %Fm"')]
        return s

    def test_the_stream_writes_and_tells_when_it_was_read(self):
        """The loop at the other end, run here with a local shell in place of SSH."""
        async def go(folder):
            s = self.stream(folder)
            await s.say('{"iv":"a","ct":"b"}')
            await s.say("?")
            text, before = (Path(folder) / "status.enc").read_text(), s.read_at
            s.heard("20.5 10.0")
            seen = s.read_at
            s.read_at = 0
            s.heard("20.5 10.0")                    # the same reading is not a second visitor
            s.heard("5 10.0")
            s.heard("nonsense")
            s.close()
            return text, before, seen, s.read_at
        with tempfile.TemporaryDirectory() as d:
            text, before, seen, again = asyncio.run(go(d))
        self.assertEqual((text, before, again), ('{"iv":"a","ct":"b"}', 0, 0))
        self.assertGreater(seen, time.time() - 5)

    def test_a_picture_goes_up_sealed_and_is_taken_away(self):
        async def go(folder):
            s, sight = self.stream(folder), Path(folder) / "sight.enc"
            sight.write_text("left behind by a crash")
            await s.say("?")
            await s.say("?")
            left = sight.exists()
            seen = []
            for n in (1, 2):
                await s.show(jpeg(n, 60000))
                await s.say('{"iv":"%d"}' % n)                              # the snapshot right behind it: both arrive whole
                await s.say("?")
                box = json.loads(sight.read_text())
                b = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))
                seen.append((AESGCM(b(self.KEY)).decrypt(b(box["iv"]), b(box["ct"]), None) == jpeg(n, 60000), json.loads((Path(folder) / "status.enc").read_text())["iv"]))
            await s.show(None)
            await s.say("?")
            taken = sight.exists()
            await s.show(jpeg(3))
            await s.say("?")
            again = sight.exists()
            pipe = s.pipe
            pipe.stdin.close()                                              # the connection ends with a picture up
            await pipe.wait()
            s.close()
            return left, seen, taken, again, sight.exists(), (Path(folder) / "status.enc").exists(), s.shown
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        with tempfile.TemporaryDirectory() as d:
            left, seen, taken, again, after, status, shown = asyncio.run(go(d))
        self.assertEqual((left, seen), (False, [(True, "1"), (True, "2")]))
        self.assertEqual((taken, again, after, status, shown), (False, True, False, True, None))


class Page(unittest.TestCase):
    def test_the_page_anyone_can_fetch_holds_nothing_private(self):
        for text in [PAGE] + gzip.decompress(service.model_files()["three.pack"].read_bytes()).decode().split("/*--next file--*/")[2:]:
            self.assertIsNone(re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b|/Users/|Olivia|wimmekes|isolationzone|token=\w", text))

    def test_it_needs_nothing_that_is_not_there(self):
        packs = {n: f.read_bytes() for n, f in service.model_files().items() if n.endswith(".pack")}
        self.assertEqual(set(re.findall(r'D\.get\("([\w.-]+)"\)', PAGE)), set(packs))
        self.assertEqual({n: int(size) for n, size in re.findall(r'"([\w.]+\.pack)": \[\d, (\d+)\]', PAGE)}, {n: len(b) for n, b in packs.items()})
        self.assertIn('MODELS = "%s"' % hashlib.sha1(b"".join(packs[n] for n in sorted(packs))).hexdigest()[:8], PAGE)
        ids = set(re.findall(r'id="([\w-]+)"', PAGE))
        self.assertFalse(set(re.findall(r'\$\("([\w-]+)"\)', PAGE)) - ids)

    def test_it_cannot_ask_a_robot_for_anything(self):
        self.assertNotRegex(PAGE, r'ws\.send|method:\s*"POST"|XMLHttpRequest')


if __name__ == "__main__":
    unittest.main()
