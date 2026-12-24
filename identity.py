"""Identity guard: is somebody pretending to be you?

For the domains in `feeds.identity.domains` Jarvis watches what somebody who wanted to pose as you, or to take over
your mail or your sites, would have to change or make:

  certificates   every certificate issued for the domain (public logs, through Cert Spotter): one from an issuer you
                 never used, or for a name that never existed, is announced
  DNS            name servers, mail servers, SPF, DMARC and CAA records, and where your hosts point (over HTTPS, so that
                 this network cannot hide a change); a change counts when it is still there at the next look
  registration   registrar, transfer lock and expiry date (RDAP)
  lookalikes     names that are one slip away from yours (examp1e.org): a newly registered one is announced
  breaches       optional: your email addresses at Have I Been Pwned. Needs HIBP_API_KEY in .env and
                 `breaches: {emails: [...]}`; each address is sent to that service

The first look only learns what is normal. The names of your domains go to these public services, nothing else does.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import logging
import os
import re
import time
from typing import Dict, List, Optional
from urllib.parse import quote

import feeds

log = logging.getLogger("jarvis.identity")

CERTIFICATES = "https://api.certspotter.com/v1/issuances"
RDAP = "https://rdap.org/domain/"
RESOLVER = "https://dns.google/resolve"
HIBP = "https://haveibeenpwned.com/api/v3/breachedaccount/"
DAY = 86400
TLDS = ("com", "net", "org", "io", "co", "app", "dev", "cloud", "ai", "info", "us")
TWINS = {"o": ("0",), "0": ("o",), "l": ("1", "i"), "i": ("1", "l"), "1": ("l",), "m": ("rn", "nn"), "w": ("vv",), "e": ("3",), "s": ("5",), "a": ("4",),
         "g": ("q",), "n": ("m",), "u": ("v",), "v": ("u",)}


def lookalikes(domain: str) -> List[str]:
    """Names one slip away: a letter left out, doubled, swapped, a twin, or another ending."""
    label, _, tld = domain.lower().partition(".")
    out = {label + "." + t for t in TLDS}
    for i, c in enumerate(label):
        out.add(label[:i] + label[i + 1:] + "." + tld)
        out.add(label[:i] + c + label[i:] + "." + tld)
        if i:
            out.add(label[:i - 1] + c + label[i - 1] + label[i + 1:] + "." + tld)
        for twin in TWINS.get(c, ()):
            out.add(label[:i] + twin + label[i + 1:] + "." + tld)
    good = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?\.")
    return sorted(d for d in out if d != domain.lower() and good.match(d) and len(d.partition(".")[0]) > 2)


def network(address: str) -> str:
    """The neighborhood of an address: sites behind a big provider move around inside it."""
    try:
        ip = ipaddress.ip_address(address)
        return str(ipaddress.ip_network("%s/%d" % (ip, 16 if ip.version == 4 else 32), strict=False))
    except ValueError:
        return address.lower().rstrip(".")


def issuer_name(cert: dict) -> str:
    issuer = cert.get("issuer") or {}
    return str(issuer.get("friendly_name") or issuer.get("name") or "an unnamed issuer")[:60]


class IdentityGuard(feeds.Feed):
    name = "identity"
    opt_in = True

    def __init__(self, cfg: dict, home):
        super().__init__(cfg, home)
        self.interval = float(cfg.get("poll_seconds", 3600))
        self.domains = {}
        for d in cfg.get("domains") or []:
            d = d if isinstance(d, dict) else {"name": d}
            self.domains[str(d["name"]).lower().strip(".")] = [str(h).lower().strip(".") for h in d.get("hosts") or []]
        self.expiry_days = sorted((int(n) for n in cfg.get("expiry_days") or (30, 7)), reverse=True)
        self.emails = [str(e).strip() for e in (cfg.get("breaches") or {}).get("emails") or []]
        self.clock = time.time

    # --- helpers ------------------------------------------------------------------------------------------
    def tell(self, kind: str, domain: str, detail: str, known: bool) -> None:
        """`known`: this domain was looked at before; the first look only learns."""
        if not known:
            return
        self.state["news"] = [n for n in self.state.get("news") or [] if self.clock() - n["at"] < 7 * DAY][-40:] + [
            {"at": self.clock(), "kind": kind, "domain": domain, "detail": detail}]
        self.emit({"kind": kind, "domain": domain, "detail": detail, "device": domain + " " + detail[:60]})

    def due(self, own: dict, what: str, every: float) -> bool:
        return self.clock() - float((own.get("at") or {}).get(what, 0)) >= every - 60

    def done(self, own: dict, what: str) -> bool:
        """Remember this look. Returns whether there was one before."""
        before = what in own.setdefault("at", {})
        own["at"][what] = self.clock()
        return before

    async def resolve(self, session, name: str, kind: str) -> Optional[List[str]]:
        """The records, [] when there are none, None when it is not known."""
        d = await self.get_json(session, self.cfg.get("resolver", RESOLVER), params={"name": name, "type": kind})
        if d.get("Status") not in (0, 3):
            return None
        number = {"A": 1, "NS": 2, "CNAME": 5, "MX": 15, "TXT": 16, "AAAA": 28, "CAA": 257}[kind]
        return sorted(str(a["data"]).strip().rstrip(".") for a in d.get("Answer") or [] if a.get("type") == number)

    # --- the looks ------------------------------------------------------------------------------------------
    async def certificates(self, session, domain: str, own: dict) -> None:
        seen, after, fresh = own.get("certificates") or {"last": "", "issuers": [], "names": []}, None, []
        after = seen["last"]
        for _ in range(12):
            params = {"domain": domain, "include_subdomains": "true", "expand": ["dns_names", "issuer"]}
            if after:
                params["after"] = after
            rows = await self.get_json(session, CERTIFICATES, params=[(k, x) for k, v in params.items() for x in (v if isinstance(v, list) else [v])])
            if not rows:
                break
            fresh += rows
            after = str(rows[-1]["id"])
        known = self.done(own, "certificates")
        issuers, names = set(seen["issuers"]), set(seen["names"])
        for cert in fresh:
            issuer = issuer_name(cert)
            mine = {str(n).lower() for n in cert.get("dns_names") or [] if str(n).lower() == domain or str(n).lower().endswith("." + domain)}
            new = sorted(mine - names)
            if issuer not in issuers:
                self.tell("identity_certificate", domain, "%s issued a certificate for %s. You never had one from them." % (issuer, ", ".join(sorted(mine)[:3]) or domain), known)
            elif new:
                self.tell("identity_certificate", domain, "There is a certificate for %s, a name I haven't seen before." % ", ".join(new[:3]), known)
            issuers.add(issuer)
            names |= mine
        own["certificates"] = {"last": after or "", "issuers": sorted(issuers), "names": sorted(names)[:2000]}

    async def records(self, session, domain: str, own: dict) -> None:
        looks = [("name servers", domain, "NS"), ("mail servers", domain, "MX"), ("CAA record", domain, "CAA"), ("SPF record", domain, "TXT"),
                 ("DMARC record", "_dmarc." + domain, "TXT")]
        before, waiting, now = own.get("records") or {}, own.get("waiting") or {}, {}
        for label, name, kind in looks:
            values = await self.resolve(session, name, kind)
            if values is None:
                continue
            if kind == "TXT":
                values = [v for v in values if v.strip('"').lower().startswith("v=spf1" if name == domain else "v=dmarc1")]
            now[label] = [v.lower() for v in values]
        for label, values in now.items():
            if label not in before:
                before[label] = values
            elif values == before[label]:
                waiting.pop(label, None)
            elif waiting.get(label) == values:                    # still so at the second look
                waiting.pop(label)
                before[label] = values
                self.tell("identity_dns", domain, "The %s of %s changed%s." % (label, domain, " to %s" % ", ".join(values[:3]) if values and kind_short(label) else " and %s now" % ("is missing" if not values else "different")), True)
            else:
                waiting[label] = values
        places = own.get("places") or {}
        for host in [domain] + ["%s.%s" % (h, domain) if not h.endswith(domain) else h for h in self.domains[domain]]:
            found, told = set(), False
            for kind in ("A", "AAAA"):
                values = await self.resolve(session, host, kind)
                told = told or values is not None
                found |= {network(v) for v in values or []}
            if not told:
                continue
            key, old = "host " + host, set(places.get(host) or [])
            strange = sorted(found - old)
            if host not in places:
                places[host] = sorted(found)
            elif not strange:
                waiting.pop(key, None)
            elif waiting.get(key) == strange:
                waiting.pop(key)
                places[host] = sorted(old | found)[-60:]
                self.tell("identity_dns", domain, "%s points to a network it never pointed to before." % host, True)
            else:
                waiting[key] = strange
        own.update(records=before, waiting=waiting, places=places)

    async def registration(self, session, domain: str, own: dict) -> None:
        d = await self.get_json(session, RDAP + quote(domain))
        known, old = self.done(own, "registration"), own.get("registration") or {}
        expires = next((e.get("eventDate") for e in d.get("events") or [] if e.get("eventAction") == "expiration"), None)
        registrar = ""
        for e in d.get("entities") or []:
            if "registrar" in (e.get("roles") or []):
                registrar = next((str(v[3]) for v in (e.get("vcardArray") or [None, []])[1] if v and v[0] == "fn"), "") or str(e.get("handle") or "")
        locked = any("transfer prohibited" in str(s).lower() for s in d.get("status") or [])
        if known and registrar and old.get("registrar") and registrar != old["registrar"]:
            self.tell("identity_registration", domain, "%s moved from %s to %s." % (domain, old["registrar"], registrar), True)
        if known and old.get("locked") and not locked:
            self.tell("identity_registration", domain, "The transfer lock of %s is gone, so it could be moved away from you." % domain, True)
        warned = old.get("warned") if old.get("expires") == expires else None
        if expires:
            left = (dt.datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp() - self.clock()) / DAY
            step = next((n for n in sorted(self.expiry_days) if left <= n), None)
            if step is not None and (warned is None or step < warned):
                warned = step                                      # also at the first look: this one can't wait
                self.tell("identity_registration", domain, "The registration of %s runs out in %d days." % (domain, max(0, round(left))), True)
        own["registration"] = {"registrar": registrar or old.get("registrar", ""), "locked": locked, "expires": expires, "warned": warned}

    async def twins(self, session, domain: str, own: dict) -> None:
        found, unknown, gate = {}, 0, asyncio.Semaphore(5)

        async def one(name):
            nonlocal unknown
            async with gate:
                try:
                    servers = await self.resolve(session, name, "NS")
                except Exception:
                    servers = None
            if servers is None:
                unknown += 1
            elif servers:
                found[name] = servers[0]
        names = [n for n in lookalikes(domain) if n not in self.domains]
        await asyncio.gather(*(one(n) for n in names))
        if unknown > len(names) / 2:
            raise RuntimeError("the resolver did not answer")
        known, old = self.done(own, "twins"), own.get("twins") or {}
        for name in sorted(set(found) - set(old)):
            mail = await self.resolve(session, name, "MX")
            self.tell("identity_lookalike", domain, "Somebody registered %s, which looks like your %s%s." % (name, domain, " and can receive mail" if mail else ""), known)
        own["twins"] = dict(old, **{n: old.get(n) or self.clock() for n in found})

    async def breaches(self, session) -> None:
        key = os.environ.get("HIBP_API_KEY")
        if not (self.emails and key) or not self.due(self.state, "breaches", 2 * DAY):
            return
        known, old = "breaches" in (self.state.get("at") or {}), self.state.get("breaches") or {}
        for i, email in enumerate(self.emails):
            if i:
                await asyncio.sleep(7)                             # the smallest plan allows ten a minute
            async with session.get(HIBP + quote(email), params={"truncateResponse": "false"},
                                   headers={"hibp-api-key": key, "User-Agent": "personal-butler"}) as r:
                if r.status not in (200, 404):
                    raise RuntimeError("breach check HTTP %s" % r.status)
                rows = await r.json(content_type=None) if r.status == 200 else []
            tag = "address %d" % (i + 1)                           # the state file and the log need no addresses
            fresh = [b for b in rows if b.get("Name") not in (old.get(tag) or [])]
            for b in fresh[:3]:
                self.tell("identity_breach", tag, "Your %s was in the data breach of %s%s." % (
                    "email address" if len(self.emails) == 1 else "email address number %d" % (i + 1), b.get("Title") or b.get("Name"),
                    ", with a password. Change it there, and wherever you used the same one" if "Passwords" in (b.get("DataClasses") or []) else ""), known)
            old[tag] = [b.get("Name") for b in rows]
        self.state["breaches"] = old
        self.done(self.state, "breaches")

    # --- feed ---------------------------------------------------------------------------------------------------
    async def poll(self, session) -> None:
        looks = [("certificates", self.certificates, 6 * 3600), ("records", self.records, 0), ("registration", self.registration, DAY), ("twins", self.twins, DAY)]
        tried, failed = 0, []
        self.primed = True                                         # each look learns by itself what is normal
        for domain in self.domains:
            own = self.state.setdefault("domains", {}).setdefault(domain, {})
            for name, look, every in looks:
                if every and not self.due(own, name, every):
                    continue
                tried += 1
                try:
                    await look(session, domain, own)
                except Exception as e:
                    failed.append(name)
                    log.warning("%s look failed: %s", name, str(e)[:100] or type(e).__name__)
        await self.breaches(session)
        if tried and len(failed) == tried:
            raise RuntimeError("no look worked")

    def lines(self, now: dt.datetime) -> List[str]:
        return ["Identity: " + n["detail"] for n in self.state.get("news") or [] if now.timestamp() - n["at"] < DAY]


def kind_short(label: str) -> bool:
    return label in ("name servers", "mail servers")


feeds.FEEDS["identity"] = IdentityGuard
