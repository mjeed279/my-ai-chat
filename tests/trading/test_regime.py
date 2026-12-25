"""Regime selection finds the family that works in each state, out of sample; leverage
simulation scales return and risk as it should."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta

import numpy as np

try:
    import pandas as pd
    import catboost  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

from trading import leverage


def write_regime_days(path, days=170, seed=3):
    """Trend days (wild, a drift of 1 bps a minute) and range days (calm, strong pull back
    to the day's level), half each, at random."""
    rng = np.random.default_rng(seed)
    rows, px, d = [], 100.0, datetime(2025, 1, 2)
    n = 0
    while n < days:
        if d.weekday() < 5:
            trend = rng.random() < 0.5
            drift = rng.choice([-1.0, 1.0])
            x, level = 0.0, px
            for m in range(390):
                o = px
                if trend:
                    px *= 1 + (drift + 6.0 * rng.normal()) / 1e4
                else:
                    x = 0.9 * x + 3.0 * rng.normal()
                    px = level * (1 + x / 1e4)
                hi, lo = max(o, px) * (1 + 0.5e-4), min(o, px) * (1 - 0.5e-4)
                rows.append((d + timedelta(hours=9, minutes=30 + m), o, hi, lo, px, 10000))
            n += 1
        d += timedelta(days=1)
    pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"]).to_csv(path, index=False)


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class Regime(unittest.TestCase):
    def test_selector_uses_momentum_in_trends_and_reversal_in_ranges(self):
        from trading import regime
        with tempfile.TemporaryDirectory() as tmp:
            write_regime_days(os.path.join(tmp, "SYN.csv"))
            rows = regime.prepare(tmp, ["SYN"], 15)
            r = regime.walk_forward(rows, 15, n_trials=20)
        from trading.ml import RENT_BPS
        sel, mom, rev = r["select_any"], r["momentum"], r["reversal"]
        self.assertGreater(sel["net_bps_mean"], 0)
        self.assertGreater(sel["net_bps_mean"], mom["net_bps_mean"])
        self.assertGreater(sel["net_bps_mean"], rev["net_bps_mean"])
        by = r["family_by_regime_net_bps"]
        self.assertGreater(by["momentum"]["wild-trend"], 0)
        self.assertGreater(by["reversal"]["calm-range"], -RENT_BPS / 2)      # the planted reversal pays the spread; the borrowed shares of its short half came later
        follow, revert = {"momentum", "orb", "vwap_trend"}, {"reversal", "vwap_revert"}
        picks = {(p["regime"], p["family"]) for p in r["picks_last_12"]}
        self.assertTrue(any(reg == "wild-trend" for reg, _ in picks))
        for reg, fam in picks:
            if reg == "wild-trend":
                self.assertIn(fam, follow)
            if reg == "calm-range":
                self.assertIn(fam, revert | {None})
        self.assertEqual(set(r["daily_pnl_usd"]), set(regime.FAMILIES) | set(regime.SELECTORS))
        self.assertIn("select_t1", regime.report({"15": r, "30": r}))

    def test_regime_labels_use_training_thresholds_only(self):
        from trading import regime
        rows = pd.DataFrame({"symbol": ["A"] * 4, "rv_30": [1.0, 3.0, 5.0, 100.0], "er_60": [0.1, 0.9, 0.2, 0.8]})
        lab = regime.label(rows, rows.iloc[:3])           # medians from the first three rows: rv 3, er 0.2
        self.assertEqual(lab.tolist(), ["calm-range", "calm-trend", "wild-range", "wild-trend"])


class Leverage(unittest.TestCase):
    def test_constant_gain_compounds_and_never_draws_down(self):
        res = leverage.simulate(np.full(300, 0.001), paths=50)
        self.assertAlmostEqual(res["2x"]["annual_median"], 1.002 ** 252 - 1, places=4)
        self.assertEqual(res["4x"]["maxdd_p95"], 0.0)
        self.assertEqual(res["kelly_leverage"], 0.0)       # no variance: undefined, reported as 0

    def test_risk_grows_with_leverage_and_a_losing_series_stays_losing(self):
        rng = np.random.default_rng(0)
        r = rng.normal(-0.0002, 0.006, 500)
        res = leverage.simulate(r, paths=800)
        dd = [res[f"{L:g}x"]["maxdd_median"] for L in leverage.LEVELS]
        self.assertEqual(dd, sorted(dd))
        self.assertGreater(res["4x"]["p_dd_20"], res["1x"]["p_dd_20"])
        self.assertGreater(res["4x"]["p_down_year"], 0.5)
        self.assertEqual(res["kelly_leverage"], 0.0)       # negative mean: no leverage

    def test_kelly_for_a_positive_edge(self):
        rng = np.random.default_rng(1)
        r = rng.normal(0.0005, 0.01, 2000)
        res = leverage.simulate(r, paths=10)
        self.assertAlmostEqual(res["kelly_leverage"], r.mean() / r.var(), places=2)

    def test_from_pnl_orders_days_and_scales_by_capital(self):
        self.assertEqual(leverage.from_pnl({"2026-01-03": 30.0, "2026-01-02": -15.0}, 5000, 3).tolist(),
                         [-0.001, 0.002])


if __name__ == "__main__":
    unittest.main()
