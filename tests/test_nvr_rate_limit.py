"""The NVR's Integration API answers at most 10 requests a second per key. Jarvis (6 a minute) and
the network display (7 a minute) share one key, so when both polls fall in the same second some
requests get HTTP 429 with Retry-After: 1."""
import asyncio
import json
import os
import unittest
from unittest import mock

import protect_nvr
from netwatch import service


class Reply:
    def __init__(self, status, body, headers=None):
        self.status, self.body, self.headers = status, body, headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def text(self):
        return json.dumps(self.body)


class Nvr:
    """Refuses the first `refuse` requests for `path`."""

    def __init__(self, path, refuse):
        self.path, self.refuse, self.asked = path, refuse, []

    def get(self, url, **_):
        path = url.split("/v1/")[1]
        self.asked.append(path)
        if path == self.path and self.refuse > 0:
            self.refuse -= 1
            return Reply(429, {"error": "Too many requests"}, {"Retry-After": "1"})
        return Reply(200, {"name": "Example NVR"} if path == "nvrs" else {} if path == "meta/info" else [])


class RateLimit(unittest.TestCase):
    def setUp(self):
        key = mock.patch.dict(os.environ, {"PROTECT_NVR_API_KEY": "test"})
        key.start()
        self.addCleanup(key.stop)
        self.waits = []

        async def sleep(seconds):
            self.waits.append(seconds)
        nap = mock.patch("asyncio.sleep", sleep)
        nap.start()
        self.addCleanup(nap.stop)

    def feed(self):
        with mock.patch.object(protect_nvr.feeds, "STATE_DIR", mock.MagicMock()):
            f = protect_nvr.ProtectNvr.__new__(protect_nvr.ProtectNvr)
        f.cfg, f.state, f.sink, f.listeners, f.primed = {"host": "192.168.1.20"}, {}, None, [], True
        return f

    def test_jarvis_waits_as_told_and_asks_again(self):
        nvr, feed = Nvr("viewers", 2), self.feed()
        asyncio.run(feed.poll(nvr))
        self.assertEqual(feed.state["nvr"], "Example NVR")
        self.assertEqual(nvr.asked.count("viewers"), 3)
        self.assertEqual(self.waits, [1, 1])

    def test_jarvis_gives_up_on_an_nvr_that_keeps_refusing(self):
        nvr = Nvr("viewers", 99)
        with self.assertRaisesRegex(RuntimeError, "viewers HTTP 429"):
            asyncio.run(self.feed().poll(nvr))
        self.assertLess(len(self.waits), 6)

    def test_the_network_display_does_the_same(self):
        nvr = Nvr("chimes", 1)
        w = service.Watch({"netwatch": {"nvr": {"host": "192.168.1.20"}}}, session=nvr)
        asyncio.run(w.poll_nvr())
        self.assertEqual(w.apps["nvr"]["name"], "Example NVR")
        self.assertEqual((nvr.asked.count("chimes"), self.waits), (2, [1]))


if __name__ == "__main__":
    unittest.main()
