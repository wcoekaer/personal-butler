"""After an earthquake: what Jarvis does when one was strong at the house, and not only somewhere.

  strong   by `quake.strong`, [magnitude, miles] pairs: the way out is lit when it is dark, and the house is checked a minute later and
           again half an hour after the quake. Said is what is wrong now and wasn't before.
  major    by `quake.major`: also a plan on the displays for a day, and the cars stop charging at home to spare the house battery
  after    for `aftershock_hours`, a quake below `aftershock_magnitude` is only written down

This is no early warning. The USGS lists a quake minutes after it struck, and nothing is heard at all while the internet is down. Code makes
every line, not a model, and what can't be read is said to be unknown. Nothing here opens, unlocks or shuts off anything.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Awaitable, Callable, Dict, List, Optional

import scenes
from tap import TAP

log = logging.getLogger("jarvis.quake")

KEY = "quake"
KINDS = ("earthquake", "earthquake_urgent")
RANK = {"": 0, "strong": 1, "major": 2}
LATE_S = 3 * 3600                                # a quake that is heard of later than this is history
PLAN_S = 24 * 3600                               # the plan stays on the displays this long
SCENE_S = 30 * 60                                # and fills them this long
ADVICE = " Expect aftershocks: when it shakes again, drop, cover and hold on."
GAS = "If you smell gas, touch no switch, go outside and call 911 from there"
LOOK = "Put shoes on, and look for running water, cracks and broken glass"
ROWS = [("Quake · gas", "smell it? no switches, go out, call 911"), ("Quake · water", "running? shut the main valve"),
        ("Quake · house", "shoes on; cracks, chimney, glass")]


def trouble(s: dict) -> List[str]:
    """What is wrong in the house, from the display's snapshot, as "<what>:<which>"."""
    sec, net, out = s.get("security") or {}, s.get("network") or {}, []
    out += ["alarm:%s, %s" % (a.get("what"), a.get("device")) for a in sec.get("alarms") or [] if a.get("level") == "crit"]
    out += ["alarm:" + str(x).replace(" / ", ", ") for x in sec.get("safety") or []]
    if net.get("internet") == "down":
        out.append("internet:")
    out += ["line:" + str(w.get("label")) for w in net.get("wan") or [] if w.get("state") == "offline"]
    out += ["camera:" + str(c) for c in sec.get("cameras_offline") or []]
    out += ["source:" + str(x) for x in net.get("feeds_down") or []]
    return list(dict.fromkeys(out))


def sentences(keys: List[str]) -> List[str]:
    """Those, to be read aloud, the worst first."""
    of: Dict[str, List[str]] = {}
    for k in keys:
        what, _, which = k.partition(":")
        of.setdefault(what, []).append(which)
    out = ["Alarm: " + x for x in of.get("alarm", [])]
    if "internet" in of:
        out.append("The internet is down")
    out += ["Internet line %s is down" % x for x in of.get("line", [])]
    cams = of.get("camera", [])
    if cams:
        out.append("%s stopped working: %s" % ("A camera" if len(cams) == 1 else "%d cameras" % len(cams), scenes.names(cams, 3)))
    if of.get("source"):
        out.append("I no longer get data from " + scenes.names(of["source"], 3))
    return out


def unknown(s: dict) -> List[str]:
    """What can't be told right now."""
    out = []
    if not (s.get("security") or {}):
        out.append("I can't read the leak and smoke sensors")
    if (s.get("network") or {}).get("internet") not in ("up", "degraded", "down"):
        out.append("I can't tell whether the internet works")
    if (s.get("energy") or {}).get("soc") is None:
        out.append("I can't read the house battery")
    return out


def power(s: dict) -> str:
    """The house battery, and the sun when there is any. No sun is no sign of damage: the reading is zero most of a gray day."""
    e = s.get("energy") or {}
    if e.get("soc") is None:
        return ""
    sun = e.get("solar_kw") or 0
    return "The house battery is at %s%d%%%s" % ("only " if e["soc"] < 20 else "", round(e["soc"]), ", with %d kilowatts from the sun" % round(sun) if sun >= 1 else "")


def roads(facts: dict) -> str:
    near = sorted((r for r in facts.get("closures") or [] if r.get("miles") is not None and r["miles"] <= 10), key=lambda r: r["miles"])
    if not facts.get("roads_known"):
        return "Road closures are unknown right now"
    return "Closed within ten miles: " + scenes.names([r["text"][:80] for r in near], 3) if near else "No road closures are listed within ten miles yet"


def tsunami(facts: dict) -> str:
    if facts.get("tsunami") is None:
        return "Tsunami notices are unknown right now"
    return "Tsunami notice: " + "; ".join(facts["tsunami"][:2]) if facts["tsunami"] else "No tsunami notice so far"


class Quake:
    """`house()` is the display's snapshot, `facts()` the roads and tsunami notices, `light()` lights the way out when it is dark,
    `save_power(until)` keeps the cars from charging, `start(job)` runs one beside the rest, `submit(event)` tells."""

    def __init__(self, cfg: dict, journal, house: Callable[[], dict], facts: Callable[[], dict], light: Callable[[], Awaitable], save_power: Callable[[float], None],
                 start: Callable[[Awaitable], object], submit: Callable[[dict], None]):
        c = cfg.get("quake") or {}
        self.enabled = bool(c.get("enabled")) and journal is not None
        self.rules = {k: [(float(m), float(d)) for m, d in c.get(k) or default] for k, default in (("major", [[6.0, 50], [7.0, 150]]), ("strong", [[5.0, 50], [6.0, 150]]))}
        self.loud, self.after_s = float(c.get("aftershock_magnitude", 4.5)), 3600 * float(c.get("aftershock_hours", 24))
        self.journal, self.house, self.facts, self.light, self.save_power, self.start, self.submit = journal, house, facts, light, save_power, start, submit
        kept = (journal.get(KEY) if self.enabled else None) or {}
        self.handled: Dict[str, list] = kept.get("handled") or {}               # id -> [level, when it struck]
        self.now_on: dict = kept.get("on") or {}                                # the last one that was strong here
        self.before: List[list] = kept.get("before") or []                      # [when, what was wrong], every five minutes

    def save(self) -> None:
        self.journal.put(KEY, {"handled": self.handled, "on": self.now_on, "before": self.before})

    def level(self, mag: float, miles: float) -> str:
        return next((k for k in ("major", "strong") if any(mag >= m and miles <= d for m, d in self.rules[k])), "")

    # --- a quake is heard of --------------------------------------------------------------------------------------
    def notice(self, ev: dict, now: float) -> None:
        """Before the alert rules see it. Writes into it what to do (`advice`), or why it is not said (`hold`)."""
        if not self.enabled or ev.get("mag") is None or ev.get("miles") is None:
            return
        level = self.level(ev["mag"], ev["miles"])
        if level:
            ev["advice"] = ADVICE
            self.begin(str(ev.get("device")), dict(ev, time=1000 * (ev.get("struck") or now)), level, now)
        elif ev["mag"] < self.loud and any(0 <= now - at < self.after_s for _, at in self.handled.values()):
            ev["hold"] = "an aftershock below magnitude %.1f" % self.loud

    def begin(self, qid: str, q: dict, level: str, now: float) -> bool:
        """Once for each quake, and once more when it turns out to be major."""
        struck, was = (q.get("time") or 0) / 1000, (self.handled.get(qid) or [""])[0]
        if RANK[level] <= RANK[was] or now - struck > LATE_S:
            return False
        self.handled[qid] = [level, struck]
        until = struck + PLAN_S if level == "major" else self.now_on.get("plan_until", 0)       # a strong aftershock doesn't end the plan
        self.now_on = {"id": qid, "level": level, "mag": q["mag"], "miles": round(q["miles"]), "dir": q.get("direction") or q.get("dir") or "",
                       "place": q.get("place") or "", "struck": struck, "heard": now, "done": [], "told": [], "plan_until": until, "steps": [], "text": ""}
        log.info("a %s earthquake: magnitude %.1f, %d miles away", level, q["mag"], round(q["miles"]))
        if not was:
            self.start(self.light())
        if level == "major":
            self.save_power(now + PLAN_S)
        self.save()
        return True

    # --- every minute -----------------------------------------------------------------------------------------------
    def look(self, now: float, seen: Dict[str, dict]) -> None:
        """`seen`: what the feed knows. A magnitude is often corrected, and Jarvis may have been away when it was announced."""
        if not self.enabled:
            return
        for qid, q in sorted(seen.items(), key=lambda kv: kv[1].get("time") or 0):
            level = self.level(q.get("mag") or 0, q.get("miles") if q.get("miles") is not None else 1e9)
            if level:
                self.begin(qid, q, level, now)
        self.handled = {k: v for k, v in self.handled.items() if now - v[1] < 8 * 86400}
        on = self.now_on
        for n, due in enumerate((on["heard"] + 60, max(on["struck"] + 1800, on["heard"] + 600)) if on else ()):
            if n not in on["done"] and now >= due:
                on["done"] = list(range(n + 1))                                 # late after a restart: one check, not two
                if now - due < LATE_S:
                    self.check(now, n == 0 or not on["text"])
                self.save()
        if not self.before or now - self.before[-1][0] >= 300:
            self.before = (self.before + [[now, trouble(self.house())]])[-12:]
            self.save()

    def check(self, now: float, first: bool) -> None:
        on, s = self.now_on, self.house()
        was = next((keys for at, keys in reversed(self.before) if at <= on["struck"] and on["struck"] - at < 3600), None)
        bad = [k for k in trouble(s) if k.startswith("alarm:") or was is None or k not in was]
        new = [k for k in bad if k not in on["told"]]
        on["told"] = sorted(set(on["told"]) | set(bad))
        words = sentences(bad if first else new)
        if not first and not words:
            log.info("the second look after the earthquake found nothing new")
            TAP.add("hold", "quake", "I looked at the house again after the earthquake", "nothing new")
            return
        fine = not words and s.get("security")
        found = words + (["No leak or smoke alarm, and nothing stopped working that I can see"] if fine else []) + (unknown(s) if first else [])
        if first and power(s):
            found.append(power(s))
        lead = "I checked the house after the earthquake" if first else "Half an hour after the earthquake, there is something new in the house"
        if on["level"] != "major":
            text = ". ".join([lead] + found) + "."
            on["text"] = text
            self.submit({"kind": "quake_check", "device": on["id"], "text": text})
            return
        facts = self.facts()
        at = dt.datetime.fromtimestamp(on["struck"]).strftime("%-I:%M %p")
        text = ". ".join([lead] + words + ([GAS, LOOK] if first else []) + ([x for x in found if x not in words]) + [roads(facts), tsunami(facts)]) + "."
        on["text"] = text
        on["steps"] = (["Magnitude %.1f, %d miles %s of here, at %s" % (on["mag"], on["miles"], on["dir"], at)] + sentences(on["told"]) + [GAS, LOOK]
                       + [x for x in found if x not in words] + [roads(facts), tsunami(facts), "Expect aftershocks"])[:10]
        self.submit(dict(self.scene(now) or {}, kind="quake_plan", device="%s/%d" % (on["id"], len(on["done"])), text=text))

    # --- the displays ------------------------------------------------------------------------------------------------
    def scene(self, now: float) -> Optional[dict]:
        """The plan as an event for a scene, for the first half hour after a major quake."""
        on = self.now_on
        if not on.get("steps") or on["level"] != "major" or now - on["heard"] > SCENE_S:
            return None
        return {"kind": "quake_plan", "title": "After the earthquake", "text": on["text"], "mag": on["mag"], "miles": on["miles"], "dir": on["dir"], "place": on["place"],
                "steps": [{"text": x, "state": ""} for x in on["steps"]], "scene_id": "quake-" + on["id"]}

    def hud_items(self, now: float) -> List[dict]:
        """Rows for the hazard panel: what to look for yourself, for a day."""
        if not self.enabled or now >= self.now_on.get("plan_until", 0):
            return []
        return [{"label": a, "value": b, "level": "warn"} for a, b in ROWS]


def line(q: Optional[Quake]) -> str:
    """For questions about now."""
    on = q.now_on if q and q.enabled else {}
    return "\n- after the earthquake: " + on["text"] if on.get("text") and dt.datetime.now().timestamp() - on["struck"] < PLAN_S else ""
