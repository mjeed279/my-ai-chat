import copy
import os
import unittest
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

try:
    import numpy as np
    from trading import batch1b as B
    from trading import confirm as C
    from trading import opportunity as O
    from trading import sizing as S
    HAVE = True
except ImportError:
    HAVE = False

from trading.backtest import Backtester
from trading.data import synthetic
from trading.models import Bar
from trading.risk import RiskLimits

D0 = date(2019, 1, 7)


def group(bars):
    out = {}
    for b in bars:
        out.setdefault(b.ts.date(), []).append(b)
    return out


def liquid(bars):
    """QQQ trades about this much; the synthetic 1,000-5,000 shares a minute would split the exits of these books."""
    return [replace(b, volume=b.volume * 100) for b in bars]


def flat_day(prices, d=D0, vol=1e6):
    """Bars with open=high=low=close, one minute apart from 09:30."""
    t = datetime.combine(d, time(9, 30))
    return [Bar("QQQ", t + timedelta(minutes=i), p, p, p, p, vol) for i, p in enumerate(prices)]


@unittest.skipUnless(HAVE, "needs numpy")
class Batch1b(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = liquid(synthetic(120, symbol="QQQ", seed=5, start=D0, daily_vol=0.02))
        cls.reg, cls.cfg, _ = B.config("phase1")
        cls.good = group(cls.bars)
        cls.rows, cls.rets, cls.eq = O.base_run(cls.good, cls.cfg)

    # features ------------------------------------------------------------------
    def test_features_do_not_use_the_future(self):
        for r in self.rows[20:60:13]:
            cut = r.trade.entry_ts
            other = [b if b.ts < cut else Bar(b.symbol, b.ts, b.open, b.high * 1.05, b.low * .97, b.close * 1.02, b.volume * 9) for b in self.bars]
            again = {q.trade.entry_ts: q for q in O.base_run(group(other), self.cfg)[0]}[cut]
            self.assertEqual(again.x, r.x)
            self.assertEqual(again.stop, r.stop)

    def test_features_by_hand(self):
        r = self.rows[30]
        d, t = r.trade.entry_ts.date(), r.trade.entry_ts.time()
        days = sorted(self.good)
        past = days[days.index(d) - 14:days.index(d)]
        vol = lambda x: sum(b.volume for b in self.good[x] if b.ts.time() < t)  # noqa: E731
        self.assertAlmostEqual(r.x[0], vol(d) / np.mean([vol(p) for p in past]))
        prev = self.good[days[days.index(d) - 1]][-1].close
        self.assertAlmostEqual(r.x[3], r.trade.side * (self.good[d][0].open / prev - 1))
        self.assertGreater(r.x[1], 0)                      # a signal is always beyond the boundary
        self.assertTrue(0 < r.x[4] <= 1)

    def test_the_joint_test_finds_a_planted_feature_and_not_noise(self):
        rng = np.random.default_rng(0)
        X, year = rng.normal(size=(1200, 5)), np.repeat(np.arange(2016, 2022), 200)
        noise = rng.standard_t(4, 1200)
        res = O.explore(X, noise, year, [2018, 2019, 2020, 2021], shifts=200, models=("ridge",))
        self.assertTrue(all(v["p_adjusted"] > 0.05 for v in res.values()), res)
        res = O.explore(X, noise + .4 * X[:, 1], year, [2018, 2019, 2020, 2021], shifts=200, models=("ridge",))
        self.assertLess(res["strength"]["p_adjusted"], 0.05)
        self.assertLess(res["ridge"]["p_adjusted"], 0.05)
        self.assertGreater(res["gap"]["p_adjusted"], 0.05)

    def test_shape_of_the_outcomes_is_not_mistaken_for_their_mean(self):
        """Same mean, different win rate: rank correlation is fooled, the slope is not."""
        rng = np.random.default_rng(4)
        x = rng.random(4000)
        win = rng.random(4000) < np.where(x > .5, 2 / 3, 1 / 2)      # more wins, but smaller: the mean stays zero
        y = np.where(win, np.where(x > .5, .5, 1.0), -1.0)
        self.assertGreater(abs(np.corrcoef(O.ranks(x), O.ranks(y))[0, 1]) * 4000 ** .5, 4)
        self.assertLess(abs(O.slope_t(x, y)), 2.5)

    def test_familywise_error(self):
        rng = np.random.default_rng(1)
        wrong = 0
        for i in range(60):
            res = O.explore(rng.normal(size=(300, 5)), rng.normal(size=300), np.repeat([2016, 2017, 2018], 100), [2018], shifts=99, seed=i, models=())
            wrong += any(v["p_adjusted"] < .05 for v in res.values())
        self.assertLessEqual(wrong, 8)

    # exits ---------------------------------------------------------------------
    def variant(self, prices, exit_i, why, side=1, stop=99.0, qty=100):
        day = flat_day(prices)
        t = SimpleNamespace(entry_ts=day[1].ts, exit_ts=day[exit_i].ts, side=side, qty=qty, entry_price=day[1].open,
                            exit_price=day[exit_i].open, exit_reason=why, net_pnl=0.0)
        cfg = copy.deepcopy(self.cfg)
        cfg["costs"].update(min_half_spread_usd=0.0, taf_per_share=0.0, sec_fee_usd_per_million=[["2000-01-01", 0.0]])
        d, n = O.exit_variants([O.Row(t, stop, ())], {D0: day}, cfg)
        return d["E1"].get(D0, 0.0), d["E2"].get(D0, 0.0), n

    def test_half_at_one_r(self):
        # R = 1: the price passes 101 to 101.5 and falls back to 100.2 at the exit
        p = [100, 100, 100.5, 101.5, 100.8, 100.2]
        e1, e2, n = self.variant(p, 5, "signal_exit")
        self.assertAlmostEqual(e1, 50 * (101.5 - 100.2), delta=1.0)     # opened beyond the goal: market fill there
        self.assertEqual(n["E1"], 1)
        e1, _, n = self.variant([100, 100, 101.0, 100.5, 100.2], 4, "signal_exit")
        self.assertEqual((e1, n["E1"]), (0.0, 0))                       # touching the goal is not enough
        e1, _, _ = self.variant([100, 100, 99.5, 98.4, 98.0], 4, "signal_exit", side=-1, stop=101.0)
        self.assertAlmostEqual(e1, 50 * (98.0 - 98.4), delta=1.0)       # a short: cutting early lost money

    def test_half_stays_until_the_close_or_the_stop(self):
        _, e2, _ = self.variant([100, 100, 100.4, 100.2, 100.6, 103], 3, "signal_exit")
        self.assertAlmostEqual(e2, 50 * (103 - 100.2), delta=1.5)
        _, e2, _ = self.variant([100, 100, 100.4, 100.2, 98.5, 103], 3, "signal_exit")
        self.assertAlmostEqual(e2, 50 * (98.5 - 100.2), delta=1.5)      # gapped through the stop
        _, e2, n = self.variant([100, 100, 100.4, 100.2], 3, "end_of_day")
        self.assertEqual((e2, n["E2"]), (0.0, 0))

    def test_equal_size_has_no_effect_and_confirmation_test_works(self):
        self.assertAlmostEqual(sum(O.sized(self.rows, np.zeros(len(self.rows)), (-1, 1), 1.0).values()), 0.0)
        eq = {D0 + timedelta(days=i): 1e5 for i in range(700)}
        rng = np.random.default_rng(2)
        r = O.joint({"good": {d: 40 + 200 * rng.normal() for d in eq}, "none": {d: 200 * rng.normal() for d in eq}}, eq, 10, 500, 1)
        self.assertLess(r["good"]["p_adjusted"], .05)
        self.assertGreater(r["none"]["p_adjusted"], .05)

    # size ----------------------------------------------------------------------
    def test_sizes_match_the_engine_to_the_cent_with_the_daily_limit(self):
        for k in (1, 4, 16):
            c = C.DatedCosts(self.cfg["costs"])
            lim = RiskLimits(allow_short=True, max_drawdown_frac=1.0, risk_per_trade=.0025 * k, max_position_frac=.25 * k, max_gross_frac=100)
            res = Backtester(C.Dated(O.Signals(allow_short=True, trade_from=sorted(self.good)[20]), c), lim, c, 100_000.0, max_participation=None).run(self.bars)
            h = S.Book(self.rows, self.good, sorted(self.eq), self.cfg, margin=False, share=None).history(float(k))
            self.assertAlmostEqual(1e5 * np.prod(1 + h["rets"]), res.equity_curve[-1][1], places=4)
            if k == 16:
                self.assertGreater(sum(r["halt"] for r in h["rows"]), 5)

    def book(self, prices, side=1, stop=90.0, **kw):
        day = flat_day(prices)
        t = SimpleNamespace(entry_ts=day[1].ts, exit_ts=day[-1].ts, side=side, exit_reason="end_of_day")
        return S.Book([O.Row(t, stop, ())], {D0: day}, [D0], self.cfg, **kw)

    def test_margin(self):
        b = self.book([100, 100, 100, 100], side=-1, stop=100.5, daily_limit=None)
        r = b.day(D0, 16)
        self.assertEqual(r["capped"], 1)                      # 400% short needs 120% of equity as maintenance
        self.assertLess(r["exposure"], 1 / 0.30 + 0.01)
        r = self.book([100, 100, 88, 100], stop=99.5, daily_limit=None).day(D0, 12)
        self.assertEqual(r["liquidated"], 1)
        r = self.book([100, 100, 88, 100], stop=99.5, daily_limit=None).day(D0, 4)
        self.assertEqual(r["liquidated"], 0)

    def test_daily_limit_and_interest(self):
        r = self.book([100, 100, 98, 97, 110], stop=99.5).day(D0, 4)
        self.assertTrue(r["halt"])
        self.assertAlmostEqual(r["ret"], -.02, delta=.002)    # out at the first close past the limit, no recovery
        a = self.book([100, 100, 100], stop=99.5, daily_limit=None).day(D0, 8)["ret"]
        c = self.book([100, 100, 100], stop=99.5, daily_limit=None, interest=.07).day(D0, 8)["ret"]
        self.assertAlmostEqual(a - c, .07 / 360, delta=2e-5)

    def test_edge_scenarios_hit_their_share(self):
        net = sum(r.trade.net_pnl for r in self.rows) / sum(r.trade.qty * r.trade.entry_price for r in self.rows) * 1e4
        days = sorted(self.eq)
        x = S.Book(self.rows, self.good, days, self.cfg, extra_bps=net, daily_limit=None).history(1.0)["rets"]
        self.assertLess(abs(x.mean()), 0.1 * abs(np.mean(list(self.rets.values()))) + 1e-6)

    def test_methods_use_only_the_past(self):
        days = sorted(self.eq)
        rngs = {d: max(b.high for b in bs) / min(b.low for b in bs) - 1 for d, bs in self.good.items()}
        late = {d: (v if d < days[50] else v * 7) for d, v in rngs.items()}
        a, b = (S.methods(1.0, r, days, np.zeros(len(days)))["vol_target"] for r in (rngs, late))
        self.assertEqual([a(i, [], 1, 1) for i in range(51)], [b(i, [], 1, 1) for i in range(51)])
        self.assertNotEqual(a(52, [], 1, 1), b(52, [], 1, 1))
        dd = S.methods(1.0, rngs, days, np.zeros(len(days)))["drawdown_aware"]
        self.assertAlmostEqual(dd(0, [], 97.5, 100), .5)
        self.assertAlmostEqual(dd(0, [], 90, 100), .25)

    def test_kelly_trades_again_after_a_losing_first_year(self):
        days = [D0 + timedelta(days=i) for i in range(900)]
        rng = np.random.default_rng(3)
        fixed = np.concatenate([rng.normal(-3e-4, 1e-3, 260), rng.normal(6e-4, 1e-3, 640)])
        rule = S.methods(1.0, {d: .01 for d in days}, days, fixed)["quarter_kelly"]
        k = [rule(i, [], 1, 1) for i in range(900)]
        self.assertEqual(k[260], 0.0)
        self.assertGreater(k[-1], 0.5)

    def test_path_risk(self):
        idx = S.draw_index(500, 400, 1260, 10, 1)
        r = S.path_risk(np.zeros(500), idx, (.05,))
        self.assertEqual((r["annual_median"], r["p_drawdown_over"]["5%"]), (0.0, 0.0))
        r = S.path_risk(np.zeros(500), idx, (.05,), first=np.full(500, -.001))
        self.assertEqual(r["p_drawdown_over"]["5%"], 1.0)

    def test_registered_files_are_unchanged(self):
        if os.path.exists(B.RESULT["phase2"]):
            self.skipTest("both phases have run")
        self.assertEqual(B.changed(), [])


if __name__ == "__main__":
    unittest.main()
