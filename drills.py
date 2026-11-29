"""Replay synthetic signals against an isolated journal and a simulated SMS provider."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from companion import Companion
from journal import Journal
from protection import power_sample, incidents


async def replay():
    class Reject:
        submissions = 0

        async def send(self, recipients, body):
            self.submissions += 1
            return ["simulated rejection"]

    with TemporaryDirectory() as directory:
        store = Journal(Path(directory) / "drill.sqlite")
        try:
            now = 1720000000
            for offset, percent in ((0, 16), (60, 16), (1200, 95), (1260, 25)):
                # Third observation is an old, delayed high reading.
                at = now + offset if offset != 1200 else now - 1200
                power_sample(
                    store,
                    dict(at=at, remaining_kwh=percent, capacity_kwh=100, solar_kw=1, load_kw=3),
                    {},
                    {},
                    now + offset,
                )
            provider = Reject()
            app = Companion(store, {"trusted_contacts": {"Drill contact": "+15555550100"}}, provider)
            pid = str(uuid4())
            app.plan(
                "synthetic phone",
                dict(id=pid, action="start", authorized=True, contact="Drill contact", due=now + 60),
                now,
            )
            await app.due(now + 360)
            await app.due(now + 363)
            incident = incidents(store)[0]
            return {
                "incident": incident,
                "seconds_to_first_incident": incident["started"] - now,
                "observations_in_timeline": len(incident["entries"]),
                "sms_submissions": provider.submissions,
                "checkin_outcome": app.plans("synthetic phone")[0]["status"],
            }
        finally:
            store.close()


def institution_drill(store, port):
    import json
    import time
    import campus
    from companion import identity

    now = int(time.time())
    directory = json.loads((Path(__file__).parent / "docs/campus-directory.example.json").read_text())
    directory.update(reviewed=now-60, valid_until=now+86400)
    for entry in directory["services"]:
        if entry.get("waiting_place"):
            entry["staffed_until"] = now+3600
    campus.load_directory(store, directory, now)
    _, pin = identity(store)
    links = {}
    for key, name, role, teams, groups, publisher, shared in [
        *((r["id"], r["name"],r["id"],[],[],False,False) for r in campus.ROLES),
        ("responder","Morgan Reed","teacher",["escort","school","counseling"],["class_b"],True,False),
        ("nurse","Casey Lane","teacher",["colleague","clinical"],["class_b"],False,False),
        ("kiosk","Shared elementary station","elementary",[],[],False,True),
    ]:
        _, token = campus.issue(store, directory["id"], name, role, teams, groups, publisher, shared, days=1, editor=key=="responder")
        links[key] = f"https://127.0.0.1:{port}/campus/#{token}.{pin}"
    return links


async def school_exercise(store, port):
    """Send fictional district bulletins through the pinned TLS webhook on loopback."""
    import sys
    import time
    import aiohttp
    import school_incidents
    from companion import identity

    with store.lock, store.db:
        token = school_incidents.provision(store.db, "harbor", "Harbor practice district")
    _, pin = identity(store)
    stages = [
        ("emergency", "Follow the practice announcement from the school office.", "Stay with your practice teacher.", "Wait for a pickup update from the practice district."),
        ("update", "The school office is continuing the exercise.", "Your teacher will share the next practice instruction.", "The practice office will publish a reunification notice here."),
        ("reunification", "Practice reunification has begun. Follow the office’s instructions.", "Stay with your teacher during practice reunification.", "Bring identification to the designated practice family desk."),
        ("all_clear", "The school office has issued the drill all-clear.", "Your teacher will help you finish the drill.", "The drill is complete. Follow the office’s pickup arrangements."),
    ]
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, sys.stdin)
    try:
        async with aiohttp.ClientSession() as client:
            for revision, (phase, wording, child, family) in enumerate(stages, 1):
                print("DRILL · Press Enter to send " + phase + " from the fictional district.", flush=True)
                if not await reader.readline():
                    return
                now = int(time.time())
                data = dict(incident="harbor-practice", revision=revision, phase=phase, issued=now,
                            review_at=now + 60, drill=True, wording=wording, audiences={"elementary": child, "family": family})
                for attempt in range(20):
                    try:
                        async with client.post(f"https://127.0.0.1:{port}/campus/district-alerts", json=data,
                                               ssl=aiohttp.Fingerprint(bytes.fromhex(pin)),
                                               headers={"Authorization":"Bearer " + token}) as reply:
                            reply.raise_for_status()
                            print("Practice district receipt:", await reply.json(), flush=True)
                        break
                    except aiohttp.ClientConnectorError:
                        if attempt == 19:
                            raise
                        await asyncio.sleep(0.1)
    finally:
        transport.close()


async def serve_drill(port, campus_drill=False, school_drill=False):
    import json
    import time

    class SimulatedProvider:
        async def send(self, recipients, body):
            return ["Simulated provider rejection"]

    with TemporaryDirectory() as directory:
        store = Journal(Path(directory) / "simulator.sqlite")
        try:
            service = Companion(
                store,
                {
                    "port": port,
                    "bind": "127.0.0.1",
                    "pickup_reply_origin": f"https://127.0.0.1:{port}",
                    "trusted_contacts": {"Simulated contact": "+15555550100"},
                },
                SimulatedProvider(),
            )
            fixture = Path(__file__).parent / "ios/Jarvis/HouseholdDrill.json"
            snapshot = json.loads(fixture.read_text())
            print(service.pair("Simulator", "127.0.0.1"), flush=True)
            if campus_drill:
                print(json.dumps(institution_drill(store, port)), flush=True)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(service.serve(lambda: dict(snapshot, generated_at=time.time())))
                if school_drill:
                    tasks.create_task(school_exercise(store, port))
        finally:
            store.close()


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--serve", action="store_true", help="start a disposable paired TLS service for an iOS simulator"
    )
    parser.add_argument("--school-drill", action="store_true", help="practice a fictional district emergency, lost connection, reunification and explicit all-clear over loopback TLS")
    parser.add_argument("--port", type=int, default=18931)
    parser.add_argument("--campus", action="store_true", help="include temporary institution operator and kiosk links in the local drill")
    parser.add_argument(
        "--handoff", action="store_true", help="emit synthetic incident JSON for the handoff tool"
    )
    args = parser.parse_args()
    if args.serve or args.campus or args.school_drill:
        try:
            asyncio.run(serve_drill(args.port, args.campus or args.school_drill, args.school_drill))
        except KeyboardInterrupt:
            pass
    else:
        result = asyncio.run(replay())
        print(json.dumps(result["incident"] if args.handoff else result, indent=2))
