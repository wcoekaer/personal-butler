"""Lutron RadioRA 2: which lights are on, read from the main repeater (feeds.lutron; opt-in).

The repeater offers two things on the home network:
  - http://<host>/DbXmlInfo.xml, without signing in: every room, output and keypad, with the number
    ("integration id") each one has in the text protocol;
  - Telnet on port 23, with a login (LUTRON_USERNAME, LUTRON_PASSWORD): "?OUTPUT,2,1" asks for the level of output 2,
    and every change in the house arrives by itself as "~OUTPUT,2,1,75.00".

The same protocol also moves things, and some outputs are not lights: a repeater may switch inverters, or press the button
of a garage door opener. So this module reads, with two exceptions:
  - put(), for lights.py: sets a light that is named in `may_switch`. It refuses relays, shades and fans, whatever `ignore` leaves out,
    and everything in a garage or with an inverter, a charger or a plug in its name, even when it is on that list;
  - pulse(), for garage.py: takes a relay by its exact name and refuses anything the repeater does not list as a pulsed relay.
A button pressed on a keypad on the wall is passed on too (on_press): somebody is in that room.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import fnmatch
import logging
import os
import re
import time
import xml.etree.ElementTree as ElementTree
from typing import Callable, Dict, List, Optional, Tuple

import feeds
from feeds import Feed

log = logging.getLogger("jarvis")

RELAY = "CCO_PULSED"
NEVER = re.compile(r"garage|inverter|charger|rf ?plug|outlet|relay|opener|pump|heater|\block\b", re.I)      # by name, never switched
NOT_A_LIGHT = re.compile(r"CCO|SHADE|FAN|MOTOR|DRAPE|BLIND", re.I)                                          # by kind, never switched
KEYPAD = "SEETOUCH_KEYPAD"
SIGN_IN_S, ANSWER_S = 8.0, 4.0
REFUSAL_S = 0.7             # a refused order is answered with ~ERROR within this time
LAYOUT_DAYS = 1.0
LAYOUT_S = 90             # the repeater sends its layout slowly: 230 KB took 22 seconds


def clock_time(at: dt.datetime) -> str:
    return at.strftime("%-I %p" if at.minute == 0 else "%-I:%M %p")


class Link:
    """One signed-in connection. heard(line) gets every line the repeater sends."""

    def __init__(self, host: str, port: int, heard: Callable[[str], None]):
        self.host, self.port, self.heard = host, port, heard
        self.writer: Optional[asyncio.StreamWriter] = None
        self.task: Optional[asyncio.Task] = None

    @property
    def up(self) -> bool:
        return self.writer is not None

    async def open(self) -> None:
        await self.close()
        reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), SIGN_IN_S)
        try:
            await asyncio.wait_for(self._sign_in(reader, writer), SIGN_IN_S)
        except BaseException:
            writer.close()
            raise
        self.writer = writer
        self.task = asyncio.ensure_future(self._listen(reader, writer))
        self.send("#MONITORING,5,1")     # tell this connection about every light that changes
        self.send("#MONITORING,3,1")     # and about every button that is pressed

    async def _sign_in(self, reader, writer) -> None:
        await reader.readuntil(b"login: ")
        writer.write(os.environ["LUTRON_USERNAME"].encode() + b"\r\n")
        await reader.readuntil(b"password: ")
        writer.write(os.environ["LUTRON_PASSWORD"].encode() + b"\r\n")
        seen = b""
        while b"NET>" not in seen:
            more = await reader.read(256)
            seen += more
            if not more or b"login" in seen:
                raise RuntimeError("sign-in refused by the Lutron repeater (LUTRON_USERNAME, LUTRON_PASSWORD)")

    async def _listen(self, reader, writer) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                text = re.sub(r"[A-Z]NET>|\0", " ", line.decode("ascii", "replace")).strip()
                if text:
                    self.heard(text)
        except (OSError, ValueError) as e:
            log.info("lutron: connection lost (%s)", type(e).__name__)
        finally:
            if self.writer is writer:
                self.writer = None
            writer.close()

    def send(self, line: str) -> None:
        if self.writer is None:
            raise RuntimeError("no connection to the Lutron repeater")
        self.writer.write(line.encode("ascii") + b"\r\n")

    async def close(self) -> None:
        task, self.task, self.writer = self.task, None, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class LutronLights(Feed):
    name = "lutron"
    opt_in = True
    requires_env = ("LUTRON_USERNAME", "LUTRON_PASSWORD")

    def __init__(self, cfg: dict, home: Tuple[float, float]):
        super().__init__(cfg, home)
        self.interval = float(cfg.get("poll_seconds", 120))     # changes arrive by themselves; this is the check on them
        self.link = Link(str(cfg.get("host", "")), int(cfg.get("port", 23)), self.heard)
        self.waiting: Dict[int, asyncio.Event] = {}
        self.errors = 0
        self.on_press: List[Callable[[str], None]] = []         # a keypad on the wall was used in this room

    # --- the layout ------------------------------------------------------------------------------------------
    async def fetch_layout(self, session) -> str:
        import aiohttp

        limit = aiohttp.ClientTimeout(total=LAYOUT_S)
        async with session.get("http://%s/DbXmlInfo.xml" % self.cfg["host"], timeout=limit) as r:
            if r.status != 200:
                raise RuntimeError("lutron layout HTTP %s" % r.status)
            return await r.text()

    async def layout(self, session) -> None:
        if self.state.get("outputs") and "keypads" in self.state and 0 <= time.time() - self.state.get("layout_at", 0) < LAYOUT_DAYS * 86400:
            return
        try:
            text = await self.fetch_layout(session)
        except Exception as e:
            if not self.state.get("outputs"):
                raise
            log.warning("lutron: the layout could not be renewed (%s); using yesterday's", type(e).__name__)
            self.state["layout_at"] = time.time()
            return
        outputs, keypads = {}, {}
        for area in ElementTree.fromstring(text).iter("Area"):
            for d in area.findall("DeviceGroups//Device"):
                if d.get("DeviceType") == KEYPAD:
                    keypads[d.get("IntegrationID")] = area.get("Name") or ""
            for o in area.findall("Outputs/Output"):
                outputs[o.get("IntegrationID")] = {"room": area.get("Name") or "", "name": o.get("Name") or "",
                                                   "kind": o.get("OutputType") or ""}
        if not outputs:
            raise RuntimeError("lutron: the layout lists no outputs")
        self.state.update(outputs=outputs, keypads=keypads, layout_at=time.time())

    def lights(self) -> Dict[str, dict]:
        ignore = [str(p) for p in self.cfg.get("ignore") or []]
        return {i: o for i, o in (self.state.get("outputs") or {}).items()
                if o["kind"] != RELAY and not any(fnmatch.fnmatchcase("%(room)s/%(name)s" % o, p) for p in ignore)}

    # --- reading ---------------------------------------------------------------------------------------------
    async def poll(self, session) -> None:
        if not self.cfg.get("host"):
            raise RuntimeError("lutron: set feeds.lutron.host")
        await self.layout(session)
        if not self.link.up:
            await self.link.open()
        try:
            for i in self.lights():
                answered = self.waiting[int(i)] = asyncio.Event()
                self.link.send("?OUTPUT,%d,1" % int(i))
                await asyncio.wait_for(answered.wait(), ANSWER_S)
        except asyncio.TimeoutError:
            await self.link.close()                  # a fresh connection next time
            raise RuntimeError("the Lutron repeater stopped answering") from None
        finally:
            self.waiting.clear()

    def heard(self, line: str) -> None:
        m = re.match(r"~OUTPUT,(\d+),1,([\d.]+)$", line)
        if m:
            levels, level = self.state.setdefault("levels", {}), float(m[2])
            was = levels.get(m[1]) or {}
            if not was or bool(was["level"]) != bool(level):
                was = {"since": dt.datetime.now().isoformat(timespec="seconds")}
            levels[m[1]] = {"level": level, "since": was["since"]}
            if int(m[1]) in self.waiting:
                self.waiting[int(m[1])].set()
        elif re.match(r"~DEVICE,\d+,\d+,3$", line):          # a button went down
            room = (self.state.get("keypads") or {}).get(line.split(",")[1])
            for listener in self.on_press if room is not None else []:
                listener(room)
        elif line.startswith("~ERROR"):
            self.errors += 1
            log.warning("lutron: the repeater answered %s", line[:40])

    async def close(self) -> None:
        await self.link.close()

    # --- what is on ------------------------------------------------------------------------------------------
    def fresh(self, now: dt.datetime) -> bool:
        return bool(self.ok_at) and (now - self.ok_at).total_seconds() <= self.interval * 3

    def on(self) -> List[dict]:
        levels = self.state.get("levels") or {}
        found = [dict(o, level=round(levels[i]["level"]) or 1, since=levels[i]["since"])
                 for i, o in self.lights().items() if (levels.get(i) or {}).get("level")]
        return sorted(found, key=lambda x: (x["room"], x["name"]))

    def status(self, now: dt.datetime) -> dict:
        """For the display and for questions: rooms with a light on."""
        known, rooms = self.fresh(now), {}
        for x in self.on() if known else []:
            rooms.setdefault(x["room"], []).append(x["name"] + ("" if x["level"] >= 100 else " %d%%" % x["level"]))
        return {"total": len(self.lights()), "known": known, "on": [{"room": r, "lights": n} for r, n in rooms.items()]}

    def lines(self, now: dt.datetime) -> List[str]:
        """For briefings, in the evening only: outdoor and garage lights that have been on since daytime."""
        c = self.cfg.get("left_on") or {}
        if not c or not self.fresh(now) or not str(c.get("from", "20:45")) <= now.strftime("%H:%M") <= str(c.get("to", "21:30")):
            return []
        since = now - dt.timedelta(hours=float(c.get("hours", 5)))
        left = ["%s %s (since %s)" % (x["room"], x["name"], clock_time(dt.datetime.fromisoformat(x["since"])))
                for x in self.on() if dt.datetime.fromisoformat(x["since"]) <= since
                and any(fnmatch.fnmatchcase(x["room"], str(p)) for p in c.get("areas") or [])]
        return ["- Outdoor or garage lights probably left on: " + ", ".join(left)] if left else []

    # --- what it can move ----------------------------------------------------------------------------------------
    def switchable(self, name: str) -> str:
        """The number of a light that may be switched; RuntimeError says why it may not."""
        if name not in [str(x) for x in self.cfg.get("may_switch") or []]:
            raise RuntimeError("%s is not in feeds.lutron.may_switch" % name)
        found = [(i, o) for i, o in self.lights().items() if "%(room)s/%(name)s" % o == name]
        if len(found) != 1:
            raise RuntimeError("the Lutron repeater has no single light called %r" % name)
        i, o = found[0]
        if NEVER.search(name) or NOT_A_LIGHT.search(o["kind"]):
            raise RuntimeError("%s is never switched" % name)
        return i

    def level(self, name: str) -> Optional[float]:
        """How bright a light is now, or None when that is not known."""
        found = [i for i, o in self.lights().items() if "%(room)s/%(name)s" % o == name]
        have = (self.state.get("levels") or {}).get(found[0]) if len(found) == 1 and self.link.up else None
        return have["level"] if have else None

    async def put(self, name: str, level: float) -> float:
        """Set one light to a level (0 to 100). Returns the level it was given: a lamp that can't be dimmed is on or off."""
        i = self.switchable(name)
        level = max(0.0, min(100.0, float(level)))
        if self.lights()[i]["kind"].startswith("NON_DIM") and level:
            level = 100.0
        before = self.errors
        self.link.send("#OUTPUT,%d,1,%.2f" % (int(i), level))
        await asyncio.sleep(REFUSAL_S)
        if self.errors != before:
            raise RuntimeError("the Lutron repeater refused to set %s" % name)
        return level

    async def pulse(self, name: str) -> None:
        """Press the relay called "Room/Name" once, as a push button would."""
        found = [i for i, o in (self.state.get("outputs") or {}).items() if "%(room)s/%(name)s" % o == name and o["kind"] == RELAY]
        if len(found) != 1:
            raise RuntimeError("the Lutron repeater has no single pulsed relay called %r" % name)
        before = self.errors
        self.link.send("#OUTPUT,%d,1,1" % int(found[0]))
        log.info("lutron: pressed %s", name)
        await asyncio.sleep(REFUSAL_S)
        if self.errors != before:
            raise RuntimeError("the Lutron repeater refused to press %s" % name)


feeds.FEEDS["lutron"] = LutronLights
