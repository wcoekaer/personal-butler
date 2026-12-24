import asyncio
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import feeds
import oci_alerts
import outside

UTC = dt.timezone.utc
SENDER = "noreply@notification.us-ashburn-1.oci.oraclecloud.com"
FOOTER = ("\n\n--\nYou are receiving notifications as a subscriber to the topic: jarvis-alerts (Topic OCID: "
          "ocid1.onstopic.oc1.iad.example). \nTo stop receiving notifications from this topic, unsubscribe: "
          "https://cell1.notification.us-ashburn-1.oci.oraclecloud.com/20181201/subscriptions/x/unsubscription?token=t\n")


def alarm(kind="OK_TO_FIRING", severity="CRITICAL", what="machine unhealthy", name="web-1", dim="resourceDisplayName",
          ocid="ocid1.instance.oc1.iad.example"):
    """An alarm message as OCI sends it with PRETTY_JSON (Mail's plain-text view of the email)."""
    title = "example-tenancy Ashburn: " + what
    body = {"dedupeKey": "d-1", "title": title,
            "body": "%s: %s (OCI tenancy example-tenancy, Ashburn). Alarm query: instance_status[1m].max() > 0" % (name, what),
            "type": kind, "severity": severity, "timestamp": "2026-11-30T01:42:00Z",
            "alarmMetaData": [{"id": "ocid1.alarm.oc1.iad.example", "status": "FIRING" if "FIRING" in kind[-6:] else "OK",
                               "severity": severity, "namespace": "oci_compute_infrastructure_health",
                               "dimensions": [{dim: name, "resourceId": ocid, "region": "us-ashburn-1"}]}],
            "version": 1.7}
    return title, json.dumps(body, indent=1) + FOOTER


def event(event_type, name="web-1", compartment="Production", details=None):
    body = {"eventType": event_type, "cloudEventsVersion": "0.1", "eventTypeVersion": "2.0", "source": "ComputeApi",
            "eventTime": "2026-11-30T01:41:09Z", "contentType": "application/json",
            "data": {"compartmentId": "ocid1.compartment.oc1..example", "compartmentName": compartment,
                     "resourceName": name, "resourceId": "ocid1.instance.oc1.iad.example",
                     "additionalDetails": details or {}},
            "eventID": "e-1"}
    return "OCI Event Notification :" + event_type, json.dumps(body, indent=1).replace('": ', '" : ') + FOOTER


class ParseTests(unittest.TestCase):
    def test_a_critical_alarm_is_urgent_and_names_the_machine_and_place(self):
        n = oci_alerts.parse(*alarm(), sender=SENDER)
        self.assertEqual(n["kind"], "oci_alert_urgent")
        self.assertEqual(n["subject"], "the machine web-1 is unhealthy")
        self.assertEqual(n["detail"], "That is in the example-tenancy tenancy, in Ashburn.")
        self.assertEqual(n["firing"], n["device"])
        self.assertFalse(n["quiet"])

    def test_the_all_clear_names_the_same_alarm(self):
        fired = oci_alerts.parse(*alarm(), sender=SENDER)
        n = oci_alerts.parse(*alarm(kind="FIRING_TO_OK"), sender=SENDER)
        self.assertEqual((n["kind"], n["subject"]), ("oci_resolved", "the machine web-1 is healthy again"))
        self.assertEqual(n["cleared"], fired["firing"])

    def test_a_warning_alarm_is_not_urgent(self):
        n = oci_alerts.parse(*alarm(severity="WARNING", what="database storage over 90 percent", name="db-1",
                                    dim="resourceName"), sender=SENDER)
        self.assertEqual((n["kind"], n["subject"]), ("oci_alert", "the database db-1 is over 90 percent full"))

    def test_a_truncated_alarm_message_is_still_read(self):
        """Mail's excerpt is cut at excerpt_chars, so the JSON may not parse."""
        subject, text = alarm(what="machine not reporting")
        n = oci_alerts.parse(subject, text[:400], sender=SENDER)
        self.assertEqual(n["subject"], "the machine web-1 has stopped reporting")

    def test_an_unknown_alarm_is_said_by_its_title(self):
        subject, text = alarm(what="VPN tunnel down", name="Ridge Wireless")
        n = oci_alerts.parse(subject, text, sender=SENDER)
        self.assertEqual(n["subject"], "the VPN tunnel Ridge Wireless is down")
        subject, text = alarm(what="disk is getting full")
        self.assertEqual(oci_alerts.parse(subject, text, sender=SENDER)["subject"],
                         "web-1: disk is getting full")

    def test_a_terminated_machine_is_announced_but_a_stop_is_briefing_only(self):
        n = oci_alerts.parse(*event("com.oraclecloud.computeapi.terminateinstance.end"), sender=SENDER)
        self.assertEqual((n["kind"], n["subject"], n["quiet"]), ("oci_alert", "the machine web-1 was terminated", False))
        self.assertEqual(n["detail"], "That is in the Production compartment, in Ashburn.")
        n = oci_alerts.parse(*event("com.oraclecloud.computeapi.instanceaction.end",
                                    details={"instanceActionType": "SOFTRESET"}), sender=SENDER)
        self.assertEqual((n["subject"], n["quiet"]), ("the machine web-1 was restarted", True))

    def test_database_events(self):
        n = oci_alerts.parse(*event("com.oraclecloud.databaseservice.autonomous.database.critical", name="db-1",
                                    details={"eventName": "DatabaseDown"}), sender=SENDER)
        self.assertEqual((n["kind"], n["subject"]), ("oci_alert_urgent", "the database db-1 reported a critical event: database down"))
        n = oci_alerts.parse(*event("com.oraclecloud.databaseservice.stopautonomousdatabase.end", name="db-1"), sender=SENDER)
        self.assertEqual((n["subject"], n["quiet"]), ("the database db-1 was stopped", True))

    def test_maintenance_is_announced(self):
        n = oci_alerts.parse(*event("com.oraclecloud.computeapi.instancemaintenance"), sender=SENDER)
        self.assertEqual((n["kind"], n["subject"]), ("oci_alert", "Oracle Cloud has maintenance planned for the machine web-1"))

    def test_an_announcement(self):
        text = json.dumps({"type": "ACTION_REQUIRED", "announcementType": "ACTION_REQUIRED",
                           "summary": "Update the certificates on your load balancers",
                           "referenceTicketNumber": "a1"}, indent=1) + FOOTER
        n = oci_alerts.parse("OCI Announcement", text, sender=SENDER)
        self.assertEqual((n["kind"], n["subject"]),
                         ("oci_alert", "an announcement, action required: Update the certificates on your load balancers"))

    def test_oracle_account_mail_is_not_an_alert(self):
        """OCI's account and advisor emails come from other oci.oraclecloud.com senders."""
        self.assertIsNone(oci_alerts.parse("Verify your email to create your Oracle Cloud account", "Verify",
                                           sender="Oracle Cloud <noreply@oci.oraclecloud.com>"))
        self.assertIsNotNone(oci_alerts.parse(*alarm(), sender="Oracle <%s>" % SENDER))

    def test_confirmations_are_ignored_and_other_mail_is_briefing_only(self):
        self.assertIsNone(oci_alerts.parse("Oracle Cloud Infrastructure Notifications Service Subscription Confirmation",
                                           "Please confirm", sender=SENDER))
        n = oci_alerts.parse("Hello from a script", "plain text", sender=SENDER)
        self.assertEqual((n["subject"], n["quiet"]), ("Hello from a script", True))


class MailWatchOciTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir, feeds.STATE_DIR = feeds.STATE_DIR, Path(self.tmp.name)    # not the real saved state
        outside.MailWatch.CONTEXT = Path(self.tmp.name) / "context.json"
        outside.MailWatch.WATCH = Path(self.tmp.name) / "mail-watch.json"
        self.f = outside.MailWatch({"rules": [{"name": "Oracle Cloud", "sender": "oci.oraclecloud.com",
                                               "kind": "oci", "format": "oci"}]}, (37.0, -122.0))
        self.f.primed, self.f.events, self.f.listeners = True, [], []
        self.f.listeners.append(self.f.events.append)

    def tearDown(self):
        feeds.STATE_DIR = self.state_dir
        self.tmp.cleanup()

    def snap(self, msgs):
        outside.MailWatch.CONTEXT.write_text(json.dumps({"generated": dt.datetime.now(UTC).isoformat(), "mail_watch": msgs}))
        asyncio.run(self.f.poll(None))
        return self.f.events

    def msg(self, mid, subject_text):
        subject, text = subject_text
        return {"id": mid, "sender": SENDER, "subject": subject, "excerpt": text}

    def test_alerts_are_announced_quiet_ones_listed_and_firing_ones_on_the_hud(self):
        ev = self.snap([self.msg("1", alarm()),
                        self.msg("2", event("com.oraclecloud.computeapi.instanceaction.end", name="web-2",
                                            details={"instanceActionType": "STOP"})),
                        {"id": "3", "sender": SENDER, "subject": "Oracle Cloud Infrastructure Notifications Service "
                                                                 "Subscription Confirmation", "excerpt": "confirm"}])
        self.assertEqual([(e["kind"], e["subject"]) for e in ev], [("oci_alert_urgent", "the machine web-1 is unhealthy")])
        lines = self.f.lines(dt.datetime.now())
        self.assertIn("- Oracle Cloud email: the machine web-2 was stopped (Production compartment, Ashburn)", lines)
        self.assertFalse(any("Confirmation" in l for l in lines))
        hud = self.f.hud_items(dt.datetime.now())
        self.assertEqual(hud, [{"label": "Oracle Cloud", "value": "the machine web-1 is unhealthy (example-tenancy, Ashburn)",
                                "level": "crit"}])
        self.snap([self.msg("4", alarm(kind="FIRING_TO_OK"))])
        self.assertEqual(self.f.events[-1]["kind"], "oci_resolved")
        self.assertEqual(self.f.hud_items(dt.datetime.now()), [])

    def test_an_alarm_that_already_cleared_is_not_announced(self):
        """Mail lists the newest first, and after a pause (Mail closed, Jarvis restarted) an alarm and its
        all-clear arrive together: read in the order received, neither is announced, nothing stays firing."""
        now = dt.datetime.now().replace(microsecond=0)
        ok, fire = self.msg("2", alarm(kind="FIRING_TO_OK")), self.msg("1", alarm())
        ok["received"], fire["received"] = (now - dt.timedelta(minutes=3)).isoformat(), (now - dt.timedelta(minutes=8)).isoformat()
        self.assertEqual(self.snap([ok, fire]), [])
        self.assertEqual(self.f.hud_items(now), [])
        self.assertIn("- Oracle Cloud email: the machine web-1 is unhealthy (example-tenancy, Ashburn)", self.f.lines(now))

    def test_a_late_critical_alarm_goes_to_the_briefing_and_the_display(self):
        """Mail closed for hours, or Jarvis restarted after a new rule: a critical alarm received three hours
        ago is not announced (unlike urgent county alerts); it is shown and listed while it fires."""
        now = dt.datetime.now().replace(microsecond=0)
        m = self.msg("1", alarm())
        m["received"] = (now - dt.timedelta(hours=3)).isoformat()
        self.assertEqual(self.snap([m]), [])
        self.assertEqual(len(self.f.hud_items(now)), 1)

    # --- a machine someone terminated: it stops reporting, and that is no news ------------------
    TERMINATED = "com.oraclecloud.computeapi.terminateinstance.end"

    def said(self):
        return [(e["kind"], e["subject"]) for e in self.f.events]

    def test_a_terminated_machine_that_stops_reporting_is_not_an_alarm(self):
        self.snap([self.msg("1", event(self.TERMINATED))])
        self.snap([self.msg("2", alarm(what="machine not reporting"))])
        self.assertEqual(self.said(), [("oci_alert", "the machine web-1 was terminated")])
        self.assertEqual(self.f.hud_items(dt.datetime.now()), [])
        lines = self.f.lines(dt.datetime.now())
        self.assertEqual(lines, ["- Oracle Cloud email: the machine web-1 was terminated (Production compartment, Ashburn)"])

    def test_nor_is_it_reported_as_back_when_the_alarm_runs_out(self):
        """OCI ends the alarm of a machine that no longer exists about two hours later."""
        self.snap([self.msg("1", event(self.TERMINATED))])
        self.snap([self.msg("2", alarm(what="machine not reporting"))])
        self.snap([self.msg("3", alarm(what="machine not reporting", kind="RESET"))])
        self.snap([self.msg("4", alarm(what="machine not reporting", kind="FIRING_TO_OK"))])
        self.assertEqual(self.said(), [("oci_alert", "the machine web-1 was terminated")])

    def test_the_termination_may_arrive_after_the_alarm(self):
        """Mail lists the newest first, and the two emails can also arrive in the wrong order."""
        self.snap([self.msg("2", alarm(what="machine not reporting")), self.msg("1", event(self.TERMINATED))])
        self.assertEqual(self.said(), [("oci_alert", "the machine web-1 was terminated")])

    def test_a_termination_ends_an_alarm_that_was_already_showing(self):
        self.snap([self.msg("1", alarm(what="machine not reporting"))])
        self.assertEqual(len(self.f.hud_items(dt.datetime.now())), 1)
        self.snap([self.msg("2", event(self.TERMINATED))])
        self.assertEqual(self.f.hud_items(dt.datetime.now()), [])

    def test_a_new_machine_with_the_same_name_still_raises_alarms(self):
        self.snap([self.msg("1", event(self.TERMINATED))])
        self.snap([self.msg("2", alarm(what="machine not reporting", ocid="ocid1.instance.oc1.iad.rebuilt"))])
        self.assertEqual(self.said()[-1], ("oci_alert_urgent", "the machine web-1 has stopped reporting"))

    def test_a_termination_read_before_this_version_still_counts(self):
        """The email was read (and its id remembered) before terminated machines were tracked."""
        gone = self.msg("1", event(self.TERMINATED))
        self.f.state["seen"] = {"1": {"at": dt.datetime.now().timestamp(), "source": "Oracle Cloud", "subject": "x"}}
        self.snap([gone, self.msg("2", alarm(what="machine not reporting"))])
        self.assertEqual(self.said(), [])

    def test_a_machine_that_only_stopped_still_raises_the_alarm(self):
        self.snap([self.msg("1", event("com.oraclecloud.computeapi.instanceaction.end",
                                       details={"instanceActionType": "STOP"}))])
        self.snap([self.msg("2", alarm(what="machine not reporting"))])
        self.assertEqual(self.said(), [("oci_alert_urgent", "the machine web-1 has stopped reporting")])

    def test_a_firing_alarm_stays_in_the_briefing_until_it_clears(self):
        self.snap([self.msg("1", alarm())])
        self.f.state["seen"]["1"]["at"] -= 3 * 86400          # the email itself is old news
        self.assertIn("- Oracle Cloud alarm still firing: the machine web-1 is unhealthy (example-tenancy, Ashburn)",
                      self.f.lines(dt.datetime.now()))


if __name__ == "__main__":
    unittest.main()
