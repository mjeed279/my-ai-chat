"""E5: the independent closer beside a runner that lives, dies, hangs or races it. And the orders an
earlier process of the day had confirmed. Simulated broker, through the real client."""
import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from tests.trading import test_paper as P
from tests.trading.test_network_faults import FAULTS, Killed, Wire, boom, ours_working, session, tape
from tests.trading.test_paper import CFG, Clock, FakeAlpaca, breakout, calls, hold, iso, kinds, utc
from trading import closer, pulse, run_journal
from trading import paper
from trading.closer import Closer, every, runner_at_work
from trading.paper import AlpacaPaper, Runner

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def beside(b, clock, alive=lambda: False, plan=None):
    """A closer on the same broker account, with its own connection."""
    wire = Wire(b, plan)
    r = Runner(CFG, AlpacaPaper("PK-test", "s", http=wire, sleep=clock.sleep), lambda *a: [], now_fn=clock.now, sleep_fn=clock.sleep, log=lambda line: None)
    return Closer(r, alive), r, wire


def qty(b):
    return int((b.position("QQQ") or {"qty": 0})["qty"])


def why(r):
    return [e["reason"] for e in r.events if e["kind"] == "closer_acting"]


def killed_after_the_stop_was_cancelled():
    """The worst death: 11:00, the stop is gone, the exit was never sent."""
    r, b, wire, clock = session(lambda i, m, p, at: (boom(Killed), "before") if m == "POST" and at > utc(10, 30) else None)
    try:
        r.run(max_minutes=80)
    except Killed:
        pass
    assert qty(b) == 49 and not [o for o in b._all() if o["type"] == "stop" and o["status"] == "new"]
    return b, clock


class Quiet(unittest.TestCase):
    def test_beside_a_healthy_position_it_only_looks(self):
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        c, cr, wire = beside(b, clock, alive=lambda: True)
        self.assertTrue(c.run(max_minutes=120))
        self.assertEqual({m for _, m, _, _ in wire.seen}, {"GET"})
        self.assertEqual((qty(b), [k for k in kinds(cr) if k != "closer_seen"]), (49, ["closer_watching", "closer_handoff"]))

    def test_without_a_position_it_never_sends_anything_all_day(self):
        clock = Clock(utc(9, 31))
        c, cr, wire = beside(FakeAlpaca(clock, tape(P.quiet)), clock)
        self.assertTrue(c.run(max_minutes=400))
        self.assertEqual({m for _, m, _, _ in wire.seen}, {"GET"})
        self.assertEqual(kinds(cr)[-1], "closer_done")
        self.assertLess(len(wire.seen), 390 * 41)                            # 40 a minute of the 200 that Alpaca allows
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        c, cr, wire = beside(b, clock, alive=lambda: True)
        c.run(max_minutes=60)
        self.assertLess(len(wire.seen), 60 * 75)                             # 60 and the full looks while a position is held


class Dead(unittest.TestCase):
    def test_killed_between_the_cancel_and_the_exit(self):
        b, clock = killed_after_the_stop_was_cancelled()
        t = clock.now()
        c, cr, wire = beside(b, clock)
        self.assertFalse(c.run(max_minutes=30))
        self.assertEqual((qty(b), why(cr), ours_working(b)), (0, ["bare"], []))
        self.assertLess((calls(b, "exit")[0][1] - t).total_seconds(), 75)
        self.assertEqual(calls(b, "exit")[0][2:], (49, -1, "t-x-202601200959L-0"))      # the runner's own id

    def test_every_moment_of_death(self):
        """The runner dies at any request around the exit; the closer alone brings the account flat."""
        r, b, wire, _ = session()
        r.run(max_minutes=80)
        steps = [n for n, m, p, at in wire.seen if utc(10, 59) < at < utc(11, 2)]
        self.assertGreater(len(steps), 5)
        for n in steps:
            for when in ("before", "after"):
                r, b, w, clock = session(lambda i, *_: (boom(Killed), when) if i == n else None)
                with self.assertRaises(Killed):
                    r.run(max_minutes=80)
                c, cr, w2 = beside(b, clock)
                c.run(max_minutes=20)
                self.assertEqual((qty(b), ours_working(b)), (0, []), (n, when, kinds(cr)))
                self.assertGreaterEqual(min([q for x in (w, w2) for _, q in x.signs] or [0]), 0, (n, when))
                self.assertLessEqual(len(calls(b, "exit")), 1, (n, when))

    def test_no_runner_for_five_minutes(self):
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)                                                # protected, then nobody
        t = clock.now()
        c, cr, _ = beside(b, clock)
        self.assertFalse(c.run(max_minutes=30))
        self.assertEqual((qty(b), why(cr)), (0, ["alone"]))
        self.assertGreaterEqual(calls(b, "exit")[0][1] - t, closer.ALONE)

    def test_a_hand_over_between_two_jobs_is_not_a_death(self):
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        t = clock.now()
        c, cr, _ = beside(b, clock, alive=lambda: not t + timedelta(minutes=5) < clock.now() < t + timedelta(minutes=9))
        self.assertTrue(c.run(max_minutes=60))
        self.assertEqual(qty(b), 49)

    def test_a_runner_that_hangs_is_closed_before_the_close_also_on_a_short_day(self):
        for end, offset in ((utc(16, 0), "16:00"), (utc(13, 0), "13:00")):
            r, b, _, clock = session(path=hold)
            r.run(max_minutes=20)
            b.clock = lambda: {"is_open": True, "next_open": "2026-01-21T09:30:00-05:00", "next_close": f"2026-01-20T{offset}:00-05:00"}
            c, cr, _ = beside(b, clock, alive=lambda: True)
            self.assertFalse(c.run(max_minutes=400))
            self.assertEqual((qty(b), why(cr)), (0, ["close"]))
            self.assertTrue(end - closer.LEAD <= calls(b, "exit")[0][1] < end - timedelta(minutes=2), offset)

    def test_it_waits_for_the_open_and_leaves_on_a_holiday(self):
        clock = Clock(utc(9, 0))
        b = FakeAlpaca(clock, tape(P.quiet))
        b.clock = lambda: {"is_open": clock.now() >= utc(9, 30), "next_open": "2026-01-20T09:30:00-05:00", "next_close": "2026-01-20T16:00:00-05:00"}
        c, cr, _ = beside(b, clock)
        c.run(max_minutes=60)
        self.assertEqual([k for k in kinds(cr) if k != "closer_seen"], ["closer_watching", "closer_handoff"])
        clock = Clock(utc(9, 0))
        b = FakeAlpaca(clock, tape(P.quiet), is_open=False)
        c, cr, _ = beside(b, clock)
        self.assertTrue(c.run())
        self.assertEqual((kinds(cr), clock.now()), (["closer_shut"], utc(9, 0)))


class Judgement(unittest.TestCase):
    def test_a_runner_that_is_quick_is_left_alone(self):
        """The stop is gone and comes back: within the grace the closer only looks."""
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        t, real = clock.now(), b.orders
        stop = next(o for o in b._all() if o["type"] == "stop")

        def orders(*a):
            stop["status"] = "pending_replace" if timedelta(seconds=60) <= clock.now() - t < timedelta(seconds=61.5) else "new"
            return real(*a)
        b.orders = orders
        c, cr, wire = beside(b, clock, alive=lambda: True)
        self.assertTrue(c.run(max_minutes=10))
        self.assertEqual(({m for _, m, _, _ in wire.seen}, qty(b)), ({"GET"}, 49))

    def test_a_stop_that_is_too_small_or_being_cancelled_is_no_stop(self):
        for change in ({"qty": "48"}, {"status": "pending_cancel"}):
            r, b, _, clock = session(path=hold)
            r.run(max_minutes=20)
            for o in b._all():
                if o["type"] == "stop":
                    o.update(change)
            real = b.cancel

            def cancel(oid):
                o = b.order(oid)
                if o["status"] == "pending_cancel":
                    o["status"] = "new"
                real(oid)
            b.cancel = cancel
            c, cr, _ = beside(b, clock, alive=lambda: True)
            self.assertFalse(c.run(max_minutes=20))
            self.assertEqual((qty(b), why(cr)), (0, ["bare"]), change)

    def test_a_position_held_while_the_market_is_shut_is_a_red_job(self):
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        b.is_open = False
        clock.t = utc(17, 0)
        c, cr, wire = beside(b, clock)
        self.assertFalse(c.run())
        self.assertEqual({m for _, m, _, _ in wire.seen}, {"GET"})

    def test_it_sends_no_stop_while_it_waits_for_the_calendar(self):
        b, clock = killed_after_the_stop_was_cancelled()
        t = clock.now()
        c, cr, _ = beside(b, clock, plan=lambda i, m, p, at: (FAULTS["503"], "before") if p == "/v2/clock" and at < t + timedelta(minutes=2) else None)
        c.run(max_minutes=20)
        self.assertEqual((qty(b), calls(b, "stop")), (0, []))


class Races(unittest.TestCase):
    def test_the_runner_wakes_up_and_sends_the_same_exit(self):
        """Both reach for the exit at the same moment, whoever is first."""
        for first in ("runner", "closer"):
            b, clock = killed_after_the_stop_was_cancelled()
            r, _, w, _ = session(fake=b, clock=clock)
            c, cr, w2 = beside(b, clock)
            r.warm_up(clock.now())
            if first == "runner":
                b.before_market = lambda: r.flatten("strategy_exit")         # runs inside the closer's own request
                c.run(max_minutes=10)
            else:
                clock.sleep(60)
                b.before_market = lambda: c.r.flatten("closer_bare")
                r.flatten("strategy_exit")
            self.assertEqual((qty(b), len(calls(b, "exit"))), (0, 1), first)
            self.assertGreaterEqual(min(q for x in (w, w2) for _, q in x.signs), 0, first)

    def test_the_runner_puts_the_stop_back_while_the_closer_closes(self):
        b, clock = killed_after_the_stop_was_cancelled()
        r, *_ = session(fake=b, clock=clock)
        r.warm_up(clock.now())
        b.before_market = lambda: r.reconcile()
        c, cr, w = beside(b, clock)
        c.run(max_minutes=30)
        self.assertEqual((qty(b), ours_working(b)), (0, []), kinds(cr))
        self.assertGreaterEqual(min(q for _, q in w.signs), 0)

    def test_the_stop_fills_while_it_closes(self):
        for part in (0, 1, 20, 49):
            r, b, _, clock = session(path=hold)
            r.run(max_minutes=20)
            real, hit = b.cancel, []

            def cancel(oid):
                o = b.order(oid)
                if o["type"] == "stop" and o["status"] == "new" and not hit:
                    hit.append(oid)
                    if part:
                        b._fill(o, part, 100.2)
                real(oid)
            b.cancel = cancel
            c, cr, w = beside(b, clock)
            c.run(max_minutes=30)
            self.assertEqual((qty(b), sum(x[2] for x in calls(b, "exit"))), (0, 49 - part), part)
            self.assertGreaterEqual(min(q for _, q in w.signs), 0)


class OnlyOurs(unittest.TestCase):
    def test_others_shares_stay(self):
        b, clock = killed_after_the_stop_was_cancelled()
        b._add(dict(client_order_id="other-1", side="buy", type="market", qty="30", filled_qty="30", filled_avg_price="100", status="filled", filled_at=iso(clock.now()), updated_at=iso(clock.now())))
        clock.sleep(5)
        c, cr, _ = beside(b, clock)
        c.run(max_minutes=30)
        self.assertEqual((qty(b), calls(b, "exit")[0][2]), (30, 49))

    def test_a_position_of_somebody_else_is_never_touched(self):
        clock = Clock(utc(10, 0))
        b = FakeAlpaca(clock, tape(P.quiet), foreign_qty=25)
        c, cr, wire = beside(b, clock)
        self.assertTrue(c.run(max_minutes=400))
        self.assertEqual((qty(b), {m for _, m, _, _ in wire.seen}), (25, {"GET"}))

    def test_an_unexplained_position_is_refused_loudly(self):
        b, clock = killed_after_the_stop_was_cancelled()
        real = b.position
        b.position = lambda s: {**real(s), "qty": "20"}
        c, cr, wire = beside(b, clock)
        self.assertFalse(c.run(max_minutes=15))
        self.assertEqual(calls(b, "exit"), [])
        self.assertIn("flatten_refused", kinds(cr))


class Faults(unittest.TestCase):
    def test_every_request_of_the_closer_fails_once(self):
        b, clock = killed_after_the_stop_was_cancelled()
        c, _, wire = beside(b, clock)
        c.run(max_minutes=5)
        n = len(wire.seen)
        for i in range(1, n + 1):
            for name in ("timeout", "503", "empty"):
                for when in ("before", "after"):
                    b, clock = killed_after_the_stop_was_cancelled()
                    c, cr, w = beside(b, clock, plan=lambda k, *_: (FAULTS[name], when) if k == i else None)
                    c.run(max_minutes=10)
                    self.assertEqual((qty(b), len(calls(b, "exit")), ours_working(b)), (0, 1, []), (i, name, when, kinds(cr)))

    def test_ten_minutes_without_network(self):
        b, clock = killed_after_the_stop_was_cancelled()
        t = clock.now()
        c, cr, _ = beside(b, clock, plan=lambda i, m, p, at: (FAULTS["timeout"], "before") if t + timedelta(seconds=20) < at < t + timedelta(minutes=10) else None)
        self.assertFalse(c.run(max_minutes=60))
        self.assertEqual(qty(b), 0)
        self.assertLess(calls(b, "exit")[0][1], t + timedelta(minutes=12))

    def test_when_github_does_not_answer_it_does_not_guess(self):
        def broken():
            raise RuntimeError("GET runs -> 502")
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        c, cr, _ = beside(b, clock, alive=broken)
        self.assertTrue(c.run(max_minutes=60))
        self.assertEqual(qty(b), 49)

    def test_a_broker_that_stays_dead_is_a_red_job(self):
        clock = Clock(utc(9, 31))
        c, cr, _ = beside(FakeAlpaca(clock, tape(P.quiet)), clock, plan=lambda *a: (FAULTS["503"], "before"))
        self.assertFalse(c.run())
        self.assertEqual(kinds(cr)[-1], "closer_blind")

    def test_who_counts_as_a_runner(self):
        now = datetime.now(timezone.utc)
        stamp = lambda s: (now - timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731

        def ask(title="run", started=3000, beats=(), sure=False, answer=None):
            runs = {"workflow_runs": [{"display_title": title, "id": 7, "head_sha": "c", "run_started_at": stamp(started)}] if title else []}

            def http(method, url, headers, body=None):
                return answer or (200, [{"context": f"pulse/paper-trading/{i}", "description": f"{w} {stamp(s)}"} for i, w, s in beats] if "/statuses" in url else runs)
            return paper.at_work("o/r", "t", "paper-trading.yml", sure, http)
        for title, want in (("run", True), ("scheduled", True), ("flatten", False), ("resume", False), ("broker-check", False), (None, False)):
            self.assertEqual(ask(title), want)
        # GitHub says "in progress" in every line below: the heartbeat decides
        self.assertEqual(ask(beats=[(7, "alive", 60)], sure=True), datetime.fromisoformat(stamp(60).replace("Z", "+00:00")))      # its own time, not ours
        self.assertTrue(ask(beats=[(7, "stuck", 500), (7, "alive", 60)], sure=True))
        self.assertFalse(ask(beats=[(7, "alive", 100)], sure=True))   # two are missing
        self.assertTrue(ask(beats=[(7, "alive", 900)]))               # GitHub may have refused the heartbeat; the stop still works
        self.assertFalse(ask(beats=[(7, "alive", 1500)]))             # hung, or its machine is gone
        self.assertFalse(ask(beats=[(7, "alive", 400), (7, "stuck", 100)]))
        self.assertFalse(ask(beats=[(8, "alive", 10)], sure=True))   # another run's
        self.assertFalse(ask(started=10, sure=True))                 # it has only just begun: it may still be installing, or never look at all
        self.assertTrue(ask(started=100))                             # which proves no absence
        self.assertFalse(ask(beats=[(7, "alive", 160)], sure=True))
        ahead = [{"context": "pulse/paper-trading/7", "description": f"alive {stamp(-600)}", "created_at": stamp(700)}]
        run = {"workflow_runs": [{"display_title": "run", "id": 7, "head_sha": "c", "run_started_at": stamp(3000)}]}
        for age, want in ((700, False), (30, True)):                  # its clock is ten minutes ahead: GitHub's own time counts
            ahead[0]["created_at"] = stamp(age)
            self.assertEqual(bool(paper.at_work("o/r", "t", "paper-trading.yml", True, lambda m, u, h, b=None: (200, ahead if "/statuses" in u else run))), want)
        self.assertTrue(ask())                                        # no heartbeat at all proves no absence
        self.assertFalse(ask(sure=True))                              # but nobody may rely on it either
        for bad in ((500, None), (200, None), (200, {}), (404, {"message": "x"})):
            with self.assertRaises(RuntimeError):
                ask(answer=bad)
        self.assertTrue(runner_at_work("o/r", "t", lambda m, u, h, b=None: (200, [] if "/statuses" in u else {"workflow_runs": [{"display_title": "run", "id": 1, "head_sha": "c", "run_started_at": stamp(9)}]})))

    def test_its_heartbeat_promises_nothing_before_the_first_look(self):
        clock = Clock(utc(10, 0))
        b, said = FakeAlpaca(clock, tape(P.quiet)), []
        c, cr, wire = beside(b, clock, plan=lambda i, m, p, at: (FAULTS["timeout"], "before") if at < utc(10, 0, 20) and "clock" not in p else None)
        c.fit_fn = lambda fit: said.append((clock.now(), fit))
        c.run(max_minutes=2)
        self.assertEqual((said[0][1], said[-1][1]), (False, True))
        self.assertFalse(any(fit for at, fit in said if at < utc(10, 0, 20)))
        self.assertEqual(pulse.Pulse("paper-closer", sees=False).status()["description"].split()[0], "blind")

    def test_github_is_not_asked_at_every_look_not_even_after_an_error(self):
        t, n = [0.0], []

        def fn():
            n.append(t[0])
            if len(n) == 2:
                raise RuntimeError("no answer")
            return True
        ask = every(30, fn, clock=lambda: t[0])
        self.assertTrue(ask() and ask())
        t[0] = 31
        with self.assertRaises(RuntimeError):
            ask()
        with self.assertRaises(RuntimeError):
            ask()                                              # still the same answer, without a request
        t[0] = 61
        self.assertTrue(ask())
        self.assertEqual(n, [0.0, 31, 61])


class Coverage(unittest.TestCase):
    """What the logs of a day prove."""
    e = staticmethod(lambda kind, h, m, s=0, **kw: {"t": iso(utc(h, m, s)), "kind": kind, **kw})

    def of(self, *logs):
        got = closer.coverage([self.marked(x) for x in logs], utc(9, 30), utc(16, 0))
        return got["eligible"], [g["seconds"] for g in got["gaps"]]

    def marked(self, log):
        """The day's log with the marks a living closer writes between the events named by the test."""
        at, out = lambda x: datetime.fromisoformat(x.replace("Z", "+00:00")), []  # noqa: E731
        for a, b in zip(log, [*log[1:], None]):
            out.append(a)
            if b and a["kind"] in ("closer_watching", "closer_sees", "closer_seen") and not (b["kind"] == "closer_handoff" and b.get("blind")):
                t, end = at(a["t"]) + timedelta(seconds=20), at(b.get("since") or b["t"])
                while t < end:
                    out.append({"t": iso(t), "kind": "closer_seen"})
                    t += timedelta(seconds=20)
        return out

    def test_two_marks_prove_nothing_about_the_time_between_them(self):
        """E4-REV-02: the process froze and came back; it never knew."""
        e = self.e
        for s, ok in ((60, True), (61, False), (600, False)):
            log = self.marked([e("closer_watching", 9, 30), e("closer_done", 16, 0)])
            t0 = utc(12, 0)
            log = [x for x in log if not t0 < datetime.fromisoformat(x["t"].replace("Z", "+00:00")) < t0 + timedelta(seconds=s)]
            log.insert(next(i for i, x in enumerate(log) if x["t"] == iso(t0)) + 1, {"t": iso(t0 + timedelta(seconds=s)), "kind": "closer_seen"})
            got = closer.coverage([log], utc(9, 30), utc(16, 0))
            self.assertEqual((got["eligible"], [g["seconds"] for g in got["gaps"]]), (ok, [] if ok else [s]))

    def test_a_healthy_closer_leaves_no_gap_in_its_own_log(self):
        clock = Clock(utc(9, 30))
        c, cr, _ = beside(FakeAlpaca(clock, tape(P.quiet)), clock, plan=lambda i, m, p, at: (FAULTS["503"], "before") if 40 < i < 44 else None)
        self.assertTrue(c.run(max_minutes=400))
        self.assertTrue(closer.coverage([cr.events], utc(9, 30), utc(16, 0))["eligible"])

    def test_logs(self):
        e = self.e
        whole = [e("closer_watching", 9, 30, 5), e("closer_seen", 12, 0), e("closer_done", 15, 59, 50)]
        self.assertEqual(self.of(whole), (True, [5, 10]))
        self.assertEqual(self.of(whole[:2]), (False, [5, 4 * 3600]))                            # killed after noon: no word, no proof
        first, second = [e("closer_watching", 9, 30, 5), e("closer_handoff", 13, 0, qty=0)], [e("closer_watching", 13, 0, 59), e("closer_done", 15, 59, 50)]
        self.assertEqual(self.of(second, first), (True, [5, 59, 10]))                           # in any order
        second[0] = e("closer_watching", 13, 1, 1)
        self.assertFalse(self.of(first, second)[0])
        blind = [e("closer_watching", 9, 30), e("closer_blind", 11, 1, since=iso(utc(11, 0))), e("closer_sees", 11, 30), e("closer_done", 16, 0)]
        self.assertEqual(self.of(blind), (False, [1800]))
        self.assertEqual(self.of(blind, [e("closer_watching", 10, 50), e("closer_handoff", 11, 40, qty=0)]), (True, []))      # another one saw it
        ends_blind = [e("closer_watching", 9, 30), e("closer_blind", 11, 1, since=iso(utc(11, 0))), e("closer_handoff", 16, 0, qty=None, blind=True)]
        self.assertEqual(self.of(ends_blind), (False, [5 * 3600]))
        self.assertEqual(self.of([e("closer_blind", 9, 40, note="calendar")]), (False, [6.5 * 3600]))
        self.assertEqual(self.of([e("closer_shut", 9, 0)]), (False, [6.5 * 3600]))

    def test_blind_and_back_is_a_red_job_that_says_when(self):
        clock = Clock(utc(9, 30))
        c, cr, _ = beside(FakeAlpaca(clock, tape(P.quiet)), clock, plan=lambda i, m, p, at: (FAULTS["503"], "before") if utc(11, 0) < at < utc(11, 20) else None)
        self.assertFalse(c.run(max_minutes=400))
        got = closer.coverage([cr.events], utc(9, 30), utc(16, 0))
        ok, gaps = got["eligible"], [g["seconds"] for g in got["gaps"]]
        self.assertEqual((ok, len([g for g in gaps if g > 60])), (False, 1))
        self.assertTrue(1150 < max(gaps) < 1300, gaps)

    def test_overlaps_and_a_blind_last_look(self):
        e = self.e
        long, inside = [e("closer_watching", 9, 30), e("closer_done", 16, 0)], [e("closer_watching", 10, 0), e("closer_handoff", 11, 0, qty=0)]
        self.assertEqual(self.of(long, inside), (True, []))
        last = [e("closer_watching", 9, 30), e("closer_seen", 15, 55), e("closer_handoff", 16, 0, qty=None, blind=True)]
        self.assertEqual(self.of(last), (False, [300]))                      # the last proof is five minutes old

    def test_a_watch_that_ends_on_an_unreadable_look_is_red(self):
        clock = Clock(utc(9, 30))
        c, cr, _ = beside(FakeAlpaca(clock, tape(P.quiet)), clock, plan=lambda i, m, p, at: (FAULTS["503"], "before") if at > utc(9, 49, 20) else None)
        self.assertFalse(c.run(max_minutes=20))
        self.assertNotIn("closer_blind", kinds(cr))                          # shorter than a minute, but it is how it ended
        self.assertTrue(cr.events[-1]["blind"])

    def test_one_lost_answer_is_not_blindness(self):
        clock = Clock(utc(9, 30))
        c, cr, _ = beside(FakeAlpaca(clock, tape(P.quiet)), clock, plan=lambda i, m, p, at: (FAULTS["503"], "before") if 40 < i < 44 else None)
        self.assertTrue(c.run(max_minutes=400))
        self.assertNotIn("closer_blind", kinds(cr))

    def test_an_absence_is_only_acted_on_when_it_is_seen(self):
        """Absent once, then only errors: the runner may be back. No sale on a guess."""
        r, b, _, clock = session(path=hold)
        r.run(max_minutes=20)
        n = []

        def alive():
            n.append(1)
            if len(n) == 1:
                return False
            raise RuntimeError("502")
        c, cr, _ = beside(b, clock, alive=alive)
        self.assertTrue(c.run(max_minutes=60))
        self.assertEqual(qty(b), 49)


class SetUp(unittest.TestCase):
    def test_its_own_group_and_no_write_permission(self):
        with open(os.path.join(ROOT, ".github", "workflows", "paper-closer.yml"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("group: paper-closer\n", text)
        may = [x.split("#")[0].strip() for x in text.splitlines() if "write" in x and not x.strip().startswith("#")]
        self.assertEqual(may, ["statuses: write"])               # its heartbeat; no code, no run of a workflow
        self.assertNotIn("inputs", text)

    def test_it_refuses_replace_and_a_missing_view_of_the_runner(self):
        env = {"ALPACA_PAPER_KEY_ID": "PK-t", "ALPACA_PAPER_SECRET": "s", "MYAI_LOG_KEY": "a-key-for-tests-only-0123456789abcdef"}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("GITHUB_TOKEN", None)
            with self.assertRaises(SystemExit):
                closer.main(["--log", os.devnull])
            with mock.patch("trading.closer.json.load", lambda f: {**CFG, "exit_mode": "replace"}), self.assertRaises(SystemExit):
                closer.main(["--log", os.devnull])


class EarlierProcess(unittest.TestCase):
    """The limit left open by REV-02: orders confirmed to an earlier process of the same day."""
    day = date(2026, 1, 20)

    def test_the_log_names_every_confirmed_order(self):
        r, b, _, _ = session(path=breakout)
        r.run(max_minutes=80)
        ours = {o["client_order_id"] for o in b.orders_ if o["client_order_id"].startswith("t-")}
        self.assertEqual(run_journal.confirmed_ids(r.events, self.day), ours)
        self.assertEqual(run_journal.confirmed_ids(r.events, self.day + timedelta(days=1)), set())

    def second(self, b, clock, first):
        r, *_ = session(fake=b, clock=clock, data=b.bars)

        def earlier(day):
            got = run_journal.Unknown()
            got.confirmed = frozenset(run_journal.confirmed_ids(first.events, day))
            return got
        r.earlier_fn, r.earlier_read = earlier, False
        return r

    def test_the_next_process_misses_them_in_an_empty_history(self):
        for empty in (True, False):
            r, b, _, clock = session(path=breakout)
            r.run(max_minutes=80)
            self.assertEqual(qty(b), 0)
            if empty:
                b.orders, b.executions = (lambda *a: []), (lambda *a: {})
            r2 = self.second(b, clock, r)
            r2.run(max_minutes=10)
            self.assertEqual((r2.failed, "protection_unknown" in r2.blocks), (empty, empty))
            self.assertEqual(run_journal.confirmed_ids(r2.events, self.day), run_journal.confirmed_ids(r.events, self.day))      # and passes them on

    def test_from_the_archive(self):
        sure = {"kind": "order_confirmed", "order": "t-e-202601200959L"}
        old = {"kind": "order_confirmed", "order": "t-e-202601191000L"}
        from tests.trading.test_reviewer import Recovery
        lines = "".join(json.dumps(x) + "\n" for x in (sure, old))
        read = json.dumps({"kind": "journal_read"}) + "\n"
        a = Recovery()
        got = a.archive({1: {"paper-log.jsonl": lines}, 2: {"paper-log.jsonl": '{"kind": "account"}\n'}})()
        self.assertEqual((got, got.confirmed), (set(), {sure["order"]}))
        got = a.archive({1: {"paper-log.jsonl": lines}, 2: {"paper-log.jsonl": json.dumps(sure) + "\n" + read}})()
        self.assertEqual(got.confirmed, {sure["order"]})


if __name__ == "__main__":
    unittest.main()
