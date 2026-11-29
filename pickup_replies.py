"""Short-lived consent links for one proposed pickup, separate from household phone access."""

import hashlib
import math
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

from aiohttp import web


def origin(cfg):
    value = cfg.get("pickup_reply_origin") or ""
    page = urlsplit(value)
    if value and (
        page.scheme != "https"
        or not page.hostname
        or page.username
        or page.password
        or page.path not in ("", "/")
        or page.query
        or page.fragment
    ):
        raise ValueError("pickup_reply_origin must be a browser-reachable HTTPS origin")
    return value.rstrip("/")


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS pickup_proposals(
            phone TEXT, visit TEXT, revision INTEGER, digest TEXT UNIQUE, expires REAL,
            replied REAL, PRIMARY KEY(phone,visit));
        CREATE TRIGGER IF NOT EXISTS pickup_revoke AFTER DELETE ON phones BEGIN
            DELETE FROM pickup_proposals WHERE phone=old.id;
        END;
    """)


def token_digest(key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", key):
        raise ValueError("Invalid pickup link")
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def manage(store, phone, data, address, now):
    if not address:
        raise web.HTTPServiceUnavailable(reason="Recipient links are not configured")
    if not isinstance(data, dict) or not isinstance(data.get("visit"), str):
        raise ValueError("A visit UUID is required")
    visit = str(UUID(data["visit"]))
    rev, action = data["revision"], data["action"]
    if type(rev) is not int or not 1 <= rev <= 2**31:
        raise ValueError("Invalid pickup revision")
    with store.lock, store.db:
        db = store.db
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM pickup_proposals WHERE phone=? AND visit=?", (phone, visit)
        ).fetchone()
        if action == "offer":
            key = data["key"]
            digest = token_digest(key)
            until = data["until"]
            if type(until) not in (float, int) or not math.isfinite(until) or until > now + 7260:
                raise ValueError("Invalid private link expiry")
            if until <= now:
                return {"status": "expired"}
            other = db.execute(
                "SELECT phone,visit FROM pickup_proposals WHERE digest=?", (digest,)
            ).fetchone()
            if other and (other["phone"], other["visit"]) != (phone, visit):
                raise web.HTTPConflict(reason="Use a new pickup proposal")

            if row and (row["revision"] > rev or (row["revision"] == rev and row["digest"] != digest)):
                raise web.HTTPConflict(reason="This pickup proposal was replaced")
            if not row or row["revision"] < rev:
                db.execute(
                    """INSERT INTO pickup_proposals VALUES(?,?,?,?,?,NULL)
                    ON CONFLICT(phone,visit) DO UPDATE SET revision=excluded.revision,
                    digest=excluded.digest,expires=excluded.expires,replied=NULL""",
                    (phone, visit, rev, digest, min(until, now + 7200)),
                )
                row = db.execute(
                    "SELECT * FROM pickup_proposals WHERE phone=? AND visit=?", (phone, visit)
                ).fetchone()
        elif action == "withdraw":
            db.execute(
                """INSERT INTO pickup_proposals VALUES(?,?,?,NULL,?,NULL)
                ON CONFLICT(phone,visit) DO UPDATE SET revision=excluded.revision,digest=NULL,
                expires=excluded.expires,replied=NULL WHERE pickup_proposals.revision<=excluded.revision""",
                (phone, visit, rev, now),
            )
            return {"status": "withdrawn"}
        elif action != "status":
            raise ValueError("Unknown pickup action")
        if not row or row["revision"] != rev:
            return {"status": "unavailable"}
        if row["replied"] is not None:
            return {"status": "confirmed", "at": row["replied"]}
        if row["expires"] <= now:
            return {"status": "expired"}
        reply = {"status": "waiting", "expires": row["expires"]}
        if action == "offer":
            reply["url"] = address + "/pickup/#" + key
        return reply


PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/pickup/reply.css"><title>Confirm a pickup · Jarvis</title><main><div class="brand">JARVIS</div><h1>Confirm a pickup</h1>
<p>Read the proposed meeting point in the message that included this link. Check for a newer proposal before replying.</p>
<button id="agree" disabled>I agree to that pickup point</button><p id="receipt" role="status"></p></main>
<script src="/pickup/reply.js"></script></html>"""

STYLES = """html{color-scheme:dark;background:#08131d;color:#edf6f8;font:1rem/1.55 system-ui,sans-serif}
body{margin:0;padding:clamp(1rem,6vw,5rem)}main{max-width:32rem;margin:5vh auto;padding:clamp(1.5rem,5vw,3rem);
background:#101f2b;border:1px solid #355064;border-radius:1.25rem}.brand{color:#62e6cf;font-weight:750;letter-spacing:.15em}
h1{font-size:clamp(2rem,6vw,3rem);line-height:1.12}p{color:#c7d6de}button{margin-top:1rem;min-height:3rem;
font:600 1rem system-ui;padding:.75rem 1.25rem;border:0;border-radius:.65rem;color:#031a14;background:#67e7ca}
button:disabled{opacity:.55}button:focus-visible{outline:3px solid white;outline-offset:3px}#receipt{font-weight:650}"""


SCRIPT = """const button = document.getElementById("agree");
const receipt = document.getElementById("receipt");
let activeKey;
let generation = 0;
function readLink() {
  generation += 1;
  activeKey = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
  button.disabled = !/^[a-fA-F0-9]{64}$/.test(activeKey);
  receipt.textContent = button.disabled ? "Open the private link in the pickup message." : "";
}
addEventListener("hashchange", readLink);
readLink();
button.onclick = async () => {
  const current = generation;
  button.disabled = true;
  try {
    const r = await fetch("/pickup/reply", {method:"POST", headers:{Authorization:"Bearer " + activeKey}});
    if (current !== generation) return;
    if (r.ok) receipt.textContent = "Your agreement was recorded. The sender can see it when Jarvis reconnects.";
    else if (r.status === 410) receipt.textContent = "This link is no longer active. Contact the sender for the current plan.";
    else throw Error();
  } catch {
    if (current !== generation) return;
    receipt.textContent = "No confirmation received. You can retry or contact the sender.";
    button.disabled = false;
  }
};"""


def routes(service, address):
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    }

    async def page(request):
        if not address:
            raise web.HTTPNotFound()
        body, kind = {
            "/pickup/": (PAGE, "text/html"),
            "/pickup/reply.js": (SCRIPT, "application/javascript"),
            "/pickup/reply.css": (STYLES, "text/css"),
        }[request.path]
        return web.Response(text=body, content_type=kind, headers=headers)

    async def reply(request):
        if not address:
            raise web.HTTPNotFound()
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise web.HTTPUnauthorized()
        try:
            key = token_digest(auth[7:])
        except ValueError:
            raise web.HTTPUnauthorized() from None
        now = time.time()
        with service.store.lock, service.store.db:
            done = service.store.db.execute(
                """UPDATE pickup_proposals SET replied=COALESCE(replied,?)
                WHERE digest=? AND expires>?""",
                (now, key, now),
            ).rowcount
        return web.Response(status=204 if done else 410, headers=headers)

    async def owner(request):
        return web.json_response(
            manage(service.store, request["phone"], await request.json(), address, time.time())
        )

    return [
        web.get("/pickup/", page),
        web.get("/pickup/reply.js", page),
        web.get("/pickup/reply.css", page),
        web.post("/pickup/reply", reply),
        web.post("/v1/pickup", owner),
    ]
