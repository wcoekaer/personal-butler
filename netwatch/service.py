"""The network display's service: polls the sources, judges what is wrong, serves and publishes the page.

Runs as its own process (python -m netwatch). On the local network it serves the page and a
WebSocket on netwatch.port; with netwatch.remote it uploads the page and an encrypted snapshot
to a web folder, in the same format and with the same key as the house display.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import shlex
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import scenes
from . import unifi
from .alerts import AlertBook, condition
from .home import Services
from .hostile import Attempts, inside
from .unifi import NET, NET2, Gateway, behind, num, tidy

log = logging.getLogger("netwatch")
PAGE = Path(__file__).resolve().parent / "page.html"
CACHE = Path(os.path.expanduser("~/Library/Caches/jarvis"))
DAY = 86400

# Gateway log entries worth showing. With a level and hours: also an alert for that long.
EVENTS: Dict[str, Optional[tuple]] = {
    "ADMIN_ACCESS": None, "MADE_CHANGES": None, "NEW_WIRED_CLIENT_CONNECTED": None, "NEW_WIFI_CLIENT_CONNECTED": None,
    "VPN_CLIENT_CONNECTED": None, "VPN_CLIENT_DISCONNECTED": None, "VPN_SITE_TO_SITE_DISCONNECTED": None,
    "TELEPORT_CLIENT_CONNECTED": None, "TELEPORT_CLIENT_DISCONNECTED": None, "FIRMWARE_UPDATED": None,
    "DEVICE_UNREACHABLE": None, "MULTIPLE_DEVICES_UNREACHABLE": None, "DEVICE_RECONNECTED": None, "DEVICE_POWER_CYCLED": None,
    "DEVICE_ADOPTED": None, "ISP_HIGH_LATENCY": None, "ISP_PACKET_LOSS": None, "NETWORK_WAN_FAILED": None,
    "NETWORK_WAN_FAILED_TEMPORARY": None, "NETWORK_WAN_RESTORED": None, "NETWORK_FAILED_OVER_TO_BACKUP_WAN": None,
    "NETWORK_FAILED_OVER_TO_BACKUP_LTE": None, "WAN_PUBLIC_IP_CHANGED": None, "AP_DETECTED_RADAR": None,
    "DEVICE_UPS_POWER_RESTORED": None,
    "THREAT_DETECTED": ("crit", 12), "THREAT_BLOCKED": ("warn", 12), "HONEYPOT_HIT_DETECTED": ("crit", 24),
    "ROGUE_DHCP_SERVER_DETECTED": ("crit", 12), "ROGUE_AP_DETECTED": ("warn", 12), "CLIENT_IP_CONFLICT": ("warn", 6),
    "NETWORK_LOOP_DETECTED_BY_STP": ("warn", 6), "NETWORK_LOOP_DETECTED_BY_KEEPALIVE": ("warn", 6),
    "PORT_BROADCAST_STORM": ("warn", 6), "PORT_ARP_STORM": ("warn", 6), "PORT_DHCP_STORM": ("warn", 6), "PORT_DOS": ("crit", 6),
    "PORT_LOCK_VIOLATION": ("warn", 12), "PORT_POE_FAILURE": ("warn", 12), "POE_BUDGET_EXCEEDED": ("warn", 12),
    "DHCP_POOL_EXHAUSTED": ("crit", 6), "DEVICE_FAN_OFFLINE": ("warn", 24), "DEVICE_FAN_NOT_OPERATING": ("warn", 24),
    "DEVICE_POWER_SUPPLY_OFFLINE": ("warn", 24), "DEVICE_RECONNECTED_SEVERAL_TIMES": ("warn", 12),
    "FIRMWARE_UPDATE_FAILED": ("warn", 24), "FIRMWARE_ROLLBACK": ("warn", 24), "SSL_CERTIFICATE_EXPIRY": ("warn", 48),
    "DEVICE_UPS_BATTERY_POWER": ("crit", 24), "DEVICE_UPS_OFFLINE": ("warn", 12), "CELLULAR_DATA_LIMIT_REACHED": ("warn", 24)}
SIGN_INS = 15           # an admin opening the gateway this often in an hour is a script, a stuck browser or a stranger
MAC = re.compile(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.I)
MANY = {"NEW_WIRED_CLIENT_CONNECTED": "{n} new wired devices", "NEW_WIFI_CLIENT_CONNECTED": "{n} new Wi-Fi devices",
        "FIRMWARE_UPDATED": "{n} devices updated", "AP_DETECTED_RADAR": "{n} radar detections",
        "DEVICE_POWER_CYCLED": "{n} devices power cycled", "DEVICE_RECONNECTED": "{n} devices reconnected",
        "DEVICE_UNREACHABLE": "{n} devices unreachable"}


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


SHORT = {"ADMIN_ACCESS": "{ADMIN} opened UniFi Network from {IP}", "ISP_HIGH_LATENCY": "{WAN_NAME}: high latency",
         "ISP_PACKET_LOSS": "{WAN_NAME}: packet loss", "NETWORK_WAN_FAILED": "{WAN_NAME} went down",
         "NETWORK_WAN_RESTORED": "{WAN_NAME} is back", "NETWORK_WAN_FAILED_TEMPORARY": "{WAN_NAME} dropped briefly",
         "NEW_WIRED_CLIENT_CONNECTED": "New device: {CLIENT}, on {DEVICE}", "NEW_WIFI_CLIENT_CONNECTED": "New device: {CLIENT}, on {DEVICE}",
         "DEVICE_POWER_CYCLED": "{CLIENT} was power cycled by {DEVICE_POWER}", "MADE_CHANGES": "{ADMIN} changed settings: {OBJECT}"}


# kept for "what happened at two o'clock?": not the everyday sign-ins and updates
NOTABLE = {"NEW_WIRED_CLIENT_CONNECTED", "NEW_WIFI_CLIENT_CONNECTED", "NETWORK_WAN_FAILED", "NETWORK_WAN_FAILED_TEMPORARY", "NETWORK_WAN_RESTORED",
           "THREAT_DETECTED", "THREAT_BLOCKED", "HONEYPOT_HIT_DETECTED", "DEVICE_UNREACHABLE", "MULTIPLE_DEVICES_UNREACHABLE", "DEVICE_RECONNECTED",
           "MADE_CHANGES", "VPN_CLIENT_CONNECTED", "TELEPORT_CLIENT_CONNECTED", "WAN_PUBLIC_IP_CHANGED", "DEVICE_UPS_BATTERY_POWER", "DEVICE_UPS_POWER_RESTORED"}
KEEP_LOG = 90 * DAY


def event_text(x: dict) -> str:
    """One short line: our wording if the gateway gave its parts, else its own message filled in."""
    params = {k: MAC.sub("no name", tidy((v or {}).get("name") or "")) for k, v in (x.get("parameters") or {}).items()}

    def fill(text: str) -> str:
        for k, v in params.items():
            text = text.replace("{%s}" % k, v) if v else text
        return text
    text = fill(SHORT.get(str(x.get("event")), "{"))
    if "{" in text:
        text = fill(str(x.get("message_raw") or x.get("title_raw") or x.get("event") or "")).split(". ")[0]
    return MAC.sub("a device", tidy(text)).rstrip(".")


def feed(rows: List[dict], most: int = 20) -> List[dict]:
    """Newest first; a run of the same event (ten access points updating) becomes one line."""
    out: List[dict] = []
    for x in sorted(rows, key=lambda r: -(r.get("timestamp") or 0)):
        at, event = (x.get("timestamp") or 0) / 1000.0, x.get("event")
        who = (x.get("parameters") or {}).get("ADMIN", {}).get("name") if event == "ADMIN_ACCESS" else None
        last = out[-1] if out else None
        ip = ((x.get("parameters") or {}).get("IP") or {}).get("name")
        if last and last["event"] == event and last["who"] == who and last["first"] - at < 3600:
            last["n"] += 1
            last["from"].add(ip)
            last["first"] = at
            continue
        if len(out) >= most:
            break
        rule = EVENTS.get(str(event))
        out.append({"at": round(at), "event": event, "who": who, "n": 1, "first": at, "from": {ip}, "text": event_text(x),
                    "level": rule[0] if rule else ""})
    for e in out:
        if e["n"] > 1 and e["who"] and len(e["from"]) > 1:
            e["text"] = "%s opened UniFi Network %d times, from %d addresses" % (e["who"], e["n"], len(e["from"]))
        elif e["n"] > 1:
            e["text"] = MANY[e["event"]].replace("{n}", str(e["n"])) if e["event"] in MANY else "%s (%d times)" % (e["text"], e["n"])
        del e["event"], e["who"], e["first"], e["n"], e["from"]
    return out


class Remote:
    """The web folder. One SSH connection is kept open, so an upload costs next to nothing.

    Each upload first asks when the previous snapshot was last read: if a browser fetched it,
    someone is watching, and the service goes live (the gateway's event stream, quick uploads).
    The minions display (minions/) publishes its own page with it."""

    def __init__(self, cfg: dict, key: str, source: Path = PAGE, name: str = "netwatch"):
        self.cfg, self.key, self.page = cfg, key, ""
        self.source, self.name = source, name
        self.read_at = 0.0

    def command(self, script: str) -> List[str]:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=15",
               "-o", "ControlMaster=auto", "-o", "ControlPersist=180", "-o", "ControlPath=" + os.path.expanduser("~/.ssh/%s-%%C" % self.name)]
        if self.cfg.get("identity"):
            cmd += ["-i", os.path.expanduser(self.cfg["identity"])]
        if self.cfg.get("user"):
            cmd += ["-l", self.cfg["user"]]
        return cmd + [self.cfg["host"], script]

    async def put(self, name: str, data: bytes) -> str:
        q = shlex.quote(self.cfg["path"].rstrip("/") + "/" + name)
        p = await asyncio.create_subprocess_exec(
            *self.command("stat -c '%%X %%Y' %s 2>/dev/null; cat > %s.tmp && chmod 644 %s.tmp && mv %s.tmp %s" % (q, q, q, q, q)),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(p.communicate(data), 45)
        except asyncio.TimeoutError:
            p.kill()
            raise RuntimeError("upload of %s timed out" % name)
        if p.returncode:
            raise RuntimeError("upload of %s failed: %s" % (name, err.decode(errors="replace").strip()[:200]))
        return out.decode(errors="replace")

    async def push(self, status: dict) -> None:
        from hud import encrypt_bytes           # same format and key as the house display; gzip: a fifth of the size

        html = scenes.page(self.source).encode()
        digest = hashlib.sha1(html).hexdigest()
        if digest != self.page:
            await self.put("index.html", html)
            await self.put("version.txt", digest.encode())        # open pages reload when this changes
            self.page = digest
        before = (await self.put("status.enc", encrypt_bytes(gzip.compress(
            json.dumps(status, default=str, separators=(",", ":")).encode()), self.key).encode())).split()
        if len(before) == 2 and int(before[0]) > int(before[1]):  # read after it was written
            self.read_at = time.time()


class Watch:
    def __init__(self, cfg: dict, session):
        self.cfg, self.net = cfg, cfg.get("netwatch") or {}
        self.session = session
        self.gateway = Gateway(session, self.net)
        self.services = Services(self.net.get("services") or [], session)
        self.book = AlertBook(CACHE / "netwatch-alerts.json", self.net.get("ignore"), float(self.net.get("quiet_after_days", 7)))
        self.attempts = Attempts()
        self.devices: Dict[str, dict] = {}
        self.networks: List[dict] = []
        self.balance: dict = {}
        self.tests: List[dict] = []
        self.trace: List[list] = []
        self.connections: List[dict] = []
        self.mesh: List[dict] = []
        self.clients: dict = {}
        self.vpn_users = 0
        self.apps: Dict[str, Any] = {}
        self.system: dict = {}
        self.ids: dict = {}
        self.inside: dict = {}
        self.log_rows: Dict[str, dict] = {}
        self.event_names: List[str] = []
        self.home: List[dict] = []
        self.live: deque = deque(maxlen=100)
        self.sources: Dict[str, dict] = {}
        self.local_clients: set = set()
        self.remote: Optional[Remote] = None
        self.history_file = CACHE / "netwatch-history.json"
        self.history: Dict[str, Dict[str, list]] = self._load_history()     # uplink -> {10-minute slot: [sum ms, n, max]}
        self.admins: Optional[List[str]] = None

    def _load_history(self) -> dict:
        try:
            return json.loads(self.history_file.read_text())
        except (OSError, ValueError):
            return {}

    # ------------------------------------------------------------------ who is watching
    def watched(self) -> bool:
        return bool(self.local_clients) or bool(self.remote and time.time() - self.remote.read_at < 60)

    # ------------------------------------------------------------------ polls
    def gw(self) -> dict:
        return next((d for d in self.devices.values() if unifi.kind_of(d) == "gateway"), {})

    def take_device(self, d: dict) -> None:
        mac = str(d.get("mac") or "").lower()
        if not mac or (mac not in self.devices and not d.get("type")):
            return
        self.devices.setdefault(mac, {}).update(d)
        if unifi.kind_of(self.devices[mac]) == "gateway":
            self.sample()

    async def poll_devices(self) -> None:
        rows = (await self.gateway.get(NET + "stat/device"))["data"]
        if not rows:
            raise RuntimeError("the gateway listed no devices")
        self.devices = {str(d["mac"]).lower(): d for d in rows}
        self.sample()

    def sample(self) -> None:
        """Remember throughput (last minutes) and latency (24 h) of each uplink."""
        gw, now = self.gw(), time.time()
        uplinks = self.uplinks()
        if not gw or not uplinks:
            return
        row = [round(now)]
        for w in uplinks:
            row += [w["down"] // 1000, w["up"] // 1000]
        if not self.live or (now - self.live[-1][0] >= 2 and row[1:] != self.live[-1][1:]) or len(row) != len(self.live[-1]):
            if self.live and len(row) != len(self.live[-1]):
                self.live.clear()
            self.live.append(row)
            slot = str(int(now // 600))
            for w in uplinks:
                if w["ms"] is not None and w["state"] == "online":
                    s = self.history.setdefault(w["id"], {}).setdefault(slot, [0, 0, 0])
                    s[0], s[1], s[2] = s[0] + w["ms"], s[1] + 1, max(s[2], w["ms"])

    def uplinks(self) -> List[dict]:
        return unifi.wans(self.gw(), self.networks, self.balance, self.tests) if self.networks else []

    async def poll_setup(self) -> None:
        self.networks = (await self.gateway.get(NET + "rest/networkconf"))["data"]
        self.balance = await self.gateway.get(NET2 + "wan/load-balancing/status")
        isp = await self.gateway.get(NET2 + "isp/status")
        self.tests = isp.get("speedtest_historical") or []
        stats = (isp.get("uplink_status") or {}).get("statistics") or []
        self.trace = [[int(s["timestamp"] / 1000), round((s.get("received_bytes_rate_avg") or 0) * 8 / 1000),
                       round((s.get("transmitted_bytes_rate_avg") or 0) * 8 / 1000)] for s in stats if s.get("timestamp")]
        settings = {s.get("key"): s for s in (await self.gateway.get(NET + "get/setting"))["data"]}
        ips, geo = settings.get("ips") or {}, (settings.get("usg_geo") or {}).get("ip_filtering") or {}
        self.ids = {"mode": ips.get("ips_mode") or "disabled", "honeypot": bool(ips.get("honeypot_enabled")),
                    "blocked": [c for c in str(geo.get("countries") or "").split(",") if c] if geo.get("enabled") else []}

    async def poll_vpn(self) -> None:
        self.connections = (await self.gateway.get(NET2 + "vpn/connections")).get("connections") or []
        health = (await self.gateway.get(NET + "stat/health"))["data"]
        self.vpn_users = next((int(h.get("remote_user_num_active") or 0) for h in health if h.get("subsystem") == "vpn"), 0)
        self.mesh = await self.gateway.get(NET2 + "magicsitetositevpn/configs") if any(
            n.get("vpn_type") == "sdwan-mesh-tunnel" for n in self.networks) else []

    async def poll_clients(self) -> None:
        rows = (await self.gateway.get(NET + "stat/sta"))["data"]
        self.services.clients = [{"name": tidy(c.get("name")), "host": tidy(c.get("hostname")), "ip": str(c.get("ip") or c.get("last_ip") or "")}
                                 for c in rows]
        wifi = [c for c in rows if not c.get("is_wired")]
        self.clients = {"total": len(rows), "wifi": len(wifi), "wired": len(rows) - len(wifi),
                        "networks": Counter(str(c["essid"]) for c in wifi if c.get("essid")).most_common(3)}

    def window(self, seconds: float) -> dict:
        now = time.time()
        return {"timestampFrom": int((now - seconds) * 1000), "timestampTo": int(now * 1000)}

    async def poll_attempts(self) -> None:
        span = 7 * DAY if not self.attempts.latest else min(7 * DAY, time.time() - self.attempts.latest + 300)
        self.attempts.add(await self.gateway.rows(NET2 + "traffic-flows", dict(
            self.window(span), pageSize=500, action=["blocked"], direction=["incoming"])))
        self.attempts.forget(time.time())

    async def poll_inside(self) -> None:
        self.inside = inside(await self.gateway.rows(NET2 + "traffic-flows", dict(
            self.window(DAY), pageSize=500, action=["blocked"], direction=["local"])))

    async def poll_log(self) -> None:
        if not self.event_names:                # names differ between versions, and an unknown one is refused
            offered = json.dumps(await self.gateway.get(NET2 + "system-log/setting"))
            self.event_names = [e for e in EVENTS if '"%s"' % e in offered] or ["ADMIN_ACCESS"]
        first = not self.log_rows
        rows = await self.gateway.rows(NET2 + "system-log/all", dict(
            self.window(7 * DAY if first else 2 * 3600), pageSize=100, events=self.event_names), 8 if first else 2)
        self.log_rows.update({r["id"]: r for r in rows if r.get("id") and not self.own(r)})
        cutoff = (time.time() - 7 * DAY) * 1000
        self.log_rows = {k: r for k, r in self.log_rows.items() if (r.get("timestamp") or 0) >= cutoff}
        self.remember()
        if self.admins is None:
            known = CACHE / "netwatch-admins.json"
            try:
                self.admins = json.loads(known.read_text())
            except (OSError, ValueError):       # first run: whoever signed in during the last week is known
                self.admins = sorted({self.admin(r) for r in self.log_rows.values() if r.get("event") == "ADMIN_ACCESS"})
                known.parent.mkdir(parents=True, exist_ok=True)
                known.write_text(json.dumps(self.admins))

    def remember(self, path: Optional[Path] = None) -> None:
        """What happened on this network, kept for the assistant (reconstruct.py): new devices, failures, threats."""
        path = path or CACHE / "netwatch-log.json"
        rows = {str(k): {"at": round((r.get("timestamp") or 0) / 1000), "text": event_text(r)} for k, r in self.log_rows.items()
                if r.get("event") in NOTABLE}
        try:
            old = json.loads(path.read_text())
        except (OSError, ValueError):
            old = {}
        both = {k: r for k, r in dict(old, **rows).items() if r["at"] >= time.time() - KEEP_LOG}
        if both != old:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(both))
            os.chmod(tmp, 0o600)
            tmp.replace(path)

    @staticmethod
    def admin(row: dict) -> str:
        return tidy(((row.get("parameters") or {}).get("ADMIN") or {}).get("name")) or "unknown"

    def own(self, row: dict) -> bool:
        """This service signing in: our own account, from this Mac."""
        ip = ((row.get("parameters") or {}).get("IP") or {}).get("name")
        return row.get("event") == "ADMIN_ACCESS" and self.admin(row) == self.gateway.user and ip == self.gateway.local_ip

    async def poll_protect(self) -> None:
        self.apps["protect"] = unifi.protect_summary(await self.gateway.get("/proxy/protect/api/bootstrap"))

    async def poll_access(self) -> None:
        self.apps["access"] = unifi.access_summary((await self.gateway.get("/proxy/access/api/v2/devices/topology4"))["data"])

    async def poll_talk(self) -> None:
        self.apps["talk"] = unifi.talk_summary(await self.gateway.get("/proxy/talk/api/devices"))

    async def poll_connect(self) -> None:
        self.apps["connect"] = unifi.connect_summary((await self.gateway.get("/proxy/connect/api/v2/devices"))["data"])

    async def poll_system(self) -> None:
        self.system = unifi.system_summary(await self.gateway.get("/api/system"))

    async def poll_nvr(self) -> None:
        from protect_nvr import TRIES, retry_after       # Jarvis polls the same NVR with the same key

        base = "https://%s/proxy/protect/integration/v1/" % self.net["nvr"]["host"]
        headers = {"X-API-KEY": os.environ["PROTECT_NVR_API_KEY"], "Accept": "application/json"}

        async def read(path):
            for attempt in range(1, TRIES + 1):
                async with self.session.get(base + path, headers=headers, ssl=False) as r:
                    if r.status == 404:
                        return []
                    if r.status == 200:
                        return json.loads(await r.text())
                    if r.status != 429 or attempt == TRIES:
                        raise RuntimeError("NVR %s HTTP %d" % (path, r.status))
                    wait = retry_after(r.headers)
                await asyncio.sleep(wait)
        info, nvr = await read("meta/info"), await read("nvrs")
        devices = {k: await read(k) for k in ("cameras", "sensors", "lights", "chimes", "viewers")}
        self.apps["nvr"] = unifi.nvr_summary(nvr if isinstance(nvr, dict) else {}, info or {}, devices)

    async def poll_services(self) -> None:
        self.home = await self.services.poll()

    # ------------------------------------------------------------------ what is wrong
    def fresh(self, source: str, now: float) -> bool:
        s = self.sources.get(source) or {}
        return bool(s.get("ok_at")) and now - s["ok_at"] <= s["every"] * 3 + 20

    def judge(self, now: Optional[float] = None) -> None:
        now = now or time.time()
        checks = {"devices": self.wrong_devices, "uplinks": self.wrong_uplinks, "vpn": self.wrong_vpn, "protect": self.wrong_protect,
                  "nvr": self.wrong_nvr, "access": self.wrong_access, "talk": self.wrong_talk, "connect": self.wrong_connect,
                  "system": self.wrong_system, "attempts": self.wrong_attempts, "log": self.wrong_log, "services": self.wrong_services}
        needs = {"uplinks": ("devices", "setup"), "vpn": ("vpn", "setup")}
        for source, check in checks.items():
            if all(self.fresh(n, now) for n in needs.get(source, (source,))):
                self.book.report(source, check(now), now)
        self.book.report("contact", self.wrong_contact(now), now)
        self.book.save()

    def wrong_contact(self, now: float) -> Dict[str, dict]:
        out = {}
        names = {"protect": "UniFi Protect", "access": "UniFi Access", "talk": "UniFi Talk", "connect": "UniFi Connect",
                 "nvr": "the Protect NVR", "devices": "the gateway"}
        lost = [s for s, v in self.sources.items() if v["fails"] >= 3]
        if "devices" in lost:
            return {"gateway": condition("crit", "Gateway not answering", self.sources["devices"]["error"])}
        for s in lost:
            if s in names:
                out[s] = condition("crit" if s == "nvr" else "warn", "No answer from " + names[s], self.sources[s]["error"])
        return out

    def wrong_devices(self, now: float) -> Dict[str, dict]:
        tree, out = unifi.nodes(list(self.devices.values())), {}
        by = {n["id"]: n for n in tree}
        dark = {n["id"] for n in tree if n["state"] in ("offline", "isolated")}
        hot = float(self.net.get("hot_c", 80))

        def cut_off_above(n: dict) -> bool:
            seen = set()
            while n["up"] and n["up"] not in seen:
                seen.add(n["up"])
                if n["up"] in dark:
                    return True
                n = by[n["up"]]
            return False
        what = {"ap": "Access point", "switch": "Switch", "bridge": "Bridge", "cell": "5G modem", "power": "Power unit", "gateway": "Gateway"}
        for n in tree:
            if n["id"] in dark:
                if cut_off_above(n):            # the device above it is the cause: one alert, not twenty
                    continue
                lost = behind(tree, n["id"])
                names = ", ".join(x["name"] for x in lost[:4]) + (" and %d more" % (len(lost) - 4) if len(lost) > 4 else "")
                out[n["id"]] = condition("warn" if n["kind"] == "power" else "crit", "%s offline" % n["name"],
                                         "Also cuts off " + names if lost else what[n["kind"]], grace=40,
                                         since=n.get("since") if 0 < now - (n.get("since") or 0) < 30 * DAY else None)
            elif n["state"] == "missed":
                out[n["id"] + "-missed"] = condition("warn", "%s not reporting" % n["name"], what[n["kind"]], grace=90)
            if n.get("hot"):
                out[n["id"] + "-hot"] = condition("crit", "%s overheating" % n["name"], "%s °C" % n["temp"] if n.get("temp") else "")
            elif (n.get("temp") or 0) >= hot:
                out[n["id"] + "-hot"] = condition("warn", "%s is hot" % n["name"], "%d °C" % n["temp"], grace=120)
            if n["cpu"] >= 95:
                out[n["id"] + "-cpu"] = condition("warn", "%s is overloaded" % n["name"], "CPU %d%%" % n["cpu"], grace=300)
        return out

    def wrong_uplinks(self, now: float) -> Dict[str, dict]:
        out, ups = {}, self.uplinks()
        slow = float(self.net.get("latency_warn_ms", 150))
        if ups and all(w["state"] != "online" for w in ups):
            out["all"] = condition("crit", "No internet connection", "All %d uplinks are down" % len(ups), grace=10)
        for w in ups:
            if w["state"] != "online":
                out[w["id"]] = condition("warn" if w["role"] == "backup" else "crit", "%s down" % w["name"],
                                         "Backup uplink" if w["role"] == "backup" else "Internet uplink", grace=15)
            elif w["checks"] and not any(w["checks"]):
                out[w["id"] + "-checks"] = condition("warn", "%s is failing its checks" % w["name"], "Linked, but no test target answers", grace=45)
            elif (w["ms"] or 0) >= slow:
                out[w["id"] + "-slow"] = condition("warn", "%s is slow to respond" % w["name"], "%d ms" % w["ms"], grace=90)
        main = [w for w in ups if w["role"] == "active"]
        if main and all(w["state"] != "online" for w in main) and any(w["state"] == "online" for w in ups):
            out["backup"] = condition("warn", "Running on the backup uplink", next(w["name"] for w in ups if w["state"] == "online"), grace=15)
        return out

    def wrong_vpn(self, now: float) -> Dict[str, dict]:
        return {t["name"]: condition("warn", "VPN %s down" % t["name"], "Mesh link" if t["kind"] == "mesh" else "Site-to-site tunnel",
                                     grace=300, group="vpn", many="{n} VPN tunnels down")
                for t in unifi.tunnels(self.networks, self.connections, self.mesh) if t["state"] == "down"}

    def _down(self, devices: List[dict], where: str, group: str, many: str, level: str = "warn") -> Dict[str, dict]:
        out = {}
        for d in devices:
            if not d["ok"]:
                since = d.get("since")
                out[d["name"]] = condition(level, "%s offline" % d["name"], where, grace=120, group=group, many=many,
                                           since=since if since and time.time() - since < 365 * DAY else None)
            if d.get("battery_low"):
                out[d["name"] + "-battery"] = condition("warn", "%s: low battery" % d["name"], where, group=group + "-battery",
                                                        many="{n} low sensor batteries")
        return out

    def wrong_protect(self, now: float) -> Dict[str, dict]:
        p = self.apps["protect"]
        out = self._down(p["devices"], "Protect on the gateway", "protect", "{n} Protect devices offline")
        for d in p["disks"]:
            if not d["ok"]:
                out["disk%s" % d["slot"]] = condition("crit", "Recording disk %s has a fault" % d["slot"], "Gateway")
        return out

    def wrong_nvr(self, now: float) -> Dict[str, dict]:
        return self._down(self.apps["nvr"]["devices"], "Protect on " + self.apps["nvr"]["name"], "nvr", "{n} NVR devices offline")

    def wrong_access(self, now: float) -> Dict[str, dict]:
        return self._down(self.apps["access"], "UniFi Access", "access", "{n} door devices offline", "crit")

    def wrong_talk(self, now: float) -> Dict[str, dict]:
        return self._down(self.apps["talk"], "UniFi Talk phone", "talk", "{n} phones offline")

    def wrong_connect(self, now: float) -> Dict[str, dict]:
        return self._down(self.apps["connect"], "UniFi Connect", "connect", "{n} Connect devices offline")

    def wrong_system(self, now: float) -> Dict[str, dict]:
        out = {}
        for d in self.system.get("disks") or []:
            if not d["ok"] or d["bad"]:
                out["disk%s" % d["slot"]] = condition("crit", "Gateway disk %s has a fault" % d["slot"], "%s bad sectors" % d["bad"] if d["bad"] else "")
            elif num(d.get("life")) is not None and d["life"] <= 10:
                out["disk%s-life" % d["slot"]] = condition("warn", "Gateway disk %s is wearing out" % d["slot"], "%d%% life left" % d["life"])
        for i, h in enumerate(self.system.get("raid") or []):
            if h.lower() not in ("health", "healthy", "good", "normal", "optimal"):
                out["raid%d" % i] = condition("crit", "Gateway storage is not healthy", h)
        for a in self.system.get("apps") or []:
            if not a["running"]:
                out["app-" + a["name"]] = condition("crit", "UniFi %s stopped" % a["name"].capitalize(), "Application not running", grace=180)
        return out

    def wrong_attempts(self, now: float) -> Dict[str, dict]:
        s = self.attempts.summary(now)
        limit = max(float(self.net.get("spike_min", 100)), 3 * s["normal"])
        if s["hour"] < limit:
            return {}
        return {"spike": condition("warn", "Surge of connection attempts", "%d in the last hour, normally about %d" % (s["hour"], s["normal"]))}

    def wrong_log(self, now: float) -> Dict[str, dict]:
        out: Dict[str, dict] = {}
        restored = max([r["timestamp"] / 1000 for r in self.log_rows.values() if r.get("event") == "DEVICE_UPS_POWER_RESTORED"] or [0])
        for r in self.log_rows.values():
            event, at = str(r.get("event")), (r.get("timestamp") or 0) / 1000
            rule = EVENTS.get(event)
            if event == "ADMIN_ACCESS" and self.admins is not None and now - at < DAY and self.admin(r) not in self.admins:
                out["admin-" + self.admin(r)] = condition("crit", "New admin signed in: " + self.admin(r), event_text(r), since=at, once=True)
            if not rule or now - at > rule[1] * 3600 or (event == "DEVICE_UPS_BATTERY_POWER" and restored > at):
                continue
            key = event + "-" + event_text(r)[:80]
            if key not in out or out[key]["since"] < at:
                out[key] = condition(rule[0], tidy(str(r.get("title_raw") or event.replace("_", " ").capitalize())), event_text(r), since=at,
                                     once=True, group=event, many="{n} × " + tidy(str(r.get("title_raw") or event)))
        hour = Counter(self.admin(r) for r in self.log_rows.values()
                       if r.get("event") == "ADMIN_ACCESS" and now - (r.get("timestamp") or 0) / 1000 < 3600)
        for who, n in hour.items():
            if n >= SIGN_INS:
                out["burst-" + who] = condition("warn", "Many sign-ins as " + who, "%d to UniFi Network in the last hour" % n)
        for c in out.values():                  # titles can hold placeholders too
            if "{" in c["title"]:
                c["title"] = c["detail"][:60]
        return out

    def wrong_services(self, now: float) -> Dict[str, dict]:
        out = {}
        for s in self.home:
            if s["ok"] is False:
                out[s["name"]] = condition(s["level"], "%s down" % s["name"], s.get("note") or "Not answering", grace=20)
            for b in s.get("part_down") or []:
                out[b] = condition("warn", "%s down" % b, "Homebridge bridge", grace=60)
        return out

    # ------------------------------------------------------------------ the snapshot
    def updates(self) -> List[dict]:
        out = list(self.system.get("updates") or [])
        for n in unifi.nodes(list(self.devices.values())):
            if n.get("update"):
                out.append({"name": n["name"], "from": n["version"], "to": n["update"]})
        for d in (self.apps.get("protect") or {}).get("devices") or []:
            if d.get("update"):
                out.append({"name": d["name"], "from": d["version"], "to": d["update"]})
        for d in self.apps.get("talk") or []:
            if d.get("update"):
                out.append({"name": d["name"], "from": d["version"], "to": d["update"]})
        for s in self.home:
            if s.get("update"):
                out.append({"name": s["name"], "from": s["version"], "to": s["update"], "home": True})
        return out

    def app_rows(self) -> List[dict]:
        p, nvr = self.apps.get("protect"), self.apps.get("nvr")
        versions = {a["name"]: a["version"] for a in self.system.get("apps") or []}
        rows = []

        def row(key: str, name: str, devices: Optional[List[dict]], unit: str, ver: Optional[str]) -> None:
            if devices is None:
                if key in self.sources:
                    rows.append({"name": name, "unit": unit, "version": ver, "ok": None})
                return
            down = [d["name"] for d in devices if not d["ok"]]
            rows.append({"name": name, "unit": unit, "version": ver, "ok": len(devices) - len(down), "total": len(devices), "down": down[:4]})
        row("protect", "Protect, gateway", p and p["devices"], "devices", (p or {}).get("version"))
        row("nvr", "Protect, " + ((nvr or {}).get("name") or "NVR"), nvr and nvr["devices"], "devices", (nvr or {}).get("version"))
        row("access", "Access", self.apps.get("access"), "door devices", versions.get("access"))
        row("talk", "Talk", self.apps.get("talk"), "phones", versions.get("talk"))
        row("connect", "Connect", self.apps.get("connect"), "devices", versions.get("connect"))
        return rows

    def status(self, now: Optional[float] = None) -> dict:
        now = now or time.time()
        gw, tree, ups = self.gw(), unifi.nodes(list(self.devices.values())), self.uplinks()
        slots = [str(int(now // 600) - i) for i in range(143, -1, -1)]
        for w in ups:
            h = self.history.get(w["id"]) or {}
            trend = [round(h[s][0] / h[s][1], 1) if s in h and h[s][1] else None for s in slots]
            while trend and trend[0] is None:       # what is missing at the start is simply not known yet
                trend.pop(0)
            w["trend"] = trend
        stats = gw.get("system-stats") or {}
        temps = [t.get("value") for t in gw.get("temperatures") or [] if t.get("type") == "cpu"]
        feeds = self.cfg.get("feeds") or {}
        home = feeds.get("home") or {}
        power = [n for n in tree if n["kind"] == "power" and n.get("load")]
        lost = sorted(s for s, v in self.sources.items() if v["fails"] >= 3 or not self.fresh(s, now))
        s = {"v": 1, "assistant": self.cfg.get("assistant_name", "Hearth"), "location": self.cfg.get("location", ""),
             "generated_at": round(now, 1), "live_link": self.watched(),
             "home": [round(float(home["lng"]), 1), round(float(home["lat"]), 1)] if "lat" in home and "lng" in home else None,
             "gateway": {"name": tidy(gw.get("name")), "cpu": round(num(stats.get("cpu"), 0) or 0), "mem": round(num(stats.get("mem"), 0) or 0),
                         "temp": round(temps[0]) if temps and temps[0] else None, "uptime": int(num(gw.get("uptime"), 0) or 0),
                         "os": self.system.get("os"), "disks": self.system.get("disks")},
             "wans": ups, "live": {"ids": [w["id"] for w in ups], "rows": list(self.live)[-90:]}, "trace": self.trace,
             "nodes": tree, "clients": self.clients,
             "poe": [sum((n.get("poe") or [0])[0] for n in tree), sum((n.get("poe") or [0, 0])[1] for n in tree)],
             "rack": [sum(n["load"][0] for n in power), sum(n["load"][1] for n in power)] if power else None,
             "apps": self.app_rows(), "services": [{k: v for k, v in x.items() if k not in ("level",)} for x in self.home],
             "tunnels": unifi.tunnels(self.networks, self.connections, self.mesh), "vpn_users": self.vpn_users,
             "hostile": dict(self.attempts.summary(now), inside=self.inside, guard=self.ids, ready=self.fresh("attempts", now),
                             threats=sum(1 for r in self.log_rows.values() if r.get("event") in ("THREAT_DETECTED", "THREAT_BLOCKED")),
                             traps=sum(1 for r in self.log_rows.values() if r.get("event") == "HONEYPOT_HIT_DETECTED")),
             "alerts": self.book.view(now), "events": feed(list(self.log_rows.values())), "updates": self.updates(),
             "sources": {"total": len(self.sources), "lost": lost}, "house": self.house(),
             "scene": scenes.current(self.cfg, (self.net.get("remote") or {}).get("path"), now=now)}
        return s

    def house(self) -> dict:
        """Where the house display is: a folder beside ours on the same web host, and its local port."""
        hud = self.cfg.get("hud") or {}
        theirs, ours = hud.get("remote") or {}, self.net.get("remote") or {}
        beside = theirs.get("enabled") and theirs.get("host") == ours.get("host") and \
            os.path.dirname(str(theirs.get("path")).rstrip("/")) == os.path.dirname(str(ours.get("path")).rstrip("/"))
        return {"path": "../%s/" % os.path.basename(str(theirs["path"]).rstrip("/")) if beside else None,
                "port": int(hud.get("port", 8790)) if hud.get("enabled") else None}

    # ------------------------------------------------------------------ running
    async def keep(self, name: str, every: float, poll: Callable[[], Awaitable[None]]) -> None:
        s = self.sources[name] = {"every": every, "ok_at": 0.0, "fails": 0, "error": ""}
        while True:
            try:
                await asyncio.wait_for(poll(), 60)
                if s["fails"]:
                    log.info("%s: answering again", name)
                s.update(ok_at=time.time(), fails=0, error="")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                s["fails"] += 1
                s["error"] = (str(e) or type(e).__name__)[:120]
                if s["fails"] in (1, 3) or s["fails"] % 100 == 0:
                    log.warning("%s: %s (failure %d)", name, s["error"], s["fails"])
            await asyncio.sleep(every if not s["fails"] else min(60.0, max(5.0, every)))

    async def keep_stream(self) -> None:
        """Follow the gateway's event stream while someone is watching."""
        while True:
            if self.watched() and self.devices:
                try:
                    await self.gateway.stream(self.take_device, self.watched)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.info("event stream: %s", e or type(e).__name__)
                    await asyncio.sleep(10)
            await asyncio.sleep(2)

    def polls(self) -> List[tuple]:
        jobs = [("devices", 20, self.poll_devices), ("setup", 300, self.poll_setup), ("clients", 30, self.poll_clients),
                ("vpn", 60, self.poll_vpn), ("attempts", 20, self.poll_attempts), ("inside", 300, self.poll_inside),
                ("log", 20, self.poll_log), ("system", 300, self.poll_system)]
        wanted = self.net.get("apps") or ["protect", "access", "talk", "connect"]
        jobs += [(a, 60, getattr(self, "poll_" + a)) for a in ("protect", "access", "talk", "connect") if a in wanted]
        if (self.net.get("nvr") or {}).get("host") and os.environ.get("PROTECT_NVR_API_KEY"):
            jobs.append(("nvr", 60, self.poll_nvr))
        if self.services.specs:
            jobs.append(("services", 30, self.poll_services))
        return jobs

    def save_history(self) -> None:
        oldest = int(time.time() // 600) - 150
        self.history = {w: {k: v for k, v in h.items() if int(k) >= oldest} for w, h in self.history.items()}
        self.history_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.history_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.history))
        tmp.replace(self.history_file)


def make_app(watch: Any, token: str, page: Path = PAGE):
    """The page, its data and a WebSocket. `watch` has status() and local_clients."""
    from aiohttp import WSMsgType, web

    def allowed(request) -> bool:
        return not token or request.query.get("token") == token or request.cookies.get("jarvis_hud") == token

    async def index(request):
        if not allowed(request):
            return web.Response(status=401, text="Add ?token=... to the address (HUD_TOKEN in .env).")
        html = scenes.page(page).replace("<!--SOURCE-->", '<script>window.NETWATCH_SOURCE = "ws";</script>')
        resp = web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})
        if token and request.query.get("token") == token:
            resp.set_cookie("jarvis_hud", token, max_age=365 * DAY, httponly=True, samesite="Strict")
        return resp

    async def status_json(request):
        if not allowed(request):
            return web.Response(status=401)
        return web.json_response(watch.status(), dumps=lambda o: json.dumps(o, default=str))

    async def ws_handler(request):
        if not allowed(request):
            return web.Response(status=401)
        ws = web.WebSocketResponse(heartbeat=30, compress=True)
        await ws.prepare(request)
        watch.local_clients.add(ws)
        try:
            await ws.send_str(json.dumps(watch.status(), default=str))
            async for m in ws:
                if m.type == WSMsgType.ERROR:
                    break
        finally:
            watch.local_clients.discard(ws)
        return ws

    async def scene_file(request):
        path = scenes.file_for(request.match_info["name"]) if allowed(request) else None
        return web.FileResponse(path, headers={"Cache-Control": "private, max-age=600"}) if path else web.Response(status=404)

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/scene/{name}", scene_file)
    app.router.add_get("/status.json", status_json)
    app.router.add_get("/ws", ws_handler)
    return app


async def publish_local(watch: Watch) -> None:
    """Judge every 2 seconds, and hand each viewer on this network a new snapshot."""
    seen = scenes.changed_at(PAGE)
    saved = time.monotonic()
    while True:
        try:
            watch.judge()
            changed = scenes.changed_at(PAGE) != seen
            seen = scenes.changed_at(PAGE)
            if watch.local_clients:
                text = json.dumps({"type": "reload"} if changed else watch.status(), default=str)
                for ws in list(watch.local_clients):
                    try:
                        await asyncio.wait_for(ws.send_str(text), 5)
                    except Exception:
                        watch.local_clients.discard(ws)
            if time.monotonic() - saved > 300:
                saved = time.monotonic()
                watch.save_history()
        except Exception as e:
            log.warning("update failed: %r", e)
        await scenes.pause(2)


async def publish_remote(watch: Watch) -> None:
    """Every 5 seconds while someone has the remote page open, otherwise every 30."""
    remote, failures = watch.remote, 0
    while True:
        try:
            if watch.devices:
                await remote.push(watch.status())
            if failures:
                log.info("remote page: uploading again")
            failures = 0
        except Exception as e:
            failures += 1
            if failures in (1, 5) or failures % 200 == 0:
                log.warning("remote page: %s", e)
        busy = time.time() - remote.read_at < 60
        await scenes.pause(min(120, 10 * failures) if failures else float(watch.net.get("watched_seconds", 5) if busy
                                                                          else watch.net.get("idle_seconds", 30)))


async def run(cfg: dict) -> None:
    import aiohttp
    from aiohttp import web

    net = cfg.get("netwatch") or {}
    token = os.environ.get("HUD_TOKEN", "")
    host, port = net.get("bind", "0.0.0.0"), int(net.get("port", 8792))
    if not token and host not in ("127.0.0.1", "localhost"):
        log.warning("HUD_TOKEN is not set: serving the display on this Mac only")
        host = "127.0.0.1"
    timeout = aiohttp.ClientTimeout(total=45, connect=10)
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=timeout) as session:
        watch = Watch(cfg, session)
        rcfg, key = net.get("remote") or {}, os.environ.get("HUD_REMOTE_KEY", "")
        if rcfg.get("enabled") and key:
            watch.remote = Remote(rcfg, key)
        elif rcfg.get("enabled"):
            log.warning("remote page is off: HUD_REMOTE_KEY is not in .env")
        await watch.services.start()
        runner = web.AppRunner(make_app(watch, token), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        log.info("network display at http://<this-mac>:%d/%s", port, "?token=…" if token else "")
        jobs = watch.polls()
        watch.book.retire([j[0] for j in jobs] + ["uplinks", "contact"])
        tasks = [asyncio.ensure_future(watch.keep(*j)) for j in jobs]
        tasks += [asyncio.ensure_future(watch.keep_stream()), asyncio.ensure_future(publish_local(watch))]
        if watch.remote:
            tasks.append(asyncio.ensure_future(publish_remote(watch)))
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            watch.save_history()
            watch.book.save()
            await watch.services.stop()
            await runner.cleanup()


async def once(cfg: dict) -> dict:
    """One round of every poll, for `python -m netwatch --once`."""
    import aiohttp

    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=aiohttp.ClientTimeout(total=45)) as session:
        watch = Watch(cfg, session)
        await watch.services.start()
        await asyncio.sleep(6)                  # time for the broker and the network announcements
        for name, every, poll in watch.polls():
            s = watch.sources[name] = {"every": every, "ok_at": 0.0, "fails": 0, "error": ""}
            try:
                await poll()
                s["ok_at"] = time.time()
            except Exception as e:
                s.update(fails=3, error=str(e) or type(e).__name__)
                log.warning("%s: %s", name, s["error"])
        watch.sample()
        watch.book.path = None                  # a trial run leaves the saved alerts alone
        watch.judge()
        out = watch.status()
        await watch.services.stop()
        return out
