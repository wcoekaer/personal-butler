"""What a camera saw, and that license plates stay in the house (sight.py, helpers/look)."""
import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sight
from test_desk import Base as DeskBase
from test_presence import Kept

CFG = {"sight": {"enabled": True, "cameras": ["Gate", "Meadow"], "car_cameras": ["Gate"], "min_seconds": 90, "max_per_hour": 3, "car_wait_seconds": [0, 0], "second_look_seconds": 0}}
PLATE = "7ABC123"


def answer(**more):
    return json.dumps(dict({"people": 0, "who": "", "vehicles": [], "animals": [], "text": "An empty driveway."}, **more))


def seen(types=("person",), camera="Gate", **more):
    return dict({"kind": "detection", "camera": "c1", "camera_name": camera, "types": list(types)}, **more)


def record(plate=PLATE, more=(), kind="vehicle"):
    return {"metadata": {"detectedThumbnails": [{"type": kind, "name": plate, "attributes": {"color": {"val": "white"}, "vehicleType": {"val": "van"},
                                                                                            "namesTopK": list(more)}}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.now, self.kept, self.events, self.sent, self.reply = 1_800_000_000.0, Kept(), [], [], answer()
        self.found, self.record = {"companies": [], "people": 0}, record()

        async def picture(ev):
            return b"the picture itself"

        async def event(eid):
            return self.record

        def ask(prompt, jpeg):
            self.sent.append((prompt, jpeg))
            return self.reply

        def looker(image, vehicle):
            if self.found is None:
                raise subprocess.CalledProcessError(3, "look")
            return self.found, b"the copy without plates"
        self.sight = sight.Sight(CFG, self.kept, picture, ask, self.events.append, event, looker, lambda: self.now)

    def notice(self, ev):
        async def run():
            task = self.sight.notice(ev)
            while self.sight.tasks:                        # one look can start another
                await asyncio.gather(*list(self.sight.tasks))
                await asyncio.sleep(0)
            return task.result() if task else None
        return asyncio.run(run())

    def kinds(self):
        return [e["kind"] for e in self.events]


class Seeing(Base):
    def test_a_delivery(self):
        self.reply = answer(people=1, who="UPS driver with two boxes", vehicles=[{"kind": "truck", "color": "Brown", "company": "UPS"}],
                            text="A UPS driver carries two boxes to the garage.")
        found = self.notice(seen())
        self.assertEqual((found["company"], self.kinds()), ("UPS", ["sighting", "delivery"]))
        self.assertEqual(self.events[1]["device"], "delivery:UPS")                # one truck on two cameras is one delivery
        self.assertEqual(self.events[0]["text"], "Gate camera: A UPS driver carries two boxes to the garage.")

    def test_a_word_that_looks_like_a_company(self):
        self.reply = answer(people=1, who="somebody with groups of boxes, upset", text="Somebody at the gate.")
        self.assertEqual(self.notice(seen())["company"], "")

    def test_wild_animals_and_pets(self):
        for animal, kinds in (("deer", ["sighting", "wildlife"]), ("dog", ["sighting"]), ("animal", ["sighting"]), ("mountain lion", ["sighting", "predator"])):
            self.events.clear()
            self.now += 7200
            self.reply = answer(animals=[animal], text="There is something in the grass.")
            self.notice(seen(["animal"], "Meadow"))
            self.assertEqual(self.kinds(), kinds, animal)

    def test_a_camera_nobody_named(self):
        self.assertIsNone(self.notice(seen(camera="Bedroom")))
        self.assertEqual(self.sent, [])

    def test_a_picture_with_a_car_in_it_is_always_the_smallest(self):
        asked, plain = [], self.sight.looker
        self.sight.looker = lambda image, vehicle: asked.append(vehicle) or plain(image, vehicle)
        for kind, cars in (("person", set()), ("vehicle", set()), ("person", {"gate"})):
            self.now += 100
            self.sight.cars_in_view = cars
            self.notice(seen(types=(kind,)))
        self.assertEqual(asked, [False, True, True])

    def test_not_all_the_time(self):
        for _ in range(3):
            self.notice(seen())
        self.assertEqual(len(self.sent), 1)                                        # one camera, once in 90 seconds
        for _ in range(5):
            self.now += 100
            self.notice(seen())
        self.assertEqual(len(self.sent), 3)                                        # and three times an hour
        self.assertEqual(len(self.kept.get(sight.COUNT)), 3)                        # also after a restart

    def test_an_answer_that_can_not_be_read(self):
        for bad in ("", "no idea", "[]", '{"text": ""}'):
            self.now += 7200
            self.reply = bad
            with self.assertLogs("jarvis.sight", "WARNING"):
                self.assertIsNone(self.notice(seen()))
        self.assertEqual(self.events, [])


class Plates(Base):
    def test_only_the_copy_is_sent(self):
        self.notice(seen(["vehicle"]))
        self.assertEqual([jpeg for _, jpeg in self.sent], [b"the copy without plates"])

    def test_without_a_copy_nothing_is_sent(self):
        self.found = None
        with self.assertLogs("jarvis.sight", "WARNING"):
            self.assertIsNone(self.notice(seen()))
        self.assertEqual((self.sent, self.events), ([], []))

    def test_a_plate_in_the_answer_is_taken_out(self):
        self.reply = answer(text="A white van with plate %s." % PLATE, vehicles=[{"kind": "van", "color": "white", "company": PLATE}])
        self.notice(seen(["vehicle"]))
        self.assertNotIn(PLATE, json.dumps(self.events) + json.dumps(self.kept.d))
        self.assertEqual(sight.scrub("Two boxes for number 12, a 4x4 and 3 dogs"), "Two boxes for number 12, a 4x4 and 3 dogs")

    def test_a_car_that_was_never_here(self):
        ev = seen(["vehicle"], event_id="abcdef123456")
        self.notice(ev)
        self.assertEqual([e["text"] for e in self.events if e["kind"] == "unknown_car"], ["a white van that was never here before (Gate camera)"])
        self.now += 86400
        self.events.clear()
        self.notice(ev)
        self.assertNotIn("unknown_car", self.kinds())
        self.record = record("8XYZ999", more=[PLATE])                                # the reader was not sure of the letters
        self.now += 86400
        self.notice(ev)
        self.assertNotIn("unknown_car", self.kinds())

    def test_the_plate_is_kept_nowhere(self):
        self.notice(seen(["vehicle"], event_id="abcdef123456"))
        self.assertNotIn(PLATE, json.dumps(self.kept.d) + json.dumps(self.events) + json.dumps([p for p, _ in self.sent]))
        other = sight.Cars(Kept())
        self.assertNotEqual(other._hash(PLATE), self.sight.cars._hash(PLATE))         # without this Mac's key the hash says nothing

    def test_the_regulars_are_learned_first(self):
        async def events():
            return [dict(record(), start=(self.now - 5 * 86400) * 1000)]
        self.assertEqual(asyncio.run(self.sight.learn(events)), 1)
        self.assertEqual(asyncio.run(self.sight.learn(events)), 0)                    # once
        self.notice(seen(["vehicle"], event_id="abcdef123456"))
        self.assertNotIn("unknown_car", self.kinds())

    def test_a_face_with_a_name(self):
        self.record = {"metadata": {"detectedThumbnails": [{"type": "face", "group": {"matchedName": "Sam"}}, {"type": "face", "name": ""}]}}
        self.notice(seen(["person", "vehicle"], event_id="abcdef123456"))
        self.assertIn("Gate camera: Sam", [e["text"] for e in self.events])


@unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/swiftc").exists(), "needs the recognition in macOS")
class Regulars(Base):
    """Names for cars, a second look, and the plates of strangers."""
    CAR = dict(types=["vehicle"], event_id="abcdef123456")

    def visit(self, **more):
        self.events.clear()
        self.notice(seen(**dict(self.CAR, **more)))
        return self.kinds()

    def name(self, *args, **more):
        key = next(iter(self.kept.d[sight.CARS]))
        return self.sight.cars.call(key[:6], *args, **more)

    def test_the_regular_truck_of_a_company(self):
        self.visit()
        self.assertEqual(self.name("UPS", company=True), "")
        self.now += 86400
        self.assertIn("delivery", self.visit())
        self.assertEqual(([e["company"] for e in self.events if e["kind"] == "delivery"], self.sight.company_here()), (["UPS"], "UPS"))
        self.now += 300
        self.assertEqual(self.sight.company_here(), "")

    def test_our_own_car(self):
        told = []
        self.sight.on_own_car = lambda owner, car: told.append((owner, car))
        self.visit()
        self.name("Blue", "Sam")
        self.now += 86400
        self.visit()
        self.assertEqual(told, [("Sam", "Blue")])
        self.record["smartDetectTypes"] = ["person"]                      # parked, and somebody walks by
        self.now += 86400
        self.visit(types=["person"])
        self.assertEqual(told, [("Sam", "Blue")])

    def test_names_that_do_not_work(self):
        self.visit()
        self.assertIn("one of", self.name("Acme", company=True))
        self.assertEqual(self.sight.cars.call("ffff00", "x"), "no car with that id")
        self.assertEqual(self.sight.cars.call("", "x"), "no car with that id")
        self.name("Blue", "Sam")
        self.name("")                                                     # and taken away again
        self.assertEqual(self.sight.cars.label({"plates": [PLATE]}), {})

    def test_the_plate_of_a_stranger_only_when_asked_for(self):
        self.visit()
        self.assertNotIn(PLATE, json.dumps(self.kept.d))
        self.kept.d.clear()
        self.sight.cars.keep_days = 30
        self.visit()
        self.assertEqual([r["plate"] for r in self.sight.cars.strangers()], [PLATE])
        self.assertNotIn(PLATE, json.dumps(self.events) + json.dumps([p for p, _ in self.sent]))
        self.now += 31 * 86400
        self.visit()
        self.assertNotIn(PLATE, json.dumps(self.kept.d))                   # gone from the file as well

    def test_without_that_setting_it_is_not_even_written(self):
        self.sight.cars.keep({"plates": [PLATE], "looks": "a car"}, "Gate")
        self.assertNotIn(sight.PLATES, self.kept.d)

    def test_a_face_is_told_and_named_once(self):
        told = []
        self.sight.on_faces = told.append
        self.record = {"metadata": {"detectedThumbnails": [{"type": "face", "group": {"matchedName": "Sam"}}]}}
        self.visit(types=["person"])
        self.assertEqual((told, self.kinds().count("sighting")), ([["Sam"]], 2))      # the picture, and the face

    def test_a_plate_read_early_is_not_yet_a_stranger(self):
        self.sight.wait, self.sight.sure_s, asked = [0.01, 0.01, 0.03], 0.04, []
        first = record("8XYZ999")

        async def event(eid):
            asked.append(eid)
            return first if len(asked) == 1 else record()
        self.sight.event = event
        self.sight.cars.keep_days = 30
        self.visit()
        self.assertEqual((len(asked), [r["plate"] for r in self.sight.cars.strangers()]), (3, [PLATE]))

    def test_a_truck_without_a_name_gets_a_second_look(self):
        self.sight.second_s, replies = 0.01, [answer(vehicles=[{"kind": "truck", "color": "brown"}], text="A truck."),
                                              answer(vehicles=[{"kind": "truck", "color": "brown", "company": "UPS"}], text="A UPS truck.")]
        self.sight.ask = lambda prompt, jpeg: replies.pop(0)
        self.notice(seen(["vehicle"]))
        self.assertEqual((self.kinds(), replies), (["sighting", "delivery"], []))

    def test_an_ordinary_car_gets_one_look(self):
        self.sight.second_s, self.reply = 0.01, answer(vehicles=[{"kind": "car", "color": "red"}], text="A red car.")
        self.notice(seen(["vehicle"]))
        self.assertEqual(len(self.sent), 1)

    def test_a_second_look_counts(self):
        self.sight.second_s, self.sight.per_hour, self.reply = 0.01, 1, answer(vehicles=[{"kind": "van"}], text="A van.")
        self.notice(seen(["vehicle"]))
        self.assertEqual(len(self.sent), 1)

    def test_a_new_truck_of_a_company_is_not_a_stranger_too(self):
        self.sight.truck = ("Amazon", self.now)
        self.assertNotIn("unknown_car", self.visit())
        self.sight.truck = ("", 0.0)
        self.kept.d.pop(sight.CARS)
        self.assertIn("unknown_car", self.visit())


class OnThisMac(unittest.TestCase):
    """The real helper on a made-up picture: a gray field with plates of different sizes."""

    def test_plates_are_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            made = Path(tmp) / "made.jpg"
            subprocess.run(["/usr/bin/swift", str(Path(__file__).parent / "plates.swift"), str(made)], check=True, capture_output=True, timeout=120)
            found, copy = sight.look(made.read_bytes(), True)
            self.assertGreaterEqual(found["hidden"], 5)
            self.assertLessEqual(max(found["size"]), 448)
            (Path(tmp) / "copy.jpg").write_bytes(copy)
            read = lambda name: subprocess.run(["/usr/bin/swift", str(Path(__file__).parent / "plates.swift"), "read", str(Path(tmp) / name)],
                                               check=True, capture_output=True, timeout=120, text=True).stdout.split()
            self.assertIn(PLATE, read("made.jpg"))
            self.assertEqual([w for w in read("copy.jpg") if any(c.isdigit() for c in w)], [])


class Alerts(DeskBase):
    async def fire(self, line, found, company="UPS"):
        self.cfg["alerts"].append({"name": "delivery", "kind": "delivery", "messages": ["{company} is here."], "cooldown_minutes": 60})
        self.cfg["judgment"] = {"enabled": True, "rules": ["gate"]}
        alerter = self.make()
        alerter.judge.line = mock.AsyncMock(return_value=line)

        async def look():
            await asyncio.sleep(.02)
            if found:
                alerter.submit({"kind": "delivery", "camera_name": "Gate", "device": "delivery:" + company, "company": company, "text": "x"})
            return {"text": "A driver with a box.", "company": company} if found else None
        alerter.desk.sight = mock.Mock(notice=lambda ev: asyncio.ensure_future(look()), alert_wait_s=1, company_here=lambda s=0: "")
        task = asyncio.ensure_future(alerter.run())
        await asyncio.sleep(0.01)
        alerter.submit(seen())
        await asyncio.sleep(0.25)
        task.cancel()
        return alerter

    async def test_one_line_for_the_person_and_the_truck(self):
        a = await self.fire("UPS is at the gate with a box.", True)
        self.assertEqual(self.spoken, ["UPS is at the gate with a box."])
        self.assertEqual(a.judge.line.await_args.args[1]["seen"], "A driver with a box.")

    async def test_the_company_is_not_lost(self):
        await self.fire("Someone's at the gate.", True)
        self.assertEqual(self.spoken, ["Someone's at the gate. It looks like UPS."])

    async def test_no_picture_is_the_plain_alert(self):
        a = await self.fire("Someone's at the gate.", False)
        self.assertEqual((self.spoken, a.told), (["Someone's at the gate."], {}))


if __name__ == "__main__":
    unittest.main()
