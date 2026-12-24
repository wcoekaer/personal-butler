"""Camera pictures for person alerts.

When an alert for a person fires, Jarvis asks the camera that saw them for one
still picture and shows it on the wall display and the web portal for a limited
time (hud.camera_shots, 30 minutes by default). After that the picture is
deleted here and emptied on the web host.

The picture comes over the home MQTT broker from the UniFi Protect bridge
(homebridge-unifi-protect): publishing "true" to <camera>/snapshot/set makes it
publish a JPEG data URL on <camera>/snapshot. Other clients (HomeKit) request
pictures on the same topic all the time, at 1280x720 and from a cache that can
be 15 seconds old. So a request listens for a few seconds and keeps the largest
frame: the answer to our own request is at camera resolution.

On the web host the pictures live in a fixed set of files, shot-0.enc to
shot-<keep-1>.enc (encrypted like the rest of the portal), so nothing can pile
up there: a file is overwritten by a newer picture or emptied when its picture
expires, and after a start every file Jarvis can't account for is emptied.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import datetime as dt
import json
import logging
import os
import re
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("jarvis.camshots")

DIR = Path(os.path.expanduser("~/Library/Caches/jarvis/hud-shots"))
NAME = re.compile(r"^(\d{8}-\d{6}-\d{2})\.jpg$")


def norm_mac(mac) -> str:
    return re.sub(r"[^0-9A-Fa-f]", "", str(mac)).upper()


def jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    """(width, height) of a JPEG, or None when `data` isn't one."""
    if not data or data[:2] != b"\xff\xd8":
        return None
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:                                   # padding
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:         # markers without a length
            i += 2
            continue
        if marker == 0xD9:
            return None
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # start of frame
            if i + 9 > n:
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return (width, height) if width and height else None
        i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def decode_snapshot(payload: bytes) -> Optional[bytes]:
    """The JPEG in a snapshot message (a data URL, or the bare image), else None."""
    if payload[:5] == b"data:":
        _, comma, body = payload.partition(b",")
        if not comma:
            return None
        try:
            payload = base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError):
            return None
    return payload if jpeg_size(payload) else None


def pick(images: List[bytes]) -> Optional[bytes]:
    """The largest picture; of equally large ones, the one that arrived last."""
    best, most = None, -1
    for image in images:
        size = jpeg_size(image)
        if size and size[0] * size[1] >= most:
            best, most = image, size[0] * size[1]
    return best


class SnapshotRequest:
    """What one request keeps and when it stops listening: every picture that arrives
    after asking, for `wait_s`; longer (up to `timeout_s`) only while none has arrived.
    early() offers the best one so far after `early_s`, for an alert that is waiting to be spoken."""

    def __init__(self, wait_s: float = 6.0, timeout_s: float = 12.0, early_s: float = 2.0):
        self.wait_s, self.timeout_s = float(wait_s), max(float(timeout_s), float(wait_s))
        self.early_s, self.offered = float(early_s), False
        self.asked_at: Optional[float] = None
        self.images: List[bytes] = []

    def asked(self, now: float) -> None:
        self.asked_at = now

    def message(self, payload: bytes, now: float) -> None:
        if self.asked_at is None or now < self.asked_at:
            return
        image = decode_snapshot(payload)
        if image:
            self.images.append(image)

    def early(self, now: float) -> Optional[bytes]:
        """Once: the best picture so far, after `early_s` or as soon as one is larger than HomeKit's
        (those can be from a cache, so a larger one is the answer to our own request)."""
        if self.offered or not self.images:
            return None
        best = pick(self.images)
        width, height = jpeg_size(best)
        if width * height <= 1280 * 720 and now - self.asked_at < self.early_s:
            return None
        self.offered = True
        return best

    def done(self, now: float) -> bool:
        if self.asked_at is None:
            return False
        waited = now - self.asked_at
        return waited >= self.timeout_s or (bool(self.images) and waited >= self.wait_s)

    def result(self) -> Optional[bytes]:
        return pick(self.images)


def fetch_snapshot(mcfg: dict, topic: str, wait_s: float = 6.0, timeout_s: float = 12.0,
                   early: Optional[Callable[[bytes], None]] = None) -> Optional[bytes]:
    """Ask the bridge for a picture on `topic` and return the JPEG, or None. `early` is
    called once with the best picture so far after about two seconds.
    Blocking (a short-lived connection of its own): call it from a thread."""
    import paho.mqtt.client as mqtt

    req = SnapshotRequest(wait_s, timeout_s)
    subscribed = threading.Event()
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                    client_id="jarvis-shot-%d-%d" % (os.getpid(), int(time.time() * 1000) % 1000000))
    user = mcfg.get("username") or os.environ.get("MQTT_USERNAME")
    if user:
        c.username_pw_set(user, mcfg.get("password") or os.environ.get("MQTT_PASSWORD"))
    if mcfg.get("tls"):
        c.tls_set()
        if mcfg.get("tls_insecure"):
            c.tls_insecure_set(True)

    def on_connect(client, userdata, flags, reason_code, properties):
        if not reason_code.is_failure:
            client.subscribe(topic)

    def on_message(client, userdata, msg):
        if not msg.retain:                                   # a retained picture has no known age
            req.message(msg.payload, time.monotonic())

    c.on_connect, c.on_message = on_connect, on_message
    c.on_subscribe = lambda *a: subscribed.set()
    c.connect(mcfg.get("host") or os.environ["MQTT_HOST"], int(mcfg.get("port", 1883)), keepalive=30)
    c.loop_start()
    try:
        if not subscribed.wait(8):
            return None
        req.asked(time.monotonic())
        c.publish(topic + "/set", "true")
        while not req.done(time.monotonic()):
            time.sleep(0.1)
            first = req.early(time.monotonic()) if early else None
            if first:
                early(first)
        return req.result()
    finally:
        c.disconnect()
        c.loop_stop()


def shrink(image: bytes, path: Path, max_width: int = 1600, quality: int = 55) -> None:
    """Write `image` to `path` as a JPEG at most `max_width` wide (sips, part of macOS)."""
    src = path.with_name(path.name + ".src")
    src.write_bytes(image)
    try:
        cmd = ["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", str(int(quality))]
        size = jpeg_size(image)
        if size is None or size[0] > max_width:
            cmd += ["--resampleWidth", str(int(max_width))]
        subprocess.run(cmd + [str(src), "--out", str(path)], check=True, capture_output=True, timeout=30)
    finally:
        try:
            src.unlink()
        except OSError:
            pass


class CameraShots:
    """The pictures currently on show: taking them, listing them, removing them in time."""

    def __init__(self, cfg: dict, fetch: Optional[Callable] = None, shrink: Optional[Callable] = None,
                 clock: Callable[[], float] = time.time, directory=None, remote: Optional[Callable] = None,
                 changed: Optional[Callable] = None, tracker: Optional[Callable] = None):
        scfg = (cfg.get("hud") or {}).get("camera_shots") or {}
        mcfg = cfg.get("mqtt") or {}
        self.enabled = bool(scfg.get("enabled"))
        self.keep_s = 60 * float(scfg.get("keep_minutes", 30))
        self.keep = max(1, int(scfg.get("keep", 4)))
        self.types = set(scfg.get("types") or ["person"])
        self.cameras = {str(c).lower() for c in scfg.get("cameras") or []}
        self.min_s = float(scfg.get("min_seconds", 60))
        self.topic = scfg.get("topic", "/unifi/protect/{mac}/snapshot")
        self.macs = {str(name).lower(): norm_mac(mac)
                     for mac, name in ((mcfg.get("unifi") or {}).get("camera_macs") or {}).items()}
        wait, width, quality = float(scfg.get("wait_seconds", 6)), int(scfg.get("max_width", 1600)), \
            int(scfg.get("quality", 55))
        self.fetch = fetch or (lambda topic, early=None: fetch_snapshot(mcfg, topic, wait, wait * 2, early))
        self.shrink = shrink or (lambda image, path: globals()["shrink"](image, path, width, quality))
        self.clock = clock
        self.dir = Path(directory) if directory else DIR
        self.remote = remote        # put(name, bytes) on the web host; set by the HUD when it has one
        self.changed = changed      # called after the pictures on show changed
        self.tracker = tracker      # -> UnifiTracker (MAC -> device id, device names) or None
        self.shots: List[dict] = self._load()                 # oldest first
        # Files on the web host: slot -> id of the picture there (None: emptied). A slot that
        # is missing here has unknown content and is written on the next sync.
        self.on_host: Dict[int, Optional[str]] = {}
        # `keep` was lowered since the last run: the files beyond it are emptied too
        self.slots = max([self.keep] + [s["slot"] + 1 for s in self.shots])
        for extra in [s for s in self.shots if s["slot"] >= self.keep]:
            self._remove(extra)
        self.last: Dict[str, float] = {}                      # camera MAC -> when last asked
        self.busy: set = set()
        self.unknown: set = set()
        self.tasks: set = set()

    # --- what gets a picture -----------------------------------------------------
    def wants(self, ev: dict, rule: Optional[dict] = None) -> bool:
        if not self.enabled or ev.get("kind") != "detection":
            return False
        if rule is not None and rule.get("snapshot", True) is False:
            return False
        if not self.types & set(ev.get("types") or []):
            return False
        if self.cameras and str(ev.get("camera_name") or "").lower() not in self.cameras \
                and str(ev.get("camera") or "").lower() not in self.cameras:
            return False
        return True

    def mac_for(self, ev: dict) -> Optional[str]:
        """The camera's MAC (its address on the broker): from mqtt.unifi.camera_macs by name,
        else from what UniFi's own records taught the tracker."""
        name = str(ev.get("camera_name") or "").strip().lower()
        if name and name in self.macs:
            return self.macs[name]
        tracker = self.tracker() if self.tracker else None
        if tracker:
            names = getattr(tracker, "names", None) or {}
            for mac, dev in list((getattr(tracker, "mac_ids", None) or {}).items()):
                if dev == ev.get("camera") or (name and str(names.get(dev, "")).lower() == name):
                    return norm_mac(mac)
        return None

    # --- taking one --------------------------------------------------------------
    def request(self, ev: dict, rule: Optional[dict] = None, look: bool = False) -> Optional[asyncio.Future]:
        """Take a picture in the background (from the event loop). With `look`, returns a future
        with the picture (small, as JPEG bytes) for an alert that is about to be spoken: early,
        before the display gets the best one; None when there is no picture."""
        picture = asyncio.get_running_loop().create_future() if look else None
        task = asyncio.ensure_future(self.capture(ev, rule, picture))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return picture

    async def capture(self, ev: dict, rule: Optional[dict] = None,
                      picture: Optional[asyncio.Future] = None) -> Optional[dict]:
        """Take, keep and publish one picture for this event. Never raises."""
        try:
            return await self._capture(ev, rule, picture)
        except Exception as e:
            log.warning("camera picture failed: %s", e)
            return None
        finally:
            self._offer(picture, None)

    @staticmethod
    def _offer(picture: Optional[asyncio.Future], data: Optional[bytes]) -> None:
        if picture is not None and not picture.done():
            picture.set_result(data)

    def _small(self, image: bytes, mac: str) -> bytes:
        """The picture at the size that is kept, without keeping it."""
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / ("look-%s.jpg" % mac)
        try:
            self.shrink(image, path)
            return path.read_bytes()
        finally:
            path.unlink(missing_ok=True)

    async def _capture(self, ev: dict, rule: Optional[dict], picture: Optional[asyncio.Future]) -> Optional[dict]:
        if not self.wants(ev, rule):
            return None
        camera = ev.get("camera_name") or "Camera"
        mac = self.mac_for(ev)
        if not mac:
            if camera not in self.unknown:
                self.unknown.add(camera)
                log.info("no picture for the %s camera: its MAC isn't known (add it to mqtt.unifi.camera_macs)",
                         camera)
            return None
        now = self.clock()
        if mac in self.busy or now - self.last.get(mac, float("-inf")) < self.min_s:
            return None
        self.busy.add(mac)
        tmp = self.dir / ("incoming-%s.jpg" % mac)
        loop = asyncio.get_running_loop()

        def early(image: bytes) -> None:                      # called in the thread that listens for pictures
            try:
                loop.call_soon_threadsafe(self._offer, picture, self._small(image, mac))
            except Exception as e:
                log.warning("no early picture from the %s camera: %s", camera, e)
        try:
            image = await asyncio.to_thread(self.fetch, self.topic.replace("{mac}", mac),
                                            early if picture is not None else None)
            if not image or not jpeg_size(image):
                log.info("no picture from the %s camera", camera)
                return None
            self.dir.mkdir(parents=True, exist_ok=True)
            try:
                await asyncio.to_thread(self.shrink, image, tmp)
            except Exception as e:
                log.warning("could not resize the picture (%s); keeping it as it came", e)
                tmp.write_bytes(image)
            # from here to the saved index there is no await: two cameras can't get one slot
            self._drop_expired(now)
            while len(self.shots) >= self.keep:
                self._remove(self.shots[0])
            used = {s["slot"] for s in self.shots}
            slot = next(i for i in range(self.keep) if i not in used)
            when = dt.datetime.fromtimestamp(now)
            shot = {"id": "%s-%02d" % (when.strftime("%Y%m%d-%H%M%S"), slot), "slot": slot, "camera": camera,
                    "at": now, "until": now + self.keep_s, "time": when.strftime("%-I:%M %p"),
                    "types": sorted(self.types & set(ev.get("types") or []))}
            tmp.replace(self.dir / (shot["id"] + ".jpg"))
            self._offer(picture, (self.dir / (shot["id"] + ".jpg")).read_bytes())
            self.shots.append(shot)
            self.last[mac] = now
            self._save()
            log.info("camera picture: %s (%d KB)", camera, (self.dir / (shot["id"] + ".jpg")).stat().st_size // 1024)
        finally:
            self.busy.discard(mac)
            try:
                tmp.unlink()
            except OSError:
                pass
        await self._sync()
        await self._changed()
        return shot

    # --- what is on show ---------------------------------------------------------
    def listing(self, now: Optional[float] = None) -> List[dict]:
        """Pictures to show now, newest first."""
        now = self.clock() if now is None else now
        return [dict(s) for s in reversed(self.shots) if s["until"] > now]

    def path(self, name: str) -> Optional[Path]:
        """The file for /shots/<name>, only for a picture that is on show."""
        m = NAME.match(name or "")
        if not m or not any(s["id"] == m.group(1) for s in self.listing()):
            return None
        p = self.dir / name
        return p if p.is_file() else None

    # --- removing them in time ---------------------------------------------------
    async def expire(self, now: Optional[float] = None) -> None:
        """Delete pictures whose time is up, and make the web host match."""
        dropped = self._drop_expired(self.clock() if now is None else now)
        sent = await self._sync()
        if dropped or sent:
            await self._changed()

    async def run(self, every: float = 20.0) -> None:
        if not self.enabled:
            return
        while True:
            try:
                await self.expire()
            except Exception:
                log.exception("camera picture clean-up failed")
            await asyncio.sleep(every)

    def _drop_expired(self, now: float) -> bool:
        gone = [s for s in self.shots if s["until"] <= now]
        for s in gone:
            self._remove(s, save=False)
        if gone:
            self._save()
        return bool(gone)

    def _remove(self, shot: dict, save: bool = True) -> None:
        self.shots.remove(shot)
        try:
            (self.dir / (shot["id"] + ".jpg")).unlink()
        except OSError:
            pass
        if save:
            self._save()

    async def _sync(self) -> bool:
        """Make the web host hold exactly the pictures on show. True when one was uploaded."""
        if not self.remote:
            return False
        now, sent = self.clock(), False
        live = {s["slot"]: s for s in self.shots if s["until"] > now}
        for slot in range(self.slots):
            want = live[slot]["id"] if slot in live else None
            if slot in self.on_host and self.on_host[slot] == want:
                continue
            try:
                data = (self.dir / (want + ".jpg")).read_bytes() if want else b""
                await asyncio.to_thread(self.remote, "shot-%d.enc" % slot, data)
                self.on_host[slot] = want
                sent = sent or bool(want)
            except Exception as e:
                log.warning("camera picture: web host not updated (%s); trying again shortly", e)
        return sent

    async def _changed(self) -> None:
        if not self.changed:
            return
        try:
            result = self.changed()
            if asyncio.iscoroutine(result):
                await result
        except Exception as e:
            log.warning("camera picture: display not refreshed (%s)", e)

    # --- the index on disk (pictures outlive a restart) --------------------------
    def _load(self) -> List[dict]:
        try:
            rows = json.loads((self.dir / "index.json").read_text())
        except (OSError, ValueError):
            rows = []
        shots = [s for s in rows if isinstance(s, dict)
                 and all(k in s for k in ("id", "slot", "camera", "at", "until", "time", "types"))
                 and (self.dir / (str(s["id"]) + ".jpg")).is_file()]
        known = {s["id"] + ".jpg" for s in shots}
        for stray in self.dir.glob("*.jpg") if self.dir.is_dir() else []:
            if stray.name not in known:                      # left by a crash mid-capture
                try:
                    stray.unlink()
                except OSError:
                    pass
        return sorted(shots, key=lambda s: s["at"])

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / "index.tmp"
        tmp.write_text(json.dumps(self.shots))
        tmp.replace(self.dir / "index.json")
