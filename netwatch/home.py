"""Home services the house depends on: Homebridge, Home Assistant, the MQTT broker and so on.

Configured as netwatch.services. Every check is a plain read: a web page, a TCP connection, a
message already on the broker, or whether the UniFi gateway sees the device on the network.

  kind             needs                        healthy when
  homebridge       url                          its page answers and every HomeKit bridge it announced accepts a connection
  homeassistant    url                          its page answers (version from its network announcement)
  http             url                          the page answers below HTTP 500
  tcp              host, port                   the port accepts a connection
  mqtt             (broker from .env)           connected to the broker
  mqtt_topic       topic, expect                the topic's last value is `expect`
  mqtt_heartbeat   topic, max_age_seconds       the last message is recent
  file             path, max_age_seconds        the file was written recently
  client           match                        the gateway lists a client whose name, host name or address is `match`
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Dict, List, Optional
from urllib.parse import urlsplit

from .unifi import newer, tidy, version

log = logging.getLogger("netwatch")
LATEST = {"homebridge": ("https://registry.npmjs.org/homebridge/latest", lambda d: d.get("version")),
          "homeassistant": ("https://version.home-assistant.io/stable.json",
                            lambda d: (d.get("homeassistant") or {}).get("default"))}


class Broker:
    """One read-only connection to the home MQTT broker for all MQTT checks."""

    def __init__(self, topics: List[str]):
        self.topics, self.values, self.connected, self.since = topics, {}, False, time.time()
        self.client = None

    def start(self) -> None:
        import paho.mqtt.client as mqtt

        host = os.environ.get("MQTT_HOST")
        if not host:
            return
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="netwatch-%d" % os.getpid())
        if os.environ.get("MQTT_USERNAME"):
            c.username_pw_set(os.environ["MQTT_USERNAME"], os.environ.get("MQTT_PASSWORD"))

        def on_connect(client, userdata, flags, code, props=None):
            self.connected, self.since = not code.is_failure, time.time()
            if self.connected and self.topics:
                client.subscribe([(t, 0) for t in self.topics])

        def on_disconnect(*_):
            self.connected, self.since = False, time.time()

        def on_message(client, userdata, m):
            self.values[m.topic] = (m.payload[:4000].decode(errors="replace"), time.time(), bool(m.retain))
        c.on_connect, c.on_disconnect, c.on_message = on_connect, on_disconnect, on_message
        c.reconnect_delay_set(2, 60)
        c.connect_async(host, int(os.environ.get("MQTT_PORT") or 1883), keepalive=30)
        c.loop_start()
        self.client = c

    def stop(self) -> None:
        if self.client:
            self.client.loop_stop()
            self.client.disconnect()


class Announcements:
    """HomeKit bridges and Home Assistant as they announce themselves on the network (mDNS)."""

    TYPES = ["_hap._tcp.local.", "_home-assistant._tcp.local."]

    def __init__(self):
        self.found: Dict[str, dict] = {}
        self.zc = self.browser = None

    async def start(self) -> None:
        from zeroconf import ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

        self.zc = AsyncZeroconf()

        async def resolve(kind, name):
            info = AsyncServiceInfo(kind, name)
            if not await info.async_request(self.zc.zeroconf, 4000):
                return
            text = {(k or b"").decode(errors="replace"): (v or b"").decode(errors="replace") for k, v in (info.properties or {}).items()}
            v4 = [a for a in info.parsed_addresses() if ":" not in a]
            self.found[name] = {"name": tidy(name.split("._")[0]), "kind": kind, "ip": v4[0] if v4 else None, "port": info.port,
                                "model": text.get("md", ""), "version": text.get("version", "")}

        def changed(zeroconf, service_type, name, state_change):
            if state_change is not ServiceStateChange.Removed:     # a vanished bridge stays listed: the port check tells
                asyncio.ensure_future(resolve(service_type, name))
        self.browser = AsyncServiceBrowser(self.zc.zeroconf, self.TYPES, handlers=[changed])

    async def stop(self) -> None:
        if self.browser:
            await self.browser.async_cancel()
        if self.zc:
            await self.zc.async_close()

    def bridges(self, ip: str) -> List[dict]:
        return sorted((f for f in self.found.values() if f["ip"] == ip and "homebridge" in f["model"].lower()),
                      key=lambda f: f["name"])

    def assistant(self, ip: str) -> Optional[str]:
        return next((f["version"] for f in self.found.values() if f["ip"] == ip and "home-assistant" in f["kind"]), None)


async def can_connect(host: str, port: int, timeout: float = 4.0) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    try:
        await asyncio.wait_for(w.wait_closed(), 2)
    except (OSError, asyncio.TimeoutError):
        pass
    return True


async def address_of(host: str, port: int) -> Optional[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, family=2)
        return infos[0][4][0] if infos else None
    except OSError:
        return None


class Services:
    def __init__(self, specs: List[dict], session):
        self.specs, self.session = specs, session
        topics = [s["topic"] for s in specs if s.get("topic")]
        self.broker = Broker(topics) if any(str(s.get("kind", "")).startswith("mqtt") for s in specs) else None
        self.mdns = Announcements()
        self.clients: Optional[List[dict]] = None       # set by the service from the gateway's client list
        self.latest: Dict[str, str] = {}
        self.latest_at: Dict[str, float] = {}
        self.strikes: Dict[str, int] = {}
        self.started = time.time()

    async def start(self) -> None:
        if self.broker:
            self.broker.start()
        try:
            await self.mdns.start()
        except Exception as e:
            log.warning("no network announcements (mDNS): %s", e)

    async def stop(self) -> None:
        if self.broker:
            self.broker.stop()
        await self.mdns.stop()

    async def newest(self, kind: str) -> Optional[str]:
        """The published version, looked up twice a day."""
        if kind in LATEST and time.time() - self.latest_at.get(kind, 0) > 12 * 3600:
            self.latest_at[kind] = time.time()
            url, pick = LATEST[kind]
            try:
                async with self.session.get(url, headers={"User-Agent": "netwatch"}) as r:
                    if r.status == 200:
                        self.latest[kind] = pick(json.loads(await r.text())) or self.latest.get(kind)
            except Exception as e:
                self.latest_at[kind] = time.time() - 11 * 3600       # try again in an hour
                log.info("newest %s version: %s", kind, e or type(e).__name__)
        return self.latest.get(kind)

    async def page(self, url: str):
        """(answered, milliseconds, body). Home servers sign their own certificates, so those aren't checked."""
        t = time.monotonic()
        async with self.session.get(url, ssl=False, allow_redirects=True) as r:
            text = await r.text(errors="replace")
            return r.status < 500, round((time.monotonic() - t) * 1000), text

    async def check(self, s: dict) -> dict:
        kind, out = s.get("kind", "http"), {"ok": False, "note": ""}
        if kind in ("homebridge", "homeassistant", "http"):
            base = s["url"].rstrip("/")
            out["ok"], out["ms"], _ = await self.page(s["url"])
            u = urlsplit(base)
            ip = await address_of(u.hostname or "", u.port or 80)
            if kind == "homebridge" and out["ok"]:
                try:
                    _, _, text = await self.page(base + "/api/auth/settings")
                    out["version"] = version((json.loads(text).get("env") or {}).get("homebridgeVersion"))
                except ValueError:
                    pass
                bridges = self.mdns.bridges(ip) if ip else []
                up = await asyncio.gather(*(can_connect(b["ip"], b["port"]) for b in bridges))
                down = [b["name"] for b, ok in zip(bridges, up) if not ok]
                if bridges:
                    out["note"] = "%d of %d bridges up" % (len(bridges) - len(down), len(bridges)) if down else "%d bridges" % len(bridges)
                if down:
                    out["part_down"] = down
            if kind == "homeassistant" and ip and self.mdns.assistant(ip):
                out["version"] = version(self.mdns.assistant(ip))
        elif kind == "tcp":
            out["ok"] = await can_connect(s["host"], int(s["port"]))
        elif kind == "mqtt":
            out["ok"] = bool(self.broker and self.broker.connected)
        elif kind in ("mqtt_topic", "mqtt_heartbeat"):
            if not (self.broker and self.broker.connected):
                return {"ok": None, "note": "broker not reachable"}
            got = self.broker.values.get(s["topic"])
            if not got:
                if time.time() - max(self.started, self.broker.since) < 60:
                    return {"ok": None, "note": "waiting for a message"}
                return {"ok": False, "note": "no message"}
            value, at, retained = got
            if kind == "mqtt_topic":
                out["ok"] = value.strip() == str(s.get("expect", "online"))
            else:
                try:                                    # a retained message carries its own time, if any
                    stamp = json.loads(value).get("ts") if retained else None
                    at = float(stamp) if isinstance(stamp, (int, float)) else at
                except (ValueError, AttributeError):
                    pass
                out["ok"] = time.time() - at <= float(s.get("max_age_seconds", 300))
        elif kind == "file":
            try:
                out["ok"] = time.time() - os.stat(os.path.expanduser(s["path"])).st_mtime <= float(s.get("max_age_seconds", 300))
            except OSError:
                out["ok"] = False
        elif kind == "client":
            if self.clients is None:
                return {"ok": None, "note": "waiting for the gateway"}
            want = str(s.get("match", s["name"])).lower()
            out["ok"] = any(want in (c["name"].lower(), c["host"].lower(), c["ip"]) for c in self.clients)
        else:
            raise ValueError("unknown kind %r" % kind)
        return out

    async def poll(self) -> List[dict]:
        async def one(s: dict) -> dict:
            try:
                r = await asyncio.wait_for(self.check(s), 15)
            except Exception as e:
                log.debug("%s: %r", s.get("name"), e)
                r = {"ok": False, "note": "no answer"}
            name = tidy(s["name"])
            # one failed check can be a hiccup: it counts from the second in a row
            self.strikes[name] = self.strikes.get(name, 0) + 1 if r["ok"] is False else 0
            if self.strikes[name] == 1:
                r = {"ok": None, "note": "checking again"}
            r.update(name=name, level=s.get("level", "warn"), main=s.get("kind") in ("homebridge", "homeassistant") or bool(s.get("main")))
            newest = await self.newest(s.get("kind", ""))
            if newer(newest, r.get("version")):
                r["update"] = version(newest)
            return r
        return list(await asyncio.gather(*(one(s) for s in self.specs)))
