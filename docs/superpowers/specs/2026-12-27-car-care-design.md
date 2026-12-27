# Car care: what Jarvis does to a car by itself

**Why.** Jarvis already saw an unlocked car, an open window before the rain and spare sun, and could only say so. Since 2026-12-27 commands to the cars work.

**Decided by the owner (2026-12-27).** Two cars only, both their own. Reminders that mend themselves, cars in the lockdown, a cabin that is ready, a wildfire plan
that prepares. Windows closed when there is rain. From 22:00, cars at home are locked and their windows closed. Not wanted: trips on the display. Not chosen: arrival
times, so Jarvis still doesn't know where a car is.

**Never.** Unlock, open, start; act on a car that drives or has somebody in it.

## Approaches

1. **A gate on the host with the login (chosen).** An SSH key that starts one program with a short list of orders. The limits hold even if Jarvis is wrong or broken into.
2. Jarvis calls the command proxy itself. Simpler, but the Tesla login, which can unlock and start the cars, would be on the Mac, and two programs would refresh it.
3. Orders over MQTT. Everybody who can write to the broker could give them.

## Calls made while building

- Night locking also covers a car whose place is unknown; only one that is known to be away is left to the other rule (half an hour, then lock and tell).
- At most three times a night, so somebody who wants a car open wins.
- Charging pauses at most once in six hours, never below 50% or what tomorrow usually asks: who starts it again has the last word.
- Night and sun are only written down; the rest is said, in the hours of the alert rules.
- An appointment without a place may be a call, so it doesn't warm a car.
- "Rain" is rain at the house, also for a car that is somewhere else.
- The numbers in `cars.act` are starting points.
