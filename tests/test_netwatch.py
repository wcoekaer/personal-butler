"""The network display's service (netwatch/). All names, addresses and ids are made up."""

import asyncio
import gzip
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from netwatch import hostile, service, unifi
from netwatch.alerts import AlertBook, condition

NOW = 1_800_000_000.0
PAGE = Path(service.__file__).resolve().parent / "page.html"


def mac(n):
    return "02:00:00:00:00:%02x" % n


def device(n, kind, name, up=None, state=1, **more):
    d = {"mac": mac(n), "type": kind, "name": name, "state": state, "model": "X", "version": "7.0.1.100", "num_sta": 1,
         "last_seen": NOW - 100, "uplink": {"uplink_mac": mac(up), "type": "wire", "speed": 1000} if up else {}}
    d.update(more)
    return d


def house(**states):
    """gateway > core > (hall > attic), porch"""
    s = lambda name: states.get(name, 1)
    return [device(1, "udm", "Gateway", **{"system-stats": {"cpu": "12", "mem": "50"}, "last_wan_status": {"WAN": "online", "WAN2": "online"},
                                          "wan1": {"up": True, "latency": 9, "rx_bytes-r": 1000}, "wan2": {"up": True, "latency": 30}}),
            device(2, "usw", "Core", 1, s("Core")), device(3, "usw", "Hall", 2, s("Hall")),
            device(4, "uap", "Attic", 3, s("Attic")), device(5, "uap", "Porch", 2, s("Porch"))]


NETWORKS = [{"purpose": "wan", "wan_networkgroup": "WAN", "name": "Fiber", "wan_failover_priority": 1, "wan_load_balance_weight": 100},
            {"purpose": "wan", "wan_networkgroup": "WAN2", "name": "Cellular", "wan_failover_priority": 2, "wan_load_balance_type": "failover-only"},
            {"purpose": "corporate", "name": "LAN"}]


def watch(devices=None, **cfg):
    w = service.Watch({"assistant_name": "Hearth", "netwatch": cfg}, session=None)
    w.book = AlertBook(None, cfg.get("ignore"))
    w.history = {}
    w.devices = {d["mac"]: d for d in (devices or house())}
    w.networks = NETWORKS
    return w


def titles(book, now):
    return [a["title"] for a in book.view(now)["open"]]


class Alerts(unittest.TestCase):
    def test_opens_after_its_grace_and_closes_with_its_duration(self):
        b, down = AlertBook(None), {"x": condition("crit", "Core offline", grace=40)}
        b.report("devices", down, NOW)
        self.assertEqual((titles(b, NOW), b.view(NOW)["waiting"]), ([], 1), "not yet an alert, but not all clear either")
        b.report("devices", down, NOW + 41)
        self.assertEqual(titles(b, NOW + 41), ["Core offline"])
        self.assertEqual(b.view(NOW)["open"][0]["at"], NOW, "it began when first seen, not when the grace ended")
        b.report("devices", {}, NOW + 100)
        self.assertEqual(titles(b, NOW + 100), ["Core offline"], "one good answer is not yet a repair")
        b.report("devices", {}, NOW + 130)
        self.assertEqual(titles(b, NOW + 130), [])
        past = b.view(NOW + 130)["resolved"][0]
        self.assertEqual((past["at"], past["end"]), (NOW, NOW + 100))

    def test_a_short_blip_never_opens(self):
        b = AlertBook(None)
        b.report("devices", {"x": condition("crit", "Core offline", grace=40)}, NOW)
        b.report("devices", {}, NOW + 20)
        b.report("devices", {"x": condition("crit", "Core offline", grace=40)}, NOW + 45)
        self.assertEqual(titles(b, NOW + 45), [])

    def test_a_long_outage_found_at_the_start_needs_no_grace(self):
        b = AlertBook(None)
        b.report("connect", {"x": condition("warn", "Hall display offline", grace=120, since=NOW - 86400)}, NOW)
        self.assertEqual(titles(b, NOW), ["Hall display offline"])

    def test_flapping_is_one_alert_counted(self):
        b, down = AlertBook(None), {"x": condition("warn", "Porch offline")}
        b.report("d", down, NOW)
        b.report("d", {}, NOW + 10)
        b.report("d", {}, NOW + 40)
        b.report("d", down, NOW + 100)
        a = b.view(NOW + 100)
        self.assertEqual((a["open"][0]["times"], a["open"][0]["at"], a["resolved"]), (2, NOW, []))

    def test_other_sources_are_left_alone(self):
        b = AlertBook(None)
        b.report("talk", {"x": condition("warn", "Desk phone offline")}, NOW)
        b.report("devices", {}, NOW + 1000)
        self.assertEqual(titles(b, NOW + 1000), ["Desk phone offline"])

    def test_three_of_a_kind_become_one_line(self):
        b = AlertBook(None)
        b.report("nvr", {n: condition("warn", n + " offline", group="nvr", many="{n} NVR devices offline") for n in ("A", "B", "C")}, NOW)
        v = b.view(NOW)
        self.assertEqual((len(v["open"]), v["open"][0]["title"], v["open"][0]["detail"], v["counts"]["warn"]), (1, "3 NVR devices offline", "A, B, C", 3))

    def test_old_warnings_step_back_but_old_critical_ones_do_not(self):
        b = AlertBook(None, quiet_days=7)
        b.report("d", {"w": condition("warn", "Spare offline", since=NOW - 30 * 86400), "c": condition("crit", "Core offline", since=NOW - 30 * 86400)}, NOW)
        self.assertEqual({a["title"]: a["level"] for a in b.view(NOW)["open"]}, {"Spare offline": "info", "Core offline": "crit"})

    def test_ignored_titles(self):
        b = AlertBook(None, ignore=["spare*"])
        b.report("d", {"w": condition("warn", "Spare offline")}, NOW)
        self.assertEqual(titles(b, NOW), [])

    def test_open_alerts_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            b = AlertBook(Path(d) / "a.json")
            b.report("d", {"w": condition("warn", "Porch offline")}, NOW)
            b.save()
            again = AlertBook(Path(d) / "a.json")
            again.report("d", {"w": condition("warn", "Porch offline")}, NOW + 900)
            self.assertEqual(again.view(NOW + 900)["open"][0]["at"], NOW)


class Network(unittest.TestCase):
    def test_tree(self):
        tree = {n["name"]: n for n in unifi.nodes(house())}
        self.assertIsNone(tree["Gateway"]["up"])
        self.assertEqual(tree["Attic"]["up"], tree["Hall"]["id"])
        self.assertEqual({n["name"] for n in unifi.behind(list(tree.values()), tree["Core"]["id"])}, {"Hall", "Attic", "Porch"})

    def test_a_dead_switch_is_one_alert_that_names_what_it_cuts_off(self):
        wrong = list(watch(house(Core=0, Hall=0, Attic=0, Porch=0)).wrong_devices(NOW).values())
        self.assertEqual([c["title"] for c in wrong], ["Core offline"])
        self.assertEqual(wrong[0]["level"], "crit")
        self.assertIn("Hall", wrong[0]["detail"])

    def test_outage_starts_at_the_last_contact(self):
        d = house(Porch=0)
        d[4]["disconnected_at"] = NOW - 5 * 86400           # an outage of last week
        self.assertEqual(list(watch(d).wrong_devices(NOW).values())[0]["since"], NOW - 100)

    def test_updating_is_not_an_outage(self):
        self.assertEqual(watch(house(Hall=4)).wrong_devices(NOW), {})

    def test_uplinks(self):
        w = watch()
        self.assertEqual([(u["name"], u["role"]) for u in w.uplinks()], [("Fiber", "active"), ("Cellular", "backup")])
        self.assertEqual(w.wrong_uplinks(NOW), {})
        w.devices[mac(1)]["last_wan_status"] = {"WAN": "offline", "WAN2": "online"}
        self.assertEqual({c["title"]: c["level"] for c in w.wrong_uplinks(NOW).values()}, {"Fiber down": "crit", "Running on the backup uplink": "warn"})
        w.devices[mac(1)]["last_wan_status"] = {"WAN": "online", "WAN2": "offline"}
        self.assertEqual({c["title"]: c["level"] for c in w.wrong_uplinks(NOW).values()}, {"Cellular down": "warn"})
        w.devices[mac(1)]["last_wan_status"] = {"WAN": "offline", "WAN2": "offline"}
        self.assertIn("No internet connection", [c["title"] for c in w.wrong_uplinks(NOW).values()])

    def test_cameras_of_another_console_are_not_this_ones(self):
        p = unifi.protect_summary({"nvr": {}, "cameras": [{"name": "Door", "state": "CONNECTED", "isAdopted": True},
                                                          {"name": "Elsewhere", "state": "DISCONNECTED", "isAdopted": False, "isAdoptedByOther": True}]})
        self.assertEqual([(d["name"], d["ok"]) for d in p["devices"]], [("Door", True)])

    def test_a_silent_source_freezes_its_alerts(self):
        w = watch(house(Porch=0))
        w.sources = {"devices": {"every": 20, "ok_at": NOW, "fails": 0, "error": ""}}
        w.judge(NOW)
        w.judge(NOW + 60)
        self.assertEqual(titles(w.book, NOW + 60), ["Porch offline"])
        w.devices = {}
        w.sources["devices"].update(fails=5, error="timed out")
        w.judge(NOW + 600)
        w.judge(NOW + 700)
        self.assertEqual(sorted(titles(w.book, NOW + 700)), ["Gateway not answering", "Porch offline"])

    def test_only_searches_may_be_posted(self):
        g = unifi.Gateway(None, {})
        for path in ("/proxy/network/api/s/default/cmd/devmgr", "/proxy/network/api/s/default/rest/networkconf"):
            with self.assertRaises(unifi.GatewayError):
                asyncio.run(g.search(path, {}))

    def test_versions(self):
        self.assertTrue(unifi.newer("2.10.0", "2.9.3"))
        self.assertFalse(unifi.newer("2.4.0", "2.4.0"))
        self.assertFalse(unifi.newer("2.4.0", "2.5.0-beta.1"))


def entry(event, at, n=0, **params):
    return {"id": "%s%s%s" % (event, at, n), "event": event, "timestamp": at * 1000, "title_raw": event.title(), "message_raw": "{DEVICE} did something.",
            "parameters": {k: {"name": v} for k, v in params.items()}}


class Log(unittest.TestCase):
    def rows(self, w, *entries):
        w.log_rows = {e["id"]: e for e in entries}

    def test_a_run_of_the_same_event_is_one_line(self):
        out = service.feed([entry("FIRMWARE_UPDATED", NOW - i * 60, i, DEVICE="AP %d" % i) for i in range(9)])
        self.assertEqual([e["text"] for e in out], ["9 devices updated"])

    def test_sign_ins_from_many_addresses(self):
        out = service.feed([entry("ADMIN_ACCESS", NOW - i * 60, i, ADMIN="sam", IP="203.0.113.%d" % (i % 4)) for i in range(12)])
        self.assertEqual([e["text"] for e in out], ["sam opened UniFi Network 12 times, from 4 addresses"])

    def test_no_hardware_addresses_reach_the_page(self):
        out = service.feed([entry("NEW_WIRED_CLIENT_CONNECTED", NOW, CLIENT=mac(77), DEVICE="Hall")])
        self.assertEqual(out[0]["text"], "New device: no name, on Hall")

    def test_unknown_admin_and_bursts(self):
        w = watch()
        w.admins = ["sam"]
        self.rows(w, entry("ADMIN_ACCESS", NOW - 60, ADMIN="sam", IP="203.0.113.1"))
        self.assertEqual(w.wrong_log(NOW), {})
        self.rows(w, entry("ADMIN_ACCESS", NOW - 60, ADMIN="mallory", IP="203.0.113.66"))
        self.assertEqual([(c["level"], c["title"]) for c in w.wrong_log(NOW).values()], [("crit", "New admin signed in: mallory")])
        self.rows(w, *[entry("ADMIN_ACCESS", NOW - i * 100, i, ADMIN="sam", IP="203.0.113.1") for i in range(20)])
        self.assertEqual([c["title"] for c in w.wrong_log(NOW).values()], ["Many sign-ins as sam"])

    def test_power_back_ends_the_battery_alert(self):
        w = watch()
        w.admins = []
        self.rows(w, entry("DEVICE_UPS_BATTERY_POWER", NOW - 600, DEVICE="UPS"))
        self.assertEqual([c["level"] for c in w.wrong_log(NOW).values()], ["crit"])
        self.rows(w, entry("DEVICE_UPS_BATTERY_POWER", NOW - 600, DEVICE="UPS"), entry("DEVICE_UPS_POWER_RESTORED", NOW - 300, DEVICE="UPS"))
        self.assertEqual(w.wrong_log(NOW), {})

    def test_what_the_assistant_may_be_asked_about_is_kept(self):
        import json
        import tempfile
        import time
        from pathlib import Path
        w, now = watch(), time.time()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.json"
            self.rows(w, entry("NEW_WIFI_CLIENT_CONNECTED", now - 60, 1, CLIENT=mac(7), DEVICE="Porch"), entry("ADMIN_ACCESS", now - 60, 2, ADMIN="sam", IP="203.0.113.1"))
            w.remember(path)
            self.rows(w, entry("NETWORK_WAN_FAILED", now - 30, 3, WAN_NAME="Fiber"), entry("NEW_WIFI_CLIENT_CONNECTED", now - 91 * 86400, 4, CLIENT="old", DEVICE="Porch"))
            w.remember(path)
            self.assertEqual([r["text"] for r in json.loads(path.read_text()).values()], ["New device: no name, on Porch", "Fiber went down"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_an_intrusion_stays_on_the_list_for_hours_then_leaves(self):
        w = watch()
        w.admins = []
        self.rows(w, entry("THREAT_BLOCKED", NOW - 3600, DEVICE="Gateway"))
        self.assertEqual(len(w.wrong_log(NOW)), 1)
        self.assertEqual(w.wrong_log(NOW + 12 * 3600), {})


def attempt(i, at, ip="203.0.113.9", cc="CN", port=22, count=1):
    return {"id": "r%d" % i, "time": at * 1000, "direction": "incoming", "protocol": "TCP", "count": count,
            "source": {"ip": ip, "region": cc}, "destination": {"port": port}, "in": {"network_name": "Fiber"}}


class Hostile(unittest.TestCase):
    def test_summary(self):
        a = hostile.Attempts()
        rows = [attempt(1, NOW - 60), attempt(2, NOW - 7200, port=23, count=3), attempt(3, NOW - 3 * 86400, "198.51.100.4", "RU", 443)]
        a.add(rows)
        a.add(rows)                             # the same records again, as every poll brings
        s = json.loads(json.dumps(a.summary(NOW)))
        self.assertEqual((s["hour"], s["day"], s["week"], s["sources"]), (1, 2, 3, 1), "an attempt and its retries count once")
        self.assertEqual(s["countries"], [["CN", 2]])
        self.assertEqual(s["aims"], [["SSH", 1], ["Telnet", 1]])
        self.assertEqual((len(s["hourly"]), sum(s["hourly"])), (24, 2))
        self.assertEqual(s["top"][0]["ip"], "203.0.113.9")

    def test_old_records_are_dropped(self):
        a = hostile.Attempts()
        a.add([attempt(1, NOW - 8 * 86400), attempt(2, NOW)])
        a.forget(NOW)
        self.assertEqual(len(a.rows), 1)

    def test_home_devices_answering_the_gateways_own_discovery_are_not_counted(self):
        def refused(name, port, protocol="UDP", **more):
            return dict({"protocol": protocol, "count": 1, "source": {"client_name": name, "ip": "192.0.2.9", "port": port}}, **more)
        out = hostile.inside([refused("Hall display", 5353)] * 40 + [refused("TV", 1900)] * 5 + [refused("Hall display", None, "ICMP")] * 9
                             + [refused("Old camera ", 50001, "TCP")] * 3 + [refused("Plug", 50002, "TCP", count=2)])
        self.assertEqual(out, {"n": 4, "chatter": 54, "top": [["Old camera", 3], ["Plug", 1]]})

    def test_a_surge_is_measured_against_a_normal_hour(self):
        w = watch()
        w.attempts.add([attempt(i, NOW - 30 - i) for i in range(90)])
        self.assertEqual(w.wrong_attempts(NOW), {}, "under the minimum")
        w.attempts.add([attempt(1000 + i, NOW - 30 - i) for i in range(60)])
        self.assertEqual([c["title"] for c in w.wrong_attempts(NOW).values()], ["Surge of connection attempts"])


class Snapshot(unittest.TestCase):
    def test_holds_no_hardware_addresses_or_secrets(self):
        d = house()
        d[1].update(x_authkey="hush-hush", x_ssh_password="hush-hush", serial="HUSH")
        w = watch(d)
        w.sample()
        text = json.dumps(w.status(NOW))
        self.assertNotRegex(text.lower(), r"([0-9a-f]{2}:){5}[0-9a-f]{2}")
        self.assertNotIn("hush", text.lower())

    def test_works_before_anything_has_answered(self):
        w = watch()
        w.devices, w.networks = {}, []
        s = w.status(NOW)
        self.assertEqual((s["nodes"], s["wans"], s["alerts"]["open"]), ([], [], []))

    def test_remote_snapshot_opens_with_the_key_and_tells_when_it_is_read(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            self.skipTest("cryptography is not installed")
        import base64
        key = base64.urlsafe_b64encode(bytes(32)).decode().rstrip("=")
        sent, r = {}, service.Remote({"host": "web.example.com", "path": "/srv/www/net/"}, key)

        async def put(name, data):
            sent[name] = data
            return "200 100\n" if name == "status.enc" else ""
        with mock.patch.object(r, "put", put):
            asyncio.run(r.push({"v": 1, "name": "Hall"}))
        self.assertEqual(sorted(sent), ["index.html", "status.enc", "version.txt"])
        box = json.loads(sent["status.enc"])
        un = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        self.assertEqual(json.loads(gzip.decompress(AESGCM(bytes(32)).decrypt(un(box["iv"]), un(box["ct"]), None))), {"v": 1, "name": "Hall"})
        self.assertLess(time.time() - r.read_at, 5, "read after it was written: someone is watching")


class Page(unittest.TestCase):
    def test_every_element_the_script_uses_exists(self):
        html = PAGE.read_text()
        ids = set(re.findall(r'\bid="([\w-]+)"', html))
        used = set(re.findall(r'(?:\$|hoverable)\("([\w-]+)"', html))
        self.assertGreater(len(used), 20)
        self.assertEqual(used - ids, set())

    def test_names_no_one(self):
        """The page is public to whoever has the address; only the encrypted snapshot may name the house."""
        html = PAGE.read_text()
        self.assertNotRegex(html, r"192\.168\.|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
        self.assertIn("<!--SOURCE-->", html)


if __name__ == "__main__":
    unittest.main()
