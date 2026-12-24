"""The desk: what you can ask Jarvis, and what it does with your say-so.

One place for the parts that answer or act on request, so that the Siri switches, the command line, the hidden
console and the address for a Siri Shortcut all reach the same thing:

  ask()       "What happened at two o'clock?" (reconstruct.py); "what do my agents need?" (pandemonium_link.py)
  gate        the lockdown (gatekeeper.py)
  link        questions of the coding agents, and a spoken yes or no
  foresight   the short text before you think to ask (foresight.py), looked at every few minutes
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

import foresight
import gatekeeper
import pandemonium_link
import reconstruct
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
        self.gate = gatekeeper.Gatekeeper(cfg, j.JOURNAL, self.publish, self.security, self.say, self.show,
                                          door=self.link.door if self.link.enabled else None)
        llm = dict(cfg.get("llm") or {}, web_search=False)
        self.ask_model = lambda prompt: j.ask_json(prompt, llm, None, timeout=ASK_WAIT_S)
        self.persona = (llm.get("_persona") or j.DEFAULT_PERSONA).replace("{assistant}", cfg.get("assistant_name") or "Hearth")
        self.foresight = foresight.Foresight(cfg, j.JOURNAL, self.ask_model, self.text_message)
        if j.MQTT:
            j.MQTT.handlers[gatekeeper.RESULT] = self.gate.heard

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
        if tell:
            self.alerter.sms.forward("alert", "lockdown", text)
        aid = j.JOURNAL.announcement("answer", "desk", text, targets) if j.JOURNAL else None
        return await self.alerter._speak(text, targets, (cfg.get("playback") or {}).get("volume"), aid, None, True)

    def text_message(self, body: str) -> None:
        """From the thread of a foresight look."""
        loop = self.alerter.loop
        if loop and self.alerter.sms.enabled:
            asyncio.run_coroutine_threadsafe(self.alerter.sms.deliver(body, "foresight"), loop)

    # --- questions ------------------------------------------------------------------------------------------
    async def ask(self, question: str) -> dict:
        """{"text", "rows"}: the answer, and the lines it rests on."""
        question = " ".join(str(question or "").split())[:400]
        if not question:
            return {"text": "Ask me something, like: what happened at two o'clock?", "rows": []}
        TAP.add("do", "question", question)
        if self.link.enabled and AGENTS.search(question):
            return {"text": (await self.link.needs())[0], "rows": []}       # read on a screen, so a voice cannot answer it
        if self.asking is None:
            self.asking = asyncio.Semaphore(2)
        async with self.asking:
            state = state_text(self.snapshot(), self.gate.on)
            d = await asyncio.to_thread(reconstruct.answer, question, self.j.JOURNAL, dt.datetime.now(), self.ask_model, self.persona,
                                        self.cfg.get("listener_name") or "Somebody", state)
        rows = [d["rows"][i - 1] for i in d["used"]] or d["rows"]
        return {"text": d["text"], "rows": [{"at": r["at"], "source": r["source"], "text": reconstruct.line(r)} for r in rows[-60:]],
                "since": d["since"], "until": d["until"]}

    # --- the Siri switches -----------------------------------------------------------------------------------
    def switch(self, kind: str) -> None:
        """agents, approve or refuse, from the event loop. Always answered aloud."""
        async def run():
            if kind == "agents":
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
