"""The minions display (minions/): the probe on each machine, the service and the page. All names, ids and texts are made up."""

import asyncio
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from minions import probe, service

PAGE = Path(service.__file__).resolve().parent / "page.html"
NOW = float(int(time.time()))
A, B, SID, CID = "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002", "11111111-0000-4000-8000-000000000001", "22222222-0000-4000-8000-000000000002"


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def lines(path, rows, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode) as f:
        f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)


def answer(at, ident, text="Done.", tool=None, new=100, cached=5000, out=50):
    content = [{"type": "text", "text": text}] + ([{"type": "tool_use", "id": "t-" + ident, "name": "Bash", "input": tool}] if tool else [])
    return {"type": "assistant", "timestamp": iso(at), "cwd": "/srv/shop", "gitBranch": "main", "entrypoint": "cli",
            "message": {"id": ident, "model": "claude-opus-5-6", "content": content, "usage": {"input_tokens": new, "cache_read_input_tokens": cached, "output_tokens": out}}}


def codex_start(at, sid=CID, account=A, **more):
    return {"type": "session_meta", "timestamp": iso(at), "payload": dict({"id": sid, "timestamp": iso(at), "cwd": "/srv/maps", "originator": "codex-tui", "source": "cli", "creator_account_id": account}, **more)}


def codex_tokens(at, plan="pro", resets=None, used=10, total=1000):
    return {"type": "event_msg", "timestamp": iso(at), "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 900, "cached_input_tokens": 700, "output_tokens": 40, "total_tokens": 940},
            "total_token_usage": {"total_tokens": total}, "model_context_window": 200000}, "rate_limits": {"limit_id": "codex", "plan_type": plan, "primary": {"used_percent": used, "window_minutes": 10080, "resets_at": resets or NOW + 90000}}}}


def codex_call(at, name="shell", given='{"cmd":"make test"}'):
    return {"type": "response_item", "timestamp": iso(at), "payload": {"type": "function_call", "name": name, "call_id": "c1", "arguments": given}}


class Home(unittest.TestCase):
    """A made-up home folder with the files both tools keep."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.home = Path(self.dir.name)
        probe.Codex.limits, probe.Codex.owners, probe.Claude.signed_in = {}, {}, ""
        self.probe = probe.Probe(str(self.home))
        self.probe.procs.read = lambda: None

    def running(self, pid=4242, status="busy", **more):
        self.probe.procs.all = {pid: {"args": "claude", "tty": "ttys001", "up": 1, "age": 100, "rss": 1 << 20, "cpu": 0, "cores": 0}}
        self.probe.procs.load = lambda pid: (0.5, 1 << 20, 1)
        p = self.home / ".claude/sessions" / ("%d.json" % pid)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(dict({"pid": pid, "sessionId": SID, "cwd": "/srv/shop", "name": "Port the tests", "status": status, "startedAt": (NOW - 900) * 1000,
                                      "promptedAt": (NOW - 60) * 1000, "statusUpdatedAt": (NOW - 30) * 1000}, **more)))

    def claude(self, *rows, mode="w"):
        lines(self.home / ".claude/projects/-srv-shop" / (SID + ".jsonl"), rows, mode)

    def codex(self, *rows, sid=CID, mode="w"):
        lines(self.home / ".codex/sessions/2026/01/02" / ("rollout-2026-01-02T03-04-05-%s.jsonl" % sid), rows, mode)

    def report(self):
        with mock.patch.object(probe, "open_files", lambda pids: set()):
            return json.loads(json.dumps(self.probe.report()))


class ClaudeSessions(Home):
    def test_a_session_at_work_shows_the_command_it_runs(self):
        self.running()
        self.claude(answer(NOW - 50, "m1", "Running the tests first.", {"command": "make test", "description": "Run the test suite"}))
        s = self.report()["sessions"][0]
        self.assertEqual((s["state"], s["title"], s["project"], s["say"]), ("working", "Port the tests", "shop", "Running the tests first."))
        self.assertIn("Run the test suite", s["doing"][0])
        self.assertEqual(s["context"], 5100)

    def test_states(self):
        self.claude(answer(NOW - 50, "m1", "All done."))
        for status, state in (("idle", "turn"), ("shell", "command"), ("waiting", "asks"), ("busy", "working")):
            self.running(status=status)
            self.assertEqual(self.report()["sessions"][0]["state"], state, status)

    def test_a_question_at_the_end_of_a_turn_is_a_question(self):
        self.running(status="idle")
        self.claude(answer(NOW - 50, "m1", "The tests pass. Shall I push the branch?"))
        self.assertEqual(self.report()["sessions"][0]["state"], "asks")

    def test_a_session_without_its_program_is_closed(self):
        self.claude(answer(NOW - 50, "m1"))
        self.assertEqual(self.report()["sessions"][0]["state"], "closed")

    def test_an_answer_written_in_parts_is_counted_once(self):
        self.claude(answer(NOW - 50, "m1", out=10), answer(NOW - 49, "m1", out=80), answer(NOW - 48, "m2", out=5))
        rows = self.report()["tokens"]
        self.assertEqual([sum(r[i] for r in rows) for i in (5, 6, 7, 8)], [200, 10000, 85, 2])

    def test_only_changed_rows_are_sent_again(self):
        self.claude(answer(NOW - 50, "m1"))
        self.assertTrue(self.report()["tokens"])
        self.assertEqual(self.report()["tokens"], [])
        self.claude(answer(NOW - 5, "m2"), mode="a")
        self.assertTrue(self.report()["tokens"])

    def test_tokens_go_to_the_account_in_use_at_the_time(self):
        owner = lambda who: {"type": "session-owner", "accountUuid": who}
        self.claude(owner(A), answer(NOW - 50, "m1", new=7, out=0), owner(B), answer(NOW - 40, "m2", new=9, out=0))
        got = {}
        for r in self.report()["tokens"]:
            got[r[4]] = got.get(r[4], 0) + r[5]
        self.assertEqual(got, {A: 7, B: 9})


class CodexSessions(Home):
    def test_a_turn_that_began_long_ago_is_still_work(self):
        """Only the end of a long transcript is read, so its start of the turn may not be in there."""
        self.codex(codex_start(NOW - 9000), codex_call(NOW - 20))
        s = self.report()["sessions"][0]
        self.assertEqual((s["state"], s["project"]), ("working", "maps"))
        self.assertIn("make test", s["doing"][0])

    def test_a_finished_turn(self):
        self.codex(codex_start(NOW - 900), codex_call(NOW - 90), {"type": "event_msg", "timestamp": iso(NOW - 20), "payload": {"type": "task_complete", "last_agent_message": "The map loads."}})
        s = self.report()["sessions"][0]
        self.assertNotEqual(s["state"], "working")
        self.assertEqual(s["say"], "The map loads.")

    def test_a_session_continued_with_another_account_is_charged_to_that_one(self):
        ra, rb = NOW + 90000, NOW + 300000
        self.codex(codex_start(NOW - 5000, "33333333-0000-4000-8000-000000000003", B), codex_tokens(NOW - 4900, "team", rb, 40, 1), sid="33333333-0000-4000-8000-000000000003")
        self.codex(codex_start(NOW - 4000, CID, A), codex_tokens(NOW - 3900, "pro", ra, 10, 1), codex_tokens(NOW - 60, "team", rb, 45, 2))
        first, r = self.report(), self.report()
        plans = {p["account"]: (p["plan"], p["windows"][0][0], p["current"]) for p in r["plans"]}
        self.assertEqual(plans, {A: ("Pro", 10, False), B: ("Team", 45, True)})
        self.assertEqual({s["id"]: s["account"] for s in r["sessions"]}[CID], B)
        b = board()
        b.machines[0].tokens = {tuple(x[:5]): x[5:] for x in first["tokens"]}
        b.machines[0].take(r, NOW)
        b.heard(b.machines[0])
        self.assertEqual({p["plan"]: p["spent"] for p in b.status(NOW)["plans"]}, {"Pro": 240, "Team": 480})

    def test_helpers_belong_to_the_session_that_started_them(self):
        spawn = {"subagent": {"thread_spawn": {"parent_thread_id": CID, "agent_nickname": "Ada"}}}
        self.codex(codex_start(NOW - 900), codex_call(NOW - 20))
        self.codex(codex_start(NOW - 300, SID, source=spawn), codex_call(NOW - 10), sid=SID)
        s = self.report()["sessions"]
        self.assertEqual((len(s), [h["name"] for h in s[0]["helpers"]]), (1, ["Ada"]))


class YourOwnWords(Home):
    """What you type to an agent stays on the machine: not in the report, so not in the page or its uploaded copy either."""
    MINE = "please repair the secret garden gate"

    def threads(self):
        """Codex's own list of sessions. It uses your first message as the title until a session has a name."""
        c = sqlite3.connect(str(self.home / ".codex/state_5.sqlite"))
        c.execute("create table threads (id, updated_at, title, first_user_message)")
        c.execute("insert into threads values (?, ?, ?, ?)", (CID, int(NOW), self.MINE, self.MINE))
        c.commit()
        c.close()

    def test_claude(self):
        self.running(name="")
        self.claude({"type": "user", "timestamp": iso(NOW - 60), "cwd": "/srv/shop", "message": {"role": "user", "content": self.MINE}},
                    answer(NOW - 50, "m1", "The hinge was loose."), {"type": "last-prompt", "lastPrompt": self.MINE, "sessionId": SID})
        r = self.report()
        self.assertEqual(r["sessions"][0]["say"], "The hinge was loose.")
        self.assertNotIn("garden", json.dumps(r))

    def test_codex(self):
        said = lambda kind, text: {"type": "event_msg", "timestamp": iso(NOW - 40), "payload": {"type": "item_completed", "item": {"type": kind, "content": [{"type": "text", "text": text}]}}}
        self.codex(codex_start(NOW - 900), said("UserMessage", self.MINE), said("AgentMessage", "The hinge was loose."), codex_call(NOW - 20))
        self.threads()
        r = self.report()
        self.assertEqual((r["sessions"][0]["say"], r["sessions"][0]["title"]), ("The hinge was loose.", ""))
        self.assertIn("make test", r["sessions"][0]["doing"][0])
        self.assertNotIn("garden", json.dumps(r))

    def test_a_codex_session_with_a_name_shows_the_name(self):
        self.codex(codex_start(NOW - 900), codex_call(NOW - 20))
        self.threads()
        lines(self.home / ".codex/session_index.jsonl", [{"id": CID, "thread_name": "Repair a hinge"}])
        self.assertEqual(self.report()["sessions"][0]["title"], "Repair a hinge")


class Text(unittest.TestCase):
    def test_secrets_never_leave_the_machine(self):
        for given in ("export API_KEY=hunter2hunter2", "curl -H 'Authorization: Bearer abc.def-ghi123'", "mysql://root:hunter2@db.example.com/x", "use " + "sk-" + "a1" * 12, "password: hunter2"):
            self.assertNotRegex(probe.clean(given, 200, True), r"hunter2|abc\.def|a1a1a1", given)

    def test_reads_as_one_line(self):
        self.assertEqual(probe.clean("## Result\n\n- **All** [tests](https://example.com) pass\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nMore `code`", 200), "Result All tests pass More code")
        self.assertIn("#1", probe.clean("grep '#1' notes", 50, True))


def board(*names, **own):
    with mock.patch.object(service, "LIMITS", Path("/nonexistent/limits.json")):
        b = service.Board({"assistant_name": "Hearth", "minions": dict({"machines": [{"name": n, "ssh": n + ".example.com"} for n in names or ("one",)]}, **own)})
    b.limits_file = None
    return b


def session(state="working", ident=SID, **more):
    return dict({"id": ident, "tool": "claude", "title": "Port the tests", "project": "shop", "state": state, "since": NOW - 60, "last": NOW - 5, "folder": "/srv/my shop", "slots": []}, **more)


def hear(b, i=0, now=NOW, **report):
    b.machines[i].take(dict({"history": 1.0, "cores": 8, "load": [1, 1, 1], "disks": [["/", 1, 10]], "sessions": [], "tokens": [], "plans": [], "leftovers": []}, **report), now)
    b.heard(b.machines[i])


def plan(at=NOW, used=20.0, resets=None, account=A, **more):
    return dict({"tool": "claude", "account": account, "email": "me@example.com", "plan": "Max", "at": at, "windows": [[used, 7 * 86400, resets or NOW + 5 * 86400]], "resets": [], "current": True}, **more)


class Board(unittest.TestCase):
    def test_news_is_what_changed_and_not_how_things_were(self):
        b = board()
        hear(b, sessions=[session()])
        self.assertEqual(list(b.events), [])
        for state in ("turn", "working", "asks", "closed"):
            hear(b, sessions=[session(state)])
        self.assertEqual([e["what"] for e in b.events], ["is done", "is back at work", "asks you something", "was closed"])

    def test_how_to_open_a_session_elsewhere(self):
        b = board()
        hear(b, sessions=[session()])
        s = b.status(NOW)["sessions"][0]
        self.assertEqual(s["open"], "ssh -t one.example.com 'cd '\"'\"'/srv/my shop'\"'\"' && claude --resume %s'" % SID)
        self.assertNotIn("folder", s)

    def test_parked_and_quiet_sessions(self):
        b = board()
        hear(b, sessions=[session("turn", since=NOW - 90000), session("working", CID, last=NOW - 3600)])
        s = {x["id"]: x for x in b.status(NOW)["sessions"]}
        self.assertTrue(s[SID].get("parked") and not s[SID].get("quiet"))
        self.assertTrue(s[CID].get("quiet") and not s[CID].get("parked"))

    def test_the_newest_figures_of_a_subscription_count(self):
        b = board("one", "two")
        hear(b, 0, plans=[plan(NOW - 9000, 10.0)])
        hear(b, 1, plans=[plan(NOW, 20.0)])
        hear(b, 0, plans=[plan(NOW - 9000, 10.0)])
        p = b.status(NOW)["plans"]
        self.assertEqual((len(p), p[0]["windows"][0]["used"], p[0]["machines"]), (1, 20.0, ["one", "two"]))

    def test_an_account_you_switched_away_from_keeps_its_limits(self):
        b = board(accounts={"me@example.com": "Work"})
        hear(b, plans=[plan()])
        hear(b, plans=[plan(0, 0, current=False, windows=[], plan=""), plan(account=B, email="other@example.com", used=5.0)])
        p = {x["name"]: x for x in b.status(NOW)["plans"]}
        self.assertEqual(sorted(p), ["Work", "other@example.com"])
        self.assertEqual((p["Work"]["machines"], p["Work"]["windows"][0]["used"], p["other@example.com"]["machines"]), ([], 20.0, ["one"]))

    def test_an_old_figure_moves_on_with_the_tokens_since(self):
        slot = int(NOW // 600)
        rows = [[slot - 60, "claude", "m", "shop", A, 1000, 0, 0, 1], [slot - 2, "claude", "m", "shop", A, 1000, 0, 0, 1], [slot - 2, "claude", "m", "shop", B, 90000, 0, 0, 1]]
        b = board()
        hear(b, tokens=rows, plans=[plan(NOW - 6 * 3600, 10.0)])
        w = b.status(NOW)["plans"][0]["windows"][0]
        self.assertEqual((w["used"], w["about"]), (20.0, True))

    def test_when_a_limit_runs_out(self):
        b = board()
        hear(b, plans=[plan(used=80.0, resets=NOW + 3.5 * 86400)])
        w = b.status(NOW)["plans"][0]["windows"][0]
        self.assertAlmostEqual(w["runs_out"], NOW + 3.5 * 86400 / 4, delta=60)
        hear(b, plans=[plan(NOW + 1, used=20.0, resets=NOW + 3.5 * 86400)])
        w = b.status(NOW)["plans"][0]["windows"][0]
        self.assertEqual((w.get("runs_out"), w["pace"]), (None, 40))

    def test_a_figure_from_before_the_reset_is_not_shown_as_current(self):
        b = board()
        hear(b, plans=[plan(NOW - 9 * 3600, 90.0, NOW - 3600)], tokens=[[int(NOW // 600), "claude", "m", "shop", A, 10, 0, 0, 1]])
        self.assertIsNone(b.status(NOW)["plans"][0]["windows"][0]["used"])
        b = board()
        hear(b, plans=[plan(NOW - 9 * 3600, 90.0, NOW - 3600)])
        self.assertEqual(b.status(NOW)["plans"][0]["windows"][0]["used"], 0)

    def test_tokens(self):
        slot = int(NOW // 600)
        b = board()
        hear(b, tokens=[[slot, "claude", "m", "shop", A, 100, 9000, 50, 1], [slot, "codex", "g", "maps", B, 10, 0, 5, 1], [slot - 8 * 144, "claude", "m", "shop", A, 1, 1, 1, 1]])
        t = b.status(NOW)["tokens"]
        self.assertEqual((sum(map(sum, t["trace"])), t["trace"][-1], t["days"][-1][1:]), (165, [150, 15], [150, 15]))
        self.assertEqual((t["today"], t["cached"]), (165, 9000))
        self.assertTrue(all(k[0] > slot - 7 * 144 - 1 for k in b.machines[0].tokens), "older than a week is dropped")

    def test_machines(self):
        b = board("one", "two")
        hear(b, disks=[["/", 95, 100]], load=[40, 40, 40])
        b.machines[1].fails, b.machines[1].error = 3, "timed out"
        s = b.status(NOW)
        self.assertEqual([m["ok"] for m in s["machines"]], [True, False])
        self.assertEqual([n["level"] for n in s["notes"]], ["crit", "warn", "warn"])
        self.assertFalse(b.status(NOW + 3600)["machines"][0]["ok"], "an old report is no answer")

    def test_works_before_anything_has_answered(self):
        s = board("one", "two").status(NOW)
        self.assertEqual((s["sessions"], s["plans"], s["peak"], [m["ok"] for m in s["machines"]]), ([], [], None, [None, None]))
        json.dumps(s)

    def test_limits_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(service, "LIMITS", Path(d) / "sub/limits.json"):
            cfg = {"minions": {"machines": [{"name": "one"}]}}
            hear(service.Board(cfg), plans=[plan()])
            self.assertEqual(service.Board(cfg).status(NOW)["plans"][0]["windows"][0]["used"], 20.0)

    def test_the_probe_runs_for_real(self):
        """The whole way: a process, its source on standard input, a question, an answer."""
        async def go():
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
                b, m = board(), service.Machine({"name": "here"})
                heard = asyncio.Event()

                async def pause(seconds=None):
                    await asyncio.sleep(0.05)
                task = asyncio.ensure_future(m.session(pause, lambda x: heard.set()))
                await asyncio.wait([task, asyncio.ensure_future(heard.wait())], timeout=30, return_when=asyncio.FIRST_COMPLETED)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return m.report
        r = asyncio.run(go())
        self.assertEqual((r["sessions"], r["v"]), ([], 1))
        self.assertGreater(r["cores"], 0)


class Page(unittest.TestCase):
    def test_every_element_the_script_uses_exists(self):
        html = PAGE.read_text()
        ids = set(re.findall(r'\bid="([\w-]+)"', html))
        used = set(re.findall(r'(?:\$|hoverable|box)\("([\w-]+)"', html))
        self.assertGreater(len(used), 20)
        self.assertEqual(used - ids, set())

    def test_names_no_one(self):
        """The page is public to whoever has the address; only the encrypted snapshot may name machines and work."""
        html = PAGE.read_text()
        self.assertNotRegex(html, r"192\.168\.|@[\w-]+\.(?:com|net)|/Users/|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
        self.assertIn("<!--SOURCE-->", html)

    def test_has_no_place_for_what_you_typed(self):
        self.assertNotRegex(PAGE.read_text(), r"\bs\.prompt\b|What you said")

    def test_the_probe_runs_on_python_3_9(self):
        import ast
        ast.parse(service.PROBE.read_text(), feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
