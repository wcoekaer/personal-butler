"""The droids display's service: asks the robots how they are, serves the page and publishes it.

Runs as its own process (python -m droids), apart from Jarvis and the other displays. It only reads:

- The humanoid (Unitree R1) through `droids.r1.reader`, a program on the robot that listens to the robot's own feedback and answers
  each `?` with one line of JSON. It has no way to send the robot anything.
- What the humanoid sees (`droids.r1.camera`), through a program on the robot that can only take pictures and answers each `?` with one.
- The arm (FANUC CRX) through the /state of its digital twin (`droids.arm.url`), as the twin's own page does.

While somebody has the page open both are read five times a second, and the poses travel along with the time they were read, so the page
can play them back smoothly. Otherwise a look now and then keeps the traces going. Network addresses and the signature of the arm's
safety settings stay here: only what is named below goes into the snapshot.

The camera is asked once a second, and only while somebody has the page open and the humanoid is on. One picture at a time is kept, in memory. On the
web host it is a file of its own, encrypted like the snapshot. It is there only while somebody has the remote page open and the connection stands.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import math
import os
import re
import shlex
import struct
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import scenes
from netwatch.service import Remote, make_app

log = logging.getLogger("droids")
HERE = Path(__file__).resolve().parent
PAGE, MODELS = HERE / "page.html", HERE / "models"
MEMORY = Path(os.path.expanduser("~/Library/Caches/jarvis/droids.json"))
MINUTES = 180                       # how far the traces go back
KEEP_S = 3.0                        # poses that travel with a snapshot: enough to bridge a late one
LOOK_S, REST_S = 0.2, 5.0           # between two looks at the humanoid, watched and unwatched
ARM_REST_S = 1.0                    # the twin reads the arm only while it is asked
LIVE_S = 12.0                       # a reading this old is no longer live
SIGHT_S, SIGHT_OLD_S = 1.0, 5.0     # between two pictures of the camera; one this old is not shown any more
SIGHT_MOST = 500_000                # bytes; a picture has about 60,000
STOPPED_S = 4.0                     # a stop shorter than this belongs to the move
MOVED = 0.3                         # degrees between two looks; less is a reading that wavers
JOINTS = 26
ARM_LIMITS = [[-200, 200], [-179.9, 179.9], [-68, 248], [-190, 190], [-179.9, 179.9], [-225, 225]]
KINDS = ("DIN", "DOUT", "UI", "UO", "SI", "SO", "RI", "RO")
ADDRESS = re.compile(r"\s*(?:using IP|server)?\s*\b\d{1,3}(?:\.\d{1,3}){3}\b(?::\d+)?")


def number(value: Any, low: float, high: float) -> float:
    value = float(value)
    if not low <= value <= high:                    # also refuses nan
        raise ValueError("out of range")
    return value


def numbers(values: Any, count: int, low: float, high: float, digits: int) -> List[float]:
    if len(values) != count:
        raise ValueError("wrong count")
    return [round(number(v, low, high), digits) for v in values]


def clean(text: Any, most: int = 110) -> str:
    """A line from the controller without network addresses."""
    return " ".join(ADDRESS.sub("", str(text or "")).split()).rstrip(" :")[:most]


def model_limits(path: Path = MODELS / "r1.pack") -> List[List[float]]:
    """How far each joint of the humanoid can turn, from its 3D model."""
    try:
        with gzip.open(path, "rb") as f:
            return json.loads(f.read(struct.unpack("<I", f.read(4))[0]))["limits"]
    except (OSError, EOFError, ValueError, KeyError, struct.error):
        return []


class Droid:
    """What both robots share: poses with their time, whether it moves, whether it answers."""

    def __init__(self, name: str, news: Callable[[str], None], clock: Callable[[], float] = time.time):
        self.name, self.news, self.clock = name, news, clock
        self.frames: deque = deque()                # [time, joint, joint, ...]
        self.at: Optional[float] = None             # the last reading
        self.moved: Optional[float] = None          # when it was last seen moving, and when that move began
        self.began: Optional[float] = None
        self.speed = 0.0                            # degrees per second of the fastest joint
        self.was_live = False
        self.settled = 0.0                          # until then silence is no news: the service has just started
        self.data: dict = {}

    def live(self) -> bool:
        return self.at is not None and self.clock() - self.at < LIVE_S

    def moving(self) -> bool:
        return self.live() and self.moved is not None and self.clock() - self.moved < STOPPED_S

    def pose(self, at: float, joints: List[float], extra: List[float]) -> None:
        before = self.frames[-1] if self.frames else None
        if before and at <= before[0]:
            return
        if before and at - before[0] < LIVE_S:      # not: it stood elsewhere hours ago
            turn = max(abs(a - b) for a, b in zip(joints, before[1:]))
            self.speed = turn / (at - before[0]) if turn >= 0.02 else 0.0
            if turn >= MOVED:
                if self.moved is None or at - self.moved > STOPPED_S:
                    self.began = at
                self.moved = at
        else:
            self.speed = 0.0
        self.at = at
        self.frames.append([at] + joints + extra)
        while len(self.frames) > 1 and self.frames[0][0] < at - KEEP_S:
            self.frames.popleft()

    def look(self) -> None:
        """News: it began or stopped answering, a move is over."""
        now, live = self.clock(), self.live()
        if live != self.was_live and (live or now >= self.settled):
            self.was_live = live
            self.news("%s %s" % (self.name, "is on" if live else "no longer answers"))
        if self.began and self.moved and now - self.moved >= STOPPED_S:
            took = self.moved - self.began
            self.began = None
            if took >= 1:
                self.news("%s moved for %s" % (self.name, "%d s" % round(took) if took < 90 else "%d min" % round(took / 60)))
        if not live:
            self.speed = 0.0

    def poses(self, since: float, base: float) -> List[list]:
        """The poses after `since`, their time counted from `base`. The last one always goes along."""
        rows = [f for f in self.frames if f[0] > since] or list(self.frames)[-1:]
        return [[round(f[0] - base, 3)] + f[1:] for f in rows]

    def status(self) -> dict:
        return dict(self.data, name=self.name, live=self.live(), at=self.at and round(self.at, 2), moving=self.moving(),
                    moved=self.moved and round(self.moved), speed=round(self.speed, 1))


class Humanoid(Droid):
    """The R1, through the listen-only reader on its own computer."""

    def __init__(self, cfg: dict, news: Callable[[str], None], clock: Callable[[], float] = time.time):
        super().__init__(str(cfg.get("name") or "R1"), news, clock)
        self.command = [str(x) for x in cfg.get("reader") or []]
        self.greeting = cfg.get("greeting_file")
        self.limits = model_limits()
        self.error = ""

    def take(self, d: dict) -> bool:
        """One answer of the reader. False when the robot itself has said nothing new."""
        if d.get("v") != 1 or d.get("waiting") or not 0 <= d["age"] <= 1000:
            return False
        at = self.clock() - d["age"] / 1000
        angle, tilt = numbers(d["angle"], JOINTS, -400, 400, 1), numbers(d["tilt"], 3, -400, 400, 1)
        before = (self.data.get("battery") or {}).get("charge")
        data = {"heat": numbers(d["heat"], JOINTS, -60, 250, 0), "torque": numbers(d["torque"], JOINTS, -999, 999, 1),
                "fault": [i for i, f in enumerate(d["fault"][:JOINTS]) if f], "tilt": tilt, "accel": numbers(d["accel"], 3, -500, 500, 1),
                "uptime": int(d["tick"]) // 1000, "mode": d.get("mode"), "battery": self.data.get("battery")}
        b = d.get("battery")
        if b:
            volts, amps = number(b["voltage"][0], 0, 200000) / 1000, number(b["current"], -900000, 900000) / 1000
            data["battery"] = {"charge": int(number(b["charge"], 0, 100)), "health": int(b["health"]), "cycles": int(b["cycles"]), "volts": round(volts, 1),
                               "amps": round(amps, 1), "watts": round(-volts * amps), "heat": [int(x) for x in b["heat"][:4]]}
            now = data["battery"]["charge"]
            if before is not None:
                for mark in (50, 30, 20, 10, 5):
                    if now <= mark < before:
                        self.news("%s's battery is at %d%%" % (self.name, now))
                        break
        self.data = data
        self.pose(at, angle, tilt[:2])
        return True

    async def session(self, watched: Callable[[], bool]) -> None:
        p = await asyncio.create_subprocess_exec(*self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        heard = False
        try:
            while True:
                p.stdin.write(b"?")
                await p.stdin.drain()
                line = await asyncio.wait_for(p.stdout.readline(), 6 if heard else 25)
                if not line:
                    raise RuntimeError("the reader ended")
                heard = True
                self.take(json.loads(line))
                until = time.monotonic() + REST_S
                await asyncio.sleep(LOOK_S)
                while not watched() and time.monotonic() < until:
                    await asyncio.sleep(0.25)
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()

    async def run(self, watched: Callable[[], bool]) -> None:
        while self.command:
            try:
                await self.session(watched)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                error = type(e).__name__
                if error != self.error:
                    log.info("%s: no answer (%s), asking again every 20 seconds", self.name, error)
                self.error = error
            await asyncio.sleep(20)

    def greets(self) -> Optional[str]:
        """What the greeting service says it does, when it runs."""
        try:
            state = json.loads(Path(os.path.expanduser(str(self.greeting))).read_text())
            return str(state["state"])[:40] if 0 <= self.clock() - float(state["at"]) < 60 else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def status(self) -> dict:
        return dict(super().status(), limits=self.limits, greeting=self.greets() if self.greeting else None)


class Eye:
    """What the humanoid sees. One picture, in memory only, and only while it is wanted."""

    def __init__(self, cfg: dict, clock: Callable[[], float] = time.time):
        self.command = [str(x) for x in cfg.get("camera") or []]
        self.clock = clock
        self.process: Optional[asyncio.subprocess.Process] = None
        self.error = ""
        self.drop()

    def drop(self) -> None:
        self.picture: Optional[bytes] = None
        self.at, self.last, self.why = 0.0, b"", "wait"

    def take(self, head: dict, picture: bytes, at: float) -> None:
        """One answer of the camera. A picture that is the same as the one before is not a new one: the camera hangs."""
        if not picture:                             # one that failed leaves the last one until it is old; a greeting takes it away at once
            self.why = "busy" if head.get("why") == "busy" else "none"
            if self.why == "busy":
                self.picture = None
            return
        if picture[:2] != b"\xff\xd8" or picture[-2:] != b"\xff\xd9":
            raise ValueError("not a picture")
        self.why, digest = "none", hashlib.sha1(picture).digest()
        if digest != self.last:
            self.picture, self.at, self.last = picture, at, digest

    def now(self) -> Optional[bytes]:
        return self.picture if self.picture and self.clock() - self.at < SIGHT_OLD_S else None

    def status(self) -> Optional[dict]:
        """ok with the time of the picture; or wait (just asked), busy (a greeting or a talk has the camera), none (no fresh picture)."""
        if not self.command:
            return None
        return {"state": "ok", "at": round(self.at, 2)} if self.now() else {"state": self.why}

    async def session(self, wanted: Callable[[], bool]) -> None:
        p = self.process = await asyncio.create_subprocess_exec(*self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                                stderr=asyncio.subprocess.DEVNULL)
        heard = False
        try:
            while wanted():
                began, at = time.monotonic(), self.clock()
                p.stdin.write(b"?")
                await p.stdin.drain()
                line = await asyncio.wait_for(p.stdout.readline(), 8 if heard else 25)
                if not line:
                    raise RuntimeError("the camera program ended")
                head = json.loads(line)
                size = int(head["size"])
                if head.get("v") != 1 or not 0 <= size <= SIGHT_MOST:
                    raise ValueError("not an answer of the camera")
                self.take(head, await asyncio.wait_for(p.stdout.readexactly(size), 8), at)
                heard, self.error = True, ""
                while wanted() and time.monotonic() - began < SIGHT_S:
                    await asyncio.sleep(0.1)
        finally:
            self.process = None
            if p.returncode is None:
                p.kill()
                await p.wait()

    async def run(self, wanted: Callable[[], bool]) -> None:
        while self.command:
            pause = 0.25
            try:
                if wanted():
                    await self.session(wanted)
                self.drop()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                error = type(e).__name__
                if error != self.error:
                    log.info("camera: no answer (%s), asking again every 10 seconds", error)
                self.drop()
                self.error, self.why, pause = error, "none", 10
            await asyncio.sleep(pause)


class Arm(Droid):
    """The CRX, through its digital twin."""

    def __init__(self, cfg: dict, news: Callable[[str], None], clock: Callable[[], float] = time.time):
        super().__init__(str(cfg.get("name") or "Robot arm"), news, clock)
        self.url = str(cfg.get("url") or "").rstrip("/")
        self.alarms: Optional[List[str]] = None
        self.held: Optional[bool] = None

    def take(self, s: dict) -> None:
        now = float(s["now"])

        def part(key: str, oldest: float = 15) -> Any:
            entry = s.get(key)
            entry = entry if isinstance(entry, dict) else {}
            return entry.get("data") if entry.get("data") is not None and now - float(entry.get("at") or 0) <= oldest else None
        grip, signals, alarms = part("gripper") or {}, part("signals"), part("alarms")
        safety, version = part("dcs", math.inf) or {}, part("version", math.inf) or {}
        arm, joint = s.get("arm") or {}, s.get("joint") or {}
        data = {"limits": ARM_LIMITS, "world": self.data.get("world"), "signals": self.data.get("signals")}
        pose = part("pose")
        if pose:
            data["world"] = numbers(pose["world"], 6, -9999, 9999, 1)
            data.update(frame=pose.get("frame"), tool=pose.get("tool"))
        if grip.get("width") is not None:
            data["grip"] = {"width": round(number(grip["width"], -50, 500), 1), "force": int(grip.get("force") or 0), "busy": bool(grip.get("busy")),
                            "holds": bool(grip.get("grip")), "status": int(grip.get("status") or 0)}
        if signals is not None:
            data["signals"] = [{"kind": k, "n": [x[1] for x in rows], "on": "".join("1" if x[2] else "0" for x in rows),
                                "label": {str(i): clean(x[3], 40) for i, x in enumerate(rows) if x[3]}}
                               for k in KINDS for rows in [[x for x in signals if x[0] == k]] if rows]
            on = {(x[0], x[1]): bool(x[2]) for x in signals}
            data["control"] = "Teach pendant" if on.get(("SO", 7)) else "Remote" if on.get(("SI", 2)) else "Local"
        data["alarms"] = None if alarms is None else [clean(a.get("name")) for a in alarms][:6]
        data["past"] = [[str(h.get("date") or "")[:18], clean(h.get("name"))] for h in part("history", math.inf) or []][:14]
        data["safety"] = {k: safety.get(k) for k in ("collaborative", "speed", "force", "mass", "center") if safety.get(k) is not None}
        data["edition"] = clean(version.get("edition"), 20)
        data["locked"] = any((s.get(k) or {}).get("lockout") for k in ("arm", "gripper"))
        step = joint if joint.get("active") else arm if arm.get("active") else {}
        data["doing"] = clean(step.get("message") or step.get("phase"), 90) if step else ""
        reach = joint.get("reach") or {}
        data["reach"] = [[r.get("low"), r.get("high"), r.get("below"), r.get("above")] if r else None for r in (reach.get(str(i)) for i in range(1, 7))]
        data["things"] = [{k: o.get(k) for k in ("name", "x", "y", "up", "angle", "width", "thick", "tall", "round", "color", "held", "front", "right")}
                          for o in joint.get("objects") or []][:12]
        self.data = data
        if pose:
            self.pose(self.clock() - max(0.0, now - float(s["pose"]["at"])), numbers(pose["joints"], 6, -999, 999, 2), [(data.get("grip") or {}).get("width", 0)])
        for a in data["alarms"] or []:
            if self.alarms is not None and a not in self.alarms:
                self.news("%s: %s" % (self.name, a))
        if data["alarms"] is not None:
            self.alarms = data["alarms"]
        holds = (data.get("grip") or {}).get("holds")
        if holds is not None:
            if self.held is not None and holds != self.held:
                self.news("%s %s" % (self.name, "took hold of something" if holds else "let go"))
            self.held = holds

    async def run(self, watched: Callable[[], bool]) -> None:
        import aiohttp

        failed = False
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            while self.url:
                try:
                    async with session.get(self.url + "/state") as r:
                        if r.status != 200:
                            raise RuntimeError("HTTP %s" % r.status)
                        self.take(await r.json(content_type=None))
                    failed = False
                except asyncio.CancelledError:
                    raise
                except Exception as e:                  # the twin is off, or restarting
                    if not failed:
                        log.info("%s: the twin did not answer (%s)", self.name, type(e).__name__)
                    failed = True
                await asyncio.sleep(5 if failed else LOOK_S if watched() else ARM_REST_S)


class Board:
    def __init__(self, cfg: dict, clock: Callable[[], float] = time.time, memory: Optional[Path] = MEMORY):
        self.cfg, self.own, self.clock, self.memory = cfg, cfg.get("droids") or {}, clock, memory
        self.events: deque = deque(maxlen=30)
        self.r1 = Humanoid(self.own.get("r1") or {}, self.news, clock)
        self.eye = Eye(self.own.get("r1") or {}, clock)
        self.arm = Arm(self.own.get("arm") or {}, self.news, clock)
        self.minutes: Dict[int, list] = {}          # minute -> [charge, fastest joint of the R1, gap of the gripper, fastest joint of the arm]
        self.local_clients: set = set()
        self.remote: Optional[Stream] = None
        self.recall()

    def news(self, text: str) -> None:
        self.events.append({"at": round(self.clock()), "text": text})

    def watched(self) -> bool:
        return bool(self.local_clients) or self.watched_remotely()

    def watched_remotely(self) -> bool:
        return bool(self.remote and self.clock() - self.remote.read_at < 15)

    def looking(self) -> bool:
        """Whether the camera is wanted: somebody watches, and the humanoid is on."""
        return self.watched() and self.r1.live()

    # ------------------------------------------------------------------ the last three hours
    def tick(self) -> None:
        """Once a second: the traces and the news."""
        minute = int(self.clock() // 60)
        row = self.minutes.setdefault(minute, [None, None, None, None])
        if self.r1.live():
            row[0] = (self.r1.data.get("battery") or {}).get("charge", row[0])
            row[1] = round(max(row[1] or 0, self.r1.speed), 1)
        if self.arm.live():
            row[2] = (self.arm.data.get("grip") or {}).get("width", row[2])
            row[3] = round(max(row[3] or 0, self.arm.speed), 1)
        for old in [m for m in self.minutes if m <= minute - MINUTES]:
            del self.minutes[old]
        self.r1.look()
        self.arm.look()

    def left(self) -> Optional[int]:
        """Minutes until the battery is empty, if it goes on as in the last half hour."""
        now = int(self.clock() // 60)
        rows = [(m, r[0]) for m, r in sorted(self.minutes.items()) if m > now - 30 and r[0] is not None]
        for i in range(len(rows) - 1, 0, -1):       # only since it was last charged
            if rows[i][1] > rows[i - 1][1]:
                rows = rows[i:]
                break
        if len(rows) < 8 or rows[0][1] - rows[-1][1] < 3:
            return None
        return round(rows[-1][1] * (rows[-1][0] - rows[0][0]) / (rows[0][1] - rows[-1][1]))

    def remember(self) -> None:
        """So a restart, or a robot that is off, does not empty the page."""
        if not self.memory:
            return
        try:
            self.memory.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.memory.with_suffix(".tmp")
            tmp.write_text(json.dumps({"minutes": self.minutes, "events": list(self.events), **{
                k: {"data": d.data, "frame": d.frames[-1] if d.frames else None, "moved": d.moved} for k, d in (("r1", self.r1), ("arm", self.arm))}}))
            os.chmod(tmp, 0o600)
            tmp.replace(self.memory)
        except OSError as e:
            log.warning("last readings not saved: %s", e)

    def recall(self) -> None:
        try:
            old = json.loads(self.memory.read_text()) if self.memory else {}
            self.minutes = {int(k): v for k, v in (old.get("minutes") or {}).items()}
            self.events.extend(old.get("events") or [])
            for key, d in (("r1", self.r1), ("arm", self.arm)):
                was = old.get(key) or {}
                if was.get("frame"):
                    d.data, d.at, d.moved = was["data"], was["frame"][0], was.get("moved")
                    d.frames.append(was["frame"])
                    d.was_live = self.clock() - (d.at or 0) < 600      # back after a restart of this service, not of the robot
                    d.settled = self.clock() + 60
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    # ------------------------------------------------------------------ the snapshot
    def frames(self, seconds: float) -> dict:
        now = self.clock()
        return {"at": round(now, 3), "r1": self.r1.poses(now - seconds, now), "arm": self.arm.poses(now - seconds, now)}

    def status(self) -> dict:
        now = self.clock()
        last = int(now // 60)
        rows = [self.minutes.get(m) or [None] * 4 for m in range(last - MINUTES + 1, last + 1)]
        trace = {k: [r[i] for r in rows] for i, k in enumerate(("charge", "r1", "gap", "arm"))}
        return {"v": 1, "assistant": str(self.own.get("assistant") or self.cfg.get("assistant_name") or "Hearth"), "generated_at": round(now, 3),
                "live_link": self.watched(), "r1": dict(self.r1.status(), left=self.left(), sight=self.eye.status()), "arm": self.arm.status(), "frames": self.frames(KEEP_S),
                "trace": dict(trace, first=(last - MINUTES + 1) * 60), "events": list(self.events)[::-1], "links": self.links(),
                "scene": scenes.current(self.cfg, (self.own.get("remote") or {}).get("path"), now=now)}

    def links(self) -> List[dict]:
        """The other displays: folders beside ours on the same web host, and their ports on this computer."""
        ours, out = self.own.get("remote") or {}, []

        def up(r: dict) -> tuple:
            return r.get("host"), os.path.dirname(str(r.get("path")).rstrip("/"))
        for key, name, port in (("hud", "House", 8790), ("netwatch", "Infra", 8792), ("minions", "Minions", 8794)):
            c = self.cfg.get(key) or {}
            theirs = c.get("remote") or {}
            if c.get("enabled"):
                out.append({"name": name, "port": int(c.get("port", port)),
                            "path": "../%s/" % os.path.basename(str(theirs["path"]).rstrip("/")) if theirs.get("enabled") and up(theirs) == up(ours) else None})
        return out


class Stream(Remote):
    """The web folder, as for the other displays, but the snapshots run through one open connection: one a second costs one short trip.

    The other end answers each line with when the snapshot was written and last read. A line with only `?` asks just that. `!` and a number bring a
    picture of so many bytes, answered once it is there, `-` takes it away; and it goes when the connection ends, whatever the reason."""

    LOOP = ('cd %s || exit 1; gone() { rm -f sight.enc sight.enc.tmp; }; gone; while IFS= read -r line; do case "$line" in "-") gone ;; '
            '"!"*) head -c "${line#?}" > sight.enc.tmp && mv -f sight.enc.tmp sight.enc ;; esac; '
            'stat -c "%%.6X %%.6Y" status.enc 2>/dev/null || echo 0 0; case "$line" in "?" | "-" | "!"*) ;; '
            '*) printf %%s "$line" > status.enc.tmp && mv -f status.enc.tmp status.enc ;; esac; done; gone')

    def __init__(self, cfg: dict, key: str, source: Path = PAGE, name: str = "droids"):
        super().__init__(cfg, key, source, name)
        self.pipe: Optional[asyncio.subprocess.Process] = None
        self.read_mark = 0.0
        self.models = ""
        self.shown: Optional[bytes] = None          # the picture that is there now

    def heard(self, answer: str) -> None:
        """A snapshot read after it was written: somebody is watching. One reading counts once."""
        try:
            read, written = (float(x) for x in answer.split())
        except ValueError:
            return
        if read > written and read != self.read_mark:
            self.read_mark, self.read_at = read, time.time()

    async def say(self, line: str, end: str = "\n") -> None:
        if self.pipe is None or self.pipe.returncode is not None:
            self.pipe = await asyncio.create_subprocess_exec(*self.command(self.LOOP % shlex.quote(self.cfg["path"].rstrip("/"))), stdin=asyncio.subprocess.PIPE,
                                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            self.pipe.stdin.write((line + end).encode())
            await self.pipe.stdin.drain()
            answer = await asyncio.wait_for(self.pipe.stdout.readline(), 25)
            if not answer:
                raise RuntimeError("the connection closed")
        except (asyncio.TimeoutError, OSError, RuntimeError) as e:
            self.close()
            raise RuntimeError("upload failed: %s" % (str(e) or type(e).__name__))
        self.heard(answer.decode(errors="replace"))

    def close(self) -> None:
        if self.pipe and self.pipe.returncode is None:
            self.pipe.kill()
        self.pipe = self.shown = None

    async def show(self, picture: Optional[bytes]) -> None:
        """Puts the picture there, or takes it away. Costs nothing when that is how it is."""
        from hud import encrypt_bytes

        if picture is None:
            if self.shown is not None:
                await self.say("-")
                self.shown = None
        elif picture != self.shown:
            box = encrypt_bytes(picture, self.key)
            await self.say("!%d\n%s" % (len(box), box), end="")
            self.shown = picture

    async def publish_files(self) -> None:
        """The 3D models once, the page when it changed. Open pages reload when version.txt changes."""
        files = model_files()
        if not self.models:
            digest = hashlib.sha1(b"".join(f.name.encode() + f.read_bytes() for f in files.values())).hexdigest()
            p = await asyncio.create_subprocess_exec(*self.command("cat %s 2>/dev/null; true" % shlex.quote(self.cfg["path"].rstrip("/") + "/models.txt")),
                                                     stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(p.communicate(), 45)
            if out.decode(errors="replace").strip() != digest:
                for name, f in files.items():
                    await self.put(name, f.read_bytes())
                await self.put("models.txt", digest.encode())
            self.models = digest
        html = scenes.page(self.source).encode()
        digest = hashlib.sha1(html).hexdigest()
        if digest != self.page:
            await self.put("index.html", html)
            await self.put("version.txt", digest.encode())
            self.page = digest

    async def push(self, status: dict) -> None:
        from hud import encrypt_bytes               # same format and key as the other displays

        await self.publish_files()
        await self.say(encrypt_bytes(gzip.compress(json.dumps(status, default=str, separators=(",", ":")).encode()), self.key))


def model_files() -> Dict[str, Path]:
    """All compressed here, since the web server does not do it: three.pack is three.js (core, module) and the list of the arm's parts."""
    return {f.name: f for f in sorted(MODELS.iterdir()) if f.suffix in (".pack", ".txt")}


async def publish_local(board: Board) -> None:
    """Viewers on this network get the poses four times a second, everything once a second, and a new page when the file changes."""
    seen, turn = scenes.changed_at(PAGE), 0
    while True:
        try:
            changed, seen = scenes.changed_at(PAGE) != seen, scenes.changed_at(PAGE)
            if board.local_clients:
                text = json.dumps({"type": "reload"} if changed else board.status() if turn % 4 == 0 else dict(board.frames(0.6), type="frames"), default=str)
                for ws in list(board.local_clients):
                    try:
                        await asyncio.wait_for(ws.send_str(text), 5)
                    except Exception:
                        board.local_clients.discard(ws)
        except Exception as e:
            log.warning("update failed: %r", e)
        turn += 1
        await asyncio.sleep(0.25)


async def publish_remote(board: Board) -> None:
    """Once a second while someone has the remote page open. Otherwise every 30 seconds, with a look every 3 whether somebody came."""
    remote, failures, last = board.remote, 0, 0.0
    try:
        while True:
            try:
                began = time.monotonic()
                if board.watched() or scenes.active() or began - last >= float(board.own.get("idle_seconds", 30)) or not last:
                    status, picture = board.status(), board.eye.now() if board.looking() and board.watched_remotely() else None
                    await remote.show(picture)          # first, so that the snapshot never speaks of a picture that is not there yet
                    await remote.push(status)
                    last = began
                else:
                    await remote.show(None)
                    await remote.say("?")
                if failures:
                    log.info("remote page: uploading again")
                failures = 0
                watched = time.time() - remote.read_at < 15 or scenes.active()
                await asyncio.sleep(max(0.05, (float(board.own.get("watched_seconds", 1)) if watched else 3.0) - (time.monotonic() - began)))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failures += 1
                if failures in (1, 5) or failures % 200 == 0:
                    log.warning("remote page: %s", e)
                await asyncio.sleep(min(120, 10 * failures))
    finally:
        remote.close()


async def keep(board: Board) -> None:
    turn = 0
    while True:
        board.tick()
        turn += 1
        if turn % 60 == 0:
            board.remember()
        await asyncio.sleep(1)


def make_droids_app(board: Board, token: str) -> Any:
    from aiohttp import web

    async def model(request):
        if token and request.query.get("token") != token and request.cookies.get("jarvis_hud") != token:
            return web.Response(status=401)
        path = model_files().get(request.match_info["name"])
        return web.FileResponse(path, headers={"Cache-Control": "private, max-age=3600"}) if path else web.Response(status=404)

    async def sight(request):
        if token and request.query.get("token") != token and request.cookies.get("jarvis_hud") != token:
            return web.Response(status=401)
        picture = board.eye.now()
        return web.Response(status=200 if picture else 404, body=picture, headers={"Cache-Control": "no-store"}, content_type="image/jpeg" if picture else "text/plain")
    app = make_app(board, token, PAGE)
    app.router.add_get("/sight.jpg", sight)
    app.router.add_get(r"/{name:[\w.-]+\.(?:pack|txt)}", model)
    return app


async def run(cfg: dict) -> None:
    from aiohttp import web

    own, token = cfg.get("droids") or {}, os.environ.get("HUD_TOKEN", "")
    host, port = own.get("bind", "0.0.0.0"), int(own.get("port", 8795))
    if not token and host not in ("127.0.0.1", "localhost"):
        log.warning("HUD_TOKEN is not set: serving the display on this computer only")
        host = "127.0.0.1"
    board = Board(cfg)
    rcfg, key = own.get("remote") or {}, os.environ.get("HUD_REMOTE_KEY", "")
    if rcfg.get("enabled") and key:
        board.remote = Stream(rcfg, key)
    elif rcfg.get("enabled"):
        log.warning("remote page is off: HUD_REMOTE_KEY is not in .env")
    runner = web.AppRunner(make_droids_app(board, token), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("droids display at http://<this-computer>:%d/%s", port, "?token=…" if token else "")
    tasks = [asyncio.ensure_future(t) for t in (board.r1.run(board.watched), board.eye.run(board.looking), board.arm.run(board.watched), keep(board), publish_local(board))]
    if board.remote:
        tasks.append(asyncio.ensure_future(publish_remote(board)))
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        board.remember()
        await runner.cleanup()


async def once(cfg: dict) -> dict:
    """Both robots once, for `python -m droids --once`."""
    board = Board(cfg, memory=None)
    tasks = [asyncio.ensure_future(d.run(lambda: True)) for d in (board.r1, board.arm)]
    for _ in range(80):
        await asyncio.sleep(0.25)
        if all(d.live() or not on for d, on in ((board.r1, board.r1.command), (board.arm, board.arm.url))):
            break
    board.tick()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return board.status()
