import unittest
from datetime import datetime, timedelta

from trading.costs import CostModel
from trading.data import synthetic
from trading.horizon import FIXED, bucket, calibrated, study
from trading.models import Bar

ZERO = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)


def day(prices, d=datetime(2026, 1, 5, 9, 30)):
    """Each bar opens at the previous close, as real minute bars do."""
    out = []
    for i, p in enumerate(prices):
        o = prices[i - 1] if i else p
        out.append(Bar("X", d + timedelta(minutes=i), o, max(o, p), min(o, p), p, 1000))
    return out


class Horizon(unittest.TestCase):
    def test_fills_at_next_open_and_exact_moves(self):
        rows = study(day([100, 100, 101, 102, 103]), ZERO, horizons=(1,))["rows"]
        r = next(r for r in rows if r["bucket"] == "all")
        # opens 100,100,100,101,102: trades 100->100, 100->101, 101->102
        self.assertEqual(r["n"], 3)
        self.assertAlmostEqual(r["move_bps"], (0 + 100 + 1 / 1.01 * 100) / 3, places=2)
        self.assertEqual((r["cost_bps"], r["need_hit"]), (0.0, 0.5))
        self.assertEqual(r["base_hit"], 1.0)                 # steady trend: last move predicts the next

    def test_cost_and_break_even_accuracy(self):
        rows = study(day([100] + [100 + (i % 2) for i in range(20)]), FIXED, horizons=(1,))["rows"]
        r = next(r for r in rows if r["bucket"] == "all")
        self.assertGreater(r["cost_bps"], 3.0)               # 2 x (1.0 + 0.5) + sell fees
        self.assertAlmostEqual(r["oracle_bps"], r["move_bps"] - r["cost_bps"], places=1)
        self.assertAlmostEqual(r["need_hit"], (1 + r["cost_bps"] / r["move_bps"]) / 2, places=2)
        self.assertEqual(r["base_hit"], 0.0)                 # zig-zag: last move is always wrong

    def test_no_trade_crosses_the_session(self):
        two = day([100, 100, 100]) + day([200, 200, 200], datetime(2026, 1, 6, 9, 30))
        r = next(r for r in study(two, ZERO, horizons=(1,))["rows"] if r["bucket"] == "all")
        self.assertEqual((r["n"], r["move_bps"]), (2, 0.0))

    def test_random_walk_has_no_free_edge(self):
        res = study(synthetic(days=40, seed=3), FIXED, horizons=(1, 5))
        for r in res["rows"]:
            if r["bucket"] == "all":
                self.assertAlmostEqual(r["base_hit"], 0.5, delta=0.03)
        self.assertLess(abs(res["lag1_ac"]), 0.03)

    def test_cost_sweep_does_not_depend_on_one_model(self):
        res = study(day([100] + [100 + (i % 2) for i in range(20)]), FIXED, horizons=(1,))
        (w,) = res["sweep"]
        move = res["rows"][0]["move_bps"]
        self.assertAlmostEqual(w["need_hit_at_1bps"], (1 + 1 / move) / 2, places=3)
        self.assertLess(w["need_hit_at_0.5bps"], w["need_hit_at_5bps"])

    def test_calibrated_model_from_sip_output(self):
        m = calibrated({"suggest": {"half_spread_bps": 0.1, "spread_range_frac": 0.2}})
        self.assertEqual((m.half_spread_bps, m.slippage_bps, m.spread_range_frac), (0.1, 0.25, 0.2))
        self.assertAlmostEqual(m.cost_bps(), 0.35)

    def test_buckets(self):
        self.assertEqual(bucket(datetime(2026, 1, 5, 9, 45).time()), "open_30m")
        self.assertEqual(bucket(datetime(2026, 1, 5, 15, 59).time()), "close_30m")


if __name__ == "__main__":
    unittest.main()
