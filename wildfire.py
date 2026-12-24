"""Wildfire mode: one plan from the fires, the wind, the air, the roads, the house battery and the cars.

Code makes the plan, not a model: every line rests on a reading, and says so when a reading is missing. The county decides who has
to leave; an evacuation order or warning that arrived is always the first line, and nothing here ever says that it is safe to stay.

Levels:
  go      an evacuation order or warning arrived in the last hours
  ready   a fire within `ready_miles`, or within twice that with the wind blowing from the fire to the house
  watch   a fire within `watch_miles`, or a red flag warning
  ""      none of these
"""

from __future__ import annotations

import re
from typing import List, Optional

POINTS = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]
SHORT = {"N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5, "SE": 135, "SSE": 157.5, "S": 180, "SSW": 202.5, "SW": 225,
         "WSW": 247.5, "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5}
ORDER = re.compile(r"\bevacuat(?:e|ion)\b", re.I)
OVER = re.compile(r"\b(?:lifted|cancell?ed|downgraded|all[- ]clear|repopulat\w*|drill|exercise|test)\b", re.I)
ALERTS = ("county_alert_urgent", "city_alert_urgent", "police_notice_urgent", "county_alert", "city_alert", "police_notice", "weather_alert")
ABOUT = re.compile(r"\b(wild ?fires?|evacuat\w*|fire (?:plan|mode|danger|near)|which car should|(?:is there a|any) fires?)\b", re.I)
FAR = 1.6                                    # a car should reach this much more than the distance that is wanted


def degrees_of(word: str) -> Optional[float]:
    word = str(word or "").strip()
    if word.lower() in POINTS:
        return POINTS.index(word.lower()) * 45.0
    return SHORT.get(word.upper())


def wind_of(text: str) -> tuple:
    """"10 to 15 mph NW" -> (15, "northwest", 315.0): the strongest, and where it comes from."""
    numbers = [int(n) for n in re.findall(r"\d+", str(text or ""))]
    where = next((SHORT[w] for w in reversed(str(text or "").split()) if w in SHORT), None)
    return (max(numbers) if numbers else None, POINTS[int(((where or 0) + 22.5) // 45) % 8] if where is not None else "", where)


def toward_house(fire_dir: str, wind_from: Optional[float]) -> Optional[bool]:
    """Does the wind blow from the fire to the house? None when one of the two is unknown."""
    a = degrees_of(fire_dir)
    if a is None or wind_from is None:
        return None
    return abs((a - wind_from + 180) % 360 - 180) <= 50


def orders(rows: List[dict], now: float, hours: float = 12) -> List[str]:
    """Evacuation orders and warnings among the alerts of the last hours, newest first. `rows`: journal rows with kind, at, data."""
    out = []
    for r in sorted(rows, key=lambda r: -r["at"]):
        d = r["data"]
        text = " ".join(str(d.get(k) or "") for k in ("event", "headline", "text", "subject", "detail", "details"))
        if r["kind"] in ALERTS and now - r["at"] <= hours * 3600 and ORDER.search(text):
            if OVER.search(text) and not re.search(r"\bremains?\b|\bstill\b", text, re.I):
                break                                     # what came before this one is over
            out.append(" ".join(str(d.get("headline") or d.get("text") or d.get("subject") or text).split())[:200])
    return out


def best_car(cars: List[dict], miles: float) -> tuple:
    """(the car to take or None, the line that says why)."""
    known = [c for c in cars if c.get("range") is not None]
    if not known:
        return None, "I can't read the range of the cars"
    best = max(known, key=lambda c: (bool(c.get("home", True)), c["range"]))
    line = "Take %s: %d miles of range, %d%%" % (best["name"], best["range"], best.get("battery") or 0)
    if best.get("home") is False:
        line += ", but it isn't home"
    if best["range"] < miles * FAR:
        line += ", not much, so charge it now" if not best.get("charging") else ", and it is charging"
    others = ["%s has %d miles%s%s" % (c["name"], c["range"], " and isn't home" if c.get("home") is False else "", " and is not plugged in" if not c.get("charging") else "") for c in known if c is not best]
    return best, line + (". " + "; ".join(others) if others else "")


def plan(facts: dict, cfg: Optional[dict] = None) -> dict:
    """{"level", "text", "steps", "fire", "car"}. `facts`: fires [{name, miles, dir, acres, contained}], hotspots [{miles, dir}], fires_known,
    wind (text of the forecast), aqi {value, band}, closures [{text, miles, dir}], roads_known, soc, cars, orders, red_flag."""
    c = cfg or {}
    watch, ready, reach = float(c.get("watch_miles", 25)), float(c.get("ready_miles", 8)), float(c.get("car_miles", 60))
    speed, wind_name, wind_from = wind_of(facts.get("wind"))
    fires = sorted((dict(f, toward=toward_house(f.get("dir"), wind_from)) for f in facts.get("fires") or [] if (f.get("contained") or 0) < 100),
                   key=lambda f: f["miles"])
    near = [f for f in fires if f["miles"] <= watch]
    spots = sorted((s for s in facts.get("hotspots") or [] if s["miles"] <= watch), key=lambda s: s["miles"])
    close = next((f for f in near if f["miles"] <= ready or (f["toward"] and (speed or 0) >= 10 and f["miles"] <= 2 * ready)), None)
    if not close and spots and spots[0]["miles"] <= ready:
        close = dict(spots[0], name="A hot spot seen by satellite", contained=None)
    ordered = facts.get("orders") or []
    level = "go" if ordered else "ready" if close else "watch" if near or spots or facts.get("red_flag") else ""

    steps: List[str] = []
    if ordered:
        steps.append("Official: " + ordered[0])
    fire = close or (near[0] if near else fires[0] if fires else None)
    if not facts.get("fires_known", True):
        steps.append("The list of fires can't be read right now")
    elif fire:
        held = "" if fire.get("contained") is None else ", %d%% contained" % fire["contained"]
        steps.append("%s, %d miles %s%s" % (fire["name"], round(fire["miles"]), fire.get("dir") or "away", held))
    else:
        steps.append("No wildfire on the list nearby")
    if speed is None:
        steps.append("The wind is unknown")
    else:
        steps.append("Wind up to %d miles an hour from the %s%s" % (speed, wind_name or "same side all day", ", toward the house" if fire and fire.get("toward") else
                     ", not from the fire's side" if fire and fire.get("toward") is False else ""))
    if facts.get("red_flag"):
        steps.append("There is a red flag warning")
    air = facts.get("aqi") or {}
    if air.get("value") is not None:
        steps.append("Air quality %d, %s%s" % (air["value"], air.get("band") or "", ": keep the windows closed" if air["value"] > 100 else ""))
    roads = sorted((r for r in facts.get("closures") or [] if r.get("miles") is not None and r["miles"] <= 10), key=lambda r: r["miles"])
    if not facts.get("roads_known", True):
        steps.append("Road closures are unknown right now")
    else:
        steps.append("Closed within ten miles: " + "; ".join("%s (%d miles%s)" % (r["text"][:90], round(r["miles"]), " " + r["dir"] if r.get("dir") else "") for r in roads[:3])
                     + (", and %d more" % (len(roads) - 3) if len(roads) > 3 else "") if roads else "No road closures within ten miles")
    car, line = best_car(facts.get("cars") or [], reach)
    steps.append(line)
    if level and facts.get("soc") is not None:
        steps.append("The house battery is at %d%%" % facts["soc"])
    if level == "go":
        steps.append("If that covers your zone, leave now and follow the county's directions")
    elif level == "ready":
        steps.append("Pack what you need and stay near your phone. Leave early if it feels wrong; don't wait for an order")

    if level == "go":
        words = ["There is an evacuation notice: %s." % ordered[0].rstrip("."), "If that covers our zone, we leave now.", line + "."] + (["Closed nearby: %s." % roads[0]["text"][:90]] if roads else [])
    else:
        words = [s + "." for s in steps]
    return {"level": level, "text": " ".join(words), "steps": steps, "fire": fire, "car": car["name"] if car else ""}


def about(question: str) -> bool:
    """Is this question one for the plan? What happened earlier is one for the timeline."""
    return bool(ABOUT.search(question)) and not re.search(r"\b(?:happened|yesterday|last (?:night|week)|ago|was there|were there)\b", question, re.I)


def mark(p: dict) -> str:
    """What makes a plan news: its level, the fire, and how near it is in steps of five miles."""
    f = p.get("fire") or {}
    return "%s|%s|%d" % (p["level"], f.get("name", ""), int(f.get("miles", 0) // 5))


def red_flag(alerts: List[dict]) -> bool:
    return any("red flag" in str(a.get("event") or "").lower() or "extreme fire" in str(a.get("event") or "").lower() for a in alerts or [])

