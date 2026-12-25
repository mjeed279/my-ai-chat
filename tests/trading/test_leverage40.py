import unittest
from datetime import date, datetime

try:
    import numpy as np
    from trading import batch1b as B
    from trading import leverage40 as V
    from trading import opportunity as O
    from trading import sizing as S
    from trading import skill as K
    HAVE = True
except ImportError:
    HAVE = False

from trading.data import synthetic
from tests.trading.test_batch1b import liquid

T0 = datetime(2026, 1, 5, 10)


def path(opens, worst=None, stop=.01, side=1, last=None, at_open=False, cost=0.0):
    o = np.array(opens, float)
    return V.Path(side, T0, stop, cost, o, np.array(worst if worst is not None else opens, float), o[-1] if last is None else last, at_open, len(o))


@unittest.skipUnless(HAVE, "needs numpy")
class Leverage(unittest.TestCase):
    def test_matches_the_engine_trade_by_trade(self):
        _, cfg, _ = B.config("phase1")
        good = {}
        for b in liquid(synthetic(120, symbol="QQQ", seed=5, start=date(2019, 1, 7), daily_vol=.02)):
            good.setdefault(b.ts.date(), []).append(b)
        rows, _, eq = O.base_run(good, cfg)
        ps = [p for d in V.from_book(S.Book(rows, good, sorted(eq), cfg)) for p in d]
        self.assertEqual(len(ps), len(rows))
        for p, r in zip(ps, rows):
            t = r.trade
            move, _ = V.outcome(p, None)
            got = (move - p.round_trip(t.qty * t.entry_price / 1e5, 1e5)) * 1e4
            self.assertAlmostEqual(got, t.net_pnl / (t.qty * t.entry_price) * 1e4, delta=.3)

    def test_the_nearer_level_is_hit_first(self):
        p = path([0, -.002, -.003], [-.001, -.02, -.02], stop=.01)
        self.assertEqual(V.outcome(p, None), (-.01, "stop"))
        self.assertEqual(V.outcome(p, .05), (-.01, "stop"))
        move, why = V.outcome(p, .005)
        self.assertEqual(why, "liquidated")
        self.assertAlmostEqual(move, -.005 - V.LIQ_SLIP)
        move, why = V.outcome(path([0, -.04], stop=.01), .02)            # opened beyond both levels
        self.assertEqual((round(move, 6), why), (-.0405, "liquidated"))

    def test_minute_close_is_not_enough(self):
        """The close recovers, the low did not: the position is gone."""
        p = path([0, .001, .002], [0, -.02, .001], stop=.5)
        self.assertEqual(V.outcome(p, .0125)[1], "liquidated")

    def test_isolated_margin_limits_the_loss_and_exposure_decides(self):
        p = path([0, -.0126], [0, -.0126], stop=.5)
        r, why = V.isolated(p, .025, 40)
        self.assertEqual(why, "liquidated")
        self.assertGreater(r, -.025)
        gap = V.isolated(path([0, -.10], stop=.5), .025, 40)[0]
        self.assertAlmostEqual(gap, -.025 * 40 * (.10 + V.LIQ_SLIP))     # a gap can cost more than the margin
        win = path([0, .01], stop=.5)
        self.assertAlmostEqual(V.isolated(win, .025, 40)[0], V.portfolio(win, 1, "hypothetical")[0])

    def test_broker_rule(self):
        p = path([0, -.02], stop=.5, side=-1)
        r, why, x = V.portfolio(p, 40, "broker")
        self.assertAlmostEqual(x, 1 / .30)
        self.assertEqual(why, "liquidated")
        self.assertEqual(V.portfolio(path([0, -.02], stop=.5), 2, "broker")[1], "planned")

    def test_costs_grow_with_the_position(self):
        p = path([0, .001], stop=.5, cost=1e-4)
        p.impact, p.price = 1e-6, 100.0
        self.assertGreater(p.round_trip(40, 1e5), p.round_trip(1, 1e5))
        self.assertAlmostEqual(p.round_trip(4, 1e5) - p.cost, 2 * (p.round_trip(1, 1e5) - p.cost))

    def test_positions_together(self):
        a, b = path([0, -.005, -.005], stop=.02), path([0, -.006, .01], stop=.02)
        r = V.together([(a, 1), (b, 1)], 0.0)
        self.assertAlmostEqual(r["return"], .005)
        self.assertEqual(r["liquidated"], 0)
        r = V.together([(a, 20), (b, 20)], 0.02)                         # apart each survives, together they do not
        self.assertEqual(r["liquidated"], 2)
        self.assertEqual(V.together([(a, 20)], 0.02)["liquidated"], 0)
        r = V.together([(path([0, -.03], stop=.02), 1), (path([0, .01], last=.01), 1)], 0.0)
        self.assertAlmostEqual(r["return"], -.02)                        # one stopped at its open price, one planned

    def test_expected_shortfall_and_parkinson(self):
        x = np.array([-.10, -.05] + [.01] * 38)
        self.assertAlmostEqual(K.expected_shortfall(x), .075)
        rng = np.random.default_rng(0)
        w = np.cumsum(rng.normal(0, .01 / 2000 ** .5, (400, 2000)), axis=1)
        self.assertAlmostEqual(V.parkinson(np.exp(w.max(1)), np.exp(w.min(1))), .01, delta=.0007)

    def test_study_and_report(self):
        rng = np.random.default_rng(0)
        ses = [[path([0, r], stop=.01)] for r in rng.normal(0, .004, 60)]
        r = V.study(ses, 0.0, draws=20)
        self.assertIsNone(r["portfolio"]["4"]["broker"])
        self.assertIsNotNone(r["portfolio"]["3"]["broker"])
        self.assertEqual(set(r["isolated"]["40"]["0.025"]), {"exposure", "full", "half"})
        text = V.report(r)
        self.assertIn("refused", text)
        self.assertIn("40x", text)

    def test_path_table(self):
        idx = np.zeros((10, 1260), int)
        r = V.path_table(np.array([-.01]), idx)
        self.assertEqual(r["p_lose"]["90%"], 1.0)


@unittest.skipUnless(HAVE, "needs numpy")
class Skill(unittest.TestCase):
    def test_quality_is_what_was_asked(self):
        rng = np.random.default_rng(0)
        y = rng.standard_t(3, 20000)
        z = K.normal_scores(y)
        for q in (0.0, .1, .3):
            s = K.score(z, q, rng)
            self.assertAlmostEqual(np.corrcoef(O.ranks(s), O.ranks(y))[0, 1], q, delta=.02)

    def test_session_bootstrap_keeps_days_whole(self):
        day = np.repeat(np.arange(50), 3)
        idx, d = K.resample(day, 50, 5, np.random.default_rng(1))
        self.assertEqual(len(idx), 150)
        for k in range(50):
            self.assertEqual(len(set(day[idx[d == k]])), 1)

    def test_no_skill_does_not_win_and_perfect_skill_does(self):
        rng = np.random.default_rng(2)
        day = np.arange(600)
        y = rng.standard_t(4, 600) * 40
        y += 3 - y.mean()                                                # a losing base would reward trading less, not skill
        r = K.experiment(y, day, 600, np.zeros(600, bool), draws=60, quality=(0.0, .3), scenarios=("clean",))["clean"]
        self.assertLess(r["0"]["0.1"]["4"]["share_better"], .6)
        self.assertEqual(r["0.3"]["0.1"]["4"]["share_better"], 1.0)

    def test_top_errors(self):
        m = np.zeros(100, bool)
        m[:10] = True
        out = K.spoil_top(m, np.random.default_rng(0))
        self.assertEqual((out.sum(), (out & m).sum()), (10, 5))


if __name__ == "__main__":
    unittest.main()
