import asyncio
import tempfile
import unittest
from pathlib import Path

import jarvis


class SilentSpeakers(unittest.TestCase):
    """An empty speaker list pauses playback: the config loads and nothing is streamed."""

    def test_empty_homepods_loads(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
            f.write("homepods: []\n"
                    "broadcasts:\n"
                    "  - {name: hourly, times: ['07:00'], prompt: hi}\n"
                    "  - {name: energy, times: ['21:00'], prompt: hi, homepods: []}\n")
            f.flush()
            cfg = jarvis.load_config(Path(f.name))
        self.assertEqual([b["homepods"] for b in cfg["broadcasts"]], [[], []])

    def test_empty_list_plays_nothing_and_counts_as_delivered(self):
        orig = (jarvis.find_devices, jarvis.JOURNAL)
        scanned = []

        async def find_devices(names, timeout=8):
            scanned.append(names)
            return {}

        jarvis.find_devices, jarvis.JOURNAL = find_devices, None
        try:
            results = {}
            ok = asyncio.run(jarvis._play(Path("/tmp/x.wav"), [], 50, results))
        finally:
            jarvis.find_devices, jarvis.JOURNAL = orig
        self.assertTrue(ok)
        self.assertEqual(scanned, [])
        self.assertEqual(results, {})


if __name__ == "__main__":
    unittest.main()
