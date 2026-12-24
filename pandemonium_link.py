"""Jarvis speaks for your coding agents (Pandemonium, https://github.com/wcoekaer/pandemonium).

"What needs me?" is answered aloud, with the question that has waited longest. A spoken yes or no goes back to that
question. Pandemonium decides what a spoken yes may do (only commands that read, build or test); everything else has
to be answered on a screen. The key for this can do nothing else, and only from the home network.

config: pandemonium: {enabled: true, url: https://studio.local:8796, certificate: ~/…/ca.crt}; .env: PANDEMONIUM_KEY
"""

from __future__ import annotations

import asyncio
import logging
import os
import ssl
import time
from typing import Callable, Optional

log = logging.getLogger("jarvis.pandemonium")

FRESH_S = 170                       # Pandemonium takes an answer for 3 minutes after it was asked
AWAY = "I can't reach Pandemonium right now."


class Link:
    def __init__(self, cfg: dict, clock: Callable[[], float] = time.time, call=None):
        own = cfg.get("pandemonium") or {}
        self.url = str(own.get("url") or "").rstrip("/")
        self.certificate = os.path.expanduser(own.get("certificate") or "")
        self.key = os.environ.get("PANDEMONIUM_KEY", "")
        self.enabled = bool(own.get("enabled") and self.url.startswith("https://") and self.key)
        name = cfg.get("assistant_name") or "Hearth"          # the names of the two switches, as they are read aloud
        self.yes, self.no = own.get("yes") or name + " Approve", own.get("no") or name + " Refuse"
        self.clock, self.asked = clock, None        # the question that was read aloud, all of it: {"id", "at", "yes"}
        self.call = call or self._call
        self.reading: Optional[asyncio.Lock] = None         # held while a question is read aloud

    async def _call(self, body: Optional[dict] = None) -> dict:
        import aiohttp

        context = ssl.create_default_context(cafile=self.certificate or None)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
            async with session.request("POST" if body else "GET", self.url + "/api/house", json=body, ssl=context,
                                       headers={"Authorization": "Bearer " + self.key}, allow_redirects=False) as r:
                if r.status != 200:
                    raise RuntimeError("HTTP %s" % r.status)
                return await r.json(content_type=None)

    async def aloud(self, say) -> None:
        """Say what needs you. Only a question that was read out loud to its end can be answered with a voice afterwards."""
        async with self.turn():
            self.asked, at = None, self.clock()
            text, question = await self.needs()
            if await say(text) is not False and question:
                self.asked = dict(question, at=at)

    def turn(self) -> asyncio.Lock:
        if self.reading is None:                    # not earlier: before Python 3.10 a lock belongs to the loop it was made in
            self.reading = asyncio.Lock()
        return self.reading

    async def needs(self) -> tuple:
        """What needs you, in words, and the question in it that a voice could answer: {"id", "yes"} or None."""
        if not self.enabled:
            return "I'm not connected to Pandemonium yet.", None
        try:
            d = await self.call()
        except Exception as e:
            log.warning("no answer: %s", type(e).__name__)
            return AWAY, None
        text, q = str(d.get("text") or "Nothing needs you."), d.get("question")
        if not q or not q.get("id"):
            return text, None
        question = {"id": q["id"], "yes": bool(q.get("yes"))}
        said = " ".join([text, str(q.get("text") or "")]).strip()
        if q.get("yes"):
            return "%s For yes, turn on %s. For no, turn on %s." % (said, self.yes, self.no), question
        return "%s %s For no, turn on %s." % (said, q.get("why") or "That one needs you at a screen.", self.no), question

    async def answer(self, yes: bool) -> str:
        """Answer the question that was read aloud. Only that one, only once, only shortly after. An answer that comes while it is read waits for the end."""
        if not self.enabled:
            return "I'm not connected to Pandemonium yet."
        async with self.turn():
            q, self.asked = self.asked, None
        if not q or self.clock() - q["at"] > FRESH_S:
            return "I haven't read you a question in the last few minutes. Ask me what your agents need first."
        if yes and not q["yes"]:
            self.asked = q                           # a no is still possible
            return "I can't say yes to that one for you. It needs you at a screen."
        try:
            d = await self.call({"do": "answer", "id": q["id"], "answer": "yes" if yes else "no"})
        except Exception as e:
            log.warning("the answer did not arrive: %s", type(e).__name__)
            return "I don't know whether that arrived. Please look at Pandemonium."
        return str(d.get("text") or ("Done." if d.get("ok") else "That didn't work."))

    async def door(self, shut: bool) -> bool:
        """Shut or open Pandemonium's door to the internet. True when it is as asked."""
        if not self.enabled:
            return False
        try:
            return bool((await self.call({"do": "door", "shut": bool(shut)})).get("ok"))
        except Exception as e:
            log.warning("the outside door did not answer: %s", type(e).__name__)
            return False
