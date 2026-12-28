"""The AC outlets of a Cybertruck as an outlet in Apple Home (homekit.car_outlet; opt-in).

On and off go through the gate of carcare.py (tools/car-gate), which wakes the car when it sleeps and refuses while it is driving, or to turn them
on with a low battery. The car never says whether its outlets are on. So Apple Home shows the last order the car took: it doesn't notice when they
are switched in the car or in the Tesla app, or when the car turns them off by itself. An order that is refused goes back in Apple Home, and the log
says why.

It is an accessory of its own, with its own setup code.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Awaitable, Callable, Optional

log = logging.getLogger("jarvis")

KEY = "car_outlet"
WHICH = ("cabin", "cabin_and_bed")


def accessory(driver, name: str, order: Callable[[bool], Awaitable[dict]], was: bool = False, keep: Callable[[bool], None] = lambda on: None):
    """order(on) -> {"ok", "why"}; `was` is what the car took last, and keep(on) remembers it."""
    from pyhap.accessory import Accessory
    from pyhap.const import CATEGORY_OUTLET

    class CarOutlet(Accessory):
        category = CATEGORY_OUTLET

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            serv = self.add_preload_service("Outlet", chars=["Name"])
            serv.configure_char("Name", value=name)
            self.on = serv.configure_char("On", value=was, setter_callback=self.wish)
            self.in_use = serv.configure_char("OutletInUse", value=was)
            self.took, self.wanted = was, was
            self.task: Optional[asyncio.Task] = None

        def wish(self, value) -> None:
            self.wanted = bool(value)
            log.info("HomeKit: %s asked to be %s", name, "on" if self.wanted else "off")
            if self.task is None or self.task.done():          # else the running one sees the new wish
                self.task = asyncio.ensure_future(self.follow())

        async def follow(self) -> None:
            """One order at a time, until the car took the last wish or refused it. Asked for what it took already, it is told again: it may
            have been switched in the car since."""
            while True:
                wish = self.wanted
                try:
                    d = await order(wish)
                except Exception as e:
                    d = {"ok": False, "why": type(e).__name__}
                if d.get("ok"):
                    self.took = wish
                    keep(wish)
                    log.info("%s is %s", name, "on" if wish else "off")
                if self.wanted != wish:
                    continue
                if not d.get("ok"):
                    log.warning("%s not turned %s: %s", name, "on" if wish else "off", d.get("why"))
                self.wanted = self.took
                self.on.set_value(self.took)
                self.in_use.set_value(self.took)
                return

    return CarOutlet(driver, name)


def problem(cfg: dict) -> Optional[str]:
    c = (cfg.get("homekit") or {}).get("car_outlet") or {}
    if not c.get("car"):
        return "set homekit.car_outlet.car"
    if c.get("turns_on", WHICH[0]) not in WHICH:
        return "homekit.car_outlet.turns_on has to be %s or %s" % WHICH
    if not (((cfg.get("cars") or {}).get("act") or {}).get("ssh") or {}).get("host"):
        return "it needs the gate: cars.act.ssh"
    return None


async def serve(cfg: dict, journal, state_dir: Path) -> None:
    """Runs until cancelled."""
    from pyhap.accessory_driver import AccessoryDriver

    import carcare

    c, hand = cfg["homekit"]["car_outlet"], carcare.Hand(cfg["cars"]["act"])
    name, car, which = c.get("name") or "Cybertruck Outlet", str(c["car"]), c.get("turns_on", WHICH[0])

    async def order(on: bool) -> dict:
        return await hand(car, "outlets", value=which if on else "off")

    def keep(on: bool) -> None:
        if journal:
            journal.put(KEY, {"on": on})

    state_dir.mkdir(parents=True, exist_ok=True)
    driver = AccessoryDriver(port=int(c.get("port", 51828)), loop=asyncio.get_running_loop(), persist_file=str(state_dir / "homekit-car-outlet.state"),
                             pincode=str(c["pincode"]).encode() if c.get("pincode") else None)
    was = bool(((journal.get(KEY) if journal else None) or {}).get("on"))
    driver.add_accessory(accessory(driver, name, order, was, keep))
    await driver.async_start()
    try:
        if not driver.state.paired:
            log.info("HomeKit: not paired yet. In the Home app: Add Accessory > More options > '%s', setup code %s", name, driver.state.pincode.decode())
        await asyncio.Event().wait()
    finally:
        await driver.async_stop()
