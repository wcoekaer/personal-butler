"""Known: is it you? Then a person alert has nothing to tell.

An alert rule with `known: quiet` first looks for a clue that the person at the camera is one of `known.people`:
  - their face, when it has a name in UniFi Protect;
  - their own car: its plate (named with `./jarvis cars`), or a Tesla that just parked at home (cars.py);
  - their phone, one device and not any "iPhone": it just came back to the Wi-Fi after a real absence, or it is on an access point
    next to that camera (`known.near`).

A face, a car and a phone that came back count for `quiet_minutes` on every camera. A phone next to a camera counts for that camera only,
and not at night, when a phone on the nightstand changes access points by itself. Being home is no clue.

In doubt it speaks: no clue, no answer from the gateway, a phone name that fits two devices, or more people in the picture than are known.
Nothing here silences an urgent alert or a lockdown.

The same phones answer "where am I?" (`where`): the access point says about which part of the house.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("jarvis.known")

KEY = "known:phones"
FRESH_S = 120                               # where a phone is: not older than this
BLIND_S = 300                               # no list of clients for this long: nobody knows how long a phone was away


def clock_time(text: str) -> dt.time:
    h, m = str(text).split(":")
    return dt.time(int(h), int(m))


class Known:
    def __init__(self, cfg: dict, journal, clock: Callable[[], float] = time.time):
        c = cfg.get("known") or {}
        low = lambda rows: {str(x).strip().lower() for x in rows or [] if str(x).strip()}
        self.people = [{"name": str(p["name"]), "face": str(p.get("face") or p["name"]).strip().lower(), "phones": low(p.get("phones")),
                        "cars": [str(x) for x in p.get("cars") or []]} for p in c.get("people") or [] if p.get("name")]
        self.enabled = bool(c.get("enabled")) and bool(self.people) and journal is not None
        self.quiet_s, self.gone_s = 60 * float(c.get("quiet_minutes", 10)), 60 * float(c.get("gone_minutes", 20))
        self.wait_s = float(c.get("wait_seconds", 15))                    # how long a person alert waits for a clue, by day
        self.near = {str(k).strip().lower(): low(v) for k, v in (c.get("near") or {}).items()}
        night = c.get("night") or {}
        self.night_from, self.night_to = clock_time(night.get("from", "22:00")), clock_time(night.get("to", "06:00"))
        self.journal, self.clock = journal, clock
        self.phones: Dict[str, dict] = dict((journal.get(KEY) if self.enabled else None) or {})      # name -> {"last", "point"}
        self.polled = 0.0
        self.clues: Dict[Tuple[str, str], float] = {}                     # (name, what) -> when
        self.parked: Callable[[str], Optional[float]] = lambda car: None  # when this Tesla parked at home

    # --- the clues -----------------------------------------------------------------------------------------------
    def clue(self, name: str, what: str, at: Optional[float] = None) -> None:
        self.clues[(name, what)] = self.clock() if at is None else at
        log.info("%s: %s", name, what)

    def faces(self, names: List[str]) -> None:
        """Faces that Protect recognized."""
        seen = {str(n).strip().lower() for n in names}
        for p in self.people:
            if p["face"] in seen:
                self.clue(p["name"], "face")

    def car(self, owner: str, car: str) -> None:
        """The plate of a car that belongs to somebody."""
        if any(p["name"] == owner for p in self.people):
            self.clue(owner, car + " in the driveway")

    def on_clients(self, clients: List[dict], now: float, points: Dict[str, str]) -> None:
        """The gateway's list of clients."""
        if not self.enabled:
            return
        blind, self.polled = now - self.polled > BLIND_S, now
        for p in self.people:
            mine = [c for c in clients if not c.get("is_wired") and p["phones"] & {str(c.get(k) or "").strip().lower() for k in ("mac", "name", "hostname")}]
            if len({c.get("mac") for c in mine}) != 1:                    # gone, or a name that fits two phones
                continue
            c = max(mine, key=lambda c: float(c.get("last_seen") or now))
            last, before = min(float(c.get("last_seen") or now), now), self.phones.get(p["name"])
            if before and not blind and last - before["last"] >= self.gone_s:
                self.clue(p["name"], "phone came home", last)
            point, was = points.get(str(c.get("ap_mac") or ""), ""), before or {}
            stayed = was.get("point") == point and last - was["last"] < self.gone_s
            self.phones[p["name"]] = {"last": max(last, was.get("last", 0)), "point": point, "since": was.get("since", was["last"]) if stayed else last,
                                      "signal": c.get("signal")}
        self.journal.put(KEY, self.phones)

    # --- the answer ----------------------------------------------------------------------------------------------
    def where(self) -> str:
        """For questions about now: the access point of each phone. Nothing when that is not known."""
        now, out = self.clock(), ""
        if not self.enabled or now - self.polled > BLIND_S:
            return out
        for p in self.people:
            phone = self.phones.get(p["name"]) or {}
            ago = now - phone.get("last", 0)
            if not phone.get("point") or ago >= self.gone_s:
                continue
            signal = phone.get("signal")
            out += "\n- %s's phone is on the Wi-Fi access point %s since %s" % (
                p["name"], phone["point"], dt.datetime.fromtimestamp(phone.get("since", phone["last"])).strftime("%A %-I:%M %p"))
            out += "" if signal is None else ", %s signal" % ("strong" if signal >= -60 else "fair" if signal >= -70 else "weak")
            out += ", last seen %d minutes ago" % (ago // 60) if ago > FRESH_S else ""
        return out + ("\n- (an access point covers an area, not one room, and a phone may keep an old one for some minutes, or lie there without its"
                      " owner; say how sure that makes you)" if out else "")

    def is_night(self) -> bool:
        t, a, b = dt.datetime.fromtimestamp(self.clock()).time(), self.night_from, self.night_to
        return a <= t < b if a <= b else t >= a or t < b

    def who(self, camera: str) -> List[Tuple[str, str]]:
        """[(name, why)]: who of the known people is probably at this camera now."""
        now, out = self.clock(), []
        if not self.enabled:
            return out
        self.clues = {k: at for k, at in self.clues.items() if now - at < self.quiet_s}
        for p in self.people:
            out += [(name, what) for (name, what) in self.clues if name == p["name"]]
            for car in p["cars"]:
                at = self.parked(car)
                if at and 0 <= now - at < self.quiet_s:
                    out.append((p["name"], car + " just parked"))
            phone = self.phones.get(p["name"]) or {}
            if not self.is_night() and now - self.polled < FRESH_S and now - phone.get("last", 0) < FRESH_S and (
                    phone.get("point", "").lower() in self.near.get(camera.strip().lower(), ())):
                out.append((p["name"], "phone at " + phone["point"]))
        return out

    def verdict(self, camera: str, people: Optional[int] = None) -> Tuple[str, str]:
        """("quiet" | "with" | "", why). `people`: how many are in the picture, None when there is none."""
        found = self.who(camera)
        if not found:
            return "", ""
        why = ", ".join(sorted({"%s (%s)" % f for f in found}))
        return ("with" if people and people > len({name for name, _ in found}) else "quiet"), why
