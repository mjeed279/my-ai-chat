"""Exact edges and defaults of the frozen risk layer (trading/risk.py): each limit is tested on
the limit itself, one step inside and one step outside. Driven by tests/trading/mutate.py."""
import dataclasses
import unittest
from datetime import datetime, time, timedelta

from trading.models import Position, Signal
from trading.risk import RiskLimits, RiskManager

T = datetime(2026, 1, 20, 11, 0)
US = timedelta(microseconds=1)
FREE = RiskLimits(risk_per_trade=1.0, max_position_frac=1e9, max_gross_frac=1e9, min_stop_bps=0.0, allow_short=True)


def size(lim=FREE, price=100.0, equity=1000.0, stop=98.0, target=None, side=1, pos=None, marks=None, ts=T, sts=None, age=None):
    return RiskManager(lim, equity).size(Signal("Q", side, stop, target), price, equity, pos or {}, marks or {}, ts, sts or ts, age)


class Defaults(unittest.TestCase):
    def test_the_agreed_limits(self):
        self.assertEqual(dataclasses.asdict(RiskLimits()), dict(
            risk_per_trade=0.0025, max_position_frac=0.25, max_gross_frac=1.0, max_open_positions=4,
            max_daily_loss_frac=0.01, max_drawdown_frac=0.05, max_trades_per_day=20, allow_short=False,
            entry_start=time(9, 35), entry_end=time(15, 45), flatten_at=time(15, 55),
            max_signal_age=timedelta(minutes=2), min_stop_bps=5.0))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            RiskLimits().risk_per_trade = 1.0
        self.assertEqual(RiskManager(RiskLimits(), 1.0).trades_today, 0)


class Dip(unittest.TestCase):
    """The worst point inside a bar may stop trading; it is never the peak or the equity of record."""

    def rm(self):
        r = RiskManager(dataclasses.replace(FREE, max_daily_loss_frac=0.25, max_drawdown_frac=0.5), 1000.0)
        r.on_new_day(T.date(), 800.0)                       # the day began at 800; the peak is 1000
        return r

    def test_each_limit_on_itself_and_a_step_above(self):
        for equity, day, all_ in ((600.5, False, False), (600.0, True, False), (500.5, True, False), (500.0, True, True), (float("nan"), True, False), (float("inf"), True, False)):
            r = self.rm()
            self.assertIs(r.dip(equity), day or all_, equity)
            self.assertEqual((r.day_halted, r.halted, r.peak, r.day_start), (day, all_, 1000.0, 800.0), equity)

    def test_the_drawdown_alone_is_enough(self):
        r = self.rm()
        r.on_new_day(T.date(), 500.0)
        self.assertIs(r.dip(499.0), True)
        self.assertEqual((r.day_halted, r.halted), (False, True))

    def test_a_high_does_not_raise_the_peak(self):
        r = self.rm()
        self.assertIs(r.dip(5000.0), False)
        self.assertEqual(r.peak, 1000.0)


class Edges(unittest.TestCase):
    def test_entry_window(self):
        d = T.date()
        for t, why in ((time(9, 35), "ok"), (time(15, 45), "outside_window")):
            ts = datetime.combine(d, t)
            self.assertEqual(size(ts=ts)[1], why)
            self.assertEqual(size(ts=ts - US)[1], "outside_window" if why == "ok" else "ok")

    def test_signal_age(self):
        two = timedelta(minutes=2)
        self.assertEqual(size(sts=T - two)[1], "ok")
        self.assertEqual(size(sts=T - two - US)[1], "stale_signal")
        self.assertEqual(size(sts=T - timedelta(seconds=61), age=timedelta(minutes=1))[1], "stale_signal")
        self.assertEqual(size(sts=T - two - US, age=timedelta(minutes=9))[1], "stale_signal")   # never staler than the limit

    def test_stop_distance(self):
        self.assertEqual(size(stop=100.0), (0, "stop_wrong_side"))
        self.assertEqual(size(stop=100.0, side=-1), (0, "stop_wrong_side"))
        lim = dataclasses.replace(FREE, min_stop_bps=200.0)
        self.assertEqual(size(lim, stop=98.0)[1], "ok")                      # exactly 200 bps
        self.assertEqual(size(lim, stop=98.01)[1], "stop_too_tight")

    def test_target(self):
        self.assertEqual(size(target=100.0), (0, "target_passed"))
        self.assertEqual(size(target=100.5)[1], "ok")
        self.assertEqual(size(target=99.0), (0, "target_passed"))
        self.assertEqual(size(target=99.5, stop=102.0, side=-1)[1], "ok")
        self.assertEqual(size(target=101.0, stop=102.0, side=-1), (0, "target_passed"))

    def test_quantity(self):
        lim = dataclasses.replace(FREE, risk_per_trade=0.004)
        self.assertEqual(size(lim), (2, "ok"))                                # 4 at risk, 2 a share
        self.assertEqual(size(dataclasses.replace(lim, risk_per_trade=0.002)), (1, "ok"))
        self.assertEqual(size(dataclasses.replace(lim, risk_per_trade=0.0019)), (0, "size_zero"))
        self.assertEqual(size(price=0.5, stop=0.25, equity=0.75), (3, "ok"))  # below one dollar is a price
        for kw in (dict(price=0.0, stop=-1.0), dict(equity=0.0)):
            self.assertEqual(size(**kw), (0, "no_stop"))

    def test_gross_limit_counts_marks_and_never_goes_negative(self):
        lim = dataclasses.replace(FREE, max_gross_frac=2.0)                   # 2000 in all
        pos = {"Z": Position("Z", -5, 100.0, 1.0, None, T, 0.0, "")}
        self.assertEqual(size(lim, pos=pos), (15, "ok"))
        self.assertEqual(size(lim, pos=pos, marks={"Z": 200.0}), (10, "ok"))
        self.assertEqual(size(lim, pos=pos, marks={"Z": 399.0}), (0, "size_zero"))
        self.assertEqual(size(lim, pos=pos, marks={"Z": 900.0}), (0, "size_zero"))
        self.assertEqual(size(lim, price=0.1, stop=0.05, pos=pos, marks={"Z": 900.0}), (0, "size_zero"))

    def test_a_new_day_starts_the_trade_count_again(self):
        rm = RiskManager(dataclasses.replace(FREE, max_trades_per_day=1), 1000.0)
        ask = lambda: rm.size(Signal("Q", 1, 98.0), 100.0, 1000.0, {}, {}, T, T)[1]              # noqa: E731
        self.assertEqual([ask(), ask()], ["ok", "max_trades"])
        rm.on_new_day(T.date(), 1000.0)
        self.assertEqual([ask(), ask()], ["ok", "max_trades"])

    def test_short_needs_permission(self):
        lim = dataclasses.replace(FREE, allow_short=False)
        self.assertEqual(size(lim, stop=102.0, side=-1), (0, "short_disabled"))
        self.assertEqual(size(lim)[1], "ok")
        self.assertEqual(size(side=0), (0, "bad_side"))


if __name__ == "__main__":
    unittest.main()
