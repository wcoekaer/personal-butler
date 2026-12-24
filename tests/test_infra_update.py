import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import infra
import infra_update as up


def check_answer(os_name="Oracle Linux Server 9.9", updates=5, security=2, ks_pending=1, user_pending=0, reboot=False):
    return "\n".join([
        "os=%s" % os_name, "arch=x86_64", "host=box", "kernel=6.12.0-1.el9uek.x86_64", "uptime_days=10",
        "disk_percent=50", "disk_free_mb=9000", "sudo=yes",
        "updates_rc=%d" % (100 if updates else 0), "updates=%d" % updates, "updates_obsoletes=0",
        "security_rc=%d" % (100 if security else 0), "security=%d" % security, "security_obsoletes=0",
        "reboot_rc=%d" % (1 if reboot else 0), "ks_client=ksplice", "ks_key=set", "ks_avail_rc=0", "ks_avail=%d" % ks_pending,
        "ks_installed=3", "ks_effective=6.12.0-2.el9uek.x86_64", "ks_user_avail=%d" % user_pending, "done=1", ""])


def prepare_answer(root_free=9000, cache_free=15000, busy=0, sudo="yes", failed=""):
    lines = ["sudo=%s" % sudo]
    if sudo == "yes":
        lines += ["host=box", "root_free_before=%d" % (root_free - 500), "failed_units=%s" % failed, "busy=%d" % busy]
        if not busy:
            lines += ["journal_before=1.2G", "rotated_removed=3", "rotated_removed_mb=40", "rotated_compressed=1",
                      "old_removed=2", "old_removed_mb=1", "tmp_before_mb=9", "tmp_after_mb=2", "pkg_cache_mb=400",
                      "leftovers_removed=0", "root_free_after=%d" % root_free, "boot_free=900"]
            if cache_free is not None:
                lines.append("cache_free=%d" % cache_free)
            lines.append("kernel=6.12.0-1.el9uek.x86_64")
    return "\n".join(lines + ["done=1", ""])


def after_answer(marks="DNF_EXIT=0 KSPLICE_EXIT=0 ALL_DONE", packages=12, failed="", default="6.12.0-3.el9uek.x86_64",
                 initramfs=60, refused=""):
    return "\n".join(["marks=%s" % marks, "packages=%d" % packages, "refused=%s" % refused, "ks_avail_rc=0", "ks_avail=0",
                      "ks_applied=4", "ks_effective=6.12.0-2.el9uek.x86_64", "ks_user_avail=0", "failed_units=%s" % failed,
                      "kernel=6.12.0-1.el9uek.x86_64", "default_kernel=%s" % default,
                      "default_initramfs_mb=%d" % initramfs, "root_free=8500", "boot_free=800", "reboot_rc=1", "done=1", ""])


class Fleet:
    """Hosts that answer the check and the update scripts; records what each was sent."""

    def __init__(self, directory, hosts, update=None):
        self.cfg = {"assistant_name": "Hearth",
                    "infrastructure": {"enabled": True, "ssh": {"user": "admin", "identity": "~/.ssh/id_test"},
                                       "email": {"to": ["ops@example.com"]},
                                       "hosts": [{"name": n, "host": a} for n, a in hosts],
                                       "update": dict({"enabled": True}, **(update or {}))}}
        self.check = {a: check_answer() for n, a in hosts}
        self.prepare = {a: prepare_answer() for n, a in hosts}
        self.after = {a: after_answer() for n, a in hosts}
        self.poll = {a: "marks=DNF_EXIT=0 KSPLICE_EXIT=0 ALL_DONE\nstate=inactive\ndone=1\n" for n, a in hosts}
        self.sent, self.mail = [], []
        self.servers = infra.Infrastructure(self.cfg, run=self.run, clock=lambda: 1800000000.0, directory=directory,
                                            send=lambda s, t, h, to: self.mail.append((s, t, h, to)))
        self.updater = up.Updater(self.servers, sleep=lambda s: None, directory=directory)

    def run(self, cmd, script=None, timeout=None):
        target = cmd[-2].split("@")[-1]
        kind = ("launch" if "systemd-run" in script else "poll" if "state=$(systemctl is-active" in script
                else "after" if "default_kernel" in script else "space" if "du -xm" in script
                else "prepare" if "journal_before" in script else "check")
        self.sent.append((target, kind, script))
        if kind == "launch":
            return 0, "unit=pkg-update-1\nlog=/var/log/pkg-update-1.log\ndone=1\n", ""
        if kind == "space":
            return 0, "space=1800 /var/lib/app\nspace=900 /usr/lib\ndone=1\n", ""
        reply = {"check": self.check, "prepare": self.prepare, "after": self.after, "poll": self.poll}[kind].get(target)
        if reply is None:
            return 255, "", "ssh: connect to host %s port 22: Operation timed out" % target
        return 0, reply, ""

    def kinds(self, target):
        return [k for t, k, s in self.sent if t == target]

    def go(self, **kw):
        self.servers.check_all()
        self.sent = []
        return {r["name"]: r for r in self.updater.run(**kw)}


class WithDirectory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class TheScripts(unittest.TestCase):
    SCRIPTS = ("PREPARE", "JOB", "LAUNCH", "POLL", "AFTER", "SPACE")

    def test_they_parse(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("no bash")
        for name in self.SCRIPTS:
            p = subprocess.run([bash, "-n"], input=getattr(up, name), text=True, capture_output=True)
            self.assertEqual(p.returncode, 0, "%s: %s" % (name, p.stderr))

    def test_nothing_reboots_or_restarts(self):
        for name in self.SCRIPTS:
            text = getattr(up, name).replace("Package and Ksplice update, no reboot", "").replace("reboot_rc", "")
            for word in ("reboot", "shutdown", "systemctl restart", "systemctl stop", "kexec", "init 6", "poweroff"):
                self.assertNotIn(word, text, name)

    def test_the_job_is_written_whole(self):
        # the job goes into a file through a quoted here-document, delimited exactly twice
        self.assertIn(up.JOB.strip("\n"), up.LAUNCH)
        self.assertEqual(up.LAUNCH.count("END_OF_UPDATE_JOB"), 2)
        self.assertNotIn("{{JOB}}", up.LAUNCH)

    def test_the_job_guards_disk_and_boot_and_moves_the_cache(self):
        self.assertIn('mount --bind "$CACHE" /var/cache/dnf', up.JOB)
        self.assertIn('-lt "$MIN_FREE_MB"', up.JOB)
        self.assertIn('-lt "$MIN_BOOT_MB"', up.JOB)
        self.assertLess(up.JOB.index("linux-firmware"), up.JOB.index("== dnf -y update"))
        self.assertLess(up.JOB.index("== dnf -y update"), up.JOB.index("uptrack-upgrade -y"))

    def test_cleanup_leaves_audit_logs_and_open_files_alone(self):
        self.assertIn("-not -path '/var/log/audit/*'", up.PREPARE)
        self.assertIn("in_use \"$f\" && continue", up.PREPARE)
        self.assertIn("systemd-tmpfiles --clean", up.PREPARE)
        # compressing a big log needs room for the copy first (a 2.5 GB log on a tight disk)
        self.assertIn('[ "$(free /)" -gt $((mb / 4 + 1000)) ]', up.PREPARE)
        self.assertLess(up.PREPARE.index("-gt $((mb / 4 + 1000))"), up.PREPARE.index("gzip -f"))
        self.assertNotIn("/var/cache/uptrack", up.PREPARE)       # clearing it makes Ksplice forget what it applied
        for word in ("/home", "/opt", "rm -rf /tmp", "rm -rf /var/tmp"):
            self.assertNotIn(word, up.PREPARE)

    def test_known_noise_is_not_a_problem(self):
        # dnf plugins that never load, and rpm removing a file already gone
        self.assertIn("grep -v -E 'Failed loading plugin|remove failed: No such file'", up.AFTER)

    def test_header_refuses_anything_shell_could_read_as_code(self):
        self.assertEqual(up.header(MODE="apply", LOG_DAYS=14), "MODE=apply\nLOG_DAYS=14\n")
        for bad in ("a; rm -rf /", "$(id)", "x y", "`id`"):
            with self.assertRaises(ValueError):
                up.header(X=bad)


class Deciding(unittest.TestCase):
    def test_nothing_waiting_means_no_job(self):
        self.assertFalse(up.wants_job({"updates": 0, "ksplice": {"installed": True, "pending": 0, "user_pending": 0}}))
        self.assertTrue(up.wants_job({"updates": 3, "ksplice": {"installed": True, "pending": 0}}))
        self.assertTrue(up.wants_job({"updates": 0, "ksplice": {"installed": True, "pending": 0, "user_pending": 2}}))
        self.assertTrue(up.wants_job({"updates": None}))                        # the check could not tell
        self.assertTrue(up.wants_job({"updates": 0, "ksplice": {"installed": True, "pending": None}}))

    def test_marks_and_versions(self):
        self.assertEqual(up.marks("DNF_STEP0_EXIT=0 DNF_EXIT=1 KSPLICE_EXIT=0 ALL_DONE"),
                         {"DNF_STEP0_EXIT": 0, "DNF_EXIT": 1, "KSPLICE_EXIT": 0, "ALL_DONE": 1})
        self.assertEqual(up.major("Oracle Linux Server 9.9"), "9")
        self.assertEqual(up.major("Oracle Linux Server 10.3"), "10")
        self.assertEqual(up.family("5.15.0-1.el9uek.aarch64"), "uek")
        self.assertEqual(up.family("5.14.0-611.el9.x86_64"), "rhck")

    def test_journal_sizes(self):
        self.assertEqual(up.size_bytes("300M"), 300 * 1024 ** 2)
        self.assertGreater(up.size_bytes("1.2G"), up.size_bytes("300M"))
        self.assertLess(up.size_bytes("85.4M"), up.size_bytes("300M"))
        self.assertIsNone(up.size_bytes(""))


class Updating(WithDirectory):
    HOSTS = [("test1", "test1.example.com"), ("prod1", "192.0.2.21"), ("prod2", "192.0.2.22")]

    def fleet(self, **update):
        return Fleet(self.dir, self.HOSTS, dict({"production": ["prod2", "prod1"]}, **update))

    def test_cleanup_then_job_then_a_look_afterwards(self):
        f = self.fleet()
        r = f.go()
        self.assertEqual(f.kinds("test1.example.com"), ["prepare", "launch", "poll", "after", "check"])
        self.assertEqual(r["test1"]["outcome"], "updated")
        self.assertEqual(r["test1"]["packages"], 12)
        prep = next(s for t, k, s in f.sent if k == "prepare")
        self.assertTrue(prep.startswith("MODE=apply\nJOURNAL_MAX=300M\nLOG_DAYS=14\nCACHE_DIR=/var/oled\n"))
        launch = next(s for t, k, s in f.sent if k == "launch")
        self.assertTrue(launch.startswith("CACHE_DIR=/var/oled\nMIN_FREE_MB=3000\nMIN_BOOT_MB=300\n"))

    def test_production_goes_last_in_the_listed_order(self):
        f = self.fleet()
        f.go()
        launched = [t for t, k, s in f.sent if k == "launch"]
        self.assertEqual(launched, ["test1.example.com", "192.0.2.22", "192.0.2.21"])

    def test_production_is_held_when_a_host_of_its_kind_failed(self):
        f = self.fleet()
        f.after["test1.example.com"] = after_answer(marks="DNF_EXIT=1 KSPLICE_EXIT=0 ALL_DONE")
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "failed")
        self.assertEqual(r["prod1"]["outcome"], "held")
        self.assertEqual(r["prod2"]["outcome"], "held")
        self.assertIn("test1", r["prod2"]["reason"])
        self.assertNotIn("launch", f.kinds("192.0.2.22"))

    def test_another_release_is_not_held(self):
        f = self.fleet()
        f.check["192.0.2.21"] = check_answer(os_name="Oracle Linux Server 8.10")
        f.after["test1.example.com"] = after_answer(marks="DNF_EXIT=1 ALL_DONE")
        r = f.go()
        self.assertEqual(r["prod2"]["outcome"], "held")
        self.assertEqual(r["prod1"]["outcome"], "updated")

    def test_a_failed_production_host_holds_the_production_after_it(self):
        f = self.fleet()
        f.after["192.0.2.22"] = after_answer(marks="DNF_EXIT=1 ALL_DONE")
        r = f.go()
        self.assertEqual(r["prod2"]["outcome"], "failed")
        self.assertEqual(r["prod1"]["outcome"], "held")

    def test_a_tight_root_disk_is_not_updated_and_says_what_holds_it(self):
        f = self.fleet()
        f.prepare["test1.example.com"] = prepare_answer(root_free=2500)
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "skipped")
        self.assertIn("2500 MB free", r["test1"]["reason"])
        self.assertEqual(f.kinds("test1.example.com"), ["prepare", "space", "check"])
        self.assertEqual(r["test1"]["space"][0], "1800 /var/lib/app")
        self.assertNotEqual(r["prod2"]["outcome"], "held")      # a skip is not a failure

    def test_without_a_separate_cache_volume_more_room_is_needed(self):
        f = self.fleet()
        f.prepare["test1.example.com"] = prepare_answer(root_free=4000, cache_free=None)
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "skipped")
        self.assertIn("5000 MB needed", r["test1"]["reason"])
        f.prepare["test1.example.com"] = prepare_answer(root_free=6000, cache_free=None)
        f.go()
        launch = next(s for t, k, s in f.sent if k == "launch" and t == "test1.example.com")
        self.assertTrue(launch.startswith("CACHE_DIR=\nMIN_FREE_MB=5000\n"))

    def test_busy_or_no_sudo_is_skipped(self):
        f = self.fleet()
        f.prepare["test1.example.com"] = prepare_answer(busy=1)
        f.prepare["192.0.2.21"] = prepare_answer(sudo="no")
        r = f.go()
        self.assertIn("busy", r["test1"]["reason"])
        self.assertIn("sudo", r["prod1"]["reason"])

    def test_nothing_waiting_is_cleaned_but_not_updated(self):
        f = self.fleet()
        f.check["test1.example.com"] = check_answer(updates=0, security=0, ks_pending=0)
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "current")
        self.assertEqual(f.kinds("test1.example.com"), ["prepare", "check"])

    def test_only_a_host_to_update_drops_its_repository_data(self):
        f = self.fleet()
        f.check["test1.example.com"] = check_answer(updates=0, security=0, ks_pending=0)
        f.prepare["test1.example.com"] = prepare_answer().replace("done=1", "pkg_cache_left_mb=100\ndone=1")
        r = f.go()
        sent = {t: sc for t, k, sc in f.sent if k == "prepare"}
        self.assertIn("CLEAN=packages\n", sent["test1.example.com"])
        self.assertIn("CLEAN=all\n", sent["192.0.2.21"])
        self.assertIn("dnf clean \"$CLEAN\"", up.PREPARE)
        self.assertNotIn("clean all", up.PREPARE)
        self.assertEqual(r["test1"]["cleanup"]["pkg_cache_left_mb"], "100")
        self.assertIn("package cache 300 MB", f.updater.report()[1])

    def test_the_job_refusing_is_a_skip_with_its_reason(self):
        f = self.fleet()
        f.after["test1.example.com"] = after_answer(marks="DNF_EXIT=97 ALL_DONE", packages=0,
                                                    refused="only 120 MB free on /boot, and a new kernel would not replace an old one")
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "skipped")
        self.assertIn("/boot", r["test1"]["reason"])

    def test_a_job_that_installs_nothing_is_current_unless_ksplice_patched(self):
        # only user-space Ksplice was waiting, and one process could not be patched
        f = self.fleet()
        f.check["test1.example.com"] = check_answer(updates=0, security=0, ks_pending=0, user_pending=21)
        f.after["test1.example.com"] = after_answer(marks="DNF_EXIT=0 KSPLICE_EXIT=0 KSPLICE_USER_EXIT=1 ALL_DONE",
                                                    packages=0) + "ks_unpatched=python (4242)\n"
        f.check["192.0.2.21"] = check_answer(updates=0, security=0, ks_pending=3)
        f.after["192.0.2.21"] = after_answer(packages=0)
        r = f.go()
        self.assertEqual((r["test1"]["outcome"], r["test1"]["reason"]), ("current", "nothing to install"))
        self.assertIn("Ksplice user-space update ended with exit 1 (could not patch: python (4242))",
                      r["test1"]["warnings"])
        self.assertEqual((r["prod1"]["outcome"], r["prod1"]["reason"]), ("updated", "Ksplice kernel patches"))

    def test_the_after_look_names_only_processes_ksplice_failed_on(self):
        log = "\n".join(["Done!", "Ksplice was unable to patch the process due to an internal error.",
                         "Extra information: process timed out during remote call:", " - python (4242)",
                         " - python (4242)", "The following processes were not patched due to blacklisting:",
                         " - sshd (1200)", ""])
        prog = re.search(r"sudo -n (awk '/unable to patch/.*?') \"\$LOG\"", up.AFTER).group(1)
        out = subprocess.run(["/bin/sh", "-c", prog.replace("sudo -n ", "")], input=log, text=True,
                             capture_output=True).stdout
        self.assertEqual(out, " - python (4242)\n - python (4242)\n")

    def test_a_job_that_runs_too_long_is_left_and_reported(self):
        f = self.fleet(host_timeout_minutes=0)
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "unfinished")
        self.assertEqual(r["prod1"]["outcome"], "held")

    def test_what_to_look_at_afterwards(self):
        f = self.fleet()
        f.prepare["test1.example.com"] = prepare_answer(failed="mcelog.service")
        f.after["test1.example.com"] = after_answer(marks="DNF_EXIT=0 KSPLICE_EXIT=1 ALL_DONE",
                                                    failed="mcelog.service app.service", default="5.14.0-611.el9.x86_64")
        f.after["192.0.2.21"] = after_answer(initramfs=0)
        r = f.go()
        w = " | ".join(r["test1"]["warnings"])
        self.assertIn("Ksplice kernel update ended with exit 1", w)
        self.assertIn("failed since the update: app.service", w)
        self.assertNotIn("mcelog", w)                              # already failed before
        self.assertIn("next boot would start 5.14.0-611.el9.x86_64", w)
        self.assertIn("no initramfs", " ".join(r["prod1"]["warnings"]))

    def test_a_unit_that_kept_failing_before_is_not_news(self):
        # a health check on a timer fails every minute; at cleanup time it was mid-run
        f = self.fleet()
        f.after["test1.example.com"] = after_answer(failed="media-health.service app.service") + "failed_before=media-health.service\n"
        r = f.go()
        w = " | ".join(r["test1"]["warnings"])
        self.assertIn("failed since the update: app.service", w)
        self.assertNotIn("media-health", w)

    def test_unreachable_hosts_are_listed_not_tried(self):
        f = self.fleet()
        del f.check["192.0.2.21"]
        r = f.go()
        self.assertEqual(r["prod1"]["outcome"], "not reached")
        self.assertEqual(f.kinds("192.0.2.21"), ["check"])        # only the re-check asked it again

    def test_skip_and_only(self):
        f = self.fleet(skip=["prod1"])
        r = f.go(only=["test1", "prod1"])
        self.assertEqual(set(r), {"test1", "prod1"})
        self.assertIn("update.skip", r["prod1"]["reason"])

    def test_dry_run_changes_nothing(self):
        f = self.fleet()
        r = f.go(dry_run=True)
        self.assertEqual({k for t, k, s in f.sent}, {"prepare"})
        self.assertTrue(all(s.startswith("MODE=plan\n") for t, k, s in f.sent))
        self.assertEqual(r["test1"]["outcome"], "plan")

    def test_the_check_runs_again_afterwards(self):
        f = self.fleet()
        f.go()
        self.assertEqual(f.kinds("test1.example.com")[-1], "check")

    def test_ssh_trouble_while_polling_is_waited_out(self):
        f = self.fleet()
        replies = iter([(255, "", "Connection reset"), (0, "state=active\ndone=1\n", ""),
                        (0, "marks=DNF_EXIT=0 ALL_DONE\nstate=inactive\ndone=1\n", "")])
        plain = f.run

        def run(cmd, script=None, timeout=None):
            if "state=$(systemctl is-active" in script and cmd[-2].endswith("test1.example.com"):
                f.sent.append(("test1.example.com", "poll", script))
                return next(replies)
            return plain(cmd, script, timeout)

        f.servers.run_cmd = run
        r = f.go()
        self.assertEqual(r["test1"]["outcome"], "updated")
        self.assertEqual(f.kinds("test1.example.com").count("poll"), 3)


class InTheDaemon(WithDirectory):
    def test_the_morning_runs_check_mail_update_mail(self):
        import asyncio
        f = Fleet(self.dir, [("web1", "web1.example.com")])
        f.servers.check_all()
        f.servers.mail()
        import infra_update
        made = []
        real = infra_update.Updater

        class Quick(real):
            def __init__(self, servers, **kw):
                super().__init__(servers, sleep=lambda s: None, directory=self_dir)
                made.append(self)

        self_dir = self.dir
        infra_update.Updater = Quick
        try:
            asyncio.run(f.servers.update_after_check())
        finally:
            infra_update.Updater = real
        self.assertEqual([m[0] for m in f.mail], ["Servers: 1 needs attention", "Server updates: 1 updated"])
        self.assertEqual(made[0].results[0]["outcome"], "updated")

    def test_trouble_in_the_update_is_logged_not_raised(self):
        import asyncio
        f = Fleet(self.dir, [("web1", "web1.example.com")])
        import infra_update
        real = infra_update.Updater.run_and_mail
        infra_update.Updater.run_and_mail = lambda self: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            with self.assertLogs("jarvis.infra", "ERROR"):
                asyncio.run(f.servers.update_after_check())
        finally:
            infra_update.Updater.run_and_mail = real


class TheSecondMail(WithDirectory):
    def test_subject_and_body(self):
        f = Fleet(self.dir, [("web<1>", "web1.example.com"), ("db1", "192.0.2.12")], {"production": ["db1"]})
        f.prepare["192.0.2.12"] = prepare_answer(root_free=1000)
        f.check["web1.example.com"] = check_answer(reboot=True)
        f.go()
        subject, text, html = f.updater.report()
        self.assertEqual(subject, "Server updates: 1 updated, 1 skipped")
        self.assertIn("No server was rebooted.", text)
        self.assertIn("cleanup: journal 1.2G -> 300M, 5 old logs removed, 1 compressed, tmp 9 -> 2 MB, package cache 400 MB", text)
        self.assertIn("now waiting: 5 updates (2 security), Ksplice 1", text)
        self.assertIn("a reboot is recommended (not done: no reboots)", text)
        self.assertLess(text.index("db1"), text.index("web<1>"))              # worst first
        self.assertIn("web&lt;1&gt;", html)
        self.assertNotIn("web<1>", html)
        self.assertTrue(f.updater.mail())
        self.assertEqual(f.mail[-1][0], subject)
        self.assertEqual(f.mail[-1][3], ["ops@example.com"])

    def test_a_small_journal_is_not_said_to_be_trimmed(self):
        f = Fleet(self.dir, [("web1", "web1.example.com")])
        f.prepare["web1.example.com"] = prepare_answer().replace("journal_before=1.2G", "journal_before=85.4M")
        f.go()
        self.assertNotIn("journal", f.updater.report()[1])

    def test_result_is_kept(self):
        f = Fleet(self.dir, [("web1", "web1.example.com")])
        f.go()
        self.assertIn('"outcome": "updated"', (self.dir / "infra-update.json").read_text())


if __name__ == "__main__":
    unittest.main()
