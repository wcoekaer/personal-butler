"""UniFi gateway: a read-only client, and the parsing that turns its answers into the display's model.

The client signs in with a local UniFi account (UNIFI_HOST, UNIFI_USERNAME, UNIFI_PASSWORD in
.env, or netwatch.login_file: a JSON file with host, username and password). It can only read:
GET anywhere, and POST to the few search endpoints in SEARCHES, which take a time range and
return records. Anything else raises before a request is made.

Device MAC addresses, keys and passwords in the gateway's answers never reach the model:
devices are identified by a short hash.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import socket
import time
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("netwatch")

NET = "/proxy/network/api/s/default/"
NET2 = "/proxy/network/v2/api/site/default/"
SEARCHES = (NET2 + "system-log/all", NET2 + "traffic-flows")
STREAM = "/proxy/network/wss/s/default/events"


class GatewayError(Exception):
    pass


def login_from(cfg: dict) -> Dict[str, str]:
    """host, username, password from .env, else from netwatch.login_file."""
    out = {"host": os.environ.get("UNIFI_HOST", ""), "username": os.environ.get("UNIFI_USERNAME", ""),
           "password": os.environ.get("UNIFI_PASSWORD", "")}
    if not all(out.values()) and cfg.get("login_file"):
        with open(os.path.expanduser(cfg["login_file"])) as f:
            saved = json.load(f)
        out = {k: str(saved.get(k) or "") for k in out}
    if not all(out.values()):
        raise GatewayError("no UniFi login: set UNIFI_HOST, UNIFI_USERNAME and UNIFI_PASSWORD in .env, "
                           "or netwatch.login_file")
    return out


class Gateway:
    """One signed-in session, renewed when it expires (never more than once a minute,
    and ever more slowly while the login is refused)."""

    def __init__(self, session, cfg: dict):
        self.session, self.cfg = session, cfg
        self.headers: Dict[str, str] = {}
        self.signed_in = False
        self.next_login, self.login_wait = 0.0, 60.0
        self.lock: Optional[asyncio.Lock] = None
        self.base, self.user, self.local_ip = "", "", ""

    async def login(self) -> None:
        self.lock = self.lock or asyncio.Lock()         # made here: Python 3.9 ties it to the running loop
        async with self.lock:
            if self.signed_in:
                return
            if time.monotonic() < self.next_login:
                raise GatewayError("waiting to sign in again")
            self.next_login = time.monotonic() + self.login_wait
            who = login_from(self.cfg)
            self.base, self.user = "https://" + who["host"], who["username"]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:     # sends nothing: asks which address we use
                probe.connect((who["host"].split(":")[0], 443))
                self.local_ip = probe.getsockname()[0]
            body = {"username": who["username"], "password": who["password"]}
            async with self.session.post(self.base + "/api/auth/login", json=body, ssl=False) as r:
                if r.status != 200:
                    self.login_wait = min(900.0, self.login_wait * 2)
                    raise GatewayError("UniFi sign-in refused (HTTP %d)" % r.status)
                token = r.headers.get("X-CSRF-Token")
                self.headers = {"Accept": "application/json"}
                if token:
                    self.headers["X-CSRF-Token"] = token
            self.signed_in, self.login_wait = True, 60.0
            self.next_login = time.monotonic() + 60.0

    async def _ask(self, method: str, path: str, body: Optional[dict] = None) -> Any:
        if method == "POST" and path not in SEARCHES:
            raise GatewayError("refused: %s is not a read" % path)
        if not self.signed_in:
            await self.login()
        for attempt in (1, 2):
            async with self.session.request(method, self.base + path, json=body, headers=self.headers, ssl=False) as r:
                if r.status == 401 and attempt == 1:
                    self.signed_in = False
                elif r.status != 200:
                    raise GatewayError("%s HTTP %d" % (path.split("?")[0].rsplit("/", 1)[-1], r.status))
                else:
                    return json.loads(await r.text())
            await self.login()
        raise GatewayError("not signed in")

    async def get(self, path: str) -> Any:
        return await self._ask("GET", path)

    async def search(self, path: str, body: dict) -> Any:
        return await self._ask("POST", path, body)

    async def rows(self, path: str, body: dict, most: int = 20) -> List[dict]:
        """Every page of a search, up to `most` pages."""
        out: List[dict] = []
        for page in range(most):
            r = await self.search(path, dict(body, pageNumber=page))
            data = r.get("data") or []
            out += data
            if not data or not (r.get("has_next") or page + 1 < int(r.get("total_page_count") or 0)):
                break
        return out

    async def stream(self, on_device: Callable[[dict], None], wanted: Callable[[], bool]) -> None:
        """The gateway's own event stream: every device about once a second. It is large (it also
        makes all devices report faster), so the service opens it only while someone is watching."""
        if not self.signed_in:
            await self.login()
        async with self.session.ws_connect("wss://" + self.base[8:] + STREAM, ssl=False, compress=15,
                                           max_msg_size=0, heartbeat=20) as ws:
            async for m in ws:
                if not wanted():
                    return
                data = m.data if isinstance(m.data, str) else ""
                if '"device:sync"' not in data[:200] and '"device:sync"' not in data[-200:]:
                    continue                              # client lists and the like: not worth parsing
                msg = json.loads(data)
                if (msg.get("meta") or {}).get("message") == "device:sync":
                    for d in msg.get("data") or []:
                        on_device(d)


# ---------------------------------------------------------------------------- small helpers

def num(v: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def short_id(mac: Any) -> str:
    return hashlib.sha1(str(mac).lower().encode()).hexdigest()[:8]


def tidy(name: Any) -> str:
    return " ".join(str(name or "").split())


def version(text: Any) -> str:
    """'v1.5.22.0' -> '1.5.22', 'v6.1.11+271b1ce' -> '6.1.11'"""
    parts = str(text or "").lstrip("vV").split("+")[0].split(".")
    return ".".join(parts[:3])


def newer(candidate: Any, current: Any) -> bool:
    def key(t):
        return [int("".join(c for c in p if c.isdigit()) or 0) for p in version(t).split(".")]
    return bool(candidate) and bool(current) and key(candidate) > key(current)


# ---------------------------------------------------------------------------- devices

STATES = {0: "offline", 1: "online", 2: "pending", 4: "updating", 5: "provisioning", 6: "missed",
          7: "adopting", 9: "error", 10: "error", 11: "isolated"}
KINDS = {"udm": "gateway", "ugw": "gateway", "uxg": "gateway", "ucg": "gateway", "uap": "ap", "usw": "switch",
         "ubb": "bridge", "udb": "bridge", "uacc": "bridge", "umbb": "cell", "usp": "power", "uas": "power"}


def kind_of(d: dict) -> str:
    kind = KINDS.get(str(d.get("type")), "switch")
    if kind == "switch" and (d.get("outlet_table") or str(d.get("model", "")).startswith("USPRPS")):
        return "power"      # PDU, UPS and redundant power supply report as switches
    return kind


def radios(d: dict) -> List[List[int]]:
    """[[band, airtime %, clients], ...] for bands 2, 5 and 6"""
    out = []
    for r in d.get("radio_table_stats") or []:
        band = {"ng": 2, "na": 5, "6e": 6}.get(str(r.get("radio")))
        if band and r.get("state", "RUN") == "RUN" and r.get("cu_total") is not None:
            out.append([band, int(r["cu_total"]), int(r.get("num_sta") or 0)])
    return sorted(out)


def nodes(devices: List[dict]) -> List[dict]:
    """The network as a tree: one compact entry per device, `up` naming the device it hangs from."""
    alias = {}                                  # a building bridge's far end belongs to the bridge itself
    for d in devices:
        peer = (d.get("peer_ubb") or {}).get("mac")
        if peer:
            alias[str(peer).lower()] = str(d["mac"]).lower()
    known = {str(d["mac"]).lower() for d in devices}
    out = []
    for d in devices:
        up = d.get("uplink") or {}
        parent = str(up.get("uplink_mac") or (d.get("last_uplink") or {}).get("uplink_mac") or "").lower()
        parent = alias.get(parent, parent)
        kind = kind_of(d)
        sys_stats = d.get("system-stats") or {}
        n = {"id": short_id(d["mac"]), "name": tidy(d.get("name") or d.get("model")), "kind": kind,
             "model": d.get("model") or "", "state": STATES.get(d.get("state"), "offline"),
             "up": short_id(parent) if parent in known and parent != str(d["mac"]).lower() and kind != "gateway" else None,
             "air": up.get("type") == "wireless", "link": int(num(up.get("speed"), 0) or 0),
             "clients": int(d.get("num_sta") or 0), "uptime": int(num(d.get("uptime"), 0) or 0),
             # for the device: "down" is what it receives from its uplink
             "down": round((num(up.get("rx_bytes-r"), 0) or 0) * 8), "upl": round((num(up.get("tx_bytes-r"), 0) or 0) * 8),
             "cpu": round(num(sys_stats.get("cpu"), 0) or 0), "mem": round(num(sys_stats.get("mem"), 0) or 0),
             "version": version(d.get("displayable_version") or d.get("version"))}
        temp = num(d.get("general_temperature"))
        if temp is not None and temp > 0:
            n["temp"] = round(temp)
        if d.get("overheating"):
            n["hot"] = True
        if num(d.get("total_max_power")):
            n["poe"] = [round(num(d.get("total_used_power"), 0) or 0), round(num(d["total_max_power"]) or 0)]
        if kind == "power" and num(d.get("outlet_ac_power_budget")):
            n["load"] = [round(num(d.get("outlet_ac_power_consumption"), 0) or 0), round(num(d["outlet_ac_power_budget"]) or 0)]
        if kind in ("ap", "bridge"):
            r = radios(d)
            if r:
                n["radios"] = r
        if d.get("upgradable"):
            n["update"] = version(d.get("upgrade_to_firmware")) or "available"
        if n["state"] != "online":
            n["since"] = int(max(num(d.get("disconnected_at"), 0) or 0, num(d.get("last_seen"), 0) or 0))      # the first can be an older outage
        out.append(n)
    return out


def behind(tree: List[dict], root: str) -> List[dict]:
    """Every device that reaches the gateway through `root`."""
    kids: Dict[str, List[dict]] = {}
    for n in tree:
        if n["up"]:
            kids.setdefault(n["up"], []).append(n)
    out, todo, seen = [], [root], {root}
    while todo:
        for k in kids.get(todo.pop(), []):
            if k["id"] not in seen:
                seen.add(k["id"])
                out.append(k)
                todo.append(k["id"])
    return out


# ---------------------------------------------------------------------------- uplinks

def wan_attr(group: str) -> str:
    return "wan" + (group[3:] or "1")


def wans(gw: dict, networks: List[dict], balance: dict, speedtests: List[dict]) -> List[dict]:
    """One entry per internet connection, in failover order."""
    roles = {w.get("wan_networkgroup"): w.get("state") for w in (balance or {}).get("wan_interfaces") or []}
    status, stats, geo = gw.get("last_wan_status") or {}, gw.get("uptime_stats") or {}, gw.get("geo_info") or {}
    out = []
    for n in networks:
        group = n.get("wan_networkgroup")
        if n.get("purpose") != "wan" or not n.get("enabled", True) or not group:
            continue
        port, up = gw.get(wan_attr(group)) or {}, stats.get(group) or {}
        tests = up.get("alerting_monitors") or []
        cap = n.get("wan_provider_capabilities") or {}
        w = {"id": group, "name": tidy(n.get("name")), "order": n.get("wan_failover_priority") or 9,
             "state": status.get(group) or ("online" if port.get("up") else "offline"),
             "role": "backup" if roles.get(group) == "BACKUP" or n.get("wan_load_balance_type") == "failover-only" else "active",
             "share": n.get("wan_load_balance_weight"),
             "down": round((num(port.get("rx_bytes-r"), 0) or 0) * 8), "up": round((num(port.get("tx_bytes-r"), 0) or 0) * 8),
             "ms": num(port.get("latency"), num(up.get("latency_average"))),
             "avail": num(up.get("availability"), num(port.get("availability"))),
             "checks": [1 if t.get("health") == "good" else 0 for t in tests],
             "cap": [round((cap.get("download_kilobits_per_second") or 0) / 1000), round((cap.get("upload_kilobits_per_second") or 0) / 1000)],
             "isp": (geo.get(group) or {}).get("isp_name"),
             "ip": (geo.get(group) or {}).get("address") or port.get("ip")}
        if port.get("mbb"):
            m = port["mbb"]
            w["cell"] = {"rat": m.get("rat"), "signal": m.get("signal_pct"), "sinr": m.get("nr_sinr")}
        mine = [s for s in speedtests if s.get("wan_networkgroup") == group and s.get("download_mbps")]
        if mine:
            s = max(mine, key=lambda x: x.get("time") or 0)
            w["test"] = [round(s["download_mbps"]), round(s.get("upload_mbps") or 0), int(s["time"] / 1000)]
        out.append(w)
    return sorted(out, key=lambda w: w["order"])


def tunnels(networks: List[dict], connections: List[dict], mesh: List[dict]) -> List[dict]:
    """Site-to-site tunnels. `state` is None when the gateway gives no status for one."""
    live = {c.get("network_id"): c for c in connections}
    mesh_up: Dict[str, bool] = {}
    for m in mesh or []:
        names = {d.get("deviceId"): d.get("deviceName") for d in m.get("devices") or []}
        ends = {c.get("connectionId"): [names.get(s.get("deviceId")) for s in c.get("sites") or []] for c in m.get("connections") or []}
        for st in m.get("status") or []:
            for c in st.get("connections") or []:
                state = c.get("connected", c.get("status"))
                ok = state if isinstance(state, bool) else str(state).upper() in ("CONNECTED", "UP", "ONLINE", "OK")
                for name in ends.get(c.get("connectionId")) or []:
                    if name:
                        mesh_up[tidy(name)] = ok
    out = []
    for n in networks:
        if n.get("purpose") != "site-vpn" or not n.get("enabled", True):
            continue
        name = tidy(n.get("name"))
        if n.get("vpn_type") == "sdwan-mesh-tunnel":
            state = mesh_up.get(name)
            out.append({"name": name, "kind": "mesh", "state": None if state is None else ("up" if state else "down")})
        else:
            c = live.get(n.get("_id"))
            out.append({"name": name, "kind": "ipsec", "state": "up" if c and c.get("status") == "CONNECTED" else "down",
                        "since": (c or {}).get("assoc_time")})
    return out


# ---------------------------------------------------------------------------- applications

def protect_summary(b: dict) -> dict:
    """The gateway's Protect. Cameras adopted by another console are listed too; they are not ours."""
    devices = []
    for kind in ("cameras", "lights", "sensors", "chimes", "viewers", "bridges", "doorlocks", "speakers", "sirens"):
        for c in b.get(kind) or []:
            if not isinstance(c, dict) or c.get("isAdoptedByOther") or not c.get("isAdopted", True):
                continue
            devices.append({"name": tidy(c.get("name") or c.get("marketName") or kind[:-1]), "kind": kind[:-1],
                            "ok": c.get("state") == "CONNECTED", "since": int((c.get("lastSeen") or 0) / 1000),
                            "update": version(c.get("latestFirmwareVersion"))
                            if newer(c.get("latestFirmwareVersion"), c.get("firmwareVersion")) else None,
                            "version": version(c.get("firmwareVersion"))})
    nvr = b.get("nvr") or {}
    disks = (((nvr.get("systemInfo") or {}).get("ustorage") or {}).get("disks")) or []
    return {"version": version(nvr.get("version")), "devices": devices,
            "disks": [{"slot": d.get("slot"), "ok": d.get("healthy") in ("good", None)} for d in disks if d.get("state") != "nodisk"]}


def access_summary(data: List[dict]) -> List[dict]:
    out = []

    def walk(place: dict) -> None:
        for group in place.get("device_groups") or []:
            for d in group if isinstance(group, list) else [group]:
                out.append({"name": tidy(d.get("alias") or d.get("name")), "kind": "reader", "ok": bool(d.get("is_online")),
                            "where": tidy(place.get("name")), "version": version(d.get("firmware"))})
        for child in (place.get("floors") or []) + (place.get("doors") or []):
            walk(child)
    for place in data or []:
        walk(place)
    return out


def talk_summary(data: List[dict]) -> List[dict]:
    return [{"name": tidy(d.get("display_name") or d.get("user") or "Phone"), "kind": "phone",
             "ok": d.get("status") == "online" and d.get("sip_reg") is not False,
             "update": "available" if d.get("update_available") else None, "version": version(d.get("version"))}
            for d in data or [] if d.get("adopted", True)]


def connect_summary(data: List[dict]) -> List[dict]:
    return [{"name": tidy(d.get("name")), "kind": ((d.get("type") or {}).get("abbreviation") or "device"),
             "ok": bool(d.get("online")), "version": version(d.get("firmwareVersion"))} for d in data or []]


def nvr_summary(nvr: dict, info: dict, devices: Dict[str, List[dict]]) -> dict:
    """A separate Protect NVR, from its Integration API."""
    out = []
    for kind, items in devices.items():
        for d in items:
            battery = d.get("batteryStatus") or {}
            out.append({"name": tidy(d.get("name") or kind[:-1]), "kind": kind[:-1], "ok": d.get("state") == "CONNECTED",
                        "battery_low": bool(battery.get("isLow"))})
    return {"name": tidy(nvr.get("name") or "NVR"), "version": version(info.get("applicationVersion")), "devices": out}


def system_summary(s: dict) -> dict:
    """UniFi OS itself: versions, waiting updates, disks."""
    hw = s.get("hardware") or {}
    now, latest = version(hw.get("firmwareVersion")), version((s.get("latestUpdate") or {}).get("version"))
    apps = [a for a in (s.get("apps") or {}).get("controllers") or [] if a.get("isInstalled", True)]
    updates = []
    if newer(latest, now):
        updates.append({"name": "UniFi OS", "from": now, "to": latest})
    for a in apps:
        to = a.get("updateAvailable")
        if to:
            updates.append({"name": "UniFi " + str(a.get("name")).capitalize(), "from": version(a.get("version")),
                            "to": version(to) if isinstance(to, str) else "available"})
    us = s.get("ustorage") or {}
    return {"name": tidy(s.get("name")), "os": now, "model": hw.get("name"), "updates": updates,
            "apps": [{"name": str(a.get("name")), "version": version(a.get("version")), "running": bool(a.get("isRunning"))}
                     for a in apps],
            "disks": [{"slot": d.get("slot"), "ok": d.get("healthy") == "good", "temp": d.get("temperature"),
                       "life": d.get("life_span"), "bad": d.get("bad_sector") or 0}
                      for d in us.get("disks") or [] if d.get("state") != "nodisk"],
            "raid": [str(x.get("health")) for x in us.get("space") or [] if x.get("health")]}
