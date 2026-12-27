"""The cars: their trips, their habits, and what is worth a reminder.

The Tesla data on the home broker (teslaapi/vehicle_data_<id>, every few minutes while a car is awake) says a lot, but not where a
car is: there is no position in it. Whether a car is home comes from the Wi-Fi (`cars.wifi`: the name each car has there, or its MAC
address when two cars have the same name).

  log       every trip (from when to when, miles, battery used) and every charge becomes an event in the journal, for questions,
            for the weekly recap, and to learn from
  habits    on which weekdays a car is used, when it usually leaves home and how far it goes in a day
  reminders (alert kinds)
    car_charge   in the evening, at home, not plugged in, and too little for what tomorrow usually asks
    car_open     parked with a door, a trunk or a window open and nobody in it; or left unlocked away from home
    car_house    it charges while the house battery is getting low
    car_sun      the house battery is full, there is sun to spare, and a car could use it
    car_moving   it leaves home at night while a phone that counts for presence stays there
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import statistics
import time
from typing import Dict, List, Optional

log = logging.getLogger("jarvis.cars")

KEY = "cars:state"
DRIVING = ("D", "R", "N")
OPENINGS = {"df": "a door", "dr": "a door", "pf": "a door", "pr": "a door", "ft": "the front trunk", "rt": "the back",
            "fd_window": "a window", "fp_window": "a window", "rd_window": "a window", "rp_window": "a window"}
DAY = 86400
STALE_S = 3 * 3600                          # a parked car sleeps; what it said last still holds for its battery, not for its doors


def clock(at: float) -> str:
    return dt.datetime.fromtimestamp(at).strftime("%-I:%M %p")


def join(items: List[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


class CarLog:
    def __init__(self, cfg: dict, journal, names: Dict[str, str]):
        c = cfg.get("cars") or {}
        self.enabled = bool(c.get("enabled")) and journal is not None and bool(names)
        self.names = names                                                   # topic -> name
        self.wifi = {str(k): str(v).lower() for k, v in (c.get("wifi") or {}).items()}
        self.remind_at = str(c.get("remind_at", "20:00"))
        self.low, self.open_s = float(c.get("low_percent", 40)), 60 * float(c.get("open_minutes", 15))
        self.house_low = float(c.get("house_battery_low", 40))
        self.spare_kw = float(c.get("sun_to_spare_kw", 4))
        self.journal = journal
        self.state: Dict[str, dict] = (journal.get(KEY) if journal else None) or {}

    # --- where they are ------------------------------------------------------------------------------------------
    def on_wifi(self, clients: List[dict], now: float) -> None:
        """The gateway's list of clients."""
        here = {str(c.get(k) or "").strip().lower() for c in clients if not c.get("is_wired") for k in ("name", "hostname")}
        here |= {str(c.get("mac") or "").lower() for c in clients}               # an address is one car, also behind a wireless bridge
        for name, client in self.wifi.items():
            if client not in here:
                continue
            s = self.state.setdefault(name, {})
            last = s.get("wifi_at")
            if last and last >= s.get("stopped", 0) and not s.get("trip"):      # parked at home all that time: how long was it out of sight?
                s["unseen"] = max(s.get("unseen", 0), now - last)
            s["wifi_at"] = now
            s.setdefault("wifi_since", now)

    def home(self, name: str, now: Optional[float] = None) -> Optional[bool]:
        """Is this car home? None when that is unknown. A car that sleeps is not on the Wi-Fi, some for a whole day, so what counts is
        whether it was there after it last stopped. "Not home" takes longer than this car was ever out of sight in its own garage."""
        s, now = self.state.get(name) or {}, now or time.time()
        if name not in self.wifi or s.get("trip"):
            return False if s.get("trip") else None
        wifi, stopped = s.get("wifi_at", 0), s.get("stopped", 0)
        if wifi and wifi >= stopped - 60:
            return True
        rhythm = s.get("unseen", 0) if s.get("wifi_since", now) < now - 7 * DAY else DAY
        return False if stopped and now - stopped > max(900, 1.5 * rhythm) else None

    def parked_at(self, name: str) -> Optional[float]:
        """When this car last parked, when that was at home."""
        return (self.state.get(name) or {}).get("stopped") if self.home(name) else None

    def driving(self) -> bool:
        return any(s.get("trip") for s in self.state.values())

    def on_the_road(self, now: float) -> bool:
        """Driving, or parked just now."""
        return self.driving() or any(now - s.get("stopped", 0) < 1800 for s in self.state.values())

    # --- one look, about once a minute ------------------------------------------------------------------------------
    def check(self, values: Dict[str, tuple], now: float, around: Optional[dict] = None) -> List[dict]:
        """values: MqttState.values. around: soc, solar_kw, house_kw (the house), rain (words, or ""), phones_home. Returns events."""
        if not self.enabled:
            return []
        events: List[dict] = []
        for topic, name in self.names.items():
            try:
                r = (json.loads(values[topic][0]) or {}).get("response") or {}
            except (KeyError, ValueError, TypeError, AttributeError):
                r = {}
            s = self.state.setdefault(name, {})
            if r.get("vehicle_state") and r.get("charge_state"):
                events += self.sample(name, s, r, around or {})
            if s.get("at"):
                events += self.reminders(name, s, now, around or {})
        self.journal.put(KEY, self.state)
        return events

    def sample(self, name: str, s: dict, r: dict, around: dict) -> List[dict]:
        v, c, d = r["vehicle_state"], r["charge_state"], r.get("drive_state") or {}
        at = max(float(x.get("timestamp") or 0) for x in (v, c, d)) / 1000
        odo = v.get("odometer")
        if at <= s.get("at", 0) or not isinstance(odo, (int, float)):
            return []                                            # the same reading again
        out: List[dict] = []
        moving = d.get("shift_state") in DRIVING or bool(d.get("speed"))
        soc, before, was, first = c.get("battery_level"), s.get("odo"), s.get("at"), "odo" not in s
        moved = not first and odo - before > 0.1
        if (moving or moved) and not s.get("trip"):
            began = at if moving and not moved else was          # it left somewhere between the two readings
            s["trip"] = {"began": began or at, "odo": odo if first else before, "soc": s.get("soc", soc), "home": self.home(name, at)}
            hour = dt.datetime.fromtimestamp(at).hour
            if moving and s["trip"]["home"] and (hour >= 23 or hour < 5) and around.get("phones_home"):
                out.append(self.event("car_moving", name, "%s is driving right now, and the phones are at home" % name))
        if s.get("trip") and not moving:
            t = s.pop("trip")
            s["stopped"], miles = at, odo - t["odo"]
            if miles >= 0.3:
                used = (t["soc"] or 0) - (soc or 0)
                out.append(dict(self.event("car_trip", name, "%s drove %s, %s to %s%s" % (
                    name, "%d miles" % round(miles) if miles >= 1.5 else "about a mile", clock(t["began"]), clock(at), ", using %d%%" % used if used > 0 else "")),
                    miles=round(miles, 1), began=t["began"], ended=at, used=used, from_home=t["home"]))
        charging = c.get("charging_state") == "Charging"
        if charging and not s.get("charge"):
            s["charge"] = {"began": at, "soc": soc}
        elif not charging and s.get("charge"):
            t = s.pop("charge")
            if (soc or 0) - (t["soc"] or 0) >= 2:
                out.append(dict(self.event("car_charged", name, "%s charged from %d%% to %d%%" % (name, t["soc"], soc)), kwh=c.get("charge_energy_added"),
                                began=t["began"], ended=at))
        open_ = sorted({word for key, word in OPENINGS.items() if v.get(key)})
        alone = not moving and not v.get("is_user_present")
        s["open_since"] = (s.get("open_since") or at) if open_ and alone else 0
        s["unlocked_since"] = (s.get("unlocked_since") or at) if v.get("locked") is False and alone else 0
        s.update(at=at, odo=odo, soc=soc, range=c.get("battery_range"), limit=c.get("charge_limit_soc"), kw=c.get("charger_power") or 0, open=open_,
                 plugged=c.get("charging_state") not in ("Disconnected", None), charging=charging, charge_state=c.get("charging_state"),
                 amps=c.get("charge_current_request"), amps_max=c.get("charge_current_request_max"),
                 volts=c.get("charger_voltage") if (c.get("charger_voltage") or 0) >= 100 else None, locked=v.get("locked"), inside=bool(v.get("is_user_present")))
        s.setdefault("since", at)                                # the first day of the log
        return out

    def heard(self, name: str, seen: dict) -> None:
        """What the gate of carcare.py read just now: the parts that matter before the broker's next reading. Not its time: a trip or a
        charge is only seen by comparing the broker's readings."""
        s = self.state.setdefault(name, {})
        s["locked"], s["inside"] = seen.get("locked"), bool(seen.get("inside"))
        if seen.get("locked"):
            s["unlocked_since"] = 0
        if not seen.get("windows"):
            s["open"] = [x for x in s.get("open") or [] if x != "a window"]
            s["open_since"] = s.get("open_since", 0) if s["open"] else 0
        for ours, theirs in (("charge_state", "charge"), ("amps", "amps"), ("amps_max", "amps_max"), ("limit", "limit")):
            if seen.get(theirs) is not None:
                s[ours] = seen[theirs]

    @staticmethod
    def event(kind: str, name: str, text: str, **more) -> dict:
        return dict({"kind": kind, "device": name, "vehicle": name, "text": text}, **more)

    # --- habits --------------------------------------------------------------------------------------------------------
    def trips(self, name: str, days: int, now: float) -> List[dict]:
        rows = self.journal.rows("SELECT data FROM events WHERE kind='car_trip' AND at>=? ORDER BY at", (now - days * 86400,))
        return [d for d in (json.loads(r["data"]) for r in rows) if d.get("vehicle") == name]

    def habit(self, name: str, day: dt.date, now: float) -> Optional[dict]:
        """What this car usually does on such a day: {"share" of the days it is used, "miles", "leaves" (minutes after midnight)}.
        Weekdays are compared with the same weekday once there are four of them. None until two weeks are logged."""
        since = (self.state.get(name) or {}).get("since") or now
        first = max(dt.date.fromtimestamp(since) + dt.timedelta(days=1), dt.date.fromtimestamp(now) - dt.timedelta(days=56))
        days = [first + dt.timedelta(days=i) for i in range((dt.date.fromtimestamp(now) - first).days)]
        if len(days) < 14:
            return None
        same = [d for d in days if d.weekday() == day.weekday()]
        if len(same) < 4:
            same = [d for d in days if (d.weekday() >= 5) == (day.weekday() >= 5)]
        by_day: Dict[dt.date, List[dict]] = {}
        for t in self.trips(name, 57, now):
            by_day.setdefault(dt.date.fromtimestamp(t["began"]), []).append(t)
        used = [by_day[d] for d in same if d in by_day]
        if not used:
            return {"share": 0.0, "miles": 0.0, "leaves": None}
        left = [dt.datetime.fromtimestamp(ts[0]["began"]) for ts in used]
        return {"share": len(used) / len(same), "miles": statistics.median(sum(t["miles"] for t in ts) for ts in used),
                "leaves": int(statistics.median(t.hour * 60 + t.minute for t in left))}

    # --- what is worth a word ---------------------------------------------------------------------------------------------
    def once(self, s: dict, what: str, on: bool, mark: str = "now") -> bool:
        """True the first time something is so; it can be said again after it was over (or on another day: `mark`)."""
        told = s.setdefault("told", {})
        if not on:
            told.pop(what, None)
            return False
        if told.get(what) == mark:
            return False
        told[what] = mark
        return True

    def reminders(self, name: str, s: dict, now: float, around: dict) -> List[dict]:
        when, home, out = dt.datetime.fromtimestamp(now), self.home(name, now), []
        today, fresh, parked = when.date().isoformat(), now - s["at"] < STALE_S, not s.get("trip")
        # a door or a window: when it rains or will soon, at once
        rain = around.get("rain") or ""
        opened = bool(s.get("open")) and fresh and parked and s["open_since"] and now - s["open_since"] >= (0 if rain else self.open_s)
        if self.once(s, "open", opened, "rain" if rain else "now"):
            out.append(self.event("car_open", name, "%s is parked with %s open%s" % (name, join(s["open"]), ", and %s" % rain if rain else ""),
                                  about="windows" if s["open"] == ["a window"] else "open", rain=bool(rain)))
        unlocked = fresh and parked and home is False and s.get("unlocked_since") and now - s["unlocked_since"] >= 2 * self.open_s
        if self.once(s, "unlocked", bool(unlocked)):
            out.append(self.event("car_open", name, "%s is not locked, and it's not at home" % name, about="unlocked"))
        # charging
        soc, limit = s.get("soc"), s.get("limit") or 80
        if soc is None:
            return out
        house = around.get("soc")
        if self.once(s, "house", bool(s.get("charging") and fresh and home is not False and s.get("kw", 0) >= 3 and house is not None and house <= self.house_low)):
            out.append(self.event("car_house", name, "%s is charging with %d kilowatts, and the house battery is down to %d%%" % (name, round(s["kw"]), round(house)), about="house"))
        spare = (around.get("solar_kw") or 0) - (around.get("house_kw") or 0)
        if home and parked and not s.get("plugged") and soc <= limit - 15 and 10 <= when.hour < 15 and house is not None and house >= 95 and spare >= self.spare_kw:
            if self.once(s, "sun", True, today):
                out.append(self.event("car_sun", name, "The house battery is full and there are %d kilowatts of sun to spare: a good time to plug in %s, it's at %d%%" % (
                    int(spare), name, soc)))
        if home and parked and not s.get("plugged") and self.remind_at <= when.strftime("%H:%M") < "22:30":
            tomorrow = self.habit(name, when.date() + dt.timedelta(days=1), now)
            miles = tomorrow["miles"] if tomorrow and tomorrow["share"] >= 0.5 else 0
            enough = (s.get("range") or 0) >= miles * 1.5 + 20
            if (soc < self.low or not enough) and self.once(s, "charge", True, today):
                out.append(self.event("car_charge", name, "%s is at %d%% and not plugged in%s" % (
                    name, soc, ". You usually drive about %d miles with it on a %s" % (round(miles), (when + dt.timedelta(days=1)).strftime("%A")) if miles >= 5 else "")))
        return out

    # --- in words ------------------------------------------------------------------------------------------------------------
    def lines(self) -> str:
        """For questions about now."""
        out = []
        for name in self.names.values() if self.enabled else ():
            s, home = self.state.get(name) or {}, self.home(name)
            if s.get("at"):
                where = "driving" if s.get("trip") else "at home" if home else "parked away from home" if home is False else "parked"
                out.append("\n- %s: %s, %s%%%s%s (as of %s)" % (name, where, s.get("soc"), ", plugged in" if s.get("plugged") else ", not plugged in",
                                                              ", with %s open" % join(s["open"]) if s.get("open") else "", clock(s["at"])))
                now = dt.datetime.now()
                usual = self.habit(name, now.date(), now.timestamp())
                if usual and usual["share"] >= 0.5 and usual["leaves"] is not None:
                    out.append("; on a %s it usually leaves about %s and drives about %d miles" % (
                        now.strftime("%A"), dt.time(usual["leaves"] // 60, usual["leaves"] % 60).strftime("%-I:%M %p"), round(usual["miles"])))
        return "".join(out)

    def week(self, now: float, days: int = 7) -> List[str]:
        """For the weekly recap."""
        out = []
        for name in self.names.values() if self.enabled else ():
            trips = self.trips(name, days, now)
            if trips:
                out.append("%s: %d trip%s, %d miles." % (name, len(trips), "" if len(trips) == 1 else "s", round(sum(t["miles"] for t in trips))))
        return out
