"""The Lutron lights, against a pretend main repeater on this machine."""
import asyncio
import datetime as dt
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import desk
import feeds
import hud
import lutron

ROOT = Path(__file__).resolve().parent.parent
LAYOUT = """<Project><Areas><Area Name="House"><Areas>
<Area Name="Kitchen"><Outputs><Output Name="Recessed" IntegrationID="2" OutputType="AUTO_DETECT"/>
  <Output Name="Pendant" IntegrationID="3" OutputType="ELV"/></Outputs>
  <DeviceGroups><DeviceGroup Name="By the door"><Devices><Device Name="Keypad" IntegrationID="20" DeviceType="SEETOUCH_KEYPAD"/>
    <Device Name="Repeater" IntegrationID="1" DeviceType="MAIN_REPEATER"/></Devices></DeviceGroup></DeviceGroups></Area>
<Area Name="Garage"><Outputs><Output Name="ceiling" IntegrationID="4" OutputType="NON_DIM"/>
  <Output Name="Garage Door" IntegrationID="5" OutputType="CCO_PULSED"/>
  <Output Name="Spare" IntegrationID="6" OutputType="CCO_PULSED"/></Outputs></Area>
<Area Name="Shed"><Outputs><Output Name="Charger 1" IntegrationID="7" OutputType="NON_DIM"/></Outputs></Area>
</Areas></Area></Areas></Project>"""
CFG = {"host": "127.0.0.1", "poll_seconds": 60, "ignore": ["Shed/Charger*"],
       "left_on": {"areas": ["Garage", "* Porch"], "hours": 5, "from": "20:45", "to": "21:30"}}


class Repeater:
    """Speaks the little of the protocol that is used. `heard` keeps every line it was sent."""

    def __init__(self):
        self.levels = {2: 0.0, 3: 0.0, 4: 0.0, 5: 0.0, 6: 0.0, 7: 100.0}
        self.heard, self.writers, self.silent, self.refuse_pulse = [], [], set(), False

    async def start(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def serve(self, reader, writer):
        try:
            writer.write(b"login: ")
            user = (await reader.readline()).strip()
            writer.write(b"password: ")
            if (user, (await reader.readline()).strip()) != (b"someone", b"secret"):
                writer.write(b"\r\nbad login\r\nlogin: ")
                await reader.read()
                return
            writer.write(b"\r\nGNET> \0")
            self.writers.append(writer)
            while True:
                line = (await reader.readline()).decode().strip()
                if not line:
                    return
                self.heard.append(line)
                m = re.match(r"\?OUTPUT,(\d+),1$", line)
                if m and int(m[1]) not in self.silent:
                    writer.write(b"~OUTPUT,%d,1,%.2f\r\n" % (int(m[1]), self.levels[int(m[1])]))
                elif line.startswith("#OUTPUT") and self.refuse_pulse:
                    writer.write(b"~ERROR,2\r\n")
                writer.write(b"GNET> ")
        except ConnectionError:
            pass
        finally:
            writer.close()

    def tell(self, output, level):
        """A light changed on the wall."""
        self.levels[output] = level
        self.writers[-1].write(b"~OUTPUT,%d,1,%.2f\r\nGNET> " % (output, level))

    def drop(self):
        self.writers.pop().close()

    async def stop(self):
        self.server.close()
        for w in self.writers:
            w.close()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(feeds, "STATE_DIR", Path(tmp.name)),
                  mock.patch.dict(os.environ, {"LUTRON_USERNAME": "someone", "LUTRON_PASSWORD": "secret"}),
                  mock.patch.object(lutron, "ANSWER_S", .3), mock.patch.object(lutron, "REFUSAL_S", .1)):
            p.start()
            self.addCleanup(p.stop)
        self.repeater = Repeater()
        self.feed = lutron.LutronLights(dict(CFG, port=await self.repeater.start()), (0.0, 0.0))
        self.feed.fetch_layout = mock.AsyncMock(return_value=LAYOUT)

    async def asyncTearDown(self):
        await self.feed.close()
        await self.repeater.stop()

    async def poll(self):
        await self.feed.poll(None)
        self.feed.ok_at = dt.datetime.now()

    async def until(self, what):
        for _ in range(100):
            if what():
                return
            await asyncio.sleep(.01)
        self.fail("it did not happen")


class Reading(Base):
    async def test_which_lights_are_on(self):
        self.repeater.levels.update({2: 80.0, 4: 100.0})
        await self.poll()
        self.assertEqual([(x["room"], x["name"], x["level"]) for x in self.feed.on()],
                         [("Garage", "ceiling", 100), ("Kitchen", "Recessed", 80)])
        self.assertEqual(self.feed.status(dt.datetime.now()), {"total": 3, "known": True, "on": [
            {"room": "Garage", "lights": ["ceiling"]}, {"room": "Kitchen", "lights": ["Recessed 80%"]}]})

    async def test_relays_and_ignored_outputs_are_not_lights(self):
        await self.poll()
        self.assertEqual(self.feed.on(), [])                              # the inverter switch is on
        self.assertFalse([x for x in self.repeater.heard if re.match(r"\?OUTPUT,[567],", x)])

    async def test_reading_sends_no_order_to_any_output(self):
        await self.poll()
        self.assertFalse([x for x in self.repeater.heard if x.startswith("#") and not x.startswith("#MONITORING")])

    async def test_a_change_on_the_wall_arrives_by_itself(self):
        await self.poll()
        self.repeater.tell(3, 55.0)
        await self.until(self.feed.on)
        since = self.feed.on()[0]["since"]
        self.repeater.tell(3, 20.0)
        await self.until(lambda: self.feed.on()[0]["level"] == 20)
        self.assertEqual(self.feed.on()[0]["since"], since)               # dimmed, not switched on again
        self.repeater.tell(3, 0.0)
        await self.until(lambda: not self.feed.on())

    async def test_a_lost_connection_is_opened_again(self):
        await self.poll()
        self.repeater.drop()
        await self.until(lambda: not self.feed.link.up)
        self.repeater.levels[2] = 100.0
        await self.poll()
        self.assertEqual(len(self.feed.on()), 1)

    async def test_no_answer_is_a_failed_poll(self):
        self.repeater.silent.add(3)
        with self.assertRaises(Exception):
            await self.feed.poll(None)
        self.repeater.silent.clear()
        await self.poll()

    async def test_a_wrong_password_is_said_plainly_and_never_shown(self):
        with mock.patch.dict(os.environ, {"LUTRON_PASSWORD": "wrong-one"}):
            with self.assertRaises(RuntimeError) as e:
                await self.feed.poll(None)
        self.assertIn("sign-in refused", str(e.exception))
        self.assertNotIn("wrong-one", str(e.exception))

    async def test_a_layout_that_can_not_be_renewed_keeps_the_old_one(self):
        await self.poll()
        self.feed.state["layout_at"] -= 2 * 86400
        self.feed.fetch_layout = mock.AsyncMock(side_effect=asyncio.TimeoutError)
        with self.assertLogs("jarvis", "WARNING"):
            await self.poll()
        await self.poll()
        self.assertEqual(self.feed.fetch_layout.await_count, 1)           # and it is not asked for again at every poll
        self.assertEqual(self.feed.status(dt.datetime.now())["total"], 3)

    async def test_old_readings_are_unknown_not_off(self):
        await self.poll()
        later = dt.datetime.now() + dt.timedelta(minutes=10)
        self.assertEqual(self.feed.status(later), {"total": 3, "known": False, "on": []})


class LeftOn(Base):
    async def line(self, clock, hours_on, output=4):
        self.repeater.levels[output] = 100.0
        await self.poll()
        now = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(clock))
        self.feed.ok_at = now
        self.feed.state["levels"][str(output)]["since"] = (now - dt.timedelta(hours=hours_on)).isoformat()
        return self.feed.lines(now)

    async def test_a_garage_light_on_since_the_afternoon(self):
        lines = await self.line("21:00", 7)
        self.assertEqual(len(lines), 1)
        self.assertIn("Garage ceiling (since 2 PM)", lines[0])

    async def test_nothing_for_evening_lights_indoor_lights_or_other_hours(self):
        self.assertEqual(await self.line("21:00", 4), [])
        self.assertEqual(await self.line("21:00", 7, output=2), [])       # 4 h garage light still on
        self.assertEqual(await self.line("15:00", 7), [])


class Pulse(Base):
    async def test_only_the_named_relay(self):
        await self.poll()
        await self.feed.pulse("Garage/Garage Door")
        self.assertEqual([x for x in self.repeater.heard if x.startswith("#OUTPUT")], ["#OUTPUT,5,1,1"])

    async def test_never_a_light_or_something_unknown(self):
        await self.poll()
        for name in ("Kitchen/Pendant", "Shed/Charger 1", "Garage/*", "Garage", "", "Attic/Door"):
            with self.assertRaises(RuntimeError, msg=name):
                await self.feed.pulse(name)
        self.assertFalse([x for x in self.repeater.heard if x.startswith("#OUTPUT")])

    async def test_not_without_a_connection(self):
        await self.poll()
        self.repeater.drop()
        await self.until(lambda: not self.feed.link.up)
        with self.assertRaises(RuntimeError):
            await self.feed.pulse("Garage/Garage Door")

    async def test_a_refusal_is_an_error(self):
        await self.poll()
        self.repeater.refuse_pulse = True
        with self.assertRaises(RuntimeError):
            await self.feed.pulse("Garage/Garage Door")

    def test_two_places_in_the_code_move_anything(self):
        """put() for the lights that are allowed, pulse() for the garage button. A third one needs a good reason."""
        self.assertEqual(len(re.findall(r"#OUTPUT|#DEVICE|#SHADEGRP|#HVAC|#AREA|#SYSVAR|#INTEGRATIONID", (ROOT / "lutron.py").read_text())), 2)


class Switching(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.feed.cfg["may_switch"] = ["Kitchen/Recessed", "Kitchen/Pendant", "Garage/ceiling", "Garage/Garage Door", "Garage/Spare", "Shed/Charger 1"]
        await self.poll()
        self.repeater.heard.clear()

    async def test_a_light_that_is_allowed(self):
        self.assertEqual(await self.feed.put("Kitchen/Recessed", 60), 60)
        self.assertEqual(self.repeater.heard, ["#OUTPUT,2,1,60.00"])
        self.assertEqual(await self.feed.put("Kitchen/Recessed", 900), 100)

    async def test_garage_relays_inverters_and_chargers_never(self):
        for ignore in (["Shed/Charger*"], []):                                    # also when the settings forget to leave it out
            self.feed.cfg["ignore"] = ignore
            for name in ("Garage/ceiling", "Garage/Garage Door", "Garage/Spare", "Shed/Charger 1"):
                with self.assertRaises(RuntimeError, msg=name):
                    await self.feed.put(name, 100)
        self.assertEqual(self.repeater.heard, [])

    async def test_a_light_nobody_allowed_or_that_does_not_exist(self):
        self.feed.cfg["may_switch"] = ["Kitchen/Pendant", "Attic/Lamp"]
        for name in ("Kitchen/Recessed", "Attic/Lamp", "Kitchen/*"):
            with self.assertRaises(RuntimeError):
                await self.feed.put(name, 100)
        self.assertEqual(self.repeater.heard, [])

    async def test_names_and_kinds_that_are_never_switched(self):
        for name in ("Basement/Inverter P1", "Basement/Charger Wall", "Garage/RFplug1", "Hall/Outlet", "Garage/Sconces"):
            self.assertTrue(lutron.NEVER.search(name), name)
        self.assertFalse(lutron.NEVER.search("Bedroom Hallway/Step Lights"))
        for kind in ("CCO_PULSED", "CCO_MAINTAINED", "SYSTEM_SHADE", "CEILING_FAN_TYPE", "MOTOR"):
            self.assertTrue(lutron.NOT_A_LIGHT.search(kind), kind)

    async def test_a_button_on_the_wall_is_heard(self):
        rooms = []
        self.feed.on_press.append(rooms.append)
        for line in ("~DEVICE,20,4,3", "~DEVICE,20,4,4", "~DEVICE,1,4,3", "~DEVICE,20,84,9,1"):      # pressed, released, the repeater itself, a lamp in the button
            self.feed.heard(line)
        self.assertEqual(rooms, ["Kitchen"])


class Shown(unittest.TestCase):
    def test_a_question_about_the_lights(self):
        on = {"total": 40, "known": True, "on": [{"room": "Kitchen", "lights": ["Recessed 80%", "Pendant"]}]}
        self.assertIn("lights on: Kitchen (Recessed 80%, Pendant)", desk.state_text({"lights": on}))
        self.assertIn("lights on: none", desk.state_text({"lights": {"total": 40, "known": True, "on": []}}))
        self.assertIn("lights: unknown", desk.state_text({"lights": {"total": 40, "known": False, "on": []}}))
        self.assertNotIn("lights", desk.state_text({}))

    def test_the_display_gets_them(self):
        import types
        j = types.SimpleNamespace(FEEDS={"lutron": types.SimpleNamespace(status=lambda now: {"total": 1, "known": True, "on": []})}, MQTT=None)
        self.assertEqual(hud.lights(j, dt.datetime.now())["total"], 1)
        self.assertEqual(hud.lights(types.SimpleNamespace(FEEDS={}), dt.datetime.now()), {})
        self.assertIn("s.lights", (ROOT / "hud" / "index.html").read_text())

    def test_it_runs_only_when_set_up(self):
        base = {"home": {"lat": 0, "lng": 0}}
        with mock.patch.dict(os.environ, {"LUTRON_USERNAME": "a", "LUTRON_PASSWORD": "b"}):
            self.assertNotIn("lutron", feeds.build_feeds({"feeds": base}))
            self.assertIn("lutron", feeds.build_feeds({"feeds": dict(base, lutron={"host": "192.168.1.30"})}))
        with mock.patch.dict(os.environ):
            os.environ.pop("LUTRON_USERNAME", None)
            self.assertNotIn("lutron", feeds.build_feeds({"feeds": dict(base, lutron={"host": "192.168.1.30"})}))


if __name__ == "__main__":
    unittest.main()
