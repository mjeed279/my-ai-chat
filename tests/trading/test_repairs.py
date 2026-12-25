"""The repairs of 2026-12-24 (audit of 280 notes): each test fails on the version before it. The number is the note's."""
import contextlib
import hashlib
import io
import hmac
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from tests.trading.test_network_faults import session
from tests.trading.test_paper import TODAY, FakeAlpaca, calls, first, history, hold, kinds, make, utc
from trading import exposure, paper, public, sealed
from trading.live_guard import BarFilter
from trading.models import Bar, Position, Signal
from trading.risk import RiskLimits, RiskManager
from trading.strategies.noise import NoiseBoundaryMomentum

NOW = datetime(2026, 12, 23, 16, tzinfo=timezone.utc)


def at(s):
    return (NOW + timedelta(seconds=s)).isoformat()


def order(i, cid, side, qty, filled, kind, start, end=None, **k):
    done = filled == qty
    return {"id": i, "client_order_id": cid, "symbol": "QQQ", "side": side, "qty": str(qty), "filled_qty": str(filled), "filled_avg_price": "100" if filled else None, "type": kind,
            "status": "filled" if done else "canceled", "submitted_at": at(start), "filled_at": at(end if end is not None else start) if done else None, "canceled_at": None if done else at(end), "legs": None, **k}


class Answers(unittest.TestCase):
    """What the broker did not say is not guessed."""

    def broker(self, answer):
        return paper.AlpacaPaper("PK-test", "s", http=lambda *a: (200, answer), sleep=lambda s: None)

    def test_9_the_text_false_is_not_a_yes_and_not_a_no(self):
        clock = {"is_open": True, "next_open": "x", "next_close": "y"}
        self.assertTrue(self.broker(clock).clock()["is_open"])
        for bad in ("false", "true", 1, 0):
            with self.assertRaises(paper.BrokerError):
                self.broker({**clock, "is_open": bad}).clock()
        ok = {"status": "ACTIVE", "trading_blocked": False, "account_blocked": False}
        self.assertEqual(self.broker(ok).account(), ok)
        for bad in ({**ok, "trading_blocked": "false"}, {**ok, "account_blocked": None}, {"status": "ACTIVE"}):
            with self.assertRaises(paper.BrokerError):
                self.broker(bad).account()
        runs = (200, {"workflow_runs": [{"run_number": 1, "display_title": "run"}]})
        for word, allowed in ((True, True), ("false", False), ("true", False), (1, False), (None, False)):
            self.assertEqual(paper.github_control("o/r", "t", lambda m, u, h, b: (200, {"enabled": word}) if "contents" in u else runs)[0], allowed, word)

    def test_10_an_empty_quantity_is_not_flat(self):
        r, _, _, _ = session()
        for bad in ("", "x", "nan"):
            r.broker.position = lambda s, bad=bad: {"qty": bad}
            with self.assertRaises(paper.BrokerError):
                r.broker_qty()

    def test_11_an_unknown_side_is_not_a_sale(self):
        self.assertEqual([paper.way(x) for x in ("buy", "sell", "sell_short")], [1, -1, -1])
        for bad in ("", None, "BUY", "hold"):
            with self.assertRaises(paper.BrokerError):
                paper.way(bad)

    def test_12_13_executions_listed_twice_and_a_fill_without_a_price(self):
        x = {"id": "a", "order_id": "o", "symbol": "QQQ", "side": "buy", "qty": "7", "price": "100", "transaction_time": at(0)}
        self.assertEqual(len(self.broker([x, dict(x)]).executions("QQQ", "")["o"]), 1)
        with self.assertRaises(paper.BrokerError):
            self.broker([x, {**x, "qty": "3"}]).executions("QQQ", "")
        with self.assertRaises(paper.BrokerError):
            paper.build_book([order("1", "t-e-202612231000L", "buy", 10, 10, "market", 0, filled_avg_price=None)], "t", date(2026, 12, 23))

    def test_53_at_one_instant_what_opens_comes_first(self):
        rows = [order("2", "t-x-202612231100L-0", "sell", 10, 10, "market", 5), order("1", "t-e-202612231100L", "buy", 10, 10, "market", 5)]
        b = paper.build_book(rows, "t", date(2026, 12, 23))
        self.assertEqual([q for _, q, _ in b.fills], [10, -10])
        x = exposure.report(rows, "t", NOW + timedelta(seconds=9), (), {"1": [(NOW + timedelta(seconds=5), 10)], "2": [(NOW + timedelta(seconds=5), -10)]})["positions"][0]
        self.assertFalse(x["flipped"])


class Protection(unittest.TestCase):
    def test_1_a_hung_connection_and_its_repetition_fit_into_five_seconds(self):
        t = [0.0]

        def http(*a):
            t[0] += paper.CALL_S
            raise TimeoutError("timed out")
        b = paper.AlpacaPaper("PK-test", "s", http=http, sleep=lambda s: t.__setitem__(0, t[0] + s))
        b.mono = lambda: t[0]
        with self.assertRaises(paper.BrokerError):
            b.position("QQQ")
        self.assertLess(t[0], 5.0)
        self.assertEqual(len(b.took), 2)                       # repeated once, not twice
        with mock.patch.object(paper, "_http") as h:
            paper._order_http("GET", "u", {})
            self.assertEqual(h.call_args.kwargs["timeout"], paper.CALL_S)
            paper._order_http("DELETE", "u", {})
            self.assertEqual(h.call_args.kwargs["timeout"], paper.CANCEL_S)

    def test_1_an_answer_that_drips_ends_too(self):
        t = [0.0]

        class Drip:
            status = 200
            __enter__ = lambda s: s
            __exit__ = lambda s, *a: None

            def read1(self, n):
                t[0] += 1.0
                return b" "
        with mock.patch.object(paper.urllib.request, "urlopen", return_value=Drip()), mock.patch.object(paper._time, "monotonic", lambda: t[0]):
            with self.assertRaises(TimeoutError):
                paper._order_http("GET", "https://paper-api.alpaca.markets/v2/clock", {})
        self.assertLess(t[0], 5)

    def held(self):
        r, b, clock, data = make(utc(9, 55), today_path=hold)
        r.run(max_minutes=10)
        return r, b, clock, data

    def expire(self, b, clock):
        for o in b._all():
            if o["type"] == "stop":
                o.update(status="expired", expired_at=clock.now().strftime("%Y-%m-%dT%H:%M:%SZ"))

    def owner_sells(self, b, clock, qty):
        b._add(dict(client_order_id="owner-1", side="sell", type="market", qty=str(qty), filled_qty=str(qty), filled_avg_price="100.7",
                    status="filled", filled_at=clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")))

    def test_the_owner_sells_as_our_cancel_frees_the_shares(self):
        r, b, clock, _ = self.held()
        real = b.cancel

        def cancel(oid):
            real(oid)
            if not any(o["client_order_id"] == "owner-1" for o in b._all()):
                self.owner_sells(b, clock, 49)
        b.cancel = cancel
        r.flatten("signal_exit")
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(calls(b, "exit"), [])                  # nothing was sold a second time, not even to be bought back
        self.assertNotIn("position_flipped", [e["kind"] for e in r.events])

    def test_a_position_that_lags_or_cannot_be_read_does_not_hold_back_the_exit(self):
        for how in ("lag", "503"):
            with self.subTest(how):
                r, b, clock, _ = self.held()
                real, pos, stale = b.cancel, b.position, []

                def cancel(oid, b=b, stale=stale, real=real, pos=pos):
                    stale.append(pos("QQQ"))
                    leg = next(o for o in b._all() if o["id"] == oid)
                    leg.update(filled_qty="20", filled_avg_price="100.2", filled_at=clock.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
                    real(oid)

                def position(s, stale=stale, how=how, pos=pos):
                    if not stale or calls(b, "exit"):
                        return pos(s)
                    if how == "503":
                        raise paper.BrokerError("positions -> 503")
                    return stale[0]

                def market(*a, b=b, pos=pos, send=b.submit_market):
                    b.position = pos                            # the broker knows its own position
                    return send(*a)
                b.cancel, b.position, b.submit_market = cancel, position, market
                t0 = clock.t
                r.flatten("signal_exit")
                self.assertEqual([c[2] for c in calls(b, "exit")], [29])
                self.assertIsNone(pos("QQQ"))
                self.assertLess((calls(b, "exit")[0][1] - t0).total_seconds(), 3)

    def test_a_disabled_run_does_not_leave_before_it_knows(self):
        _, b, clock, data = self.held()
        self.expire(b, clock)
        clock.sleep(180)
        r = make(None, data=data, broker=b)[0]
        r.cfg = {**r.cfg, "enabled": False}
        b.executions = lambda *a: {}
        r.run()
        self.assertIsNone(b.position("QQQ"))

    def test_a_stop_that_ended_a_moment_ago_is_replaced_though_the_last_look_is_a_minute_old(self):
        r, b, clock, _ = self.held()
        clock.sleep(50)
        self.expire(b, clock)
        clock.sleep(3)
        r.guarded(r.minute)
        self.assertEqual((float(b.position("QQQ")["qty"]), len(calls(b, "stop")), calls(b, "exit")), (49, 1, []))

    def test_the_owner_sells_a_few_and_the_rest_keeps_its_stop(self):
        r, b, clock, _ = self.held()
        self.owner_sells(b, clock, 5)
        clock.sleep(50)
        r.guarded(r.minute)
        self.assertEqual((float(b.position("QQQ")["qty"]), [o["qty"] for o in b._all() if o["type"] == "stop" and o["status"] == "new"], calls(b, "exit")), (44, ["44"], []))

    def test_a_doubt_about_the_price_ends_with_the_position(self):
        for kind in ("price_doubt", "stale_mark"):
            with self.subTest(kind):
                r, b, clock, _ = self.held()
                real = b.position
                if kind == "price_doubt":
                    b.position = lambda s: (lambda p: p and {**p, "current_price": "110"})(real(s))
                else:
                    clock.sleep(300)
                r.guarded(r.minute)
                b.position = real
                self.assertIn(kind, r.blocks)
                r.flatten("signal_exit")
                r.guarded(r.minute)
                self.assertNotIn(kind, r.blocks)

    def test_unknown_for_how_long_it_has_been_bare_is_no_yes(self):
        """After a restart, with the executions unreadable: no stop beside a closer that may be selling."""
        for how in ("503", "incomplete"):
            with self.subTest(how):
                _, b, clock, data = self.held()
                self.expire(b, clock)
                clock.sleep(180)
                r = make(None, data=data, broker=b)[0]

                def bad(*a, how=how):
                    if how == "503":
                        raise paper.BrokerError("activities -> 503")
                    return {}
                b.executions = bad
                r.guarded(r.reconcile)
                self.assertEqual((calls(b, "stop"), calls(b, "exit"), r.exposed), ([], [], True))
                clock.sleep(5)
                r.guarded(r.reconcile)
                self.assertEqual((calls(b, "stop"), b.position("QQQ")), ([], None))

    def test_on_a_holiday_a_bare_position_gets_its_stop_at_once(self):
        _, b, clock, data = self.held()
        self.expire(b, clock)
        b.is_open = False
        clock.t = utc(12, 37) + timedelta(days=1)
        r = make(None, data=data, broker=b)[0]
        r.guarded(r.reconcile)
        self.assertEqual((len(calls(b, "stop")), calls(b, "exit")), (1, []))

    def test_a_heartbeat_that_could_not_be_written_is_no_proof_of_absence(self):
        now = NOW
        def http(m, u, h, b=None):
            at_ = lambda m_: (now - timedelta(minutes=m_)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return 200, [{"context": "pulse/paper-trading/1", "description": f"alive {at_(age)}"}] if "/statuses" in u else {"workflow_runs": [{"display_title": "run", "id": 1, "head_sha": "c", "run_started_at": at_(99)}]}
        for age, entry, closer in ((1, True, True), (1.2, True, True), (1.3, False, True), (10, False, True), (30, False, False)):     # the closer's comes every 30 s
            self.assertEqual([bool(paper.at_work("o/r", "t", "paper-trading.yml", sure, http, now)) for sure in (True, False)], [entry, closer])

    def test_28_a_broker_that_loses_answers_gets_no_entry(self):
        b = paper.AlpacaPaper("PK-test", "s", http=lambda *a: (200, []), sleep=lambda s: None)
        for _ in range(20):
            b._once("GET", "/x")
        self.assertIsNone(b.slow())
        b.http = lambda *a: (503, None)
        b._once("GET", "/x")
        self.assertIsNone(b.slow())                             # one lost answer is no pattern
        b._once("GET", "/x")
        self.assertIn("without an answer", b.slow())
        b.http = lambda *a: (200, [])
        for _ in range(20):
            b._once("GET", "/x")
        self.assertIsNone(b.slow())                             # and it is forgotten when the broker answers again

    def test_7_a_stop_with_the_right_size_and_a_wrong_price_is_replaced(self):
        for wrong in (90.0, 100.25, 170.0):
            with self.subTest(wrong):
                r, b, clock, _ = make(utc(9, 55), today_path=hold)
                real = b.submit_entry
                b.submit_entry = lambda s, q, side, stop, cid, *a: real(s, q, side, wrong, cid)
                r.run(max_minutes=15)
                self.assertIn("stop_price_wrong", kinds(r))
                self.assertTrue(r.failed)
                live = [o for o in b._all() if o["type"] == "stop" and o["status"] == "new"]
                self.assertEqual([(o["stop_price"], int(o["qty"])) for o in live], [("100.20", 49)] if b.position("QQQ") else [])

    def test_7_after_a_restart_a_stop_far_from_the_entry_is_not_trusted(self):
        r, b, clock, data = make(utc(9, 55), today_path=hold)
        r.run(max_minutes=10)
        for o in b._all():
            if o["type"] == "stop":
                o["stop_price"] = "50.00"
        r2, _, _, _ = make(None, data=data, broker=b)
        r2.run(max_minutes=5)
        self.assertIn("stop_price_wrong", kinds(r2))
        self.assertNotIn("50.00", [o["stop_price"] for o in b._all() if o["type"] == "stop" and o["status"] == "new"])

    def test_6_a_fill_that_risks_more_than_was_allowed_is_closed(self):
        r, b, _, _ = make(utc(9, 55), today_path=hold, fill_gap=0.02)          # filled 2 % worse than the close it was sized for
        r.run(max_minutes=20)
        e = first(r, "risk_after_fill")
        self.assertGreater(e["risk"], e["allowed"])
        self.assertIsNone(b.position("QQQ"))

    def test_8_a_price_of_the_broker_that_no_fresh_bar_confirms(self):
        r, b, clock, _ = make(utc(9, 55), today_path=hold)
        r.run(max_minutes=10)
        for long, px, want in (("49", 150.0, None), ("49", 60.0, 60.0), ("-49", 60.0, None), ("-49", 150.0, 150.0)):
            got = r.mark({"qty": long, "current_price": str(px)})
            self.assertEqual(got, want or r.hist[-1].close)                    # of the two, the worse for us
            self.assertIn("price_doubt", r.blocks)
        self.assertEqual(r.mark({"qty": "49", "current_price": str(r.hist[-1].close)}), r.hist[-1].close)
        self.assertNotIn("price_doubt", r.blocks)
        clock.sleep(600)
        r.mark({"qty": "49", "current_price": "100.7"})
        self.assertIn("stale_mark", r.blocks)

    def test_15_no_attempt_begins_after_the_time_is_up(self):
        r, b, clock, _ = make(utc(9, 55), today_path=hold)
        r.run(max_minutes=10)
        self.assertFalse(r.close_out("late", clock.now() - timedelta(seconds=1)))
        self.assertEqual(calls(b, "exit"), [])
        asked = []
        b.submit_market = lambda *a: (asked.append(clock.now()), (_ for _ in ()).throw(RuntimeError("403: refused")))[1]
        until = clock.now() + timedelta(seconds=30)
        self.assertFalse(r.close_out("x", until))
        self.assertLessEqual(max(asked), until)

    def test_23_an_entry_that_still_works_is_cancelled_before_the_exit(self):
        r, b, clock, _ = make(utc(9, 55), today_path=hold)
        r.run(max_minutes=10)
        o = b._add(dict(client_order_id="t-e-202601201001L", side="buy", type="market", qty="5", filled_qty="0", status="new", order_class="oto"))
        self.assertTrue(r.flatten("test"))
        self.assertEqual((o["status"], b.position("QQQ")), ("canceled", None))

    def test_62_no_entry_without_the_independent_closer(self):
        for answers, entries in ((lambda n: True, 1), (lambda n: False, 0), (lambda n: 1 / 0, 0), (lambda n: True if n == 1 else 1 / 0, 0), (lambda n: n % 2 == 1 or 1 / 0, 1)):
            r, b, clock, _ = make(utc(9, 50), today_path=hold)
            n = []
            r.closer_fn = lambda: (n.append(1), answers(len(n)))[1]
            r.run(max_minutes=20)
            self.assertEqual(len(calls(b, "entry")), entries)
            self.assertEqual("closer_absent" in [e.get("reason") for e in r.events if e["kind"] == "entries_blocked"], entries == 0)

    def test_39_two_bad_bars_that_confirm_each_other_open_nothing(self):
        r, b, _, _ = make(utc(9, 55), today_path=hold)
        r.filter.jumped = datetime(2026, 1, 20, 9, 56)
        run, r.warm_up = r.warm_up, lambda now: (run(now), setattr(r.filter, "jumped", datetime(2026, 1, 20, 9, 56)))
        r.run(max_minutes=8)
        self.assertEqual((calls(b, "entry"), [e["reason"] for e in r.events if e["kind"] == "reject"]), ([], ["price_jumped"]))
        f = BarFilter()
        bar = lambda m, c: Bar("QQQ", datetime(2026, 1, 20, 10, m), c, c, c, c, 1)
        now = datetime(2026, 1, 20, 11)
        self.assertEqual([len(f.take(bar(m, c), now)) for m, c in enumerate((100, 60, 60.1, 100))], [1, 0, 2, 0])
        self.assertEqual(f.jumped, datetime(2026, 1, 20, 10, 2))

    def test_40_a_wick_that_no_usual_minute_has_does_not_move_the_vwap(self):
        now = datetime(2026, 1, 20, 12)
        bar = lambda m, c, h=None, l=None, v=100: Bar("QQQ", datetime(2026, 1, 20, 10, m), c, h or c * 1.0005, l or c * .9995, c, v)  # noqa: E731, E741
        f, usual = BarFilter(), [bar(m, 100) for m in range(20)]
        for b in usual:
            self.assertEqual(f.take(b, now), [b])               # usual minutes are the same objects: nothing is computed anew
        out, = f.take(bar(20, 100, h=104, l=96.5, v=5000), now)
        self.assertEqual((out.open, out.close, out.volume), (100, 100, 5000))
        self.assertAlmostEqual(out.high, 100 * (1 + 8 * .001))
        self.assertAlmostEqual(out.low, 100 * (1 - 8 * .001))
        self.assertEqual([(k, was) for _, k, was, _ in f.cut], [("high", 104), ("low", 96.5)])
        wild = bar(21, 100, h=100.45)                           # under half a percent is never touched
        self.assertIs(f.take(wild, now)[0], wild)
        for m in range(22, 52):                                 # a day that really moves so much is believed
            f.take(bar(m, 100, h=100.9, l=99.6), now)
        real = bar(52, 100, h=103)
        self.assertIs(f.take(real, now)[0], real)

    def fed(self, change):
        """A session whose feed changes at 9:58 what it had said about 9:50-9:56. Returns the runner."""
        r, _, clock, _ = make(utc(9, 40), today_path=hold, data=history(hold))
        real = r.bars_fn

        def bars_fn(sym, s, e):
            rows = real(sym, s, e)
            return change(rows, clock.now() >= utc(9, 58))
        r.bars_fn = bars_fn
        r.run(max_minutes=25)
        return r

    def test_41_a_corrected_minute_reaches_the_state_of_the_strategy(self):
        at = datetime(TODAY.year, TODAY.month, TODAY.day, 9, 52)

        def late(rows, now):
            return [replace(x, high=x.high + .5, volume=x.volume * 9) if x.ts == at and now else x for x in rows]
        r, same = self.fed(late), self.fed(lambda rows, now: rows)
        said = [e for e in r.events if e["kind"] == "bar_corrected"]
        self.assertEqual([(e["count"], e["new"]) for e in said], [(1, 0)])                  # once, not at every look
        want = self.fed(lambda rows, now: late(rows, True))                                 # the feed that was right from the start
        day = lambda x: (x.strategy.today["QQQ"].pv, x.strategy.today["QQQ"].vol, x.hist)  # noqa: E731
        self.assertEqual(day(r), day(want))
        self.assertNotEqual(day(r)[0], day(same)[0])
        self.assertFalse(any(e["kind"] == "bar_corrected" for e in same.events + want.events))

    def test_41_a_minute_that_came_late_is_not_lost_and_trades_nothing_afterwards(self):
        at = datetime(TODAY.year, TODAY.month, TODAY.day, 9, 52)
        r = self.fed(lambda rows, now: rows if now else [x for x in rows if x.ts != at])
        self.assertEqual([(e["count"], e["new"]) for e in r.events if e["kind"] == "bar_corrected"], [(1, 1)])
        self.assertIn(at, [x.ts for x in r.hist])
        self.assertEqual([x.ts for x in r.hist], sorted({x.ts for x in r.hist}))

    def test_no_hand_over_at_a_check(self):
        """Found by the replay of decisions (2026-12-25): the run ended seconds before 11:00, the next one read that bar as
        history, and the exit came at 11:30. For every ending around the check, the exit is that of one single run."""
        T = datetime(2026, 1, 20, 16, 0, tzinfo=timezone.utc)
        at = lambda s: (paper.Runner.between_checks(T + timedelta(seconds=s)) - T).total_seconds()  # noqa: E731
        self.assertEqual([at(x) for x in (0, 89, 90, 1559, 1560, 1799, 1800, -240)], [90, 90, 90, 1559, 1890, 1890, 1890, 90])
        for cut in (75.9, 76, 79.2, 80, 80.1, 81.4, 82):
            for whole in (True, False):
                r, b, clock, data = make(utc(9, 40), avail_delay=2.8)
                r.run(max_minutes=cut, whole=whole)
                clock.sleep(35)
                make(None, broker=b, data=data, avail_delay=2.8)[0].run(max_minutes=400)
                (_, when, *_), = calls(b, "exit")
                if whole:
                    self.assertLess((when - utc(11, 0)).total_seconds(), 60, cut)
                elif cut == 80:
                    self.assertGreater((when - utc(11, 0)).total_seconds(), 1000)          # what it was like

    def test_2_no_session_that_nobody_can_stop(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")} | {"ALPACA_PAPER_KEY_ID": "PK-test", "ALPACA_PAPER_SECRET": "s", "MYAI_LOG_KEY": "a-key-for-tests-only-0123456789abcdef"}
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.run([sys.executable, "-m", "trading.paper", "--log", os.path.join(d, "l")], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("nobody could stop this session", p.stderr)

    def test_22_a_position_bare_for_long_gets_no_stop_but_an_end(self):
        """See also test_paper: nobody knows whether the closer is selling it at this moment."""
        r, b, clock, _ = make(utc(9, 55), today_path=hold)
        r.run(max_minutes=10)
        for o in b._all():
            if o["type"] == "stop":
                o.update(status="expired", expired_at=clock.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
        clock.sleep(30)
        r.reconcile()
        self.assertEqual((calls(b, "stop"), b.position("QQQ")), ([], None))
        self.assertIn("bare_too_long", [e.get("reason") for e in r.events])


class Exposure(unittest.TestCase):
    def report(self, stop_qty=10, exit_at=60, stop_end=60, now=70):
        rows = [order("1", "t-e-202612231100L", "buy", 10, 10, "market", 0), order("2", "t-s-202612231100L-0", "sell", stop_qty, 0, "stop", 1, stop_end),
                order("3", "t-x-202612231100L-0", "sell", 10, 10, "market", exit_at)]
        return exposure.report(rows, "t", NOW + timedelta(seconds=now), (), {"1": [(NOW, 10)], "3": [(NOW + timedelta(seconds=exit_at), -10)]})

    def test_50_a_stop_for_more_than_is_held_is_not_protection(self):
        self.assertEqual(self.report()["status"], "ok")
        r = self.report(stop_qty=20)
        self.assertEqual((r["status"], r["positions"][0]["surplus_s"]), ("breach", 59.0))

    def test_4_a_stop_that_outlives_the_position_is_a_breach(self):
        r = self.report(stop_end=80, now=100)
        self.assertEqual((r["status"], r["positions"][0]["stray_s"]), ("breach", 20.0))
        self.assertEqual(self.report(stop_end=63, now=100)["status"], "ok")

    def test_55_after_an_early_close_no_stop_works(self):
        noon = datetime(2026, 12, 24, 17, 59, tzinfo=timezone.utc)                 # 12:59 in New York, a half day
        x = {"live": noon, "end": None, "touched": None, "doubt": None, "type": "stop", "side": -1, "qty": 10, "filled": 0, "fills": [], "exit": False, "entry": False}
        got = exposure.measure([x], [(noon, 10), (noon + timedelta(minutes=5), -10)], noon, noon + timedelta(minutes=5), True)
        self.assertGreater(got["outside_session_s"], 0)

    def test_56_a_missing_quantity_is_unknown(self):
        rows = [order("1", "t-e-202612231100L", "buy", 10, 10, "market", 0, filled_qty=None)]
        self.assertEqual(exposure.report(rows, "t", NOW, (), {})["status"], "unknown")


class Risk(unittest.TestCase):
    def test_34_limits_that_limit_nothing_are_refused(self):
        for bad in ({"risk_per_trade": -1.0}, {"risk_per_trade": 0}, {"risk_per_trade": float("nan")}, {"max_daily_loss_frac": 1.5}, {"max_drawdown_frac": True}, {"max_position_frac": float("inf")},
                    {"max_trades_per_day": 0}, {"max_open_positions": 2.5}, {"allow_short": "false"}, {"min_stop_bps": -1}, {"max_signal_age": timedelta(0)}):
            with self.subTest(bad), self.assertRaises(ValueError):
                RiskLimits(**bad)

    def test_31_33_36_the_core_layer_alone_refuses_what_is_not_a_number(self):
        t = datetime(2026, 12, 23, 10, 0)
        rm = RiskManager(RiskLimits(), 20_000)
        rm.on_new_day(t.date(), 20_000)
        sig = Signal("QQQ", 1, stop=99.0)
        self.assertEqual(rm.size(sig, 100.0, 20_000, {}, {}, t, t)[1], "ok")
        for k, a in (("no_stop", (sig, float("nan"), 20_000, {}, {}, t, t)), ("no_stop", (sig, 100.0, float("nan"), {}, {}, t, t)), ("no_stop", (Signal("QQQ", 1, stop=-5.0), 100.0, 20_000, {}, {}, t, t)),
                     ("future_signal", (sig, 100.0, 20_000, {}, {}, t, t + timedelta(minutes=1))),
                     ("invalid_position", (sig, 100.0, 20_000, {"SPY": Position("SPY", 10, 100.0, 99.0, None, t, 0.0, "")}, {"SPY": -100.0}, t, t))):
            self.assertEqual(rm.size(*a), (0, k))
        self.assertTrue(rm.update(float("nan")))
        self.assertEqual(rm.size(sig, 100.0, 20_000, {}, {}, t, t)[1], "halted_daily_loss")


class Noise(unittest.TestCase):
    def feed(self, s, day, minutes=390, price=100.0):
        t = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=30)
        for i in range(minutes):
            s.on_bar(Bar("QQQ", t + timedelta(minutes=i), price, price, price, price, 10.0), None)

    def test_121_the_close_of_a_day_that_was_not_seen_is_not_known(self):
        for minutes, known in ((390, True), (383, True), (300, False), (30, False)):
            s = NoiseBoundaryMomentum()
            self.feed(s, date(2026, 12, 21), minutes=minutes)
            self.feed(s, date(2026, 12, 22), minutes=1)
            self.assertEqual(s.today["QQQ"].prev_close is not None, known, minutes)
        s = NoiseBoundaryMomentum()
        self.feed(s, date(2026, 12, 24), minutes=210)                            # a half day is whole at 13:00
        self.feed(s, date(2026, 12, 28), minutes=1)
        self.assertEqual(s.today["QQQ"].prev_close, 100.0)
        self.feed(s, date(2027, 1, 11), minutes=1)
        self.assertIsNone(s.today["QQQ"].prev_close)

    def test_123_a_position_keeps_its_exit_without_history(self):
        s = NoiseBoundaryMomentum()
        t = datetime(2026, 12, 22, 9, 30)
        held, out = Position("QQQ", 10, 100.0, 99.0, None, t, 0.0, ""), []
        for i in range(31):
            out += s.on_bar(Bar("QQQ", t + timedelta(minutes=i), 100.0, 100.0, 98.0, 98.0 if i else 100.0, 10.0), held)
        self.assertEqual([x.side for x in out], [0])
        self.assertEqual(s.on_bar(Bar("QQQ", t + timedelta(minutes=60), 98.0, 98.0, 98.0, 98.0, 10.0), None), [])      # and no entry


class Sealed(unittest.TestCase):
    def test_208_only_the_secret_opens_a_log(self):
        text = json.dumps({"kind": "entry", "qty": 7, "fill_price": 663.5}).encode() * 200
        blob = sealed.seal(text, "secret")
        self.assertNotIn(b"fill_price", blob)
        self.assertEqual(sealed.unseal(blob, "secret"), text)
        self.assertNotEqual(sealed.seal(text, "secret"), blob)                    # a new nonce every time
        for bad, key in ((blob, "other"), (blob[:-1] + bytes([blob[-1] ^ 1]), "secret"), (blob[:60], "secret"), (text, "secret"), (blob, "")):
            with self.assertRaises(ValueError):
                sealed.unseal(bad, key)
        self.assertEqual(sealed.read({"a.jsonl.sealed": blob, "x.txt": b"no"}, "secret"), text.decode())
        self.assertEqual(sealed.read({"a.jsonl": text}, ""), text.decode())        # the logs from before

    def test_the_log_key_is_its_own(self):
        """ChatGPT's review of 2026-12-25: no secret of the broker is a key for a log or a fingerprint."""
        good, broker = "k3Y-" + "0123456789abcdefghijklmnopqrstuv", "PaperSecret0123456789abcdefghijklmnopqrs"
        env = {"ALPACA_PAPER_KEY_ID": "PKTESTTESTTEST12", "ALPACA_PAPER_SECRET": broker}
        self.assertEqual(sealed.log_key({**env, "MYAI_LOG_KEY": good}), good)
        for bad in ("", "tiny", "a" * 64, broker, broker[:36], broker + "x", "x" * 20 + "PKTESTTESTTEST12" + "abcdefghijk"):
            with self.assertRaises(ValueError) as e:
                sealed.log_key({**env, "MYAI_LOG_KEY": bad})
            self.assertFalse(bad and bad in str(e.exception))                        # it never repeats the key
        old_text, old_proof = (hmac.new(broker.encode(), b"myai log " + w, hashlib.sha256).digest() for w in (b"text", b"proof"))
        body = bytes(16) + sealed._xor(b"old", sealed._stream(old_text, bytes(16), 3))
        old = sealed.OLD + hmac.new(old_proof, sealed.OLD + body, hashlib.sha256).digest() + body
        with mock.patch.dict("os.environ", {**env, "MYAI_LOG_KEY": good}):
            new = sealed.seal(b"new", sealed.log_key())
            self.assertEqual(sealed.read({"1.sealed": old, "2.sealed": new}), "oldnew")
            self.assertEqual(public.seal({"a": 1}), public._seal({"a": 1}, good))
            self.assertEqual([public.fits(x, {"a": 1}) for x in (public._seal({"a": 1}, good), public._seal({"a": 1}, broker), public._seal({"a": 2}, broker), None, {})], [True, True, False, False, False])
        with self.assertRaises(ValueError):
            sealed.unseal(new, broker)
        with mock.patch.dict("os.environ", {**env, "MYAI_LOG_KEY": ""}), tempfile.TemporaryDirectory() as d:
            with self.assertRaises(public.Private):
                public.seal({"a": 1})
            path = os.path.join(d, "log.jsonl")
            with open(path, "w") as f:
                f.write("{}")
            with self.assertRaises(ValueError):
                sealed.main([path])
            self.assertEqual(os.listdir(d), ["log.jsonl"])                            # nothing to upload

    def test_without_a_log_key_nothing_is_entered_and_a_position_is_still_protected(self):
        r, b, _, _ = make(utc(9, 55), today_path=hold)

        def earlier(day):
            sealed.log_key({})
        r.earlier_fn, r.earlier_read = earlier, False
        r.run(max_minutes=20)
        self.assertIn("earlier_run_unknown", r.blocks)
        self.assertFalse([o for o in b.orders_ if "-e-" in o["client_order_id"]])

    def test_208_the_output_of_the_runner_says_how_it_runs_and_not_what_it_trades(self):
        r, _, _, _ = make(utc(9, 40))
        for github, shown in (("true", False), ("false", True)):
            out = io.StringIO()
            with mock.patch.dict("os.environ", {"GITHUB_ACTIONS": github}), contextlib.redirect_stdout(out):
                r.log_fn = public.show
                r.log("entry", qty=987654, fill_price=123.4567, order="SECRET", reason="x")
                r.log("book", pnl_total=123.4567)
                r.log("alive")
            self.assertEqual([x in out.getvalue() for x in ("987654", "123.4567", "SECRET")], [shown] * 3)
            self.assertIn("alive", out.getvalue())

    def test_208_the_workflows_upload_sealed_logs_only(self):
        here = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows")
        for name in ("paper-trading", "paper-closer"):
            with open(os.path.join(here, name + ".yml"), encoding="utf-8") as f:
                y = f.read()
            self.assertIn("log.jsonl.sealed\n", y)
            self.assertNotIn("path: paper-log.jsonl\n", y)
            self.assertNotIn("path: closer-log.jsonl\n", y)


if __name__ == "__main__":
    unittest.main()
