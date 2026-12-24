"""Finding the speakers before something is played: by the address they had last time,
and by searching the whole network (8 seconds) only for one that isn't there."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jarvis


class Network:
    """Stands in for pyatv.scan: the speakers that are switched on, by address."""

    def __init__(self, **speakers):
        self.speakers = {address.replace("_", "."): name for address, name in speakers.items()}
        self.scans = []                       # "all", or the addresses asked for

    async def scan(self, loop, timeout=5, hosts=None):
        self.scans.append("all" if hosts is None else sorted(hosts))
        return [SimpleNamespace(name=name, address=address) for address, name in self.speakers.items()
                if hosts is None or address in hosts]


def network(**speakers):
    return Network(**{"192_0_2_" + k.strip("_"): v for k, v in speakers.items()})


class SpeakerLookup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "caches" / "speakers.json"
        patch = mock.patch.object(jarvis, "SPEAKERS_FILE", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def find(self, net, *names):
        with mock.patch.dict(sys.modules, {"pyatv": SimpleNamespace(scan=net.scan)}):
            found = asyncio.run(jarvis.find_devices(list(names)))
        return {name: conf.address for name, conf in found.items()}

    def test_a_speaker_found_once_is_asked_directly_the_next_time(self):
        net = network(_5="Kitchen", _6="Office")
        self.assertEqual(self.find(net, "Kitchen"), {"Kitchen": "192.0.2.5"})
        self.assertEqual(self.find(net, "Kitchen"), {"Kitchen": "192.0.2.5"})
        self.assertEqual(net.scans, ["all", ["192.0.2.5"]])

    def test_one_search_teaches_every_speaker_on_the_network(self):
        net = network(_5="Kitchen", _6="Office")
        self.find(net, "Kitchen")
        self.assertEqual(self.find(net, "office", "Kitchen"), {"office": "192.0.2.6", "Kitchen": "192.0.2.5"})
        self.assertEqual(net.scans, ["all", ["192.0.2.5", "192.0.2.6"]])

    def test_a_different_speaker_at_the_old_address_is_never_used(self):
        """Addresses are handed out by the router: the kitchen's may be the bedroom's tomorrow."""
        self.find(network(_5="Kitchen"), "Kitchen")
        moved = network(_5="Bedroom", _9="Kitchen")
        self.assertEqual(self.find(moved, "Kitchen"), {"Kitchen": "192.0.2.9"})
        self.assertEqual(moved.scans, [["192.0.2.5"], "all"])
        self.assertEqual(self.find(moved, "Kitchen"), {"Kitchen": "192.0.2.9"})      # the new address is remembered
        self.assertEqual(moved.scans[-1], ["192.0.2.9"])

    def test_a_speaker_that_is_gone_is_searched_for_and_reported_missing(self):
        self.find(network(_5="Kitchen", _6="Office"), "Kitchen", "Office")
        off = network(_5="Kitchen")
        with self.assertLogs("jarvis", "ERROR") as logged:
            self.assertEqual(self.find(off, "Kitchen", "Office"), {"Kitchen": "192.0.2.5"})
        self.assertIn("'Office' not found", logged.output[0])
        self.assertEqual(off.scans, [["192.0.2.5", "192.0.2.6"], "all"])

    def test_a_failing_direct_lookup_falls_back_to_the_search(self):
        net = network(_5="Kitchen")
        self.find(net, "Kitchen")
        real = net.scan

        async def broken(loop, timeout=5, hosts=None):
            if hosts:
                raise OSError("network is unreachable")
            return await real(loop, timeout)

        net.scan = broken
        with self.assertLogs("jarvis", "WARNING"):
            self.assertEqual(self.find(net, "Kitchen"), {"Kitchen": "192.0.2.5"})

    def test_a_damaged_address_file_only_costs_a_search(self):
        self.file.parent.mkdir(parents=True)
        for text in ("not json", "[]", json.dumps({"kitchen": None})):
            self.file.write_text(text)
            self.assertEqual(self.find(network(_5="Kitchen"), "Kitchen"), {"Kitchen": "192.0.2.5"})


if __name__ == "__main__":
    unittest.main()
