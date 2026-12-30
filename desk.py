"""The desk: what you can ask Jarvis, and what it does with your say-so.

One place for the parts that answer or act on request, so that the Siri switches, the command line, the hidden
console and the address for a Siri Shortcut all reach the same thing:

  ask()       "What happened at two o'clock?" (reconstruct.py); "what do my agents need?" (pandemonium_link.py)
  gate        the lockdown (gatekeeper.py)
  link        questions of the coding agents, and a spoken yes or no
  foresight   the short text before you think to ask (foresight.py), looked at every few minutes
  presence    is somebody home (presence.py), and the summary when somebody comes back
  normal      is this usual at this time of day (normal.py)
  sight       what a camera saw (sight.py)
  known       is it one of us, so that there is nothing to say (known.py)
  lights      the way out during a smoke alarm, and a house that looks lived in (lights.py)
  cars        their trips, habits and reminders (cars.py)
  care        what it does to a car by itself: lock, close windows, charge, warm up (carcare.py)
  quake       what to do after an earthquake that was strong here (quake.py)
  wildfire    one plan from the fires, the wind, the air, the roads and the cars (wildfire.py)
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from pathlib import Path
from typing import List, Optional

import camshots
import carcare
import cars
import feeds as feedmod
import foresight
import gatekeeper
import judgment
import known
import lights
import normal
import outside
import pandemonium_link
import presence
import quake
import reconstruct
import sight
import wildfire
from tap import TAP

log = logging.getLogger("jarvis.desk")

AGENTS = re.compile(r"\b(agents?|sessions?|claude|codex|pandemonium|minions?)\b.*\b(need|wait|want|ask)|\bwhat needs me\b|\bneeds? (me|you|my)\b.*\b(agents?|sessions?)\b", re.I)
ASK_WAIT_S = 45


def state_text(status: dict, locked_down: bool = False) -> str:
    """What the house is like right now, for a question about now. Taken from the display's snapshot."""
    out: List[str] = []
    sec, w, e = status.get("security") or {}, status.get("weather") or {}, status.get("energy") or {}
    if locked_down:
        out.append("the house is in lockdown")
    if sec.get("locks"):
        out.append("locks: " + ", ".join("%s %s" % (x["name"], x.get("state")) for x in sec["locks"][:8]))
    out.append("open doors and windows: " + (", ".join(sec.get("open") or [])[:400] or "none reported"))
    for x in (sec.get("alarms") or [])[:4]:
        out.append("alarm: %s, %s, %s" % (x.get("what"), x.get("device"), x.get("at")))
    if sec.get("safety"):
        out.append("safety sensors that report trouble: " + ", ".join(sec["safety"][:4]))
    lamps = status.get("lights") or {}
    if lamps:
        out.append("lights: unknown, the light controller does not answer" if not lamps.get("known") else "lights on: " + (
            ", ".join("%s (%s)" % (x["room"], ", ".join(x["lights"])) for x in lamps["on"])[:600] or "none"))
    if e.get("soc") is not None:
        out.append("home battery %s%%, solar %s kW, house %s kW" % (e["soc"], e.get("solar_kw"), e.get("house_kw")))
    now = w.get("now") or {}
    if isinstance(now, dict) and now.get("temp") is not None:
        out.append("outside %s°F" % now["temp"])
    if w.get("rain_now"):
        out.append("it is raining")
    air = status.get("airspace") or {}
    fresh = [d for d in air.get("drones") or [] if d.get("recent")]
    if fresh:
        out.append("drones right now: " + ", ".join("%s %s %s" % (d.get("model") or "drone", d.get("distance") or "", d.get("dir") or "") for d in fresh[:4]))
    for car in (status.get("vehicles") or [])[:4]:
        if isinstance(car, dict) and car.get("battery") is not None:
            out.append("%s at %s%%%s" % (car.get("name"), car["battery"], ", charging" if car.get("charging") else ""))
    return "\n".join("- " + x for x in out)


class Desk:
    def __init__(self, j, cfg: dict, alerter):
        self.j, self.cfg, self.alerter = j, cfg, alerter
        self.tasks: set = set()
        self.asking: Optional[asyncio.Semaphore] = None
        self.link = pandemonium_link.Link(cfg)
        self.cars = cars.CarLog(cfg, j.JOURNAL, dict(getattr(getattr(j, "VEHICLES", None), "names", None) or {}))
        self.care = carcare.Care(cfg, j.JOURNAL, self.cars, carcare.Hand((cfg.get("cars") or {}).get("act") or {}), self.start, alerter.submit, self.context)
        self.gate = gatekeeper.Gatekeeper(cfg, j.JOURNAL, self.publish, self.security, self.say, self.show,
                                          door=self.link.door if self.link.enabled else None, cars=self.lock_cars if self.care.names else None)
        llm = dict(cfg.get("llm") or {}, web_search=False)
        self.ask_model = lambda prompt: j.ask_json(prompt, llm, None, timeout=ASK_WAIT_S)
        self.persona = (llm.get("_persona") or j.DEFAULT_PERSONA).replace("{assistant}", cfg.get("assistant_name") or "Hearth")
        self.foresight = foresight.Foresight(cfg, j.JOURNAL, self.ask_model, self.text_message)
        if j.MQTT:
            j.MQTT.handlers[gatekeeper.RESULT] = self.gate.heard
        self.gateway = None                                    # the UniFi gateway, read only (gateway_watch)
        self.presence = presence.Presence(cfg, j.JOURNAL)
        self.presence.on_change.append(self.came_or_went)
        self.presence.driving = self.cars.driving
        self.presence.on_clients.append(self.cars.on_wifi)
        self.normal = normal.Normal(cfg, j.JOURNAL)
        own = cfg.get("sight") or {}
        eyes = dict(llm, model=own.get("model") or llm.get("model"))
        self.sight = sight.Sight(cfg, j.JOURNAL, self.picture, lambda prompt, jpeg: j.ask_json(prompt, eyes, jpeg, timeout=25), alerter.submit,
                                 self.gateway_event)
        self.known = known.Known(cfg, j.JOURNAL)
        self.known.parked = self.cars.parked_at
        self.presence.on_clients.append(lambda clients, now: self.known.on_clients(clients, now, self.presence.points))
        self.sight.on_faces, self.sight.on_own_car = self.known.faces, self.known.car
        spot = (cfg.get("feeds") or {}).get("home") or {}
        sun = lambda when: outside.sun_altitude(float(spot["lat"]), float(spot["lng"]), when) if spot else 0.0     # unknown: never dark
        self.lights = lights.Lights(cfg, j.JOURNAL, self.put_light, lambda name: self.lutron().level(name) if self.lutron() else None, sun)
        self.quake = quake.Quake(cfg, j.JOURNAL, self.snapshot, self.quake_facts, self.light_way, self.care.save_power, self.start, alerter.submit)

    # --- what the parts need ------------------------------------------------------------------------------
    def start(self, job) -> asyncio.Task:
        task = asyncio.ensure_future(job)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("stopped: %r", t.exception())
        task.add_done_callback(done)
        return task

    def snapshot(self) -> dict:
        import hud
        return hud.build_status(self.j, self.cfg)

    def security(self) -> dict:
        try:
            return self.snapshot().get("security") or {}
        except Exception as e:
            log.warning("the sensors could not be read: %s", type(e).__name__)
            return {}

    def publish(self, topic: str, payload: str) -> bool:
        client = self.j.MQTT.client if self.j.MQTT else None
        if not client or not client.is_connected():
            return False
        TAP.add("do", topic, payload)
        return client.publish(topic, payload, qos=0, retain=False).rc == 0

    def show(self, ev: dict, text: str, seconds: float) -> None:
        import hud
        try:
            hud.take_over(self.j, self.cfg, ev, text, seconds)
        except Exception as e:
            log.warning("no scene: %s", type(e).__name__)

    async def say(self, text: str, tell: bool = False, homepods=None) -> bool:
        """Speak now, whatever the hour: somebody asked for it. `tell`: also as a text message. True when it was played."""
        j, cfg = self.j, self.cfg
        targets = homepods or (cfg.get("homekit") or {}).get("homepods") or cfg.get("alert_homepods") or cfg.get("homepods")
        TAP.add("say", "answer", text)
        aid = j.JOURNAL.announcement("answer", "desk", text, targets) if j.JOURNAL else None
        if tell:
            self.alerter.sms.forward("alert", "lockdown", text, aid=aid)
        return await self.alerter._speak(text, targets, (cfg.get("playback") or {}).get("volume"), aid, None, True)

    def text_message(self, body: str) -> None:
        """From the thread of a foresight look."""
        loop = self.alerter.loop
        if loop and self.alerter.sms.enabled:
            asyncio.run_coroutine_threadsafe(self.alerter.sms.deliver(body, "foresight"), loop)

    # --- what happens around the house ----------------------------------------------------------------------------
    def notice(self, ev: dict, now: dt.datetime) -> Optional[asyncio.Task]:
        """Every event, before the alert rules. Writes into it whether it is usual (`usual`, `unusual`: why). Returns the look at the
        camera's picture, when there is one."""
        if lights.is_smoke(ev) and self.lights.way:
            self.start(self.lights.alarm(ev, now))
        if ev.get("kind") in quake.KINDS:
            self.quake.notice(ev, now.timestamp())
        if ev.get("kind") != "detection":
            return None
        try:
            what, why = self.normal.verdict(ev, now)
            if what:
                ev[what] = why
        except Exception as e:
            log.warning("could not tell whether this is usual: %s", type(e).__name__)
        return self.sight.notice(ev)

    async def who_is_it(self, ev: dict, found: Optional[dict], wait: float) -> tuple:
        """(delivery company, "quiet" | "with" | "", why) for a person at a camera. Looks again for `wait` seconds while nothing is known."""
        until, found = time.monotonic() + wait, found or {}
        while True:
            if self.gateway and self.presence.enabled and time.time() - self.presence.read_at > 8:       # where the phones are now, not a minute ago
                try:
                    await asyncio.wait_for(self.presence.poll(self.gateway), 3)
                except Exception as e:                    # then there is no clue from a phone, and it speaks
                    log.info("the phones could not be read (%s)", type(e).__name__)
            company = found.get("company") or self.sight.company_here()
            what, why = self.known.verdict(str(ev.get("camera_name") or ""), found.get("people"))
            left = until - time.monotonic()
            if company or what or left <= 0:
                return company, what, why
            await asyncio.sleep(min(2.0, left))

    def lutron(self):
        return (getattr(self.j, "FEEDS", None) or {}).get("lutron")

    async def put_light(self, name: str, level: float) -> float:
        feed = self.lutron()
        if not feed:
            raise RuntimeError("no lights: feeds.lutron is not set")
        TAP.add("do", "light", "%s to %d%%" % (name, level))
        return await feed.put(name, level)

    async def picture(self, ev: dict) -> Optional[bytes]:
        """What the camera that noticed something sees now. Kept in memory only."""
        j = self.j
        if ev.get("recorder"):
            feed = (j.FEEDS or {}).get("protect_nvr")
            return await feed.snapshot(ev["camera"]) if feed else None
        mac = j.SHOTS.mac_for(ev) if j.SHOTS else None
        if not mac:
            return None
        return await asyncio.to_thread(camshots.fetch_snapshot, self.cfg["mqtt"], j.SHOTS.topic.replace("{mac}", mac), 2.0, 8.0)

    async def gateway_event(self, eid: str) -> dict:
        if not self.gateway or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", eid):
            raise RuntimeError("no gateway")
        return await self.gateway.get(sight.EVENT + eid)

    async def known_cars(self) -> List[dict]:
        """The vehicles of the last weeks, from the gateway's own records."""
        end = int(time.time() * 1000)
        out: List[dict] = []
        for week in range(4):
            until = end - week * 7 * 86400000
            out += await self.gateway.get("%s?start=%d&end=%d&limit=500&types=smartDetectZone" % (sight.EVENT.rstrip("/"), until - 7 * 86400000, until))
        return [e for e in out if isinstance(e, dict)]

    async def gateway_watch(self) -> None:
        """One read-only session with the UniFi gateway: which phones are here, and what it read of a car."""
        if self.sight.enabled:                           # built now, not while the first visitor waits
            self.start(asyncio.to_thread(sight.helper))
        wants_cars = self.sight.enabled and self.sight.car_cameras
        if not self.presence.enabled and not wants_cars:
            return
        import aiohttp
        from netwatch import unifi

        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=aiohttp.ClientTimeout(total=30)) as session:
            self.gateway = unifi.Gateway(session, self.cfg.get("netwatch") or {})
            if wants_cars:
                self.start(self.learn_cars())
            if self.presence.enabled:
                await self.presence.run(self.gateway)
            await asyncio.Event().wait()                 # keep the session for the cars

    async def learn_cars(self) -> None:
        while True:
            try:
                n = await self.sight.learn(self.known_cars)
                if n:
                    log.info("sight: %d cars were here in the last weeks", n)
                return
            except Exception as e:
                log.warning("sight: the cars of the last weeks could not be read (%s)", type(e).__name__)
                await asyncio.sleep(900)

    def came_or_went(self, home: bool, began: float) -> None:
        self.alerter.submit({"kind": "presence", "text": "somebody came home" if home else "everybody left"})
        if home:
            if self.really_back(began, dt.datetime.now()):
                self.start(self.lights.welcome(dt.datetime.now()))
            self.start(self.welcome(began))

    def really_back(self, began: float, now: dt.datetime) -> bool:
        """Good enough for the lights? A phone asleep on the nightstand can be off the Wi-Fi for a while: at night a car has to be back too."""
        if now.timestamp() - began < 1800:
            return False
        return 6 <= now.hour < 23 or self.cars.on_the_road(now.timestamp())

    async def welcome(self, began: float) -> bool:
        """Back home: what happened in the meantime, in a few sentences. True when something was said."""
        c, j = self.cfg.get("presence") or {}, self.j
        gone = time.time() - began
        if not c.get("catch_up", True) or gone < 60 * float(c.get("catch_up_after_minutes", 45)):
            return False
        await asyncio.sleep(float(c.get("catch_up_wait_seconds", 120)))         # shoes off first
        now = dt.datetime.now()
        if not self.presence.state() == "home" or (j.QUIET and j.QUIET.active(now)) or not presence.within(
                now, str(c.get("catch_up_from", "07:00")), str(c.get("catch_up_to", "22:00"))):
            return False
        lines = presence.meantime(j.JOURNAL.events(began, limit=600), j.JOURNAL.announcements(began, limit=100), j.NOBODY_HOME)
        if not lines:
            return False
        prompt = presence.CATCH_UP.format(persona=self.persona, listener=self.cfg.get("listener_name") or "Somebody", gone=presence.gone_for(gone),
                                          lines="\n".join("- " + x.replace("<", "‹").replace(">", "›") for x in lines))
        try:
            say = json.loads(re.search(r"\{.*\}", await asyncio.to_thread(self.ask_model, prompt), re.S).group(0)).get("say")
        except Exception as e:
            log.warning("no summary of the time away (%s)", type(e).__name__)
            return False
        if not isinstance(say, str) or not say.strip() or len(say) > 700:
            return False
        normal_speakers = self.cfg.get("alert_homepods") or self.cfg.get("homepods")
        return await self.say(say.strip(), homepods=self.presence.speakers(normal_speakers))

    def look_at_cars(self, values: dict) -> None:
        """Once a minute, from the maintenance loop: the cars' own data beside the house's."""
        if not self.cars.enabled:
            return
        s = self.snapshot()
        energy, sky = s.get("energy") or {}, s.get("weather") or {}
        rain = "it's raining" if sky.get("rain_now") else "rain is on its way" if sky.get("rain_in_min") is not None else ""
        around = {"soc": energy.get("soc"), "solar_kw": energy.get("solar_kw"), "house_kw": energy.get("house_kw"), "rain": rain,
                  "phones_home": self.presence.state() == "home"}
        now = time.time()
        self.care.now = now
        for ev in self.cars.check(values, now, around):
            if not self.care.takes(ev):
                self.alerter.submit(ev)
        self.care.look(now, around)

    async def lock_cars(self, on: bool) -> dict:
        return await self.care.lockdown() if on else await self.care.lifted() or {}

    # --- earthquakes --------------------------------------------------------------------------------------------
    async def light_way(self) -> None:
        if not self.presence.away():
            await self.lights.light_way(dt.datetime.now())

    def quake_facts(self) -> dict:
        now, feed = dt.datetime.now(), (getattr(self.j, "FEEDS", None) or {}).get("tsunami")
        fresh = bool(feed and feed.ok_at) and (now - feed.ok_at).total_seconds() < max(3 * feed.interval, 1800)
        return dict(self.fire_facts(), tsunami=["%s, %s" % (x["label"], x["value"]) for x in feed.hud_items(now)] if fresh else None)

    def check_quake(self) -> None:
        import hud
        now, feed = time.time(), (getattr(self.j, "FEEDS", None) or {}).get("earthquakes")
        self.quake.look(now, dict(feed.state.get("seen") or {}) if feed else {})
        plan, on = self.quake.scene(now), hud.current_focus()
        if plan and (not on or on.get("kind") == plan["kind"]):                 # it doesn't push away what is said right now
            self.show(plan, plan["text"], 75)

    # --- wildfire -----------------------------------------------------------------------------------------------
    def fire_facts(self) -> dict:
        """What the plan rests on; what can't be read is said to be unknown."""
        j, now, s = self.j, dt.datetime.now(), self.snapshot()
        feeds = getattr(j, "FEEDS", None) or {}
        spot = (self.cfg.get("feeds") or {}).get("home") or {}
        fires, sky, forecast, warnings = (feeds.get(k) for k in ("wildfires", "satellite_fires", "forecast", "weather_alerts"))
        fresh = lambda f: bool(f and f.ok_at) and (now - f.ok_at).total_seconds() < max(3 * f.interval, 3600)
        t = getattr(j, "TRAFFIC", None)
        roads_known = bool(t) and time.time() - min(t.last_events_ok, t.last_closures_ok) < 3 * 60 * float(t.tcfg.get("closures_poll_minutes", 20))
        roads = [{"text": x["text"], "miles": x.get("miles"), "dir": feedmod.bearing_word(float(spot["lat"]), float(spot["lng"]), x["point"][1], x["point"][0])
                  if spot and x.get("point") else ""} for x in (t.closures if roads_known else [])]
        cars_ = [dict(c, charging=str(c.get("charging")) in ("Charging", "Complete", "True")) for c in s.get("vehicles") or [] if c.get("name")]
        for c in cars_:
            where = self.cars.home(c["name"])
            if where is not None:
                c["home"] = where
        rows = j.JOURNAL.events(time.time() - 12 * 3600, limit=2000) if j.JOURNAL else []
        periods = forecast.state.get("periods") if fresh(forecast) else None
        return {"fires": list(fires.state.get("fires", {}).values()) if fresh(fires) else [], "fires_known": fresh(fires),
                "hotspots": [{"miles": r["miles"], "dir": sky.direction(r["lat"], r["lng"])} for r in sky.recent(24)] if sky else [],
                "wind": periods[0].get("wind") if periods else "", "aqi": (s.get("weather") or {}).get("aqi"),
                "closures": roads, "roads_known": roads_known, "soc": (s.get("energy") or {}).get("soc"), "cars": cars_,
                "orders": wildfire.orders(rows, time.time()),
                "red_flag": wildfire.red_flag(list(warnings.state.get("active", {}).values()) if warnings else [])}

    def fire_plan(self) -> dict:
        return wildfire.plan(self.fire_facts(), self.cfg.get("wildfire"))

    def check_fire(self) -> Optional[dict]:
        """Say the plan by itself when it gets serious, and again only when the fire is another one or came nearer."""
        if not (self.cfg.get("wildfire") or {}).get("enabled") or not self.j.JOURNAL:
            return None
        p = self.fire_plan()
        self.care.fire(p, time.time())
        mark, last = wildfire.mark(p), self.j.JOURNAL.get("wildfire") or ""
        if mark == last or p["level"] not in ("ready", "go"):
            if p["level"] not in ("ready", "go") and last:
                self.j.JOURNAL.put("wildfire", "")
            return None
        self.j.JOURNAL.put("wildfire", mark)
        fire = p["fire"] or {}
        ev = {"kind": "wildfire_plan", "level": p["level"], "text": p["text"], "steps": [{"text": x, "state": ""} for x in p["steps"][:8]], "dir": fire.get("dir", ""),
              "title": "Evacuation notice" if p["level"] == "go" else "Wildfire nearby"}
        if fire.get("miles") is not None:
            ev["miles"] = fire["miles"]
        self.alerter.submit(ev)
        return p

    async def minute(self) -> None:
        """Once a minute: the lights of an empty house, whether a fire got serious, and the house after an earthquake."""
        while True:
            for what, job in (("lights", lambda: self.lights.tick(self.presence.away_for(), dt.datetime.now())),
                              ("welcome lights", lambda: self.lights.goodnight(dt.datetime.now())), ("wildfire", self.check_fire), ("earthquake", self.check_quake)):
                try:
                    result = job()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as e:
                    log.warning("the %s check failed (%s)", what, e)
            await asyncio.sleep(60)

    # --- questions ------------------------------------------------------------------------------------------
    async def ask(self, question: str) -> dict:
        """{"text", "rows"}: the answer, and the lines it rests on."""
        question = " ".join(str(question or "").split())[:400]
        if not question:
            return {"text": "Ask me something, like: what happened at two o'clock?", "rows": []}
        TAP.add("do", "question", question)
        if self.link.enabled and AGENTS.search(question):
            return {"text": (await self.link.needs())[0], "rows": []}       # read on a screen, so a voice cannot answer it
        if wildfire.about(question):
            return {"text": self.fire_plan()["text"], "rows": []}
        if self.asking is None:
            self.asking = asyncio.Semaphore(2)
        async with self.asking:
            state = state_text(self.snapshot(), self.gate.on) + self.presence.line() + self.known.where() + self.cars.lines() + quake.line(self.quake)
            d = await asyncio.to_thread(reconstruct.answer, question, self.j.JOURNAL, dt.datetime.now(), self.ask_model, self.persona,
                                        self.cfg.get("listener_name") or "Somebody", state)
        rows = [d["rows"][i - 1] for i in d["used"]] or d["rows"]
        return {"text": d["text"], "rows": [{"at": r["at"], "source": r["source"], "text": reconstruct.line(r)} for r in rows[-60:]],
                "since": d["since"], "until": d["until"]}

    # --- the Siri switches -----------------------------------------------------------------------------------
    def switch(self, kind: str) -> None:
        """agents, approve, refuse or wildfire, from the event loop. Always answered aloud."""
        async def run():
            if kind == "wildfire":
                await self.say(self.fire_plan()["text"])
            elif kind == "agents":
                await self.link.aloud(self.say)
            else:
                await self.say(await self.link.answer(kind == "approve"))
        self.start(run())

    def before(self, ev: dict) -> Optional[dict]:
        """A look at every event before the alert rules see it: the alert for a broken lockdown, or None."""
        return self.gate.breach(ev)

    # --- the short text before you think to ask ----------------------------------------------------------------
    def context(self) -> dict:
        """What the calendar helper last wrote, unless that is old."""
        try:
            d = json.loads(Path(self.cfg.get("context_file", "~/Library/Caches/jarvis/context.json")).expanduser().read_text())
            age = time.time() - dt.datetime.fromisoformat(d["generated"]).timestamp()
            return d if -60 <= age <= 1800 else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def packages(self, now: dt.datetime) -> int:
        """Packages due today, as the mail told (event kind package_today)."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return self.j.JOURNAL.rows("SELECT COUNT(*) AS n FROM events WHERE kind='package_today' AND at>=?", (midnight,))[0]["n"]

    async def look_ahead(self) -> dict:
        """The facts are gathered here, on the event loop; only the thinking happens in a thread."""
        now, j = dt.datetime.now(), self.j
        facts = foresight.facts_from(self.snapshot(), self.context(), now, self.packages(now))
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        said = [str(r["text"])[:600] for r in j.JOURNAL.rows(
            "SELECT text FROM announcements WHERE at>=? AND status IN ('delivered','partial') ORDER BY at DESC LIMIT 12", (midnight,))]
        return await asyncio.to_thread(self.foresight.look, facts, said, bool(j.QUIET and j.QUIET.active(now)))

    async def run(self) -> None:
        """Look ahead every five minutes; the look itself decides whether there is anything to think about."""
        last = ""
        if self.gate.on:
            log.info("the lockdown is still on")
        if self.foresight.enabled and not self.alerter.sms.enabled:
            log.warning("foresight needs text messages (sms:); it stays silent")
            return
        while self.foresight.enabled:
            await asyncio.sleep(300)
            try:
                d = await self.look_ahead()
                if d.get("sent"):
                    log.info("foresight: one text sent")
                    TAP.add("say", "text message", d["sent"])
                elif d["why"] != last:
                    TAP.add("hold", "text message", "I looked ahead", d["why"])
                last = d.get("why", "")
            except Exception:
                log.exception("the look ahead failed")
