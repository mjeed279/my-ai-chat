"""MLForecast / tsfresh study: finds a planted autocorrelation out of sample, finds nothing in
noise, and never trains on the future."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta

import numpy as np

from trading.data import synthetic

try:
    import pandas as pd
    import mlforecast  # noqa: F401
    import tsfresh  # noqa: F401
    import lightgbm  # noqa: F401
    HAVE = True
except ImportError:          # needs trading/requirements-forecast.txt (pandas < 3)
    HAVE = False


def write(path, days=200, phi=0.5, seed=2):
    rng = np.random.default_rng(seed)
    rows, px, d, n = [], 100.0, datetime(2025, 1, 2), 0
    while n < days:
        if d.weekday() < 5:
            r = 0.0
            for m in range(390):
                o = px
                r = phi * r + 3.0 * rng.normal()
                px *= 1 + r / 1e4
                rows.append((d + timedelta(hours=9, minutes=30 + m), o, max(o, px), min(o, px), px, 10000))
            n += 1
        d += timedelta(days=1)
    pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"]).to_csv(path, index=False)


@unittest.skipUnless(HAVE, "needs trading/requirements-forecast.txt")
class Forecast(unittest.TestCase):
    def run_on(self, phi, tsf=True):
        from trading import forecast
        with tempfile.TemporaryDirectory() as tmp:
            write(os.path.join(tmp, "SYN.csv"), phi=phi)
            return forecast.run(tmp, ["SYN"], n_trials=20, horizons=(1,), with_tsfresh=tsf)

    def test_planted_autocorrelation_is_found_out_of_sample(self):
        res = self.run_on(0.5)
        r = res["5"]
        for name in ("mlf_lightgbm", "mlf_ridge", "ar1", "last_move"):
            self.assertGreater(r[name]["ic"], 0.08, name)
        self.assertGreater(r["ar1"]["net_bps_mean"], 0)
        t = res["tsfresh_30"]
        self.assertTrue(t["tsfresh_selected"])
        self.assertIn("tsfresh_catboost", t)
        self.assertGreater(t["mlf_lightgbm"]["ic"], 0.05)

    def test_noise_gives_no_candidate(self):
        res = self.run_on(0.0, tsf=False)
        for name, s in res["5"].items():
            if isinstance(s, dict) and "verdict" in s:
                self.assertNotEqual(s["verdict"], "candidate_for_paper_trading", name)
                self.assertLess(abs(s["ic"]), 0.05, name)

    def test_tsfresh_rows_map_back_when_windows_are_skipped(self):
        from trading import forecast
        from trading.ml import load
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "SYN.csv")
            write(p, days=3)
            df = load(p, "SYN")
            df = df[~((df["ts"].dt.day == df["ts"].dt.day.iloc[0]) & (df["ts"].dt.hour >= 13))]   # a half day first
            b = forecast.bars5(df)
            X = forecast.tsfresh_features(df, b)
            self.assertTrue(set(X.index) <= set(b.index))
            self.assertTrue(((b.loc[X.index, "pos"] + 1) % forecast.TS_EVERY == 0).all())
            self.assertEqual(len(X), 2 * 11 + 5)    # bars 18, 24 .. 78 on a full day; 18 .. 42 on a half day (to 13:00)

    def test_features_use_only_the_past(self):
        from trading import forecast
        from trading.ml import load
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "SYN.csv")
            write(p, days=12)
            df = load(p, "SYN")
            b1 = forecast.bars5(df)
            f1 = forecast.mlforecast_features(b1)
            cut = len(df) - 400
            df2 = df.copy()
            df2.loc[cut:, ["open", "high", "low", "close"]] *= 1.1
            f2 = forecast.mlforecast_features(forecast.bars5(df2))
            stop = cut // 5 - 2
            cols = f1.attrs["features"]
            pd.testing.assert_frame_equal(f1.loc[:stop, cols].reset_index(drop=True), f2.loc[:stop, cols].reset_index(drop=True))
            t = forecast.targets(b1, 3)
            k = 30
            self.assertAlmostEqual(t[k], (b1.loc[k + 4, "open"] / b1.loc[k + 1, "open"] - 1) * 1e4)


@unittest.skipUnless(HAVE, "needs trading/requirements-forecast.txt")
class Clock(unittest.TestCase):
    """92, 139 in forecast.py. """

    def bars5(self, frame):
        from trading import forecast
        return forecast.bars5(frame)

    def frame(self, days=9, seed=1, start=date(2026, 11, 20)):
        bars = synthetic(days, seed=seed, start=start)
        d = pd.DataFrame({"ts": [b.ts for b in bars], **{k: [getattr(b, k) for b in bars] for k in ("open", "high", "low", "close", "volume")}, "symbol": "SYN"})
        return d[~((d["ts"].dt.date == date(2026, 11, 27)) & (d["ts"].dt.hour >= 13))].reset_index(drop=True)      # the half day after Thanksgiving

    def test_the_same_time_of_day_is_that_of_the_clock(self):
        from trading import forecast
        d = self.frame()
        d = d.drop(index=range(400, 460)).reset_index(drop=True)                          # and a hole of an hour
        b = self.bars5(d)
        s = forecast.same_time(b)
        y = b.pivot(index="date", columns="k", values="y")
        last = sorted(b["date"].unique())[-1]
        for k in (5, 50, 70):
            row = b.index[(b["date"] == last) & (b["k"] == k)][0]
            self.assertAlmostEqual(s[row], y.loc[y.index < last, k + 1].dropna().tail(5).mean())
        f = forecast.mlforecast_features(b)
        self.assertIn("same_time_5d", f.attrs["features"])
        self.assertFalse([c for c in f.attrs["features"] if "seasonal" in c])

    def test_a_lag_over_a_hole_is_unknown(self):
        from trading import forecast
        d = self.frame(3)
        b = self.bars5(d.drop(index=range(100, 120)))                                     # bars 20..23 are gone
        f = forecast.mlforecast_features(b).set_index("k")
        day = f[f["date"] == f["date"].min()]
        self.assertTrue(np.isnan(day.loc[24, "lag2"]) and np.isfinite(day.loc[24, "lag1"]))
        self.assertTrue(np.isfinite(day.loc[25, "lag2"]) and np.isnan(day.loc[25, "lag3"]))
        half = forecast.on_the_clock(self.bars5(self.frame()), ["lag2"])["lag2"]
        self.assertEqual((~half).sum(), 1)                                               # the morning after the half day follows its last bar

    def test_each_trade_has_the_cost_of_its_own_minutes(self):
        from trading import forecast
        d = self.frame(3)
        calm = forecast.outcomes(d, self.bars5(d), 3)
        wild = d.copy()
        wild.loc[150:, "high"] = wild.loc[150:, "high"] * 1.01
        w = forecast.outcomes(wild, self.bars5(wild), 3)
        k = 28                                                                            # decided at the close of minute 144, out at 160
        self.assertEqual(w.loc[k, "limit"], calm.loc[k, "limit"])
        self.assertGreater(w.loc[k, "cost"], calm.loc[k, "cost"] + 3)
        self.assertGreater(w.loc[60, "limit"], calm.loc[60, "limit"] + 5)


if __name__ == "__main__":
    unittest.main()
