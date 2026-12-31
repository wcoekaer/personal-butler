# Personal Butler

A spoken home assistant for macOS and Apple HomePods, in the style of a calm British AI
butler.

> Not affiliated with, endorsed by or sponsored by Marvel or Disney. Any similarity to
> fictional characters is incidental; all trademarks belong to their owners.

The assistant's name is configurable (`assistant_name`, default **Hearth**). The project's
files and command are still named `jarvis` (`jarvis.py`, `./jarvis`). It runs on a Mac as a
background service and:

- **Scheduled briefings.** On a schedule (e.g. hourly 07:00–21:00), it writes a short update
  with an LLM (with web search), converts it to speech and streams it to chosen HomePods:
  time and greeting, weather from your own station, news, calendar, traffic, energy, home
  and security status. It reports only what changed since the previous update, and it plays
  an update only when it is worth hearing: 07:00 and 21:00 always, on weekdays a 13:05 report
  just after the US market close (indices and your stock's close), and other hours only when
  the draft brings something new and important (a second, short model call decides).
- **Real-time alerts.** It also speaks when something happens: a person on a camera, the
  internet down, a smoke, CO or leak alarm, the home battery crossing 50% or 30%, a drone near
  the house, an accident or road closure, a weather warning, an earthquake, a wildfire, poor
  outdoor air, a new flight restriction, a low or circling helicopter.
- **Siri.** "Hey Siri, turn on Hearth Update" runs a briefing on demand. Other switches
  run a security sweep, an energy report or quiet mode.
- **Questions.** "What happened at two o'clock?" gets an answer put together from the cameras, doors, locks, drones,
  packages and new devices on the network.
- **Lockdown.** One switch locks every lock, checks the sensors, says what is still open, and watches until you end it.
- **It knows whether you are home.** Nobody home: it texts instead of talking to an empty house. Back home: a short summary of
  what happened.
- **It learns what is normal.** The routine at your cameras stays quiet; somebody in the driveway at three in the morning does not.
- **It sees who or what is there.** "UPS is here with two boxes", a car that was never here before, a deer in the meadow. License
  plates never leave the house.
- **Wildfire plan.** Fires, wind, air, closed roads, the house battery and which car to take, as one plan.
- **After an earthquake.** It lights the way out, checks what stopped working, tells you what to look for, and doesn't wake you for every
  aftershock.
- **It knows the cars.** Every trip and charge goes into a log. It reminds you to plug in when tomorrow usually asks for more, and says so
  when a window is open and rain is coming.
- **It takes care of the cars.** It closes their windows before the rain, locks them for the night, charges them with spare sun, warms the
  cabin before you leave, and makes them part of a lockdown and of the wildfire plan. It can't unlock, open or start one.
- **Lights.** They light the way out during a smoke alarm at night, and make an empty house look lived in.
- **Takeover.** When something serious happens, every wall display cuts to the same scene while it is spoken.
- **Special briefings.** There's a 7:00 overnight security recap, a 21:00 energy summary,
  a 22:00 security sweep and a Sunday weekly recap.

```
                         ┌──────────── jarvis.py (launchd daemon) ─────────────┐
 MQTT broker ──────────► │ MqttState: Powerpack, UniFi Protect, ping, weather, │
  (your home data,       │   Tesla, HomeKit bridge, stock …  + topic discovery │
   HomeKit bridge)       │ feeds.py: NWS, USGS, NIFC fires, IQAir, TFRs, ADS-B  │
 Airspace server ──────► │ AirspaceMonitor (drones)   TrafficMonitor (511.org) │
 511.org, NWS, USGS … ─► │                                                     │
 JarvisContext app ────► │ context.json: calendar, reminders, mail             │
                         │        │ events                    │ schedule       │
                         │        ▼                           ▼                │
                         │    Alerter ──────────────► LLM (OpenAI/Anthropic)   │
                         │        │  phrases               + web search        │
                         │        ▼                           │                │
                         │   TTS (OpenAI gpt-4o-mini-tts / macOS say)          │
                         │        ▼                                            │
                         │   AirPlay / RAOP via pyatv ──────► HomePods         │
                         │ HAP-python accessory ◄──── "Hey Siri, turn on …"    │
                         └─────────────────────────────────────────────────────┘
```

Everything except the core (LLM + TTS + HomePods) is optional. Leave a section disabled, or
leave its key out of `.env`, and Jarvis simply doesn't use it.

---

## 1. Requirements

| Need | Notes |
|---|---|
| A Mac that stays on | Runs as a LaunchDaemon (starts at boot, no login needed). Developed on macOS 27, Apple silicon. |
| Homebrew | `python3` (3.9+; developed on 3.14), `ffmpeg`, and `xcodegen` for the HomeKit bridge |
| HomePods | Home app → Home Settings → Speakers & TV → *Allow Speaker & TV Access*: "Everyone on the same network". `./jarvis devices` must show them as `streamable`. |
| OpenAI API key | Briefing text (`gpt-5.5`) and voice (`gpt-4o-mini-tts`). Anthropic Claude is supported for the text instead (`llm.provider: anthropic`). |
| Optional | An MQTT broker with your home data; Xcode and an Apple developer account (HomeKit bridge); free keys for 511.org and IQAir; access to an OSP airspace server |

```bash
brew install python ffmpeg xcodegen
```

## 2. Install

```bash
git clone https://github.com/wcoekaer/personal-butler.git ~/git/personal-butler
cd ~/git/personal-butler
cp .env.example .env && chmod 600 .env        # fill in keys (section 3)
cp config.example.yaml config.yaml            # fill in every "<--" value (section 4)

python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # install.sh also does this
./jarvis devices                              # list HomePods; use these exact names in config
./jarvis test hourly --no-play                # write a briefing -> last-hourly.wav (no playback)
./jarvis test hourly --homepod Kitchen        # write and play one now
./jarvis test hourly --no-play --as-scheduled # decide as the schedule would: play or skip, and why
./jarvis say "Testing, one two." --homepod Kitchen

./install.sh daemon                           # start at boot (asks for sudo; run in a real terminal)
./install.sh context                          # calendar / reminders / mail helper (optional)
./install.sh homekit-bridge                   # Apple Home -> MQTT bridge + its watchdog (optional, section 7)
./install.sh netwatch                         # network display for a UniFi network (optional, section 10)
./install.sh minions                          # minions display for your Claude and Codex sessions (optional, section 10)
./install.sh droids                           # droids display for a humanoid and a robot arm (optional, section 10)
```

After changing `config.yaml` or the code: `./install.sh restart`.

## 3. Secrets (`.env`)

All keys live in `.env` (git-ignored, mode 600). They're read by the daemon, `install.sh` and
the bridge app. launchd services don't see your shell environment, which is why they live in
a file. `.env.example` lists them all.

| Variable | Used for |
|---|---|
| `OPENAI_API_KEY` | briefing text and voice |
| `ANTHROPIC_API_KEY` | only if `llm.provider: anthropic` |
| `MQTT_HOST`, `MQTT_USERNAME`, `MQTT_PASSWORD` (`MQTT_PORT`) | your broker |
| `AIRSPACE_URL`, `AIRSPACE_API_KEY` | OSP airspace server (drones, TFRs, aircraft) |
| `SCANNER_MQTT_HOST`, `SCANNER_MQTT_USERNAME`, `SCANNER_MQTT_PASSWORD` (`SCANNER_MQTT_PORT`) | the RF scanner box's broker (`scanner`) |
| `TRAFFIC_API_KEY` | 511.org open-data token |
| `IQAIR_API_KEY` | IQAir AirVisual (free Community plan) |
| `OPENWEATHER_API_KEY` | OpenWeather One Call minute-by-minute rain (`feeds.rain_nowcast`) |
| `ECOFLOW_ACCESS_KEY`, `ECOFLOW_SECRET_KEY` | EcoFlow Developer API (`feeds.ecoflow`) |
| `FIRMS_MAP_KEY` | NASA FIRMS satellite fire detections (`feeds.satellite_fires`; free key by email) |
| `PROTECT_NVR_API_KEY` | UniFi Protect Integration API key of a separate NVR (`feeds.protect_nvr`; the NVR's UniFi OS: Settings > Control Plane > Integrations) |
| `LUTRON_USERNAME`, `LUTRON_PASSWORD` | Telnet login of a Lutron RadioRA 2 main repeater (`feeds.lutron`) |
| `UNIFI_HOST`, `UNIFI_USERNAME`, `UNIFI_PASSWORD` | the UniFi gateway, for the network display (`netwatch`; a local account with the least access that works, see section 10) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` | emailing the briefing audio (`email_reports`; e.g. an iCloud app-specific password) |
| `CLICKSEND_USERNAME`, `CLICKSEND_API_KEY` | text messages by SMS (`sms`; ClickSend Dashboard > Developers > API credentials) |
| `PANDEMONIUM_KEY` | the house key of [Pandemonium](https://github.com/wcoekaer/pandemonium) (`pandemonium`; made on that machine, see section 7) |
| `HIBP_API_KEY` | only for the breach check of the identity guard (`feeds.identity.breaches`; a paid key of haveibeenpwned.com) |
| `JARVIS_TEAM_ID`, `JARVIS_BUNDLE_PREFIX` | code signing for the JarvisHome bridge |

## 4. Configuration (`config.yaml`)

Start from `config.example.yaml`. It's annotated throughout; the main sections are:

| Section | What it controls |
|---|---|
| `assistant_name` | what the assistant is called (default **Hearth**): its spoken persona, `{assistant_name}` in prompts, the HUD wordmark, the Siri switch default, the email subject |
| `homepods`, `location`, `listener_name`, `name_probability` | where it plays, where you are, how often it uses your name. An empty list (`homepods: []`, per broadcast too, or `alert_homepods: []`) pauses playback: briefings are still written, archived and emailed, alerts still texted, but nothing is streamed |
| `persona` | who is speaking: the character and manner of every briefing, in your own words (`{assistant}` and `{listener}` are filled in). Leave it out for the British butler. The alert lines, `acknowledgements` and `failure_message` are fixed texts: reword them to match |
| `llm`, `tts`, `playback` | model, effort, web search; voice (`echo`, British butler instructions, speed 1.1); volume and prep time |
| `prompt`, `segments`, `default_segment` | the briefing prompt and time-of-day extras (07:00 day ahead and overnight recap, 13:05 market close, late-afternoon traffic, 21:00 energy and wind-down) |
| `broadcasts` | schedules: `every_minutes`+`start`/`end` or `times`; `days`; per-broadcast `homepods`/`prompt`; `on_demand: true` for Siri-only; `only_if_issues: true` stays silent unless the script reports something (the model answers ALL CLEAR; a manual run speaks `all_clear` instead), used by the 22:00 check; `only_if_valuable: true` drafts the update, then plays it only if a short model call finds something important the house has not heard yet (criteria in `valuable_when`, or the built-in list: hazards, plan-changing weather, an appointment soon, a closure on the usual routes, events at the house, major news), except at the `speak_always` times and after `max_silence_hours` without a briefing; skipped drafts are logged and kept in the journal as `skipped`; a slot followed within `yield_minutes` (30) by a broadcast that always plays is not drafted at all. The hourly briefing uses it (07:00 and 21:00 always, 8-hour safety net; its 13:00 yields to the weekday `market` report at 13:05, whose 12:50-13:14 segment asks for closing figures), and the 22:00 check uses it so standing faults already reported are not repeated every night |
| `mqtt.topics` | which MQTT values go into the briefing (`field` = dotted JSON path, `scale`/`offset`/`decimals`/`unit`, `include`/`exclude`/`only_values`, `count_value`, `max_age_minutes`) |
| `mqtt.unifi`, `mqtt.energy`, `mqtt.internet` | UniFi Protect tracker, Powerpack daily totals and battery thresholds, ping-based internet monitor |
| `mqtt.say_topic`, `mqtt.brief_topic` | let other systems make Jarvis speak or run a briefing (section 9) |
| `mqtt.discover` | subscribe to everything and keep a topic catalog (how new feeds get noticed) |
| `airspace`, `traffic`, `feeds` | drones, 511 traffic, weather/quake/fire/air/TFR/aircraft feeds |
| `scanner` | RF scanner box: Remote ID and RF drone detections (range, own-drone and vendor filters) |
| `watchdog` | data sources that should keep reporting, and how long "quiet" is for each |
| `vehicles` | Tesla checks: software update ready, tire pressure below recommended |
| `homekit` | the Siri accessory: switches, setup code, acknowledgements, quiet mode; `garage_door`; `car_outlet` |
| `email_reports` | email a briefing's audio (`to`, `broadcasts`, `format`) after it plays |
| `infrastructure` | daily patch check of your servers over SSH, mailed each morning and shown on the HUD; with `update.enabled`, then cleans up and updates them (packages and Ksplice, never a reboot) and mails what was done (section 5) |
| `sms` | text messages through ClickSend: alerts, or `everything` that is spoken (`to`, filters, cost guards; section 6) |
| `presence` | is somebody home: phones to look for, the summary when you are back, which speakers are near what (section 6) |
| `normal` | how much history makes something usual or unusual at a camera (section 6) |
| `sight` | cameras whose pictures may be looked at, the model, limits per hour and day (section 6) |
| `known` | the people a person alert stays quiet for: face, car, phone, and which access point is next to which camera (section 6) |
| `lights` | the way out during a smoke alarm, and the lived-in lights (section 6) |
| `cars` | the Tesla trip log, habits and reminders (section 6) |
| `wildfire` | the wildfire plan: distances for "watch" and "get ready" (section 6) |
| `foresight` | the short text before you think to ask: at most two a day, each with its reason (section 6) |
| `gatekeeper` | the lockdown: countdown, locks to leave alone, doors that may be open (section 7) |
| `pandemonium` | "What do my agents need?" and a spoken yes or no to your Claude and Codex sessions (section 7) |
| `overnight` | the window (`from`/`to`) the 07:00 overnight recap covers |
| `hud` | wall display: port, refresh, remote publishing, `music`, `focus` (serious alerts take over the screens), `camera_shots` (a picture of each person alert), `radar_map` (satellite picture under the radar) |
| `robot` | a robot arm on the wall display: its pose in 3D and its status, read from a digital twin (section 10) |
| `netwatch` | the network display, a second wall display with its own service: port, home services to watch, alert thresholds, remote publishing (section 10) |
| `minions` | the minions display, a third one: the machines your Claude and Codex sessions run on, names for your subscriptions, remote publishing (section 10) |
| `droids` | the droids display, a fourth one: a humanoid and a robot arm, live and in 3D, remote publishing (section 10) |
| other | `log_file`, `archive_dir` (briefing scripts), `context_file`, `memory_count`, `flourish_probability`, `failure_message` |
| `alerts`, `alert_homepods` | real-time alert rules (section 6) |

Prompt placeholders: `{assistant_name} {date} {time} {weekday} {part_of_day} {location} {name_instruction}
{flourish_instruction} {segment_instructions} {recent_briefings} {personal_context}
{home_status} {overnight_security} {energy_today} {traffic} {drones} {hazards}
{airspace_notices} {weekly_summary}`.

## 5. Data sources

| Source | How | Notes and terms |
|---|---|---|
| **MQTT broker** | `mqtt.topics`, wildcards OK | Latest value per topic kept in memory and cached to disk. Examples: Tesla Powerpack (`/tesla/powerpack/state`, `teslaapi/energy/live_status`), Tesla vehicle (`teslaapi/vehicle_data_<name>`), WeatherFlow Tempest (`http_weatherflow`, hourly), telegraf ping (`ping_ping`), a stock price, UniFi Protect (`/unifi/protect/<console>/telemetry`) |
| **UniFi Protect** (via MQTT) | `mqtt.unifi` | WAN link state, recorder RAID/disk health, sensor batteries and smoke/CO/leak alarms, person detections (cameras with smart detection) and motion (`motion_cameras`). "Protect devices offline" (briefings and the HUD) counts only this console's devices. The bridge also holds "offline" for devices another console runs (e.g. a separate NVR). Two rules leave those out: cameras the telemetry marks `isAdoptedByOther`, and devices never once reported online here (e.g. SuperLink sensors on the NVR, which this console never sees). Both are remembered across restarts |
| **Apple Home** | JarvisHome bridge (section 7) | locks, doors, contact sensors, leak/smoke/CO, low batteries, indoor air quality (AQI, PM2.5/PM10, VOC, CO₂) |
| **Calendar, Reminders, Mail** | JarvisContext helper (section 8) | snapshot every 5 min while you're logged in |
| **OSP airspace server** | `airspace`, `feeds.flight_restrictions`, `feeds.low_aircraft` | Drones seen by *one* Remote ID sensor (`/api/drones`, filtered by `last_sensor`), with your own drone excluded by serial; NOTAM/TFR polygons near home; live ADS-B/UAT targets |
| **RF scanner box** | `scanner` | An Oracle-RF-Server scanner's own broker: `rid/drones` (Bluetooth/Wi-Fi Remote ID), `/scanner/wifi` (incl. OpenDroneID beacons), `/scanner/rf` (HackRF sweep), `drone_scan` (900 MHz). Remote ID within `max_miles` is announced and added to the radar/briefings; RF-only and Wi-Fi-signature verdicts are HUD-only. One flight is announced once across this and the airspace sensor. Your own drone (`airspace.ignore_serials`) is never shown; while it flies, RF/Wi-Fi verdicts are attributed to it. |
| **511.org traffic** | `traffic` | Accidents and full road closures in one county (incidents API + WZDx work zones). **Limit 60 requests/hour per token**: Jarvis polls about 15/h, caps at 40/h (persisted), honors `RateLimit-Remaining`/429. Per the 511 Data Disseminator Agreement §5.b, spoken output says *"Data provided by 511.org"*; no 511 marks in naming. Responses echo the token, so URLs and bodies are never logged. |
| **National Weather Service** | `feeds.weather_alerts` | `api.weather.gov/alerts/active?point=lat,lon`, public. Moderate+ alerts are announced; minor ones appear in briefings. The same feed carries official **non-weather emergency messages** relayed through the NWS (Evacuation Immediate, Civil Danger Warning, Shelter In Place …); the `emergency-message` rule speaks those as urgent, on every speaker, even in quiet mode. |
| **USGS earthquakes** | `feeds.earthquakes` | real-time GeoJSON; `tiers` = (min magnitude, max miles). `urgent` rules, `{magnitude, miles}` from home or `{magnitude, region: California}` (USGS places it in the state: "…, CA" or "Northern California", not Baja California), make it `earthquake_urgent`; a quake whose magnitude USGS revises upward past an urgent rule is announced again as urgent With `live` it also listens to the USGS product feed (a public WebSocket, no key), which has the first solution a minute or two before the list. |
| **Wildfires** | `feeds.wildfires` | NIFC WFIGS current incidents (public ArcGIS, includes CAL FIRE incidents). CAL FIRE's own API blocks automated clients. |
| **IQAir** | `feeds.outdoor_air` | free Community plan: 10,000 calls/month; polled every 30 min (~1,450/month); credited as IQAir when spoken |
| **UniFi Protect NVR** (separate console) | `feeds.protect_nvr` | The NVR's own Integration API (`PROTECT_NVR_API_KEY`, GET only, every minute): its cameras, sensors and lights. One disconnected for `offline_minutes` is announced (daytime rules) and listed in briefings and on the HUD with low sensor batteries. Sensor temperature/humidity are handed to the MQTT state as `/unifi/protect/<MAC>/temperature` and `/humidity`, so `mqtt.topics` specs and their alert ranges work for sensors on the NVR (`readings: false` turns that off) |
| **Lutron RadioRA 2** lights | `feeds.lutron` | The main repeater on your own network: its layout over HTTP and its text protocol over Telnet. Which lights are on, live; ask "what lights are on?", see the rooms on the display, and hear in the evening update about outdoor or garage lights that have been on since the afternoon (`left_on`). Relays are never counted as lights, and `ignore` leaves out other outputs, such as inverter switches. Only lights named in `may_switch` can be moved (section 6, Lights) |
| **OpenWeather** | `feeds.rain_nowcast` | One Call minute-by-minute precipitation: "rain in about 20 minutes" (`lead_minutes`, `threshold_mm_per_hour`); ~144 calls/day. The `rain-soon` rule speaks 07:00–21:00 only; overnight rain stays in the briefing and on the HUD |
| **EcoFlow power station** | `feeds.ecoflow` | EcoFlow Developer API (signed requests): charge, AC in/out, solar, extra batteries, fault codes. Announces AC input lost/restored, a new fault code (once per code; a code that drops in and out of the API doesn't re-alert), and charge crossing `thresholds`. `acknowledged_faults` (field: code) hides a checked, latched code. |
| **NASA FIRMS** | `feeds.satellite_fires` | VIIRS (NOAA-20/21) and MODIS fire detections in a box around home; US data arrives within minutes of a satellite pass. New detections within `alert_miles` are announced, one per area per 12 h; within `watch_miles` they're in briefings and on the HUD. Free key: 5,000 requests/10 min. |
| **NOAA SWPC** | `feeds.space_weather` | `services.swpc.noaa.gov` NOAA scales: a geomagnetic storm at `alert_level` (G3) or above is announced (Starlink/GPS may degrade; auroras mentioned from `aurora_level`), a forecast storm at that level once; G2+ in briefings. Public. |
| **FAA NAS status** | `feeds.airports` | `nasstatus.faa.gov` airport status: ground stops and closures at `airports` are announced; ground delay programs and delays are in briefings and on the HUD. Public. |
| **aviationweather.gov METARs** | `feeds.low_aircraft.altimeter_stations` | NOAA's public METAR API, no key: the newest altimeter setting among your nearby airports, fetched every 10 min (ignored once over 3 h old). ADS-B/UAT altitudes are pressure altitudes referenced to 29.92 inHg; on a high-pressure day they read hundreds of feet low. Only airport ids are sent. |
| **SRTM terrain** (NASA, public domain) | `feeds.low_aircraft.terrain` | 1-arc-second tiles from AWS Open Data (`elevation-tiles-prod`, skadi layout), one 1°×1° tile (~6.5 MB) downloaded once to `~/Library/Caches/jarvis/feeds/terrain/` and read locally, so a low aircraft's height is measured over the ground under it rather than at the house's elevation (which matters on a hillside). Only the tile name is sent. If a tile can't be fetched, `home_elevation_ft` is the ground and the download is retried hourly. |
| **Launch Library 2** | `feeds.launches` | Upcoming launches from `location_ids` (11 = Vandenberg). A launch that should be visible (dark or twilight sky at home, by the sun's altitude) gets a heads-up `lead_minutes` ahead with the compass direction; twilight launches are flagged for the glowing plume. Free tier 15 requests/hour: polled every 2 h, every 10 min within 3 h of a launch. |
| **Mail** (JarvisContext) | `feeds.mail_watch` | Messages from chosen senders only, in the inbox and Trash (`mailboxes`; alerts are often read and deleted quickly), last `days`. `rules` are tried in order: `sender` substring, optional `subject` regex, event `kind`, `urgent_words` that make it `<kind>_urgent`, `dedupe` (one announcement per cooldown for the rule), `subject_strip` (regex for list prefixes), `summary: false` (don't append the first sentences of the message). The summary skips agency boilerplate (Everbridge's "powered by" line, "SMC Alert:" / "ALERTSF:" lead-ins), ends a headline line on its own instead of running it into the next sentence, and skips a sentence or headline that only repeats the subject; a bare subject ("Flood Advisory", or just the system's name) is replaced by the message's opening sentence, and dates like "until 11/20" are spoken as "until November 20". A kind without an alert rule is listed in briefings only. E.g. county and city emergency alerts (Rave, Everbridge/AlertSF), police notices (alerts spoken, community messages in briefings), "UPS: Package Scheduled for Delivery Today" (with the delivery window). A message Jarvis first sees more than `announce_within_minutes` (60) after Mail received it, because Mail or the helper stalled, is listed in briefings but not announced, unless it is urgent. A rule with `format: oci` reads Oracle Cloud alarm, event and announcement emails instead (see [Oracle Cloud alerts](#oracle-cloud-alerts)). Needs Mail running; add a watchdog source `health: mail_watch` to hear when it stops working. |
| **GDACS** (UN / EC) | `feeds.gdacs` | Global disaster alerts (cyclones, floods, volcanoes, droughts, wildfires, tsunamis) rated Green/Orange/Red. Events at `levels` (Red) are announced, once per level; current Orange/Red ones are in briefings and on the HUD. Public RSS. |
| **USGS significant earthquakes** | `feeds.world_quakes` | Worldwide, with the PAGER impact rating: orange (significant casualties/damage likely) and red are announced, with a tsunami flag; M6+ of the last 24 h in briefings. Public. |
| **NOAA tsunami warning centers** | `feeds.tsunami` | NTWC (US/Canada coasts) and PTWC (Pacific) bulletins: warnings, advisories and watches are announced; one naming `local_words` (California) is urgent on every speaker. Public. |
| **Breaking news** | `feeds.breaking_news` | New headlines from a few outlets (BBC World, NPR, the New York Times) every 10 minutes, scored 0–10 by the LLM (no web search; strict rubric in `world.py`). A story is announced once when it scores at least `threshold` (9) and `corroborate` (2) outlets carry it within `window_minutes`; 8+ stories go in briefings. Only new headlines are sent, so it costs cents a day. |
| **US State Department** | `feeds.travel_advisories` | Travel advisory levels for `countries` and any country named in a calendar event (today/tomorrow): a level going up to `alert_level` or higher is announced; trip countries are in briefings. Public RSS. |
| **Cloud status pages** | `feeds.cloud_status` | Major incidents only: AWS "Service disruption", Google Cloud high severity, Cloudflare major/critical, Azure (lists only broad incidents), OCI incidents across multiple regions. |
| **Web search** | via the LLM | news, forecast, markets, PG&E outages/PSPS, fire weather (backstop) |

### Internet monitoring

Internet reachability comes from telegraf ping data on MQTT (`ping_ping`: about two single
pings a second to 1.1.1.1 from another machine on the network), configured under
`mqtt.internet`:

- **Down:** no replies for 15 seconds. **Back up:** 10 replies in a row; Jarvis says how long
  the outage lasted.
- **Degraded:** 10% or more packet loss, or 150 ms or more average latency, over 5 minutes.
- **No ping data:** if the ping data stops for 3 minutes, Jarvis reports that as a
  ping-collector problem, not an internet outage.

A gateway WAN port counts as offline only when its link drops (cable or modem). The ping goes
out through whichever WAN is working, so it shows whether the house has internet, not which
WAN link is up.

### Watchdog

`watchdog.sources` lists what should keep reporting. Each source is one of `mqtt: <topic
pattern>` (home broker), `scanner: rf|rid|wifi|rc900|any`, `airspace_sensor: <sensor id>`
(its `last_observation_at`), or `health: <name>` (a Jarvis health record, see `jarvis status`),
with `quiet_minutes`. An `mqtt` source can also name a `field` (dotted, as in `mqtt.topics`):
only messages that hold that reading count, so a weather station whose cloud service answers
without any readings is still quiet. Jarvis says when a source goes quiet and when it is back, once per
outage; sources that go quiet together are named in one sentence. A source whose connection
is itself down (broker disconnected, airspace API failing) isn't judged, so a broken link is
one alert. Quiet sources also show on the HUD and are listed in the next briefing. A retained
message the broker sends again (after a reconnect, or the hourly discovery window) counts as
neither new data nor silence: the source keeps the time it was last heard live.

### Vehicles

From the Tesla `vehicle_data` payloads already in `mqtt.topics`: a software update that is
ready (`available`/`scheduled`) is announced once per version; a tire `tire_low_percent`
below the car's recommended cold pressure (or with a TPMS warning) is announced once and
re-armed when the tires are back within half that. Both are listed in briefings and flagged
on the HUD while they last.

### Servers: daily patch check

`infrastructure` (`infra.py`) logs in to each of your servers once a day over SSH and asks, without
changing anything:

- how many package updates are waiting (`dnf`/`yum check-update`) and how many of them are security updates;
- whether Ksplice is set up, and how many live kernel (and user-space) updates are waiting;
- how full the root disk is, the uptime, and whether the system recommends a reboot.

The hosts are the ones listed under `hosts`, plus, with `oci.profiles`, every running instance the OCI
command line tool finds for those profiles in every region the tenancy subscribes to (reached at its
public address). `names:` shows such an instance under a name of your own (`DEFAULT/web-01: storefront`,
or just the instance name for any profile) without renaming it in the cloud; `skip:` leaves hosts out by the
name shown. Each needs a key-based login that works without a prompt and passwordless `sudo`.
A host seen for the first time has its SSH host key accepted once; a changed key is refused.

When the check finishes, the result is mailed to `email.to` (or to `email_reports.to`) with the worst
hosts first, and the display lists the hosts in its Network and Infrastructure panel. A morning the
Mac was off is caught up when Jarvis next runs.

| Shown as | Meaning |
|---|---|
| red, `disk 98%` or `down` | the root disk is at `disk_crit_percent` (97) or more, or a host that used to answer no longer does |
| amber, a number | that many security updates are waiting |
| amber, `k5` | only Ksplice updates are waiting (5 of them) |
| amber, `?` or `k?` | the host could not say (the package query failed, or Ksplice has no update list) |
| amber, `disk 92%` | the root disk is at `disk_warn_percent` (90) or more |
| green, `ok` | nothing security-relevant is waiting |

A failed query is reported as unknown, never as "nothing waiting". On a host with less than `min_free_mb`
(2000) free on the root disk the package query is left out altogether, because it refreshes repository data
there; such a host shows `?` until it has room again. Instances without a public address,
and hosts that never answered, are listed in the mail under "Not checked" and left off the display.
Run it by hand with `./jarvis hosts` (add `--email` to mail the report).

### Servers: morning update

With `infrastructure.update.enabled`, Jarvis goes on once the check has been mailed (`infra_update.py`)
and, for every host the check reached:

1. **Cleans up** only what is safe to remove: the systemd journal is trimmed to `journal_max` (300M);
   date-stamped rotated logs under `/var/log` of `log_days` (14) or older are removed and newer ones of 1 MB
   or more compressed; compressed logs older than 30 days are removed; `/tmp` and `/var/tmp` get the
   system's own age rules (`systemd-tmpfiles --clean`); the package cache is cleaned (on a host with nothing
   to install only the downloaded packages, so its repository data stays for the next check). A log that a process
   still has open is kept, `/var/log/audit` is never touched, nor any home, application or Ksplice directory.
2. **Updates** the host when the check found something waiting (or could not tell), as a detached systemd
   job on the host, so an SSH connection that drops while OpenSSH itself is replaced does not stop it:
   `linux-firmware` first, then `dnf -y update`, then the live kernel patches (`uptrack-upgrade -y`, or
   `ksplice -y kernel upgrade`) and `ksplice -y user upgrade` when user-space updates are waiting.
   The job's log is `/var/log/pkg-update-<time>.log` on the host.
3. **Looks** afterwards, read-only: how the job ended, Ksplice (and which processes it could not patch),
   units that failed since, the default boot entry (a new Red Hat compatible kernel can become the default
   on a UEK host), free space. A job that installed nothing and applied no Ksplice patch counts as
   current, not updated.

Then the check runs again and a second mail lists, worst first, what each host got and what is still
waiting. **No host is ever rebooted** and no service is restarted by Jarvis (package scripts may restart
their own services, as `dnf` always does). Rules that keep a host safe:

- With less than `min_free_mb` (3000) free on the root disk after cleanup, the host is skipped and the
  mail shows what holds the room. The package cache is bind-mounted onto `cache_dir` (`/var/oled` on
  Oracle Cloud images) when that is a filesystem of its own with `min_cache_free_mb` (4000) free;
  otherwise `extra_free_mb_without_cache_dir` (2000) more is needed. (An install script can refresh
  repository data into the cache: more than a gigabyte on a host with many repositories.)
- With less than `min_boot_mb` (300) free on `/boot`, the update goes ahead only if every new kernel
  replaces an old one in the same transaction.
- Hosts named in `production` go last, one at a time, in that order. One is **held** when the update
  failed on a host of the same Oracle Linux major version earlier in the run.
- A host whose package manager is busy is skipped; one still running after `host_timeout_minutes` (90)
  is left to finish and reported. A failed update is not retried the same day.

Try it with `./jarvis hosts --update --dry-run` (cleanup counted, nothing changed); run it for real with
`./jarvis hosts --update [--only NAME] [--email]`. The last result is
`~/Library/Caches/jarvis/infra-update.json`.

### Oracle Cloud alerts

When a machine or database in Oracle Cloud (OCI) fails, OCI emails it and Jarvis reads the email through mail
watch. `helpers/oci_alerts_setup.py` sets OCI up, in every tenancy you name and in every region that has
machines or Autonomous Databases (plus each home region, for announcements):

```sh
python3 helpers/oci_alerts_setup.py --email you@example.com --profiles tenancy-a tenancy-b --dry-run
```

| Made in OCI | What it catches |
|---|---|
| topic `jarvis-alerts`, email to `--email` | where everything below is sent; confirm each subscription from OCI's email |
| alarm `jarvis: machine unhealthy` | `instance_status` above 0 for 5 minutes (the instance or its host has a problem) |
| alarm `jarvis: machine not reporting` | no CPU metric from the compute agent for 10 minutes (crashed, hung or stopped) |
| alarm `jarvis: database unavailable` | `DatabaseAvailability` below 1 for 5 minutes (a stopped database sends nothing, so planned stops don't fire) |
| alarm `jarvis: database storage nearly full` | `StorageUtilization` above 90% for 15 minutes |
| event rule `jarvis-alerts` | machine terminated, stopped, started or restarted, planned maintenance; database critical and warning events, stopped, deleted or restarted |
| announcement subscription `jarvis-alerts` | OCI announcements: action required, emergency maintenance and changes, service incidents |

Alarms cover the whole tenancy (root compartment and below) with one notification per resource, as
`PRETTY_JSON`. Their body starts with the resource name ("web-1: machine unhealthy (...)"); OCI does not allow
the name in the title. The script finds everything by name, so it can be run again, for instance after
adding machines in a new region. Add a mail watch rule with `format: oci`:

```yaml
    excerpt_chars: 4000          # the JSON fields can sit past the default 1500 characters
    rules:
      - {name: Oracle Cloud, sender: oci.oraclecloud.com, kind: oci, format: oci}
```

`oci_alerts.py` turns each message into a sentence ("the machine web-1 is unhealthy", "That is in the
tenancy-a tenancy, in Ashburn."):

| Kind | Sent for |
|---|---|
| `oci_alert_urgent` | a critical alarm firing (machine unhealthy or not reporting, database unavailable), a critical database event |
| `oci_alert` | warning alarms (storage), a terminated machine, planned maintenance, database warnings, announcements |
| `oci_resolved` | an alarm clearing ("the machine web-1 is healthy again") |
| briefing only | a machine stopped, started or restarted, a database stopped, deleted or restarted, any other OCI mail |

Only Notifications mail counts (sender `@notification.<region>.oci.oraclecloud.com`); Oracle's account and
advisor emails and subscription confirmations are ignored. A firing alarm is shown on the display (with the
other notices) and stays in briefings until its all-clear arrives. An OCI message Jarvis first sees more than
`announce_within_minutes` after Mail received it (Mail was closed, Jarvis was restarted) is not announced,
even a critical one; it is still shown and listed. An alarm that fired and cleared within one batch is
listed only.

## 6. Real-time alerts

Each rule in `alerts` matches an event `kind`, picks one of its `messages` at random and
speaks it on `alert_homepods` (or the rule's `homepods`/`volume`). Optional filters:
`types`, `cameras`, `ports`, `threshold`, `severities`, `events`/`exclude_events` (event names, e.g. NWS),
`max_miles`, `hours`, and
`accessory`/`room`/`characteristic`/`text` for HomeKit events. `cooldown_minutes` applies
per rule. `sms: false` keeps a rule from texting; `sms: away` texts only when nobody is home (`sms.everything` texts whatever is spoken, also for these). Phrases without per-event placeholders are synthesized once and cached
(`~/Library/Caches/jarvis/alerts/`), so they play within a couple of seconds. Alerts never
cut into a briefing: playback is serialized. Every spoken alert is logged to
`~/Library/Logs/jarvis/alerts.jsonl`, which feeds the weekly recap. Rules marked
`urgent: true` (smoke, CO, leak, battery at 30%) play even in quiet mode.

| kind | from | placeholders |
|---|---|---|
| `detection` | UniFi camera (person / motion) | `{camera} {types}` |
| `wan_offline`, `wan_online` | UniFi gateway | `{port}` |
| `alarm` | UniFi sensor | `{device} {detail}` |
| `battery_low` | Powerpack (50/30 %) | `{level} {threshold}` |
| `homekit` | HomeKit bridge | `{accessory} {room} {characteristic} {text}` |
| `drone`, `drone_sensor_offline/online` | airspace server | `{model} {distance} {near} {sensor}` |
| `scanner_drone` | RF scanner box (Remote ID) | `{drone} {model} {where} {distance} {via}` |
| `scanner_rf_drone` | RF scanner box (RF/Wi-Fi verdict; no rule by default) | `{detail}` |
| `source_quiet`, `source_back` | watchdog | `{detail} {sources} {minutes}` |
| `vehicle_update`, `vehicle_tires_low` | Tesla vehicle data | `{vehicle} {version} {status_text} {duration} {detail}` |
| `traffic_accident`, `road_closure` | 511.org | `{text} {distance} {severity}` |
| `weather_alert` | NWS (incl. emergency messages) | `{event} {severity} {until} {headline} {details}` |
| `rain_soon` | OpenWeather | `{when}` |
| `nvr_device_offline`, `nvr_device_online` | separate Protect NVR (`feeds.protect_nvr`) | `{device} {model} {device_kind} {minutes} {nvr}` |
| `internet_down`, `internet_up`, `internet_degraded` | ping data (section 5) | `{detail}` |
| `tamper` | UniFi sensor | `{device}` |
| `reading_alert` | `mqtt.topics` ranges | `{label} {value} {range}` |
| `ecoflow_ac_lost`, `ecoflow_ac_restored`, `ecoflow_fault`, `ecoflow_low` | EcoFlow | `{device} {soc} {detail}` |
| `satellite_fire` | NASA FIRMS | `{distance} {direction} {when} {satellite} {count}` |
| `space_weather_storm`, `space_weather_watch` | NOAA SWPC | `{level} {strength} {aurora} {day}` |
| `airport_ground_stop`, `airport_closure` | FAA | `{airport} {code} {until} {reason} {reason_text}` |
| `rocket_launch` | Launch Library 2 | `{rocket} {mission} {site} {time} {minutes} {direction} {show}` |
| `<kind>`, `<kind>_urgent` (e.g. `county_alert`, `police_notice`, `package_today`) | mail watch | `{subject} {detail} {window} {source}` |
| `oci_alert_urgent`, `oci_alert`, `oci_resolved` | mail watch, `format: oci` | `{subject} {detail} {where} {source}` |
| `world_disaster` | GDACS | `{level} {what} {where} {severity} {population}` |
| `world_quake` | USGS | `{magnitude} {place} {level} {impact} {tsunami}` |
| `tsunami_alert`, `tsunami_local` | NOAA | `{category} {where} {center}` |
| `breaking_news` | news triage | `{summary} {sources} {score}` |
| `travel_advisory` | State Department | `{country} {level} {text}` |
| `cloud_outage` | cloud status pages | `{provider} {title}` |
| `earthquake`, `earthquake_urgent` | USGS | `{magnitude} {distance} {direction} {place} {advice}` |
| `quake_check`, `quake_plan` | the house after an earthquake (below) | `{text}` |
| `wildfire` | NIFC | `{fire} {distance} {direction} {acres} {county}` |
| `wildfire_plan` | the wildfire plan (below) | `{text}` |
| `delivery`, `unknown_car` | what a camera saw (below) | `{company} {looks} {camera} {text}` |
| `wildlife`, `predator` | what a camera saw | `{animal} {camera} {text}` |
| `car_charge`, `car_open`, `car_house`, `car_sun`, `car_moving` | the cars (below) | `{vehicle} {text}` |
| `car_done`, `car_fire` | what Jarvis did to a car (below) | `{vehicle} {text}` |
| `unusual` | what is normal (below) | `{camera} {text}` |
| `air_quality` | IQAir | `{aqi} {band} {pollutant}` |
| `flight_restriction` | airspace server | `{restriction} {where} {until}` |
| `low_aircraft`, `aircraft_loiter` | airspace server | `{aircraft} {altitude} {distance} {direction} {minutes}` |

Each feed's first poll after install records what already exists without announcing it, so a
fresh install doesn't produce a burst of stale alerts.

### Judgment: what an alert most likely means

With `judgment.enabled`, the alert rules you name in `judgment.rules` think before they speak (`judgment.py`).
Jarvis looks at what else it knows: the events of the last hour, what it already said, a package due today, the
calendar around now, and how often the same thing happened in a day. One short model call turns that into the line:
"Someone's in the driveway, probably the delivery due today."

- It only words the alert and can never hold one back. If no good answer comes within `max_wait_seconds` (9), or the
  answer no longer says where it was, the rule's own message is spoken. Rules marked `urgent` never wait for it.
- `judgment.pictures` names cameras whose picture may go along to the model, so the line can say "a driver with two
  boxes". That sends the picture to your LLM provider; cameras that are not named are never sent. It is told not to say
  or guess who somebody is.

### Presence: is somebody home?

With `presence.enabled`, Jarvis asks your UniFi gateway once a minute which clients are on the Wi-Fi (`presence.py`; read only, the
same login as the network display's). One of `presence.phones` there means somebody is home; all of them gone for `away_minutes`
means nobody is. A light button pressed on the wall counts as well (`feeds.lutron`). iPhones often all show up as `iPhone`: name one by its
Wi-Fi address and a guest's does not count. Then the house is also "empty" when only others are home.

- **Nobody home:** only `urgent` alerts are spoken. Everything else is texted as before, and a briefing is mailed but not played.
- **Back home:** after two minutes, one to three sentences about what happened in the meantime, if anything did.
- **At home:** with `presence.rooms`, a normal alert plays only on the speakers near you: the room of the last light button of the
  past half hour, else the access point your phone uses. A place that is not listed means all speakers. With `known.people` only
  their phones count for this, so a guest's phone never moves your alerts; without it, any of `presence.phones` does.
- **"Where am I?"** (needs `known.people`): the answer comes from the access point your phone is on, since when, how strong the signal is, and
  the last light button. It is an area, not a room: one access point covers several, and a phone may keep an old one for some minutes.
- When the gateway can't be read, everything works as if somebody were home.

### What is normal

With `normal.enabled`, every person or vehicle on a camera is compared with the last six weeks in the journal (`normal.py`): on how
many days did the same thing happen within an hour of this time? Weekdays count with weekdays once there are enough of them.

- On most days: usual. An alert rule with `usual: hold` stays silent then, while somebody is home.
- On almost none: unusual. The alert says so, and a camera without a rule of its own is mentioned too (kind `unusual`).
- A camera needs `min_days` (14) of history first. Until then nothing is held back.

### Sight: who or what is it?

With `sight.enabled`, a person, vehicle or animal on one of `sight.cameras` makes Jarvis take one picture and look (`sight.py`).
A person alert waits a few seconds for it, so the line can be "UPS is in the driveway with two boxes". Deliveries, wild animals and
cars that were never here before are alerts of their own; everything it saw goes into the timeline, for questions and for the summary
when you are back. A gateway camera gives its picture over MQTT; a camera on a separate NVR (`feeds.protect_nvr.detections`) through the NVR.

- **License plates stay in the house.** `helpers/look` runs on the Mac and makes a small copy in which every text that is not a
  delivery company's name is blacked out. Every picture also gets a strip with a known word; if the reader doesn't find that word, it is
  blind, and nothing is sent. Plate-like words in the answer are removed as well.
- **Known cars** (`sight.car_cameras`): Protect reads plates on its own console. Jarvis keeps only a keyed hash of them, and learns the
  cars of the last four weeks at its first start, so your regulars are not strangers. `./jarvis cars` lists them. Give one a name:
  `./jarvis cars 1a2b3c UPS --company` for the truck that always comes, so it is recognized even in the dark, or
  `./jarvis cars 1a2b3c "Blue car" --mine` for your own.
- **Plates of strangers**: with `sight.keep_unknown_plates_days`, the plate of a car that was never here before is kept that many days, on this
  Mac only. `./jarvis cars` shows it; it is never sent, spoken or put on a display. Off by default.
- **A second look**: a truck, or somebody with a box, without a company name gets one more picture a few seconds later.
- **People** get a name only when you gave that face a name in Protect. The model is told never to describe looks or guess who it is.
- It needs macOS and the Swift compiler (Xcode or its command line tools); the helper is built at its first use.

### Known: is it you?

A person alert with `known: quiet` has nothing to say about the people in `known.people` (`known.py`). Any one of these is a clue:

- **their face**, when it has the same name in UniFi Protect (from the cameras in `sight.car_cameras`);
- **their car**: a plate that you named with `--mine`, or a Tesla that just parked at home;
- **their phone**, one device by its Wi-Fi address: it came back after at least `gone_minutes`, or it is on an access point next to that camera
  (`near`). Next to a camera counts for that camera only, and not at night, when phones change access points by themselves.

A face, a car or coming home counts for `quiet_minutes` on every camera, so somebody who comes alone in those minutes is not announced as a
person; a car that was never here before still is. With more people in the picture than are known, you hear "Someone's with you". A delivery
is always said, once per visit. By day an alert waits up to `wait_seconds` for a clue; at night, or with nobody home, it does not wait. Without
a clue, or when the gateway does not answer, it speaks. Urgent alerts and the lockdown are never held back, and what was not said is in the log with
its reason. The clues from phones need `presence`.

### Lights

Three things may switch lights (`lights.py`), and only the lights named in `feeds.lutron.may_switch`. Relays, shades and fans, and anything
in a garage or called inverter, charger, plug or outlet, are refused in the code, also when somebody adds them to that list.

- **The way out** (`lights.way_out`): a smoke or carbon monoxide alarm while it is dark turns these on, all at once. They stay on.
- **Lived in** (`lights.lived_in`): nobody home for an hour and dark: one or two of these are on, others every hour or so, until about
  `until`. Every evening is different. A light that was on already, or that somebody changed, is left alone. When you come home, what is on
  stays on.

- **Welcome** (`lights.welcome`): somebody comes home in the dark after at least half an hour: these go on, and off again after 20 minutes
  unless somebody touched them. Between 23:00 and 06:00 a car has to be back as well, because a sleeping phone can look like one that left.

### The cars

With `cars.enabled`, Jarvis reads the Tesla data that is already on the broker (`cars.py`, topics `teslaapi/vehicle_data_*`). This
part only reads; what Jarvis does to a car is the next one.

- **Log:** every trip (times, miles, battery used) and every charge goes into the timeline. Ask "how far did I drive yesterday?"; the
  weekly recap has the totals. The data has no position, so the log doesn't say where a car went.
- **Habits:** after two weeks it knows on which weekdays a car is used, when it usually leaves and how far it goes.
- **Reminders:** not plugged in at `remind_at` with less than tomorrow usually asks; a door, trunk or window open while nobody is in the car,
  at once when rain is coming; unlocked away from home; charging while the house battery is low; a full house battery with sun to spare.
- **At night:** a car that leaves home while a phone of `presence.phones` stays there is an urgent alert.
- **Home or not** comes from the Wi-Fi (`cars.wifi`, needs `presence`). A parked car sleeps and may show up there only once a day, so Jarvis
  learns each car's rhythm for a week; until then a car that is out of sight is "unknown", not "away". The wildfire plan uses it too: it doesn't send you to a car that isn't
  there without saying so. With a car on the road, the house counts as empty after four minutes instead of fifteen.

### What it does to a car

With `cars.act` (`carcare.py`), for the cars you name, it mends some things instead of only saying them:

| When | What it does | Says so |
|---|---|---|
| a window is open, and it rains or will within the hour (at your house) | closes the windows, also of a car that sleeps | yes |
| from `night` (22:00) to `night_until`, five minutes after it was last seen open | locks it and closes the windows, at most three times a night, unless the car is known to be away | in the log only |
| parked unlocked away from home for half an hour | locks it | yes |
| it charges while the house battery is low | pauses, and goes on when the house has recovered; never below `keep_percent` or what tomorrow usually asks | yes |
| the house battery is full, there is sun to spare, and it is plugged in but not charging | charges with what is left over, follows the sun, and puts the current back | in the log only |
| 40 minutes before the day's first appointment **that has a place**, or 15 before the usual time to leave (after two weeks of log) | warms or cools the cabin when it is below `cold_f` or above `hot_f`; off again when nobody leaves | yes |
| a major earthquake (`quake`, below), while it charges at home | pauses for a day, to spare the house battery; never below `keep_percent` | yes |
| a wildfire is near (`ready` or `go` in the plan below) | charges the plan's car to 100% if it is plugged in, puts `wildfire.go_to` on its screen, and puts the limit back when the fire is over (six hours at the earliest) | yes, urgent |
| lockdown (section 7) | locks, closes the windows, turns Sentry Mode on; off again afterward only where it turned it on | yes |

What fails is said the old way, as a reminder. "Says so" follows the alert rules `car_done` and `car_fire`; everything is in the timeline.

**What it can't do.** Every order goes through a small gate on the host that has the Tesla login ([tools/car-gate](tools/car-gate/README.md)). The
gate has no order to unlock, open or start a car, or to open a trunk. It reads the car again before each order and refuses while it is driving, while
somebody is in it, and, for windows, while Dog or Camp Mode is on. A trunk or a door that is open stays open: Jarvis can only tell you. The login
and the signing key never reach the Mac. `cars.act.enabled: false` turns all of it off.

### Wildfire plan

"What's the wildfire plan?" (`./jarvis ask` has no live feeds; use the question address, the console or the Siri switch) gets one plan
(`wildfire.py`): the nearest fire, whether the wind blows from it toward the house, the air, closed roads within ten miles, the house
battery, and which car to take by its range. Code makes it from readings, no model, and it says what is unknown.

It speaks up by itself (`wildfire_plan`) when a fire is within `ready_miles` (twice that with the wind toward the house), and when an
alert of the last twelve hours is about an evacuation. It doesn't know your evacuation zone and never says that it is safe to stay: the
county decides.

### After an earthquake

With `quake` (`quake.py`), for an earthquake that was strong *at your house*. `strong` and `major` are pairs of magnitude and miles, because a 5 nearby shakes a house more
than a 6 far away.

| | What it does |
|---|---|
| strong | adds to the alert to expect aftershocks; when it is dark and somebody may be home, turns on the lights of `lights.way_out` and leaves them on; a minute later says and texts what is wrong in the house, and after half an hour what is new since then |
| major | also puts a plan on every display for half an hour (gas, water, what is broken, closed roads, tsunami notices), keeps what to look for in the hazard panel for a day, and stops the cars from charging at home for a day (`cars.act`) |
| for a day after | quakes below `aftershock_magnitude` are only written down |

The check covers leak, smoke and carbon monoxide alarms, cameras, the internet and its lines, data that stopped, and the house battery. It compares with how things were before the
quake, so a camera that has been offline for a week isn't news. What can't be read is said to be unknown. It opens, unlocks and shuts off nothing.

**It is no early warning.** The USGS has a quake one and a half to three and a half minutes after it struck. The seconds of warning that phones get come from ShakeAlert, whose messages go only to
partners with a license; use the MyShake app for that. While the internet is down, Jarvis hears of no quake at all.

### Takeover: every screen shows the same scene

With `hud.focus.enabled`, a serious alert takes over all three wall displays for as long as it is spoken (`scenes.py`,
`hud/scene.html`): the radar with the satellite map and the drone marked, the camera's picture, the distance and direction of an
earthquake, the alarm and its room, or the countdown of a lockdown. It ends by itself; a click or Esc sends one display back.

- What takes over: drones, smoke, CO and leak alarms, tampering, urgent earthquakes, tsunami and emergency messages, and
  lockdowns. `hud.focus.kinds` replaces that list. A person on a camera takes over only during a lockdown, unless you add
  `detection`.
- The network, minions and droids displays are services of their own. Jarvis leaves the scene for them in
  `~/Library/Caches/jarvis/scene.json`; on the web host they read the pictures from the house display's folder, which are encrypted with
  the same key.

### Reconstruct: what happened at two o'clock?

    ./jarvis ask "What happened at 2 pm?" --lines

Jarvis puts everything the house noticed in that time on one line of time (`reconstruct.py`): people on cameras, doors and locks,
drones and aircraft, alarms, packages, new devices on the network (from the network display, section 10), and what it said or kept to itself. A model
answers from those lines only and has to name the ones it used; without an answer the timeline is summed up by code. It
understands "at two", "last night", "between 1 and 3 pm", "yesterday evening", "in the last hour", "on Tuesday"; a question
without a time is about the last 24 hours and right now. It goes back as far as the journal (`memory.retention_days`).

It knows this house and its own network only. It says "a person", never who, and it has no eyes anywhere else.

**From Siri:** make a Shortcut that asks for text, then *Get Contents of URL* `http://<this-mac>:8790/ask?token=<HUD_TOKEN>&q=<the text>`, then
*Speak Text*. The address answers in plain text and works on your own network only.

### Unknown Number: a text before you think to ask

> Leave at 7:40 instead of 8.
> (Accident at Sand Hill Road, and the dentist is at 8:30)

With `foresight.enabled`, Jarvis lays what you are about to do (calendar, reminders, a package) beside what is going on (traffic,
weather, airport notices, open doors, the home battery, the cars) every few minutes (`foresight.py`). Code decides whether there is
anything new to connect; only then does a model look, and it has to name two facts of different kinds. At most
`max_per_day` (2) texts, at least three hours apart, between `from` and `to`, never in quiet mode, always with the reason. Texts with links,
codes or orders to unlock are thrown away. It needs `sms`. Travel times are not guessed.

### Identity guard: is somebody pretending to be you?

`feeds.identity` watches the domains you name (`identity.py`) for what somebody would have to change or make to pose as you:

| Watches | Announced | Source |
|---|---|---|
| certificates | one from an issuer you never used, or for a name never seen before | public logs, through Cert Spotter |
| DNS | changed name servers, mail servers, CAA, SPF or DMARC; a host that points to a network it never pointed to | DNS over HTTPS |
| registration | another registrar, the transfer lock gone, 30 and 7 days before it runs out | RDAP |
| lookalikes | a newly registered name one slip away from yours (`examp1e.org`) | DNS over HTTPS |
| breaches | off unless you add `breaches.emails` and `HIBP_API_KEY`: **your addresses are sent to that service** | Have I Been Pwned |

The first look only learns what is normal. A DNS change counts when it is still there an hour later.

### Alerts by SMS (ClickSend)

With `sms.enabled`, every alert Jarvis speaks is also sent as a text to the numbers in
`sms.to`, through [ClickSend](https://www.clicksend.com)'s REST API. That covers alert rules
and persistent conditions (and their "resolved" follow-ups). Messages that other systems post
on `mqtt.say_topic` are texted only with `say: true`, briefings and spoken answers only with
`everything: true`. Put the account username and API key in `.env` (`CLICKSEND_USERNAME`,
`CLICKSEND_API_KEY`), then send a test:

    ./jarvis sms "Test from Jarvis"

- **Everything that is spoken:** with `everything: true` each line that goes to the speakers is
  texted as it is said: briefings, answers, messages of other systems, `./jarvis say`, a line
  that is repeated within minutes, and rules with `sms: false` or `sms: away`. Those two then
  only decide about alerts that are not spoken because nobody is home. Two things are left out:
  the short "one moment" before a briefing you ask for, and a replay. `exclude` still keeps a
  name off the phone (`exclude: [hourly]` for the hourly briefing). Set `max_chars: 0` too, or
  briefings are cut. A briefing of 1,100 characters costs eight message parts.
- **Same rules as speech:** an alert is texted when it would be spoken. Rule cooldowns apply,
  and quiet mode holds back non-urgent texts too (set `during_quiet: true` to text them
  anyway).
- **Choosing alerts:** `exclude` and `only` take rule or condition names, and `sms: false`
  on a rule keeps it off SMS.
- **Text format:** each text starts with `prefix` (default `{assistant}: `). Typographic
  quotes and dashes become plain ASCII so a message stays in the 160-character GSM alphabet;
  other letters lose their accent, and other signs become a question mark. Longer texts are cut
  at `max_chars` (306, two message parts; 0: never). What is longer than 1,200 characters goes
  out as numbered messages, because ClickSend drops everything after 1,224 characters and still
  reports success.
- **Cost guards:** the same alert text isn't sent twice within `dedupe_minutes`, and at most
  `max_per_hour` texts go out per hour (a long one counts once); the rest is still spoken.
- **Never in the way:** texts are sent in the background, so a slow or failing ClickSend
  call never delays or stops the spoken alert. Failures are logged with ClickSend's reason;
  phone numbers in the log show only their last four digits.

### Camera names

UniFi detection events carry only Protect's internal device id. Map ids to names in
`mqtt.unifi.camera_names`. To find an id, open the camera in the Protect web UI; the URL ends
in `/sidepanel/device/<id>/manage`. Alternatively, run `./jarvis cameras --watch` and walk
past the camera. Names in `camera_names` always win over names UniFi sends and over the
MAC-based learning in `camera_macs`. Cameras without person detection (often older ones on
an NVR) send only motion; list them in `motion_cameras` and use a `types: [motion]` rule.

## 7. Siri and Apple Home

### "Hey Siri, turn on Hearth …" (the HomeKit accessory)

The daemon advertises a HomeKit accessory (HAP-python). Add it once: Home app → Add Accessory
→ More options → **Hearth Update** → enter `homekit.pincode`. Its switches each have their
own Siri name:

| Say "Hey Siri, turn on…" | Does |
|---|---|
| Hearth Update | the regular briefing, right now |
| Hearth Security | the security sweep: unlocked locks, open doors and gates, internet, cameras |
| Hearth Energy | Powerpack, solar, house load, battery runway, tomorrow's solar outlook |
| Hearth Quiet | no scheduled updates or non-urgent alerts until switched off or `quiet_until` |
| Hearth Lockdown | locks the house and watches it until you turn it off (below) |
| Hearth Agents | says what your Claude and Codex sessions wait for (below) |
| Hearth Wildfire | says the wildfire plan (section 6) |
| Hearth Approve, Hearth Refuse | says yes or no to the question that was just read to you |

New switches go at the end of `homekit.switches`; Apple Home picks them up after a restart, without pairing again.

A briefing switch plays a short acknowledgement, runs its broadcast and turns itself off.
Pairing state is kept in `~/Library/Application Support/jarvis/homekit.state`; deleting it
means re-pairing.

**Battery runway** (energy briefing and 21:00 update): the energy remaining divided by the
last hour's average house load, to 20% and to empty, ignoring further solar.

### Lockdown

"Hey Siri, turn on Hearth Lockdown", or `./jarvis lockdown on` (`gatekeeper.py`):

1. It counts down from ten on every display. Turning the switch off stops it.
2. It locks every lock in Apple Home and closes every garage door that Apple Home can close, and shuts Pandemonium's door to the
   internet when that is set up. A plain relay switch on a garage door is not touched: it can't tell open from closed.
3. It reads the sensors, and says and texts what is locked and what is still open. It goes by the sensors, not by what it ordered.
4. With `cars.act`, the cars are locked too, their windows closed and Sentry Mode turned on. That can take a minute, so it is said by itself.
5. Until you turn it off: a door that opens, a lock that opens or a person on a camera takes over the screens, and doors and locks are
   announced at any hour.

It can only make the house tighter. The bridge app takes one order, "secure"; there is none to unlock or to open, so
nobody on your MQTT broker can use it for that. Ending the lockdown unlocks nothing; it only lifts what it shut in Pandemonium,
never a door that you closed there yourself. Locks can always be opened by hand from the
inside. The order needs the JarvisHome bridge below, built with this version.

### A garage door

`homekit.garage_door` (`garage.py`) puts a garage door in Apple Home that opens and closes, for an opener whose button is wired to a
pulsed relay of a Lutron RadioRA 2 repeater. It is an accessory of its own: Home app → Add Accessory → More options → **Garage Door**;
its setup code is in the log at the first start. As a garage door, not a switch, it asks for an unlocked phone before it opens.

An opener has one button, and the same press opens a closed door and closes an open one. So this door needs an entry sensor on it (on a
UniFi Protect recorder, `feeds.protect_nvr`), and it moves only when that sensor is certain:

- the sensor is read again just before every press, and a door that is already where you want it is left alone, so Lockdown can ask it to
  close at any time;
- when the sensor is away, or has never reported a change, Apple Home shows "No Response" and nothing is pressed;
- while the door moves (`travel_seconds`), a second press is refused;
- a door that did not arrive shows where the sensor says it is, and the log says so.

Without a sensor, leave `sensor` out: you get **Garage Button** instead, which only needs `feeds.lutron`. It presses the opener's button once
and says nothing about where the door is. In Apple Home it is a lock, because locks ask for an unlocked phone: "unlock" presses,
and it locks itself again three seconds later. "Lock" does nothing, so Lockdown can't move the door with it. "Locked" says nothing about the garage;
leave the button out of the lock list with `exclude: [Garage Button]` on the lock line in `mqtt.topics`.

### The outlets of a Cybertruck

`homekit.car_outlet` (`car_outlet.py`) puts a Cybertruck's AC outlets in Apple Home as an outlet you turn on and off. `turns_on` says which:
`cabin`, or `cabin_and_bed`. It is an accessory of its own: Home app → Add Accessory → More options → **Cybertruck Outlet**; its setup code is in
the log at the first start. It needs the gate of `cars.act` ([tools/car-gate](tools/car-gate/README.md)), with the car under `outlets` in the gate's settings.

- Tesla doesn't publish this command. It can stop working with any update of the car.
- The car doesn't say whether its outlets are on, so Apple Home shows the last order it took. It doesn't notice when you switch them in the car or
  in the Tesla app, or when the car turns them off by itself.
- An order can take most of a minute when the car sleeps. One that is refused (it is driving, its battery is below 25% and it isn't charging)
  goes back in Apple Home, and the log says why.

### Your coding agents

With [Pandemonium](https://github.com/wcoekaer/pandemonium) running, "Hey Siri, turn on Hearth Agents" says what your Claude and Codex
sessions wait for and reads the oldest question. "Hearth Approve" or "Hearth Refuse" answers that one question, within three
minutes, once, and only when a speaker really played it. Pandemonium decides what a spoken yes may do: only commands that read, build
or test. Everything else has to be answered on a screen, and Hearth says so. Hearth never says a wake word out loud, whoever wrote the
text and however it is spelled, so that a speaker can't answer in your place. The key it uses can do nothing else and works only on your own network.

### JarvisHome: Apple Home → MQTT bridge

`helpers/JarvisHome` is a small Mac Catalyst app (HomeKit is only available to signed apps
with the HomeKit entitlement). It publishes selected characteristics to
`homekit/<home>/<room>/<accessory>/<characteristic>` (retained) and every change to
`homekit/events`. It's deliberately light on HomeKit: it watches only the types Jarvis uses,
reads each value from the device once at startup, then relies on change notifications. The
30-minute refresh uses HomeKit's cache, never device reads. Polling every characteristic
(the first version did) generated thousands of reads an hour and made HomeKit unstable.
Jarvis turns state changes on `homekit/events` (doors, locks, leak, smoke, CO) into events;
measurement changes (VOC/PM density, CO₂ level, temperature, humidity, air quality) are
kept only as values (`mqtt.homekit_measurements` sets the pattern), since a sensor's
reading can flicker hundreds of times an hour.

```bash
# .env: JARVIS_TEAM_ID (Xcode > Settings > Accounts > your team) and JARVIS_BUNDLE_PREFIX
./install.sh homekit-bridge
```

- **Xcode account:** Xcode must be signed in to that team. The bundle id is
  `$JARVIS_BUNDLE_PREFIX.jarvishome`, and automatic signing creates the Mac Catalyst
  provisioning profile.
- **Keychain:** the installer unlocks the login keychain for `codesign`; over SSH the
  keychain starts locked (`errSecInternalComponent`). If macOS wants an "allow access" click,
  do it via Screen Sharing.
- **Home access:** on first launch, approve *"JarvisHome would like to access your home data"*
  on the Mac's screen, then press Enter in the installer.
- **Launching:** launchd starts the app through `open -W`. A Catalyst app exec'd directly by
  launchd aborts with `_mainSceneIdentifier should have been set`.

**Bridge topics besides the accessory values** (all retained):

| Topic | Contents |
|---|---|
| `homekit/inventory` | every accessory as `home/room/accessory`; Jarvis prunes topics of removed ones |
| `homekit/bridge/accessories` | per accessory: manufacturer, model, firmware, reachable, bridged, service names |
| `homekit/bridge/heartbeat` | every minute: `ts`, `started_at`, `pid`, `authorized`, `homes`, `accessories`, `watched`, `notifications` (count since start), `last_notification_at`, `last_notification` |

**Watchdog** (`com.jarvis.homekit-watchdog`, `helpers/homekit_watchdog.py`): launchd's
KeepAlive only covers a crash. The watchdog also restarts the bridge when it hangs or stops
publishing, or when HomeKit stops delivering change notifications (seen after Home
configuration syncs: values change in Home but no notification reaches the bridge). A
fresh start reads every value once and subscribes again. It restarts the app when:

- the process has been gone for 2 minutes and launchd hasn't brought it back,
- there's been no heartbeat for 5 minutes (`--heartbeat-minutes`), or
- there's been no change notification for 6 hours (`--stall-hours`; `0` turns this off). In a
  house where nothing changes for 6 hours, this means one restart, with one read per
  characteristic, every 6 hours.

A bridge build without the heartbeat is judged by its 30-minute snapshot instead
(`--quiet-minutes`, 40). It never judges while its own broker connection is down or less
than 5 minutes old, gives a restarted bridge 10 minutes (`--grace-minutes`), and restarts
it at most 3 times an hour (`--max-per-hour`). It restarts the bridge by quitting the app
and letting `open -W` exit; killing `open` would leave the app running. Each restart goes
to `~/Library/Logs/jarvis/homekit-watchdog.log` and is published retained on
`jarvis/homekit-watchdog`. `./install.sh homekit-bridge` installs the watchdog too, and
`./install.sh homekit-watchdog` installs it on its own. Add `--dry-run` to log decisions
without restarting.

### Speakers that require pairing (HomeView, Apple TV)

HomePods accept Jarvis's audio without pairing (`./jarvis devices` shows them as
`streamable`). Devices with a screen, such as Apple TV and HomeView, advertise "one-time
pairing required" under HomeKit access control. `./jarvis pair "<name>"` runs AirPlay PIN
pairing and saves the credentials in
`~/Library/Application Support/jarvis/airplay-credentials.json` (mode 600), which playback
then uses. HomeView didn't show a PIN for this pairing and kept refusing audio with HTTP 470
("Connection Authorization Required"), even with *Allow Speaker & TV Access* set to
"Everyone". So for now, use HomePods (or other open AirPlay speakers) for Jarvis.

## 8. Calendar, Reminders, Mail (JarvisContext)

macOS grants Calendar and Reminders access only to an app bundle that can show a permission
prompt, which the boot-time daemon can't. `helpers/JarvisContext` is a tiny Swift app, run
every 5 minutes in your login session by `./install.sh context`. It writes
`~/Library/Caches/jarvis/context.json` (events through tomorrow, reminders due or overdue,
Mail unread count). Data older than 30 minutes is ignored. Rebuilding changes its ad-hoc
signature, so macOS asks for permission again (`./helpers/build-context.sh`; the agent picks up
the new build on its next run).

**Mail watch:** with `feeds.mail_watch`, the daemon writes the watched senders to
`~/Library/Caches/jarvis/mail-watch.json`; the helper then adds the inbox messages from just
those senders in the last `days`, from the inbox and Trash by default (id, subject, sender,
received, a short excerpt), to the snapshot as `mail_watch`. Nothing else from Mail is read.
Keep sender patterns specific (a full address): Mail fetches each matching message's text,
which for a large IMAP Trash can take minutes. Mail must be running, and macOS asks
once for permission to control Mail.

## 9. Make Jarvis speak from anything on MQTT

    mosquitto_pub -t jarvis/say -m "Dinner is ready"
    mosquitto_pub -t jarvis/say -m '{"text": "The gate is open", "homepods": ["Kitchen"], "urgent": true}'
    mosquitto_pub -t jarvis/brief -m energy      # run a briefing now (default: the regular one)

Messages on `jarvis/say` respect quiet mode unless `"urgent": true` is set.

## 10. Services, files, operations

| | |
|---|---|
| `com.jarvis.homepod` | the daemon (`/Library/LaunchDaemons`, or a LaunchAgent with `./install.sh agent`) |
| `com.jarvis.context` | JarvisContext, every 5 min (LaunchAgent) |
| `com.jarvis.homekit` | JarvisHome bridge (LaunchAgent, kept alive) |
| `com.jarvis.homekit-watchdog` | restarts the bridge when it dies, hangs or HomeKit notifications stall (LaunchAgent) |
| `com.jarvis.netwatch` | the network display (LaunchAgent, kept alive; `netwatch.log`) |
| `com.jarvis.minions` | the minions display (LaunchAgent, kept alive; `minions.log`) |
| `com.jarvis.droids` | the droids display (LaunchAgent, kept alive; `droids.log`) |
| `~/Library/Logs/jarvis/` | `jarvis.log`, `scripts/` (text of every briefing), `alerts.jsonl`, helper logs |
| `~/Library/Caches/jarvis/` | MQTT values and topic catalog, UniFi/energy/airspace/traffic state, `feeds/`, alert audio |

```bash
./install.sh status | restart | uninstall
./jarvis next                      # upcoming broadcasts
./jarvis cameras [--watch]         # cameras seen in detections
./jarvis hosts [--email]           # check the servers now (infrastructure:)
./jarvis hosts --update [--dry-run] [--only NAME] [--email]   # then clean up and update them, no reboots
tail -f ~/Library/Logs/jarvis/jarvis.log
```

Typical load: the broker carries tens of thousands of messages an hour. Jarvis keeps the
latest values in memory and does real work only when it speaks (about one briefing an hour
plus a handful of alerts a day).

### Energy planning, persistent conditions, and the household journal

The daemon now keeps a private SQLite journal at
`~/Library/Application Support/jarvis/journal.sqlite3`. Existing configurations work with
the defaults; copy the `memory`, `energy_planning`, and `conditions` examples when customising.
The journal stores observed events even when quiet mode suppresses speech, generated
transcripts, per-speaker playback results, condition timers, and energy samples. Retention
defaults to 90 days. Back up the journal with SQLite's backup API while Jarvis is running,
or copy the database and its WAL files with the service stopped.

**Energy planning.** Five-minute samples build hourly demand and solar profiles from the
last 21 days. Until an hour has at least three days of usable history, the projection uses
recent demand and credits no solar for that hour. The forecast includes typical, lower,
and upper battery scenarios, reserve crossings, and a configurable morning checkpoint
(07:00 by default). These ranges are scenarios, not calibrated statistical confidence
intervals. The planner assumes the off-grid power balance used by the existing tracker;
it provides advice and does not change charging or loads.

Enable `feeds.solar_weather.enabled: true` with your US `feeds.home` coordinates to use
NWS cloud cover. This adjusts the installation's observed solar profile with an explicitly
labeled heuristic; without fresh weather, forecasts use historical production. Early
learning periods and missing hours are labeled low confidence. Battery telemetry older
than 15 minutes makes the forecast unavailable. Predictions appear in energy and regular
briefings, in the dashboard, and through `./jarvis forecast`.

**Persistent conditions.** Each rule watches a specific MQTT topic or wildcard and a JSON
`field`, with one of `equals`, `above`, or `below`. `for_minutes` controls the sustained
duration before speech, `clear_minutes` debounces recovery, and `repeat_minutes` controls
follow-ups (zero means once per episode). Numeric rules support `hysteresis`.
Each matching topic has its own timer, acknowledgement, and snooze. Acknowledgement lasts
until recovery; a snooze expires after the chosen interval. Timers survive restarts, but
stale, unreachable, missing, or out-of-order readings cannot count as recovery. A gap longer
than `max_age_minutes` resets the continuous-duration timer. Optional `hours`, `homepods`,
`volume`, `urgent`, and `resolved_message` settings control delivery.

The example garage and CO₂ rules are disabled: enable them after matching their topics to
your broker. For time-bearing payloads, `observed_at` takes precedence over `ts`; use ISO 8601
with timezone or epoch seconds. Retained messages without a source timestamp have unknown
age. Rebuild the JarvisHome bridge to publish separate observation and republication times.
Cached republication is no longer treated as a new device observation; choose age limits
appropriate to sensors that report only changes.

**Briefing memory.** The model returns spoken text plus IDs of facts it actually mentioned.
Only successful deliveries mark those facts as heard, separately for each speaker. Failed
or interrupted announcements remain visible and do not suppress future coverage. Unchanged
state can be mentioned again after `memory.repeat_after_hours` (24 by default); historical
events retain their delivery history for the journal retention period. This bookkeeping
depends on the model's fact annotations and is not proof that a person heard an announcement.
Old text archives remain on disk; they are not imported as confirmed deliveries.

```bash
./jarvis status                 # source health, condition keys, upcoming broadcasts and controls
./jarvis doctor                 # dependencies, database integrity, daemon heartbeat and source health
./jarvis forecast [--json]      # projected battery, demand and solar scenarios
./jarvis history --hours 168    # transcripts and delivery results over seven days
./jarvis history --events       # observed events, including unannounced events
./jarvis dashboard              # http://127.0.0.1:8765; Ctrl-C stops the dashboard
./jarvis replay                 # repeat the most recent saved briefing
./jarvis replay <id>            # replay a specific history entry on its original speakers
./jarvis quiet on               # or off
./jarvis ack '<condition-key>'
./jarvis snooze '<condition-key>' --minutes 60
```

The dashboard is an operator view local to the Mac, with energy scenarios, health,
condition controls, upcoming broadcasts, and searchable event/delivery history. It binds
only to loopback, uses no third-party scripts, and protects control requests with a session
token. Controls are queued for the running daemon, with their result shown in the UI and
`status`. They expire after two minutes if unprocessed. Replay synthesizes the saved text
using the current voice configuration; it may use the TTS API. Replay and explicit on-demand
requests work during quiet mode. `status`, `doctor`, `history`, and `forecast` support `--json`.

After updating Python code, restart the service. The HUD/wall display, when configured,
continues to use its own port and settings.

Run the local regression suite without calling cloud APIs or playing audio:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -v
```

### Wall display (HUD)

`hud.py` and `hud/index.html` give Jarvis a wall display in the style of a holographic HUD.
The layout is a fixed 1920×1080 stage centered in the browser window, made for a 1080p screen
in full-screen mode. A smaller window (a laptop, an iPad, HomeView's 1088×1088 screen) shows
the whole stage scaled down to fit, and a phone gets one scrolling column. Each column has a
fixed height: if a panel has more than fits, its last lines fade out at the bottom.

![Jarvis wall display, rendered with demo data](docs/hud.png)

*The wall display at 1920×1080, rendered with demo data.*

It shows:

- the battery core with solar, house and battery flows and a 24-hour energy trace
- weather and indoor and outdoor air
- network and WAN status, and under it the servers from the daily patch check, worst first
- an airspace radar that reaches `feeds.low_aircraft.display_radius_miles`. In warning colors only what
  meets an alert rule: drones (amber: a sighting stays listed for `airspace.display_minutes`, 30 by
  default, with its radar dot for the first 15) and low aircraft (red: within `radius_miles` and below
  `max_altitude_ft_agl`). Everything else in the air is green, shown only and never announced: aircraft at
  any height (or below `display_max_altitude_ft_agl`, if set) and drones too far away for an alert. What
  stands on the ground and your own drone are left out;
  heights are above the ground under each aircraft, from its pressure altitude corrected with a
  nearby airport's altimeter setting (`altimeter_stations`) and SRTM terrain (`terrain`);
  optionally over a soft satellite picture of the area
- locks, open doors and camera detections, and for 30 minutes after a person alert a picture
  from that camera
- an RF scanner line under the radar (emitters, Remote ID per hour, last drone-like detection)
- hazards (earthquakes, wildfires, satellite heat detections, geomagnetic storms, airport ground
  stops/closures/delays, visible launches, tsunami bulletins, breaking news, GDACS disasters,
  major quakes worldwide, cloud outages), traffic and the cars (software update, low tires)
- a voice panel and a scrolling alert ticker

Configure it under `hud:` in `config.yaml`.

- **Local, live:** `http://<this-mac>:8790/?token=<HUD_TOKEN>`. Updates over a WebSocket every
  few seconds and reloads itself when the page file changes.
- **Remote:** with `hud.remote.enabled`, every minute Jarvis encrypts the status
  (AES-256-GCM) and uploads it with the page to a web server over SSH (`host`, `identity`,
  `path`). Open `https://<host>/<path>/#k=<HUD_REMOTE_KEY>`. The key is in the URL fragment,
  which browsers never send to the server, so the files on the server are useless without it.
  The page reloads itself when a new version is published (it watches `version.txt`).
- **Voice on the display:** tap "Tap to enable voice" once. After that each briefing plays on
  the display as it starts on the HomePods; the remote page fetches the encrypted audio.
  Browsers require that one tap, and a reload asks for it again. Limit it to certain
  broadcasts with `hud.play_broadcasts`.
- **Background music:** set `hud.music.file` to a track you have the rights to (any format
  ffmpeg reads). A ♪ button on the display starts and stops a seamless, quiet loop
  (`volume`), which dips to `duck` while Jarvis speaks. The choice is remembered per display.
  With `publish: true` the remote page gets it too, encrypted like the voice audio.
- **Satellite picture under the radar:** with `hud.radar_map.enabled`, the airspace radar lies
  over a soft satellite picture of the surroundings: north up, centered on `feeds.home`, as
  far from the center to the rim as the radar. Jarvis fetches it once (again only when the home, the
  radius or the source changes) and keeps it under `~/Library/Caches/jarvis`. The display grays, dims
  and tints it; `opacity` (0 to 1, default 0.65) sets how strongly it shows. The default source
  is USGS The National Map orthoimagery: public domain, no key, United States only. Elsewhere,
  set `source` to any service that exports an image for a Web Mercator bounding box, and
  `credit` to what its terms require (shown in the footer). The request tells that service
  where the house is. The remote page gets the picture encrypted, because it is centered on
  the house.
- **Picture of a person alert:** with `hud.camera_shots.enabled`, each alert for a person (a
  `detection` rule that fires, also in quiet mode, when nothing is spoken) puts one picture
  from that camera in the Perimeter panel, on the local display and on the remote page. Click
  it to see it large. Up to `keep` pictures are on show, the newest large and earlier ones
  small, each for `keep_minutes` (30). Then the picture is deleted on the Mac and its file on
  the web server is emptied. On the server the pictures are encrypted like the status and
  live in a fixed set of files (`shot-0.enc` and so on), so nothing accumulates there.
  The picture comes over MQTT from the UniFi Protect bridge
  ([homebridge-unifi-protect](https://github.com/hjdhjd/homebridge-unifi-protect/blob/main/docs/MQTT.md):
  `true` on `<camera MAC>/snapshot/set` makes it publish `<camera MAC>/snapshot`), so the
  camera's MAC must be in `mqtt.unifi.camera_macs`. It is taken a few seconds after the
  detection: someone who only crossed the edge of the view may already be out of it. Add
  `snapshot: false` to an alert rule to leave its cameras out.

Apple's HomeView has no third-party SDK or App Store (launch, Nov 2026): third-party
content comes only from a paired iPhone (small widgets, CarPlay audio/video apps). The
display is therefore a web page; check that HomeView's Safari keeps it on screen.

**The hidden console.** There is a small π in the corner of the local display. Control-Shift-click it (or hold it for a second and a
half on a touch screen) to see everything Jarvis hears, live, and what it makes of it: what it said, what it kept to itself and
which rule or limit was the reason. You can ask it questions there too. It needs `HUD_TOKEN`, is not on the remote page,
and leaves out whatever looks like a password, key or token. Nothing of it is written to disk.

### Robot arm on the display

With `robot.enabled`, a panel under Atmosphere shows a FANUC CRX-5iA as a small 3D drawing in the pose it has right now, and whether it
stands still, moves, has an alarm or does not answer; how far the OnRobot 2FG7 gripper is open; and who has control (`robot.py`,
`hud/robot.html`). On a day with a lot of weather the panel gets smaller: Atmosphere comes first.

- **Read only.** Jarvis asks one address, `/state` of a digital twin at `robot.url`, and has no code that sends anything to the arm or gripper.
  It is a picture, not a safety function: it can be some seconds behind.
- The twin is a separate app, not part of this repository. Its `/state` is JSON: `now`; `pose` (`at`, `data.joints`: six angles in degrees, J3 as FANUC
  reports it); `alarms` (`data`: rows with `name`); `signals` (`data`: rows of group, number, on, label); `gripper` (`data.width`, `data.grip`).
- **How often:** every 6 seconds while a display is open, every 2 while the arm moves, else once a minute for the remote page. A twin that reads the
  robot only while somebody asks is therefore kept busy as long as a display is on.
- `hud/robot-arm.json` is a simplified copy of the geometry in FANUC's [fanuc_description](https://github.com/FANUC-CORPORATION/fanuc_description), made with
  `helpers/robot_model.py`; © FANUC America Corporation and FANUC CORPORATION, Apache License 2.0 (`hud/robot-arm.LICENSE.txt`).

### Network display

`netwatch/` is a second wall display, in the same style, for the network itself: a UniFi gateway
(developed with UniFi OS 6.1 and UniFi Network 11.1) with everything attached to it. It runs as its own service, so the house
display does not depend on it and neither can disturb the other. It only reads: the one kind of
request it may send besides a GET is a search in the gateway's own logs.

![Network display, rendered with demo data](docs/network.png)

*The network display at 1920×1080, rendered with demo data: an invented house, with addresses reserved for documentation.*

With a hundred devices, the rule is that healthy things are dots and counts, and only trouble gets
a name. The display shows:

- **The network, live:** the gateway in the middle, the internet connections above it, and below it every
  switch, access point, power unit and bridge, laid out as they are wired. Dots on the lines are real
  traffic. Point at a device for its details; left alone, the display tours them.
- **Internet connections:** traffic, share of the load, latency, health checks, 5G signal, the last speed
  test, and 24 hours of traffic.
- **Hostile traffic:** connection attempts from outside that the gateway stopped, by country, service and
  source, replayed on a map; intrusion detections, honeypot hits, port scanners. What UniFi records decides
  what can be shown: attempts stopped by country blocking and intrusion prevention are recorded, those
  dropped by the default "block everything" rule are not, unless you turn on logging for it. "Home devices
  refused" is the other direction: devices at home that a rule kept away from the gateway, without the answers
  to the gateway's own device discovery (mDNS, SSDP) and ICMP, which can run to a thousand a day.
- **Alerts** with a severity, a start and a duration, and what was resolved in the last two days: devices
  offline (a dead switch is one alert that names what it cuts off), internet connections down, slow or
  failing their checks, overheating, VPN tunnels, cameras, door readers, phones and Connect displays, disks,
  a UPS on battery, a surge of attempts, intrusions, an admin who never signed in before, unusually many
  sign-ins, and home services that stop. When something cannot be read, its alerts stay as they were.
  Alerts are shown only; nothing is spoken or texted.
- **Updates waiting** for UniFi OS, devices, Homebridge and Home Assistant.
- **Home services** (`netwatch.services`), Wi-Fi airtime, UniFi apps, power, and the network log.

Set it up:

1. Create a local UniFi account and put it in `.env` (`UNIFI_HOST`, `UNIFI_USERNAME`,
   `UNIFI_PASSWORD`). The service only reads, so try the View Only role first (not tested yet).
2. Fill in `netwatch:` in `config.yaml`. `.venv/bin/python -m netwatch --once` checks everything once
   and prints the result.
3. `./install.sh netwatch` (run it again after a change to the settings or the code). If macOS asks
   whether Python may find devices on your local network, allow it.

- **Local, live:** `http://<this-mac>:8792/?token=<HUD_TOKEN>`.
- **Remote:** with `netwatch.remote.enabled`, the page and an encrypted snapshot go to a web folder of
  their own, with the same key as the house display: `https://<host>/<path>/#k=<HUD_REMOTE_KEY>`. The
  service notices when someone has the page open (from the time the web server last read the snapshot; the
  file system must record access times). It then follows the gateway's event stream and uploads every
  5 seconds; otherwise it polls every 20 seconds and uploads every 30. Make the folder first, and
  make it writable for the account used.

### Minions display

`minions/` is a third wall display, for whoever runs so many Claude Code and Codex sessions, on so many
machines, that it is hard to keep track of them. It answers three questions: who is waiting for me, what is
everybody doing, and how long will my subscriptions last. It is a service of its own, like the network display.

![Minions display, rendered with demo data](docs/minions.png)

*The minions display at 1920×1080, rendered with demo data.*

- **The stage:** every machine is a platform, and every open session a little winged daemon above it. One with
  an ember wing is Claude, one with blue fur and a violet wing is Codex. At work it writes in its book, and its
  eyes glow green; when it is done it smiles under a check mark; when it asks you something it waves its quill,
  in amber; while a command it started runs, a ring turns above it; after 12 hours without you it sleeps. Tiny
  daemons around it are its helpers (subagents). The dots that come down from Claude and Codex are tokens, more of
  them for more tokens. The rim of a platform shows the load of the machine. The display goes round and lets
  everybody say what they are doing. Point at a daemon to hold that, or click it.
- **Your turn:** questions first, then what is done, with the last words of each. Sessions untouched for 12 hours
  are listed as parked, and those that were closed in the last two days follow below.
- **At work:** project, machine, model, what it does right now and for how long, helpers, tokens today, context
  size, processor use. A session that has written nothing for 20 minutes gets a remark.
- **One session up close** (click it anywhere): all of the above, its last words, and the command that opens it
  again in a terminal, over SSH when it lives elsewhere.
- **Not what you typed:** your own messages never leave the machine they were typed on. Codex uses your first message
  as the title until a session has a name; such a session is listed as "Untitled session in" its project.
- **Limits:** every subscription apart, also when you switch between accounts: how much is used, where it is in
  use, when it resets, and whether it lasts until then at this pace. The notch on the bar is how much of the time is over.
- **Tokens** per day, project and 10 minutes, and who used them. Counted are new tokens (input read for the first
  time, and output); what came from the cache is shown apart, because it is thirty times as much.
- **Machines:** load, memory, fullest disk, the desktop apps, and programs that closed sessions left running.

Set it up:

1. Every other machine needs `python3` (3.9 or newer) and an SSH login without a password. Nothing is installed there.
2. Fill in `minions:` in `config.yaml`. `.venv/bin/python -m minions --once` asks every machine once and prints the result.
3. `./install.sh minions` (run it again after a change to the settings or the code).

- **Local, live:** `http://<this-mac>:8794/?token=<HUD_TOKEN>`.
- **Remote:** with `minions.remote.enabled`, as for the network display: a web folder of its own, and the same key,
  `https://<host>/<path>/#k=<HUD_REMOTE_KEY>`. While someone looks, machines are asked every 4 seconds, otherwise every 30.

How it knows, and what it cannot know:

- `minions/probe.py` runs on each machine for as long as the connection lasts. It reads the session files and
  transcripts under `~/.claude` and `~/.codex` and the process list, never your sign-ins, and it writes nothing. These
  files are not a documented interface: an update of Claude Code or Codex can change them. (Developed with Claude Code 2.1.356.)
- Codex notes its limits with every answer. Claude Code reads them when a session starts; until the next one, the
  display moves the figure on with the tokens used since, and says "about".
- An account's limits are known only while it is in use. After you switch, the last figures stay until they expire.
- Conversations in the Claude and ChatGPT apps are not kept in readable form on the Mac. The display shows that the
  apps are open, and the coding sessions started in them.

### Droids display

`droids/` is a fourth wall display, for the robots in the house: a humanoid (Unitree R1) on the left, a robot arm
(FANUC CRX with an OnRobot gripper) on the right. Both are shown live and in 3D, with every reading they give. It is a service
of its own, like the network and minions displays, and it only reads: nothing on the page can move a robot.

![Droids display, rendered with demo data](docs/droids.png)

*The droids display at 1920×1080, rendered with demo data.*

- **In 3D:** the robot in its present pose. It swings slowly; drag to turn it, double-click to let it swing again. Point at
  a joint in the list to light it up in the model. The arm draws the path of its tool in the air for a minute, and what lies on its table
  stands around it.
- **Humanoid:** all 26 joints between their stops, with motor temperature and torque; battery, and how long it lasts at this pace; lean,
  acceleration, motor faults.
- **What it sees:** with a camera set up, a picture a second from the humanoid's head, over its 3D view. Click it to swap the two; on a phone it stands
  under the 3D view. It is there only while the humanoid is on, and says so when the camera is in use or gives no fresh picture.
- **Arm:** six joints and how far each can go from here, position of the tool, gripper, every signal of the controller (point at
  a lamp for its name), safety limits, alarms now and before.
- **Last 3 hours** of battery, gripper and movement. A robot that is off stays on the page, dimmed, in its last known pose.

Set it up:

1. Humanoid: `droids.r1.reader` is a command that answers each `?` on its input with one line of JSON and never sends the robot
   anything, for example over SSH on the robot's own computer. The line holds `v` (1), `age` (ms), `tick` (ms since start), `mode`, `angle`, `torque`,
   `heat` and `fault` (26 each: left leg 6, right leg 6, waist roll and yaw, left arm 5, right arm 5, head pitch and yaw), `tilt` and `accel` (3 each) and
   `battery` (`charge`, `health`, `cycles`, `current` in mA, `voltage` in mV, `heat`).
   Its camera, if you want it: `droids.r1.camera` is a second command. It answers each `?` with a line `{"v":1,"size":N}` and N bytes of JPEG,
   or with size 0 and `"why"`: `busy` or `none`. It runs only while somebody has the page open.
2. Arm: `droids.arm.url` is the digital twin, the same web app as for `robot` above.
3. Fill in `droids:` in `config.yaml`. `.venv/bin/python -m droids --once` asks both robots once and prints the result.
4. `./install.sh droids` (run it again after a change to the settings or the code).

- **Local, live:** `http://<this-mac>:8795/?token=<HUD_TOKEN>`, 0.4 seconds behind the robots.
- **Remote:** with `droids.remote.enabled`, as for the other displays: a web folder of its own, and the same key,
  `https://<host>/<path>/#k=<HUD_REMOTE_KEY>`. One upload a second while someone looks, otherwise one every 30 seconds; about 1.6 seconds behind.
  With the camera a viewer loads about 80 KB a second, 300 MB an hour.
- The models in `droids/models/` are the makers' own, with fewer triangles; see `licenses.txt` there. `three.pack` is
  three.js and the list of the arm's parts, compressed. After changing one of these files, run the tests: they say what to change in `page.html`.

### Native iPhone and iPad companion

Open [ios/Jarvis.xcodeproj](ios/Jarvis.xcodeproj) in Xcode, select the **Jarvis** scheme and run on an iOS 17 or newer simulator. For a physical device, set your signing team on both Jarvis and JarvisShare. Choose an available app bundle identifier, its matching .Share child identifier, and a registered App Group shared by both targets. Set JARVIS_APP_GROUP to that group in project Build Settings. The project includes the sources, assets and shared scheme.

Xcode writes your signing team into the project file. To keep it out of your commits, set up the `stripteam`
filter described in [.gitattributes](.gitattributes) once per clone: it blanks the team when the file is staged
and restores yours (`JARVIS_TEAM_ID` in `.env`) on checkout.

Journey and Guard share a private offline arrival plan. **Something changed** helps revise a pickup or find another accessible route. **I feel overwhelmed** switches to one readable action. Three fictional drills let you practice both branches of a change. [Personal safety features and optional pickup-reply setup](docs/personal-safety.md#arrival-changes-and-personal-awareness).

**Try it locally.** On first launch, **Now → Preview household drill** shows a sample incident and its evidence. For an end-to-end simulator drill, run `.venv/bin/python drills.py --serve` on the Mac. Paste its disposable pairing link in the app’s Connection settings. This service uses a temporary database, simulated readings and a simulated SMS provider. Stop it with Ctrl-C during a local check-in to test the offline experience.

**Pair with your Jarvis daemon.**

1. Add the following block to your private `config.yaml`. Keep the contact map empty to use local reminders only.

   ```yaml
   mobile:
     enabled: true
     port: 8791
     trusted_contacts: {}
     # To authorize an SMS recipient, use a name and a quoted international number.
     # trusted_contacts: {"Chosen contact": "+15555550123"}
   ```

2. Apply the configuration using `./install.sh restart` for a launchd install, or restart your foreground `./jarvis run`. The companion uses its own TLS listener. It works with the wall HUD disabled. Trusted-contact SMS uses the ClickSend credentials in the daemon’s environment.
3. Run `./jarvis mobile-pair "My iPhone"` as the account that owns the Jarvis journal. Paste the **entire private link** into **Connection → Pair with Mac**. The link contains a device credential and the fingerprint of the Mac’s TLS certificate. Use `--host hostname` to select an address reachable from the phone. The phone stores the credential in Keychain. Add `--read-only` when pairing a device that should only view household data.
4. For access away from home, use a reachable paired address over your private network or enter your existing encrypted HUD link under **Encrypted remote display**. The mirror supplies read-only snapshots. Commands and server check-ins use the paired connection.
5. Use `./jarvis mobile-devices` and `./jarvis mobile-revoke DEVICE_ID` on the Mac to revoke access and cancel armed plans for a lost phone. A message already submitted can still arrive.

**Household observations.** The wall HUD shows source coverage and timestamps in each panel. Open the journal dashboard or the phone timeline for related observations, estimates and recoveries. The Home battery reserve incident opens at the configured planning reserve and closes on a fresh reading three percentage points higher. A low battery alone cannot establish a utility outage. A configured persistent condition can supply a separate observed outage. The Mac dashboard also shows masked, per-recipient SMS submission results.

**Personal check-ins.** Local reminders use iOS notifications. An optional server plan records the chosen contact and deadline after explicit authorization. The phone requests reminders at the deadline, five minutes late and ten minutes late. At ten minutes late Jarvis attempts one authorized text. Older clients retain their original five-minute grace period. A deadline more than one hour overdue expires. Changing or finishing an armed plan requires confirmation from the Mac. The screen shows the last confirmed server receipt. A provider acceptance records submission. A contact can relay the code in the message so the user can confirm receipt. An interrupted submission has an unknown outcome and is never automatically retried. Server plan receipts expire after 30 days.

**Sensor alerts and the portal.** A trip with an authorized contact can report phone impacts, possible safety sounds and user-reported observations to the Mac. The Mac gives the user 30 seconds to cancel or request immediate contact notification. The encrypted web portal shows a card for each paired phone with connection freshness, warnings, check-in and contact status. Coordinates appear only for a trip whose location was explicitly shared with the portal. Motion and microphone monitoring pause when Jarvis is backgrounded or locked.

**Private notes and help.** Private notes are stored in protected files on the phone, excluded from backups, and pruned when the app opens or becomes active. Preview selected notes before sharing. **Get Help** uses native call, message and share interfaces with locally chosen numbers and locations. The departure briefing combines an Apple Maps driving estimate with dated reports for the household area.

**Leaving and reaching someone.** Open **Guard → Help me leave** for a backup ride, directions or an editable pickup request. **Rescue call** plays an immediate or delayed scripted cue with an optional animated host. For a live listener or video call, choose Phone or FaceTime. **Safe contact today** selects a direct number through local midnight. Changing an active trip’s automatic alerts requires separate confirmation from the Mac.

**Encounter reviews.** In **Timeline → Private notes**, link the observations you choose. Review their timestamps, channel and proximity, export those entries, or preview the summary before sending it to Guard.

**School and hospital help.** Open **Get Help → Get help here** for role-specific school and hospital services, family updates, staff acknowledgment and private class accountability. **Get Help → School emergency help** offers silent local guidance and U.S. emergency calling. Authorized school and district bulletins persist until an explicit all-clear. Try the fictional district, including a disconnected student and family reunification, with `.venv/bin/python drills.py --school-drill --port 18942`. Institutions issue access separately from household pairing. Staff and shared kiosks can use the browser portal. **Get Help → Oracle Radio** opens a configured Oracle workspace with the intended channel shown in Jarvis. [Institution setup, workflows and radio support](docs/institution-help.md)

**Replay and draft a handoff.** Run the following from the repository root for a synthetic reserve incident, a late observation and a rejected contact notification. The optional handoff command also accepts an authorized JSON incident with a title, timestamped entries and optional questions.

```sh
.venv/bin/python drills.py
.venv/bin/python drills.py --handoff > /tmp/jarvis-drill-incident.json
.venv/bin/python tools/handoff.py /tmp/jarvis-drill-incident.json
```

## 11. Privacy

- **Ignored by git:** `.env` (keys) and `config.yaml` (home location, device ids, HomeKit
  setup code). The repo has only `.env.example` and `config.example.yaml`.
- **Wall display:** the remote copy is encrypted end to end. The local one needs
  `HUD_TOKEN`.
- **Network display** (`netwatch`): its snapshot holds device names, your public addresses and the addresses
  of people who tried to get in, but no hardware addresses, keys or passwords. The remote copy is encrypted
  like the house display's; the local one needs `HUD_TOKEN` (without one it is served on the Mac only).
- **Minions display** (`minions`): its snapshot holds titles of sessions, the start of the agent's last answer (not
  your messages), commands, folder names, and the e-mail addresses of your subscriptions. Whatever looks like a password, key
  or token is cut out on the machine itself, before it is sent; that is a filter for known forms, not a guarantee. The remote copy is
  encrypted like the other displays', with the same key: who can open one can open all. The local one needs `HUD_TOKEN`.
- **Droids display** (`droids`): its snapshot holds the readings of both robots, names of objects on the arm's table and old alarms, with
  network addresses cut out. The page and the 3D models are public files; the snapshot is encrypted like the other displays'.
  Camera pictures (`droids.r1.camera`) are live pictures of your home for everybody who can open one of the displays. One at a time is kept, in memory only; the
  encrypted copy is on the web server only while somebody has the remote page open and the robot is on, and goes when the connection ends.
- **Radar map** (`hud.radar_map`): one request to the imagery service carries the home
  position. The picture stays on the Mac and, encrypted, on the web server.
- **Camera pictures** (`hud.camera_shots`): kept for `keep_minutes` only, on the Mac under
  `~/Library/Caches/jarvis/hud-shots` and encrypted on the web server; both copies are
  removed when the time is up, also after a restart.
- **Server check** (`infrastructure`): the script in `infra.py` (`REMOTE`) is all that runs on a host, and
  it only reads. The morning update (`infrastructure.update`, off unless enabled) changes hosts: the
  scripts in `infra_update.py` are all it runs, and they never reboot. Host names and their patch state are in the status the display gets, so they also reach
  the remote page (encrypted) and the morning mail.
- **Oracle Cloud alerts:** `helpers/oci_alerts_setup.py` only creates topics, alarms, event rules and
  announcement subscriptions; it reads nothing from machines or databases. The alert address you give it is
  stored in OCI (the email subscriptions). Names of firing resources reach the display and its remote page.
- **Sight** (`sight`, off unless enabled): one picture per look goes to your LLM provider, only from the cameras you name, with license
  plates and other text blacked out on the Mac first; it asks the provider not to store it. Jarvis keeps the description, not the picture.
- **Cars** (`cars`, off unless enabled): trips and charges are in the journal on the Mac, without places. They reach your LLM provider
  when you ask about them, and in the weekly recap. With `cars.act`, orders go to the car through Tesla. The gate never asks where a car is.
- **Presence** (`presence`, off unless enabled): when somebody came home or left, and the last access point of the phones in `known.people`, are
  in the journal on the Mac. They are not on the displays or their remote pages; with a question (`ask`) they go to your LLM provider. The summary for coming home is worded by your LLM provider from the events in between.
- **Robot arm** (`robot`, off unless enabled): its pose, alarms and gripper width are on the display and, encrypted, on its remote page. They do not go
  to your LLM provider or into the journal.
- **Questions** (`ask`): the timeline of the time you ask about goes to your LLM provider with the question: camera
  and accessory names, doors, times and what was said, no pictures.
- **Foresight** (`foresight`, off unless enabled): titles of your calendar entries and reminders of the next 18 hours go to your LLM
  provider when there is something to connect them with.
- **Identity guard** (`feeds.identity`, off unless enabled): the names of your domains, and names that look like them, go to Cert Spotter,
  an RDAP server and a DNS resolver. Email addresses leave the Mac only for the breach check, which is off unless you set it up.
- **API keys:** they never appear in logs; services whose responses echo keys are never
  logged.
- **Pairing state:** briefing text, alert history and the HomeKit pairing state stay
  under `~/Library`.

## 12. Troubleshooting

| Symptom | Fix |
|---|---|
| HomePod playback fails with `SRPClientSession.__init__() takes 2 positional arguments` | pyatv 0.18 needs `srptools<2` (pinned in requirements) |
| `atvremote` crashes with "no current event loop" on Python 3.14 | use `./jarvis devices`; Jarvis uses pyatv's API directly |
| sudo fails when run from an assistant or `!` command | run `./install.sh daemon` and `restart` in a real terminal |
| Daemon can't find HomePods when run as a LaunchAgent | approve Local Network access for Python, or use `./install.sh daemon` (launchd daemons are exempt) |
| Calendar empty | add the calendar account to this Mac (System Settings → Internet Accounts) |
| JarvisHome crash-loops | it must be launched via `open` (see section 7) |
| JarvisHome build: `No Account for Team` | sign Xcode in to the team in `JARVIS_TEAM_ID` |
| Person alerts never fire for some cameras | they send only motion; see *Camera names* |
| 511 requests skipped | the rate guard is working; see `traffic.max_requests_per_hour` |
| CAL FIRE returns 403 | expected; wildfires come from NIFC WFIGS |
| A speaker shows `needs pairing` / playback fails with HTTP 470 | screen devices (Apple TV, HomeView) need `./jarvis pair`; see section 7 |
| A HomePod is "not found on the network" | it may be installing a HomePod update or restarting after a rename; retry in a few minutes |
