"""Gatekeeper: "Hey Siri, turn on Hearth Lockdown".

After a countdown that can be stopped by turning it off again, Jarvis locks every lock in Apple Home, closes garage
doors that Apple Home can close, and shuts Pandemonium's door to the internet. Then it looks at the sensors and says
what is locked and what is still open. While the lockdown lasts, a door that opens, a lock that opens and a person on a
camera take over the screens, and doors and locks are announced at any hour.

With `cars.act` the cars are locked too, their windows closed and Sentry Mode turned on (carcare.py).

It can only make the house tighter. The one order the Apple Home bridge knows is "secure"; there is none to unlock or
to open, here or in the bridge. Ending the lockdown unlocks nothing: it stops the watch and opens Pandemonium's door again.
Locks can always be opened from the inside by hand.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Callable, List, Optional

import scenes

log = logging.getLogger("jarvis.gatekeeper")

KEY = "lockdown"
ORDER, RESULT = "homekit/command", "homekit/command/result"


class Gatekeeper:
    def __init__(self, cfg: dict, journal, publish: Callable[[str, str], bool], look: Callable[[], dict], say, show, door=None, clock=time.time, cars=None):
        """publish(topic, payload) sends to the home broker; look() -> {"locks": [{"name", "state"}], "open": [names]};
        say(text, tell) speaks at any hour, and with `tell` also sends a text message; show(ev, text, seconds) puts a scene on the screens; door(shut) -> bool;
        cars(on) locks the cars and returns {name: "" or why not}, and takes back what may be taken back with on=False (carcare.py)."""
        own = cfg.get("gatekeeper") or {}
        self.enabled = bool(own.get("enabled"))
        self.countdown = max(0.0, float(own.get("countdown_seconds", 10)))
        self.wait = float(own.get("check_seconds", 25))
        self.skip = [str(s) for s in own.get("skip") or []]
        self.ignore = {str(s).lower() for s in own.get("may_be_open") or []}
        self.journal, self.publish, self.look, self.say, self.show, self.door, self.clock = journal, publish, look, say, show, door, clock
        self.cars, self.cars_task = cars, None
        self.on_change: List[Callable[[bool], None]] = []
        self.task: Optional[asyncio.Task] = None
        self.result: Optional[dict] = None
        self.order: Optional[str] = None
        self.last_scene: Optional[tuple] = None

    def picture(self, ev: dict, text: str, seconds: float) -> None:
        """The scene of this lockdown, on the screens; only when something in it changed."""
        ev = dict(ev, scene_id="lockdown-" + str(self.order))
        if (ev, text) != self.last_scene:
            self.last_scene = (ev, text)
            self.show(ev, text, seconds)

    # --- state (kept across restarts) -----------------------------------------------------------------------
    @property
    def state(self) -> dict:
        return self.journal.get(KEY) or {"on": False}

    @property
    def on(self) -> bool:
        return bool(self.state.get("on"))

    def _keep(self, on: bool, **more) -> None:
        self.journal.put(KEY, dict(more, on=on, at=self.clock()))
        for listener in self.on_change:
            listener(on)

    # --- the switch ----------------------------------------------------------------------------------------
    def set(self, on: bool) -> None:
        """From the event loop."""
        if not self.enabled:
            for listener in self.on_change:              # the switch goes back by itself
                listener(False)
            return
        if on and not self.on and not self.busy():
            self.task = asyncio.ensure_future(self._down())
        elif not on:
            counting = self.busy() and not self.on
            if self.busy():
                self.task.cancel()
            if counting or self.on:
                self.task = asyncio.ensure_future(self._lift(stopped=counting))

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def _down(self) -> None:
        self.result, self.order = None, uuid.uuid4().hex
        try:
            if self.countdown:
                text = "Locking down in %d seconds. Turn Lockdown off to stop it." % self.countdown
                self.picture({"kind": "lockdown", "title": "Locking down", "at_zero": self.clock() + self.countdown}, text, self.countdown + 20)
                self.speaking = asyncio.ensure_future(self.say(text))
                await asyncio.sleep(self.countdown)
            self._keep(True)
            if self.cars:                                       # beside the rest: a car that sleeps needs a minute, and the watch starts before that
                self.cars_task = asyncio.ensure_future(self._cars())
            sent = self.publish(ORDER, json.dumps({"do": "secure", "id": self.order, "at": self.clock(), "skip": self.skip}))
            shut = await self.door(True) if self.door else None
            until = self.clock() + self.wait
            while self.clock() < until and not (self.settled() and shut is not False):
                self.picture(self.scene(shut), "", self.wait + 20)
                await asyncio.sleep(1)
                if shut is False:                               # it did not answer; it may have been busy for a moment
                    shut = await self.door(True)
            text = self.report(sent, shut)
            self.picture(self.scene(shut, done=True), text, 60)
            await self.say(text, True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("lockdown failed")
            await self.say("Something went wrong with the lockdown. Please check the doors yourself.", True)

    async def _cars(self) -> None:
        try:
            done = await self.cars(True)
        except Exception:
            log.exception("the cars could not be locked")
            done = {"the cars": "something went wrong"}
        bad = ["%s %s not locked: %s." % (n, "are" if n == "the cars" else "is", why) for n, why in done.items() if why]
        if done and self.on:
            text = " ".join(bad) or "%s locked too, with Sentry Mode on." % (scenes.names(list(done)) + (" is" if len(done) == 1 else " are"))
            await self.say(text[:1].upper() + text[1:], bool(bad))

    async def _lift(self, stopped: bool) -> None:
        self._keep(False)
        if self.cars and not stopped:
            if self.cars_task and not self.cars_task.done():
                self.cars_task.cancel()
            self.cars_task = asyncio.ensure_future(self.cars(False))
        opened = await self.door(False) if self.door and not stopped else None          # during the countdown nothing was shut yet
        text = "Lockdown stopped." if stopped else "Lockdown is over. I haven't unlocked anything."
        if opened is False:
            text += " Pandemonium's outside door did not answer; please check it."
        self.show({"kind": "lockdown", "title": "Lockdown over"}, text, 15)
        await self.say(text)

    # --- what it finds -------------------------------------------------------------------------------------
    def heard(self, payload: str) -> None:
        """The bridge's answer to our order (from the broker's thread). Anything else is ignored."""
        try:
            d = json.loads(payload)
        except ValueError:
            return
        if isinstance(d, dict) and self.order and d.get("id") == self.order:
            self.result = d

    def still(self) -> tuple:
        """(names not locked, names open), from the sensors and not from what was ordered."""
        seen = self.look() or {}
        skip = {s.lower() for s in self.skip}
        loose = [x["name"] for x in seen.get("locks") or [] if x.get("state") != "locked" and x["name"].lower() not in skip]
        return loose, [n for n in seen.get("open") or [] if n.lower() not in self.ignore]

    def settled(self) -> bool:
        return self.result is not None and not self.still()[0]

    def scene(self, shut, done: bool = False) -> dict:
        loose, open_ = self.still()
        rows = [{"text": "%s %s" % (x["name"], "locked" if x.get("state") == "locked" else "not locked" if done else "locking"),
                 "state": "ok" if x.get("state") == "locked" else "bad" if done else ""} for x in (self.look() or {}).get("locks") or []]
        if shut is not None:
            rows.append({"text": "Pandemonium's outside door %s" % ("shut" if shut else "did not answer"), "state": "ok" if shut else "bad"})
        rows += [{"text": "%s is open" % n, "state": "bad"} for n in open_[:6 - min(5, len(rows))]]
        return {"kind": "lockdown", "title": "Locked down" if done and not loose else "Not everything is locked" if done else "Locking", "steps": rows[:8]}

    def report(self, sent: bool, shut) -> str:
        loose, open_ = self.still()
        locks = (self.look() or {}).get("locks") or []
        out = []
        if self.result is None:
            out.append("I got no answer from Apple Home%s." % (", so I could not lock anything myself" if loose or not locks else "") if sent else "I can't reach the home broker, so I could not lock anything.")
        if locks and not loose:
            out.append("Everything that locks is locked.")
        elif loose:
            out.append("%s %s not locked." % (scenes.names(loose).capitalize() if loose[0][:1].islower() else scenes.names(loose), "is" if len(loose) == 1 else "are"))
        if open_:
            out.append("Still open: %s." % scenes.names(open_, 5))
        if shut is False:
            out.append("Pandemonium's outside door did not answer.")
        return " ".join(out) or "I see no locks to check."

    # --- while it lasts --------------------------------------------------------------------------------------
    def breach(self, ev: dict) -> Optional[dict]:
        """The alert for something that must not happen during a lockdown, or None."""
        if not (self.enabled and self.on) or self.busy() or ev.get("kind") != "homekit":
            return None
        what, state, name = str(ev.get("characteristic") or ""), ev.get("text"), str(ev.get("accessory") or "a door")
        if name.lower() in self.ignore:
            return None
        if "Lock" in what and "Current" in what and state in ("unlocked", "jammed"):
            text = "%s was just %s during the lockdown." % (name, state)
        elif ("Contact" in what or "Door State" in what) and state == "open":
            text = "%s was just opened during the lockdown." % name
        else:
            return None
        return dict(ev, kind="lockdown_breach", text=text, title="Opened during lockdown" if state == "open" else "Unlocked during lockdown", room=ev.get("room") or "")
