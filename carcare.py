"""Car care: the few things Jarvis does to a car by itself, instead of only saying them.

Only for the cars named in `cars.act.cars`, and only through the gate on the host with the Tesla login (tools/car-gate), which knows no
order to unlock, open or start a car, and refuses while it is driving or somebody is in it. What fails here is said the old way.

  rain       a window is open and it rains or will within the hour: close the windows, also of a car that sleeps
  night      from `night` on, a car that isn't away and is unlocked or has a window open: lock it, close the windows
  away       parked unlocked away from home (the reminder of cars.py): lock it
  house      it charges while the house battery is low: pause, and go on when the house has recovered. Never below `keep_percent`, or
             what tomorrow usually asks
  sun        the house battery is full, there is sun to spare and a car is plugged in but not charging: charge it with just that
  leaving    before the first appointment that has a place, or before the usual time: warm up or cool down a cabin that is cold or hot
  fire       a wildfire is near: charge the car of the plan to full, and put `wildfire.go_to` on its screen
  quake      a major earthquake: stop charging at home for a day, to spare the house battery. Never below what the car needs
  lockdown   lock, close the windows, Sentry Mode on; off again afterward when it was off before

Said aloud (event kinds car_done and car_fire): rain, away, house, leaving, fire, quake. Only written down (car_care): night, sun, and what is put back.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional

from tap import TAP

log = logging.getLogger("jarvis.carcare")

KEY = "carcare"
MIN = 60
FULL_LIMIT = 100


class Hand:
    """Reaches the gate over SSH. The key can start nothing there but the gate."""

    def __init__(self, c: dict):
        s = c.get("ssh") or {}
        self.to = "%s@%s" % (s.get("user", "opc"), s.get("host", ""))
        self.args = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "IdentitiesOnly=yes",
                     "-i", str(Path(s.get("key", "~/.ssh/jarvis-car")).expanduser()), self.to]

    async def __call__(self, car: str, do: str, **args) -> dict:
        """{"ok", "why", "state"}; never raises."""
        p = None
        try:
            p = await asyncio.create_subprocess_exec(*self.args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(p.communicate(json.dumps(dict(args, car=car, do=do)).encode()), 150)
            d = json.loads(out)
            return d if isinstance(d, dict) and "ok" in d else {"ok": False, "why": "a strange answer"}
        except (OSError, ValueError, asyncio.TimeoutError) as e:
            return {"ok": False, "why": "the gate did not answer (%s)" % type(e).__name__}
        finally:
            if p and p.returncode is None:
                p.kill()


def clock(value, default: str) -> dt.time:
    h, m = str(value or default).split(":")
    return dt.time(int(h), int(m))


class Care:
    """`hand(car, do, **args)` gives one order; `start(job)` runs one beside the rest; `submit(event)` tells; `context()` is the calendar."""

    def __init__(self, cfg: dict, journal, cars, hand, start: Callable[[Awaitable], object], submit: Callable[[dict], None], context: Callable[[], dict]):
        c = (cfg.get("cars") or {}).get("act") or {}
        self.enabled = bool(c.get("enabled")) and cars.enabled
        self.names = [str(n) for n in c.get("cars") or [] if n in cars.names.values()] if self.enabled else []
        self.night, self.morning = clock(c.get("night"), "22:00"), clock(c.get("night_until"), "06:00")
        self.grace = MIN * float(c.get("grace_minutes", 5))
        self.keep = float(c.get("keep_percent", 50))
        self.cold, self.hot = float(c.get("cold_f", 55)), float(c.get("hot_f", 82))
        self.before = MIN * float(c.get("before_minutes", 40))
        self.off = {str(x) for x in c.get("not") or []}                       # parts that are switched off
        self.go_to = str((cfg.get("wildfire") or {}).get("go_to") or "")
        self.cars, self.journal, self.hand, self.start, self.submit, self.context = cars, journal, hand, start, submit, context
        self.memory: Dict[str, dict] = (journal.get(KEY) if journal and self.enabled else None) or {}
        self.busy: Dict[str, str] = {}
        self.fire_level: Optional[str] = None                               # None: not looked yet, "": no fire near

    # --- giving orders ------------------------------------------------------------------------------------------
    def of(self, name: str) -> dict:
        return self.memory.setdefault(name, {})

    def save(self) -> None:
        self.journal.put(KEY, self.memory)

    async def do(self, name: str, what: str, **args) -> dict:
        TAP.add("do", "car", "%s: %s%s" % (name, what.replace("_", " "), " %s" % args["value"] if type(args.get("value")) is int else ""))
        d = await self.hand(name, what, **args)
        log.info("%s: %s %s", name, what, "done" if d["ok"] else "not done: %s" % d.get("why"))
        s = d.get("state")
        if s and self.cars.state.get(name):                                 # newer than the broker's last word
            self.cars.heard(name, s)
        return d

    def tell(self, name: str, text: str, aloud: bool = True) -> None:
        self.submit({"kind": "car_done" if aloud else "car_care", "device": name, "vehicle": name, "text": text})

    def run(self, name: str, part: str, job: Callable[[], Awaitable[bool]], again: float = 30 * MIN) -> bool:
        """One thing at a time for each car. What didn't work is tried again after a while."""
        if name in self.busy or part in self.off or time_of(self.of(name), part) > self.now:
            return False
        self.busy[name] = part

        async def go():
            ok = False
            try:
                ok = await job()
            finally:
                self.busy.pop(name, None)
                self.of(name).setdefault("wait", {})[part] = 0 if ok else self.now + again
                self.save()
        self.start(go())
        return True

    # --- instead of a reminder ------------------------------------------------------------------------------------
    def takes(self, ev: dict) -> bool:
        """An event of cars.py that can be mended instead of said. When that fails, it is said after all."""
        name, about = ev.get("vehicle"), ev.get("about")
        if name not in self.names:
            return False
        if about == "windows" and ev.get("rain"):
            return "rain" not in self.off                                   # look() is at it, and says so when it can't
        if about == "unlocked":
            return self.run(name, "away", lambda: self.lock_away(name, ev))
        if about == "house" and not self.fire_level:
            s, m = self.cars.state[name], self.of(name)
            if (s.get("soc") or 0) >= self.needs(name) and self.now - (m.get("paused") or {}).get("at", 0) > 6 * 3600:
                return self.run(name, "house", lambda: self.pause(name, ev))
        return False

    async def lock_away(self, name: str, ev: dict) -> bool:
        d = await self.do(name, "lock")
        if d["ok"]:
            if d["why"] != "already":
                self.tell(name, "%s was not locked, and it's not at home. I locked it" % name)
        elif d["why"] != "somebody is in it" and d["why"] != "it is driving":
            self.submit(ev)
        return d["ok"]

    def needs(self, name: str) -> float:
        """The least charge to leave in it: `keep_percent`, or enough for what tomorrow usually asks."""
        s, now = self.cars.state[name], dt.datetime.fromtimestamp(self.now)
        usual = self.cars.habit(name, now.date() + dt.timedelta(days=1), self.now)
        per = (s.get("range") or 0) / s["soc"] if s.get("soc") else 0
        return max(self.keep, min(90.0, (usual["miles"] * 1.5 + 20) / per) if usual and usual["share"] >= 0.5 and per else 0)

    async def pause(self, name: str, ev: dict) -> bool:
        d = await self.do(name, "charge_stop")
        if d["ok"]:
            self.of(name)["paused"] = {"at": self.now, "on": True}
            self.tell(name, "The house battery is low, so I paused charging %s at %d%%. It goes on when the house has recovered" % (name, self.cars.state[name]["soc"]))
        else:
            self.submit(ev)
        return d["ok"]

    # --- once a minute ------------------------------------------------------------------------------------------------
    now = 0.0

    def look(self, now: float, around: dict) -> None:
        self.now = now
        for name in self.names:
            s = self.cars.state.get(name) or {}
            if not s.get("at") or name in self.busy:
                continue
            for part in (self.back, self.rain, self.at_night, self.quake, self.resume, self.sun, self.leaving):
                if part(name, s, self.of(name), around):
                    break
        self.save()

    def rain(self, name: str, s: dict, m: dict, around: dict) -> bool:
        if not around.get("rain") or "a window" not in (s.get("open") or []) or s.get("trip"):
            return False

        async def job() -> bool:
            d = await self.do(name, "close_windows")
            if d["ok"]:
                m.pop("wet", None)
                if d["why"] != "already":
                    self.tell(name, "I closed the windows of %s, because %s" % (name, around["rain"]))
            elif d["why"] not in ("somebody is in it", "it is driving") and not m.get("wet"):
                m["wet"] = True                                             # said once; it is tried again all the same
                self.submit({"kind": "car_open", "device": name, "vehicle": name, "text": "%s has a window open, %s, and I can't close it: %s" % (name, around["rain"], d["why"])})
            return d["ok"]
        return self.run(name, "rain", job, again=10 * MIN)

    def is_night(self) -> Optional[str]:
        """The evening this night belongs to, or None by day."""
        t = dt.datetime.fromtimestamp(self.now)
        if t.time() >= self.night:
            return t.date().isoformat()
        return (t.date() - dt.timedelta(days=1)).isoformat() if t.time() < self.morning else None

    def at_night(self, name: str, s: dict, m: dict, around: dict) -> bool:
        night = self.is_night()
        window, unlocked = "a window" in (s.get("open") or []), s.get("unlocked_since")        # 0 while somebody is in it
        if not night or s.get("trip") or self.cars.home(name, self.now) is False or not (unlocked or window):
            return False
        since = [x for x in (unlocked, s.get("open_since") if window else 0) if x]
        if s.get("inside") or not since or self.now - min(since) < self.grace:
            return False                                                    # they may still be unloading
        done = m.get("night") if (m.get("night") or {}).get("of") == night else {"of": night, "times": 0}
        if done["times"] >= 3:                                              # somebody wants it open tonight
            return False

        async def job() -> bool:
            did, ok = [], True
            if window:
                d = await self.do(name, "close_windows")
                ok = d["ok"]
                did += ["closed its windows"] if ok and d["why"] != "already" else []
            if unlocked:
                d = await self.do(name, "lock")
                ok = ok and d["ok"]
                did += ["locked it"] if d["ok"] and d["why"] != "already" else []
            if did:
                m["night"] = dict(done, times=done["times"] + 1)
                self.tell(name, "%s was still open for the night: I %s" % (name, " and ".join(did)), aloud=False)
            return ok
        return self.run(name, "night", job)

    def save_power(self, until: float) -> None:
        """A major earthquake (quake.py)."""
        for name in self.names:
            self.of(name)["save"] = {"from": self.now or time.time(), "until": until}
        self.save()

    def quake(self, name: str, s: dict, m: dict, around: dict) -> bool:
        """Only what charges at home right then: a car at a charger on the road, or one that is plugged in later, is somebody's wish."""
        q = m.get("save") or {}
        if not q or self.now - q["from"] > 3600:
            m.pop("save", None)
            return False
        if not s.get("charging") or s.get("trip") or m.get("sun") or self.cars.home(name, self.now) is not True or (s.get("soc") or 0) < self.needs(name):
            return False

        async def job() -> bool:
            d = await self.do(name, "charge_stop")
            if d["ok"]:
                m.pop("save", None)
                m["paused"] = {"at": self.now, "on": True, "until": q["until"]}
                self.tell(name, "I paused charging %s at %d%%, to save the house battery after the earthquake. It goes on tomorrow, unless you start it before" % (name, s["soc"]))
            return d["ok"]
        return self.run(name, "quake", job, again=5 * MIN)

    def resume(self, name: str, s: dict, m: dict, around: dict) -> bool:
        """Go on charging after a pause for the house."""
        p = m.get("paused") or {}
        if not p.get("on"):
            return False
        if not s.get("plugged") or s.get("trip") or (s.get("charging") and s["at"] > p["at"]):
            p["on"] = False                                                 # it left, or somebody started it again
            return False
        if p.get("until", 0) > self.now:
            return False                                                    # after an earthquake: not today
        if (around.get("soc") or 0) < self.cars.house_low + 15 and (s.get("soc") or 0) >= self.needs(name):
            return False

        async def job() -> bool:
            d = await self.do(name, "charge_start")
            if d["ok"] or d["why"] == "it is not plugged in":
                p["on"] = False
                self.tell(name, "%s is charging again" % name, aloud=False)
            return d["ok"]
        return self.run(name, "house", job)

    def sun(self, name: str, s: dict, m: dict, around: dict) -> bool:
        """Charge with what the roof has left over, and with no more than that."""
        spare, volts, mine = (around.get("solar_kw") or 0) - (around.get("house_kw") or 0), s.get("volts") or 240, m.get("sun")
        hour, house = dt.datetime.fromtimestamp(self.now).hour, around.get("soc")
        most = int(s.get("amps_max") or 48)
        if not mine:
            amps = min(most, int(spare * 1000 / volts))
            if not (self.cars.home(name, self.now) and s.get("charge_state") == "Stopped" and (s.get("soc") or 100) <= (s.get("limit") or 80) - 3 and 9 <= hour < 17
                    and house is not None and house >= 95 and spare >= self.cars.spare_kw and amps >= 5):
                return False

            async def begin() -> bool:
                was = s.get("amps")
                if not (await self.do(name, "amps", value=amps))["ok"]:
                    return False
                m["sun"] = {"at": self.now, "amps": amps, "was": was, "soc": s["soc"]}
                d = await self.do(name, "charge_start")
                if not d["ok"]:
                    m["sun"]["over"] = True                                 # back() puts the current back
                return d["ok"]
            return self.run(name, "sun", begin)
        if mine.get("over") or self.now - mine["at"] < 10 * MIN:
            return False
        if not s.get("charging"):
            mine["over"] = True
            return False
        left = spare + (s.get("kw") or 0)                                   # the house's use has the car in it
        amps = min(most, int(left * 1000 / volts))
        if amps < 5 or hour >= 18 or (house is not None and house < 90):
            async def end() -> bool:
                d = await self.do(name, "charge_stop")
                mine["over"] = d["ok"]
                return d["ok"]
            return self.run(name, "sun", end, again=5 * MIN)
        if abs(amps - mine["amps"]) < 4:
            return False

        async def follow() -> bool:
            d = await self.do(name, "amps", value=amps)
            mine.update(at=self.now, amps=amps if d["ok"] else mine["amps"])
            return d["ok"]
        return self.run(name, "sun", follow, again=10 * MIN)

    def back(self, name: str, s: dict, m: dict, around: dict) -> bool:
        """What was changed for a while goes back to what it was."""
        sun = m.get("sun") or {}
        if sun.get("over") and not s.get("trip"):
            async def amps() -> bool:
                d = {"ok": True} if not sun.get("was") else await self.do(name, "amps", value=int(sun["was"]))
                if d["ok"]:
                    m.pop("sun", None)
                    self.tell(name, "%s charged on spare sun, from %d%% to %d%%" % (name, sun["soc"], self.cars.state[name].get("soc") or sun["soc"]), aloud=False)
                return d["ok"]
            return self.run(name, "current", amps)
        fire = m.get("fire") or {}
        if fire and self.fire_level == "" and not s.get("trip") and self.now - fire["at"] > 6 * 3600:
            async def limit() -> bool:
                d = {"ok": True} if not fire.get("limit") else await self.do(name, "limit", value=int(fire["limit"]))
                if d["ok"]:
                    m.pop("fire", None)
                    self.tell(name, "The fire is over, so %s charges to its usual limit again" % name, aloud=False)
                return d["ok"]
            return self.run(name, "limit", limit)
        warm = m.get("warm") or {}
        if warm.get("on") and self.now - warm["at"] > self.before + 20 * MIN:
            if s.get("trip") or s.get("stopped", 0) > warm["at"]:           # it is on its way: theirs now
                warm["on"] = False
                return False

            async def cool() -> bool:
                d = await self.do(name, "climate_off")
                warm["on"] = not (d["ok"] or d["why"] in ("somebody is in it", "it is driving"))
                return not warm["on"]
            return self.run(name, "climate", cool)
        return False

    # --- before leaving --------------------------------------------------------------------------------------------------
    def departure(self, name: str) -> Optional[tuple]:
        """(when to have the cabin ready, what for) for today, or None. An appointment without a place may be a call."""
        now = dt.datetime.fromtimestamp(self.now)
        first = None
        for e in self.context().get("events") or []:
            try:
                start = dt.datetime.fromisoformat(e["start"]).replace(tzinfo=None)
            except (KeyError, TypeError, ValueError):
                continue
            place = str(e.get("location") or "")
            if start.date() == now.date() and not e.get("all_day") and place and "://" not in place and (first is None or start < first[0]):
                first = (start, str(e.get("title") or "your appointment"))
        if first:
            return first[0].timestamp() - self.before, "before " + first[1]
        usual = self.cars.habit(name, now.date(), self.now)
        if usual and usual["share"] >= 0.6 and usual["leaves"] is not None:
            at = dt.datetime.combine(now.date(), dt.time(usual["leaves"] // 60, usual["leaves"] % 60))
            return at.timestamp() - 15 * MIN, "for the time you usually leave"
        return None

    def which(self) -> Optional[str]:
        """The car they most likely take today: the one that is used most on such a day, then the fuller one."""
        def key(n):
            usual = self.cars.habit(n, dt.date.fromtimestamp(self.now), self.now)
            return (usual["share"] if usual else 0, self.cars.state[n].get("soc") or 0)
        home = [n for n in self.names if self.cars.state.get(n, {}).get("at") and self.cars.home(n, self.now)]
        return max(home, key=key) if home else None

    def leaving(self, name: str, s: dict, m: dict, around: dict) -> bool:
        t, today = dt.datetime.fromtimestamp(self.now), dt.date.fromtimestamp(self.now).isoformat()
        if not 5 <= t.hour < 21 or not around.get("phones_home") or s.get("trip") or (m.get("warm") or {}).get("of") == today or name != self.which():
            return False
        due = self.departure(name)
        if not due or not due[0] <= self.now < due[0] + 15 * MIN:
            return False

        async def job() -> bool:
            d = await self.do(name, "look", wake=True)
            inside = (d.get("state") or {}).get("inside_c")
            if inside is None:
                return False
            f = inside * 9 / 5 + 32
            m["warm"] = {"of": today, "at": self.now, "on": False}
            if self.cold <= f <= self.hot:
                return True                                                 # nice enough
            d = await self.do(name, "climate_on")
            m["warm"]["on"] = d["ok"] and d["why"] != "already"
            if m["warm"]["on"]:
                self.tell(name, "It's %d degrees in %s, so I'm %s it %s" % (round(f), name, "warming" if f < self.cold else "cooling", due[1]))
            return True
        return self.run(name, "leaving", job, again=5 * MIN)

    # --- wildfire ------------------------------------------------------------------------------------------------------------
    def fire(self, plan: dict, now: float) -> bool:
        """Every minute, with the plan as it is. Prepares its car once for each fire."""
        self.now, name = now, plan.get("car")
        self.fire_level = plan["level"] if plan["level"] in ("ready", "go") else ""
        s = self.cars.state.get(name) or {}
        if not self.fire_level or name not in self.names or not s.get("at") or self.cars.home(name, now) is False or s.get("trip") or self.of(name).get("fire"):
            return False

        async def job() -> bool:
            m, did = self.of(name), []
            if s.get("plugged"):
                was = s.get("limit") or 80
                if (await self.do(name, "limit", value=FULL_LIMIT))["ok"]:
                    m["fire"] = {"at": self.now, "limit": was if was < FULL_LIMIT else None}
                    if (await self.do(name, "charge_start"))["ok"]:
                        did.append("%s is charging to full" % name)
            if self.go_to and (await self.do(name, "route", value=self.go_to))["ok"]:
                did.append("the way out is on its screen" if did else "the way out is on the screen of %s" % name)
            if did:
                m.setdefault("fire", {"at": self.now, "limit": None})
                self.submit({"kind": "car_fire", "device": name, "vehicle": name, "text": " and ".join(did)})
            return bool(did)
        return self.run(name, "fire", job, again=15 * MIN)

    # --- lockdown ----------------------------------------------------------------------------------------------------------------
    async def lockdown(self) -> Dict[str, str]:
        """{car: "" when it is locked, else why not}. Both at once; a car that is away is locked too."""
        self.now = time.time()

        async def one(name: str) -> str:
            d = await self.do(name, "lock")
            if d["why"] in ("somebody is in it", "it is driving"):
                return d["why"]
            for what in ("close_windows", "sentry_on"):
                await self.do(name, what)
            return "" if d["ok"] else d["why"]
        done = await asyncio.gather(*(one(n) for n in self.names), return_exceptions=True)
        return {n: r if isinstance(r, str) else "something went wrong" for n, r in zip(self.names, done)}

    async def lifted(self) -> None:
        """The gate turns Sentry Mode off only where it turned it on."""
        await asyncio.gather(*(self.do(n, "sentry_off") for n in self.names), return_exceptions=True)


def time_of(memory: dict, part: str) -> float:
    return (memory.get("wait") or {}).get(part, 0)
