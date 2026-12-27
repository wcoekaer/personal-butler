# After an earthquake

**Why.** Jarvis said that there was an earthquake, and nothing more: not whether the house is all right, nor what to look for. After a big one it would have spoken for each of
dozens of aftershocks, at night too.

**Decided by the owner (2026-12-27).** Two levels by magnitude and distance; lights, a check of the house, a plan on the displays, cars stop charging, quiet for small aftershocks.
Texts go only to the owner. No garage, no locks, no gas.

## How soon it can know

| | after the quake |
|---|---|
| ShakeAlert (phones) | seconds; only for partners with a license from the USGS |
| USGS product feed (WebSocket, no key) | the first automatic solution about 95 seconds after small quakes in Northern California on the day of writing; 130 to 212 seconds for four earlier ones above magnitude 3 |
| USGS list, read every minute | 168 to 294 seconds for those four |

**Chosen:** the product feed, with the list as a fallback and to correct magnitudes. **Not chosen:** applying for ShakeAlert (meant for organizations that build a service, with a review), and the
feed of the EMSC (no sooner for California). A shaking sensor in the house would know at once and without the internet; it can be added later as another source for `Quake.begin`.

## Calls made while building

- The check compares with the house as it was before the quake (a reading every five minutes).
- A magnitude that is corrected upward starts the plan after all, and a restart of Jarvis doesn't lose it.
- Two ids for one quake (each network has its own) are taken for one: less than 20 seconds apart, at a similar distance.
- Lights go on although gas could leak: falling in the dark over broken glass is the likelier harm, and the plan says to touch no switch when it smells of gas.
- Charging stops only at home, only what was charging then, and never below what the car needs: somebody may have to leave.
- No sun on the meter is not taken for damage; it reads zero most of a gray day.
