"""Servers: the daily patch check (infra.py), its e-mail and what the display gets."""

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import hud
import infra
import jarvis

ROOT = Path(__file__).resolve().parent.parent
DAY = dt.datetime(2026, 3, 14, 6, 30)


def answer(**over):
    """What the remote script prints on a healthy, fully patched host."""
    kv = {"os": "Oracle Linux Server 9.8", "arch": "x86_64", "host": "web1", "kernel": "6.12.0-1.el9uek.x86_64",
          "uptime_days": "12", "disk_percent": "41", "disk_free_mb": "17000", "sudo": "yes", "updates_rc": "0",
          "updates": "0", "security_rc": "0", "security": "0", "reboot_rc": "0", "ks_client": "ksplice", "ks_key": "set",
          "ks_autoinstall": "no", "ks_avail_rc": "0", "ks_avail": "0", "ks_installed": "20",
          "ks_effective": "6.12.0-1.el9uek.x86_64", "ks_user_avail": "0", "done": "1"}
    kv.update({k: str(v) for k, v in over.items()})
    return "".join("%s=%s\n" % kv_ for kv_ in kv.items())


class ReadingTheAnswer(unittest.TestCase):
    def test_counts_and_facts(self):
        r = infra.parse(answer(updates_rc=100, updates=37, security_rc=100, security=9, ks_avail=5, reboot_rc=1))
        self.assertEqual((r["updates"], r["security"], r["uptime_days"], r["reboot"]), (37, 9, 12, True))
        self.assertEqual((r["os"], r["disk"]), ("Oracle Linux Server 9.8", {"percent": 41, "free_mb": 17000}))
        self.assertEqual(r["ksplice"], {"installed": True, "configured": True, "autoinstall": False, "pending": 5,
                                        "applied": 20, "user_pending": 0, "effective": "6.12.0-1.el9uek.x86_64"})

    def test_failed_package_query_is_unknown_not_zero(self):
        r = infra.parse(answer(updates_rc=1, updates=0, security_rc=1, security=0, updates_err="Curl error (23)"))
        self.assertIsNone(r["updates"])
        self.assertIsNone(r["security"])
        self.assertIn("Curl error", r["updates_error"])

    def test_only_obsoleting_entries_mean_nothing_to_install(self):
        # a fully updated host: check-update still exits 100 because it lists an "Obsoleting Packages" section
        r = infra.parse(answer(updates_rc=100, updates=0, updates_obsoletes=1, security_rc=100, security=0, security_obsoletes=1))
        self.assertEqual((r["updates"], r["security"]), (0, 0))
        self.assertNotIn("updates_error", r)

    def test_updates_announced_but_none_listed_is_unknown(self):
        r = infra.parse(answer(updates_rc=100, updates=0, updates_obsoletes=0))
        self.assertIsNone(r["updates"])

    def test_package_check_left_out_on_a_nearly_full_disk(self):
        r = infra.parse(answer(disk_percent=95, disk_free_mb=1713, updates_rc=1, security_rc=1, updates_skip=1713))
        self.assertIsNone(r["updates"])
        level, value, notes = infra.assess(dict(r, state="ok"), {})
        self.assertEqual((level, value), ("warn", "?"))
        self.assertIn("package check not run: only 1713 MB free on the root disk", notes)

    def test_ksplice_without_an_update_list_is_unknown(self):
        r = infra.parse(answer(ks_avail_rc=1, ks_avail=0, ks_avail_msg="Unable to read the package list.|"))
        self.assertIsNone(r["ksplice"]["pending"])

    def test_host_without_ksplice(self):
        text = "".join(l + "\n" for l in answer(ks_client="none").splitlines() if not l.startswith("ks_") or l.startswith("ks_client"))
        self.assertEqual(infra.parse(text)["ksplice"], {"installed": False})

    def test_no_sudo_means_nothing_could_be_checked(self):
        r = infra.parse("os=Oracle Linux Server 9.8\narch=x86_64\nhost=web1\nkernel=k\nuptime_days=3\ndisk_percent=40\n"
                        "disk_free_mb=9000\nsudo=no\ndone=1\n")
        self.assertIsNone(r["updates"])
        self.assertIn("sudo", r["updates_error"])

    def test_cut_off_answer_is_not_trusted(self):
        with self.assertRaises(ValueError):
            infra.parse("os=Oracle Linux Server 9.8\nsudo=yes\nupdates_rc=0\nupdates=0\n")   # no done=1


class Judging(unittest.TestCase):
    def judge(self, **over):
        host = dict(infra.parse(answer(**over)), state="ok")
        return infra.assess(host, {})

    def test_patched_host_is_ok(self):
        self.assertEqual(self.judge()[:2], ("ok", "ok"))

    def test_security_updates_waiting(self):
        self.assertEqual(self.judge(updates_rc=100, updates=40, security_rc=100, security=9)[:2], ("warn", "9"))

    def test_other_updates_alone_are_not_a_warning(self):
        self.assertEqual(self.judge(updates_rc=100, updates=12)[:2], ("ok", "ok"))

    def test_only_ksplice_updates_waiting(self):
        self.assertEqual(self.judge(ks_avail=5, ks_user_avail=2)[:2], ("warn", "k7"))

    def test_unknown_counts_are_flagged(self):
        self.assertEqual(self.judge(updates_rc=1, security_rc=1)[:2], ("warn", "?"))
        self.assertEqual(self.judge(ks_avail_rc=1, ks_avail_msg="Unable to read the package list.")[:2], ("warn", "k?"))

    def test_full_disk_outranks_everything(self):
        level, value, notes = self.judge(disk_percent=100, disk_free_mb=170, updates_rc=1, security_rc=1)
        self.assertEqual((level, value), ("crit", "disk 100%"))
        self.assertTrue(any("170 MB free" in n for n in notes))

    def test_disk_filling_up(self):
        self.assertEqual(self.judge(disk_percent=92)[:2], ("warn", "disk 92%"))
        self.assertEqual(infra.assess(dict(infra.parse(answer(disk_percent=92)), state="ok"), {"disk_warn_percent": 95})[:2],
                         ("ok", "ok"))

    def test_host_that_stopped_answering(self):
        self.assertEqual(infra.assess({"state": "unreachable", "reason": "timed out", "last_ok": 1.0}, {})[:2], ("crit", "down"))

    def test_host_that_never_answered_is_left_out(self):
        self.assertEqual(infra.assess({"state": "unreachable", "reason": "timed out"}, {})[0], "skip")
        self.assertEqual(infra.assess({"state": "skipped", "reason": "no public address"}, {})[0], "skip")


class FakeCloud:
    """Stands in for the OCI CLI: two regions, one of them empty."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, input=None, timeout=None):
        self.calls.append(cmd)
        args = " ".join(cmd)
        if "region-subscription list" in args:
            data = [{"region-name": "us-example-1", "is-home-region": True}, {"region-name": "eu-example-1", "is-home-region": False}]
        elif "compartment list" in args:
            data = [{"id": "ocid1.tenancy.t", "name": "acme"}, {"id": "ocid1.compartment.a", "name": "Apps"}]
        elif "structured-search" in args:
            items = [] if "eu-example-1" in args else [
                {"display-name": "web1", "identifier": "ocid1.instance.1", "compartment-id": "ocid1.compartment.a", "lifecycle-state": "RUNNING"},
                {"display-name": "db1", "identifier": "ocid1.instance.2", "compartment-id": "ocid1.tenancy.t", "lifecycle-state": "Running"},
                {"display-name": "old", "identifier": "ocid1.instance.3", "compartment-id": "ocid1.compartment.a", "lifecycle-state": "TERMINATED"},
                {"display-name": "parked", "identifier": "ocid1.instance.4", "compartment-id": "ocid1.compartment.a", "lifecycle-state": "STOPPED"}]
            data = {"items": items}
        elif "list-vnics" in args:
            data = [{"public-ip": "192.0.2.11"}] if "instance.1" in args else [{"public-ip": None}]
        else:
            return 2, "", "unexpected: " + args
        return 0, json.dumps({"data": data}), ""


class FindingCloudHosts(unittest.TestCase):
    def test_every_running_instance_in_every_region(self):
        cloud = FakeCloud()
        found = infra.discover(["prod"], "oci", cloud)
        self.assertEqual([(h["name"], h["group"], h["address"]) for h in found],
                         [("db1", "prod · acme · us-example-1", None), ("web1", "prod · Apps · us-example-1", "192.0.2.11")])
        self.assertTrue(all(c[:3] == ["oci", "--profile", "prod"] for c in cloud.calls))

    def test_a_region_that_fails_is_reported_not_fatal(self):
        cloud = FakeCloud()
        real = cloud.__call__

        def flaky(cmd, input=None, timeout=None):
            if "eu-example-1" in cmd:
                return 1, "", "ServiceError: NotAuthorized"
            return real(cmd, input, timeout)
        problems = []
        found = infra.discover(["prod"], "oci", flaky, problems)
        self.assertEqual(len(found), 2)
        self.assertTrue(any("eu-example-1" in p for p in problems))


class WithDirectory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class Rig:
    """An Infrastructure whose cloud, SSH and mail are recorders."""

    def __init__(self, directory, cfg=None, answers=None):
        self.cfg = {"infrastructure": {"enabled": True, "at": "06:30", "ssh": {"user": "admin", "identity": "~/.ssh/id_test"},
                                       "email": {"to": ["ops@example.com"]},
                                       "hosts": [{"name": "web1", "host": "web1.example.com"},
                                                 {"name": "db1", "host": "192.0.2.12", "user": "dba"}]}}
        if cfg:
            self.cfg["infrastructure"].update(cfg)
        self.answers = {"web1.example.com": answer(), "192.0.2.12": answer(host="db1", updates_rc=100, updates=40, security_rc=100, security=9)}
        self.answers.update(answers or {})
        self.ssh, self.mail, self.now = [], [], DAY.timestamp()
        self.cloud = FakeCloud()
        self.infra = infra.Infrastructure(self.cfg, run=self.run, clock=lambda: self.now, directory=directory,
                                          send=lambda subject, text, html, to: self.mail.append((subject, text, html, to)))

    def run(self, cmd, input=None, timeout=None):
        if cmd[0] != "ssh":
            return self.cloud(cmd, input, timeout)
        self.ssh.append((cmd, input))
        target = cmd[-2].split("@")[-1]
        reply = self.answers.get(target)
        if reply is None:
            return 255, "", "ssh: connect to host %s port 22: Operation timed out" % target
        return 0, reply, ""


class Checking(WithDirectory):
    def test_each_host_is_asked_over_ssh_without_prompts(self):
        rig = Rig(self.dir)
        rig.infra.check_all()
        cmd, script = rig.ssh[0]
        self.assertEqual(cmd[0], "ssh")
        self.assertIn("BatchMode=yes", cmd)
        self.assertEqual(cmd[cmd.index("-i") + 1], str(Path("~/.ssh/id_test").expanduser()))
        self.assertEqual(cmd[-2:], ["admin@web1.example.com", "bash -s"])
        self.assertEqual(script, "MIN_FREE_MB=2000\n" + infra.REMOTE)
        self.assertEqual(rig.ssh[1][0][-2], "dba@192.0.2.12")

    def test_a_nearly_full_host_is_not_asked_to_refresh_its_package_data(self):
        # the refresh writes repository data to the root disk: on a full disk the check itself would do harm
        self.assertIn('if [ "$free_mb" -lt "$MIN_FREE_MB" ]', infra.REMOTE)
        rig = Rig(self.dir, {"min_free_mb": 3500})
        rig.infra.check_all()
        self.assertTrue(rig.ssh[0][1].startswith("MIN_FREE_MB=3500\n"))

    def test_the_script_sent_changes_nothing(self):
        for word in (" update", " upgrade", " install", " remove", " reboot", "shutdown", "systemctl restart", " rm "):
            self.assertNotIn(word, infra.REMOTE.replace("check-update", ""))

    def test_results_are_kept_across_a_restart(self):
        rig = Rig(self.dir)
        rig.infra.check_all()
        again = infra.Infrastructure(rig.cfg, run=rig.run, clock=lambda: rig.now, directory=self.dir)
        self.assertEqual([(h["name"], h["security"]) for h in again.hosts], [("db1", 9), ("web1", 0)])
        self.assertEqual(again.checked, DAY.timestamp())

    def test_host_that_stops_answering_is_down(self):
        rig = Rig(self.dir)
        rig.infra.check_all()
        del rig.answers["192.0.2.12"]
        rig.now += 86400
        rig.infra.check_all()
        db1 = [h for h in rig.infra.hosts if h["name"] == "db1"][0]
        self.assertEqual((db1["state"], db1["last_ok"]), ("unreachable", DAY.timestamp()))
        self.assertIn("timed out", db1["reason"])

    def test_cloud_hosts_join_the_list_and_skipped_names_do_not(self):
        rig = Rig(self.dir, {"oci": {"profiles": ["prod"]}, "skip": ["web1"]}, {"192.0.2.11": answer()})
        rig.infra.check_all()
        self.assertEqual(sorted((h["name"], h["state"]) for h in rig.infra.hosts),
                         [("db1", "ok"), ("db1", "skipped")])           # one given by hand, one in the cloud without an address
        self.assertFalse(any("192.0.2.11" in " ".join(c) for c, _ in rig.ssh))

    def test_a_cloud_instance_can_be_shown_under_another_name(self):
        # names: renames what the cloud found (profile/instance or a bare instance name); hosts given by hand keep theirs
        rig = Rig(self.dir, {"oci": {"profiles": ["prod"]}, "names": {"prod/web1": "storefront", "db1": "ledger"}},
                  {"192.0.2.11": answer()})
        rig.infra.check_all()
        self.assertEqual(sorted((h["name"], h["group"], h["state"]) for h in rig.infra.hosts),
                         [("db1", "", "ok"), ("ledger", "prod · acme · us-example-1", "skipped"),
                          ("storefront", "prod · Apps · us-example-1", "ok"), ("web1", "", "ok")])
        self.assertTrue(any(c[-2] == "admin@192.0.2.11" for c, _ in rig.ssh))   # still reached at the cloud address

    def test_a_rename_for_another_profile_changes_nothing(self):
        rig = Rig(self.dir, {"oci": {"profiles": ["prod"]}, "names": {"staging/web1": "storefront"}}, {"192.0.2.11": answer()})
        rig.infra.check_all()
        self.assertNotIn("storefront", [h["name"] for h in rig.infra.hosts])

    def test_cloud_trouble_is_remembered(self):
        rig = Rig(self.dir, {"oci": {"profiles": ["prod"]}})
        real = rig.cloud.__call__
        rig.cloud = lambda cmd, input=None, timeout=None: (1, "", "config file is invalid") if "region-subscription" in cmd else real(cmd, input, timeout)
        rig.infra.check_all()
        self.assertTrue(any("prod" in p for p in rig.infra.problems))
        self.assertEqual(len(rig.infra.hosts), 2)                       # the hosts given by hand were still checked


class Timing(WithDirectory):
    def test_due_once_a_day_after_the_set_time(self):
        rig = Rig(self.dir)
        self.assertFalse(rig.infra.due(DAY - dt.timedelta(minutes=1)))
        self.assertTrue(rig.infra.due(DAY))
        rig.infra.check_all()
        self.assertFalse(rig.infra.due(DAY + dt.timedelta(hours=5)))
        self.assertTrue(rig.infra.due(DAY + dt.timedelta(days=1)))

    def test_missed_morning_is_caught_up(self):
        rig = Rig(self.dir)
        rig.infra.check_all()
        self.assertTrue(rig.infra.due(DAY + dt.timedelta(days=1, hours=9)))   # the Mac was off at 06:30

    def test_failed_run_waits_before_trying_again(self):
        rig = Rig(self.dir)
        rig.infra.attempted = DAY.timestamp()
        self.assertFalse(rig.infra.due(DAY + dt.timedelta(minutes=30)))
        self.assertTrue(rig.infra.due(DAY + dt.timedelta(hours=2, minutes=1)))


class TheMorningMail(WithDirectory):
    def rig(self):
        rig = Rig(self.dir, answers={"192.0.2.13": answer(host="files", disk_percent=100, disk_free_mb=170, updates_rc=1, security_rc=1)})
        rig.cfg["infrastructure"]["hosts"] += [{"name": "files", "host": "192.0.2.13"}, {"name": "<lab>", "host": "192.0.2.14"}]
        rig.infra = infra.Infrastructure(rig.cfg, run=rig.run, clock=lambda: rig.now, directory=self.dir, send=lambda *a: rig.mail.append(a))
        rig.infra.check_all()
        return rig

    def test_subject_says_what_needs_attention(self):
        subject, text, html = self.rig().infra.report()
        self.assertEqual(subject, "Servers: 1 critical, 1 needs attention, 1 current")

    def test_worst_first_with_the_numbers(self):
        subject, text, html = self.rig().infra.report()
        self.assertLess(text.index("files"), text.index("db1"))
        self.assertLess(text.index("db1"), text.index("web1"))
        self.assertIn("40 updates, 9 security", text)
        self.assertIn("disk 100% full, 170 MB free", text)
        self.assertIn("Not checked", text)
        self.assertIn("timed out", text)

    def test_html_part_escapes_names(self):
        subject, text, html = self.rig().infra.report()
        self.assertIn("&lt;lab&gt;", html)
        self.assertNotIn("<lab>", html)

    def words(self, html):
        import re
        return re.sub(r"\s+", " ", re.sub(r"<style.*?</style>|<[^>]+>", " ", html, flags=re.S))

    def test_html_opens_with_the_counts(self):
        words = self.words(self.rig().infra.report()[2])
        for tile in ("1 Critical", "1 Needs attention", "1 Current", "1 Not checked"):
            self.assertIn(tile, words)
        self.assertLess(words.index("1 Critical"), words.index("files"))

    def test_html_has_a_column_for_each_figure(self):
        import re
        words = self.words(self.rig().infra.report()[2])
        for column in ("Security", "Updates", "Ksplice", "Disk", "Uptime"):
            self.assertIn(column, words)
        self.assertRegex(words, r"db1 .*?\b9\b.*?\b40\b.*?12 d")           # security, all updates, uptime
        self.assertRegex(words, r"files .*?100%")
        self.assertLess(words.index("files"), words.index("db1"))
        self.assertLess(words.index("db1"), words.index("web1"))

    def test_html_says_why_a_host_was_not_checked(self):
        words = self.words(self.rig().infra.report()[2])
        self.assertIn("timed out", words[words.index("Not checked", words.index("Uptime")):])

    def test_html_names_the_hosts_that_want_a_reboot_once(self):
        rig = self.rig()
        rig.answers["192.0.2.12"] = answer(host="db1", updates_rc=100, updates=40, security_rc=100, security=9, reboot_rc=1)
        rig.answers["web1.example.com"] = answer(reboot_rc=1)
        rig.infra.check_all()
        words = self.words(rig.infra.report()[2])
        self.assertIn("A reboot is recommended on 2 hosts: db1, web1", words)
        self.assertEqual(words.count("eboot"), 1)

    def test_html_keeps_a_failed_check_short(self):
        rig = self.rig()
        rig.answers["192.0.2.13"] = answer(host="files", updates_rc=1, security_rc=1, updates_err="Error: Failed to download metadata for repo 'x': " + "y" * 300)
        rig.infra.check_all()
        words = self.words(rig.infra.report()[2])
        self.assertIn("Package check failed: Failed to download metadata", words)
        self.assertNotIn("y" * 80, words)

    def test_html_says_once_how_little_room_a_skipped_host_has(self):
        rig = self.rig()
        rig.answers["192.0.2.13"] = answer(host="files", disk_percent=98, disk_free_mb=661, updates_rc=1, security_rc=1, updates_skip=661)
        rig.infra.check_all()
        words = self.words(rig.infra.report()[2])
        self.assertIn("Package check not run: only 661 MB free on the root disk", words)
        self.assertEqual(words.count("661 MB free"), 1)

    def test_html_is_self_contained_and_follows_dark_mode(self):
        html = self.rig().infra.report()[2]
        self.assertTrue(html.lstrip().lower().startswith("<!doctype html>"))
        for outside in ("http://", "https://", "<script", "<img", "<link"):
            self.assertNotIn(outside, html)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn('name="color-scheme"', html)

    def test_mailed_to_the_configured_address(self):
        rig = self.rig()
        self.assertTrue(rig.infra.mail())
        ((subject, text, html, to),) = rig.mail
        self.assertEqual(to, ["ops@example.com"])
        self.assertTrue(subject.startswith("Servers: "))

    def test_falls_back_to_the_briefing_recipients(self):
        rig = self.rig()
        del rig.cfg["infrastructure"]["email"]
        rig.cfg["email_reports"] = {"to": ["me@example.com"]}
        again = infra.Infrastructure(rig.cfg, run=rig.run, clock=lambda: rig.now, directory=self.dir, send=lambda *a: rig.mail.append(a))
        again.mail()
        self.assertEqual(rig.mail[-1][3], ["me@example.com"])

    def test_no_recipient_no_mail(self):
        rig = self.rig()
        del rig.cfg["infrastructure"]["email"]
        again = infra.Infrastructure(rig.cfg, run=rig.run, clock=lambda: rig.now, directory=self.dir, send=lambda *a: rig.mail.append(a))
        self.assertFalse(again.mail())
        self.assertEqual(rig.mail, [])


class OnTheDisplay(WithDirectory):
    def status(self, rig, now):
        saved = getattr(jarvis, "INFRA", None)
        self.addCleanup(setattr, jarvis, "INFRA", saved)
        jarvis.INFRA = rig.infra
        return hud.build_status(jarvis, jarvis.load_config(ROOT / "config.example.yaml"), now)["infra"]

    def test_hosts_worst_first_with_a_short_value(self):
        rig = Rig(self.dir, answers={"192.0.2.13": answer(host="files", disk_percent=100, disk_free_mb=170)})
        rig.cfg["infrastructure"]["hosts"] += [{"name": "files", "host": "192.0.2.13"}, {"name": "lab", "host": "192.0.2.14"}]
        rig.infra = infra.Infrastructure(rig.cfg, run=rig.run, clock=lambda: rig.now, directory=self.dir)
        rig.infra.check_all()
        s = self.status(rig, DAY + dt.timedelta(minutes=10))
        self.assertEqual([(h["name"], h["level"], h["value"]) for h in s["hosts"]],
                         [("files", "crit", "disk 100%"), ("db1", "warn", "9"), ("web1", "ok", "ok")])
        self.assertEqual((s["counts"], s["checked"], s["stale"]), ({"crit": 1, "warn": 1, "ok": 1, "skip": 1}, "6:30 AM", False))

    def test_old_result_is_marked_stale(self):
        rig = Rig(self.dir)
        rig.infra.check_all()
        self.assertTrue(self.status(rig, DAY + dt.timedelta(hours=40))["stale"])

    def test_nothing_before_the_first_check(self):
        self.assertEqual(self.status(Rig(self.dir), DAY)["hosts"], [])

    def test_absent_when_not_configured(self):
        saved = getattr(jarvis, "INFRA", None)
        self.addCleanup(setattr, jarvis, "INFRA", saved)
        jarvis.INFRA = None
        self.assertNotIn("infra", hud.build_status(jarvis, jarvis.load_config(ROOT / "config.example.yaml"), DAY))


if __name__ == "__main__":
    unittest.main()
