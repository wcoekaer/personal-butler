"""UniFi Protect on a separate NVR, through its Integration API (registered into
feeds.FEEDS; opt-in: it runs when feeds.protect_nvr exists and PROTECT_NVR_API_KEY is set).

The gateway's Protect, and the MQTT bridge that watches it, never see the devices a
separate NVR runs. This feed asks the NVR itself, every poll_seconds:

  - which cameras, sensors, lights, chimes and viewers it has, and whether each is
    connected. One that stays disconnected for offline_minutes is announced
    (nvr_device_offline) and listed in briefings and on the HUD; it is announced again
    when it is back (nvr_device_online);
  - sensor batteries: low ones are listed in briefings;
  - sensor readings (temperature, humidity), handed to the MQTT state as
    /unifi/protect/<MAC>/temperature and /humidity, the topics the bridge used, so
    mqtt.topics specs and their alert ranges work for sensors on the NVR
    (readings: false turns this off).

The API key comes from the NVR's UniFi OS: Settings > Control Plane > Integrations.
Only GET requests are made. The NVR's certificate is self-signed (verify_tls: false).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
from typing import Callable, Dict, List, Optional, Tuple

import feeds
from feeds import Feed, log

KINDS = ("cameras", "sensors", "lights", "chimes", "viewers")
READINGS = ("temperature", "humidity")
# The API answers 10 requests a second per key, shared with the network display (netwatch/).
TRIES = 4


def retry_after(headers) -> float:
    """Seconds to wait after an HTTP 429, as the NVR asks (it says 1)."""
    try:
        return min(10.0, max(1.0, float(headers.get("Retry-After", 1))))
    except (TypeError, ValueError):
        return 1.0


def norm_mac(mac) -> str:
    return re.sub(r"[^0-9A-Fa-f]", "", str(mac)).upper()


def when(iso: str, now: dt.datetime) -> str:
    t = dt.datetime.fromisoformat(iso)
    return t.strftime("%-I:%M %p") if t.date() == now.date() else t.strftime("%a %-I:%M %p")


class ProtectNvr(Feed):
    name = "protect_nvr"
    opt_in = True
    requires_env = ("PROTECT_NVR_API_KEY",)

    def __init__(self, cfg: dict, home: Tuple[float, float]):
        super().__init__(cfg, home)
        # Set by jarvis: MqttState.inject(topic, payload), so readings act like MQTT messages.
        self.sink: Optional[Callable[[str, str], None]] = None

    async def fetch(self, session, path: str):
        url = "https://%s/proxy/protect/integration/v1/%s" % (self.cfg["host"], path)
        headers = {"X-API-KEY": os.environ["PROTECT_NVR_API_KEY"], "Accept": "application/json"}
        for attempt in range(1, TRIES + 1):
            async with session.get(url, headers=headers, ssl=None if self.cfg.get("verify_tls") else False) as r:
                if r.status == 404:
                    return []  # a device kind this Protect version doesn't list
                if r.status == 200:
                    return json.loads(await r.text())
                if r.status != 429 or attempt == TRIES:
                    raise RuntimeError("protect_nvr %s HTTP %s" % (path, r.status))
                wait = retry_after(r.headers)
            await asyncio.sleep(wait)

    async def poll(self, session) -> None:
        if not self.cfg.get("host"):
            raise RuntimeError("protect_nvr: set feeds.protect_nvr.host")
        nvr = await self.fetch(session, "nvrs")
        devices = []
        for kind in KINDS:
            for d in await self.fetch(session, kind) or []:
                if isinstance(d, dict) and d.get("id"):
                    devices.append((kind[:-1], d))
        self.evaluate(nvr if isinstance(nvr, dict) else {}, devices, dt.datetime.now())

    def evaluate(self, nvr: dict, devices: List[Tuple[str, dict]], now: dt.datetime) -> None:
        if nvr.get("name"):
            self.state["nvr"] = nvr["name"]
        nvr_name = self.state.get("nvr") or "NVR"
        known: Dict[str, dict] = self.state.setdefault("devices", {})
        grace = dt.timedelta(minutes=float(self.cfg.get("offline_minutes", 5)))
        current = {}
        for kind, d in devices:
            prev = known.get(d["id"], {})
            connected = d.get("state") == "CONNECTED"
            e = {"name": d.get("name") or prev.get("name") or kind, "kind": kind,
                 "model": d.get("type") or d.get("modelKey") or "", "connected": connected,
                 "since": prev["since"] if prev.get("connected") == connected and prev.get("since")
                 else now.isoformat(timespec="seconds"),
                 "announced": bool(prev.get("announced"))}
            battery = d.get("batteryStatus") or {}
            if battery:
                e["battery"] = battery.get("percentage")
                e["battery_low"] = bool(battery.get("isLow"))
            ev = {"device": d["id"], "device_name": e["name"], "model": e["model"], "device_kind": kind,
                  "nvr": nvr_name}
            if connected and e["announced"]:
                self.emit(dict(ev, kind="nvr_device_online"))
                e["announced"] = False
            elif not connected and not e["announced"] and now - dt.datetime.fromisoformat(e["since"]) >= grace:
                minutes = int((now - dt.datetime.fromisoformat(e["since"])).total_seconds() // 60)
                self.emit(dict(ev, kind="nvr_device_offline", minutes=str(minutes)))
                e["announced"] = True
            current[d["id"]] = e
            if self.sink and self.cfg.get("readings", True) and d.get("mac") and connected:
                for field in READINGS:
                    value = ((d.get("stats") or {}).get(field) or {}).get("value")
                    if value is not None:
                        self.sink("/unifi/protect/%s/%s" % (norm_mac(d["mac"]), field), str(value))
        gone = sorted(known[i]["name"] for i in known if i not in current)
        if gone:
            log.info("protect_nvr: no longer on the %s: %s", nvr_name, ", ".join(gone))
        self.state["devices"] = current

    def fresh(self, now: dt.datetime) -> bool:
        return bool(self.ok_at) and 0 <= (now - self.ok_at).total_seconds() <= self.interval * 3

    def offline(self) -> List[dict]:
        return sorted((e for e in (self.state.get("devices") or {}).values() if not e["connected"]),
                      key=lambda e: e["name"])

    def lines(self, now: dt.datetime) -> List[str]:
        devices = self.state.get("devices") or {}
        nvr = self.state.get("nvr") or "NVR"
        if not self.fresh(now):
            return ["- UniFi Protect devices on the %s (separate NVR): UNKNOWN (NVR not reachable)" % nvr]
        off = self.offline()
        out = ["- UniFi Protect devices offline on the %s (separate NVR): %d of %d" % (nvr, len(off), len(devices))]
        out += ["- NVR %s offline: %s (%s) since %s" % (e["kind"], e["name"], e["model"], when(e["since"], now))
                for e in off]
        out += ["- Low sensor battery (NVR): %s, %s%%" % (e["name"], e.get("battery"))
                for e in sorted(devices.values(), key=lambda e: e["name"]) if e.get("battery_low")]
        return out


feeds.FEEDS["protect_nvr"] = ProtectNvr
