"""Oracle Cloud (OCI) notification emails, read by mail_watch (rule `format: oci`).

OCI Notifications emails alarm messages (PRETTY_JSON), Events rule messages (the event as JSON) and
Announcements to a topic's subscribers. parse() turns one into what Jarvis says:

  {"kind": "oci_alert_urgent" | "oci_alert" | "oci_resolved" | "oci_notice",
   "device": dedupe key, "subject": the sentence, "detail": where it is,
   "where": short place for briefings and the HUD, "quiet": True = briefing only,
   "firing": key of an alarm that started, "cleared": key of an alarm that ended,
   "machine_id": the OCID of the machine a machine alarm is about}

or None for mail that is not an alert (subscription confirmations).

Alarms are expected to follow the Jarvis convention (helpers/oci_alerts_setup.py): title
"<tenancy> <Region>: <what>" and body "<resource name>: <what> (...)". Other alarms are said by
their title. Mail's excerpt can cut the JSON off, so fields are read with patterns, not json.loads.
"""
import re
from typing import Optional

PLACES = {"us-ashburn-1": "Ashburn", "us-phoenix-1": "Phoenix", "us-sanjose-1": "San Jose",
          "us-chicago-1": "Chicago", "ca-toronto-1": "Toronto", "eu-frankfurt-1": "Frankfurt",
          "eu-amsterdam-1": "Amsterdam", "uk-london-1": "London", "eu-paris-1": "Paris",
          "ap-tokyo-1": "Tokyo", "ap-sydney-1": "Sydney", "ap-melbourne-1": "Melbourne"}

# alarm <what> (title after "Region: ") -> (firing, cleared); {n} is the resource name
ALARMS = {
    "machine unhealthy": ("the machine {n} is unhealthy", "the machine {n} is healthy again"),
    "machine not reporting": ("the machine {n} has stopped reporting", "the machine {n} is reporting again"),
    "database unavailable": ("the database {n} is unavailable", "the database {n} is available again"),
    "database storage over 90 percent": ("the database {n} is over 90 percent full",
                                         "the database {n} is back under 90 percent full"),
    "vpn tunnel down": ("the VPN tunnel {n} is down", "the VPN tunnel {n} is back up"),
}

# event type (suffix after com.oraclecloud.) -> (sentence, level); level: urgent / alert / quiet
EVENTS = {
    "computeapi.terminateinstance.end": ("the machine {n} was terminated", "alert"),
    "computeapi.instancemaintenance": ("Oracle Cloud has maintenance planned for the machine {n}", "alert"),
    "databaseservice.autonomous.database.critical": ("the database {n} reported a critical event", "urgent"),
    "databaseservice.autonomous.database.warning": ("the database {n} reported a warning", "alert"),
    "databaseservice.stopautonomousdatabase.end": ("the database {n} was stopped", "quiet"),
    "databaseservice.deleteautonomousdatabase.end": ("the database {n} was deleted", "quiet"),
    "databaseservice.restartautonomousdatabase.end": ("the database {n} was restarted", "quiet"),
}
TERMINATED = "com.oraclecloud.computeapi.terminateinstance.end"
ACTIONS = {"STOP": "stopped", "SOFTSTOP": "stopped", "START": "started", "RESET": "restarted",
           "SOFTRESET": "restarted", "REBOOTMIGRATE": "moved to new hardware"}
ANNOUNCEMENTS = {"ACTION_REQUIRED": "action required", "EMERGENCY_MAINTENANCE": "emergency maintenance",
                 "EMERGENCY_CHANGE": "emergency change", "PRODUCTION_EVENT_NOTIFICATION": "service incident",
                 "SCHEDULED_MAINTENANCE": "scheduled maintenance"}
KIND = {"urgent": "oci_alert_urgent", "alert": "oci_alert", "quiet": "oci_notice"}


def field(text: str, name: str) -> str:
    """The first string value of "name" in (possibly cut-off) JSON text, unescaped."""
    m = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % re.escape(name), text)
    return re.sub(r'\\(.)', r'\1', m.group(1)) if m else ""


def machine_id(text: str) -> str:
    """The OCID of the machine a message is about ("" when it is about something else)."""
    ocid = field(text, "resourceId")
    return ocid if ocid.startswith("ocid1.instance.") else ""


def terminated(text: str) -> str:
    """The OCID of the machine this message says was terminated, else "". An OCID is never used
    again, so whatever an alarm says about that machine afterwards is only the termination."""
    return machine_id(text) if field(text, "eventType") == TERMINATED else ""


def region_of(sender: str) -> str:
    m = re.search(r"notification\.([a-z0-9-]+)\.oci\.", sender or "")
    return PLACES.get(m.group(1), m.group(1)) if m else ""


def words(camel: str) -> str:
    """DatabaseDown -> database down"""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", camel).lower()


def notice(kind: str, device: str, subject: str, detail: str, where: str, quiet: bool = False,
           firing: Optional[str] = None, cleared: Optional[str] = None, machine: str = "") -> dict:
    return {"kind": kind, "device": device, "subject": subject, "detail": detail, "where": where,
            "quiet": quiet, "firing": firing, "cleared": cleared, "machine_id": machine}


def parse_alarm(subject: str, text: str, sender: str) -> dict:
    title = field(text, "title") or subject
    place, _, what = title.partition(": ")
    if not what:
        place, what = "", title
    body = field(text, "body")
    name = body.split(": ", 1)[0] if ": " in body else (field(text, "resourceDisplayName") or field(text, "resourceName"))
    state = field(text, "type")                    # OK_TO_FIRING, REPEAT, FIRING_TO_OK, RESET
    ended = state in ("FIRING_TO_OK", "RESET")
    phrases = ALARMS.get(what.strip().lower())
    if phrases:
        said = phrases[1 if ended else 0].format(n=name)
    else:
        said = ("%s: %s" % (name, what) if name else what) + (", back to normal" if ended else "")
    tenancy, _, region = place.partition(" ")
    region = region or region_of(sender)
    detail = ("That is in the %s tenancy, in %s." % (tenancy, region) if tenancy and region
              else "That is in %s." % region if region else "")
    where = ", ".join(x for x in (tenancy, region) if x)
    key = "oci|%s|%s|%s" % (place, what.strip().lower(), name)
    if ended:
        return notice("oci_resolved", key, said, detail, where, quiet=state == "RESET", cleared=key,
                      machine=machine_id(text))
    level = "urgent" if field(text, "severity").upper() == "CRITICAL" else "alert"
    return notice(KIND[level], key, said, detail, where, firing=key, machine=machine_id(text))


def parse_event(subject: str, text: str, sender: str) -> dict:
    etype = field(text, "eventType")
    short = etype.replace("com.oraclecloud.", "", 1)
    name = field(text, "resourceName") or "a resource"
    compartment, region = field(text, "compartmentName"), region_of(sender)
    if short == "computeapi.instanceaction.end":
        done = ACTIONS.get(field(text, "instanceActionType").upper(), "stopped or started")
        said, level = "the machine %s was %s" % (name, done), "quiet"
    elif short in EVENTS:
        said, level = EVENTS[short][0].format(n=name), EVENTS[short][1]
        if short.endswith((".critical", ".warning")) and field(text, "eventName"):
            said += ": " + words(field(text, "eventName"))
    else:
        said, level = "%s: %s" % (name, short.split(".")[-1].replace("end", "").strip(". ") or short), "quiet"
    where = ", ".join(x for x in ("%s compartment" % compartment if compartment else "", region) if x)
    detail = ("That is in the %s compartment, in %s." % (compartment, region) if compartment and region
              else "That is in the %s compartment." % compartment if compartment
              else "That is in %s." % region if region else "")
    return notice(KIND[level], "oci|%s|%s|%s" % (etype, name, field(text, "eventID")), said, detail, where,
                  quiet=level == "quiet")


def parse(subject: str, text: str, sender: str = "") -> Optional[dict]:
    subject, text = " ".join(str(subject or "").split()), str(text or "")
    # only Notifications (noreply@notification.<region>.oci.oraclecloud.com); account and advisor mail is not an alert
    if sender and not re.search(r"@notification\.[a-z0-9-]+\.oci\.oraclecloud\.com", sender, re.I):
        return None
    if re.search(r"subscription confirmation", subject, re.I):
        return None
    if '"alarmMetaData"' in text or ('"dedupeKey"' in text and '"title"' in text):
        return parse_alarm(subject, text, sender)
    if '"eventType"' in text:
        return parse_event(subject, text, sender)
    kind = field(text, "announcementType") or (field(text, "type") if '"referenceTicketNumber"' in text else "")
    if kind:
        said = "an announcement, %s: %s" % (ANNOUNCEMENTS.get(kind, words(kind)), field(text, "summary") or subject)
        return notice("oci_alert", "oci|announcement|" + (field(text, "id") or field(text, "referenceTicketNumber")),
                      said, "", region_of(sender), quiet=kind == "SCHEDULED_MAINTENANCE")
    return notice("oci_notice", "oci|mail|" + subject[:60], subject, "", region_of(sender), quiet=True)
