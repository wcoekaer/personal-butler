import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hud

RUN = subprocess.run


class RemoteUpload(unittest.TestCase):
    """Regression: the status push, a new camera picture and the briefing audio upload from different
    threads. Uploads of one file shared <file>.tmp, so the first to finish moved it away under the
    second: "chmod: cannot access .../status.enc.tmp"."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.rcfg = {"host": "www.example.net", "path": str(self.dir)}

    def put(self, data, meanwhile=None):
        """ssh_put with the remote command run here; `meanwhile` runs once the data has arrived."""
        def run(cmd, input=None, **kw):
            receive, finish = cmd[-1].split(" && ", 1)
            RUN(["sh", "-c", receive], input=input, check=True)
            if meanwhile:
                meanwhile()
            return RUN(["sh", "-c", finish], capture_output=True)
        with mock.patch("subprocess.run", run):
            hud.ssh_put(self.rcfg, "status.enc", data)

    def test_two_uploads_of_one_file_at_the_same_time(self):
        self.put(b"first", meanwhile=lambda: self.put(b"second"))
        self.assertIn((self.dir / "status.enc").read_bytes(), (b"first", b"second"))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["status.enc"])


if __name__ == "__main__":
    unittest.main()
