"""ML baseline: no look-ahead, exact target and costs, non-overlapping trades, and no
edge found on a random walk."""
import math
import unittest

try:
    import numpy as np
    import pandas as pd
    import catboost  # noqa: F401
    HAVE = True
except ImportError:          # the unit job installs trading/requirements-ml.txt
    HAVE = False

from trading.costs import DYNAMIC
from trading.data import synthetic
from trading.models import Bar


def frame(bars, symbol="SYN"):
    return pd.DataFrame({"ts": [b.ts for b in bars], "open": [b.open for b in bars], "high": [b.high for b in bars],
                         "low": [b.low for b in bars], "close": [b.close for b in bars],
                         "volume": [b.volume for b in bars], "symbol": symbol})


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class ML(unittest.TestCase):
    def setUp(self):
        from trading import ml
        self.ml = ml
        self.df = frame(synthetic(days=30, seed=4))

    def test_features_never_see_the_future(self):
        h = 15
        f1 = self.ml.features(self.df, h)
        cut = 30 * 390 - 200
        changed = self.df.copy()
        changed.loc[cut:, ["open", "high", "low", "close"]] *= 1.05
        changed.loc[cut:, "volume"] *= 3
        f2 = self.ml.features(changed, h)
        cols = [c for c in self.ml.FEATURES if c != "symbol"]
        pd.testing.assert_frame_equal(f1.loc[:cut - 1, cols], f2.loc[:cut - 1, cols])

    def test_target_is_next_open_to_open_inside_the_session(self):
        h = 5
        f = self.ml.features(self.df, h)
        t = 100
        self.assertAlmostEqual(f.loc[t, "target"], (self.df.loc[t + 1 + h, "open"] / self.df.loc[t + 1, "open"] - 1) * 1e4)
        last = f.groupby("date").tail(h + 1)
        self.assertTrue(last["target"].isna().all())

    def test_vectorised_cost_matches_the_cost_model(self):
        h = 10
        f = self.ml.features(self.df, h)
        c = self.ml.cost_bps(DYNAMIC, f, h)
        t = 1000
        bar = lambda i: Bar("SYN", self.df.ts[i], *self.df.loc[i, ["open", "high", "low", "close", "volume"]].tolist())
        qty = math.floor(5000 / self.df.loc[t + 1, "open"])
        px = self.df.loc[t + 1 + h, "open"]
        want = DYNAMIC.cost_bps(bar(t), qty) + DYNAMIC.cost_bps(bar(t + h), qty) + DYNAMIC.on(self.df.ts[t].date()).fees(-1, qty, px) / (qty * px) * 1e4
        self.assertAlmostEqual(c[t], want, places=6)

    def test_one_position_at_a_time(self):
        h = 5
        f = self.ml.features(self.df, h)
        rows = f[self.ml.decision_rows(f)].assign(cost=0.0)
        trades = self.ml.simulate(rows, pd.Series(1, index=rows.index), h)
        day = [t for t in trades if t["date"] == trades[0]["date"]]
        gaps = {(b["ts"] - a["ts"]).total_seconds() / 60 for a, b in zip(day, day[1:])}
        self.assertEqual(gaps, {h + 1})

    def test_random_walk_gives_no_candidate(self):
        df = frame(synthetic(days=170, seed=7))
        models = {"dynamic": {"SYN": DYNAMIC}}
        data = self.ml.features(df, 15)
        data["cost_dynamic"] = self.ml.cost_bps(DYNAMIC, data, 15)      # charged; the entry threshold is limit_*, known at the decision
        data["limit_dynamic"] = self.ml.limit_bps(DYNAMIC, data)
        res = self.ml.walk_forward(data, 15, models, n_trials=84, min_train_months=4, refit_months=2,
                                   params={"iterations": 30})
        m = res["dynamic"]["model"]
        self.assertNotEqual(m["verdict"], "candidate_for_paper_trading")
        months = pd.to_datetime(data["date"]).dt.to_period("M").unique()
        self.assertEqual(res["test_from"], str(sorted(months)[4]))  # never tested on training months


if __name__ == "__main__":
    unittest.main()
