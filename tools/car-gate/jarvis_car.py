#!/usr/bin/python3 -I
"""The only way from Jarvis to a car. Runs on the host that has the Tesla login and the vehicle command proxy.

Jarvis connects with an SSH key that can start nothing but this program (see README.md beside it) and writes one JSON request to it:
{"car": "Rover", "do": "lock"}. The answer is one line of JSON: {"ok", "why", "state"}. The login and the signing key stay here.

What is not in ACTIONS can't be done: there is no unlock, no opening of a trunk or a window, no start. Before every action the car is read
anew, and refuse() says no while it is driving, while somebody is in it, or while Dog or Camp Mode keeps an animal or a guest comfortable.
Never asked for and never passed on: where the car is.
"""

import datetime as dt
import fcntl
import json
import os
import sys
import syslog
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG, STATE_DIR = "/etc/jarvis-car.json", "/var/lib/jarvis-car"
LOOK = "charge_state;climate_state;closures_state;drive_state;vehicle_state"
WINDOWS = ("fd_window", "fp_window", "rd_window", "rp_window")
OUTLETS = ("off", "cabin", "cabin_and_bed")
ACTIONS = {
    "lock": ("door_lock", lambda a: {}),
    "close_windows": ("window_control", lambda a: {"command": "close"}),
    "sentry_on": ("set_sentry_mode", lambda a: {"on": True}),
    "sentry_off": ("set_sentry_mode", lambda a: {"on": False}),
    "charge_start": ("charge_start", lambda a: {}),
    "charge_stop": ("charge_stop", lambda a: {}),
    "amps": ("set_charging_amps", lambda a: {"charging_amps": a["value"]}),
    "limit": ("set_charge_limit", lambda a: {"percent": a["value"]}),
    "climate_on": ("auto_conditioning_start", lambda a: {}),
    "climate_off": ("auto_conditioning_stop", lambda a: {}),
    "route": ("navigation_request", lambda a: {"type": "share_ext_content_raw", "locale": "en-US", "timestamp_ms": int(time.time() * 1000),
                                               "value": {"android.intent.extra.TEXT": a["value"]}}),
    "outlets": ("set_outlets", lambda a: {"outlet_request": a["value"]}),      # not published by Tesla: needs the changed proxy (README.md)
}


class Refused(Exception):
    pass


class Car:
    def __init__(self, conf: dict, vin: str, token: str, sleep=time.sleep):
        self.conf, self.vin, self.token, self.sleep = conf, vin, token, sleep

    def call(self, base: str, path: str, body=None, timeout: float = 20):
        """(status, answer). An address outside the settings is never used."""
        req = urllib.request.Request(self.conf[base] + "/api/1/vehicles/" + self.vin + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json", "User-Agent": "car-gate"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def look(self):
        """What the car says now, or None while it sleeps."""
        status, d = self.call("api", "/vehicle_data?endpoints=" + urllib.parse.quote(LOOK))
        if status == 408 or (status == 200 and not d.get("response")):
            return None
        if status != 200:
            raise Refused("Tesla answered %d" % status)
        return compact(d["response"])

    def wake(self, seconds: float = 40) -> bool:
        self.call("api", "/wake_up", {})
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            status, d = self.call("api", "")
            if status == 200 and (d.get("response") or {}).get("state") == "online":
                return True
            self.sleep(4)
        return False

    def order(self, do: str, args: dict):
        name, body = ACTIONS[do]
        status, d = self.call("proxy", "/command/" + name, body(args), timeout=30)
        r = d.get("response") or {}
        if status != 200 or r.get("result") is not True:
            raise Refused("the car said no: %s" % (r.get("reason") or d.get("error") or status))


def compact(r: dict) -> dict:
    """The few things a decision needs. No position, no name, no VIN."""
    v, c, a, d = (r.get(k) or {} for k in ("vehicle_state", "charge_state", "climate_state", "drive_state"))
    return {"at": max(float(x.get("timestamp") or 0) for x in (v, c, a, d)) / 1000, "gear": d.get("shift_state"), "speed": bool(d.get("speed")),
            "inside": bool(v.get("is_user_present")), "locked": v.get("locked"), "sentry": bool(v.get("sentry_mode")),
            "windows": any(v.get(k) for k in WINDOWS), "doors": any(v.get(k) for k in ("df", "dr", "pf", "pr")),
            "trunks": any(v.get(k) for k in ("ft", "rt")), "keeper": str(a.get("climate_keeper_mode") or "off"), "climate": bool(a.get("is_climate_on")),
            "inside_c": a.get("inside_temp"), "charge": c.get("charging_state"), "soc": c.get("battery_level"), "limit": c.get("charge_limit_soc"),
            "amps": c.get("charge_current_request"), "amps_max": c.get("charge_current_request_max")}


def check(do: str, args: dict) -> None:
    """The request itself, before anything is read."""
    if do not in ACTIONS and do != "look":
        raise Refused("not something this gate does")
    v = args.get("value")
    if do in ("amps", "limit"):
        low, high = (5, 80) if do == "amps" else (50, 100)
        if type(v) is not int or not low <= v <= high:
            raise Refused("%s has to be %d to %d" % (do, low, high))
    if do == "route" and not (isinstance(v, str) and 5 <= len(v) <= 200 and v.isprintable() and "://" not in v):
        raise Refused("that is not an address")
    if do == "outlets" and v not in OUTLETS:
        raise Refused("outlets has to be %s, %s or %s" % OUTLETS)


def refuse(do: str, args: dict, s: dict, mine: dict) -> str:
    """Why not, or ""."""
    if s["gear"] in ("D", "R", "N") or s["speed"]:
        return "it is driving"
    if s["inside"] and do in ("lock", "close_windows", "sentry_on", "climate_on", "climate_off"):
        return "somebody is in it"
    if do == "close_windows" and s["keeper"] != "off":
        return "Dog or Camp Mode is on"
    if do == "lock" and s["doors"]:
        return "a door is open"
    if do in ("charge_start", "charge_stop") and s["charge"] in ("Disconnected", None):
        return "it is not plugged in"
    if do == "amps" and args["value"] > (s["amps_max"] or 0):
        return "more than this plug gives"
    if (do == "climate_on" or do == "outlets" and args["value"] != "off") and (s["soc"] or 0) < 25 and s["charge"] != "Charging":
        return "the battery is too low"
    if do == "sentry_off" and not mine.get("sentry"):
        return "Sentry Mode was not turned on from here"
    return ""


def is_so(do: str, args: dict, s: dict) -> bool:
    """Is the car already the way it was asked to be?"""
    return {"lock": s["locked"] is True, "close_windows": not s["windows"], "sentry_on": s["sentry"], "sentry_off": not s["sentry"],
            "charge_start": s["charge"] in ("Charging", "Starting", "Complete"), "charge_stop": s["charge"] in ("Stopped", "Complete"), "amps": s["amps"] == args.get("value"),
            "limit": s["limit"] == args.get("value"), "climate_on": s["climate"], "climate_off": not s["climate"]}.get(do, False)


def serve(car: Car, request: dict, mine: dict, conf: dict, today: str) -> dict:
    """One request. `mine` is what this gate remembers about this car; the caller keeps it."""
    do, args = request.get("do"), request
    check(do, args)
    if do == "outlets" and request.get("car") not in conf.get("outlets", ()):
        raise Refused("not a car with outlets")
    if mine.get("day") != today:
        mine.update(day=today, orders=0, wakes=0)
    s = car.look()
    if s is None:
        if do == "look" and not request.get("wake"):
            return {"ok": False, "why": "asleep"}
        if mine["wakes"] >= conf.get("wakes_per_day", 15):
            raise Refused("it was woken often enough today")
        mine["wakes"] += 1
        s = car.look() if car.wake() else None
        if s is None:
            raise Refused("it can't be reached")
    if do == "look":
        return {"ok": True, "why": "", "state": s}
    why = refuse(do, args, s, mine)
    if why:
        return {"ok": False, "why": why, "state": s}
    if is_so(do, args, s):
        if do == "sentry_off":
            mine.pop("sentry", None)
        return {"ok": True, "why": "already", "state": s}
    if mine["orders"] >= conf.get("orders_per_day", 60):
        raise Refused("enough orders for one day")
    mine["orders"] += 1
    car.order(do, args)
    if do == "sentry_on":
        mine["sentry"] = True
    if do in ("route", "outlets"):                       # the car doesn't say where it was sent, or whether its outlets are on
        return {"ok": True, "why": "", "state": s}
    for _ in range(5):                                   # its word is not enough: look whether it is so
        car.sleep(3)
        s = car.look() or s
        if is_so(do, args, s):
            if do == "sentry_off":
                mine.pop("sentry", None)
            return {"ok": True, "why": "", "state": s}
    return {"ok": False, "why": "it took the order, but it doesn't show", "state": s}


def main() -> int:
    try:
        with open(CONFIG) as f:
            conf = json.load(f)
        request = json.loads(sys.stdin.read(2000))
        name = request.get("car") if isinstance(request, dict) else None
        if name not in conf["cars"]:
            raise Refused("not one of the cars")
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        with open(os.path.join(STATE_DIR, "%d.json" % sorted(conf["cars"]).index(name)), "a+") as kept:
            fcntl.flock(kept, fcntl.LOCK_EX)             # one at a time for each car
            kept.seek(0)
            mine = json.loads(kept.read() or "{}")
            with open(conf["token_file"]) as f:
                token = json.load(f)["access_token"]
            try:
                out = serve(Car(conf, conf["cars"][name], token), request, mine, conf, dt.date.today().isoformat())
            finally:
                kept.seek(0)
                kept.truncate()
                kept.write(json.dumps(mine))
        syslog.syslog("%s %s: %s" % (name, request.get("do"), "done" if out["ok"] else out["why"]))
    except Refused as e:
        out = {"ok": False, "why": str(e)}
        syslog.syslog("refused: %s" % e)
    except Exception as e:                               # never a trace: it could hold an address with a VIN in it
        out = {"ok": False, "why": "the gate failed (%s)" % type(e).__name__}
        syslog.syslog(out["why"])
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
