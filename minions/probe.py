"""Looks at the coding agents on one machine: Claude Code, Codex, and the Claude and ChatGPT desktop apps.

The service runs this file on every machine, over SSH or as a local process: the source arrives on
standard input, so nothing is installed or written there. Afterwards each line on standard input asks
for a report, and the answer is one line of JSON. It ends when its input closes.

It only reads: the session files both tools keep under ~/.claude and ~/.codex, and the process list.
Standard library only, Python 3.9 or newer.
"""

import glob
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time

DAY = 86400
KEEP = 7 * DAY          # token history
RECENT = 2 * DAY        # closed sessions stay on the list this long
SLOT = 600              # token history is kept per 10 minutes
TAIL = 1500000          # bytes read at once from the end of a transcript, to know what a session is doing
BUDGET = 1.5            # seconds per report for reading history
HOME = os.path.expanduser("~")

SECRETS = [(re.compile(r"(?i)\b([\w-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|authorization))(\"?\s*[=:]\s*)(?:bearer\s+|basic\s+)?[^\s,;}]+"), r"\1\2…"),
           (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), r"\1 …"),
           (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://…@"),
           (re.compile(r"\b(?:sk|pk|ghp|gho|ghs|github_pat|xox[abps]|glpat|AKIA|AIza)[\w-]{10,}"), "…"),
           (re.compile(r"\beyJ[\w-]{10,}\.[\w.-]+"), "…"),
           (re.compile(r"\b[A-Za-z0-9+/_]{40,}={0,2}(?![\w/.])"), "…")]
MARKUP = re.compile(r"<(system-reminder|command-[\w-]+|local-command-[\w-]+|task-notification)>.*?(?:</\1>|$)", re.S)


def clean(text, most, command=False):
    """One line of plain text, short, and without anything that looks like a password or a key."""
    text = MARKUP.sub(" ", str(text or "")[:20000])
    for pattern, instead in SECRETS:
        text = pattern.sub(instead, text)
    if not command:
        text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)        # links: the words only
        text = re.sub(r"^\s*\|.*$", " ", text, flags=re.M)           # tables say nothing in one line
        text = re.sub(r"::[\w-]+\{[^}]*\}", " ", text)              # notes for the ChatGPT app
        text = re.sub(r"[*`]+", "", re.sub(r"^\s*(?:[-•]|#+)\s+", "", text, flags=re.M))
    text = " ".join(text.split())
    return text if len(text) <= most else text[:most - 1].rsplit(" ", 1)[0].rstrip(",.;: ") + "…"


def asks(text):
    """Does an agent's last message end in a question?"""
    lines = [x for x in str(text or "").strip().splitlines() if x.strip()]
    return bool(lines) and lines[-1].rstrip(" *_`)\"'").endswith("?")


def stamp(text):
    """Seconds from '2026-01-31T12:00:00.123Z'; 0 when it is something else."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", str(text or ""))
    if not m:
        return 0
    import calendar
    return calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0))


PROJECTS = {}


def project(cwd):
    """The repository a folder belongs to: '~/git/shop/web' is 'shop'. A worktree counts for its repository."""
    cwd = str(cwd or "").rstrip("/")
    if cwd in PROJECTS:
        return PROJECTS[cwd]
    name = os.path.basename(cwd) or cwd
    if re.search(r"/Documents/Codex(/|$)", cwd):
        name = "ChatGPT tasks"
    elif cwd == HOME:
        name = "Home folder"
    elif not re.match(re.escape(HOME) + r"/(Documents|Desktop|Downloads|Library)(/|$)", cwd):    # macOS asks before a program may look there
        at = cwd
        while len(at) > 1 and at != HOME:
            git = os.path.join(at, ".git")
            if os.path.isdir(git):
                name = os.path.basename(at)
                break
            if os.path.isfile(git):
                try:
                    with open(git) as f:
                        m = re.search(r"gitdir:\s*(.+?)/\.git/", f.read())
                    name = os.path.basename(m.group(1)) if m else os.path.basename(at)
                except OSError:
                    pass
                break
            at = os.path.dirname(at)
    PROJECTS[cwd] = name
    return name


# ---------------------------------------------------------------------- tokens

class Ledger:
    """Tokens per 10 minutes, tool, model, project and account. A report carries only the rows that changed."""

    def __init__(self):
        self.rows, self.changed, self.seen = {}, set(), {}

    def add(self, at, tool, model, where, account, ident, fresh, cached, out):
        """Counts one answer of a model; the same answer seen again (a copied transcript, one record per block) adds only what is new.
        Returns the new tokens, without what came from the cache."""
        was = self.seen.get(ident, (0, 0, 0))
        now = (max(was[0], fresh), max(was[1], cached), max(was[2], out))
        if now == was:
            return 0
        self.seen[ident] = now
        key = (int(at // SLOT), tool, model, where, account)
        row = self.rows.setdefault(key, [0, 0, 0, 0])
        for i in range(3):
            row[i] += now[i] - was[i]
        row[3] += 0 if was != (0, 0, 0) else 1
        self.changed.add(key)
        return now[0] - was[0] + now[2] - was[2]

    def take(self):
        out = [list(k) + self.rows[k] for k in self.changed if k in self.rows]
        self.changed = set()
        return out

    def forget(self, now):
        old = int((now - KEEP) // SLOT)
        for k in [k for k in self.rows if k[0] < old]:
            del self.rows[k]


# ---------------------------------------------------------------------- transcripts

def tool_text(name, given):
    """What a tool call is, in words."""
    given = given if isinstance(given, dict) else {}
    path = os.path.basename(str(given.get("file_path") or given.get("notebook_path") or given.get("path") or ""))
    if name == "Bash":
        return given.get("description") or "Running " + str(given.get("command") or "a command")
    if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit"):
        return {"Read": "Reading ", "Write": "Writing "}.get(name, "Editing ") + (path or "a file")
    if name in ("Grep", "Glob"):
        return "Searching for " + str(given.get("pattern") or "files")
    if name in ("Agent", "Task"):
        return "Helper: " + str(given.get("description") or "working")
    if name == "WebSearch":
        return "Searching the web: " + str(given.get("query") or "")
    if name == "WebFetch":
        return "Reading " + str(given.get("url") or "a web page")
    if name in ("AskUserQuestion", "ExitPlanMode"):
        return "Waiting for your answer"
    if name == "Skill":
        return "Using the skill " + str(given.get("skill") or "")
    if name.startswith("mcp__"):
        parts = name.split("__")
        return "Using %s: %s" % (parts[1].replace("_", " "), parts[-1].replace("_", " "))
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).capitalize()


def codex_text(name, given):
    """The same for Codex, whose calls are short programs around a few functions."""
    given = str(given or "")
    if name.startswith("request_user_input"):
        return "Waiting for your answer"
    m = re.search(r"\bcmd\"?\s*:\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`)", given)
    if m:
        return "Running " + re.sub(r"\\n", " ", m.group(1)[1:-1]).replace('\\"', '"')
    for word, text in (("apply_patch", "Editing files"), ("write_stdin", "Waiting for a command to finish"), ("spawn_agent", "Starting a helper"),
                       ("send_message", "Talking to a helper"), ("web", "Searching the web"), ("view_image", "Looking at a picture")):
        if word in given or word in name:
            return text
    return {"wait": "Waiting for a command to finish", "js": "Working in a browser", "exec": "Running a script"}.get(name, name.replace("_", " ").capitalize())


class Transcript:
    """One session file. `follow` reads what is new; `history` reads the older part in pieces, for the tokens only."""

    tool = ""

    def __init__(self, path, ledger, session, helper=False):
        self.path, self.ledger, self.session, self.helper = path, ledger, session, helper
        self.size, self.mtime = 0, 0.0
        self.pos = None                 # where following goes on
        self.old = 0                    # how far the history has been read
        self.old_end = 0
        self.title = self.prompt = self.say = self.model = self.effort = self.cwd = self.branch = self.kind = self.about = ""
        self.said = ""                  # the end of the last message, to see whether it is a question
        self.account = ""               # the subscription it runs on; that can change during a session
        self.old_account = ""           # the same, while reading the history
        self.context, self.window = 0, 0
        self.pending = {}               # tool calls without an answer yet: id -> [text, since]
        self.last_at = self.prompt_at = self.turn_at = self.first_at = 0
        self.slots = {}                 # new tokens per 10 minutes
        self.done = False

    def count(self, at, model, cwd, account, ident, fresh, cached, out):
        if at < time.time() - KEEP:
            return
        new = self.ledger.add(at, self.tool, model or "unknown", project(cwd), account, ident, fresh, cached, out)
        if new and at > time.time() - DAY - SLOT:
            slot = int(at // SLOT)
            self.slots[slot] = self.slots.get(slot, 0) + new

    def begin(self, live):
        """Start at the end of the file; what lies before it is history."""
        start = max(0, self.size - TAIL) if live else self.size
        with open(self.path, "rb") as f:
            if start:
                f.seek(start - 1)
                start += len(f.readline()) - 1      # to the start of a whole line
        self.pos = self.old_end = start

    def follow(self):
        if self.pos is None:
            self.begin(self.mtime > time.time() - RECENT)
        if self.size < self.pos:                    # rewritten from the start
            self.pos = 0
        if self.size == self.pos:
            return
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            while True:
                data = f.read(16 << 20)
                cut = data.rfind(b"\n") + 1
                if not cut:
                    break
                for line in data[:cut].split(b"\n"):
                    self.take(line, True)
                self.pos += cut
                f.seek(self.pos)

    def history(self, until):
        with open(self.path, "rb") as f:
            while self.old < self.old_end and time.monotonic() < until:
                f.seek(self.old)
                data = f.read(min(8 << 20, self.old_end - self.old))
                cut = data.rfind(b"\n") + 1
                if not cut:                         # one line longer than a piece
                    data += f.readline()
                    cut = len(data)
                    if not cut:
                        break
                for line in data[:cut].split(b"\n"):
                    self.take(line, False)
                self.old += cut
        return self.old >= self.old_end

    def take(self, line, live):
        raise NotImplementedError


class Claude(Transcript):
    tool = "claude"
    signed_in = ""                      # the account Claude Code on this machine is signed in to now

    def take(self, line, live):
        if b'"type":"session-owner"' in line[:200]:
            m = re.search(rb'"accountUuid":"([\w-]+)"', line)
            if m and live:
                self.account = m.group(1).decode()
            elif m:
                self.old_account = m.group(1).decode()
            return
        if b'"type":"assistant"' not in line and not (live and b'"type":"' in line):
            return
        if b'"type":"api-request' in line[:400] or b'"type":"attachment"' in line[:4000]:
            m = re.search(rb'"output_config":\{[^}]*"effort":"(\w+)"', line) if b"repl_main_thread" in line else None
            self.effort = m.group(1).decode() if m else self.effort
            return
        try:
            d = json.loads(line)
        except ValueError:
            return
        kind, at = d.get("type"), stamp(d.get("timestamp"))
        if kind == "assistant":
            m = d.get("message") or {}
            u = m.get("usage") or {}
            model = str(m.get("model") or "")
            if u:
                self.count(at, model, d.get("cwd"), (self.account if live else self.old_account) or self.account or Claude.signed_in, m.get("id"), (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0),
                           u.get("cache_read_input_tokens") or 0, u.get("output_tokens") or 0)
            if not live:
                return
            if model and not model.startswith("<"):         # "<synthetic>": a message of the program itself
                self.model = model
            self.context = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) or self.context
            self.kind = d.get("entrypoint") or self.kind
            self.cwd, self.branch = d.get("cwd") or self.cwd, d.get("gitBranch") or self.branch
            for block in m.get("content") or []:
                if block.get("type") == "text" and block.get("text", "").strip():
                    self.say, self.said = clean(block["text"], 420), block["text"][-400:]
                elif block.get("type") == "tool_use":
                    self.pending[block.get("id")] = [clean(tool_text(str(block.get("name")), block.get("input")), 150, True), at]
        elif not live:
            return
        elif kind == "user":
            m = d.get("message") or {}
            content = m.get("content")
            answers = [b.get("tool_use_id") for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(content, list) else []
            for x in answers:
                self.pending.pop(x, None)
            if not answers and not d.get("isMeta") and not d.get("isCompactSummary"):
                self.pending, self.prompt_at = {}, at
                self.cwd = d.get("cwd") or self.cwd
        elif kind == "last-prompt":
            self.prompt = clean(d.get("lastPrompt"), 300) or self.prompt
        elif kind in ("ai-title", "custom-title"):
            self.title = clean(d.get("aiTitle") or d.get("customTitle"), 90) or self.title
        elif kind == "system" and d.get("subtype") == "turn_duration":
            self.pending, self.turn_at = {}, at
        if at:
            self.last_at, self.first_at = max(self.last_at, at), self.first_at or at


class Codex(Transcript):
    tool = "codex"
    limits = {}                         # the newest limits any session was told: (creator, plan, reset hour, name) -> figures
    owners = {}                         # (plan, reset hour) -> the account whose limits those are

    def __init__(self, *args):
        Transcript.__init__(self, *args)
        self.parent = self.origin = self.source = self.question = ""
        self.creator, self.charge = "", None    # who started it; the plan and reset hour of its last answer
        self.running = False            # a turn was started and has not ended
        self.running_since = self.asked_at = 0
        self.identify()

    def identify(self):
        """The first line says which program started the session, where, and for whom."""
        try:
            with open(self.path, "rb") as f:
                p = json.loads(f.readline()).get("payload") or {}
        except (OSError, ValueError):
            return
        source = p.get("source")
        spawn = ((source.get("subagent") or {}).get("thread_spawn") or {}) if isinstance(source, dict) and isinstance(source.get("subagent"), dict) else {}
        self.source = source if isinstance(source, str) else "subagent"
        self.parent, self.about = str(spawn.get("parent_thread_id") or ""), str(spawn.get("agent_nickname") or "")
        self.helper = self.source == "subagent"
        self.origin, self.cwd = str(p.get("originator") or ""), str(p.get("cwd") or "")
        self.kind, self.account = str(p.get("thread_source") or ""), str(p.get("creator_account_id") or "")
        self.branch = str((p.get("git") or {}).get("branch") or "")
        self.first_at = stamp(p.get("timestamp"))
        self.creator = self.account

    @classmethod
    def owner(cls, creator, plan, reset):
        """The account an answer was charged to. A session names only the account that created it, and may be continued with another.
        But every account has its own plan and its own reset time, and a session's first answers show whose those are."""
        if (plan, reset) in cls.owners:
            return cls.owners[plan, reset]
        plans = {}
        for (p, _), account in cls.owners.items():
            plans.setdefault(p, set()).add(account)
        if creator in plans.get(plan, {creator}) or not any(creator in x for x in plans.values()):
            return creator
        return next(iter(plans[plan])) if len(plans.get(plan, ())) == 1 else "plan:" + plan

    @classmethod
    def accounts(cls):
        """The account behind every key the token rows carry, as far as it is known now."""
        return {"%s|%s|%s" % key[:3]: cls.owner(*key[:3]) for key in cls.limits}

    WANTED = (b'"token_count"', b'"task_', b'"turn_', b'_call', b'"item_completed"')

    def take(self, line, live):
        head = line[:260]
        if not (b'"token_count"' in head or live and any(w in head for w in self.WANTED)):
            return
        try:
            d = json.loads(line)
        except ValueError:
            return
        p, at = d.get("payload") or {}, stamp(d.get("timestamp"))
        kind = p.get("type") or d.get("type")
        if kind == "token_count":
            self.tokens(p, at, live)
        elif not live:
            return
        elif kind == "turn_context":
            self.model, self.effort, self.cwd = p.get("model") or self.model, p.get("effort") or self.effort, p.get("cwd") or self.cwd
        elif kind == "task_started":
            self.running, self.running_since, self.pending = True, p.get("started_at") or at, {}
        elif kind in ("task_complete", "turn_aborted"):
            self.running, self.turn_at, self.pending = False, at, {}
            if p.get("last_agent_message"):
                self.say, self.said = clean(p["last_agent_message"], 420), str(p["last_agent_message"])[-400:]
        elif kind in ("function_call", "custom_tool_call"):
            self.running = True                     # a turn can be hours long and begin before the part that was read
            name = str(p.get("name") or "")
            self.pending[p.get("call_id")] = [clean(codex_text(name, p.get("arguments") or p.get("input")), 150, True), at]
            if name.startswith("request_user_input"):
                m = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', str(p.get("arguments") or ""))
                self.question, self.asked_at = clean(json.loads('"%s"' % m.group(1)) if m else "It asked you a question.", 420), at
        elif kind in ("function_call_output", "custom_tool_call_output"):
            self.pending.pop(p.get("call_id"), None)
        elif kind == "item_completed":
            item = p.get("item") or {}
            self.running = True
            text = " ".join(str(c.get("text") or "") for c in item.get("content") or [] if isinstance(c, dict)) if isinstance(item.get("content"), list) else ""
            if item.get("type") == "AgentMessage" and text.strip():
                self.say, self.said = clean(text, 420), text[-400:]
            elif item.get("type") == "UserMessage":
                self.prompt, self.prompt_at, self.question = clean(text, 300) or self.prompt, at, ""
            elif item.get("type") == "FunctionCallOutput":          # your answer to a question it had asked
                self.question = ""
        if at:
            self.last_at = max(self.last_at, at)

    def tokens(self, p, at, live):
        r = p.get("rate_limits") or {}
        windows = [[w.get("used_percent"), (w.get("window_minutes") or 0) * 60, w.get("resets_at")] for w in (r.get("primary"), r.get("secondary")) if w]
        account = self.creator
        if windows:
            plan, reset = str(r.get("plan_type") or ""), round((windows[-1][2] or 0) / 3600)
            if 0 <= at - self.first_at < 900 and not self.helper and self.creator:
                Codex.owners[plan, reset] = self.creator
            account = "%s|%s|%s" % (self.creator, plan, reset)      # whose that is may only show later: see accounts()
            limit = str(r.get("limit_name") or r.get("limit_id") or "")
            key = (self.creator, plan, reset, "" if limit == "codex" else limit)
            if at >= (Codex.limits.get(key) or {}).get("at", 0):
                Codex.limits[key] = {"at": at, "windows": windows}
            if live:
                self.charge = (plan, reset)
        info = p.get("info") or {}
        last, total = info.get("last_token_usage") or {}, (info.get("total_token_usage") or {}).get("total_tokens")
        if last:
            cached = last.get("cached_input_tokens") or 0
            # A copied transcript repeats a record with its time and total, so together they name an answer.
            self.count(at, self.model, self.cwd, account, (at, total), max(0, (last.get("input_tokens") or 0) - cached), cached, last.get("output_tokens") or 0)
            if live:
                self.context, self.window = last.get("total_tokens") or self.context, info.get("model_context_window") or self.window
                self.last_at = max(self.last_at, at)


# ---------------------------------------------------------------------- processes

def seconds(text):
    """'2-03:04:05', '04:05.67' or '00:00:09' in seconds."""
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part or 0)
    return total + int(days or 0) * DAY


class Processes:
    def __init__(self):
        self.all, self.kids, self.cpu, self.at = {}, {}, {}, 0.0

    def read(self):
        out = subprocess.run(["ps", "-axwwo", "pid=,ppid=,time=,etime=,rss=,tty=,args="], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        now, before, was = time.monotonic(), {p: x["cpu"] for p, x in self.all.items()}, self.at
        self.all, self.kids, self.at = {}, {}, now
        for line in out.decode(errors="replace").splitlines():
            a = line.split(None, 6)
            if len(a) < 7:
                continue
            try:
                x = {"pid": int(a[0]), "up": int(a[1]), "cpu": seconds(a[2]), "age": seconds(a[3]), "rss": int(a[4]) * 1024, "tty": a[5], "args": a[6]}
            except ValueError:
                continue
            self.all[x["pid"]] = x
            self.kids.setdefault(x["up"], []).append(x["pid"])
        gap = max(0.5, now - was)
        self.cpu = {}
        for pid, x in self.all.items():
            since = before.get(pid, 0.0 if x["age"] <= gap + 1 else x["cpu"])
            self.cpu[pid] = max(0.0, x["cpu"] - since) / gap if was else (x["cpu"] / x["age"] if x["age"] > 1 else 0.0)

    def tree(self, pid):
        out, todo = [], [pid]
        while todo:
            p = todo.pop()
            if p in self.all and p not in out:
                out.append(p)
                todo += self.kids.get(p, [])
        return out

    def load(self, pid):
        """Processor cores in use, memory and number of processes, of a process and everything it started."""
        t = self.tree(pid)
        return round(sum(self.cpu.get(p, 0) for p in t), 2), sum(self.all[p]["rss"] for p in t), len(t)


def open_files(pids):
    """Paths the given processes have open: that is how a Codex session shows it is loaded."""
    if not pids:
        return set()
    if os.path.isdir("/proc/self/fd"):
        out = set()
        for p in pids:
            for fd in glob.glob("/proc/%d/fd/*" % p):
                try:
                    out.add(os.readlink(fd))
                except OSError:
                    pass
        return out
    r = subprocess.run(["/usr/sbin/lsof", "-nPw", "-a", "-p", ",".join(map(str, pids)), "-Fn"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return {x[1:] for x in r.stdout.decode(errors="replace").splitlines() if x.startswith("n/")}


# ---------------------------------------------------------------------- the machine itself

def memory():
    try:
        with open("/proc/meminfo") as f:
            m = {k: int(v.split()[0]) * 1024 for k, v in (x.split(":", 1) for x in f if ":" in x)}
        return [m["MemTotal"] - m.get("MemAvailable", m["MemFree"]), m["MemTotal"]]
    except (OSError, KeyError, ValueError):
        pass
    try:
        total = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"]))
        text = subprocess.check_output(["/usr/bin/vm_stat"]).decode()
        page = int(re.search(r"page size of (\d+)", text).group(1))
        n = {k.strip().strip('"'): int(v) for k, v in re.findall(r"^(.+?):\s+(\d+)\.", text, re.M)}
        used = n.get("Anonymous pages", 0) - n.get("Pages purgeable", 0) + n.get("Pages wired down", 0) + n.get("Pages occupied by compressor", 0)
        return [used * page, total]
    except (OSError, ValueError, AttributeError, subprocess.CalledProcessError):
        return None


def disks():
    out, seen = [], set()
    for path in ("/", HOME, os.path.realpath(os.path.join(HOME, ".claude")), os.path.realpath(os.path.join(HOME, ".codex"))):
        try:
            s = os.statvfs(path)
        except OSError:
            continue
        total, free, at = s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize, path
        while at != "/" and not os.path.ismount(at):
            at = os.path.dirname(at)
        if total and at not in seen and total not in seen:      # macOS shows one disk under several names
            seen.update((at, total))
            out.append([at, total - free, total])
    return out


def started():
    try:
        with open("/proc/uptime") as f:
            return time.time() - float(f.read().split()[0])
    except (OSError, ValueError):
        pass
    try:
        return float(re.search(r"sec = (\d+)", subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.boottime"]).decode()).group(1))
    except (OSError, AttributeError, subprocess.CalledProcessError):
        return None


# ---------------------------------------------------------------------- everything together

APPS = [("Claude", re.compile(r"/Claude\.app/Contents/MacOS/Claude( |$)")), ("ChatGPT", re.compile(r"/(?:ChatGPT|Codex)\.app/Contents/MacOS/(?:ChatGPT|Codex)( |$)"))]
CODEX = re.compile(r"(?:^|/)codex(?: |$)")
SCRATCH = re.compile(r"/claude-\d+/")


class Probe:
    def __init__(self, home=HOME):
        self.claude, self.codex = os.path.join(home, ".claude"), os.path.join(home, ".codex")
        self.home = home
        self.ledger, self.files, self.procs = Ledger(), {}, Processes()
        self.names, self.names_at = {}, 0.0
        self.plan, self.plan_at = None, 0.0
        self.left = []                  # transcripts whose history is still to be read
        self.total = 0

    # -- files
    def scan(self, now):
        found, threads = {}, None
        for path in glob.glob(os.path.join(self.claude, "projects", "*", "*.jsonl")):
            found[path] = (Claude, os.path.basename(path)[:-6], False)
        for path in glob.glob(os.path.join(self.claude, "projects", "*", "*", "subagents", "**", "agent-*.jsonl"), recursive=True):
            found[path] = (Claude, path.split("/subagents/")[0].rsplit("/", 1)[1], True)
        for path in glob.glob(os.path.join(self.codex, "sessions", "*", "*", "*", "*.jsonl")):
            found[path] = (Codex, os.path.basename(path)[:-6][-36:], False)
        main = {t.session: t for t in self.files.values() if t.tool == "claude" and not t.helper}
        new = []
        for path, (kind, session, helper) in found.items():
            try:
                s = os.stat(path)
            except OSError:
                continue
            t = self.files.get(path)
            if t is None:
                if s.st_mtime < now - KEEP:
                    continue
                t = self.files[path] = kind(path, self.ledger, session, helper)
                if kind is Claude and not helper:
                    main[session] = t
                elif kind is Codex:
                    threads = self.codex_threads(now) if threads is None else threads
                    t.model = (threads.get(session) or {}).get("model") or ""
                new.append(t)
            t.size, t.mtime = s.st_size, s.st_mtime
            if helper and kind is Claude and session in main and main[session].account:     # subagents do not write it down
                t.account = main[session].account
            try:
                t.follow()
            except OSError:
                continue
        for path in [p for p in self.files if p not in found]:
            del self.files[path]
        if new:
            self.left = sorted(set(self.left) | {t for t in new if t.old_end}, key=lambda t: -t.mtime)
            self.total += sum(t.old_end for t in new)

    def catch_up(self):
        until = time.monotonic() + BUDGET
        while self.left and time.monotonic() < until:
            try:
                finished = self.left[0].history(until)
            except OSError:
                finished = True
            if finished:
                self.left.pop(0)

    # -- Claude
    def claude_sessions(self, now):
        live = {}
        for path in glob.glob(os.path.join(self.claude, "sessions", "*.json")):
            d = load(path)
            pid = d.get("pid")
            if d.get("sessionId") and pid in self.procs.all and "claude" in self.procs.all[pid]["args"].lower():
                live[d["sessionId"]] = d
        jobs = {}
        for path in glob.glob(os.path.join(self.claude, "jobs", "*", "state.json")):
            d = load(path)
            if d.get("sessionId"):
                jobs[d.get("resumeSessionId") or d["sessionId"]] = dict(d, at=stamp(d.get("updatedAt")))
        main = {t.session: t for t in self.files.values() if t.tool == "claude" and not t.helper}
        helpers = {}
        for t in self.files.values():
            if t.tool == "claude" and t.helper:
                helpers.setdefault(t.session, []).append(t)
        out = []
        for sid in set(live) | {s for s, t in main.items() if t.last_at > now - RECENT} | {s for s, j in jobs.items() if j.get("state") == "blocked"}:
            t, d, job = main.get(sid), live.get(sid), jobs.get(sid)
            if not d and t and t.kind.startswith("sdk"):            # a script calling Claude, not a session of yours
                continue
            status = str((d or {}).get("status") or "")
            row = {"id": sid, "tool": "claude", "app": "desktop" if "desktop" in ((d or {}).get("entrypoint") or (t.kind if t else "")) else "terminal",
                   "title": clean((d or {}).get("name") or (t.title if t else "") or (job or {}).get("name"), 90), "state": "closed", "since": t.last_at if t else 0}
            if d:
                row.update(state={"busy": "working", "shell": "command", "waiting": "asks"}.get(status, "turn"), pid=d["pid"], version=d.get("version"),
                           since=ms(d.get("promptedAt") if status == "busy" else d.get("statusUpdatedAt")), started=ms(d.get("startedAt")),
                           tty=self.procs.all[d["pid"]]["tty"])
                row["cores"], row["memory"], row["processes"] = self.procs.load(d["pid"])
                if status == "waiting":
                    row["ask"] = clean(d.get("waitingFor") or "It needs your permission or an answer.", 300)
                elif row["state"] == "turn" and t and asks(t.said):
                    row["state"] = "asks"
            elif job and job.get("state") == "blocked":
                row.update(state="asks", ask=clean(job.get("needs"), 300), since=job["at"], background=True)
            row.update(self.common(t, (d or job or {}).get("cwd")))
            row["helpers"] = [h for h in (self.helper(x, now) for x in helpers.get(sid, [])) if h] if d else []
            self.add_slots(row, [t] + helpers.get(sid, []))
            out.append(row)
        return out

    def helper(self, t, now):
        """A subagent at work. Its note next to the transcript says what it is for, and when it has finished."""
        if t.done or now - t.mtime > 1800:
            return None
        note = load(t.path[:-6] + ".meta.json")
        if note.get("finished") or note.get("stopped"):
            t.done = True
            return None
        if now - t.mtime > 600 and not t.pending:
            return None
        return {"name": clean(note.get("description") or note.get("agentType") or "Helper", 60), "doing": self.doing(t), "at": t.last_at}

    # -- Codex
    def codex_names(self):
        path = os.path.join(self.codex, "session_index.jsonl")
        try:
            at = os.stat(path).st_mtime
            if at != self.names_at:
                with open(path, errors="replace") as f:
                    for line in f:
                        try:
                            d = json.loads(line)
                            self.names[d["id"]] = d.get("thread_name") or ""
                        except (ValueError, KeyError):
                            pass
                self.names_at = at
        except OSError:
            pass
        return self.names

    def codex_threads(self, now):
        try:
            c = sqlite3.connect("file:%s?mode=ro" % os.path.join(self.codex, "state_5.sqlite"), uri=True, timeout=1)
            try:
                c.row_factory = sqlite3.Row
                return {r["id"]: dict(r) for r in c.execute("select * from threads where updated_at > ?", (int(now - KEEP),))}
            finally:
                c.close()
        except sqlite3.Error:
            return {}

    def turn_started(self, session):
        """When the turn that is still going on began, from Codex's own records."""
        try:
            c = sqlite3.connect("file:%s?mode=ro" % os.path.join(self.codex, "thread_history_1.sqlite"), uri=True, timeout=1)
            try:
                return (c.execute("select max(started_at) from thread_turns where thread_id = ?", (session,)).fetchone() or [0])[0] or 0
            finally:
                c.close()
        except sqlite3.Error:
            return 0

    def codex_sessions(self, now):
        files = {t.session: t for t in self.files.values() if t.tool == "codex"}
        if not files:
            return []
        names, threads = self.codex_names(), self.codex_threads(now)
        held = open_files([p for p, x in self.procs.all.items() if CODEX.search(x["args"].split(" -")[0][:400]) or "/codex app-server" in x["args"]])
        loaded = {s for s, t in files.items() if os.path.realpath(t.path) in held}
        helpers = {}
        for t in files.values():
            row = threads.get(t.session) or {}
            t.model, t.effort = t.model or row.get("model") or "", t.effort or row.get("reasoning_effort") or ""
            if t.helper:
                helpers.setdefault(root(t, files), []).append(t)
        out = []
        for sid, t in files.items():
            if t.helper or (sid not in loaded and t.last_at < now - RECENT):
                continue
            row, at_work = threads.get(sid) or {}, t.running and (sid in loaded or now - t.mtime < 300)
            state = "asks" if t.question and (sid in loaded or at_work) else "working" if at_work else "closed" if sid not in loaded else "asks" if asks(t.said) else "turn"
            item = {"id": sid, "tool": "codex", "app": "desktop" if "desktop" in t.origin.lower() else "script" if t.source == "exec" else "terminal",
                    "title": clean(names.get(sid) or row.get("title") or t.prompt, 90), "state": state, "started": t.first_at,
                    "since": t.asked_at if state == "asks" and t.question else t.running_since if state == "working" else t.turn_at or t.last_at}
            if at_work and not t.running_since:
                t.running_since = self.turn_started(sid) or t.prompt_at or t.last_at
                item["since"] = item["since"] or t.running_since
            t.prompt = t.prompt or clean(row.get("first_user_message"), 300)
            if t.kind == "automation":
                item["scheduled"] = True
            if t.question and state == "asks":
                item["ask"], item["busy"] = t.question, at_work
            item.update(self.common(t, row.get("cwd")))
            item["helpers"] = [{"name": x.about or "Helper", "doing": self.doing(x), "at": x.last_at} for x in helpers.get(sid, [])
                               if x.running and (x.session in loaded or now - x.mtime < 300)]
            self.add_slots(item, [t] + helpers.get(sid, []))
            out.append(item)
        return out

    # -- shared
    def doing(self, t):
        return list(t.pending.values())[-1] if t.pending else ["Thinking", t.last_at]

    def common(self, t, cwd):
        cwd = (t.cwd if t else "") or cwd or ""
        out = {"cwd": cwd.replace(self.home, "~", 1) if cwd.startswith(self.home) else cwd, "folder": cwd, "project": project(cwd) if cwd else ""}
        if t:
            account = t.account or Claude.signed_in if t.tool == "claude" else Codex.owner(t.creator, *t.charge) if t.charge else t.creator
            out.update(account=account, branch=t.branch if t.branch != "HEAD" else "", model=t.model, effort=t.effort, context=t.context, window=t.window, prompt=t.prompt,
                       say=t.say, last=t.last_at, doing=self.doing(t))
        return out

    def add_slots(self, row, transcripts):
        slots, oldest = {}, int(time.time() // SLOT) - DAY // SLOT
        for t in transcripts:
            for k, v in (t.slots if t else {}).items():
                if k >= oldest:
                    slots[k] = slots.get(k, 0) + v
        row["slots"] = sorted(slots.items())

    def settings(self):
        """Claude Code's own settings file: who is signed in, and how much of the allowance is used."""
        path = os.path.join(self.home, ".claude.json")
        try:
            at = os.stat(path).st_mtime
            if at != self.plan_at:
                self.plan, self.plan_at = load(path), at
        except OSError:
            pass
        Claude.signed_in = ((self.plan or {}).get("oauthAccount") or {}).get("accountUuid") or ""

    def plans(self):
        """The subscriptions this machine knows, and how much of each was used when a tool was last told."""
        d, out = self.plan or {}, []
        me, used = d.get("oauthAccount") or {}, d.get("cachedUsageUtilization") or {}
        for account, x in (d.get("knownAccounts") or {}).items():
            if isinstance(x, dict) and account != Claude.signed_in:
                out.append({"tool": "claude", "account": account, "email": x.get("emailAddress") or "", "plan": "", "at": 0, "windows": [], "resets": [], "current": False})
        if Claude.signed_in:
            limits = (used.get("utilization") or {}) if used.get("accountUuid") == Claude.signed_in else {}
            out.append({"tool": "claude", "account": Claude.signed_in, "email": me.get("emailAddress") or "", "plan": me.get("planDisplayName") or "", "current": True,
                        "at": ms(used.get("fetchedAtMs")) if limits else 0,
                        "windows": [[w.get("utilization_precise", w.get("utilization")), length, stamp(w.get("resets_at"))]
                                    for w, length in ((limits.get("five_hour"), 5 * 3600), (limits.get("seven_day"), 7 * DAY)) if w and w.get("utilization") is not None],
                        "resets": [[g.get("label") or "Limit reset", g.get("resets_left"), stamp(g.get("ends_at"))] for v in limits.values() if isinstance(v, dict)
                                   for g in v.get("grants") or [] if isinstance(g, dict) and g.get("resets_left") and g.get("usable_now")]})
        best = {}
        for (creator, plan, reset, limit), x in Codex.limits.items():
            key = (Codex.owner(creator, plan, reset), limit)
            if x["at"] >= best.get(key, {"at": 0})["at"]:
                best[key] = {"tool": "codex", "account": key[0], "email": "", "plan": plan.capitalize(), "limit": limit, "at": x["at"], "windows": x["windows"], "resets": []}
        newest = max(best.values(), key=lambda x: x["at"], default=None)
        for x in best.values():
            x["current"] = x["account"] == newest["account"]
            out.append(x)
        return out

    def programs(self, now):
        apps = []
        for name, pattern in APPS:
            for pid, x in self.procs.all.items():
                if pattern.search(x["args"]):
                    cores, rss, n = self.procs.load(pid)
                    apps.append({"name": name, "since": now - x["age"], "cores": cores, "memory": rss})
                    break
        return apps

    def leftovers(self, live):
        """Processes a session started and left behind: their parent is gone, and they live in an agent's scratch folder."""
        out = []
        for pid, x in self.procs.all.items():
            up = self.procs.all.get(x["up"], {"args": ""})
            if x["age"] > 3600 and SCRATCH.search(x["args"]) and (x["up"] == 1 or "systemd --user" in up["args"]):
                cores, rss, n = self.procs.load(pid)
                out.append({"pid": pid, "name": os.path.basename(x["args"].split()[0]), "age": x["age"], "cores": cores, "memory": rss})
        return sorted(out, key=lambda x: -x["age"])[:20]

    def report(self):
        now = time.time()
        self.procs.read()
        self.settings()
        self.scan(now)
        self.catch_up()
        self.ledger.forget(now)
        claude, codex = self.claude_sessions(now), self.codex_sessions(now)
        roots = {x["pid"] for x in claude if x.get("pid")} | {p for p, x in self.procs.all.items() if CODEX.search(x["args"].split(" -")[0][:400])}
        busy = set()
        for r in roots:
            busy.update(self.procs.tree(r))
        left = sum(t.old_end - t.old for t in self.left)
        return {"v": 1, "at": now, "host": socket.gethostname(), "os": sys.platform, "cores": os.cpu_count(), "load": [round(x, 2) for x in os.getloadavg()],
                "memory": memory(), "disks": disks(), "booted": started(), "agent_cores": round(sum(self.procs.cpu.get(p, 0) for p in busy), 1),
                "agent_memory": sum(self.procs.all[p]["rss"] for p in busy), "terminals": self.terminals(),
                "sessions": claude + codex, "apps": self.programs(now), "leftovers": self.leftovers(claude), "plans": self.plans(), "accounts": Codex.accounts(),
                "tokens": self.ledger.take(), "history": round(1 - left / self.total, 3) if self.total else 1}

    def terminals(self):
        """Codex windows open in a terminal. The sessions themselves run in Codex's own background service."""
        return sum(1 for x in self.procs.all.values() if x["tty"] not in ("?", "??", "-") and re.search(r"/bin/codex( |$)", x["args"]) and "app-server" not in x["args"]
                   and not re.match(r"\S*node ", x["args"]))


def root(t, files):
    """The session a helper works for; helpers can have helpers."""
    for _ in range(12):
        up = files.get(t.parent)
        if up is None or not up.helper:
            return t.parent
        t = up
    return t.parent


def load(path):
    try:
        with open(path, errors="replace") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ms(value):
    return (value or 0) / 1000.0


def main():
    try:
        os.nice(10)
    except OSError:
        pass
    probe = Probe()
    for _ in iter(sys.stdin.buffer.readline, b""):
        try:
            answer = probe.report()
        except Exception as e:                      # one bad report must not end the connection
            import traceback
            answer = {"error": "%s: %s" % (type(e).__name__, e), "trace": traceback.format_exc()[-600:]}
        sys.stdout.write(json.dumps(answer, separators=(",", ":"), default=str) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
