#!/usr/bin/env python3
"""Keep the JarvisHome HomeKit -> MQTT bridge alive (Python 3.9+).

Runs as the LaunchAgent com.jarvis.homekit-watchdog (`./install.sh homekit-watchdog`,
also installed by `./install.sh homekit-bridge`). The bridge publishes a retained
heartbeat to homekit/bridge/heartbeat every minute. This restarts the bridge app when

  - its process is gone and launchd has not brought it back,
  - the heartbeat stops (the app hung, or its MQTT connection is stuck), or
  - no HomeKit change notification has reached it for --stall-hours (HomeKit can stop
    delivering notifications after a Home configuration sync; a fresh start subscribes
    to every characteristic again).

A bridge build without the heartbeat is judged by its 30-minute snapshot instead
(nothing at all on homekit/# for --quiet-minutes).

It never judges while its own broker connection is down or newer than the heartbeat
window (a broker outage is not a bridge fault), gives a restarted bridge
--grace-minutes to come up, and restarts at most --max-per-hour times an hour.
Restarts are logged and published (retained) to jarvis/homekit-watchdog.
"""

import argparse
import datetime as dt
import json
import logging
import os
import signal
import subprocess
import threading
import time
from typing import Dict, List, Optional

HEARTBEAT_TOPIC = "homekit/bridge/heartbeat"
STATUS_TOPIC = "jarvis/homekit-watchdog"  # outside homekit/#, so it never counts as bridge traffic

log = logging.getLogger("homekit-watchdog")


def load_env(path: str) -> Dict[str, str]:
    env = {}  # type: Dict[str, str]
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip().strip("\"'")
    except OSError as e:
        log.error("cannot read %s: %s", path, e)
    return env


def parse_ts(value) -> Optional[float]:
    """ISO 8601 (the bridge writes 2026-01-01T12:00:00Z) to epoch seconds."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class State:
    """What the watchdog has seen. Fed from the MQTT thread, read by the check loop."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.connected_since = None  # type: Optional[float]
        self.heartbeat = None  # type: Optional[dict]
        self.heartbeat_at = None  # type: Optional[float]   # its "ts"
        self.bridge_msg_at = None  # type: Optional[float]  # newest "ts" of anything on homekit/#
        self.missing_since = None  # type: Optional[float]  # bridge process not running since
        self.restarts = []  # type: List[float]

    def on_message(self, topic: str, payload: bytes) -> None:
        if not payload:
            return
        try:
            body = json.loads(payload.decode("utf-8", "replace"))
        except ValueError:
            return
        if not isinstance(body, dict):
            return
        ts = parse_ts(body.get("ts"))
        with self.lock:
            if ts is not None and (self.bridge_msg_at is None or ts > self.bridge_msg_at):
                self.bridge_msg_at = ts
            if topic == HEARTBEAT_TOPIC and ts is not None:
                if self.heartbeat_at is None or ts >= self.heartbeat_at:
                    if self.heartbeat and self.heartbeat.get("started_at") != body.get("started_at"):
                        log.info("bridge started %s (pid %s): %s accessories, %s values watched",
                                 body.get("started_at"), body.get("pid"), body.get("accessories"), body.get("watched"))
                    elif not self.heartbeat:
                        log.info("heartbeat seen: bridge started %s (pid %s), %s notifications, last %s",
                                 body.get("started_at"), body.get("pid"), body.get("notifications"),
                                 body.get("last_notification_at") or "none")
                    self.heartbeat, self.heartbeat_at = body, ts


def decide(st: State, now: float, running: bool, cfg: argparse.Namespace) -> Optional[str]:
    """Why the bridge should be restarted now, or None. Pure apart from reading st."""
    if st.restarts and now - st.restarts[-1] < cfg.grace_minutes * 60:
        return None  # a fresh start needs time to come up and publish
    if len([t for t in st.restarts if now - t < 3600]) >= cfg.max_per_hour:
        return None  # backing off; the log already says why
    if not running:
        if st.missing_since is not None and now - st.missing_since >= cfg.missing_minutes * 60:
            return "process not running for %.0f min" % ((now - st.missing_since) / 60)
        return None
    if st.connected_since is None or now - st.connected_since < cfg.heartbeat_minutes * 60:
        return None  # cannot judge the bridge without a settled broker connection of our own
    if st.heartbeat_at is not None:
        age = now - st.heartbeat_at
        if age >= cfg.heartbeat_minutes * 60:
            return "no heartbeat for %.0f min" % (age / 60)
        hb = st.heartbeat or {}
        started = parse_ts(hb.get("started_at"))
        last = parse_ts(hb.get("last_notification_at")) or started
        stall = cfg.stall_hours * 3600
        if cfg.stall_hours > 0 and started is not None and now - started >= stall and now - last >= stall:
            return "no HomeKit notification for %.1f h" % ((now - last) / 3600)
        return None
    # A bridge build without the heartbeat: judge it by its 30-minute snapshot.
    since = st.bridge_msg_at if st.bridge_msg_at is not None else st.connected_since
    if now - since >= cfg.quiet_minutes * 60:
        return "nothing published on homekit/# for %.0f min" % ((now - since) / 60)
    return None


def bridge_pids(app_name: str) -> List[int]:
    out = subprocess.run(["/usr/bin/pgrep", "-x", app_name], capture_output=True, text=True).stdout
    return [int(p) for p in out.split() if p.isdigit()]


def restart_bridge(cfg: argparse.Namespace) -> str:
    """Quit the app; launchd (KeepAlive) relaunches it. Returns how it went."""
    target = "gui/%d/%s" % (os.getuid(), cfg.label)
    old = bridge_pids(cfg.app_name)
    if not old:
        subprocess.run(["/bin/launchctl", "kickstart", target], capture_output=True)
        return "not running; kickstarted %s" % target
    # The job runs `open -W JarvisHome.app`; killing `open` would leave the app running,
    # so quit the app itself and let `open -W` exit.
    for pid in old:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + 15
    while time.time() < deadline and set(old) & set(bridge_pids(cfg.app_name)):
        time.sleep(1)
    for pid in set(old) & set(bridge_pids(cfg.app_name)):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    deadline = time.time() + 90
    while time.time() < deadline:
        new = [p for p in bridge_pids(cfg.app_name) if p not in old]
        if new:
            return "pid %s -> %s" % (",".join(map(str, old)), ",".join(map(str, new)))
        time.sleep(3)
    subprocess.run(["/bin/launchctl", "kickstart", "-k", target], capture_output=True)
    return "pid %s quit, no relaunch within 90 s; kickstarted %s" % (",".join(map(str, old)), target)


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--env", default=os.path.join(os.path.dirname(here), ".env"),
                    help="Jarvis .env with MQTT_HOST, MQTT_PORT, MQTT_USERNAME, MQTT_PASSWORD")
    ap.add_argument("--label", default="com.jarvis.homekit", help="the bridge's LaunchAgent label")
    ap.add_argument("--app-name", default="JarvisHome", help="the bridge's process name")
    ap.add_argument("--heartbeat-minutes", type=float, default=5)
    ap.add_argument("--stall-hours", type=float, default=6, help="0 turns the notification check off")
    ap.add_argument("--quiet-minutes", type=float, default=40, help="for bridge builds without the heartbeat")
    ap.add_argument("--missing-minutes", type=float, default=2)
    ap.add_argument("--grace-minutes", type=float, default=10)
    ap.add_argument("--max-per-hour", type=int, default=3)
    ap.add_argument("--check-seconds", type=float, default=30)
    ap.add_argument("--dry-run", action="store_true", help="log what it would do, restart nothing")
    cfg = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    import paho.mqtt.client as mqtt  # after argparse, so --help works without the venv

    env = load_env(cfg.env)
    st = State()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="jarvis-homekit-watchdog-%d" % os.getpid())
    if env.get("MQTT_USERNAME"):
        client.username_pw_set(env["MQTT_USERNAME"], env.get("MQTT_PASSWORD"))

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("MQTT connect failed: %s", reason_code)
            return
        with st.lock:
            st.connected_since = time.time()
        log.info("MQTT connected to %s", env.get("MQTT_HOST"))
        c.subscribe("homekit/#")

    def on_disconnect(c, userdata, flags, reason_code, properties):
        with st.lock:
            st.connected_since = None
        log.warning("MQTT disconnected: %s", reason_code)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = lambda c, u, m: st.on_message(m.topic, m.payload)
    client.reconnect_delay_set(1, 60)
    client.connect_async(env.get("MQTT_HOST", "localhost"), int(env.get("MQTT_PORT") or 1883), 60)
    client.loop_start()
    log.info("watching %s: heartbeat %g min, notification stall %g h%s", cfg.label,
             cfg.heartbeat_minutes, cfg.stall_hours, " (dry run)" if cfg.dry_run else "")

    backing_off = False
    while True:
        time.sleep(cfg.check_seconds)
        now = time.time()
        running = bool(bridge_pids(cfg.app_name))
        with st.lock:
            st.missing_since = None if running else (st.missing_since or now)
            reason = decide(st, now, running, cfg)
            recent = len([t for t in st.restarts if now - t < 3600])
        if recent >= cfg.max_per_hour and not backing_off:
            log.error("%d restarts in the last hour; backing off (see the bridge's own log)", recent)
        backing_off = recent >= cfg.max_per_hour
        if not reason:
            continue
        if cfg.dry_run:
            log.warning("would restart the bridge: %s", reason)
            with st.lock:
                st.restarts.append(now)  # so the dry run spaces its reports like real restarts
            continue
        log.warning("restarting the bridge: %s", reason)
        with st.lock:
            st.restarts.append(now)
        outcome = restart_bridge(cfg)
        log.warning("restart: %s", outcome)
        with st.lock:
            st.restarts = [t for t in st.restarts if now - t < 86400]
            count = len(st.restarts)
        client.publish(STATUS_TOPIC, json.dumps({
            "ts": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "reason": reason, "outcome": outcome, "restarts_24h": count}), retain=True)


if __name__ == "__main__":
    main()
