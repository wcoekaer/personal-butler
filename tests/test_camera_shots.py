import asyncio
import base64
import datetime as dt
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import camshots
import hud
import jarvis

ROOT = Path(__file__).resolve().parent.parent
DRIVEWAY = {"kind": "detection", "camera": "0000000000000000000000a1", "camera_name": "Driveway",
            "types": ["person"]}
ENTRY = {"kind": "detection", "camera": "0000000000000000000000a3", "camera_name": "Entry", "types": ["person"]}
MACS = {"AA:BB:CC:00:00:03": "Driveway", "AA:BB:CC:00:00:02": "Entry", "AA:BB:CC:00:00:01": "Battery Pad"}


def jpeg(width, height, tag=b""):
    """The parts of a JPEG that say how big the picture is (enough for jpeg_size)."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + bytes(9)
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + tag + b"\xff\xd9"


def data_url(image):
    return b"data:image/jpeg;base64," + base64.b64encode(image)


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


class Rig:
    """A CameraShots with the camera, the resizer and the web host replaced by recorders."""

    def __init__(self, directory, answer=jpeg(3840, 2160), remote=True, tracker=None, **settings):
        self.clock, self.asked, self.uploads, self.refreshed, self.answer = Clock(), [], [], 0, answer
        self.fail_uploads, self.early = False, None
        shots = dict({"enabled": True}, **settings)
        cfg = {"mqtt": {"unifi": {"camera_macs": MACS}}, "hud": {"camera_shots": shots}}
        self.shots = camshots.CameraShots(cfg, fetch=self.fetch, shrink=self.shrink, clock=self.clock,
                                          directory=directory, remote=self.put if remote else None,
                                          changed=self.changed, tracker=lambda: tracker)

    def fetch(self, topic, early=None):
        self.asked.append(topic)
        if early and self.early is not None:
            early(self.early)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def shrink(self, image, path):
        path.write_bytes(b"small:" + image[-6:])

    def put(self, name, data):
        if self.fail_uploads:
            raise RuntimeError("ssh down")
        self.uploads.append((name, data))

    async def changed(self):
        self.refreshed += 1

    def take(self, ev=DRIVEWAY, rule=None):
        return asyncio.run(self.shots.capture(ev, rule))

    def tick(self):
        return asyncio.run(self.shots.expire())

    def names(self):
        return [s["camera"] for s in self.shots.listing()]


class WithDirectory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "shots"


class Pictures(unittest.TestCase):
    def test_reads_the_size_of_a_jpeg(self):
        self.assertEqual(camshots.jpeg_size(jpeg(3840, 2160)), (3840, 2160))
        self.assertIsNone(camshots.jpeg_size(b"offline"))
        self.assertIsNone(camshots.jpeg_size(b""))

    def test_decodes_what_the_bridge_publishes(self):
        image = jpeg(1280, 720)
        self.assertEqual(camshots.decode_snapshot(data_url(image)), image)
        self.assertEqual(camshots.decode_snapshot(image), image)          # a plain JPEG is fine too
        self.assertIsNone(camshots.decode_snapshot(b"data:image/jpeg;base64,!!!not base64"))
        self.assertIsNone(camshots.decode_snapshot(b"true"))

    def test_prefers_the_full_resolution_frame_to_the_stale_homekit_sized_ones(self):
        # Something else (HomeKit) asks every camera for 1280x720 pictures every few seconds,
        # and those come from a cache; the answer to our own request is at camera resolution.
        small, ours = jpeg(1280, 720, b"old"), jpeg(3840, 2160, b"new")
        self.assertEqual(camshots.pick([small, ours, small]), ours)
        self.assertEqual(camshots.pick([jpeg(1280, 720, b"a"), jpeg(1280, 720, b"b")]), jpeg(1280, 720, b"b"))
        self.assertIsNone(camshots.pick([]))


class Request(unittest.TestCase):
    """What the MQTT side of one request keeps, and when it stops listening."""

    def test_takes_only_pictures_that_arrive_after_asking(self):
        r = camshots.SnapshotRequest(wait_s=6, timeout_s=12)
        r.message(data_url(jpeg(1280, 720, b"before")), now=99.0)        # not asked yet
        r.asked(100.0)
        r.message(b"offline", now=100.5)                                  # not a picture
        r.message(data_url(jpeg(1280, 720, b"cached")), now=101.0)
        r.message(data_url(jpeg(3840, 2160, b"ours")), now=103.2)
        self.assertEqual(r.result(), jpeg(3840, 2160, b"ours"))

    def test_listens_for_the_whole_wait_then_stops(self):
        r = camshots.SnapshotRequest(wait_s=6, timeout_s=12)
        r.asked(100.0)
        r.message(data_url(jpeg(1280, 720)), now=101.0)
        self.assertFalse(r.done(105.9))      # our own frame may still be on its way
        self.assertTrue(r.done(106.0))

    def test_offers_the_best_picture_so_far_once_the_early_wait_is_over(self):
        r = camshots.SnapshotRequest(wait_s=6, timeout_s=12, early_s=2)
        r.asked(100.0)
        self.assertIsNone(r.early(now=102.5))                             # nothing arrived yet
        r.message(data_url(jpeg(640, 360, b"a")), now=102.6)
        r.message(data_url(jpeg(1280, 720, b"b")), now=102.7)
        self.assertEqual(r.early(now=102.8), jpeg(1280, 720, b"b"))
        self.assertIsNone(r.early(now=103.0))                             # offered once
        self.assertFalse(r.done(now=103.0))                               # the display still waits for the best one

    def test_no_early_picture_before_its_time_unless_it_is_at_camera_resolution(self):
        r = camshots.SnapshotRequest(wait_s=6, timeout_s=12, early_s=2)
        r.asked(100.0)
        r.message(data_url(jpeg(1280, 720)), now=100.9)                   # may be the cached HomeKit one
        self.assertIsNone(r.early(now=101.0))
        r.message(data_url(jpeg(1920, 1080)), now=101.1)                  # the answer to our own request
        self.assertEqual(r.early(now=101.2), jpeg(1920, 1080))

    def test_keeps_listening_past_the_wait_while_nothing_arrived(self):
        r = camshots.SnapshotRequest(wait_s=6, timeout_s=12)
        r.asked(100.0)
        self.assertFalse(r.done(108.0))
        r.message(data_url(jpeg(1920, 1080)), now=108.5)
        self.assertTrue(r.done(108.5))
        empty = camshots.SnapshotRequest(wait_s=6, timeout_s=12)
        empty.asked(100.0)
        self.assertTrue(empty.done(112.0))
        self.assertIsNone(empty.result())


class WhichCamera(WithDirectory):
    def test_finds_the_camera_by_its_configured_name(self):
        rig = Rig(self.dir)
        self.assertEqual(rig.shots.mac_for(DRIVEWAY), "AABBCC000003")
        self.assertEqual(rig.shots.mac_for(dict(DRIVEWAY, camera_name="driveway")), "AABBCC000003")

    def test_falls_back_to_what_unifi_taught_us(self):
        tracker = SimpleNamespace(mac_ids={"AABBCC000009": "dev1", "AABBCCDDEEFF": "dev2"},
                                  names={"dev1": "Workshop", "dev2": "Garage"})
        rig = Rig(self.dir, tracker=tracker)
        self.assertEqual(rig.shots.mac_for({"camera": "x", "camera_name": "Workshop"}), "AABBCC000009")
        self.assertEqual(rig.shots.mac_for({"camera": "dev2", "camera_name": ""}), "AABBCCDDEEFF")

    def test_unknown_camera_has_no_address(self):
        self.assertIsNone(Rig(self.dir).shots.mac_for({"camera": "x", "camera_name": "Pool"}))
        self.assertIsNone(Rig(self.dir).shots.mac_for({"camera": "x", "camera_name": ""}))


class WhatGetsAPicture(WithDirectory):
    def test_a_person_does_other_things_do_not(self):
        s = Rig(self.dir).shots
        self.assertTrue(s.wants(DRIVEWAY))
        self.assertFalse(s.wants(dict(DRIVEWAY, types=["vehicle"])))
        self.assertFalse(s.wants(dict(DRIVEWAY, types=["motion"])))
        self.assertFalse(s.wants({"kind": "alarm", "device_name": "Hallway"}))
        self.assertTrue(Rig(self.dir, types=["person", "vehicle"]).shots.wants(dict(DRIVEWAY, types=["vehicle"])))

    def test_switched_off_in_config_or_for_one_rule(self):
        self.assertFalse(Rig(self.dir, enabled=False).shots.wants(DRIVEWAY))
        self.assertFalse(camshots.CameraShots({}).wants(DRIVEWAY))           # not configured at all
        self.assertFalse(Rig(self.dir).shots.wants(DRIVEWAY, {"name": "person", "snapshot": False}))
        self.assertTrue(Rig(self.dir).shots.wants(DRIVEWAY, {"name": "person"}))

    def test_limited_to_named_cameras(self):
        s = Rig(self.dir, cameras=["Entry"]).shots
        self.assertFalse(s.wants(DRIVEWAY))
        self.assertTrue(s.wants(ENTRY))


class TakingAPicture(WithDirectory):
    def test_asks_the_camera_that_saw_the_person(self):
        rig = Rig(self.dir)
        rig.take()
        self.assertEqual(rig.asked, ["/unifi/protect/AABBCC000003/snapshot"])

    def test_keeps_a_small_copy_and_lists_it(self):
        rig = Rig(self.dir)
        rig.take()
        (shot,) = rig.shots.listing()
        self.assertEqual((shot["camera"], shot["types"]), ("Driveway", ["person"]))
        self.assertEqual(shot["at"], rig.clock.t)
        self.assertEqual(shot["until"], rig.clock.t + 30 * 60)
        self.assertEqual(shot["time"], dt.datetime.fromtimestamp(rig.clock.t).strftime("%-I:%M %p"))
        self.assertEqual(rig.shots.path(shot["id"] + ".jpg").read_bytes()[:6], b"small:")

    def look(self, rig, ev=DRIVEWAY):
        async def run():
            picture = await asyncio.wait_for(rig.shots.request(ev, look=True), 2)
            uploaded = list(rig.uploads)
            await asyncio.gather(*rig.shots.tasks)
            return picture, uploaded
        return asyncio.run(run())

    def test_a_picture_to_look_at_comes_early_and_small(self):
        rig = Rig(self.dir)
        rig.early = jpeg(1280, 720, b"early")
        picture, uploaded = self.look(rig)
        self.assertEqual(picture, b"small:" + jpeg(1280, 720, b"early")[-6:])
        self.assertEqual(uploaded, [])                                    # not after the web host got it
        self.assertEqual(rig.names(), ["Driveway"])                       # the display gets its own as before
        self.assertEqual(sorted(p.suffix for p in self.dir.iterdir()), [".jpg", ".json"])

    def test_without_an_early_one_the_final_picture_is_looked_at(self):
        picture, _ = self.look(Rig(self.dir))
        self.assertEqual(picture, b"small:" + jpeg(3840, 2160)[-6:])

    def test_no_picture_to_look_at_is_known_at_once(self):
        unknown = dict(DRIVEWAY, camera="0000000000000000000000ff", camera_name="Shed")
        self.assertIsNone(self.look(Rig(self.dir), unknown)[0])
        with self.assertLogs("jarvis.camshots", "WARNING"):
            self.assertIsNone(self.look(Rig(self.dir, answer=RuntimeError("broker down")))[0])

    def test_a_camera_that_does_not_answer_leaves_no_picture(self):
        for answer in (None, RuntimeError("broker unreachable"), b"not a picture"):
            rig = Rig(self.dir, answer=answer)
            self.assertIsNone(rig.take())
            self.assertEqual(rig.shots.listing(), [])

    def test_a_camera_without_a_known_address_is_not_asked(self):
        rig = Rig(self.dir)
        rig.take({"kind": "detection", "camera": "x", "camera_name": "Pool", "types": ["person"]})
        self.assertEqual((rig.asked, rig.shots.listing()), ([], []))

    def test_same_camera_again_within_a_minute_is_skipped(self):
        rig = Rig(self.dir)
        rig.take()
        rig.clock.t += 30
        rig.take()
        rig.take(ENTRY)                       # another camera is its own picture
        self.assertEqual(rig.names(), ["Entry", "Driveway"])
        rig.clock.t += 31
        rig.take()
        self.assertEqual(rig.names(), ["Driveway", "Entry", "Driveway"])

    def test_gone_after_thirty_minutes(self):
        rig = Rig(self.dir)
        rig.take()
        path = rig.shots.path(rig.shots.listing()[0]["id"] + ".jpg")
        rig.clock.t += 30 * 60 - 1
        self.assertEqual(rig.names(), ["Driveway"])
        rig.clock.t += 1
        self.assertEqual(rig.names(), [])      # no longer listed, even before the clean-up runs
        rig.tick()
        self.assertFalse(path.exists())

    def test_keep_minutes_is_configurable(self):
        rig = Rig(self.dir, keep_minutes=5)
        rig.take()
        rig.clock.t += 5 * 60
        self.assertEqual(rig.names(), [])

    def test_only_the_newest_few_are_kept(self):
        rig = Rig(self.dir, keep=2, min_seconds=0)
        rig.take()
        first = rig.shots.path(rig.shots.listing()[0]["id"] + ".jpg")
        for ev in (ENTRY, dict(DRIVEWAY, camera_name="Battery Pad")):
            rig.clock.t += 10
            rig.take(ev)
        self.assertEqual(rig.names(), ["Battery Pad", "Entry"])
        self.assertFalse(first.exists())

    def test_pictures_survive_a_restart_until_their_time_is_up(self):
        rig = Rig(self.dir)
        rig.take()
        again = Rig(self.dir)
        again.clock.t = rig.clock.t + 600
        self.assertEqual(again.names(), ["Driveway"])
        again.clock.t = rig.clock.t + 1800
        self.assertEqual(again.names(), [])

    def test_only_its_own_files_can_be_served(self):
        rig = Rig(self.dir)
        rig.take()
        self.assertIsNone(rig.shots.path("../index.json"))
        self.assertIsNone(rig.shots.path("index.json"))
        self.assertIsNone(rig.shots.path("20260101-000000-00.jpg"))      # well-formed, but not a current picture


class OnTheWebHost(WithDirectory):
    def test_picture_is_uploaded_and_the_portal_refreshed(self):
        rig = Rig(self.dir)
        rig.take()
        (shot,) = rig.shots.listing()
        self.assertEqual(shot["slot"], 0)
        self.assertIn(("shot-0.enc", rig.shots.path(shot["id"] + ".jpg").read_bytes()), rig.uploads)
        self.assertEqual(rig.refreshed, 1)

    def test_removed_from_the_web_host_when_its_time_is_up(self):
        rig = Rig(self.dir)
        rig.take()
        rig.uploads.clear()
        rig.clock.t += 30 * 60
        rig.tick()
        self.assertEqual(rig.uploads, [("shot-0.enc", b"")])
        self.assertEqual(rig.refreshed, 2)     # the portal hears about the removal too

    def test_never_more_files_than_pictures_kept(self):
        rig = Rig(self.dir, keep=2, min_seconds=0)
        for ev in (DRIVEWAY, ENTRY, dict(DRIVEWAY, camera_name="Battery Pad")):
            rig.take(ev)
            rig.clock.t += 10
        self.assertEqual({name for name, _ in rig.uploads}, {"shot-0.enc", "shot-1.enc"})
        self.assertEqual(sorted(s["slot"] for s in rig.shots.listing()), [0, 1])
        self.assertEqual([s["camera"] for s in rig.shots.listing() if s["slot"] == 0], ["Battery Pad"])

    def test_after_a_start_every_file_it_cannot_account_for_is_emptied(self):
        rig = Rig(self.dir, keep=3)
        rig.tick()
        self.assertEqual(rig.uploads, [("shot-0.enc", b""), ("shot-1.enc", b""), ("shot-2.enc", b"")])
        rig.tick()
        self.assertEqual(len(rig.uploads), 3)   # once, not every minute

    def test_lowering_keep_empties_the_files_no_longer_used(self):
        rig = Rig(self.dir, keep=3, min_seconds=0)
        for ev in (DRIVEWAY, ENTRY, dict(DRIVEWAY, camera_name="Battery Pad")):
            rig.take(ev)
            rig.clock.t += 10
        smaller = Rig(self.dir, keep=1)
        smaller.clock.t = rig.clock.t
        smaller.tick()
        self.assertEqual(smaller.names(), ["Driveway"])
        self.assertEqual([data for name, data in smaller.uploads if name != "shot-0.enc"], [b"", b""])
        self.assertEqual(sorted(f.name for f in self.dir.glob("*.jpg")), [smaller.shots.listing()[0]["id"] + ".jpg"])

    def test_a_failed_upload_is_tried_again(self):
        rig = Rig(self.dir, keep=1)
        rig.fail_uploads = True
        rig.take()
        self.assertEqual((rig.names(), rig.uploads), (["Driveway"], []))   # still on the local display
        rig.fail_uploads = False
        rig.tick()
        self.assertEqual([name for name, _ in rig.uploads], ["shot-0.enc"])
        self.assertNotEqual(rig.uploads[0][1], b"")

    def test_without_a_web_host_nothing_is_uploaded(self):
        rig = Rig(self.dir, remote=False)
        rig.take()
        rig.tick()
        self.assertEqual((rig.names(), rig.uploads), (["Driveway"], []))


@unittest.skipUnless(sys.platform == "darwin", "sips is part of macOS")
class Shrinking(WithDirectory):
    def test_makes_a_real_picture_smaller(self):
        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        width, height = 2000, 1000
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x30\x60\x90" * width) * height)) + chunk(b"IEND", b""))
        self.dir.mkdir(parents=True)
        out = self.dir / "small.jpg"
        camshots.shrink(png, out, max_width=500)
        self.assertEqual(camshots.jpeg_size(out.read_bytes()), (500, 250))


class OnTheDisplay(WithDirectory):
    def test_status_carries_the_current_pictures(self):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        rig = Rig(self.dir)
        rig.take()
        saved = getattr(jarvis, "SHOTS", None)
        jarvis.SHOTS = rig.shots
        try:
            status = hud.build_status(jarvis, cfg, dt.datetime.fromtimestamp(rig.clock.t + 60))
            self.assertEqual([s["camera"] for s in status["shots"]], ["Driveway"])
            late = hud.build_status(jarvis, cfg, dt.datetime.fromtimestamp(rig.clock.t + 1800))
            self.assertEqual(late["shots"], [])
        finally:
            jarvis.SHOTS = saved


class WebHostFiles(unittest.TestCase):
    """hud.shot_uploader: how a picture reaches the web host (ssh replaced by a recorder)."""

    KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
    CFG = {"hud": {"remote": {"enabled": True, "host": "www.example.com", "path": "/var/www/example/jarvis"}}}

    def setUp(self):
        self.sent = []
        patches = [mock.patch.object(hud, "ssh_put", lambda rcfg, name, data: self.sent.append((rcfg["host"], name, data))),
                   mock.patch.dict(os.environ, {"HUD_REMOTE_KEY": self.KEY})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_picture_is_encrypted_with_the_portal_key(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        hud.shot_uploader(self.CFG)("shot-2.enc", jpeg(1600, 900, b"secret scene"))
        ((host, name, data),) = self.sent
        self.assertEqual((host, name), ("www.example.com", "shot-2.enc"))
        self.assertNotIn(b"secret scene", data)
        box = json.loads(data)
        unb64 = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        plain = AESGCM(bytes(range(32))).decrypt(unb64(box["iv"]), unb64(box["ct"]), None)
        self.assertEqual(plain, jpeg(1600, 900, b"secret scene"))

    def test_an_expired_picture_leaves_an_empty_file(self):
        hud.shot_uploader(self.CFG)("shot-0.enc", b"")
        self.assertEqual(self.sent, [("www.example.com", "shot-0.enc", b"")])

    def test_no_uploads_without_a_web_host_or_its_key(self):
        self.assertIsNone(hud.shot_uploader({"hud": {"remote": {"enabled": False, "host": "www.example.com"}}}))
        self.assertIsNone(hud.shot_uploader({"hud": {}}))
        with mock.patch.dict(os.environ, {"HUD_REMOTE_KEY": ""}):
            self.assertIsNone(hud.shot_uploader(self.CFG))

    def test_a_new_picture_pushes_the_status_right_away(self):
        pushed = []
        cfg = dict(jarvis.load_config(ROOT / "config.example.yaml"))
        cfg["hud"] = dict(cfg["hud"], remote=self.CFG["hud"]["remote"])
        with mock.patch.object(hud, "push_remote", lambda rcfg, status, page_hash: pushed.append(sorted(status))):
            asyncio.run(hud.refresh_remote(jarvis, cfg))
            self.assertEqual(len(pushed), 1)
            self.assertIn("shots", pushed[0])
            cfg["hud"] = dict(cfg["hud"], remote={"enabled": False})
            asyncio.run(hud.refresh_remote(jarvis, cfg))
            self.assertEqual(len(pushed), 1)


class PersonAlerts(WithDirectory):
    """End to end through Alerter.run: which alerts get a picture."""

    class Quiet:
        def __init__(self, on):
            self.on = on

        def active(self, now=None):
            return self.on

    def run_events(self, events, quiet=False, rules=None):
        cfg = jarvis.load_config(ROOT / "config.example.yaml")
        cfg["alerts"] = rules or [
            {"name": "person", "kind": "detection", "types": ["person"], "cameras": ["Driveway", "Entry"],
             "cooldown_minutes": 5, "messages": ["Someone at the {camera} camera."]},
            {"name": "movement", "kind": "detection", "types": ["motion"], "messages": ["Movement at {camera}."]},
        ]
        alerter = jarvis.Alerter(cfg)
        rig = Rig(self.dir)

        async def nothing(*a, **k):
            return None
        alerter.prewarm = nothing
        alerter._speak = nothing

        async def scenario():
            task = asyncio.ensure_future(alerter.run())
            while not alerter.ready:
                await asyncio.sleep(0.01)
            for ev in events:
                alerter.submit(ev)
            await asyncio.sleep(0.1)
            task.cancel()

        saved = (jarvis.JOURNAL, jarvis.QUIET, getattr(jarvis, "SHOTS", None))
        jarvis.JOURNAL, jarvis.QUIET, jarvis.SHOTS = None, self.Quiet(quiet), rig.shots
        try:
            asyncio.run(scenario())
        finally:
            jarvis.JOURNAL, jarvis.QUIET, jarvis.SHOTS = saved
        return rig

    def test_a_person_alert_takes_one_picture_of_that_camera(self):
        rig = self.run_events([DRIVEWAY, DRIVEWAY])        # the second is inside the rule's cooldown
        self.assertEqual(rig.asked, ["/unifi/protect/AABBCC000003/snapshot"])
        self.assertEqual(rig.names(), ["Driveway"])

    def test_cameras_and_kinds_without_a_person_alert_get_none(self):
        rig = self.run_events([dict(DRIVEWAY, camera_name="Battery Pad"),       # no rule for this camera
                               dict(DRIVEWAY, types=["motion"])])               # a rule, but not a person
        self.assertEqual(rig.asked, [])

    def test_picture_is_taken_in_quiet_mode_too(self):
        rig = self.run_events([ENTRY], quiet=True)           # nothing is spoken, the picture is silent
        self.assertEqual(rig.names(), ["Entry"])

    def test_a_rule_can_opt_out(self):
        rig = self.run_events([DRIVEWAY], rules=[
            {"name": "person", "kind": "detection", "types": ["person"], "snapshot": False,
             "messages": ["Someone at the {camera} camera."]}])
        self.assertEqual(rig.asked, [])


if __name__ == "__main__":
    unittest.main()
