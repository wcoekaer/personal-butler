"""Connection attempts from the internet that the gateway stopped, and what its intrusion
detection reported.

What the gateway records decides what can be shown: attempts stopped by a rule that logs (country
blocking, for one) and intrusion detections. Attempts dropped by the default "block everything
inbound" rule are not recorded unless logging is turned on for it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List, Optional

DAY = 86400.0
SERVICES = {21: "FTP", 22: "SSH", 23: "Telnet", 25: "Mail", 53: "DNS", 80: "Web", 110: "Mail", 111: "RPC", 123: "Time",
            135: "Windows RPC", 137: "Windows names", 139: "Windows sharing", 143: "Mail", 161: "SNMP", 389: "LDAP",
            443: "Web", 445: "Windows sharing", 465: "Mail", 500: "VPN", 502: "Modbus", 515: "Printer", 554: "Camera video",
            587: "Mail", 623: "Server management", 993: "Mail", 995: "Mail", 1080: "Proxy", 1194: "VPN", 1433: "SQL Server",
            1521: "Oracle DB", 1701: "VPN", 1723: "VPN", 1883: "MQTT", 1900: "UPnP", 2222: "SSH", 2323: "Telnet", 2375: "Docker",
            2376: "Docker", 3128: "Proxy", 3306: "MySQL", 3389: "Remote Desktop", 4433: "VPN portal", 4443: "VPN portal",
            4500: "VPN", 5000: "Web", 5060: "Phone (SIP)", 5061: "Phone (SIP)", 5432: "PostgreSQL", 5555: "Android debug",
            5900: "Remote screen (VNC)", 5901: "Remote screen (VNC)", 5985: "Windows remote", 6379: "Redis", 6443: "Kubernetes",
            7547: "Router management", 8000: "Web", 8006: "Proxmox", 8080: "Web", 8081: "Web", 8088: "Web", 8089: "Web",
            8123: "Home Assistant", 8291: "MikroTik", 8443: "Web", 8728: "MikroTik", 8883: "MQTT", 8888: "Web",
            9000: "Web", 9200: "Elasticsearch", 10443: "VPN portal", 11211: "Memcached", 27017: "MongoDB",
            37777: "Camera recorder", 51820: "VPN"}


def aimed_at(protocol: str, port: Optional[int]) -> str:
    if protocol == "ICMP":
        return "Ping"
    return SERVICES.get(port or 0, "Other ports")


class Attempts:
    """The last 7 days of stopped inbound attempts, by record id (records arrive more than once)."""

    def __init__(self, days: float = 7.0):
        self.days = days
        self.rows: Dict[str, tuple] = {}        # id -> (time, ip, country, what, port, wan, count)
        self.latest = 0.0

    def add(self, records: List[dict]) -> None:
        for r in records:
            src, dst = r.get("source") or {}, r.get("destination") or {}
            if not r.get("id") or not r.get("time") or r.get("direction", "incoming") != "incoming":
                continue
            at = float(r["time"]) / 1000.0
            self.rows[r["id"]] = (at, src.get("ip") or "", src.get("region") or "", aimed_at(str(r.get("protocol")), dst.get("port")),
                                  dst.get("port"), (r.get("in") or {}).get("network_name") or "", max(1, int(r.get("count") or 1)))
            self.latest = max(self.latest, at)

    def forget(self, now: float) -> None:
        cutoff = now - self.days * DAY
        for k in [k for k, v in self.rows.items() if v[0] < cutoff]:
            del self.rows[k]

    def normal_hour(self, now: float) -> float:
        """The median hour of the last week (hours without any attempt count as 0)."""
        hours = Counter()
        for v in self.rows.values():
            h = int((now - v[0]) // 3600)
            if h >= 1:
                hours[h] += v[6]
        if not hours:
            return 0.0
        span = min(int(self.days * 24), max(hours))
        counts = sorted(hours.get(h, 0) for h in range(1, span + 1))
        return float(counts[len(counts) // 2])

    def summary(self, now: float) -> dict:
        rows = list(self.rows.values())
        day = [v for v in rows if now - v[0] < DAY]
        hourly = [0] * 24                         # oldest first; the last bar is the past 60 minutes
        for v in day:
            hourly[23 - min(23, int((now - v[0]) // 3600))] += v[6]
        total = lambda xs: sum(v[6] for v in xs)
        countries, aims, wans = Counter(), Counter(), Counter()
        by_ip: Dict[str, list] = defaultdict(list)
        for v in day:
            countries[v[2]] += v[6]
            aims[v[3]] += v[6]
            wans[v[5]] += v[6]
            by_ip[v[1]].append(v)
        days_seen: Dict[str, set] = defaultdict(set)
        for v in rows:
            days_seen[v[1]].add(int((now - v[0]) // DAY))
        top = sorted(by_ip.items(), key=lambda kv: -total(kv[1]))[:5]
        scanners = sum(1 for vs in by_ip.values() if len({v[4] for v in vs if v[4]}) >= 5)
        return {"hour": hourly[23], "day": total(day), "week": total(rows), "sources": len(by_ip),
                "normal": round(self.normal_hour(now)), "hourly": hourly, "scanners": scanners,
                "countries": countries.most_common(8), "aims": aims.most_common(6), "wans": wans.most_common(4),
                "top": [{"ip": ip, "cc": vs[0][2], "n": total(vs), "ports": len({v[4] for v in vs if v[4]}),
                         "days": len(days_seen[ip])} for ip, vs in top],
                "recent": [[round(v[0]), v[2], v[3]] for v in sorted(rows, key=lambda v: -v[0])[:60] if now - v[0] < 3600]}


DISCOVERY = (5353, 1900)        # mDNS and SSDP


def inside(records: List[dict]) -> dict:
    """Home devices whose traffic to the gateway its own rules refused.

    The gateway asks "who is here?" every minute, and a rule that keeps a network away from the
    gateway then refuses the answers. Those, and ICMP, are counted apart as chatter: they say
    nothing about a device, and one display can send a thousand a day."""
    who, chatter = Counter(), 0
    for r in records:
        s, n = r.get("source") or {}, max(1, int(r.get("count") or 1))
        if r.get("protocol") == "ICMP" or s.get("port") in DISCOVERY:
            chatter += n
        else:
            who[" ".join(str(s.get("client_name") or s.get("device_name") or s.get("ip") or "?").split())] += n
    return {"n": sum(who.values()), "chatter": chatter, "top": [[k, n] for k, n in who.most_common(3)]}
