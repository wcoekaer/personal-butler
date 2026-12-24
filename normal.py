"""What is normal: does this happen here at this time of day, or not?

The household journal remembers every person and vehicle the cameras noticed. For one camera and a time of day this looks at
how many of the last days had the same thing within an hour of it:

  usual     on most days ("someone in the driveway at 10 AM"): an alert rule with `usual: hold` stays silent while
            somebody is home
  unusual   on almost none, though the camera has been watching for weeks: an event of its own (kind `unusual`)

Weekdays are compared with weekdays and weekends with weekends once there are enough of them. Until a camera has been
watching for `min_days` nothing is called usual or unusual.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections import defaultdict
from typing import Callable, Dict, List, Optional, Set, Tuple

RENEW_S = 1800
TYPES = ("person", "vehicle")


class Normal:
    def __init__(self, cfg: dict, journal, clock: Callable[[], dt.datetime] = dt.datetime.now):
        c = cfg.get("normal") or {}
        self.enabled = bool(c.get("enabled")) and journal is not None
        self.days = int(c.get("days", 42))
        self.min_days = int(c.get("min_days", 14))
        self.usual_from = float(c.get("usual_from", 0.6))
        self.unusual_to = float(c.get("unusual_to", 0.03))
        self.journal, self.clock = journal, clock
        self.seen: Dict[Tuple[str, str], Dict[dt.date, List[int]]] = {}         # (camera, type) -> day -> minutes of that day
        self.active: Dict[str, Set[dt.date]] = {}                               # camera -> days on which it noticed anything
        self.first: Dict[str, dt.date] = {}                                     # type -> the first day any camera passed it on
        self.learned = 0.0

    def learn(self) -> None:
        now = self.clock()
        since = (now - dt.timedelta(days=self.days)).replace(hour=0, minute=0, second=0, microsecond=0)
        seen, active, first = defaultdict(lambda: defaultdict(list)), defaultdict(set), {}
        for r in self.journal.rows("SELECT at, data FROM events WHERE kind='detection' AND at>=?", (since.timestamp(),)):
            try:
                ev, at = json.loads(r["data"]), dt.datetime.fromtimestamp(r["at"])
            except ValueError:
                continue
            camera = str(ev.get("camera_name") or ev.get("camera") or "")
            active[camera].add(at.date())
            for t in ev.get("types") or []:
                first[t] = min(first.get(t, at.date()), at.date())
                seen[(camera, t)][at.date()].append(at.hour * 60 + at.minute)
        self.seen, self.active, self.first, self.learned = seen, active, first, time.monotonic()

    def rate(self, camera: str, kind: str, when: dt.datetime) -> Tuple[int, int]:
        """(days with the same thing within an hour of this time, days compared), today left out."""
        if not self.learned or time.monotonic() - self.learned > RENEW_S:
            self.learn()
        began = self.first.get(kind, when.date())            # before that nobody wrote it down: not the same as "it never happened"
        days = [d for d in self.active.get(camera, ()) if began <= d < when.date()]
        weekend = when.weekday() >= 5
        same = [d for d in days if (d.weekday() >= 5) == weekend]
        if len(same) >= self.min_days:
            days = same
        minute, hits = when.hour * 60 + when.minute, 0
        for d in days:
            hits += any(min(abs(m - minute), 1440 - abs(m - minute)) <= 60 for m in self.seen.get((camera, kind), {}).get(d, ()))
        return hits, len(days)

    def verdict(self, ev: dict, when: Optional[dt.datetime] = None) -> Tuple[str, str]:
        """("usual" | "unusual" | "", why, in words)."""
        kinds = [t for t in ev.get("types") or [] if t in TYPES]
        camera = str(ev.get("camera_name") or ev.get("camera") or "")
        if not self.enabled or ev.get("kind") != "detection" or not kinds:
            return "", ""
        when = when or self.clock()
        rates = {k: self.rate(camera, k, when) for k in kinds}
        if any(n < self.min_days for _, n in rates.values()):
            return "", ""
        for k, (hits, n) in rates.items():
            if hits <= self.unusual_to * n:
                return "unusual", "%s at the %s camera at %s: that %s in the last %d days it was watching" % (
                    "Somebody" if k == "person" else "A vehicle", camera, when.strftime("%-I:%M %p"),
                    "never happened around this time" if not hits else "happened once around this time", n)
        if all(hits >= self.usual_from * n for hits, n in rates.values()):
            hits, n = min(rates.values())
            return "usual", "usual around this time, on %d of %d days" % (hits, n)
        return "", ""
