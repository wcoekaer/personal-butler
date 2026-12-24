"""A garage door in Apple Home, moved by a relay that presses the opener's button (homekit.garage_door; opt-in).

An opener has one button: the same press opens a closed door and closes an open one. So the relay alone can't be a garage
door in Apple Home: "close" would open a door that is closed already, and Lockdown asks for exactly that. This door
moves only when a sensor on it says for certain where it is:
  - the sensor is read again just before every press, and a door that is already where you want it is left alone;
  - without a certain position (sensor away, silent, or one that has never reported a change) Apple Home shows
    "No Response", and nothing is pressed;
  - while the door moves, a second press is refused: it would stop the door or send it back.

It is an accessory of its own, with its own setup code, so that Apple Home treats it as a garage door: opening it needs an
unlocked phone or watch, which a plain switch would not.

Without `sensor` it is a button instead of a door (button()): it presses once and says nothing about where the door is.
Apple Home has no button that asks for an unlocked phone, so it is a lock that locks itself again: "unlock" presses,
"lock" does nothing. That also keeps Lockdown, which locks every lock, from moving the door.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional, Tuple

log = logging.getLogger("jarvis")

IDLE_S, MOVING_S = 10.0, 2.0        # how often the sensor is read
OLD_S = 45.0                        # a reading older than this is not certain any more
BACK_S = 3.0                        # the button goes back after this
AGAIN_S = 5.0                       # a second tap within this time is the same tap
CURRENT = {"open": 0, "closed": 1, "opening": 2, "closing": 3}
TARGET = {"open": 0, "closed": 1}


class Refused(Exception):
    """The door was not moved, on purpose."""


class Door:
    def __init__(self, read: Callable[[], Awaitable[Optional[bool]]], press: Callable[[], Awaitable[None]],
                 travel_seconds: float = 25, clock: Callable[[], float] = time.monotonic):
        """read() -> True open, False closed, None not certain; press() pushes the opener's button."""
        self.read, self.press, self.travel, self.clock = read, press, travel_seconds, clock
        self.where: Optional[bool] = None
        self.read_at = float("-inf")
        self.going: Optional[str] = None            # "open" or "closed" while it moves
        self.pressed_at = float("-inf")
        self.lock = asyncio.Lock()
        self.on_change: Callable[[], None] = lambda: None
        self.last: object = ()

    def state(self) -> Optional[Tuple[str, str]]:
        """(current, target) in Apple Home's words, or None when the position is not certain."""
        if self.where is None or self.clock() - self.read_at > OLD_S:
            return None
        if self.going:
            return ("opening" if self.going == "open" else "closing"), self.going
        now = "open" if self.where else "closed"
        return now, now

    def tell(self) -> None:
        if self.state() != self.last:
            self.last = self.state()
            self.on_change()

    async def look(self) -> None:
        try:
            self.where = await self.read()
        except Exception as e:
            log.warning("garage door: its sensor could not be read (%s)", type(e).__name__)
            self.where = None
        self.read_at = self.clock()
        if self.going:
            gone = self.clock() - self.pressed_at
            # The sensor lets go as soon as the door starts to open, and closes only when it is all the way down.
            if self.where is False and self.going == "closed" or self.where and self.going == "open" and gone >= self.travel:
                self.going = None
            elif gone >= self.travel * 1.5:
                log.warning("garage door: asked for %s, but its sensor says %s", self.going,
                            {True: "open", False: "closed"}.get(self.where, "nothing"))
                self.going = None
        self.tell()

    def check(self, wish: str) -> None:
        """Raises Refused when it is clear at once that the door can't be moved."""
        if self.state() is None:
            raise Refused("its position is not certain")
        if self.clock() - self.pressed_at < self.travel and wish != self.going:
            raise Refused("it is still moving")

    async def want(self, wish: str) -> None:
        async with self.lock:
            self.check(wish)
            if self.going == wish:
                return
            await self.look()
            self.check(wish)
            if self.where == (wish == "open"):
                return
            await self.press()
            self.going, self.pressed_at = wish, self.clock()
            log.info("garage door: %s", self.state()[0])
            self.tell()

    async def watch(self) -> None:
        while True:
            await self.look()
            await asyncio.sleep(MOVING_S if self.going else IDLE_S)


def nvr_sensor(nvr, name: str):
    """Reads an entry sensor on a UniFi Protect recorder (protect_nvr.ProtectNvr) by its name."""
    async def read(session) -> Optional[bool]:
        found = [s for s in await nvr.fetch(session, "sensors") or [] if isinstance(s, dict) and s.get("name") == name]
        if len(found) != 1 or found[0].get("state") != "CONNECTED" or not isinstance(found[0].get("isOpened"), bool):
            return None
        # A sensor that has never reported a change also says "open"; that is not a position.
        return found[0]["isOpened"] if found[0].get("openStatusChangedAt") else None
    return read


def accessory(driver, name: str, door: Door):
    from pyhap.accessory import Accessory
    from pyhap.const import CATEGORY_GARAGE_DOOR_OPENER

    class GarageDoor(Accessory):
        category = CATEGORY_GARAGE_DOOR_OPENER

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            serv = self.add_preload_service("GarageDoorOpener", chars=["Name"])
            serv.configure_char("Name", value=name)
            self.current = serv.configure_char("CurrentDoorState", value=CURRENT["closed"])
            self.target = serv.configure_char("TargetDoorState", value=TARGET["closed"], setter_callback=self.wish)
            serv.configure_char("ObstructionDetected", value=False)
            door.on_change = self.show
            self.tasks: set = set()

        @property
        def available(self) -> bool:
            return door.state() is not None            # otherwise "No Response"

        def show(self) -> None:
            state = door.state()
            if state:
                self.current.set_value(CURRENT[state[0]])
                self.target.set_value(TARGET[state[1]])

        def wish(self, value) -> None:
            wish = "open" if value == TARGET["open"] else "closed"
            log.info("HomeKit: garage door asked to be %s", wish)
            try:
                door.check(wish)
            except Refused as e:
                log.warning("garage door not moved: %s", e)
                raise                                  # Apple Home shows that it did not work
            task = asyncio.ensure_future(self.move(wish))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

        async def move(self, wish: str) -> None:
            try:
                await door.want(wish)
            except Exception as e:
                log.warning("garage door not moved: %s", e)
            self.show()                                # also puts the wish back when nothing moved

    return GarageDoor(driver, name)


def button(driver, name: str, press: Callable[[], Awaitable[None]], up: Callable[[], bool], clock: Callable[[], float] = time.monotonic):
    from pyhap.accessory import Accessory
    from pyhap.const import CATEGORY_DOOR_LOCK

    UNLOCKED, LOCKED = 0, 1

    class GarageButton(Accessory):
        category = CATEGORY_DOOR_LOCK

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            serv = self.add_preload_service("LockMechanism", chars=["Name"])
            serv.configure_char("Name", value=name)
            self.current = serv.configure_char("LockCurrentState", value=LOCKED)
            self.target = serv.configure_char("LockTargetState", value=LOCKED, setter_callback=self.wish)
            self.pressed_at = float("-inf")
            self.tasks: set = set()

        @property
        def available(self) -> bool:
            return up()                                # otherwise "No Response"

        def wish(self, value) -> None:
            if value != UNLOCKED:
                return
            if not up():
                raise Refused("no connection to the Lutron repeater")
            if clock() - self.pressed_at < AGAIN_S:
                raise Refused("it was pressed a moment ago")
            self.pressed_at = clock()
            task = asyncio.ensure_future(self.push())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

        async def push(self) -> None:
            try:
                await press()
                log.info("HomeKit: %s pressed", name)
                self.current.set_value(UNLOCKED)
                await asyncio.sleep(BACK_S)
            except Exception as e:
                log.warning("%s not pressed: %s", name, e)
            self.target.set_value(LOCKED)
            self.current.set_value(LOCKED)

    return GarageButton(driver, name)


def problem(cfg: dict, feeds: dict) -> Optional[str]:
    c = (cfg.get("homekit") or {}).get("garage_door") or {}
    if not c.get("output"):
        return "set homekit.garage_door.output"
    for feed in ("lutron", "protect_nvr") if c.get("sensor") else ("lutron",):
        if feed not in feeds:
            return "it needs feeds.%s" % feed
    return None


async def serve(cfg: dict, feeds: dict, state_dir: Path) -> None:
    """Runs until cancelled."""
    import aiohttp
    from pyhap.accessory_driver import AccessoryDriver

    c, lutron = cfg["homekit"]["garage_door"], feeds["lutron"]
    sensor = c.get("sensor")
    name = c.get("name") or ("Garage Door" if sensor else "Garage Button")

    async def press() -> None:
        await lutron.pulse(c["output"])

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
        state_dir.mkdir(parents=True, exist_ok=True)
        # A door and a button are different accessories to Apple Home, so each has a pairing of its own.
        driver = AccessoryDriver(port=int(c.get("port", 51827)), loop=asyncio.get_running_loop(),
                                 persist_file=str(state_dir / ("homekit-garage.state" if sensor else "homekit-garage-button.state")),
                                 pincode=str(c["pincode"]).encode() if c.get("pincode") else None)
        door = None
        if sensor:
            read = nvr_sensor(feeds["protect_nvr"], sensor)
            door = Door(lambda: read(session), press, float(c.get("travel_seconds", 25)))
            driver.add_accessory(accessory(driver, name, door))
            await door.look()
        else:
            driver.add_accessory(button(driver, name, press, lambda: lutron.link.up))
        await driver.async_start()
        try:
            if not driver.state.paired:
                log.info("HomeKit: not paired yet. In the Home app: Add Accessory > More options > '%s', setup code %s",
                         name, driver.state.pincode.decode())
            await (door.watch() if door else asyncio.Event().wait())
        finally:
            await driver.async_stop()
