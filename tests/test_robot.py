"""The robot arm on the display: what is read from the twin, and where the drawing puts it (robot.py, hud/robot.html)."""
import asyncio
import json
import math
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import hud
import robot

ROOT = Path(__file__).resolve().parent.parent
CFG = {"robot": {"enabled": True, "name": "Arm", "url": "http://127.0.0.1:1"}}
REST = [10.04, -20.06, 30.0, 45.0, -60.0, 5.0]                                     # made up


def twin(now, joints=REST, at=None, alarms=(), signals=(("SO", 7, True, "TP enabled"),), gripper=None, **more):
    """What the twin's /state says."""
    at = now if at is None else at
    return dict({"now": now, "pose": {"at": at, "data": {"joints": list(joints), "world": [0] * 6, "frame": 0, "tool": 1}},
                 "signals": {"at": at, "data": [list(s) for s in signals]},
                 "alarms": {"at": at, "data": [{"date": "x", "name": a, "detail": ""} for a in alarms]},
                 "gripper": gripper or {"at": at, "data": {"width": 12.1, "force": 19, "busy": False, "grip": False, "status": 0}}}, **more)


class Status(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000.0
        self.r = robot.Robot(CFG, lambda: self.now)

    def take(self, seconds=3, **more):
        self.now += seconds
        self.r.take(twin(self.now, **more))
        return self.r.status()

    def test_off(self):
        for cfg in ({}, {"robot": {"enabled": False, "url": "http://127.0.0.1:1"}}, {"robot": {"enabled": True}}):
            self.assertFalse(robot.Robot(cfg).enabled, cfg)

    def test_nothing_is_known_at_first(self):
        self.assertEqual(self.r.status(), {"name": "Arm", "state": "offline", "since": None, "alarms": []})

    def test_still(self):
        s = self.take()
        self.assertEqual((s["state"], s["since"], s["joints"], s["grip_mm"], s["holding"], s["control"]),
                         ("still", None, [10.0, -20.1, 30.0, 45.0, -60.0, 5.0], 12.1, False, "teach pendant"))

    def test_moving_and_still_again(self):
        self.take()
        moved = [REST[0] + 2] + REST[1:]
        s = self.take(joints=moved)
        self.assertEqual((s["state"], s["since"]), ("moving", self.now))
        began = self.now
        self.assertEqual(self.take(joints=moved)["state"], "moving")              # a short stop between two moves
        s = self.take(joints=moved)
        self.assertEqual((s["state"], s["since"]), ("still", began))              # since it last moved

    def test_a_reading_that_wavers_is_no_move(self):
        self.take()
        self.assertEqual(self.take(joints=[REST[0] + 0.03] + REST[1:])["state"], "still")

    def test_alarms(self):
        s = self.take(alarms=["RMIT-016 Please Cycle Power."])
        self.assertEqual((s["state"], s["alarms"]), ("alarm", ["RMIT-016 Please Cycle Power"]))
        self.assertEqual(self.take()["state"], "still")
        for locked in ({"arm": {"lockout": True}}, {"gripper": {"at": self.now + 3, "data": None, "lockout": True}}):
            self.assertEqual(self.take(**locked)["alarms"], ["Locked by the twin: inspect the robot"])

    def test_no_answer(self):
        self.take()
        seen = self.now
        self.now += 60
        self.r.take(twin(self.now, at=seen))                                      # the twin runs, the robot is off
        s = self.r.status()
        self.assertEqual((s["state"], s["since"], len(s["joints"])), ("offline", seen, 6))     # the last pose stays
        self.assertNotIn("grip_mm", s)
        self.assertNotIn("control", s)
        self.take()
        self.now += 200                                                           # the twin does not run
        self.r.take(None)
        self.assertEqual(self.r.status()["state"], "offline")

    def test_being_away_is_no_move(self):
        self.take()
        self.now += 600
        self.r.take(None)
        self.assertEqual(self.take(joints=[0] * 6)["state"], "still")

    def test_who_has_control(self):
        for signals, expected in (((("SO", 7, False, ""), ("SI", 2, True, "")), "remote"), ((("SO", 7, False, ""), ("SI", 2, False, "")), "local"), ((), None)):
            self.assertEqual(self.take(signals=signals).get("control"), expected)

    def test_a_strange_answer_is_no_answer(self):
        for odd in ([], {"pose": 3}, {"now": 1, "pose": {"at": 1, "data": {"joints": [1, 2]}}}, {"now": "x"}):
            self.r.take(odd)
            self.assertEqual(self.r.status()["state"], "offline", odd)


class Reading(unittest.TestCase):
    def test_it_waits_for_a_fresh_pose(self):
        """The twin reads the robot only while somebody asks, so its first answer is an old one."""
        r = robot.Robot(CFG, lambda: 100.0)
        r.get = mock.AsyncMock(side_effect=[twin(100.0, at=40.0), twin(100.0, at=99.9, joints=[1] * 6)])
        with mock.patch.object(robot, "WAKE_S", 0):
            asyncio.run(r.read(None))
        self.assertEqual((r.status()["state"], r.status()["joints"], r.get.await_count), ("still", [1] * 6, 2))

    def test_it_waits_for_the_alarms_too(self):
        """Else the arm would be standing still, with an alarm that was not read yet."""
        r, early = robot.Robot(CFG, lambda: 100.0), twin(100.0)
        early["alarms"]["at"] = early["signals"]["at"] = 40.0
        r.get = mock.AsyncMock(side_effect=[early, early, twin(100.0, alarms=["SRVO-1 Stop."])])
        with mock.patch.object(robot, "WAKE_S", 0):
            asyncio.run(r.read(None))
        self.assertEqual((r.status()["state"], r.status()["control"]), ("alarm", "teach pendant"))

    def test_alarms_that_cannot_be_read_are_not_no_alarms(self):
        r, blind = robot.Robot(CFG, lambda: 100.0), twin(100.0)
        blind["alarms"]["at"] = 40.0
        r.get = mock.AsyncMock(return_value=blind)
        with mock.patch.object(robot, "WAKE_S", 0):
            asyncio.run(r.read(None))
        self.assertEqual((r.status()["state"], r.status()["alarms"]), ("still", ["Alarms could not be read"]))

    def test_a_robot_that_is_off_is_not_waited_for_long(self):
        r = robot.Robot(CFG, lambda: 100.0)
        r.get = mock.AsyncMock(return_value=twin(100.0, at=1.0))
        with mock.patch.object(robot, "WAKE_S", 0):
            asyncio.run(r.read(None))
        self.assertEqual(r.status()["state"], "offline")
        self.assertLessEqual(r.get.await_count, robot.TRIES)

    def test_no_twin(self):
        r = robot.Robot(CFG)
        r.get = mock.AsyncMock(side_effect=OSError)
        asyncio.run(r.read(None))
        self.assertEqual(r.status()["state"], "offline")

    def test_how_often(self):
        r = robot.Robot(CFG, lambda: 100.0)
        self.assertGreater(r.pause(False), r.pause(True))                         # nobody is looking
        r.take(twin(100.0))
        still = r.pause(True)
        r.take(twin(100.0, joints=[0] * 6))
        self.assertLess(r.pause(True), still)

    def test_it_only_reads(self):
        source = (ROOT / "robot.py").read_text()
        self.assertIn('session.get(self.url + "/state"', source)
        self.assertNotRegex(source, r"\.(post|put|patch|delete|request)\(")


class Page(unittest.TestCase):
    def test_the_drawing_is_only_there_with_a_robot(self):
        with mock.patch.dict(hud.LIVE, {"robot": None}):
            self.assertNotIn("window.Robot = {", hud.page())
        with mock.patch.dict(hud.LIVE, {"robot": robot.Robot(CFG)}):
            html = hud.page()
        self.assertIn("window.Robot = {", html)
        self.assertIn("Apache License 2.0", html)
        self.assertNotIn("ROBOT_MODEL", html)
        self.assertIn('id="p-robot" hidden', html)                                # until there is something to show

    def test_the_status_goes_to_the_display(self):
        r = robot.Robot(CFG)
        with mock.patch.dict(hud.LIVE, {"robot": r}):
            self.assertEqual(hud._augment({})["robot"], r.status())
        with mock.patch.dict(hud.LIVE, {"robot": None}):
            self.assertNotIn("robot", hud._augment({}))

    def test_no_address_of_the_robot_on_the_page(self):
        self.assertNotRegex((ROOT / "hud" / "robot.html").read_text(), r"\d+\.\d+\.\d+\.\d+")

    def node(self, expression):
        script = re.search(r"<script>(.*)</script>", (ROOT / "hud" / "robot.html").read_text(), re.S).group(1)
        code = "var window = {}; %s; process.stdout.write(JSON.stringify(%s));" % (script.replace("ROBOT_MODEL", '{"parts": []}'), expression)
        return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=20).stdout)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_picture_is_no_mirror_image(self):
        """Right, up and toward the viewer are a right-handed set, like the arm's own axes."""
        for yaw, tilt in ((0, 0), (0.3, 0.37), (-2, 0.3)):
            (a, b, c), (d, e, f), (g, h, i) = zip(*(self.node("window.Robot.view(%s, %s, %s)" % (yaw, tilt, v)) for v in ([1, 0, 0], [0, 1, 0], [0, 0, 1])))
            self.assertAlmostEqual(a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g), 1, 6)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_drawing_bends_like_the_arm(self):
        """160 mm beyond the flange, worked out by hand: 410 mm upper arm, 430 + 145 mm forearm and wrist, 130 mm to the side. J3 counts from
        the horizon: the forearm stays level when only J2 moves."""
        for joints, tip in (([0, 0, 0, 0, 0, 0], (735, -130, 410)),                # upper arm up, forearm level
                            ([0, 90, 0, 0, 0, 0], (1145, -130, 0)),                # stretched out
                            ([0, 0, 90, 0, 0, 0], (0, -130, 1145)),                # straight up
                            ([0, 0, 0, 0, -90, 0], (430, -130, 105)),              # the tool points down
                            ([90, 0, 0, 0, 0, 0], (130, 735, 410))):               # turned to the left
            x, y, z = self.node("window.Robot.at(%s, [0, 0, 160])" % json.dumps(joints))
            self.assertLess(math.dist((x, y, z - 185), tip), 0.1, joints)


if __name__ == "__main__":
    unittest.main()
