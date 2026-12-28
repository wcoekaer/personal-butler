# The gate between Jarvis and the cars

`jarvis_car.py` runs on the host that has the Tesla login and Tesla's vehicle command proxy. Jarvis reaches it over SSH with a key that can start
nothing else. It takes one JSON request on standard input and answers with one line of JSON:

    {"car": "Rover", "do": "lock"}   ->   {"ok": true, "why": "", "state": {...}}

| `do` | |
|---|---|
| `look` | what the car says now; with `"wake": true` also when it sleeps |
| `lock`, `close_windows`, `sentry_on` | |
| `sentry_off` | only where this gate turned it on |
| `charge_start`, `charge_stop`, `amps` (5 to 80), `limit` (50 to 100) | numbers in `value` |
| `climate_on`, `climate_off` | |
| `route` | an address in `value`, for the car's screen |
| `outlets` | a Cybertruck's AC outlets: `off`, `cabin` or `cabin_and_bed` in `value`. Only for the cars in `outlets` of the settings |

There is nothing here to unlock, open or start a car, and no way to pass another Tesla command through. Before an order it reads the car and refuses while
it is driving or, for most orders, somebody is in it; afterward it looks whether the order shows. For `route` and `outlets` the car doesn't say, so "ok" only
means that it took the order. At most `orders_per_day` and `wakes_per_day` for each car.

## You need

- A Tesla developer application with your key on the car, and `tesla-http-proxy` from <https://github.com/teslamotors/vehicle-command> running on the host.
- For `outlets`: a proxy that knows `set_outlets`. Tesla doesn't publish that command, so its own proxy refuses it. The message is
  `SetOutletsOnOffAction`, field 80 of `VehicleAction`, in <https://github.com/Teslemetry/tesla-protocol>.
- A file with a fresh `access_token` (JSON). Something else keeps it fresh; the gate only reads it.

## Install

On the host:

    sudo install -o root -g root -m 0755 jarvis_car.py /usr/local/bin/jarvis-car
    sudo install -m 0600 /dev/null /etc/jarvis-car.json      # then fill it in:

    {"cars": {"Rover": "<its VIN>"}, "token_file": "/opt/tesla/.token", "api": "https://fleet-api.prd.na.vn.cloud.tesla.com",
     "proxy": "https://tesla-host.example.com:444", "orders_per_day": 60, "wakes_per_day": 15,
     "outlets": []}

On the Mac, make a key for this alone: `ssh-keygen -t ed25519 -N "" -f ~/.ssh/jarvis-car`. Add its public half to `~/.ssh/authorized_keys` on the host,
on one line with what it may do:

    restrict,command="sudo -n /usr/local/bin/jarvis-car" ssh-ed25519 AAAA... jarvis car gate

Try it: `echo '{"car": "Rover", "do": "look"}' | ssh -T -o IdentitiesOnly=yes -i ~/.ssh/jarvis-car opc@tesla-host.example.com`

What it did is in the system log: `journalctl -t jarvis-car`.
