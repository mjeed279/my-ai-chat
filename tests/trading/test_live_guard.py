"""E3: invalid numbers, signals from the future and impossible bars, alone and inside the runner."""
import dataclasses
import math
import random
import unittest
from datetime import datetime, timedelta

from tests.trading.test_network_faults import session, tape
from tests.trading.test_paper import TODAY, calls, hold, kinds, utc
from trading.live_guard import BarFilter, LiveRiskManager
from trading.models import Bar, Position, Signal
from trading.risk import RiskLimits, RiskManager

T = datetime(2026, 1, 20, 11, 0)
NAN, INF = math.nan, math.inf
BAD = (NAN, INF, -INF)


def size(cls=LiveRiskManager, price=100.0, equity=20_000.0, stop=99.0, target=None, pos=None, marks=None, sts=T, side=1):
    rm = cls(RiskLimits(allow_short=True), 20_000.0)
    rm.on_new_day(T.date(), 20_000.0)
    return rm.size(Signal("Q", side, stop, target), price, equity, pos or {}, marks or {}, T, sts)


class Risk(unittest.TestCase):
    def test_each_bad_number_is_refused_by_name(self):
        p = {"Z": Position("Z", 10, 100.0, 99.0, None, T, 0.0, "")}
        for x in BAD:
            with self.subTest(x):
                self.assertEqual(size(price=x), (0, "invalid_price"))
                self.assertEqual(size(equity=x), (0, "invalid_equity"))
                self.assertEqual(size(stop=x), (0, "invalid_stop"))
                self.assertEqual(size(target=x), (0, "invalid_target"))
                self.assertEqual(size(pos=p, marks={"Z": x}), (0, "invalid_position"))
                self.assertEqual(size(pos={"Z": dataclasses.replace(p["Z"], entry_price=x)}), (0, "invalid_position"))
                self.assertEqual(size(pos={"Z": dataclasses.replace(p["Z"], qty=x)}), (0, "invalid_position"))
        for x in (0.0, -1.0):
            self.assertEqual(size(price=x), (0, "invalid_price"))
            self.assertEqual(size(equity=x), (0, "invalid_equity"))
            self.assertEqual(size(stop=x), (0, "invalid_stop"))
            self.assertEqual(size(target=x), (0, "invalid_target"))
        self.assertEqual(size(price=0.5, stop=0.4)[1], "ok")
        self.assertEqual(size(price="100"), (0, "invalid_price"))
        self.assertEqual(size(price=True), (0, "invalid_price"))
        self.assertEqual(size(stop=None), (0, "no_stop"))

    def test_a_signal_from_the_future_is_refused(self):
        self.assertEqual(size(sts=T + timedelta(microseconds=1)), (0, "future_signal"))
        self.assertEqual(size(sts=T)[1], "ok")

    def test_equity_that_is_not_a_number_stops_the_day(self):
        for x in BAD:
            with self.subTest(x):
                rm = LiveRiskManager(RiskLimits(), 20_000.0)
                self.assertFalse(rm.invalid)
                rm.on_new_day(T.date(), 20_000.0)
                self.assertTrue(rm.update(x))
                self.assertTrue(rm.update(20_000.0))             # stays stopped after a good number
                self.assertEqual(rm.peak, 20_000.0)              # and the peak is not poisoned
                self.assertFalse(rm.halted)
                self.assertTrue(rm.invalid)
                rm.on_new_day(T.date() + timedelta(days=1), 20_000.0)
                self.assertFalse(rm.update(20_000.0))
                self.assertFalse(rm.invalid)
        rm = LiveRiskManager(RiskLimits(), 20_000.0)
        rm.on_new_day(T.date(), NAN)
        self.assertTrue(rm.update(20_000.0))
        self.assertEqual(rm.day_start, 20_000.0)

    def test_same_decision_as_the_frozen_risk_layer_on_valid_numbers(self):
        rng = random.Random(7)
        seen = set()
        for _ in range(3_000):
            px = rng.uniform(1, 500)
            kw = dict(price=px, equity=rng.uniform(100, 1e6), stop=px * rng.uniform(.95, 1.05), side=rng.choice((1, -1, 0)),
                      target=rng.choice((None, px * rng.uniform(.9, 1.1))), sts=T - timedelta(seconds=rng.uniform(0, 200)),
                      pos={s: Position(s, rng.randint(-50, 50), rng.uniform(1, 500), 1.0, None, T, 0.0, "")
                           for s in rng.sample("QABCD", rng.randint(0, 5))})
            a, b = size(RiskManager, **kw), size(LiveRiskManager, **kw)
            self.assertEqual(a, b, kw)
            seen.add(a[1])
        self.assertGreaterEqual(len(seen), 8, seen)
        for _ in range(300):
            a, b = RiskManager(RiskLimits(), 1e4), LiveRiskManager(RiskLimits(), 1e4)
            e = 1e4
            for d in range(4):
                for r in (a, b):
                    r.on_new_day(T.date() + timedelta(days=d), e)
                for _ in range(20):
                    e *= 1 + rng.gauss(0, .004)
                    self.assertEqual(a.update(e), b.update(e))
                    self.assertEqual((a.peak, a.halted, a.day_halted), (b.peak, b.halted, b.day_halted))


def bar(minute, close=100.0, **kw):
    ts = datetime(2026, 1, 20, 9, 30) + timedelta(minutes=minute)
    d = dict(open=close, high=close + .1, low=close - .1, close=close, volume=10.0)
    return Bar("QQQ", ts, **{**d, **kw})


LATE = datetime(2026, 1, 20, 18, 0)


class Filter(unittest.TestCase):
    def run_all(self, bars, now=LATE):
        f = BarFilter()
        return [x.ts for b in bars for x in f.take(b, now)], [w for _, w in f.dropped], f

    def test_impossible_bars(self):
        cases = {"invalid_price": [dict(close=x) for x in (*BAD, 0.0, -1.0)] + [dict(open=NAN), dict(high=INF), dict(low=NAN)],
                 "invalid_volume": [dict(volume=NAN), dict(volume=-1.0)],
                 "inconsistent_ohlc": [dict(high=99.0), dict(low=101.0)]}
        for why, kws in cases.items():
            for kw in kws:
                with self.subTest(why, **kw):
                    b = dataclasses.replace(bar(1), **kw)
                    self.assertEqual(self.run_all([bar(0), b, bar(2)])[:2], ([bar(0).ts, bar(2).ts], [why]))

    def test_time(self):
        self.assertEqual(self.run_all([bar(-1)])[1], ["outside_session"])
        self.assertEqual(self.run_all([bar(390)])[1], ["outside_session"])
        self.assertEqual(self.run_all([dataclasses.replace(bar(3), ts=bar(3).ts + timedelta(seconds=1))])[1], ["outside_session"])
        self.assertEqual(self.run_all([bar(389)])[1], [])
        self.assertEqual(self.run_all([bar(5), bar(5), bar(4)])[1], ["duplicate_or_late"] * 2)
        done = bar(5).ts + timedelta(minutes=1)
        self.assertEqual(self.run_all([bar(5)], done)[1], [])
        self.assertEqual(self.run_all([bar(5)], done - timedelta(microseconds=1))[1], ["not_finished"])

    def test_a_lone_extreme_close_is_dropped_and_a_confirmed_one_is_used(self):
        got, why, _ = self.run_all([bar(0), bar(1, 1000.0), bar(2)])
        self.assertEqual((got, why), ([bar(0).ts, bar(2).ts], ["unconfirmed_extreme"]))
        got, why, _ = self.run_all([bar(0), bar(1, 90.0), bar(2, 90.5)])
        self.assertEqual((got, why), ([bar(0).ts, bar(1).ts, bar(2).ts], []))
        got, why, _ = self.run_all([bar(0), bar(1, 94.0), bar(2, 91.0), bar(3, 88.0)])      # a real crash moves more than 1 % a minute
        self.assertEqual((got, why), ([bar(m).ts for m in range(4)], []))
        got, why, _ = self.run_all([bar(0), bar(1, 94.0), bar(2, 106.0), bar(3)])             # opposite jumps confirm nothing
        self.assertEqual((got, why), ([bar(0).ts, bar(3).ts], ["unconfirmed_extreme"] * 2))
        got, _, f = self.run_all([bar(0), bar(1, 90.0)])
        self.assertEqual((got, f.held.close), ([bar(0).ts], 90.0))        # waits; decides nothing alone

    def test_limits(self):
        self.assertEqual(self.run_all([bar(0), bar(1, 104.8)])[2].held, None)
        self.assertIsNotNone(self.run_all([bar(0), bar(1, 105.2)])[2].held)
        nxt = dataclasses.replace(bar(0, 115.0), ts=bar(0).ts + timedelta(days=1))
        self.assertEqual(self.run_all([bar(0), nxt], LATE + timedelta(days=1))[2].held, None)
        far = dataclasses.replace(bar(0, 121.0), ts=bar(0).ts + timedelta(days=1))
        self.assertIsNotNone(self.run_all([bar(0), far], LATE + timedelta(days=1))[2].held)

    def test_exact_edges(self):
        self.assertEqual((BarFilter().max_minute_move, BarFilter().max_overnight_move, BarFilter().confirm), (.05, .20, .01))
        f = BarFilter(max_minute_move=0.5, confirm=0.25)
        flat = lambda m, p: Bar("QQQ", bar(m).ts, p, p, p, p, 0.0)              # noqa: E731  (no range, no volume: valid)
        self.assertEqual(len(f.take(flat(0, 100.0), LATE)), 1)
        self.assertEqual(len(f.take(flat(1, 150.0), LATE)), 1)                  # exactly the limit
        self.assertEqual(f.take(flat(2, 400.0), LATE), [])
        self.assertEqual(len(f.take(flat(3, 500.0), LATE)), 2)                  # confirmed at exactly 25 %
        self.assertEqual(len(f.take(dataclasses.replace(flat(4, 500.0), high=750.0), LATE)), 1)   # a wick at the limit
        self.assertEqual(self.run_all([dataclasses.replace(bar(1), volume=0.5)])[1], [])
        up, down = dict(open=99.0, close=101.0), dict(open=101.0, close=99.0)
        for kw in (up, down):
            self.assertEqual(self.run_all([dataclasses.replace(bar(1), high=100.9, low=98.0, **kw)])[1], ["inconsistent_ohlc"])
            self.assertEqual(self.run_all([dataclasses.replace(bar(1), high=102.0, low=99.1, **kw)])[1], ["inconsistent_ohlc"])
            self.assertEqual(self.run_all([dataclasses.replace(bar(1), high=101.0, low=99.0, **kw)])[1], [])

    def test_a_spike_with_an_ordinary_close_is_dropped(self):
        self.assertEqual(self.run_all([bar(0), bar(1, high=150.0)])[1], ["extreme_wick"])
        self.assertEqual(self.run_all([bar(0), bar(1, low=50.0)])[1], ["extreme_wick"])


class InTheRunner(unittest.TestCase):
    def one(self, minute, **kw):
        data = list(tape(hold))
        i = next(i for i, b in enumerate(data) if b.ts.date() == TODAY and (b.ts.hour, b.ts.minute) == minute)
        data[i] = dataclasses.replace(data[i], **kw)
        r, b, wire, _ = session(data=data)
        return r, b, wire

    def test_bad_print_on_the_decision_bar_sends_no_order_from_it(self):
        for kw in (dict(close=1007.0, high=1008.0), dict(close=NAN), dict(close=-100.7), dict(high=50.0), dict(volume=NAN)):
            with self.subTest(**kw):
                r, b, _ = self.one((9, 59), **kw)
                r.run(max_minutes=400)
                self.assertIn("bar_dropped", kinds(r))
                first = calls(b, "entry")[0]
                self.assertGreater(first[1], utc(10, 1))          # from the next good bar, at a true price
                self.assertEqual(first[4], 100.2)
                self.assertFalse(r.failed)
                self.assertIsNone(b.position("QQQ"))

    def test_broker_price_that_is_not_a_number_falls_back_to_the_bar(self):
        for bad in ("nan", "inf", "-1", "abc", "0"):
            with self.subTest(bad):
                r, b, _, _ = session(path=hold)
                real = b.position

                def position(s):
                    p = real(s)
                    return {**p, "current_price": bad} if p else None
                b.position = position
                r.run(max_minutes=400)
                self.assertFalse(r.failed, kinds(r))
                self.assertIsNone(real("QQQ"))
                self.assertEqual(len(calls(b, "entry")), 1)

    def test_a_fill_that_is_not_a_number_is_an_unreadable_book(self):
        r, b, _, _ = session(path=hold)
        r.run(max_minutes=10)
        entry = next(o for o in b.orders_ if o["client_order_id"].startswith("t-e-"))
        for field in ("filled_qty", "filled_avg_price"):
            with self.subTest(field):
                good, entry[field] = entry[field], "nan"
                real, b.tick = b.tick, lambda: None
                self.assertIsNone(r.safe_book())
                self.assertIn("book_unreadable", r.blocks)
                entry[field], b.tick = good, real
                self.assertIsNotNone(r.safe_book())


if __name__ == "__main__":
    unittest.main()
