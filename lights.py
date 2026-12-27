"""Lights: the way out during a smoke alarm at night, and a house that looks lived in when nobody is home.

Both work through the Lutron repeater (lutron.py), which switches only the outputs named in `feeds.lutron.may_switch`. It refuses
relays and anything that has to do with a garage, an inverter or a charger, whatever the settings say.

  way out    a smoke or carbon monoxide alarm while it is dark: every light in `lights.way_out` goes to full. They stay on;
             somebody has to look at the house first.
  lived in   nobody home for `after_minutes` and it is dark: one or two of the lights in `lights.lived_in` are on, another one every hour
             or so, until bedtime. Only lights that were off are used, and only those are switched off again.
  welcome    somebody comes home in the dark: the lights in `lights.welcome` that are off go on, and off again after `minutes` when
             nobody touched them.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import random
from typing import Awaitable, Callable, Dict, List, Optional

log = logging.getLogger("jarvis.lights")

KEY, HELLO = "lights:lived_in", "lights:welcome"
DARK = -1.0                                 # the sun's height in degrees; below this it is dark enough
SMOKE = ("smoke", "carbon monoxide", "co alarm")


def is_smoke(ev: dict) -> bool:
    """A smoke or carbon monoxide alarm, from Protect or from Apple Home. Not a leak, not a tamper."""
    if ev.get("kind") == "alarm":
        return any(w in str(ev.get("detail") or "").lower() for w in SMOKE)
    return ev.get("kind") == "homekit" and ev.get("text") == "DETECTED" and \
        any(w in str(ev.get("characteristic") or "").lower() for w in SMOKE)


def clock(value, default: str) -> dt.time:
    h, m = str(value or default).split(":")
    return dt.time(int(h), int(m))


class Lights:
    """`put(name, level)` moves one light, `level(name)` reads one (None: unknown), `sun(when)` is the sun's height."""

    def __init__(self, cfg: dict, journal, put: Callable[[str, float], Awaitable[float]], level: Callable[[str], Optional[float]],
                 sun: Callable[[dt.datetime], float]):
        c = cfg.get("lights") or {}
        self.way = [str(x) for x in (c.get("way_out") or {}).get("lights") or []]
        own = c.get("lived_in") or {}
        self.rooms = [str(x) for x in own.get("lights") or []] if own.get("enabled") else []
        self.after_s = 60 * float(own.get("after_minutes", 60))
        self.until, self.bright = clock(own.get("until"), "22:45"), float(own.get("level", 60))
        hello = c.get("welcome") or {}
        self.hello, self.hello_level = [str(x) for x in hello.get("lights") or []], float(hello.get("level", 80))
        self.hello_s = 60 * float(hello.get("minutes", 20))
        self.journal, self.put, self.level, self.sun = journal, put, level, sun

    # --- the way out -----------------------------------------------------------------------------------------
    async def alarm(self, ev: dict, now: dt.datetime) -> List[str]:
        """The lights that were switched on for this event."""
        return await self.light_way(now) if is_smoke(ev) else []

    async def light_way(self, now: dt.datetime) -> List[str]:
        """Every light of the way out to full when it is dark. They stay on."""
        if not self.way or self.sun(now) > DARK:
            return []
        done = await asyncio.gather(*(self.put(name, 100) for name in self.way), return_exceptions=True)
        lit = [name for name, r in zip(self.way, done) if not isinstance(r, BaseException)]
        for name, r in zip(self.way, done):              # one that fails doesn't keep the others dark
            if isinstance(r, BaseException):
                log.warning("way out: %s did not go on (%s)", name, r)
        log.info("way out: %d of %d lights on", len(lit), len(self.way))
        return lit

    # --- lived in --------------------------------------------------------------------------------------------
    def plan(self, now: dt.datetime) -> List[str]:
        """Which lights are on at this moment. The same all through a part of the evening, different every day."""
        if not self.rooms or self.sun(now) > DARK or now.time() < dt.time(12, 0):
            return []                                    # by day, and after midnight: nobody would be up
        day = random.Random(now.strftime("%Y-%m-%d"))
        bedtime = dt.datetime.combine(now.date(), self.until) + dt.timedelta(minutes=day.randint(-20, 20))
        if now >= bedtime:
            return []
        shift = day.randint(0, 54)
        part = (now.hour * 60 + now.minute + shift) // 55
        pick = random.Random("%s/%d" % (now.date(), part))
        return pick.sample(self.rooms, min(len(self.rooms), pick.choice((1, 2, 2))))

    async def tick(self, away_s: float, now: dt.datetime) -> None:
        """Every minute. `away_s`: how long nobody has been home (0: somebody is, or it is unknown)."""
        if not self.rooms or not self.journal:
            return
        mine: Dict[str, float] = self.journal.get(KEY) or {}
        before = dict(mine)
        if away_s <= 0:
            if mine:                                     # somebody is back: what is on stays on, and is theirs now
                self.journal.put(KEY, {})
            return
        want = self.plan(now) if away_s >= self.after_s else []
        for name in [n for n in mine if n not in want]:
            level = self.level(name)
            if level is None:
                continue                                 # try again when the lights can be read
            if abs(level - mine[name]) <= 2:             # untouched since: ours to switch off
                if await self._move(name, 0) is None:
                    continue
            mine.pop(name)
        for name in want:
            if name not in mine and self.level(name) == 0:
                given = await self._move(name, self.bright)
                if given is not None:
                    mine[name] = given
        if mine != before:
            self.journal.put(KEY, mine)

    # --- welcome ---------------------------------------------------------------------------------------------
    async def welcome(self, now: dt.datetime) -> List[str]:
        """Somebody just came home."""
        if not self.hello or not self.journal or self.sun(now) > DARK:
            return []
        lit = {}
        for name in self.hello:
            if self.level(name) == 0:
                given = await self._move(name, self.hello_level)
                if given is not None:
                    lit[name] = given
        if lit:
            self.journal.put(HELLO, {"until": now.timestamp() + self.hello_s, "lights": lit})
        return list(lit)

    async def goodnight(self, now: dt.datetime) -> None:
        """Every minute: the welcome lights go off again when their time is up and nobody touched them."""
        kept = (self.journal.get(HELLO) if self.journal else None) or {}
        if not kept or now.timestamp() < kept["until"]:
            return
        for name, given in kept["lights"].items():
            level = self.level(name)
            if level is not None and abs(level - given) <= 2:
                await self._move(name, 0)
        self.journal.put(HELLO, {})

    async def _move(self, name: str, level: float) -> Optional[float]:
        """The level it got, or None when it did not work."""
        try:
            given = await self.put(name, level)
            log.info("light: %s to %d%%", name, given)
            return given
        except Exception as e:
            log.warning("light: %s could not be moved (%s)", name, e)
            return None
