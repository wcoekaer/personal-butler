"""Takeover: when something serious happens, every wall display shows the same scene.

An alert that is worth it (`hud.focus`) takes over the screens for as long as it is spoken: the radar with
the drone, the picture of the camera, or what is wrong in the house, with the words that are being said.
The house display gets the scene with its own data (hud.py). The network and minions displays are services of
their own, so Jarvis leaves the scene in a small file for them (SCENE_FILE), with all they need to draw it.

hud/scene.html draws it on all three pages; page() puts it into a page when that is served or published.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
OVERLAY = HERE / "hud" / "scene.html"
MARK = "<!--SCENE-->"
CACHE = Path(os.path.expanduser("~/Library/Caches/jarvis"))
SCENE_FILE = CACHE / "scene.json"

LONGEST_S = 120                                  # a playback that hangs doesn't keep the screens
SHORTEST_S, AFTER_S = 15, 8                      # there is always time to look

# What takes over the screens when hud.focus.kinds doesn't say otherwise: drones, and what is urgent.
KINDS = ("drone", "scanner_drone", "tamper", "alarm", "safety", "earthquake_urgent", "tsunami_local",
         "county_alert_urgent", "city_alert_urgent", "police_notice_urgent", "emergency", "lockdown", "lockdown_breach", "wildfire_plan", "quake_plan")

LOOKS = {   # kind: (panel, level, title)
    "drone": ("airspace", "warn", "Drone nearby"),
    "scanner_drone": ("airspace", "warn", "Drone nearby"),
    "low_aircraft": ("airspace", "crit", "Low aircraft"),
    "aircraft_loiter": ("airspace", "warn", "Aircraft circling"),
    "detection": ("perimeter", "warn", "Person on camera"),
    "tamper": ("house", "warn", "Sensor tampered with"),
    "alarm": ("house", "crit", "Alarm"),
    "safety": ("house", "crit", "Alarm"),
    "earthquake": ("hazard", "warn", "Earthquake"),
    "earthquake_urgent": ("hazard", "crit", "Earthquake"),
    "quake_plan": ("hazard", "crit", "After the earthquake"),
    "tsunami_local": ("hazard", "crit", "Tsunami"),
    "wildfire": ("hazard", "crit", "Wildfire"),
    "wildfire_plan": ("hazard", "crit", "Wildfire plan"),
    "predator": ("perimeter", "warn", "Wild animal"),
    "emergency": ("hazard", "crit", "Emergency alert"),
    "lockdown": ("lockdown", "warn", "Lockdown"),
    "lockdown_breach": ("house", "crit", "Lockdown broken"),
}


def kind_of(ev: dict) -> str:
    """The kind of scene an event is. A smoke, CO or leak alarm in Apple Home, and a weather warning that
    is an emergency, are more than their event kind says."""
    kind = str(ev.get("kind") or "")
    if kind == "homekit" and ev.get("text") == "DETECTED":
        return "safety"
    if kind == "weather_alert" and ev.get("severity") == "Extreme":
        return "emergency"
    return kind


def scene_for(ev: dict, text: str, kinds=None) -> Optional[dict]:
    """How the screens show this event, or None when it is not worth taking them over."""
    kind = kind_of(ev)
    if kind not in (KINDS if kinds is None else kinds):
        return None
    panel, level, title = LOOKS.get(kind, ("hazard", "crit" if "urgent" in kind else "warn", kind.replace("_", " ").capitalize()))
    if kind == "safety" and ev.get("characteristic"):
        title = str(ev["characteristic"]).replace(" Detected", "") + " alarm"
    scene = {"kind": kind, "panel": panel, "level": level, "title": ev.get("title") or title, "text": text}
    for key in ("miles", "dir", "deg", "model", "mag", "place", "room", "accessory"):
        if ev.get(key) not in (None, ""):
            scene[key] = ev[key]
    if ev.get("camera_name"):
        scene["camera"] = ev["camera_name"]
    for key in ("at_zero", "steps"):             # a countdown to this moment, and lines that come one by one
        if ev.get(key):
            scene[key] = ev[key]
    return scene


# --- for the other displays ---------------------------------------------------------------------------

def share(status: dict, path: Path = SCENE_FILE) -> None:
    """Leave the scene for the other displays: the words, and what it takes to draw it."""
    focus = status.get("focus")
    if not focus:
        return
    air = status.get("airspace") or {}
    scene = {"focus": focus, "air": {k: air.get(k) or [] for k in ("drones", "aircraft", "nearby")},
             "map": status.get("radar_map"), "shots": status.get("shots") or [], "at": time.time()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(scene, default=str))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def current(cfg: dict, own_path: Optional[str] = None, path: Path = SCENE_FILE, now: Optional[float] = None) -> Optional[dict]:
    """The scene that is on now, for the snapshot of another display, or None.
    `own_path` is that display's folder on the web host: its page finds the pictures of the house display from there."""
    try:
        scene = json.loads(path.read_text())
        if float(scene["focus"]["until"]) <= (time.time() if now is None else now):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    house = (((cfg.get("hud") or {}).get("remote") or {}).get("path") or "").rstrip("/")
    if own_path and house:
        scene["from"] = os.path.relpath(house, own_path.rstrip("/")) + "/"
    return scene


def file_for(name: str, path: Path = SCENE_FILE, now: Optional[float] = None) -> Optional[Path]:
    """The map or a camera picture of the scene that is on now. Nothing else is served, and nothing after it."""
    scene = current({}, path=path, now=now)
    if not scene or not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,80}\.(jpg|png)", name):
        return None
    if name == (scene.get("map") or {}).get("file"):
        found = path.parent / name
    elif name[:-4] in [str(x.get("id")) for x in scene.get("shots") or []]:
        found = path.parent / "hud-shots" / name
    else:
        return None
    return found if found.is_file() else None


# --- into the pages -------------------------------------------------------------------------------------

def page(source: Path) -> str:
    html = source.read_text()
    return html.replace(MARK, OVERLAY.read_text()) if MARK in html else html


def changed_at(source: Path) -> float:
    """When the page, or what is put into it, last changed."""
    return max(p.stat().st_mtime for p in (source, OVERLAY) if p.exists())


def active(path: Path = SCENE_FILE, now: Optional[float] = None) -> bool:
    return current({}, path=path, now=now) is not None


def soon(seconds: float, last: float, path: Path = SCENE_FILE) -> float:
    """How long another display may wait before it looks again: a new scene must not wait for the next upload."""
    try:
        fresh = path.stat().st_mtime > last
    except OSError:
        fresh = False
    return 0.0 if fresh and active(path) else seconds


async def pause(seconds: float, path: Path = SCENE_FILE) -> None:
    """Sleep, but wake up for a new scene; and don't sleep long while one is on."""
    import asyncio
    began, end = time.time(), time.monotonic() + (min(seconds, 4) if active(path) else seconds)
    while time.monotonic() < end:
        await asyncio.sleep(min(1.0, max(0.05, end - time.monotonic())))
        if soon(1, began, path) == 0.0:
            return


def names(items: List[str], most: int = 4) -> str:
    """"the front door, the gate and 3 more", to be read aloud."""
    items = list(items)
    if len(items) > most:
        items = items[:most] + ["%d more" % (len(items) - most)]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""
