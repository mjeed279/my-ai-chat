"""Attacks agreed with the reviewer for #109 + #111 + #117 as one package (rounds of 2026-12-23).

Everything runs on the simulated broker. What only Alpaca can answer is asked by bracket_probe.py.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import date, timedelta

from tests.trading import test_bracket_exit as B
from tests.trading.test_network_faults import FAULTS, Killed, boom, session
from tests.trading import test_paper as P
from tests.trading.test_paper import TODAY, calls, hold, kinds, utc
from trading import exposure, run_journal
from trading.paper import AlpacaPaper, BrokerError, Runner, build_book, settle_with_broker
from trading.paper import main as paper_main

QUIET = json.dumps({"kind": "account"})            # a run that sent nothing: a log is never empty
DAY = f"{TODAY:%Y-%m-%d}T"


def reasons(r):
    return [e.get("reason") for e in r.events if e["kind"] == "entries_blocked"]


class LateArrival(unittest.TestCase):
    """The answer to an entry is lost and the order is listed only much later."""

    def world(self, delay, **kw):
        r, b, wire, clock = session(path=lambda m: 100.0 if m < 29 else 100.7, minutes=0, **kw)
        real, parked = b.submit_entry, {}

        def submit(symbol, qty, side, stop, cid):
            parked.update(at=clock.now() + timedelta(seconds=delay), args=(symbol, qty, side, stop, cid))
            raise BrokerError("timed out")
        tick = b.tick

        def late():
            if parked and clock.now() >= parked["at"]:
                args = parked.pop("args")
                parked.clear()
                b.submit_entry = real
                real(*args)
            tick()
        b.submit_entry, b.tick = submit, late
        find = b.by_client_id
        b.by_client_id = lambda cid: (late(), find(cid))[1]
        b.parked = parked
        return r, b, wire, clock

    def test_it_is_adopted_whenever_it_appears_and_nothing_else_is_sent(self):
        for delay in (59, 61, 120, 1800):
            with self.subTest(delay):
                r, b, wire, clock = self.world(delay)
                r.run(max_minutes=20)
                if delay == 1800:
                    self.assertIn("order_unknown", r.blocks)
                    self.assertEqual(calls(b, "entry"), [])
                r.run(max_minutes=60)
                self.assertEqual(len(calls(b, "entry")), 1)
                self.assertNotIn("order_unknown", r.blocks)
                self.assertEqual([e["outcome"] for e in r.events if e["kind"] == "order_resolved"], ["found"])
                live = [o for o in b._all() if o["type"] == "stop" and o["status"] == "new"]
                self.assertEqual(sum(int(o["qty"]) for o in live), int(b.position("QQQ")["qty"]))

    def test_a_restart_does_not_forget_it(self):
        """The first process dies while sending. The second knows only what the log says."""
        for kill in (False, True):
            with self.subTest(kill=kill):
                r, b, wire, clock = self.world(3600)
                if kill:
                    hit = b.submit_entry

                    def die(*a):
                        try:
                            hit(*a)
                        except BrokerError:
                            raise Killed() from None
                    b.submit_entry = die
                    with self.assertRaises(Killed):
                        r.run(max_minutes=20)
                else:
                    r.run(max_minutes=20)
                self.assertEqual(run_journal.open_ids(r.events), {"t-e-202601200959L"})
                r2, _, wire2, _ = session(fake=b, clock=clock, data=b.bars)
                r2.earlier_fn, r2.earlier_read = (lambda day: run_journal.open_ids(r.events)), False
                r2.run(max_minutes=30)
                self.assertIn("order_unknown", r2.blocks)
                self.assertEqual([x for x in wire2.seen if x[1] == "POST"], [])
                r2.run(max_minutes=60)
                self.assertEqual(len(calls(b, "entry")), 1)
                self.assertNotIn("order_unknown", r2.blocks)

    def test_an_earlier_log_that_cannot_be_read_blocks_entries(self):
        def broken(day):
            raise RuntimeError("run 7 worked and left no log")
        r, b, wire, _ = session(path=hold)
        r.earlier_fn, r.earlier_read = broken, False
        r.run(max_minutes=20)
        self.assertIn("earlier_run_unknown", r.blocks)
        self.assertEqual(calls(b, "entry"), [])


class NextDay(unittest.TestCase):
    """An entry lost yesterday, listed today."""

    def test_it_blocks_the_next_day_and_is_adopted_when_it_appears(self):
        cid = "t-e-202601191459L"
        for appears in (True, False):
            with self.subTest(appears):
                r, b, wire, clock = session(path=hold, start=utc(9, 31))
                r.earlier_fn, r.earlier_read = (lambda day: {cid}), False
                r.run(max_minutes=40)
                self.assertIn("order_unknown", r.blocks)
                self.assertEqual(calls(b, "entry"), [])          # 10:00 had a signal
                self.assertEqual(run_journal.open_ids(r.events), {cid})      # carried to the run after this one
                if appears:
                    b.submit_entry("QQQ", 49, 1, 100.2, cid)
                    r.run(max_minutes=5)
                    self.assertNotIn("order_unknown", r.blocks)
                    live = [o for o in b._all() if o["type"] == "stop" and o["status"] == "new"]
                    self.assertEqual(sum(int(o["qty"]) for o in live), 49)
                r.run(max_minutes=400)
                self.assertIsNone(b.position("QQQ"))
                self.assertEqual([c[-1] for c in calls(b, "entry")][:1], [cid] if appears else [])

    def test_every_unknown_entry_is_carried_not_only_the_first(self):
        two = {"t-e-202601161459L", "t-e-202601191459S"}
        r, *_ = session(path=hold)
        r.earlier_fn, r.earlier_read = (lambda day: two), False
        r.run(max_minutes=3)
        self.assertEqual(run_journal.open_ids(r.events), two)

    def test_a_process_killed_while_sending_leaves_its_trace_on_disk(self):
        """A real process, a real SIGKILL inside the request, the real log file."""
        code = """
import os, signal, sys
from tests.trading import test_paper as P, test_network_faults as N
from trading import paper
clock = P.Clock(P.utc(9, 55))
fake = P.FakeAlpaca(clock, N.tape(P.hold))
fake.submit_entry = lambda *a: os.kill(os.getpid(), signal.SIGKILL)
real = paper.Runner
paper.AlpacaPaper = lambda k, s: fake
paper.live_bars = lambda s, a, b, k, x, raw=False, getter=None: [z for z in fake.bars if a.astimezone(P.ET).replace(tzinfo=None) <= z.ts <= b.astimezone(P.ET).replace(tzinfo=None)]
paper.Runner = lambda c, b, f, **kw: real({**P.CFG}, b, f, **{**kw, "now_fn": clock.now, "sleep_fn": clock.sleep})
paper.main(["--log", sys.argv[1], "--max-minutes", "20", "--without-control"])
"""
        env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, "-c", code, os.path.join(d, "log")], env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, -9, p.stderr[-800:])
            with open(os.path.join(d, "log"), encoding="utf-8") as f:
                self.assertEqual(run_journal.open_ids(run_journal.events(f.read())), {"t-e-202601200959L"})


class Resume(unittest.TestCase):
    """The owner allows entries again: only after the broker was asked about every unknown entry."""
    old, new = "t-e-202601191459L", "t-e-202601200959L"

    def settle(self, ids, prepare=None, fault=None):
        r, b, wire, clock = session(path=hold, start=utc(9, 40))
        r.earlier_fn = ids if callable(ids) else (lambda day: set(ids))
        if prepare:
            prepare(b)
        wire.plan = fault
        return settle_with_broker(r), run_journal.open_ids(r.events), kinds(r)

    def test_cases(self):
        self.assertEqual(self.settle([])[:2], (True, set()))
        ok, left, k = self.settle([self.old])                      # yesterday's day order, not at the broker
        self.assertEqual((ok, left, "order_closed" in k), (True, set(), True))
        ok, left, k = self.settle([self.old, self.new])            # today's may still arrive
        self.assertEqual((ok, left), (False, {self.new}))
        ok, left, k = self.settle([self.new], lambda b: b.submit_entry("QQQ", 5, 1, 90.0, self.new))
        self.assertEqual((ok, left, "order_resolved" in k), (True, set(), True))

    def test_an_unreadable_broker_forgets_nothing(self):
        for part in ("by_client", "/v2/orders?", "positions"):
            ok, _, k = self.settle([self.old], fault=lambda i, m, p, at: (FAULTS["503"], "before") if part in p else None)
            self.assertEqual((ok, run_journal.READ in k, "order_closed" in k), (False, False, False), part)

    def test_a_missing_log_is_accepted_only_with_a_clean_account(self):
        def broken(day):
            raise run_journal.Broken("run 7 worked and left no log", {self.old})
        ok, _, k = self.settle(broken)
        self.assertEqual((ok, "journal_reset" in k, run_journal.READ in k), (True, True, True))
        ok, _, k = self.settle(broken, lambda b: b.submit_entry("QQQ", 5, 1, 90.0, "t-e-202601200945L"))
        self.assertEqual((ok, run_journal.READ in k), (False, False))


class RealTime(unittest.TestCase):
    def test_waiting_counts_the_time_spent_in_requests(self):
        for cost in (0.1, 1.0, 4.0, 12.75):
            clock = P.Clock(utc(10, 0))

            class Slow:
                def order(self, oid):
                    clock.t += timedelta(seconds=cost)
                    return {"id": oid, "status": "partially_filled"}
            r = Runner(P.CFG, Slow(), None, now_fn=clock.now, sleep_fn=clock.sleep, log=lambda line: None)
            t = clock.t
            r._wait("x", seconds=10, part=1.5)
            real = (clock.t - t).total_seconds()
            self.assertLessEqual(real, 1.5 + 2 * cost + 0.05, cost)       # the first look, then at most one request too many

    def test_the_real_clock_is_monotonic(self):
        r = Runner(P.CFG, None, None, log=lambda line: None)
        self.assertIs(r.mono, time.monotonic)


class SeenWorking(unittest.TestCase):
    def test_a_new_stop_of_the_wrong_size_or_under_cancel_is_not_protection(self):
        for lie in ({"qty": "48"}, {"status": "pending_cancel"}, {"filled_qty": "1"}):
            r, b, _, _ = session(path=hold, stop_leg=False)
            real = b.order
            b.order = lambda oid: {**o, **lie} if (o := real(oid))["type"] == "stop" else o
            r.run(max_minutes=8)
            self.assertIn("protection_failed", kinds(r), lie)
            self.assertNotIn("protection_restored", kinds(r), lie)
            self.assertTrue(r.failed)


class Afterwards(unittest.TestCase):
    """Side effects of the fixes for the reviewer's batch."""

    def test_a_stop_restored_a_moment_ago_does_not_make_the_history_look_incomplete(self):
        r, b, _, _ = session(path=hold, stop_leg=False)
        r.run(max_minutes=20)
        self.assertIn("protection_restored", kinds(r))
        self.assertNotIn("protection_unknown", [e.get("reason") for e in r.events])

    def test_an_execution_without_its_order_is_noticed_whenever_it_appears(self):
        """In the middle of a quiet session within minutes; just before the end at the end."""
        for after, minutes, during in ((3, 15, True), (3, 5, False)):
            with self.subTest(minutes=minutes):
                r, b, _, clock = session(path=P.quiet)
                real, t0 = b.executions, clock.now()
                b.executions = lambda *a: {**real(*a), **({"ghost": [(utc(9, 40).astimezone(P.ET).replace(tzinfo=None), 10, 100.0)]} if clock.now() > t0 + timedelta(minutes=after) else {})}
                r.run(max_minutes=minutes)
                at = [e["t"] for e in r.events if e.get("reason") == "protection_unknown"]
                self.assertTrue(at and r.failed)
                self.assertEqual(at[0] < P.iso(clock.now() - timedelta(minutes=2)), during)

    def test_a_stop_that_is_only_received_protects_nothing(self):
        e = {"id": "1", "client_order_id": "t-e-1", "type": "market", "side": "buy", "qty": "5", "filled_qty": "5", "status": "filled", "submitted_at": DAY + "15:00:00Z", "filled_at": DAY + "15:00:01Z", "legs": None}
        s = {"id": "2", "client_order_id": "t-s-1-0", "type": "stop", "side": "sell", "qty": "5", "filled_qty": "0", "submitted_at": DAY + "15:00:01Z", "created_at": DAY + "15:00:01Z", "legs": None}
        for status, want in (("new", "ok"), ("pending_new", "breach")):
            r = exposure.report([e, {**s, "status": status}], "t", exposure.ts(DAY + "15:00:30Z"), (), B.whole([e]))
            self.assertEqual(r["status"], want)

    def test_a_stop_that_is_confirmed_late_is_then_declared_once(self):
        r, b, _, clock = session(path=hold, stop_leg=False)
        order, orders = b.order, b.orders
        told = lambda o: {**o, "status": "pending_new"} if o["type"] == "stop" and clock.now() < utc(10, 0, 12) else o     # noqa: E731
        b.order, b.orders = (lambda i: told(order(i))), (lambda *a: [told(o) for o in orders(*a)])
        r.run(max_minutes=20)
        k = [e for e in r.events if e["kind"].startswith("protection_")]
        self.assertEqual([e["kind"] for e in k], ["protection_unconfirmed", "protection_restored"])
        self.assertEqual(len(calls(b, "stop")), 1)                     # never a second stop beside it
        self.assertFalse(r.exposed)


class NotApproved(unittest.TestCase):
    def test_replace_cannot_be_switched_on_by_the_configuration(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")
            with open(p, "w") as f:
                json.dump({**P.CFG, "exit_mode": "replace"}, f)
            with self.assertRaises(SystemExit):
                paper_main(["--config", p, "--log", os.path.join(d, "log")])
            self.assertFalse(os.path.exists(os.path.join(d, "log")))


class Journal(unittest.TestCase):
    day = date(2026, 12, 23)
    cid = "myai-noise-e-202612231031L"

    def ids(self, *events):
        return run_journal.open_ids([{"t": "x", **e} for e in events])

    def test_outcomes(self):
        sent = {"kind": "entry_sending", "order": self.cid}
        self.assertEqual(self.ids(sent), {self.cid})
        self.assertEqual(self.ids(sent, {"kind": "entry", "order": self.cid}), set())
        self.assertEqual(self.ids(sent, {"kind": "entry_error", "order": self.cid, "unknown": False}), set())
        self.assertEqual(self.ids(sent, {"kind": "entry_error", "order": self.cid, "unknown": True}), {self.cid})
        self.assertEqual(self.ids(sent, {"kind": "entry_error", "order": self.cid, "unknown": True}, {"kind": "order_resolved", "order": self.cid, "outcome": "found"}), set())
        self.assertEqual(self.ids({"kind": "entry_error", "order": self.cid}), {self.cid})             # a log of the old version
        self.assertEqual(self.ids({"kind": "order_carried", "order": self.cid}), {self.cid})
        self.assertEqual(self.ids({"kind": "entries_blocked", "order": self.cid, "reason": "order_unknown"}), {self.cid})
        self.assertEqual(run_journal.open_ids(run_journal.events(json.dumps(sent) + '\n{"kind": "ent')), {self.cid})       # killed while writing

    def github(self, runs, logs, jobs=None):
        def get(url, token):
            if "/workflows/" in url:
                n = int(url.split("&page=")[1])
                newest = sorted(runs, key=lambda r: r["created_at"], reverse=True)
                return json.dumps({"total_count": len(runs), "workflow_runs": newest[100 * (n - 1):100 * n]}).encode()
            n = url.split("/runs/")[1].split("/")[0] if "/runs/" in url else None
            if url.endswith("/artifacts"):
                return json.dumps({"artifacts": [{"id": int(n) * 10, "name": f"paper-log-{n}", "expired": False}] if int(n) in logs else []}).encode()
            if url.endswith("/jobs"):
                return json.dumps({"jobs": (jobs or {}).get(int(n), [])}).encode()
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                z.writestr("paper-log.jsonl", logs[int(url.split("/artifacts/")[1].split("/")[0]) // 10])
            return out.getvalue()
        return lambda run_id="99": run_journal.unresolved("o/r", "t", run_id, self.day, get=get)

    def run_(self, i, status="completed", title="run"):
        return {"id": i, "status": status, "display_title": title, "created_at": f"2026-12-23T1{i}:00:00Z"}

    def test_reading_earlier_runs(self):
        lost = json.dumps({"kind": "entry_sending", "order": self.cid})
        found = json.dumps({"kind": "order_resolved", "order": self.cid, "outcome": "found"})
        self.assertEqual(self.github([self.run_(1)], {1: lost})(), {self.cid})
        self.assertEqual(self.github([self.run_(2), self.run_(1)], {1: lost, 2: found})(), set())       # newest first, as GitHub lists them
        self.assertEqual(self.github([self.run_(1), self.run_(2)], {1: lost, 2: QUIET})(), {self.cid})
        self.assertEqual(self.github([self.run_(1), self.run_(3, "pending"), self.run_(4, title="flatten")], {1: QUIET})(), set())
        self.assertEqual(self.github([self.run_(5, "in_progress")], {})("5"), set())                    # ourselves

    def test_a_resume_counts_by_what_its_log_says_not_by_its_title(self):
        lost, read = json.dumps({"kind": "entry_sending", "order": self.cid}), json.dumps({"kind": "journal_read"})
        resume = self.run_(2, title="resume")
        closed, kept = json.dumps({"kind": "order_closed", "order": self.cid}), json.dumps({"kind": "order_carried", "order": self.cid})
        self.assertEqual(self.github([self.run_(1), resume], {1: lost, 2: QUIET})(), {self.cid})
        self.assertEqual(self.github([self.run_(1), resume], {1: lost, 2: f"{closed}\n{read}"})(), set())
        self.assertEqual(self.github([self.run_(1), resume], {1: lost, 2: f"{kept}\n{read}"})(), {self.cid})
        self.assertEqual(self.github([resume, self.run_(3)], {2: read, 3: lost})(), {self.cid})             # lost after the decision

    def test_an_old_unknown_is_not_forgotten_however_long_the_bot_was_off(self):
        """Lost on a Monday in November; nothing but waiting and control runs since then."""
        lost = {**self.run_(1), "created_at": "2026-11-02T15:00:00Z"}
        idle = [{"id": 1000 + n, "status": "completed", "display_title": "run", "created_at": f"2026-12-{1 + n // 24:02d}T{n % 24:02d}:00:00Z"} for n in range(240)]
        self.assertEqual(self.github([lost, *idle], {1: json.dumps({"kind": "entry_sending", "order": self.cid})})(), {self.cid})

    def test_it_reads_back_only_to_the_newest_complete_log(self):
        read = json.dumps({"kind": "journal_read"})
        self.assertEqual(self.github([self.run_(1), self.run_(2), self.run_(3)], {1: "damaged {\n{}\n", 2: read, 3: QUIET})(), set())

    def test_nor_does_it_open_older_pages(self):
        """A complete log on the first page; the damaged one is more than a hundred runs back."""
        old = {**self.run_(1), "created_at": "2026-01-02T15:00:00Z"}
        idle = [{"id": 1000 + n, "status": "completed", "display_title": "run", "created_at": f"2026-12-{1 + n // 24:02d}T{n % 24:02d}:00:00Z"} for n in range(150)]
        self.assertEqual(self.github([old, *idle], {1: "damaged {\n{}\n", 1149: json.dumps({"kind": "journal_read"})})(), set())

    def test_damage(self):
        ok = json.dumps({"kind": "entry_sending", "order": self.cid})
        self.assertEqual(len(run_journal.events(ok + '\n{"kind": "entr')), 1)              # cut off while writing: nothing was sent yet
        for text in ('{"kind": "entr\n' + ok, ok + '\n{"kind": "entr\n', ok + "\n[]\n"):
            with self.assertRaises(ValueError):
                run_journal.events(text)
            with self.assertRaises(run_journal.Broken):
                self.github([self.run_(1)], {1: text})()
        with self.assertRaises(run_journal.Broken) as c:
            self.github([self.run_(1), self.run_(2)], {1: ok, 2: "{\n" + ok})()
        self.assertEqual(c.exception.known, {self.cid})

    def test_a_run_that_worked_and_left_nothing_is_an_error(self):
        worked = [{"runner_id": 3, "steps": [{"name": "Run the paper session (refuses any non-paper endpoint or key)", "conclusion": "cancelled"}]}]
        vanished = [{"runner_id": 3, "steps": [{"name": worked[0]["steps"][0]["name"], "status": "in_progress", "conclusion": None}]}]       # the machine died
        for jobs in (worked, vanished, [{"runner_id": 3, "steps": []}]):
            with self.assertRaises(RuntimeError):
                self.github([self.run_(1), self.run_(2)], {2: QUIET}, {1: jobs})()
            self.assertEqual(self.github([self.run_(1), self.run_(2, title="resume")], {2: json.dumps({"kind": "journal_read"})}, {1: jobs})(), set())
        waited = [{"runner_id": 0, "steps": []}]
        self.assertEqual(self.github([self.run_(1)], {}, {1: waited})(), set())
        with self.assertRaises(RuntimeError):
            self.github([self.run_(1, "in_progress")], {})()

    def test_the_token_does_not_follow_a_redirect(self):
        import urllib.request
        q = urllib.request.Request("https://api.github.com/x", headers={"Authorization": "Bearer secret"})
        n = run_journal._NoAuthRedirect().redirect_request(q, None, 302, "Found", {}, "https://blob.example/zip?sig=1")
        self.assertFalse(n.has_header("Authorization"))
        with self.assertRaises(OSError):
            run_journal._NoAuthRedirect().redirect_request(q, None, 302, "Found", {}, "http://blob.example/zip")


class Unprotected(unittest.TestCase):
    def test_time_without_a_stop_is_found_again_after_a_restart(self):
        f = P.Faults()
        for gap, bad in ((3, False), (60, True)):
            with self.subTest(gap):
                b, clock, data = f.held()
                f.drop_stops(b)
                clock.t += timedelta(seconds=gap)
                r = f.again(b, data)
                r.run(max_minutes=5)
                self.assertIn("flatten", kinds(r))        # a stop that an earlier process cancelled: its exit is finished, no second stop
                self.assertIsNone(b.position("QQQ"))
                self.assertEqual("unprotected_time" in r.blocks, bad)
                self.assertTrue(r.failed)
                if bad:
                    e = [e for e in r.events if e["kind"] == "exposure"]
                    self.assertEqual([(x["status"], x["no_stop_s"]) for x in e], [("breach", 60.0)])
                r = f.again(b, data)                                    # a third process measures the same
                r.run(max_minutes=5)
                self.assertEqual("unprotected_time" in r.blocks, bad)

    def dead(self, until):
        """The reviewer's case: the stop is cancelled for an exit, then the connection is gone."""
        t = {}

        def plan(i, method, path, at):
            if method == "DELETE" and "from" not in t:
                t["from"] = at
                return None
            if "from" in t and at < until(t["from"]):
                return FAULTS["timeout"], "before"
        r, b, wire, clock = session(plan)
        r.run(max_minutes=400)
        return r, b, wire, clock, t

    def test_connection_lost_after_the_stop_was_cancelled(self):
        r, b, _, _, _ = self.dead(lambda t: t + timedelta(seconds=100))
        self.assertIsNone(b.position("QQQ"))
        self.assertTrue(r.failed)
        self.assertIn("unprotected_time", r.blocks)
        self.assertGreater(max(e["no_stop_s"] for e in r.events if e["kind"] == "exposure"), 99)
        self.assertEqual(len(calls(b, "entry")), 1)

    def test_connection_lost_until_after_the_close(self):
        """Nothing can be repaired from here. It must be loud, and the next run must see it."""
        r, b, _, clock, _ = self.dead(lambda t: utc(16, 5))
        self.assertTrue(r.failed)
        self.assertEqual([e["status"] for e in r.events if e["kind"] == "exposure"], ["unknown"])
        self.assertIn("protection_unknown", r.blocks)
        clock.t = utc(16, 6)
        r2, *_ = session(fake=b, clock=clock, data=b.bars)
        r2.reconcile()
        r2.measure()
        self.assertIn("unprotected_time", r2.blocks)

    def test_an_unproven_time_at_the_end_is_a_red_job(self):
        r, *_ = session()
        r.measure(final=True)
        self.assertTrue(r.failed)

    def test_history_unreadable_then_a_restart(self):
        """The bare minute happened while nobody could read. Blind runs block; the first that sees, finds it."""
        f = P.Faults()
        b, clock, data = f.held()
        f.drop_stops(b)
        clock.t += timedelta(seconds=60)
        real = b.orders

        def blind(*a):
            raise BrokerError("503")
        b.orders = blind
        for _ in range(2):
            r = f.again(b, data)
            r.run(max_minutes=3)
            self.assertIn("protection_unknown", r.blocks)
            self.assertIn("book_unreadable", r.blocks)
            self.assertTrue(r.failed)
        b.orders = real
        r = f.again(b, data)
        r.run(max_minutes=3)
        self.assertNotIn("protection_unknown", r.blocks)
        self.assertIn("unprotected_time", r.blocks)
        self.assertGreater(max(e["no_stop_s"] for e in r.events if e["kind"] == "exposure"), 400)

    def test_executions_that_lag_are_unknown_and_heal(self):
        r, b, _, _ = session(path=hold)
        real = b.executions
        b.executions = lambda *a: {}
        r.run(max_minutes=10)
        self.assertIn("protection_unknown", r.blocks)
        self.assertNotIn("unprotected_time", r.blocks)
        b.executions = real
        r.run(max_minutes=3)
        self.assertNotIn("protection_unknown", r.blocks)

    def entry(self, first, last):
        """Seven shares in two parts; the leg works only from the last one."""
        t = lambda s: f"2026-12-22T17:30:{s:09.6f}Z"                  # noqa: E731
        e = {"id": "1", "client_order_id": "t-e-1", "type": "market", "side": "sell", "qty": "7", "filled_qty": "7", "status": "filled", "submitted_at": t(9), "filled_at": t(last),
             "legs": [{"id": "2", "client_order_id": "u", "type": "stop", "side": "buy", "qty": "7", "filled_qty": "0", "status": "held", "submitted_at": t(9), "created_at": t(9)}]}
        ex = {"1": [(exposure.ts(t(first)), -3.0), (exposure.ts(t(last)), -4.0)]}
        return exposure.report([e], "t", exposure.ts(t(59)), (), ex)

    def test_the_first_part_of_an_entry_is_bare_until_the_last(self):
        r = self.entry(11.745301, 12.869482)                             # the real trade of 2026-12-22
        self.assertEqual((r["status"], r["worst_no_stop_s"]), ("ok", 1.124))
        r = self.entry(11.745301, 19.0)
        self.assertEqual((r["status"], r["worst_no_stop_s"]), ("breach", 7.255))

    def test_an_entry_that_fills_in_parts_in_the_runner(self):
        """3 of 49 at once, the rest eight seconds later: the runner sees a complete order and a breach."""
        r, b, _, clock = session(path=hold)
        submit = b.submit_entry

        def slow(*a):
            o = submit(*a)
            t = clock.now()
            o["_ex"] = [(t, 3, 100.71), (t + timedelta(seconds=8), 46, 100.71)]
            o["filled_at"] = o["updated_at"] = P.iso(t + timedelta(seconds=8))
            return o
        b.submit_entry = slow
        r.run(max_minutes=10)
        self.assertIn("unprotected_time", r.blocks)
        self.assertEqual([e["no_stop_s"] for e in r.events if e["kind"] == "exposure"], [8.0])

    def test_a_normal_exit_is_measured_and_allowed(self):
        r, b, _, _ = session()
        r.run(max_minutes=400)
        self.assertEqual([e["status"] for e in r.events if e["kind"] == "exposure"], ["ok"])
        self.assertFalse(r.failed)


class Ownership(unittest.TestCase):
    def order(self, i, cid, side, qty, at, filled=None, sub=None, px=100, **kw):
        filled = qty if filled is None else filled
        return {"id": i, "client_order_id": cid, "side": side, "type": "market", "qty": str(qty), "filled_qty": str(filled), "filled_avg_price": str(px), "updated_at": DAY + at,
                "submitted_at": DAY + (sub or at), "filled_at": DAY + at if filled == qty else None, "status": "filled" if filled == qty else "canceled", "legs": None, **kw}

    def book(self, orders, ex):
        from trading.paper import to_local
        rows = {k: [(to_local(DAY + t), n, 100.0) for t, n in v] for k, v in ex.items()}
        return build_book(orders, "t", TODAY, rows)

    def test_others_order_that_fills_in_parts_around_their_own_sale(self):
        """They bought 5 at 15:10, sold them at 15:15, and their order completed at 15:20: our 10 are untouched."""
        us, sale = self.order("1", "t-e-A", "buy", 10, "15:00:00Z"), self.order("3", "x2", "sell", 5, "15:15:00Z")
        for theirs, more in ((self.order("2", "x1", "buy", 10, "15:20:00Z", sub="15:10:00Z"), [("15:20:00Z", 5)]),
                             (self.order("2", "x1", "buy", 10, "15:20:00Z", filled=5, sub="15:10:00Z"), [])):
            b = self.book([us, theirs, sale], {"1": [("15:00:00Z", 10)], "2": [("15:10:00Z", 5), *more], "3": [("15:15:00Z", -5)]})
            self.assertEqual((b.qty, b.closed_by_others), (10, None))
            self.assertEqual(build_book([us, theirs, sale], "t", TODAY).qty, 5)     # what the order records alone said

    def test_others_sell_while_our_entry_is_still_filling(self):
        us, sale = self.order("1", "t-e-A", "buy", 10, "15:00:09Z", sub="15:00:00Z"), self.order("3", "x2", "sell", 2, "15:00:05Z")
        b = self.book([us, sale], {"1": [("15:00:01Z", 4), ("15:00:09Z", 6)], "3": [("15:00:05Z", -2)]})
        self.assertEqual((b.qty, b.total, [q for _, q in b.cuts]), (8, 8, [-2]))

    def test_executions_that_do_not_add_up(self):
        us, theirs = self.order("1", "t-e-A", "buy", 10, "15:00:00Z"), self.order("2", "x1", "buy", 5, "15:10:00Z")
        with self.assertRaises(BrokerError):
            self.book([us, theirs], {"1": [("15:00:00Z", 10)]})
        self.assertEqual(self.book([us, theirs], {"2": [("15:10:00Z", 5)]}).qty, 10)        # only ours is behind

    def test_in_the_runner(self):
        """Their order fills in two parts around their sale while we hold: our stop keeps its size."""
        f = P.Faults()
        b, clock, data = f.held()
        o = b._add(dict(client_order_id="other-b", side="buy", type="market", qty="40", filled_qty="0", status="new"))
        b._fill(o, 20, 100.6)
        clock.t += timedelta(seconds=30)
        f.other(b, clock, "sell", 20)
        clock.t += timedelta(seconds=30)
        b._fill(o, 20, 100.6)
        r = f.again(b, data)
        r.run(max_minutes=3)
        self.assertEqual((r.book().qty, f.stops(b)), (49, 49))
        self.assertNotIn("closed_by_others", r.blocks)

    def test_pages(self):
        asked = []

        def http(method, url, headers, body=None):
            asked.append(url)
            start = 100 if "page_token" in url else 0
            return 200, [{"id": f"a{i}", "order_id": "1", "symbol": "QQQ" if i % 2 else "SPY", "side": "sell_short", "qty": "1", "price": "5",
                          "transaction_time": DAY + "15:00:00Z"} for i in range(start, 100 if not start else 130)]
        got = AlpacaPaper("PK-t", "s", http=http, sleep=lambda s: None).executions("QQQ", "2026-01-01T00:00:00Z")
        self.assertEqual((len(asked), len(got["1"]), got["1"][0][1]), (2, 65, -1))


class Answers(unittest.TestCase):
    """HTTP 200 that says something else than what was asked."""

    def test_an_answer_about_another_order_is_no_answer(self):
        body = {"client_order_id": "t-x-1", "symbol": "QQQ", "side": "sell", "qty": "7"}
        for bad in ({"client_order_id": "t-x-2"}, {"symbol": "SPY"}, {"side": "buy"}, {"qty": "70"}, {"qty": "nan"}):
            posts, looks = [], []

            def http(method, url, headers, sent=None):
                (posts if method == "POST" else looks).append(url)
                good = {"id": "1", "status": "new", **body}
                return 200, {**good, **bad} if method == "POST" else good
            got = AlpacaPaper("PK-t", "s", http=http, sleep=lambda s: None).submit_market("QQQ", 7, -1, "t-x-1")
            self.assertEqual((got["client_order_id"], got["qty"], len(posts), len(looks)), ("t-x-1", "7", 1, 1), bad)


class HeldBar(unittest.TestCase):
    def test_a_signal_from_a_bar_that_waited_for_confirmation_is_too_late_to_enter(self):
        """The jump at 09:59 is confirmed at 10:00: the decision of 09:59 must not trade a minute late."""
        path = lambda m: 100.0 if m < 29 else 106.0             # noqa: E731
        r, b, _, _ = session(path=path)
        r.run(max_minutes=20)
        self.assertIn("bar_held", kinds(r))
        late = [e for e in r.events if e["kind"] == "reject" and e["reason"] == "stale_live"]
        self.assertGreaterEqual(late[0]["late_s"], 60)
        for c in calls(b, "entry"):
            self.assertNotIn("202601200959", c[-1])


class RealRecords(unittest.TestCase):
    def test_a_real_stop_that_was_touched(self):
        """Paper broker, 2026-12-23, SPY: listed as held from the start; submitted_at became the moment of the touch."""
        e = {"id": "1", "client_order_id": "t-e-3", "type": "market", "side": "buy", "qty": "1", "filled_qty": "1", "status": "filled", "created_at": "2026-12-23T15:09:47.323513048Z",
             "submitted_at": "2026-12-23T15:09:47.343106743Z", "filled_at": "2026-12-23T15:09:48.048821Z", "legs": [
                 {"id": "2", "client_order_id": "u2", "type": "limit", "side": "sell", "qty": "1", "filled_qty": "0", "status": "canceled", "created_at": "2026-12-23T15:09:47.323513048Z",
                  "submitted_at": "2026-12-23T15:09:48.06907216Z", "canceled_at": "2026-12-23T15:10:14.854130106Z"},
                 {"id": "3", "client_order_id": "u3", "type": "stop", "side": "sell", "qty": "1", "filled_qty": "1", "status": "filled", "created_at": "2026-12-23T15:09:47.323513048Z",
                  "submitted_at": "2026-12-23T15:10:14.870623926Z", "filled_at": "2026-12-23T15:10:15.73714578Z"}]}
        r = exposure.report([e], "t", exposure.ts("2026-12-23T15:20:00Z"), (), B.whole([e]))
        self.assertEqual((r["status"], r["worst_no_stop_s"]), ("ok", 0))


class ExitRaces(unittest.TestCase):
    """The target is being moved while the stop is hit."""

    def crash(self, m):                                          # out at 11:00, and through the stop two minutes later
        return 100.0 if m < 29 else (100.7 if m < 89 else (100.3 if m < 91 else 99.0))

    def check(self, r, b, wires, label):
        self.assertEqual((B.held(b), B.working(b)), (0, (0, 0)), (label, kinds(r)[-6:]))
        sold = sum(int(o["filled_qty"]) for o in b._all() if o["side"] == "sell")
        self.assertEqual(sold, 49, label)
        self.assertGreaterEqual(min(q for w in wires for _, q in w.signs), 0, label)

    def test_stop_fills_behind_a_resting_or_partly_filled_exit(self):
        for move in ("rest", "part"):
            r, b, w, _ = B.run(path=self.crash, move=move)
            r.run(max_minutes=92)                                # before the next signal of the day
            self.check(r, b, [w], move)
            self.assertEqual(bool(calls(b, "stop_fill")), move == "rest")
            self.assertEqual(len(calls(b, "exit")), move == "part")      # a market order only once the stop is gone

    def test_the_emergency_exit_meets_the_stop(self):
        """The stop is hit in full or in part at the moment an unsafe exit cancels it."""
        for part in (49, 20, 1, 0):
            for how in ("close", "emergency"):
                with self.subTest(part=part, how=how):
                    r, b, w, clock = B.run(path=hold, move="rest")
                    if how == "emergency":
                        r.control_fn = lambda: (clock.now() < utc(10, 20), "flatten")
                    real, hit = b.cancel, []

                    def cancel(oid):
                        o = b.order(oid)
                        if o["type"] == "stop" and o["status"] in B.LIVE and not hit:
                            hit.append(oid)
                            if part:
                                b._fill(o, part, 100.2)
                        real(oid)
                    b.cancel = cancel
                    r.run(max_minutes=400)
                    self.assertEqual(len(hit), 1)
                    self.check(r, b, [w], (part, how))
                    self.assertEqual(sum(c[2] for c in calls(b, "exit")), 49 - part)      # only what the stop left
                    self.assertIn("unsafe_exit", r.blocks)
                    self.assertTrue(r.failed)

    def test_the_emergency_exit_waits_for_a_stop_whose_cancel_is_not_answered(self):
        """Cancel requested, not confirmed for 25 seconds, then the stop fills after all: no second sale."""
        r, b, w, clock = B.run(path=hold, move="rest")
        r.control_fn = lambda: (clock.now() < utc(10, 20), "flatten")
        real_order, real_cancel, asked = b.order, b.cancel, {}

        def order(oid):
            o = real_order(oid)
            if oid in asked and o["status"] == "pending_cancel" and clock.now() >= asked[oid] + timedelta(seconds=25):
                o["status"] = "new"
                b._fill(o, 49, 100.2)
            return o

        def cancel(oid):
            o = real_order(oid)
            if o["type"] == "stop" and o["status"] in ("new", "pending_cancel"):
                asked.setdefault(oid, clock.now())
                o["status"] = "pending_cancel"
            elif o["type"] != "limit":
                real_cancel(oid)
        b.order, b.cancel = order, cancel
        r.run(max_minutes=400)
        self.assertEqual(calls(b, "exit"), [])
        self.assertIsNone(b.position("QQQ"))

    def test_with_the_reply_to_the_move_lost_and_a_restart(self):
        r, b, w, _ = B.run(path=self.crash, move="part")
        r.run(max_minutes=80)
        n = next(x[0] for x in w.seen if x[1] == "PATCH")
        for when in ("before", "after"):
            for name in ("timeout", "503", "empty"):
                r, b, w, _ = B.run(lambda i, *_: (FAULTS[name], when) if i == n else None, path=self.crash, move="part")
                r.run(max_minutes=92)
                self.check(r, b, [w], (name, when))
            r, b, w, clock = B.run(lambda i, *_: (boom(Killed), when) if i == n else None, path=self.crash, move="part")
            with self.assertRaises(Killed):
                r.run(max_minutes=400)
            # before the move the stop covers it; after a partial exit only the resting exit is left
            self.assertEqual(B.working(b), (49, 0) if when == "before" else (0, B.held(b)))
            clock.sleep(240)                                     # the stop is hit in the meantime
            r2, _, w2, _ = B.run(fake=b, clock=clock)
            r2.run(max_minutes=20)                               # before the next signal of the day
            self.check(r2, b, [w, w2], ("killed", when))


if __name__ == "__main__":
    unittest.main()
