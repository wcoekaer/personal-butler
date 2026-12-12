"""Alerts with a beginning and an end.

Each source (devices, uplinks, Homebridge ...) reports the complete set of things wrong with it
right now. The book turns that into alerts: one opens after its grace period, stays open while the
condition lasts, and moves to the resolved list, with its duration, once the condition has been
gone for a while. A source that could not be read reports nothing, so its alerts stay as they were:
losing contact never looks like a repair.
"""

from __future__ import annotations

import fnmatch
import json
import logging
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger("netwatch")
ORDER = {"crit": 0, "warn": 1, "info": 2}


def condition(level: str, title: str, detail: str = "", grace: float = 0, since: Optional[float] = None,
              group: str = "", many: str = "", once: bool = False) -> dict:
    """group + many ("{n} cameras offline"): three or more open ones are shown as one line.
    once: something that happened, rather than a state; it just leaves the list when it expires."""
    return {"level": level, "title": title, "detail": detail, "grace": grace, "since": since,
            "group": group, "many": many, "once": once}


class AlertBook:
    CLEAR = 25.0          # seconds a condition must be gone before its alert closes
    REOPEN = 600.0        # back within this: the same alert again, counted as a repeat
    KEEP = 2 * 86400.0    # resolved alerts are kept this long

    def __init__(self, path: Optional[Path] = None, ignore: Optional[List[str]] = None, quiet_days: float = 7.0):
        self.path, self.ignore, self.quiet = path, [str(x).lower() for x in ignore or []], quiet_days * 86400.0
        self.open: Dict[str, dict] = {}
        self.done: List[dict] = []
        self.waiting: Dict[str, float] = {}       # key -> first seen, during the grace period
        self.dirty = False
        if path and path.exists():
            try:
                saved = json.loads(path.read_text())
                self.open, self.done = saved.get("open") or {}, saved.get("done") or []
            except (OSError, ValueError) as e:
                log.warning("alerts: starting fresh (%s)", e)

    def ignored(self, key: str, c: dict) -> bool:
        return any(fnmatch.fnmatch(x.lower(), p) for p in self.ignore for x in (key, c["title"]))

    def report(self, source: str, conditions: Dict[str, dict], now: float) -> List[dict]:
        """The whole truth about `source` at `now`. Returns alerts that just opened or closed."""
        changed = []
        prefix = source + ":"
        current = {prefix + k: c for k, c in conditions.items() if not self.ignored(k, c)}
        for key, c in current.items():
            a = self.open.get(key)
            if a:
                a.pop("gone", None)
                if (a["level"], a["title"], a["detail"]) != (c["level"], c["title"], c["detail"]):
                    a.update(level=c["level"], title=c["title"], detail=c["detail"])
                    self.dirty = True
                continue
            first = self.waiting.setdefault(key, now)
            if now - min(first, c["since"] or first) < c["grace"]:
                continue
            self.waiting.pop(key, None)
            a = {"key": key, "level": c["level"], "title": c["title"], "detail": c["detail"], "group": c["group"],
                 "many": c["many"], "once": c["once"], "at": min(first, c["since"] or first), "times": 1}
            again = next((d for d in self.done if d["key"] == key and now - d["end"] < self.REOPEN and not d["once"]), None)
            if again:
                self.done.remove(again)
                a.update(at=again["at"], times=again["times"] + 1)
            self.open[key] = a
            self.dirty = True
            changed.append(dict(a, opened=True))
        for key in [k for k in self.waiting if k.startswith(prefix) and k not in current]:
            del self.waiting[key]
        for key in [k for k in self.open if k.startswith(prefix) and k not in current]:
            a = self.open[key]
            gone = a.setdefault("gone", now)
            if not a["once"] and now - gone < self.CLEAR:
                continue
            del self.open[key]
            a.pop("gone", None)
            a["end"] = now if a["once"] else gone
            self.done.insert(0, a)
            self.dirty = True
            changed.append(dict(a, opened=False))
        self.done = [d for d in self.done if now - d["end"] < self.KEEP][:200]
        return changed

    def retire(self, sources: List[str]) -> None:
        """Close, without a trace, alerts of sources that no longer exist (after a settings change)."""
        for key in [k for k in self.open if k.split(":", 1)[0] not in sources]:
            del self.open[key]
            self.dirty = True

    def save(self) -> None:
        if not self.path or not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"open": self.open, "done": self.done}))
        tmp.replace(self.path)
        self.dirty = False

    def view(self, now: float, most: int = 14) -> dict:
        """For the display: open ones worst first (a warning that has lasted `quiet_days` steps back
        to a note), three or more of a group as one line, then what was resolved lately."""
        rows = []
        groups: Dict[str, List[dict]] = {}
        for a in self.open.values():
            a = dict(a, old=a["level"] == "warn" and not a["once"] and now - a["at"] > self.quiet)
            if a["old"]:
                a["level"] = "info"
            groups.setdefault("%s|%s" % (a["group"], a["level"]) if a["group"] else a["key"], []).append(a)
        for members in groups.values():
            if len(members) >= 3 and members[0]["many"]:
                names = sorted(m["title"].rsplit(" ", 1)[0] if m["title"].endswith(" offline") else m["title"] for m in members)
                rows.append(dict(members[0], title=members[0]["many"].replace("{n}", str(len(members))),
                                 detail=", ".join(names), at=min(m["at"] for m in members), n=len(members)))
            else:
                rows += members
        rows.sort(key=lambda a: (ORDER[a["level"]], a["old"], -a["at"]))
        counts = {k: sum(a.get("n", 1) for a in rows if a["level"] == k) for k in ORDER}
        slim = lambda a, *extra: {k: a[k] for k in ("level", "title", "detail", "at", "times") + extra if a.get(k) not in (None, "")}
        return {"open": [slim(a, "old", "n", "once") for a in rows[:most]], "more": max(0, len(rows) - most), "counts": counts,
                "waiting": len(self.waiting),
                "resolved": [slim(a, "end") for a in self.done if not a["once"]][:8]}
