"""The robot arm on the display: its pose, drawn in 3D (hud/robot.html), and how it is doing.

Everything comes from the arm's digital twin, a small web app on this Mac (`robot.url`). Its /state holds what the controller and the
gripper last reported. Jarvis only ever reads that one address: nothing here can move the arm or the gripper.

The twin reads the robot only while somebody asks, and for two seconds after. So its first answer is an old one; it is asked again until
the pose, the alarms and the signals are fresh. With a display open that happens every few seconds, without one once a minute (for the remote page).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, List, Optional

log = logging.getLogger("jarvis.robot")

FRESH_S = 3                                 # a pose this old is a new one
RECENT_S = 10                               # alarms and signals: the twin reads them every four seconds
OLD_S = 15                                  # and one this old means the robot does not answer
WAKE_S, TRIES = 0.8, 6                      # how long the twin gets to read the robot, and how often it is asked
MOVED = 0.1                                 # degrees; less is a reading that wavers
REST_S = 5                                  # a stop shorter than this belongs to the move
UNREAD = "Alarms could not be read"
STILL_EVERY, MOVING_EVERY, UNSEEN_EVERY = 6.0, 2.0, 60.0


class Robot:
    def __init__(self, cfg: dict, clock: Callable[[], float] = time.time):
        c = cfg.get("robot") or {}
        self.url = str(c.get("url") or "").rstrip("/")
        self.name = str(c.get("name") or "Robot arm")
        self.enabled = bool(c.get("enabled")) and bool(self.url)
        self.clock = clock
        self.joints: Optional[List[float]] = None
        self.seen: Optional[float] = None        # when it last answered
        self.answers = False
        self.moved: Optional[float] = None       # when it was last seen moving, and when that move began
        self.began: Optional[float] = None
        self.alarms: List[str] = []
        self.tool: dict = {}
        self.control = ""

    # --- what the twin said ----------------------------------------------------------------------------------
    def take(self, state) -> None:
        """The twin's /state, or None when it did not answer."""
        try:
            now, pose = float(state["now"]), state["pose"]
            joints, at = [float(q) for q in pose["data"]["joints"]], float(pose["at"])
            if len(joints) != 6 or now - at > OLD_S:
                raise ValueError("no pose")
        except (KeyError, TypeError, ValueError):
            self.answers, self.alarms, self.tool, self.control = False, [], {}, ""
            return
        moving = self.answers and any(abs(a - b) > MOVED for a, b in zip(joints, self.joints))      # not: it stood elsewhere hours ago
        if moving:
            if not self.is_moving():
                self.began = self.clock()
            self.moved = self.clock()
        self.answers, self.seen = True, self.clock()
        self.joints = joints

        def part(key):
            entry = state.get(key)
            entry = entry if isinstance(entry, dict) else {}
            return entry.get("data") if now - float(entry.get("at") or 0) <= OLD_S else None
        alarms = part("alarms")
        self.alarms = [UNREAD] if alarms is None else [str(a.get("name") or "").strip().rstrip(".")[:90] for a in alarms][:3]
        if any((state.get(k) or {}).get("lockout") for k in ("arm", "gripper")):
            self.alarms.append("Locked by the twin: inspect the robot")
        self.tool = part("gripper") or {}
        on = {(s[0], s[1]): bool(s[2]) for s in part("signals") or []}
        self.control = "" if not on else "teach pendant" if on.get(("SO", 7)) else "remote" if on.get(("SI", 2)) else "local"

    def is_moving(self) -> bool:
        return self.moved is not None and self.clock() - self.moved < REST_S

    def status(self) -> dict:
        """For the display. Without the time of the reading: that would be a change every few seconds."""
        state = "offline" if not self.answers else "alarm" if self.alarms and self.alarms != [UNREAD] else "moving" if self.is_moving() else "still"
        out = {"name": self.name, "state": state, "since": self.seen if state == "offline" else self.began if state == "moving" else self.moved,
               "alarms": list(self.alarms)}
        if self.joints:
            out["joints"] = [round(q, 1) for q in self.joints]
        if self.tool.get("width") is not None:
            out.update(grip_mm=round(float(self.tool["width"]), 1), holding=bool(self.tool.get("grip")))
        if self.control:
            out["control"] = self.control
        return out

    # --- asking it -------------------------------------------------------------------------------------------
    async def get(self, session) -> dict:
        async with session.get(self.url + "/state") as r:
            if r.status != 200:
                raise RuntimeError("HTTP %s" % r.status)
            return await r.json(content_type=None)

    async def read(self, session) -> None:
        state = None
        try:
            for _ in range(TRIES):
                state = await self.get(session)
                age = {k: float(state["now"]) - float((state.get(k) or {}).get("at") or 0) for k in ("pose", "alarms", "signals")}
                if age["pose"] <= FRESH_S and max(age["alarms"], age["signals"]) <= RECENT_S:
                    break
                await asyncio.sleep(WAKE_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:                   # the twin is off, or restarting
            log.debug("the twin did not answer: %s", type(e).__name__)
            state = None
        before = self.answers
        self.take(state)
        if self.answers != before:
            log.info("robot: %s", "it answers" if self.answers else "no answer")

    def pause(self, watched: bool) -> float:
        return UNSEEN_EVERY if not watched else MOVING_EVERY if self.is_moving() else STILL_EVERY

    async def run(self, watched: Callable[[], bool]) -> None:
        import aiohttp

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            while self.enabled:
                await self.read(session)
                until = time.monotonic() + self.pause(watched())
                while time.monotonic() < until:
                    await asyncio.sleep(1)
                    until = min(until, time.monotonic() + self.pause(watched()))      # a display was opened
