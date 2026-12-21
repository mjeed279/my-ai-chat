import unittest
from datetime import datetime, time, timedelta

from tests.trading.helpers import Script, bars
from trading import Backtester, CostModel, RiskLimits, summarize
from trading.models import Bar, Signal

FREE = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)
LOOSE = RiskLimits(risk_per_trade=0.01, max_position_frac=1.0, max_daily_loss_frac=1, max_drawdown_frac=1,
                   min_stop_bps=0, allow_short=True)


def run(rows, plan, limits=LOOSE, costs=FREE, equity=100_000.0, **kw):
    s = Script(plan)
    return Backtester(s, limits, costs, equity).run(bars(rows, **kw)), s


class FillTiming(unittest.TestCase):
    def test_signal_fills_at_next_bar_open_not_same_bar(self):
        rows = [(100, 100, 100, 100), (101, 101, 101, 101), (102, 102, 102, 102)]
        res, _ = run(rows, {0: Signal("T", 1, stop=90)})
        t = res.trades[0]
        self.assertEqual(t.entry_price, 101)          # bar 1 open, not bar 0 close
        self.assertEqual(t.entry_ts, datetime(2026, 1, 5, 9, 41))

    def test_signal_after_last_bar_is_never_filled(self):
        res, _ = run([(100, 100, 100, 100)], {0: Signal("T", 1, stop=90)})
        self.assertEqual(res.trades, [])

    def test_pending_signal_does_not_cross_sessions(self):
        day1 = bars([(100, 100, 100, 100)], start=datetime(2026, 1, 5, 15, 40))
        day2 = bars([(100, 100, 100, 100)] * 2, start=datetime(2026, 1, 6, 9, 40))
        s = Script({0: Signal("T", 1, stop=90)})
        res = Backtester(s, LOOSE, FREE).run(day1 + day2)
        self.assertEqual(res.trades, [])

    def test_stale_signal_after_data_gap_is_rejected(self):
        b = bars([(100, 100, 100, 100)]) + bars([(100, 100, 100, 100)] * 2, start=datetime(2026, 1, 5, 10, 30))
        res = Backtester(Script({0: Signal("T", 1, stop=90)}), LOOSE, FREE).run(b)
        self.assertEqual(res.trades, [])
        self.assertEqual(res.rejections["stale_signal"], 1)


class Exits(unittest.TestCase):
    def test_stop_assumed_before_target_in_same_bar(self):
        rows = [(100,) * 4, (100,) * 4, (100, 111, 89, 100), (100,) * 4]
        res, _ = run(rows, {0: Signal("T", 1, stop=90, target=110)})
        self.assertEqual(res.trades[0].exit_reason, "stop")
        self.assertEqual(res.trades[0].exit_price, 90)

    def test_gap_through_stop_fills_at_open(self):
        rows = [(100,) * 4, (100,) * 4, (85, 86, 84, 85), (85,) * 4]
        res, _ = run(rows, {0: Signal("T", 1, stop=90)})
        self.assertEqual(res.trades[0].exit_reason, "stop_gap")
        self.assertEqual(res.trades[0].exit_price, 85)

    def test_target_needs_trade_through(self):
        touch = [(100,) * 4, (100,) * 4, (100, 110, 100, 105), (105,) * 4]
        res, _ = run(touch, {0: Signal("T", 1, stop=90, target=110)})
        self.assertEqual(res.trades[0].exit_reason, "end_of_day")
        through = [(100,) * 4, (100,) * 4, (100, 110.5, 100, 105), (105,) * 4]
        res, _ = run(through, {0: Signal("T", 1, stop=90, target=110)})
        self.assertEqual((res.trades[0].exit_reason, res.trades[0].exit_price), ("target", 110))

    def test_short_stop_and_target_mirror(self):
        rows = [(100,) * 4, (100,) * 4, (100, 100, 89.5, 95), (95,) * 4]
        res, _ = run(rows, {0: Signal("T", -1, stop=110, target=90)})
        t = res.trades[0]
        self.assertEqual((t.side, t.exit_reason, t.exit_price), (-1, "target", 90))
        self.assertGreater(t.net_pnl, 0)

    def test_signal_exit(self):
        rows = [(100,) * 4, (100,) * 4, (103,) * 4, (104,) * 4]
        res, _ = run(rows, {0: Signal("T", 1, stop=90), 1: Signal("T", 0)})
        self.assertEqual((res.trades[0].exit_reason, res.trades[0].exit_price), ("signal_exit", 103))

    def test_flat_by_flatten_time_and_no_entries_after(self):
        start = datetime(2026, 1, 5, 15, 50)
        rows = [(100,) * 4] * 9
        s = Script({0: Signal("T", 1, stop=90), 6: Signal("T", 1, stop=90)})
        res = Backtester(s, RiskLimits(**{**LOOSE.__dict__, "entry_end": time(16, 0)}), FREE).run(bars(rows, start=start))
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.trades[0].exit_reason, "end_of_day")
        self.assertEqual(res.trades[0].exit_ts, datetime(2026, 1, 5, 15, 55))


class Accounting(unittest.TestCase):
    def test_equity_equals_initial_plus_trade_pnl_when_flat(self):
        from trading.data import synthetic
        from trading.strategy import RandomEntry
        res = Backtester(RandomEntry(seed=3), RiskLimits(allow_short=True), CostModel()).run(synthetic(5, seed=3))
        self.assertGreater(len(res.trades), 20)
        self.assertAlmostEqual(res.equity_curve[-1][1], 100_000 + sum(t.net_pnl for t in res.trades), places=6)

    def test_costs_are_charged(self):
        rows = [(100,) * 4] * 4
        res, _ = run(rows, {0: Signal("T", 1, stop=90)}, costs=CostModel())
        self.assertLess(res.trades[0].net_pnl, 0)
        self.assertGreater(res.trades[0].fees, 0)


class RiskHalts(unittest.TestCase):
    def test_daily_loss_flattens_and_blocks_new_entries(self):
        lim = RiskLimits(**{**LOOSE.__dict__, "max_daily_loss_frac": 0.005, "risk_per_trade": 0.01})
        # stop 0.5 away -> 1000 shares (capped at 100% notional); a 2-point drop loses 2% > 0.5%
        rows = [(100,) * 4, (100,) * 4, (99.8, 99.8, 99.6, 99.6), (98,) * 4, (98,) * 4, (98,) * 4]
        res, _ = run(rows, {0: Signal("T", 1, stop=97), 3: Signal("T", 1, stop=97)}, limits=lim)
        self.assertEqual(res.trades[0].exit_reason, "risk_halt")
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.rejections["blocked_halt"], 1)

    def test_drawdown_halt_persists_to_next_day(self):
        lim = RiskLimits(**{**LOOSE.__dict__, "max_drawdown_frac": 0.005})
        # stop 1.5 away -> 666 shares; a 1-point drop loses 0.67% > 0.5%
        d1 = bars([(100,) * 4, (100,) * 4, (99,) * 4, (99,) * 4])
        d2 = bars([(99,) * 4] * 3, start=datetime(2026, 1, 6, 9, 40))
        s = Script({0: Signal("T", 1, stop=98.5), 4: Signal("T", 1, stop=97.5)})
        res = Backtester(s, lim, FREE).run(d1 + d2)
        self.assertTrue(res.halted)
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.rejections["blocked_halt"], 1)


class NoEdgeSanity(unittest.TestCase):
    """On a random walk nothing should make money beyond noise; if it does, the engine leaks."""

    def test_random_entries_lose_about_their_costs(self):
        from trading.data import synthetic
        from trading.strategy import RandomEntry
        lim = RiskLimits(allow_short=True, max_daily_loss_frac=1, max_drawdown_frac=1)
        res = Backtester(RandomEntry(seed=7), lim, CostModel()).run(synthetic(120, seed=7))
        s = summarize(res)
        self.assertGreater(s["trades"], 1000)
        self.assertLess(s["avg_r"], 0)
        self.assertLess(abs(s["avg_r"] + 0.12), 0.08)   # ~ -(3 bps round trip + stop slippage) / 20 bps

    def test_zero_cost_random_entries_break_even(self):
        from trading.data import synthetic
        from trading.strategy import RandomEntry
        lim = RiskLimits(allow_short=True, max_daily_loss_frac=1, max_drawdown_frac=1)
        res = Backtester(RandomEntry(seed=11), lim, FREE).run(synthetic(120, seed=11))
        self.assertLess(abs(summarize(res)["avg_r"]), 0.06)

    def test_deterministic(self):
        from trading.data import synthetic
        from trading.strategy import OpeningRangeBreakout
        a = summarize(Backtester(OpeningRangeBreakout()).run(synthetic(20, seed=1)))
        b = summarize(Backtester(OpeningRangeBreakout()).run(synthetic(20, seed=1)))
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
