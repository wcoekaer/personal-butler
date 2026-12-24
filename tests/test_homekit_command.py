"""The one order the Apple Home bridge takes (helpers/JarvisHome): its MQTT client against a small broker, and
what its source allows."""
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SOURCES = Path(__file__).resolve().parents[1] / "helpers" / "JarvisHome" / "Sources"
MAIN = """
import Foundation
setvbuf(stdout, nil, _IOLBF, 0)
let client = MQTTClient(host: "127.0.0.1", port: UInt16(CommandLine.arguments[1])!, username: nil, password: nil, clientID: "t")
client.commandTopic = "homekit/command"
client.onCommand = { print("order", String(decoding: $0, as: UTF8.self)) }
client.onStatus = { print("status", $0) }
client.start()
RunLoop.main.run(until: Date().addingTimeInterval(20))
"""


def packet(header, body):
    out, n = bytes([header]), len(body)
    while True:
        out += bytes([n % 128 | (0x80 if n > 127 else 0)])
        n //= 128
        if not n:
            return out + body


def text(s):
    return len(s).to_bytes(2, "big") + s.encode()


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "needs a Mac with Swift")
class Client(unittest.TestCase):
    def test_it_hears_only_live_messages_on_its_topic(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "main.swift").write_text(MAIN)
            built = subprocess.run(["swiftc", "-o", tmp + "/client", tmp + "/main.swift", str(SOURCES / "MQTTClient.swift")],
                                   capture_output=True, text=True, timeout=170)
            self.assertEqual(built.returncode, 0, built.stderr[-1500:])
            broker, got = socket.create_server(("127.0.0.1", 0)), []

            def serve():
                conn, _ = broker.accept()
                conn.settimeout(10)
                got.append(conn.recv(4096))
                for b in packet(0x20, b"\0\0"):                       # one byte at a time
                    conn.sendall(bytes([b]))
                got.append(conn.recv(4096))
                conn.sendall(packet(0x90, b"\0\1\0") + packet(0x31, text("homekit/command") + b"retained") +
                             packet(0x30, text("homekit/other") + b"elsewhere"))
                long = packet(0x30, text("homekit/command") + b"x" * 300)
                conn.sendall(long[:120])
                threading.Event().wait(.2)
                conn.sendall(long[120:] + packet(0x32, text("homekit/command") + b"\0\7" + b"last"))
                threading.Event().wait(.5)
                conn.close()
            threading.Thread(target=serve, daemon=True).start()
            run = subprocess.Popen([tmp + "/client", str(broker.getsockname()[1])], stdout=subprocess.PIPE, text=True)
            try:
                lines = [run.stdout.readline().strip() for _ in range(3)]
            finally:
                run.kill()
                run.stdout.close()
                run.wait()
                broker.close()
        self.assertEqual(lines, ["status MQTT connected to 127.0.0.1", "order " + "x" * 300, "order last"])
        self.assertEqual(got[1], packet(0x82, b"\0\1" + text("homekit/command") + b"\0"))


class Source(unittest.TestCase):
    def test_it_can_only_lock_and_close(self):
        code = (SOURCES / "HomeBridge.swift").read_text()
        self.assertEqual(len(re.findall(r"\.writeValue\(", code)), 1)              # one place writes to accessories
        self.assertIn(".secured.rawValue", code)
        self.assertIn("HMCharacteristicValueDoorState.closed.rawValue", code)
        self.assertNotRegex(code, r"\.unsecured|HMCharacteristicValueDoorState\.open|executeActionSet|updateTargetValue")

    def test_the_order_jarvis_sends_is_the_one_it_takes(self):
        import gatekeeper
        code = (SOURCES / "HomeBridge.swift").read_text()
        self.assertIn('commandTopic = "%s"' % gatekeeper.ORDER, code)
        self.assertIn('publish("%s"' % gatekeeper.RESULT, code)
        self.assertIn('== "secure"', code)


if __name__ == "__main__":
    unittest.main()
