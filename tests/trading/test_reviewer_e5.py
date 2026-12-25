"""The reviewer's closing batch for E5 (PR #133): E5-REV-01 to E5-REV-06 (ChatGPT, 2026-12-24).
Scenarios and expected results are the reviewer's, the code is Claude's transcription."""
import unittest
from datetime import timedelta

from tests.trading import test_paper as P
from tests.trading.test_closer import beside, killed_after_the_stop_was_cancelled, ours_working, qty, why
from tests.trading.test_network_faults import FAULTS, session, tape
from tests.trading.test_paper import Clock, FakeAlpaca, calls, hold, iso, kinds, utc
from trading import closer, run_journal


def short(m):
    return 100.0 if m < 29 else 99.3


def held(path=hold):
    r, b, _, clock = session(path=path)
    r.run(max_minutes=20)
    assert abs(qty(b)) in (49, 50), qty(b)
    return r, b, clock


def coverage(*logs):
    """Was the independent closer really watching from the open to the close?"""
    f = getattr(closer, "coverage", None)
    if f is None:
        raise AssertionError("nothing records when nobody watched")
    return f([c.r.events if hasattr(c, "r") else c for c in logs], utc(9, 30), utc(16, 0))


class Blind(unittest.TestCase):
    def test_e5_rev_01_the_broker_cannot_be_read_until_the_time_is_up(self):
        for after in (0, 5):
            with self.subTest(minutes_seen=after):
                _, b, clock = held()
                t = clock.now()
                c, cr, _ = beside(b, clock, alive=lambda: True, plan=lambda i, m, p, at: (FAULTS["503"], "before") if p != "/v2/clock" and at > t + timedelta(minutes=after) else None)
                self.assertFalse(c.run(max_minutes=30))
                self.assertNotIn("closer_done", kinds(cr))
                self.assertIn("closer_blind", kinds(cr))
                self.assertFalse(coverage(c)["eligible"])


class HandOver(unittest.TestCase):
    def watch(self, clock, b, minutes):
        c, *_ = beside(b, clock, alive=lambda: True)
        c.run(max_minutes=minutes)
        return c

    def test_e5_rev_02_the_replacement_is_late_or_never_comes(self):
        for pause, eligible in ((0, True), (20 * 60, False), (None, False)):
            with self.subTest(pause=pause):
                clock = Clock(utc(9, 30))
                b = FakeAlpaca(clock, tape(P.quiet))
                logs = [self.watch(clock, b, 200)]
                if pause is not None:
                    clock.sleep(pause)
                    logs.append(self.watch(clock, b, 340))
                got = coverage(*logs)
                self.assertEqual(got["eligible"], eligible, got)
                if not eligible:
                    self.assertGreaterEqual(max(g["seconds"] for g in got["gaps"]), 1199)


class Absent(unittest.TestCase):
    def test_e5_rev_03_no_runner_and_github_answers_only_now_and_then(self):
        for pattern in ((True, False), (True, False, False), (False, True)):          # True: "no runner", False: an HTTP error
            with self.subTest(pattern):
                _, b, clock = held()
                t, n = clock.now(), []

                def alive():
                    n.append(1)
                    if pattern[(len(n) - 1) % len(pattern)]:
                        return False
                    raise RuntimeError("GET runs -> 502")
                c, cr, _ = beside(b, clock, alive=alive)
                self.assertFalse(c.run(max_minutes=30))
                self.assertEqual((qty(b), why(cr)), (0, ["alone"]))
                took = calls(b, "exit")[0][1] - t
                self.assertTrue(closer.ALONE <= took < closer.ALONE + timedelta(minutes=1), took)


class Across(unittest.TestCase):
    def test_e5_rev_04_the_round_trip_of_an_earlier_process_vanishes(self):
        day = utc(9, 30).date()
        r, b, _, clock = session(path=P.breakout)
        r.run(max_minutes=80)
        self.assertEqual((qty(b), len(calls(b, "entry")), len(calls(b, "exit"))), (0, 1, 1))
        for executions_too in (True, False):
            with self.subTest(executions_too=executions_too):
                r2, *_ = session(fake=b, clock=clock, data=b.bars)
                got = run_journal.Unknown()
                got.confirmed = frozenset(run_journal.confirmed_ids(r.events, day))
                r2.earlier_fn, r2.earlier_read = (lambda d: got), False
                orders, executions = b.orders, b.executions
                b.orders = lambda *a: [o for o in orders(*a) if not o["client_order_id"].startswith("t-")]
                if executions_too:
                    b.executions = lambda *a: {}
                r2.run(max_minutes=10)
                b.orders, b.executions = orders, executions
                self.assertTrue(r2.failed)
                self.assertTrue({"protection_unknown", "unprotected_time"} & set(r2.blocks), r2.blocks)


class CloseOnly(unittest.TestCase):
    def account(self, path, shared):
        r, b, clock = held(path)
        if shared:                                                          # somebody else holds 30 on the same side
            side = "buy" if qty(b) > 0 else "sell"
            b._add(dict(client_order_id="other-1", side=side, type="market", qty="30", filled_qty="30", filled_avg_price="100", status="filled",
                        filled_at=iso(clock.now()), updated_at=iso(clock.now())))
        for o in b._all():
            if o["type"] == "stop" and o["status"] == "new":
                o.update(status="canceled", canceled_at=iso(clock.now()), updated_at=iso(clock.now()))
        clock.sleep(5)
        return r, b, clock

    """Every single request of a watch of five minutes fails, in four ways, and the closer goes on for twenty: some 6500
    sessions. Eight tests, so that CI can run them beside each other (parts.py)."""

    def every_request(self, path, shared, part=0, of=1):
        _, b, clock = self.account(path, shared)
        c, _, w = beside(b, clock)
        c.run(max_minutes=5)
        requests = [n for n, m, p, _ in w.seen]
        self.assertGreater(len(requests), 200)
        plans = [None] + [lambda i, m, p, at, k=k, f=f, when=when: (FAULTS[f], when) if i == k else None
                          for k in requests for f in ("timeout", "503") for when in ("before", "after")]
        for i, plan in list(enumerate(plans))[part::of]:
            for together in ((False, True) if i % 7 == 0 else (False,)):
                r, b, clock = self.account(path, shared)
                start, theirs, entries = qty(b), (30 if shared else 0) * (1 if path is hold else -1), len(calls(b, "entry"))
                if together:
                    b.before_market = lambda: r.flatten("strategy_exit")
                c, cr, w = beside(b, clock, plan=plan)
                c.run(max_minutes=20)
                label = (path.__name__, shared, i, together, kinds(cr)[-4:])
                self.assertEqual(len(calls(b, "entry")), entries, label)
                self.assertEqual(qty(b), theirs, label)
                sign = 1 if start > 0 else -1
                seen = [q * sign for _, q in w.signs]
                self.assertLessEqual(max(seen), abs(start), label)
                self.assertGreaterEqual(min(seen), abs(theirs), label)
                self.assertEqual(ours_working(b), [], label)

    def test_e5_rev_05_it_never_enters_never_adds_and_never_sells_what_is_not_ours_long(self):
        self.every_request(hold, False)

    def test_e5_rev_05_long_beside_somebody_else_1(self):
        self.every_request(hold, True, 0, 3)

    def test_e5_rev_05_long_beside_somebody_else_2(self):
        self.every_request(hold, True, 1, 3)

    def test_e5_rev_05_long_beside_somebody_else_3(self):
        self.every_request(hold, True, 2, 3)

    def test_e5_rev_05_short(self):
        self.every_request(short, False)

    def test_e5_rev_05_short_beside_somebody_else_1(self):
        self.every_request(short, True, 0, 3)

    def test_e5_rev_05_short_beside_somebody_else_2(self):
        self.every_request(short, True, 1, 3)

    def test_e5_rev_05_short_beside_somebody_else_3(self):
        self.every_request(short, True, 2, 3)


class NotStarted(unittest.TestCase):
    def test_e5_rev_06_the_closer_was_never_started_or_only_hours_later(self):
        self.assertFalse(coverage()["eligible"])
        clock = Clock(utc(13, 0))
        b = FakeAlpaca(clock, tape(P.quiet))
        c, *_ = beside(b, clock)
        c.run(max_minutes=340)
        got = coverage(c)
        self.assertFalse(got["eligible"])
        self.assertAlmostEqual(got["gaps"][0]["seconds"], 3.5 * 3600, delta=60)


if __name__ == "__main__":
    unittest.main()
