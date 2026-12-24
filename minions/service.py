"""The minions display's service: asks every machine what its agents are doing, puts it together, serves and publishes the page.

Runs as its own process (python -m minions). Each machine runs probe.py, on this Mac as a local process and
elsewhere over one SSH connection that stays open. Nothing is installed on a machine and nothing is written there.
The history comes from the transcripts, so after a restart it is read again. One small file is kept on this Mac: the last
known limits of each subscription, because the tools forget them when you switch to another account.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import shlex
import sys
import time
from collections import Counter, deque
from pathlib import Path
from typing import Any, Dict, List, Optional

import scenes
from netwatch.service import Remote, make_app

log = logging.getLogger("minions")
HERE = Path(__file__).resolve().parent
LIMITS = Path(os.path.expanduser("~/Library/Caches/jarvis/minions-limits.json"))
PAGE, PROBE = HERE / "page.html", HERE / "probe.py"
HOUR, DAY, SLOT = 3600, 86400, 600
PARKED = 12 * HOUR          # an open session nobody has touched for this long is parked
QUIET = 20 * 60             # a session at work that has written nothing for this long gets a remark
START = 'import sys;exec(compile(sys.stdin.buffer.read(%d),"probe","exec"),{"__name__":"__main__"})'


class Machine:
    """One computer with agents on it. Keeps the probe running there and remembers what it said last."""

    def __init__(self, spec: dict):
        self.name, self.ssh = str(spec["name"]), spec.get("ssh")
        self.identity = spec.get("identity")
        self.report: dict = {}
        self.tokens: Dict[tuple, list] = {}         # (10-minute slot, tool, model, project, account) -> [new input, cached, output, answers]
        self.at, self.error, self.fails, self.took = 0.0, "", 0, 0.0

    def command(self, size: int) -> List[str]:
        if not self.ssh:
            return [sys.executable, "-u", "-c", START % size]
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
        if self.identity:
            cmd += ["-i", os.path.expanduser(self.identity)]
        return cmd + [self.ssh, "exec python3 -u -c " + shlex.quote(START % size)]

    def take(self, report: dict, now: float) -> None:
        for row in report.pop("tokens", []):
            self.tokens[tuple(row[:5])] = row[5:]
        oldest = int(now // SLOT) - 7 * DAY // SLOT
        if any(k[0] < oldest for k in self.tokens):
            self.tokens = {k: v for k, v in self.tokens.items() if k[0] >= oldest}
        self.report, self.at, self.error, self.fails = report, now, "", 0

    async def session(self, pause, heard) -> None:
        """One run of the probe: ask, listen, wait, again."""
        source = PROBE.read_bytes()
        p = await asyncio.create_subprocess_exec(*self.command(len(source)), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.PIPE, limit=64 << 20)
        self.tokens = {}                            # a new probe reads everything again
        try:
            p.stdin.write(source)
            while True:
                t = time.monotonic()
                p.stdin.write(b"\n")
                await p.stdin.drain()
                line = await asyncio.wait_for(p.stdout.readline(), 90)
                if not line:
                    err = (await p.stderr.read()).decode(errors="replace").strip().splitlines()
                    raise RuntimeError(err[-1][:160] if err else "the connection closed")
                report = json.loads(line)
                if "error" in report:
                    log.warning("%s: %s", self.name, report.get("trace") or report["error"])
                    raise RuntimeError(report["error"][:160])
                self.took = time.monotonic() - t
                if self.fails:
                    log.info("%s: answering again", self.name)
                self.take(report, time.time())
                heard(self)
                await pause(0.2 if report.get("history", 1) < 1 else None)
        finally:
            if p.returncode is None:
                p.stdin.close()
                try:
                    await asyncio.wait_for(p.wait(), 3)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    p.kill()

    async def run(self, pause, heard) -> None:
        while True:
            try:
                await self.session(pause, heard)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.fails += 1
                self.error = (str(e) or type(e).__name__)[:160]
                if self.fails in (1, 3) or self.fails % 50 == 0:
                    log.warning("%s: %s (failure %d)", self.name, self.error, self.fails)
            await asyncio.sleep(min(60, 5 * max(1, self.fails)))


def weight(row: list) -> float:
    """What an answer weighs against a limit, roughly: output costs more than input, and what comes from the cache hardly anything."""
    return row[0] * 1.25 + row[1] * 0.1 + row[2] * 5


class Board:
    def __init__(self, cfg: dict):
        self.cfg, self.own = cfg, cfg.get("minions") or {}
        self.machines = [Machine(m) for m in self.own.get("machines") or [{"name": "This computer"}]]
        self.local_clients: set = set()
        self.remote: Optional[Remote] = None
        self.states: Dict[str, str] = {}
        self.events: deque = deque(maxlen=30)
        self.alias: Dict[str, str] = {}
        self.limits_file: Optional[Path] = LIMITS
        try:
            self.limits: Dict[str, dict] = json.loads(LIMITS.read_text())
        except (OSError, ValueError):
            self.limits = {}

    def watched(self) -> bool:
        return bool(self.local_clients) or bool(self.remote and time.time() - self.remote.read_at < 60)

    async def pause(self, seconds: Optional[float] = None) -> None:
        """Between two questions: short while someone looks at the page."""
        end = time.monotonic() + (seconds if seconds is not None else float(self.own.get("idle_seconds", 30)))
        while time.monotonic() < end:
            await asyncio.sleep(min(1.0, max(0.05, end - time.monotonic())))
            if seconds is None and self.watched():
                await asyncio.sleep(max(0, float(self.own.get("watched_seconds", 4)) - 1))
                return

    # ------------------------------------------------------------------ what changed
    def heard(self, machine: Machine) -> None:
        """Compare with the report before: that a session finished, asks something, started or closed is news."""
        before, now = self.states, {}
        for s in machine.report.get("sessions") or []:
            key = machine.name + s["id"]
            now[key] = s["state"]
            was = before.get(key)
            what = None
            if machine.name in before:              # the first report is how things are, not news
                if was is None and s["state"] != "closed":
                    what = "started"
                elif was in ("working", "command") and s["state"] in ("turn", "asks"):
                    what = "asks you something" if s["state"] == "asks" else "is done"
                elif was in ("turn", "asks") and s["state"] == "working":
                    what = "is back at work"
                elif was and was != "closed" and s["state"] == "closed":
                    what = "was closed"
            if what:
                self.events.append({"at": round(machine.at), "id": s["id"], "machine": machine.name, "title": s["title"] or s["project"], "what": what})
        for k in [k for k in self.states if k.startswith(machine.name)]:
            del self.states[k]
        self.states.update(now)
        self.states[machine.name] = "seen"
        self.remember()

    # ------------------------------------------------------------------ the snapshot
    def sessions(self, now: float) -> List[dict]:
        out = []
        for m in self.machines:
            for s in m.report.get("sessions") or []:
                x = {k: v for k, v in s.items() if k not in ("folder", "slots", "memory", "processes") and v not in ("", None, [])}
                for k in ("since", "started", "last"):
                    if x.get(k):
                        x[k] = round(x[k])
                x["machine"], x["account"] = m.name, self.owner(m, s.get("account") or "")[:8]
                x["title"] = x.get("title") or "Untitled session in %s" % (x.get("project") or "a folder")
                first = int(now // SLOT) - DAY // SLOT + 1
                x["lane"] = [[k - first, v] for k, v in s.get("slots") or [] if k >= first]
                x["today"] = sum(v for k, v in s.get("slots") or [] if k * SLOT >= midnight(now))
                x["open"] = self.how_to_open(m, s)
                last = max([s.get("last") or 0] + [h.get("at") or 0 for h in s.get("helpers") or []])
                if s["state"] in ("turn", "asks") and now - (s.get("since") or now) > PARKED:
                    x["parked"] = True
                if s["state"] == "working" and last and now - last > QUIET:
                    x["quiet"] = round(last)
                if not self.answering(m, now):
                    x["stale"] = True
                out.append(x)
        return out

    @staticmethod
    def how_to_open(m: Machine, s: dict) -> str:
        """The command that brings a session back in a terminal on this computer."""
        cmd = ("claude --resume " if s["tool"] == "claude" else "codex resume ") + shlex.quote(s["id"])
        if s.get("folder"):
            cmd = "cd %s && %s" % (shlex.quote(s["folder"]), cmd)
        return "ssh -t %s %s" % (m.ssh, shlex.quote(cmd)) if m.ssh else cmd

    def answering(self, m: Machine, now: float) -> bool:
        return bool(m.at) and now - m.at < 3 * float(self.own.get("idle_seconds", 30)) + 30

    def remember(self) -> None:
        """Keep the newest figures of every subscription, also of those no machine is signed in to now."""
        changed = False
        for m in self.machines:
            for p in m.report.get("plans") or []:
                if p["account"].startswith("plan:"):        # a machine that cannot name the account; another one may know those limits
                    same = next((x for x in self.limits.values() if x["tool"] == p["tool"] and x["plan"] == p["plan"] and not x["account"].startswith("plan:")
                                 and x["windows"] and p["windows"] and abs(x["windows"][-1][2] - p["windows"][-1][2]) < HOUR), None)
                    if same:
                        self.alias[p["account"]] = same["account"]
                p["account"] = self.alias.get(p["account"], p["account"])
                key = "/".join((p["tool"], p["account"], p.get("limit") or ""))
                old = self.limits.get(key) or {"at": -1}
                if p["at"] > old["at"] or p["email"] and not old.get("email"):
                    keep = p if p["at"] >= old["at"] else dict(old, email=p["email"])
                    self.limits[key] = {k: keep.get(k) or old.get(k) or keep.get(k) for k in ("tool", "account", "limit", "email", "plan", "at", "windows", "resets")}
                    changed = True
        if changed and self.limits_file:
            try:
                self.limits_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.limits_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.limits))
                tmp.replace(self.limits_file)
            except OSError as e:
                log.warning("limits not saved: %s", e)

    def plans(self, now: float) -> List[dict]:
        """One entry per subscription: how much is used, how fast, and where it is in use."""
        spent: Counter = Counter()
        for m in self.machines:
            for (slot, tool, _, _, account), row in m.tokens.items():
                spent[tool, self.owner(m, account)] += row[0] + row[2]
        out = []
        for p in self.limits.values():
            here = [m.name for m in self.machines for q in m.report.get("plans") or []
                    if q["current"] and (q["tool"], q["account"], q.get("limit") or "") == (p["tool"], p["account"], p.get("limit") or "")]
            if not here and not spent[p["tool"], p["account"]] and not p["windows"]:
                continue                            # an account from long ago
            out.append({"tool": p["tool"], "account": p["account"][:8], "plan": p["plan"], "limit": p.get("limit") or "", "name": self.account_name(p), "machines": here,
                        "at": round(p["at"]), "spent": spent[p["tool"], p["account"]], "windows": [self.window(p, w, now) for w in p["windows"] if w[0] is not None and w[2]],
                        "resets": [r for r in p["resets"] or [] if r[2] > now]})
        return sorted(out, key=lambda p: (not p["machines"], p["tool"], -p["spent"]))

    def owner(self, m: Machine, account: str) -> str:
        account = (m.report.get("accounts") or {}).get(account, account)
        return self.alias.get(account, account)

    def account_name(self, p: dict) -> str:
        """Your own name for an account (minions.accounts), else its e-mail address, else its plan."""
        for key, name in (self.own.get("accounts") or {}).items():
            if str(key).lower() == (p.get("email") or "").lower() or len(str(key)) >= 6 and p["account"].startswith(str(key)):
                return str(name)
        return p.get("email") or p.get("plan") or ""

    def window(self, plan: dict, w: list, now: float) -> dict:
        used, length, resets = float(w[0]), w[1], w[2]
        rows = [(slot * SLOT + SLOT / 2, row) for m in self.machines for (slot, tool, _, _, account), row in m.tokens.items()
                if tool == plan["tool"] and self.owner(m, account) == plan["account"]]
        ready = all(m.report.get("history") == 1 for m in self.machines)
        if resets <= now:                           # over since the figure was read
            fresh = ready and not any(at > resets for at, _ in rows)
            return {"used": 0 if fresh else None, "length": length, "resets": None, "was_reset": resets, "untouched": fresh}
        start, about = resets - length, False
        if plan["tool"] == "claude" and now - plan["at"] > 600 and used > 0 and ready:
            # Claude Code reads its limits when a session starts. Until the next one, the tokens since then say how far they have moved.
            before = sum(weight(row) for at, row in rows if start <= at <= plan["at"])
            after = sum(weight(row) for at, row in rows if at > plan["at"])
            if before and after:
                used, about = min(100.0, used * (before + after) / before), True
        out = {"used": round(used, 1), "about": about, "length": length, "resets": resets, "gone": round((now - start) / length, 3)}
        if now - start > max(HOUR, 0.04 * length) and used > 0:
            end = start + (now - start) * 100 / used
            out.update({"runs_out": round(end)} if end < resets else {"pace": round(used * length / (now - start))})
        return out

    def tokens(self, now: float) -> dict:
        """New tokens: what was written and what was read for the first time. What comes from the cache is counted apart: it would drown the rest."""
        today, slot = midnight(now), int(now // SLOT)
        first = slot - DAY // SLOT + 1
        trace = [[0, 0] for _ in range(DAY // SLOT)]
        days: Dict[str, list] = {}
        for i in range(6, -1, -1):
            days[str(dt.date.fromtimestamp(now) - dt.timedelta(days=i))] = [0, 0]
        by = {"project": Counter(), "model": Counter(), "machine": Counter(), "tool": Counter()}
        total = Counter()
        for m in self.machines:
            for (k, tool, model, project, _), row in m.tokens.items():
                new, side = row[0] + row[2], 1 if tool == "codex" else 0
                if k >= first and k <= slot:
                    trace[k - first][side] += new
                day = str(dt.date.fromtimestamp(k * SLOT))
                if day in days:
                    days[day][side] += new
                if k * SLOT >= today:
                    total.update(new=new, cached=row[1], out=row[2], answers=row[3])
                    by["project"][project] += new
                    by["model"][model] += new
                    by["machine"][m.name] += new
                    by["tool"][tool] += new
        minutes = SLOT / 60 + (now % SLOT) / 60
        return {"today": total["new"], "cached": total["cached"], "written": total["out"], "answers": total["answers"],
                "rate": round((sum(trace[-1]) + sum(trace[-2])) / minutes), "trace": trace, "first": first * SLOT,
                "days": [[d] + v for d, v in days.items()], **{k: v.most_common(6) for k, v in by.items()}}

    def notes(self, machines: List[dict], plans: List[dict], now: float) -> List[dict]:
        """What deserves a remark about the machines and the subscriptions, the worst first."""
        out = []

        def note(level: str, text: str, where: str = "") -> None:
            out.append({"level": level, "text": text, "machine": where})
        for m in machines:
            if m["ok"] is False:
                note("crit", "%s does not answer: %s" % (m["name"], m["error"] or "no report"), m["name"])
                continue
            for path, used, size in m.get("disks") or []:
                share = used / size
                if share >= 0.9:
                    note("crit" if share >= 0.97 else "warn", "%s: disk %s is %d%% full, %s left" % (m["name"], path, share * 100, gigabytes(size - used)), m["name"])
            if m.get("load") and m["load"][1] > 1.5 * m["cores"]:
                note("warn", "%s is overloaded: %.0f programs want its %d cores" % (m["name"], m["load"][1], m["cores"]), m["name"])
            if m.get("leftovers"):
                n = len(m["leftovers"])
                note("info", "%s: %s left running by closed sessions, the oldest for %d days" % (
                    m["name"], "1 program" if n == 1 else "%d programs" % n, m["leftovers"][0]["age"] // DAY), m["name"])
        for p in plans:
            for w in p["windows"]:
                name = "%s, %s" % (p["tool"].capitalize(), p["name"])
                if (w["used"] or 0) >= 80:
                    note("crit" if w["used"] >= 95 else "warn", "%s: %d%% of the limit is used" % (name, w["used"]))
            for label, left, ends in p["resets"]:
                if ends - now < 3 * DAY:
                    note("info", "%s, %s: a limit reset is waiting, use it before %s" % (p["tool"].capitalize(), p["name"], clock(ends)))
        order = {"crit": 0, "warn": 1, "info": 2}
        return sorted(out, key=lambda x: order[x["level"]])

    def status(self, now: Optional[float] = None) -> dict:
        now = now or time.time()
        machines = []
        for m in self.machines:
            r = m.report
            x = {k: r.get(k) for k in ("cores", "load", "memory", "disks", "booted", "agent_cores", "agent_memory", "terminals", "apps", "history", "os")}
            x["leftovers"] = [{k: v for k, v in p.items() if k in ("name", "pid", "age", "cores")} for p in r.get("leftovers") or []]
            x.update(name=m.name, ok=self.answering(m, now) if m.at or m.fails >= 2 else None, error=m.error, at=round(m.at), away=bool(m.ssh))
            machines.append(x)
        plans, sessions = self.plans(now), self.sessions(now)
        busy = Counter(i for s in sessions for i, v in s["lane"] if v)
        peak = max(busy.items(), key=lambda kv: (kv[1], kv[0])) if busy else None
        tokens = self.tokens(now)
        return {"v": 1, "assistant": self.cfg.get("assistant_name", "Hearth"), "generated_at": round(now, 1), "live_link": self.watched(), "machines": machines,
                "sessions": sessions, "plans": plans, "tokens": tokens, "peak": [peak[1], tokens["first"] + peak[0] * SLOT] if peak else None,
                "notes": self.notes(machines, plans, now), "events": list(self.events)[::-1], "links": self.links(),
                "scene": scenes.current(self.cfg, (self.own.get("remote") or {}).get("path"), now=now)}

    def links(self) -> List[dict]:
        """The other displays: folders beside ours on the same web host, and their ports on this computer."""
        ours, out = self.own.get("remote") or {}, []
        up = lambda r: (r.get("host"), os.path.dirname(str(r.get("path")).rstrip("/")))
        for key, name in (("hud", "House"), ("netwatch", "Network")):
            c = self.cfg.get(key) or {}
            theirs = c.get("remote") or {}
            if c.get("enabled"):
                out.append({"name": name, "port": int(c.get("port", 8790 if key == "hud" else 8792)),
                            "path": "../%s/" % os.path.basename(str(theirs["path"]).rstrip("/")) if theirs.get("enabled") and up(theirs) == up(ours) else None})
        return out


def midnight(now: float) -> float:
    return dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def clock(at: float) -> str:
    t = dt.datetime.fromtimestamp(at)
    return t.strftime("%A ") + t.strftime("%I:%M %p").lstrip("0")


def gigabytes(n: float) -> str:
    g = n / (1 << 30)
    return "%.1f GB" % g if g < 10 else "%d GB" % g


async def publish_local(board: Board) -> None:
    """Hand each viewer on this network a new snapshot every 2 seconds, and a new page when the file changes."""
    seen = scenes.changed_at(PAGE)
    while True:
        try:
            changed, seen = scenes.changed_at(PAGE) != seen, scenes.changed_at(PAGE)
            if board.local_clients:
                text = json.dumps({"type": "reload"} if changed else board.status(), default=str)
                for ws in list(board.local_clients):
                    try:
                        await asyncio.wait_for(ws.send_str(text), 5)
                    except Exception:
                        board.local_clients.discard(ws)
        except Exception as e:
            log.warning("update failed: %r", e)
        await scenes.pause(2)


async def publish_remote(board: Board) -> None:
    """Every 4 seconds while someone has the remote page open, otherwise every 30."""
    remote, failures = board.remote, 0
    while True:
        try:
            if any(m.at for m in board.machines):
                await remote.push(board.status())
            if failures:
                log.info("remote page: uploading again")
            failures = 0
        except Exception as e:
            failures += 1
            if failures in (1, 5) or failures % 200 == 0:
                log.warning("remote page: %s", e)
        busy = time.time() - remote.read_at < 60
        await scenes.pause(min(120, 10 * failures) if failures else float(board.own.get("watched_seconds", 4) if busy else board.own.get("idle_seconds", 30)))


async def run(cfg: dict) -> None:
    from aiohttp import web

    own, token = cfg.get("minions") or {}, os.environ.get("HUD_TOKEN", "")
    host, port = own.get("bind", "0.0.0.0"), int(own.get("port", 8794))
    if not token and host not in ("127.0.0.1", "localhost"):
        log.warning("HUD_TOKEN is not set: serving the display on this computer only")
        host = "127.0.0.1"
    board = Board(cfg)
    rcfg, key = own.get("remote") or {}, os.environ.get("HUD_REMOTE_KEY", "")
    if rcfg.get("enabled") and key:
        board.remote = Remote(rcfg, key, PAGE, "minions")
    elif rcfg.get("enabled"):
        log.warning("remote page is off: HUD_REMOTE_KEY is not in .env")
    runner = web.AppRunner(make_app(board, token, PAGE), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log.info("minions display at http://<this-computer>:%d/%s, %d machines", port, "?token=…" if token else "", len(board.machines))
    tasks = [asyncio.ensure_future(m.run(board.pause, board.heard)) for m in board.machines] + [asyncio.ensure_future(publish_local(board))]
    if board.remote:
        tasks.append(asyncio.ensure_future(publish_remote(board)))
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runner.cleanup()


async def once(cfg: dict) -> dict:
    """Every machine once, with its whole history, for `python -m minions --once`."""
    board = Board(cfg)
    board.limits_file = None                        # a trial run leaves the saved limits alone

    async def ask(m: Machine) -> None:
        done = asyncio.Event()

        def heard(x: Machine) -> None:
            if x.report.get("history", 1) >= 1:
                done.set()

        async def pause(seconds: Optional[float] = None) -> None:
            await asyncio.sleep(0.1 if not done.is_set() else 3600)
        task = asyncio.ensure_future(m.session(pause, heard))
        waiting = asyncio.ensure_future(done.wait())
        await asyncio.wait([task, waiting], timeout=180, return_when=asyncio.FIRST_COMPLETED)
        if task.done() and task.exception():
            m.fails, m.error = 3, str(task.exception())
        waiting.cancel()
        task.cancel()
        await asyncio.gather(task, waiting, return_exceptions=True)
    await asyncio.gather(*(ask(m) for m in board.machines))
    board.remember()
    return board.status()
