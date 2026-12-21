"""Cases 2 and 3 from ChatGPT's review (room message 20261221T160243Z-chatgpt-trading-engine)."""
import unittest
from datetime import datetime, timedelta

from tests.trading.helpers import Script, bars
from trading import Backtester, CostModel, RiskLimits
from trading.metrics import summarize
from trading.models import Signal

FREE = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)
LOOSE = RiskLimits(risk_per_trade=0.01, max_position_frac=1.0, max_daily_loss_frac=1, max_drawdown_frac=1,
                   min_stop_bps=0, allow_short=True)


def run(rows, plan, costs=FREE, strategy_age=None, start=datetime(2026, 1, 5, 9, 40)):
    s = Script(plan)
    s.max_signal_age = strategy_age
    return Backtester(s, LOOSE, costs).run(bars(rows, start=start))


class TargetPassed(unittest.TestCase):
    def test_long_gap_over_target_is_refused_not_entered_and_dumped(self):
        res = run([(100,) * 4, (106,) * 4, (106,) * 4], {0: Signal("T", 1, stop=99, target=105)})
        self.assertEqual(res.trades, [])
        self.assertEqual(res.rejections["target_passed"], 1)

    def test_short_gap_under_target_is_refused(self):
        res = run([(100,) * 4, (94,) * 4, (94,) * 4], {0: Signal("T", -1, stop=101, target=95)})
        self.assertEqual((res.trades, res.rejections["target_passed"]), ([], 1))

    def test_costs_count_toward_reaching_the_target(self):
        # open 104.99 is below the 105 target, but the buy fill with 2 bps of costs is above it
        costs = CostModel(half_spread_bps=1, slippage_bps=1, sec_fee_rate=0, taf_per_share=0)
        res = run([(100,) * 4, (104.99,) * 4, (105,) * 4], {0: Signal("T", 1, stop=99, target=105)}, costs)
        self.assertEqual(res.rejections["target_passed"], 1)

    def test_normal_entry_and_open_position_target_gap_unchanged(self):
        res = run([(100,) * 4, (100,) * 4, (106, 106, 106, 106), (106,) * 4], {0: Signal("T", 1, stop=99, target=105)})
        t, = res.trades
        self.assertEqual((t.entry_price, t.exit_reason, t.exit_price), (100, "target_gap", 106))
        self.assertGreater(t.net_pnl, 0)


class SignalAge(unittest.TestCase):
    def gap_rows(self):
        # signal after 09:40, next bar 09:42 (09:41 missing)
        a = bars([(100,) * 4], start=datetime(2026, 1, 5, 9, 40))
        b = bars([(100,) * 4] * 2, start=datetime(2026, 1, 5, 9, 42))
        return a + b

    def test_default_two_minutes_fills_and_counts_delay(self):
        s = Script({0: Signal("T", 1, stop=99)})
        res = Backtester(s, LOOSE, FREE).run(self.gap_rows())
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.delayed_fills, 1)
        self.assertEqual(summarize(res)["delayed_fills"], 1)

    def test_strategy_can_demand_one_minute(self):
        s = Script({0: Signal("T", 1, stop=99)})
        s.max_signal_age = timedelta(minutes=1)
        res = Backtester(s, LOOSE, FREE).run(self.gap_rows())
        self.assertEqual((res.trades, res.rejections["stale_signal"]), ([], 1))

    def test_strategy_cannot_loosen_the_global_limit(self):
        s = Script({0: Signal("T", 1, stop=99)})
        s.max_signal_age = timedelta(minutes=30)
        rows = bars([(100,) * 4]) + bars([(100,) * 4] * 2, start=datetime(2026, 1, 5, 9, 45))
        res = Backtester(s, LOOSE, FREE).run(rows)
        self.assertEqual(res.rejections["stale_signal"], 1)


if __name__ == "__main__":
    unittest.main()
