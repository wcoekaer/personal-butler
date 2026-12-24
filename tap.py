"""What Jarvis hears, and what it decides not to say.

A tap on the running daemon for the hidden console of the wall display (the small π in its corner): every message
and event that comes in, and for each event what became of it: spoken, or held back and why. It is kept in memory
only, and only for a while; messages are collected only while somebody is looking.
"""

from __future__ import annotations

import collections
import json
import re
import threading
import time
from typing import Callable, List

SECRET = re.compile(r"token|passw|secret|api_?key|authoriz|credential|pin(code)?$|cookie|signature|bearer", re.I)
KEEP = 600


def shown(payload, most: int = 220) -> str:
    """A payload as one short line, without anything that looks like a secret."""
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, (dict, list)):
        text = json.dumps(_clean(data), default=str, separators=(", ", ": "))
    elif SECRET.search(text):
        return "(not shown)"
    text = " ".join(text.split())
    return text if len(text) <= most else text[:most - 1] + "…"


def _clean(v, depth: int = 0):
    if depth > 4:
        return "…"
    if isinstance(v, dict):
        return {k: "(not shown)" if SECRET.search(str(k)) else _clean(x, depth + 1) for k, x in v.items() if not str(k).startswith("_")}
    if isinstance(v, list):
        return [_clean(x, depth + 1) for x in v[:12]]
    if isinstance(v, str) and SECRET.search(v):
        return "(not shown)"
    return v


class Tap:
    """kinds: hear (a message), event, say, hold (not said, with the reason), think, do."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock, self.lock = clock, threading.Lock()
        self.lines = collections.deque(maxlen=KEEP)
        self.listeners: List[Callable[[dict], None]] = []
        self.heard = 0                                  # messages since the start, also when nobody looks

    def add(self, kind: str, source: str, text, why: str = "") -> None:
        """Never raises: a tap must not be able to stop what it listens to."""
        try:
            if kind == "hear":
                self.heard += 1
                if not self.listeners:
                    return
            if SECRET.search(str(source)):
                text = "(not shown)"
            line = {"at": round(self.clock(), 2), "k": kind, "a": str(source)[:120], "b": shown(text)}
            if why:
                line["why"] = str(why)[:200]
            with self.lock:
                if kind != "hear":
                    self.lines.append(line)
                listeners = list(self.listeners)
            for listener in listeners:
                listener(line)
        except Exception:
            pass

    def recent(self) -> List[dict]:
        with self.lock:
            return list(self.lines)

    def listen(self, listener: Callable[[dict], None]) -> Callable[[], None]:
        with self.lock:
            self.listeners.append(listener)

        def stop():
            with self.lock:
                if listener in self.listeners:
                    self.listeners.remove(listener)
        return stop


TAP = Tap()
