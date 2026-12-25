"""The research tools after the audit of 2026-12-24: nothing decided with what came later, nothing
missing that passes for a number, nothing selected without evidence. Synthetic data only."""
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest import mock

try:
    import numpy as np
    import pandas as pd
    import catboost  # noqa: F401
    import scipy  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

from trading.backtest import Backtester
from trading.costs import DYNAMIC, CostModel
from trading.data import DataError, synthetic
from trading.models import Signal
from trading.research import walk_forward
from trading.risk import RiskLimits
from trading.strategy import Strategy

FREE = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)
RANGE = CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0, spread_range_frac=1.0)


def frame(bars):
    return pd.DataFrame({"ts": [b.ts for b in bars], **{k: [getattr(b, k) for b in bars] for k in ("open", "high", "low", "close", "volume")}, "symbol": "SYN"})


def trade(net, day, minute=0, hold=10, worst=None, symbol="A"):
    ts = datetime.combine(day, time(10)) + timedelta(minutes=minute)
    return {"symbol": symbol, "date": day, "ts": ts, "exit_ts": ts + timedelta(minutes=hold), "side": 1, "gross_bps": net, "net_bps": net,
            "worst_bps": min(0, net) if worst is None else worst}


DAYS = [date(2026, 1, 5) + timedelta(days=i) for i in range(400)]


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class Ml(unittest.TestCase):
    def setUp(self):
        from trading import ml
        self.ml = ml

    def load(self, edit):
        d = frame(synthetic(2)).drop(columns="symbol").rename(columns={"ts": "timestamp"})
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "SYN.csv")
            edit(d).to_csv(p, index=False)
            return self.ml.load(p, "SYN")

    def test_load_refuses_a_file_that_changed_after_it_was_recorded(self):
        import json as j

        from trading.data import DataError, fingerprint
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "A.csv")
            with open(p, "w") as f:
                f.write("timestamp,open,high,low,close,volume\n2026-01-05T09:30:00,1,1,1,1,5\n")
            with open(p + ".meta.json", "w") as f:
                j.dump({"sha256": fingerprint(p)}, f)
            self.assertEqual(len(self.ml.load(p, "A")), 1)
            with open(p, "a") as f:
                f.write("2026-01-05T09:31:00,1,1,1,1,5\n")
            with self.assertRaises(DataError):
                self.ml.load(p, "A")

    def test_load_refuses_disorder_duplicates_and_impossible_bars(self):
        self.assertEqual(len(self.load(lambda d: d)), 780)
        swap = lambda d: d.iloc[[1, 0, *range(2, len(d))]]  # noqa: E731
        bad = {"order": swap, "twice": lambda d: pd.concat([d.iloc[:5], d.iloc[4:]]), "nan": lambda d: d.assign(close=d["close"].where(d.index != 7)),
               "high": lambda d: d.assign(high=d["low"] * .99), "empty": lambda d: d.iloc[:0],
               "offset": lambda d: d.assign(timestamp=d["timestamp"].dt.tz_localize("America/New_York"))}
        for name, edit in bad.items():
            with self.subTest(name), self.assertRaises(DataError):
                self.load(edit)

    def test_the_threshold_does_not_know_the_exit(self):
        """A spread that explodes after the decision changes what is charged, not what is decided."""
        d = frame(synthetic(3, seed=1))
        t, h = 500, 15
        wild = d.copy()
        wild.loc[t + 1:, "high"] *= 1.02
        a, b = (self.ml.features(x, h) for x in (d, wild))
        self.assertEqual(self.ml.limit_bps(RANGE, a)[t], self.ml.limit_bps(RANGE, b)[t])
        self.assertGreater(self.ml.cost_bps(RANGE, b, h)[t], self.ml.cost_bps(RANGE, a, h)[t] + 50)

    def test_walk_forward_decides_on_the_limit_and_charges_the_cost(self):
        data = self.ml.features(frame(synthetic(60, seed=2)), 15)
        run = lambda limit, cost: self.ml.walk_forward(data.assign(limit_x=limit, cost_x=cost), 15, {"x": {}}, 1, min_train_months=2,  # noqa: E731
                                                       params={"iterations": 5})["x"]["model"]
        free = run(0.0, 0.0)
        self.assertGreater(free["trades"], 50)
        self.assertEqual(run(1e9, 0.0)["trades"], 0)
        dear = run(0.0, 1000.0)
        self.assertEqual(dear["trades"], free["trades"])            # the realised cost cannot stop the entry
        self.assertAlmostEqual(dear["net_bps_mean"], free["net_bps_mean"] - 1000, places=2)

    def test_size_comes_from_the_last_close(self):
        d = frame(synthetic(1))
        d.loc[101, "open"] = d.loc[101, "high"] = d.loc[100, "close"] * 2          # the next open doubles
        seen = []

        class Spy(CostModel):
            def cost_bps(self, ref_bar=None, qty=0):
                seen.append(qty)
                return 0.0
        self.ml.cost_bps(Spy(), self.ml.features(d, 5), 5)
        self.assertEqual(seen[100], int(5000 // d.loc[100, "close"]))

    def test_a_missing_minute_does_not_shift_the_clock(self):
        d = frame(synthetic(2, seed=3))
        f = self.ml.features(d, 10)
        hole = d.drop(index=[205, 206]).reset_index(drop=True)
        g = self.ml.features(hole, 10)
        row = lambda x, m: x[(x["minute"] == m) & (x["date"] == d["ts"][0].date())].iloc[0]  # noqa: E731
        self.assertAlmostEqual(row(g, 210)["ret_15"], row(f, 210)["ret_15"])              # 15 minutes, not 15 rows
        self.assertTrue(np.isnan(row(g, 210)["ret_5"]))                                   # 205 is missing: unknown
        self.assertTrue(np.isnan(row(g, 204)["target"]))                                  # no bar to enter at
        late = row(g, 194)                                                                # planned exit 205: out at 207
        self.assertEqual((late["out"], late["late"]), (207, True))
        self.assertAlmostEqual(late["target"], (d.loc[207, "open"] / d.loc[195, "open"] - 1) * 1e4)
        self.assertEqual(row(f, 194)["out"], 205)

    def test_a_feed_that_ends_early_leaves_at_the_last_price(self):
        d = frame(synthetic(1))
        f = self.ml.features(d.iloc[:200], 10)
        self.assertAlmostEqual(f.loc[195, "target"], (d.loc[199, "close"] / d.loc[196, "open"] - 1) * 1e4)
        self.assertTrue(f.loc[195, "late"])
        self.assertTrue(np.isnan(f.loc[199, "target"]))

    def test_one_session_lies_between_training_and_test(self):
        rows = pd.DataFrame({"date": np.repeat(DAYS[:10], 3)})
        self.assertEqual(self.ml.purged(rows, DAYS[6])["date"].max(), DAYS[4])
        self.assertTrue(self.ml.purged(rows, DAYS[1]).empty)
        got = []
        import catboost
        data = self.ml.features(frame(synthetic(70, seed=2)), 15).assign(limit_x=0.0, cost_x=0.0)
        whole = {}

        class Fake:
            def __init__(self, **_):
                pass

            def fit(self, X, y):
                whole["train"] = data.loc[X.index, "date"].max()

            def predict(self, X):
                got.append((whole["train"], data.loc[X.index, "date"].min()))
                return np.zeros(len(X))

            def get_feature_importance(self):
                return [0] * len(self_ml.FEATURES)
        self_ml = self.ml
        with mock.patch.object(catboost, "CatBoostRegressor", Fake):
            self.ml.walk_forward(data, 15, {"x": {}}, 1, min_train_months=2, refit_months=1)
        days = sorted(data["date"].unique())
        self.assertTrue(got)
        for last, first in got:
            self.assertEqual(days.index(first) - days.index(last), 2)

    def test_t_counts_days_not_trades(self):
        rng = np.random.default_rng(0)
        level = np.repeat(rng.normal(size=60), 50)                                        # 50 copies of one daily draw
        x = level + 0.01 * rng.normal(size=3000) + 0.25
        t, p = self.ml.day_t(x, np.repeat(DAYS[:60], 50))
        naive = x.mean() / (x.std(ddof=1) / 3000 ** .5)
        self.assertGreater(naive, 7)
        self.assertLess(abs(t), naive / 4)
        s = self.ml.summarize([trade(v, d, i * 11 % 300) for i, (v, d) in enumerate(zip(x, np.repeat(DAYS[:60], 50)))], DAYS[:60], 1)
        self.assertEqual(s["t_stat"], round(t, 2))
        self.assertTrue(np.isnan(self.ml.day_t([1.0, 2.0], DAYS[:2])[0]))
        with self.assertRaises(ValueError):
            self.ml.day_t([1.0, float("nan"), 2.0], DAYS[:3])

    def test_wrong_significance_of_correlated_days_is_rare(self):
        rng = np.random.default_rng(1)
        hits = 0
        for _ in range(400):
            e = rng.normal(size=250)
            hits += self.ml.day_t(e[1:] + 0.5 * e[:-1], DAYS[:249])[0] > 1.645
        self.assertLess(hits / 400, 0.09)                                                 # 5 % wanted; independent t gives 11 %

    def test_a_missing_result_is_refused(self):
        with self.assertRaises(ValueError):
            self.ml.summarize([trade(1.0, DAYS[0]), trade(float("nan"), DAYS[1]), trade(1.0, DAYS[2])], DAYS[:3], 1)

    def test_loss_limits(self):
        lose = [trade(-150, DAYS[0], 20 * i) for i in range(5)]                           # 5,000 of 20,000: -0.375 % each, limit 1 %
        kept, halted = self.ml.limited(lose + [trade(10, DAYS[1])])
        self.assertEqual((len(kept), halted), (4, None))                                  # three losses reach 1.1 %: shut for the day
        kept, halted = self.ml.limited([trade(-390, d) for d in DAYS[:20]])
        self.assertEqual((len(kept), halted), (6, str(DAYS[5])))                          # 5 % below the peak: never again
        same = [trade(-500, DAYS[0], 0, symbol=s) for s in "ABC"]
        self.assertEqual(len(self.ml.limited(same)[0]), 3)                                # open together: none knew of the others' loss

    def test_a_candidate_must_survive_the_loss_limits(self):
        rng = np.random.default_rng(0)
        good = [trade(v, d) for d, v in zip(DAYS, 60 + 20 * rng.normal(size=400))]
        fine = {k: good for k in self.ml.LIQUIDITY}
        self.assertEqual(self.ml.summarize(good, DAYS, 1, fine)["verdict"], "candidate_for_paper_trading")
        crash = [trade(-450, d) for d in DAYS[:5]] + good[5:]
        s = self.ml.summarize(crash, DAYS, 1)
        self.assertEqual((s["verdict"], s["with_loss_limits"]["halted_on"]), ("stopped_by_loss_limits", str(DAYS[4])))

    def test_lowest_point_of_a_day(self):
        a, b = trade(20, DAYS[0], 0, worst=-30), trade(10, DAYS[0], 5, worst=-40, symbol="B")
        late = trade(-15, DAYS[0], 60, worst=-90)
        self.assertAlmostEqual(self.ml.day_lows([a, b], DAYS[:2])[DAYS[0]], -35.0)         # both at their worst together
        self.assertAlmostEqual(self.ml.day_lows([a, b, late], DAYS[:2])[DAYS[0]], -35.0)   # +30 made before, -90 since
        self.assertEqual(self.ml.day_lows([], DAYS[:1]), {DAYS[0]: 0.0})
        d = frame(synthetic(1))
        f = self.ml.features(d, 5).assign(cost=1.0)
        t = self.ml.simulate(f.iloc[50:51], pd.Series(1, index=[50]), 5)[0]
        self.assertAlmostEqual(t["worst_bps"], min((d.loc[51:55, "low"].min() / d.loc[51, "open"] - 1) * 1e4 - 1, t["net_bps"], 0))

    def test_missing_is_flagged_infinite_is_refused(self):
        nan = float("nan")
        A, B, bad = self.ml.standardised(np.array([[1.0, 5], [3, nan], [2, 7]]), np.array([[2.0, nan], [nan, 5]]))
        self.assertEqual(A[:, 2].tolist(), [0, 1, 0])
        self.assertEqual((B[0, 1], B[0, 2]), (0.0, 1.0))
        self.assertEqual(bad.tolist(), [False, True])                                     # column 0 was never missing in training
        with self.assertRaises(DataError):
            self.ml.standardised(np.array([[np.inf], [1]]), np.array([[1.0]]))

    def test_correlation_with_a_constant_is_undefined_and_counted(self):
        self.assertTrue(np.isnan(self.ml.corr([1, 1, 1, 1], [1, 2, 3, 4])))
        self.assertEqual(self.ml.mean_ic([0.1, float("nan"), float("nan")]), (0.1, 2))
        self.assertEqual(self.ml.mean_ic([float("nan")]), (None, 1))


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class Flow(unittest.TestCase):
    def setUp(self):
        from trading import flow
        self.flow = flow

    def rows(self, days=30, start=date(2026, 1, 1), **over):
        from trading import flow
        rng = np.random.default_rng(3)
        out = []
        for i in range(days):
            for sym in ("A", "B"):
                n = 75
                f = {c: rng.normal(size=n) for c in flow.FLOW + [c for c in flow.BARS if c != "minute"]}
                step = rng.normal(0, 3e-4, n) + 6e-4 * np.concatenate([[0], f["ofi_60"][:-1]])       # the next move follows ofi_60
                f.update(spread_bps=np.full(n, .3), mid=100 * np.exp(np.cumsum(step)), minute=np.arange(15, 390, 5))
                out.append(pd.DataFrame({"symbol": sym, "date": (start + timedelta(days=i)).isoformat(), "touch_size": 60.0, "lr_tick_agree": .8, **f, **over}))
        return pd.concat(out, ignore_index=True)

    def load(self, d):
        with tempfile.TemporaryDirectory() as tmp:
            d.to_csv(os.path.join(tmp, "x.csv"), index=False)
            return self.flow.load_dir(tmp)

    def test_quote_sizes_become_shares(self):
        f = self.flow
        self.assertEqual([f.size_unit(date(2025, 10, 31)), f.size_unit(date(2025, 11, 3))], [100.0, 1.0])
        tape = lambda day: (lambda url, h: tapes[day](url, h))  # noqa: E731
        from tests.trading.test_flow import FakeTape
        size = {}
        for day in (date(2025, 10, 31), date(2025, 11, 3)):
            tapes = {day: FakeTape(day)}
            size[day] = f.symbol_day("QQQ", day, f.Client("PKTEST", "s", getter=tape(day), sleep=lambda s: None))[0]
        a, b = size.values()
        self.assertEqual((a["touch_size"], b["touch_size"]), (25000.0, 250.0))            # 300 and 200 round lots, then shares
        for k in ("ofi_60", "depth_imb", "micro_dev_bps"):
            self.assertAlmostEqual(a[k], b[k], places=9)

    def test_old_files_are_converted_once(self):
        old = self.rows(1, date(2025, 10, 31))
        self.assertEqual(self.load(old)["touch_size"].unique().tolist(), [6000.0])
        self.assertEqual(self.load(old.assign(sizes="shares"))["touch_size"].unique().tolist(), [60.0])
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(DataError):
            self.flow.load_dir(tmp)
        with self.assertRaises(DataError):
            self.load(pd.concat([old, old]))

    def test_an_old_quote_is_no_price(self):
        q = {"t": np.array([0, 10**9]), "bid": np.array([10., 10.]), "ask": np.array([10.02, 10.02]), "bs": np.array([1., 1.]), "as": np.array([1., 1.])}
        self.assertEqual(self.flow.touch(q, 7 * 10**9), {})
        self.assertTrue(self.flow.touch(q, 5 * 10**9))
        imb, _, n = self.flow.lee_ready(np.array([2, 9]) * 10**9, np.array([10.02, 10.0]), np.array([1., 1.]), q)
        self.assertEqual((imb, n), (1.0, 1))                                              # the later trade has no quote to be judged by

    def test_nothing_traded_is_unknown_not_balanced(self):
        f = self.flow
        self.assertTrue(np.isnan(f._share(np.zeros(5), np.zeros(5), 0, 5)))
        empty = {k: np.zeros(0) for k in ("t", "bid", "ask", "bs", "as")}
        self.assertTrue(np.isnan(f.ofi(empty)) and np.isnan(f.lee_ready(np.zeros(0), np.zeros(0), np.zeros(0), empty)[0]))
        d = self.rows(1)
        d.loc[d["symbol"] == "A", "ofi_60"] = np.nan
        x = f.add_targets_and_cross(self.load(d))
        self.assertTrue(x.loc[x["symbol"] == "A", "x_ofi_60"].notna().all())              # the other symbol was measured
        self.assertTrue(x.loc[x["symbol"] == "B", "x_ofi_60"].isna().all())

    def test_the_decision_does_not_know_the_exit_spread(self):
        """Exits of the test days get a spread of 1,000 bps: the same trades are entered, and lose it."""
        f = self.flow
        d = f.add_targets_and_cross(self.load(self.rows(25, touch_size=6000.0, depth_imb=0.0)), (5,))       # one fold: no altered day is ever trained on
        dear = d.copy()
        late = dear["date"] >= sorted(d["date"].unique())[20]
        dear.loc[late, "exit_half_5"] = 1000.0
        a, b = (f.walk_forward(x, 5, 1, params={"iterations": 20}) for x in (d, dear))
        for m in ("catboost_flow", "ridge_flow", "rule_ofi"):
            x, y = a[m]["slip_0.25"], b[m]["slip_0.25"]
            self.assertEqual(x["trades"], y["trades"], m)
            self.assertGreater(x["trades"], 0, m)
            self.assertAlmostEqual(x["net_bps"] - y["net_bps"], 1000 - .15, places=2)

    def test_an_exit_without_a_quote_waits_or_is_counted(self):
        f = self.flow
        d = self.rows(1)
        d = d[(d["symbol"] == "A") & ~d["minute"].isin([25, 30]) & (d["minute"] <= 100)]
        x = f.add_targets_and_cross(self.load(d), (5,)).set_index("minute")
        self.assertTrue(np.isnan(x.loc[20, "move_5"]))
        self.assertEqual(x.loc[20, "exit_min_5"], 35)
        self.assertAlmostEqual(x.loc[20, "exit_move_5"], (x.loc[35, "mid"] / x.loc[20, "mid"] - 1) * 1e4)
        trades, lost = f._trade(x.reset_index(), np.ones(len(x), int), 5, 0.0)
        self.assertEqual(lost, 1)                                                         # entered at 100, never quoted again
        self.assertEqual(f._summary(trades, lost, [trades[0]["date"]], 1)["exits_without_quote"], 1)

    def test_orders_larger_than_the_touch_are_reported(self):
        f = self.flow
        for size, share in ((60.0, 0.0), (20.0, 1.0)):
            x = f.add_targets_and_cross(self.load(self.rows(1).assign(touch_size=size, depth_imb=0.0)), (5,))
            trades, lost = f._trade(x, np.ones(len(x), int), 5, 0.0)
            self.assertAlmostEqual(f._summary(trades, lost, sorted(x["date"].unique()), 1)["beyond_touch"], share, delta=.35 if share else 0)

    def test_a_constant_measure_is_reported_as_undefined(self):
        f = self.flow
        x = f.add_targets_and_cross(self.load(self.rows(24, imb_5=0.5)), (5,))
        r = f.walk_forward(x, 5, 1, params={"iterations": 5})["rule_imb5"]
        self.assertEqual((r["ic_mean"], r["ic_undefined"]), (None, 1))
        d = f.describe(x)
        self.assertNotIn("imb_5", d)
        x.loc[x["date"] == x["date"].min(), "ofi_60"] = 1.0
        self.assertEqual(f.describe(x)["ofi_60"]["days_undefined"], 1)


class Warm(Strategy):
    """Buys at 10:00 when it has seen ``need`` sessions; ``seen`` proves the warm-up."""
    log: list = []

    def __init__(self, need=3, stop=0.9):
        self.need, self.stop, self.days = need, stop, 0

    def on_day(self, day):
        self.days += 1

    def on_bar(self, bar, position):
        if bar.ts.time() == time(10) and position is None and self.days > self.need:
            Warm.log.append((bar.ts.date(), self.days))
            return [Signal(bar.symbol, 1, stop=bar.close * self.stop)]
        return []


class WalkForward(unittest.TestCase):
    def run_it(self, bars, train=12, test=4, **kw):
        Warm.log = []
        kw = {"strategy_factory": Warm, "grid": {"need": [3]}, "costs": FREE, "limits": RiskLimits(entry_start=time(9, 35)), **kw}
        return walk_forward(bars, train, test, **kw)

    def test_no_configuration_without_enough_trades(self):
        bars = synthetic(20, seed=1)
        r = self.run_it(bars, grid={"need": [3, 4]})                                      # 8-9 trades in 12 days: below 10
        self.assertTrue(r["folds"])
        for f in r["folds"]:
            self.assertEqual((f["params"], f["oos_trades"], f["oos_return"]), (None, 0, 0.0))
        self.assertEqual((r["folds_without_choice"], r["out_of_sample"]["trades"], r["out_of_sample"]["days"]), (2, 0, 8))

    def test_the_strategy_is_warm_and_does_not_trade_before_the_test(self):
        bars = synthetic(24, seed=1)
        r = self.run_it(bars, train=16, warmup=5)
        first = r["folds"][0]["test_from"]
        self.assertEqual([f["oos_trades"] for f in r["folds"]], [4, 4])                   # from the first day on; a cold start loses three
        self.assertEqual(r["out_of_sample"]["days"], 8)
        self.assertIn((date.fromisoformat(first), 6), Warm.log)
        cold = self.run_it(bars, train=16, warmup=0)
        self.assertEqual([f["oos_trades"] for f in cold["folds"]], [1, 1])

    def test_the_drawdown_halt_lasts_into_the_next_fold(self):
        up = synthetic(20, seed=1, drift=0.03)
        bars = up + synthetic(16, seed=2, drift=-0.03, start=up[-1].ts.date() + timedelta(days=1), price=up[-1].close)
        lim = RiskLimits(max_drawdown_frac=0.02, max_daily_loss_frac=0.5, risk_per_trade=0.5)
        r = self.run_it(bars, limits=lim, train=20, warmup=5)
        n = [f["oos_trades"] for f in r["folds"]]
        self.assertTrue(r["halted"])
        self.assertGreater(n[0], 0)
        self.assertIsNotNone(r["folds"][1]["params"])                                     # it had a configuration; a new account would trade it
        self.assertEqual(n[1:], [0, 0, 0])
        self.assertGreater(r["out_of_sample"]["max_drawdown"], 0.02)
        self.assertLess(r["out_of_sample"]["max_drawdown"], 0.03)

    def test_folds_are_one_run_of_the_engine(self):
        bars = synthetic(28, seed=5)
        r = self.run_it(bars, train=16, warmup=16, costs=DYNAMIC)
        days = sorted({b.ts.date() for b in bars})

        class From(Warm):
            def on_bar(self, bar, position):
                return super().on_bar(bar, position) if bar.ts.date() >= days[16] else []
        whole = Backtester(From(3), RiskLimits(), DYNAMIC, 100_000.0).run(bars)
        self.assertEqual(r["out_of_sample"]["trades"], len(whole.trades))
        self.assertAlmostEqual(r["out_of_sample"]["total_return"], whole.equity_curve[-1][1] / 1e5 - 1)


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class Statistics(unittest.TestCase):
    def test_nan_never_helps_significance(self):
        from trading import opportunity as O
        rng = np.random.default_rng(0)
        null = rng.normal(size=(1000, 1))
        obs = np.array([0.6])
        self.assertGreater(O.step_down(obs, null)[0], .2)
        half = null.copy()
        half[::2] = np.nan
        for o, n in ((obs, half), (np.array([np.nan]), null), (obs, null[:0])):
            with self.assertRaises(ValueError):
                O.step_down(o, n)
        with self.assertRaises(ValueError):
            O.slope_t([1, 2, np.nan, 4], [1, 2, 3, 4])
        days = {d: 1e5 for d in DAYS[:50]}
        with self.assertRaises(ValueError):
            O.joint({"x": {d: float("nan") for d in days}}, days, 5, 20, 1)

    def test_a_constant_feature_is_no_evidence(self):
        from trading import opportunity as O
        rng = np.random.default_rng(0)
        X = rng.normal(size=(300, 5))
        X[:, 3] = 0.01
        r = O.explore(X, rng.normal(size=300), np.repeat([2016, 2017, 2018], 100), [2018], shifts=50, models=())
        self.assertEqual((r["gap"]["z"], r["gap"]["p_adjusted"]), (0.0, 1.0))

    def test_size_weights_know_only_the_past(self):
        from trading import opportunity as O
        rows = [SimpleNamespace(trade=SimpleNamespace(entry_ts=datetime.combine(d, time(10)), net_pnl=100.0)) for d in DAYS[:40]]
        score = np.random.default_rng(0).normal(size=40)
        later = score.copy()
        later[20:] = 9.0
        a, b = (O.sized(rows, s, (-.4, .4), 1.0) for s in (score, later))
        self.assertEqual([a[d] for d in DAYS[:20]], [b[d] for d in DAYS[:20]])
        self.assertNotEqual([a[d] for d in DAYS[20:40]], [b[d] for d in DAYS[20:40]])
        score[5] = np.nan
        self.assertEqual(O.sized(rows, score, (-.4, .4), 1.0)[DAYS[5]], 0.0)               # not measured: ordinary size

    def test_an_unmeasured_feature_is_missing(self):
        from trading import batch1b as B
        from trading import opportunity as O
        from tests.trading.test_batch1b import group
        bars = synthetic(60, symbol="QQQ", seed=5, start=date(2019, 1, 7), daily_vol=.02)
        _, cfg, _ = B.config("phase1")
        # One known volume a day: without any the strategy enters nothing (note 124).
        silent = [SimpleNamespace(**{**b.__dict__, "volume": b.volume if b.ts.time() == time(9, 30) else float("nan")}) for b in bars]
        rows, *_ = O.base_run(group(silent), cfg)
        self.assertTrue(rows)
        self.assertTrue(all(np.isnan(r.x[0]) for r in rows))
        self.assertTrue(np.isnan(O.fit_predict("ridge", np.ones((4, 2)) * [[1], [2], [3], [5]], np.arange(4.0), np.array([[1.0, np.nan]]))[0]))

    def test_rank_correlation_of_a_constant(self):
        from trading import ic_null as N
        y = np.arange(50.0)
        self.assertTrue(np.isnan(N.rank_ic(np.ones(50), y)))                              # ranking ties by position gave 1.0
        self.assertAlmostEqual(N.rank_ic([1, 1, 2, 2], [1, 2, 3, 4]), 4 / 20 ** .5)
        for call in (lambda: N.rank_ic([1, np.nan], [1, 2]), lambda: N.interval(np.array([.1, np.nan]), 5)):
            with self.assertRaises(ValueError):
                call()

    def test_expected_shortfall_refuses_missing_days(self):
        from trading.skill import expected_shortfall
        with self.assertRaises(ValueError):
            expected_shortfall(np.array([-.1, np.nan, .1]))


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class RegimeAndForecast(unittest.TestCase):
    def regime_rows(self, mean, days=230, seed=0):
        """Decisions with only one family active (orb), earning ``mean`` a trade; one draw per day."""
        rng = np.random.default_rng(seed)
        rows = []
        for d in (date(2025, 1, 1) + timedelta(days=i) for i in range(days)):
            level = rng.normal(mean, 20)
            for m in range(60, 330, 5):
                rows.append({"symbol": "A", "date": d, "minute": m, "pos": m, "ts": datetime.combine(d, time(9, 30)) + timedelta(minutes=m), "target": level,
                             "cost": 0.0, "rv_30": 1.0, "er_60": .1, "ret_30": 0.0, "ret_15": 0.0, "vwap_dist": 0.0, "close": 2.0, "or_high": 1.0, "or_low": .5})
        d = pd.DataFrame(rows)
        return d.assign(month=pd.to_datetime(d["date"]).dt.to_period("M"))

    def test_a_family_must_be_proven_before_it_is_chosen(self):
        from trading import regime
        picked = []
        for seed in range(6):                                                             # no edge: 54 decisions a day repeat one draw
            r = regime.walk_forward(self.regime_rows(0.0, seed=seed), 15, 1)
            picked += [p["proven"] for p in r["picks_last_12"]]
        self.assertLessEqual(sum(p is not None for p in picked), 1)
        r = regime.walk_forward(self.regime_rows(15.0), 15, 1)
        self.assertEqual({p["proven"] for p in r["picks_last_12"]}, {"orb"})
        self.assertGreater(r["select_t1"]["trades"], 0)
        self.assertEqual(r["select_any"]["verdict"], "insufficient_evidence" if r["select_any"]["trades"] < 100 else "selection_without_proof")

    def test_an_unmeasured_state_is_not_calm(self):
        from trading import regime
        rows = pd.DataFrame({"symbol": ["A"] * 3, "rv_30": [1.0, np.nan, 3.0], "er_60": [.1, .2, np.nan]})
        self.assertEqual(regime.label(rows, rows).tolist(), ["calm-range", "unknown", "unknown"])

    def test_no_data_is_said_not_raised(self):
        from trading import forecast, regime
        self.assertEqual(regime.walk_forward(self.regime_rows(0.0, days=20), 15, 1)["verdict"], "insufficient_evidence")
        self.assertIn("insufficient", regime.report({"15": {"verdict": "insufficient_evidence"}, "30": {"verdict": "insufficient_evidence"}}))
        rows = self.regime_rows(0.0, days=20)
        self.assertEqual(forecast.select_on_first_block(rows, ["rv_30"]), [])
        self.assertEqual(forecast.walk_forward(rows, ["rv_30"], 1, {}, 1)["verdict"], "insufficient_evidence")
        with self.assertRaises(DataError):
            forecast.bars5(frame([]))

    def test_forecast_refuses_infinite_values_and_does_not_trade_blind(self):
        from trading import forecast
        rows = self.regime_rows(5.0).assign(out=lambda d: d["pos"] + 5)
        blind = {"nan": lambda tr, y, te: np.full(len(te), np.nan), "flat": lambda tr, y, te: np.full(len(te), 9.0)}
        r = forecast.walk_forward(rows, ["rv_30"], 1, blind, 1, min_train_months=3)
        self.assertEqual((r["nan"]["trades"], r["nan"]["ic"], r["flat"]["ic"]), (0, None, None))
        self.assertGreater(r["flat"]["trades"], 0)
        self.assertEqual(r["flat"]["ic_undefined"], 2)                                     # both folds
        rows.loc[3, "rv_30"] = np.inf
        with self.assertRaises(DataError):
            forecast.walk_forward(rows, ["rv_30"], 1, blind, 1, min_train_months=3)

    def test_five_minute_bars_keep_their_place_over_a_hole(self):
        from trading import forecast
        d = frame(synthetic(1))
        whole, hole = forecast.bars5(d), forecast.bars5(d.drop(index=range(100, 107)))
        self.assertEqual(sorted(set(whole["pos"]) - set(hole["pos"])), [20])
        a, b = whole.set_index("pos"), hole.set_index("pos")
        self.assertEqual(a.loc[30, "open"], b.loc[30, "open"])
        t = forecast.targets(hole, 3)
        self.assertAlmostEqual(t[hole.index[hole["pos"] == 40][0]], (a.loc[44, "open"] / a.loc[41, "open"] - 1) * 1e4)


@unittest.skipUnless(HAVE, "needs trading/requirements-ml.txt")
class LeverageRisk(unittest.TestCase):
    def test_the_low_of_the_day_counts(self):
        from trading.leverage import simulate
        r = np.full(300, 0.001)
        a, b = simulate(r, paths=20), simulate(r, paths=20, daily_low=np.full(300, -0.03))
        self.assertEqual((a["intraday"], b["intraday"]), (False, True))
        self.assertEqual(a["2x"]["maxdd_median"], 0.0)                                     # 2x: at 4x such a low is a forced sale (test_limits)
        self.assertAlmostEqual(b["2x"]["maxdd_median"], 0.06, places=4)
        self.assertEqual(a["2x"]["annual_median"], b["2x"]["annual_median"])
        c = simulate(r, paths=20, daily_low=np.full(300, -0.25))["4x"]                     # empty before the close came back
        self.assertEqual((c["p_ruin"], c["maxdd_median"], c["annual_median"]), (1.0, 1.0, -1.0))
        for bad in (dict(daily_ret=np.array([])), dict(daily_ret=np.array([.1, np.nan])), dict(daily_ret=r, daily_low=r)):
            with self.assertRaises(ValueError):
                simulate(**bad)

    def test_regime_hands_the_lows_to_the_leverage_table(self):
        from trading import leverage, regime
        rows = RegimeAndForecast.regime_rows(self, 5.0)
        r = regime.walk_forward(rows.assign(low_move=-50.0, high_move=60.0), 15, 1)
        pnl, low = (leverage.from_pnl(r[k]["orb"], 5000, 1) for k in ("daily_pnl_usd", "daily_low_usd"))
        self.assertTrue((low <= np.minimum(pnl, 0)).all())
        self.assertLessEqual(low.max(), -.005 + 1e-9)
        self.assertTrue(leverage.simulate(pnl, paths=10, daily_low=low)["intraday"])

    def test_liquidation_in_a_thin_book_and_past_zero(self):
        from trading import leverage40 as V
        from tests.trading.test_leverage40 import path
        p = path([0, .001, .002], [0, -.03, .001], stop=.5)
        self.assertEqual(V.outcome(p, .0125), (-.0125 - V.LIQ_SLIP, "liquidated"))
        self.assertEqual(V.outcome(p, .0125, thin=True), (-.03 - V.LIQ_SLIP, "liquidated"))
        self.assertEqual(V.outcome(path([0, 0], [0, -.03], stop=.01), None, thin=True), (-.03, "stop"))
        jump = [[path([0, -.10], stop=.5)]]                                               # over the liquidation level between two bars
        x, n = V.session_returns(jump, lambda q: V.portfolio(q, 20, "hypothetical"))
        self.assertEqual((x[0], n["liquidated"], n["below_zero"]), (-1.0, 1, 1))
        x, n = V.session_returns([[path([0, -.15], stop=.5)]], lambda q: V.portfolio(q, 3, "broker"))
        self.assertEqual((n["liquidated"], n["below_zero"]), (1, 0))
        self.assertAlmostEqual(x[0], -3 * (.15 + V.LIQ_SLIP))
        rng = np.random.default_rng(0)
        ses = [[path([0, r], [0, min(r, 0) - .002], stop=.003)] for r in rng.normal(0, .004, 60)]
        f = V.study(ses, 0.0, draws=20)["portfolio"]["10"]["hypothetical"]
        self.assertLess(f["thin_book"]["annual_return"], f["full"]["annual_return"])

    def test_missed_trades_use_many_draws_and_match_a_full_replay(self):
        from trading import batch1b as B
        from trading import opportunity as O
        from trading import sizing as S
        from tests.trading.test_batch1b import group
        good = group(synthetic(90, symbol="QQQ", seed=5, start=date(2019, 1, 7), daily_vol=.02))
        _, cfg, _ = B.config("phase1")
        rows, _, eq = O.base_run(good, cfg)
        days = sorted(eq)
        book = S.Book(rows, good, days, cfg)
        order = {d: [i for i, r in enumerate(rows) if r.trade.entry_ts.date() == d] for d in days}
        got = S.missed(book, order, 4.0, days, np.random.default_rng(1), draws=30)
        rng = np.random.default_rng(1)
        slow = [S.summary(book.history(4.0, skip={d: rng.random(len(v)) < .2 for d, v in order.items()}), days)["annual_return"] for _ in range(30)]
        self.assertAlmostEqual(got["20pct_at_random_median"], float(np.median(slow)), delta=2e-3)
        self.assertAlmostEqual(got["20pct_at_random_worst"], min(slow), delta=2e-3)
        self.assertGreaterEqual(S.MISSED_DRAWS, 500)
        self.assertGreater(got["median_standard_error"], 0)


if __name__ == "__main__":
    unittest.main()
