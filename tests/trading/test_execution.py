import unittest
from datetime import datetime, timedelta

from trading.data import synthetic
from trading.execution import study, trade_one
from trading.models import Bar

T0 = datetime(2026, 1, 5, 9, 30)


def bars(rows):
    """rows: (open, high, low, close)."""
    return [Bar("X", T0 + timedelta(minutes=i), o, h, l, c, 1000) for i, (o, h, l, c) in enumerate(rows)]


FLAT = [(100, 100, 100, 100)] * 10


class Execution(unittest.TestCase):
    def test_market_on_a_flat_price_pays_both_sides(self):
        r = trade_one(bars(FLAT), 0, 1, "market", 3, hs=1.0, slip=0.5, window=1)
        self.assertAlmostEqual(r, ((100 * (1 - 1.5e-4)) / (100 * (1 + 1.5e-4)) - 1) * 1e4, places=6)

    def test_passive_fills_only_on_a_trade_through_and_earns_the_spread(self):
        s = bars([(100, 100, 100, 100), (100, 100, 99.995, 100), (100, 100, 99.98, 100)] + FLAT)
        limit = 100 * (1 - 1e-4)                         # bid, hs = 1 bps
        self.assertIsNone(trade_one(s, 0, 1, "passive", 3, 1.0, 0.0, window=1))   # 99.995 > bid: no fill
        r = trade_one(s, 0, 1, "passive", 3, 1.0, 0.0, window=2)                 # 99.98 < bid: filled
        self.assertAlmostEqual(r, ((100 * (1 - 1e-4)) / limit - 1) * 1e4, places=6)
        self.assertAlmostEqual(r, 0.0, places=6)          # earned the half-spread, paid it on the exit

    def test_marketable_limit_misses_a_gap_it_never_trades_back_to(self):
        s = bars([(100, 100, 100, 100), (100.5, 100.6, 100.4, 100.5)] + FLAT)
        self.assertIsNone(trade_one(s, 0, 1, "marketable", 3, 1.0, 0.0, 1))
        self.assertIsNotNone(trade_one(s, 0, 1, "market", 3, 1.0, 0.0, 1))

    def test_same_decisions_for_every_order_type(self):
        rows = study(synthetic(days=5, seed=2), hs=0.2, horizons=(5,), windows=(1, 3))
        self.assertEqual(len({r["decisions"] for r in rows}), 1)

    def test_random_walk_market_cost_and_passive_fill_rate(self):
        rows = {(r["order"], r["window_min"]): r for r in study(synthetic(days=60, seed=5), hs=0.5, horizons=(5,))}
        mkt = rows[("market", None)]
        self.assertEqual(mkt["fill_rate"], 1.0)
        self.assertAlmostEqual(mkt["net_bps_per_decision"], -2 * (0.5 + 0.25), delta=0.3)
        p1, p5 = rows[("passive", 1)], rows[("passive", 5)]
        self.assertLess(p1["fill_rate"], p5["fill_rate"])
        self.assertLess(p5["fill_rate"], 1.0)
        # No comparison of passive with market here: synthetic bars move in ~3 bps steps, so a
        # trade-through overshoots the limit by about a step. Real bars overshoot by a tick.

    def test_trade_through_overshoot_is_charged_to_the_passive_fill(self):
        # bid 99.99 (hs 1 bps); the bar trades through to 99.9 and closes there; flat after
        s = bars([(100, 100, 100, 100), (100, 100, 99.9, 99.9)] + [(99.9, 99.9, 99.9, 99.9)] * 8)
        r = trade_one(s, 0, 1, "passive", 2, 1.0, 0.0, window=1)
        self.assertAlmostEqual(r, ((99.9 * (1 - 1e-4)) / (100 * (1 - 1e-4)) - 1) * 1e4, places=6)
        self.assertLess(r, -9.0)                         # bought at the bid while the price fell 10 bps


if __name__ == "__main__":
    unittest.main()
