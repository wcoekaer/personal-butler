#!/usr/bin/env python3
"""Set up OCI alerting for Jarvis in every tenancy: a `jarvis-alerts` topic (email) in each region that has machines
or databases, alarms (machine unhealthy / not reporting, database unavailable / storage nearly full), an event rule
(machine terminated/stopped/rebooted, maintenance, database critical events) and, in the home region, an announcement
subscription (action required, emergency maintenance, production incidents).

Jarvis hears them through mail_watch (rule `format: oci`, see README "Oracle Cloud alerts"). Uses the OCI CLI and
its ~/.oci/config profiles; each new email subscription must be confirmed from the email OCI sends.

Idempotent: everything is found by name and created only when missing (alarms and rules are updated to the wanted
definition). Run again after adding machines or databases in a new region.

  python3 helpers/oci_alerts_setup.py --email you@example.com --profiles PROFILE [PROFILE ...] [--dry-run]
State (OCIDs, no secrets): ~/Library/Caches/jarvis/oci-alerts.json
"""
import argparse, configparser, json, os, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

EMAIL = ""                    # set from --email
TOPIC = "jarvis-alerts"
STATE = os.path.expanduser("~/Library/Caches/jarvis/oci-alerts.json")

ALARMS = {   # kind of resource -> alarms; titles use OCI dynamic variables, one notification per resource
    "vm": [
        dict(name="jarvis: machine unhealthy", namespace="oci_compute_infrastructure_health",
             query="instance_status[1m].max() > 0", pending="PT5M", severity="CRITICAL",
             what="machine unhealthy", var="resourceDisplayName"),
        dict(name="jarvis: machine not reporting", namespace="oci_computeagent",
             query="CpuUtilization[1m].absent()", pending="PT10M", severity="CRITICAL",
             what="machine not reporting", var="resourceDisplayName"),
    ],
    "adb": [
        dict(name="jarvis: database unavailable", namespace="oci_autonomous_database",
             query="DatabaseAvailability[1m].max() < 1", pending="PT5M", severity="CRITICAL",
             what="database unavailable", var="resourceName"),
        dict(name="jarvis: database storage nearly full", namespace="oci_autonomous_database",
             query="StorageUtilization[5m].max() > 90", pending="PT15M", severity="WARNING",
             what="database storage over 90 percent", var="resourceName"),
    ],
}
EVENTS = {
    "vm": ["com.oraclecloud.computeapi.terminateinstance.end", "com.oraclecloud.computeapi.instanceaction.end",
           "com.oraclecloud.computeapi.instancemaintenance"],
    "adb": ["com.oraclecloud.databaseservice.autonomous.database.critical",
            "com.oraclecloud.databaseservice.autonomous.database.warning",
            "com.oraclecloud.databaseservice.stopautonomousdatabase.end",
            "com.oraclecloud.databaseservice.deleteautonomousdatabase.end",
            "com.oraclecloud.databaseservice.restartautonomousdatabase.end"],
}
PLACES = {"eu-frankfurt-1": "Frankfurt", "us-sanjose-1": "San Jose", "us-ashburn-1": "Ashburn",
          "us-phoenix-1": "Phoenix", "uk-london-1": "London", "eu-amsterdam-1": "Amsterdam", "us-chicago-1": "Chicago"}
ANNOUNCE_TYPES = ["ACTION_REQUIRED", "EMERGENCY_MAINTENANCE", "EMERGENCY_CHANGE", "PRODUCTION_EVENT_NOTIFICATION"]


def oci(profile, region, *args, check=True):
    cmd = ["oci", "--profile", profile] + (["--region", region] if region else []) + list(args)
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        if check:
            raise RuntimeError("%s: %s" % (" ".join(args[:3]), (p.stderr.strip().splitlines() or ["?"])[-1][:300]))
        return None
    return json.loads(p.stdout)["data"] if p.stdout.strip() else None


def tenancy_of(profile):
    c = configparser.ConfigParser(); c.read(os.path.expanduser("~/.oci/config"))
    return c[profile]["tenancy"]


def discover(profile, tenancy):
    regs = oci(profile, None, "iam", "region-subscription", "list", "--tenancy-id", tenancy)
    home = [r["region-name"] for r in regs if r["is-home-region"]][0]
    def look(region):
        d = oci(profile, region, "search", "resource", "structured-search", "--limit", "500", "--query-text",
                "query instance, autonomousdatabase resources where lifeCycleState != 'TERMINATED' && "
                "lifeCycleState != 'DELETED'", check=False) or {"items": []}
        kinds = set()
        for i in d["items"]:
            kinds.add("vm" if i["resource-type"] == "Instance" else "adb")
        return region, sorted(kinds)
    with ThreadPoolExecutor(12) as pool:
        found = dict(pool.map(look, [r["region-name"] for r in regs]))
    used = {r: k for r, k in found.items() if k}
    used.setdefault(home, [])
    return home, used


def ensure_topic(profile, region, tenancy, dry):
    ts = oci(profile, region, "ons", "topic", "list", "--compartment-id", tenancy, "--name", TOPIC, "--all") or []
    ts = [t for t in ts if t["lifecycle-state"] == "ACTIVE"]
    if ts:
        tid = ts[0]["topic-id"]
    elif dry:
        return "DRY-topic", "would create"
    else:
        tid = oci(profile, region, "ons", "topic", "create", "--compartment-id", tenancy, "--name", TOPIC,
                  "--description", "Alerts for Jarvis: machine and database failures, OCI announcements")["topic-id"]
    subs = oci(profile, region, "ons", "subscription", "list", "--compartment-id", tenancy, "--topic-id", tid, "--all") or []
    mine = [s for s in subs if s["protocol"] == "EMAIL" and s["endpoint"].lower() == EMAIL.lower()]
    if not mine:
        oci(profile, region, "ons", "subscription", "create", "--compartment-id", tenancy, "--topic-id", tid,
            "--protocol", "EMAIL", "--subscription-endpoint", EMAIL)
        return tid, "created, confirmation sent"
    return tid, "subscription " + mine[0]["lifecycle-state"].lower()


def ensure_alarm(profile, region, tenancy, topic, a, dry):
    have = [x for x in (oci(profile, region, "monitoring", "alarm", "list", "--compartment-id", tenancy,
                            "--display-name", a["name"], "--all") or []) if x["lifecycle-state"] == "ACTIVE"]
    spec = ["--namespace", a["namespace"], "--query-text", a["query"], "--severity", a["severity"],
            "--pending-duration", a["pending"], "--destinations", json.dumps([topic]), "--is-enabled", "true",
            "--metric-compartment-id", tenancy, "--metric-compartment-id-in-subtree", "true",
            "--message-format", "PRETTY_JSON", "--is-notifications-per-metric-dimension-enabled", "true",
            # the subject has a 256-byte budget that OCI fills with the longest possible name, so the resource name
            # goes in the body (and the dimensions of the PRETTY_JSON message), not in the title
            "--notification-version", "1.X",
            "--notification-title", "%s %s: %s" % (profile, PLACES.get(region, region), a["what"]),
            "--body", "{{dimensions.%s}}: %s (OCI tenancy %s, %s). Alarm query: %s" % (
                a["var"], a["what"], profile, PLACES.get(region, region), a["query"])]
    if dry:
        return "would %s" % ("update" if have else "create")
    if have:
        oci(profile, region, "monitoring", "alarm", "update", "--alarm-id", have[0]["id"], "--force",
            "--display-name", a["name"], *spec)
        return "updated"
    oci(profile, region, "monitoring", "alarm", "create", "--compartment-id", tenancy, "--display-name", a["name"], *spec)
    return "created"


def ensure_rule(profile, region, tenancy, topic, kinds, dry):
    types = [t for k in kinds for t in EVENTS[k]]
    cond = json.dumps({"eventType": types})
    actions = json.dumps({"actions": [{"actionType": "ONS", "isEnabled": True, "topicId": topic,
                                       "description": "to Jarvis"}]})
    have = [r for r in (oci(profile, region, "events", "rule", "list", "--compartment-id", tenancy, "--display-name",
                            "jarvis-alerts", "--all") or []) if r["lifecycle-state"] == "ACTIVE"]
    if dry:
        return "would %s (%d event types)" % ("update" if have else "create", len(types))
    if have:
        oci(profile, region, "events", "rule", "update", "--rule-id", have[0]["id"], "--force", "--condition", cond,
            "--actions", actions, "--is-enabled", "true")
        return "updated (%d event types)" % len(types)
    oci(profile, region, "events", "rule", "create", "--compartment-id", tenancy, "--display-name", "jarvis-alerts",
        "--description", "Machine and database events for Jarvis", "--condition", cond, "--actions", actions,
        "--is-enabled", "true")
    return "created (%d event types)" % len(types)


def ensure_announcements(profile, home, tenancy, topic, dry):
    have = [s for s in ((oci(profile, home, "announce", "announcement-subscription", "list", "--compartment-id", tenancy,
                             "--all") or {}).get("items", [])) if s.get("display-name") == "jarvis-alerts"
            and s.get("lifecycle-state") == "ACTIVE"]
    if have:
        return "present"
    if dry:
        return "would create"
    groups = {t.lower().replace("_", "-"): {"filters": [{"type": "ANNOUNCEMENT_TYPE", "value": t}]} for t in ANNOUNCE_TYPES}
    oci(profile, home, "announce", "announcement-subscription", "create", "--compartment-id", tenancy,
        "--display-name", "jarvis-alerts", "--ons-topic-id", topic, "--filter-groups", json.dumps(groups),
        "--description", "Action required, emergency maintenance and production incidents, for Jarvis")
    return "created"


def main():
    global EMAIL
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--email", required=True, help="address the alert topics email (a Mail account on the Jarvis Mac)")
    ap.add_argument("--profiles", nargs="+", required=True, help="OCI CLI profiles (one per tenancy)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    EMAIL = a.email
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    for profile in a.profiles:
        tenancy = tenancy_of(profile)
        home, used = discover(profile, tenancy)
        print("== %s (home %s): %s" % (profile, home, ", ".join("%s [%s]" % (r, " ".join(k) or "announcements only")
                                                                 for r, k in sorted(used.items()))))
        st = state.setdefault(profile, {"home": home, "regions": {}}); st["home"] = home
        for region, kinds in sorted(used.items()):
            try:
                topic, how = ensure_topic(profile, region, tenancy, a.dry_run)
                print("   %-15s topic %s: %s" % (region, TOPIC, how))
                rs = st["regions"].setdefault(region, {}); rs.update(topic=topic, kinds=kinds)
                for k in kinds:
                    for al in ALARMS[k]:
                        print("   %-15s alarm %-38s %s" % (region, al["name"], ensure_alarm(profile, region, tenancy, topic, al, a.dry_run)))
                if kinds:
                    print("   %-15s event rule jarvis-alerts: %s" % (region, ensure_rule(profile, region, tenancy, topic, kinds, a.dry_run)))
                if region == home:
                    print("   %-15s announcements: %s" % (region, ensure_announcements(profile, home, tenancy, topic, a.dry_run)))
            except RuntimeError as ex:
                print("   %-15s ERROR %s" % (region, ex))
    if not a.dry_run:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump(state, open(STATE, "w"), indent=1)


if __name__ == "__main__":
    sys.exit(main())
