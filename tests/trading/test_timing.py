import copy
import unittest

try:
    import numpy  # noqa: F401
    from trading import confirm as C
    from trading import timing as T
    HAVE = True
except ImportError:
    HAVE = False

from trading.data import synthetic
from tests.trading.test_batch1b import liquid

CAL = {"holidays": [], "early_close_13_00": []}


def setup(days=70, seed=3):
    bars = liquid(synthetic(days=days, symbol="QQQ", seed=seed, daily_vol=0.02))
    cfg = copy.deepcopy(C.load_prereg("qqq-2016-2023"))
    ds = sorted({b.ts.date() for b in bars})
    cfg["data"].update(start=ds[0].isoformat(), end=ds[-1].isoformat(), warmup_sessions=16)
    _, good, _ = C.sessions(bars, CAL, cfg["data"])
    return good, cfg


@unittest.skipUnless(HAVE, "numpy not installed")
class TimingCost(unittest.TestCase):
    def test_zero_timing_reproduces_the_confirmation_engine(self):
        good, cfg = setup()
        ref, ref_rets = C.simulate(good, cfg)
        res, rets = T.simulate(good, cfg, 0.0)
        self.assertGreater(len(ref.trades), 20)
        self.assertEqual([(t.entry_ts, t.entry_price, t.exit_price, t.qty) for t in res.trades],
                         [(t.entry_ts, t.entry_price, t.exit_price, t.qty) for t in ref.trades])
        self.assertEqual(rets, ref_rets)

    def test_timing_is_charged_on_runner_fills_and_never_on_broker_stops(self):
        good, cfg = setup()
        a, _ = T.simulate(good, cfg, 0.0)
        b, _ = T.simulate(good, cfg, 4.0)
        self.assertEqual([t.entry_ts for t in a.trades], [t.entry_ts for t in b.trades])
        kinds = set()
        for x, y in zip(a.trades, b.trades):
            # within 0.1 bps: equity differs between the runs, so size, and with it impact, moves a little
            self.assertAlmostEqual(x.side * (y.entry_price / x.entry_price - 1) * 1e4, 4.0, delta=0.1)
            moved = -x.side * (y.exit_price / x.exit_price - 1) * 1e4
            if x.exit_reason in ("stop", "stop_gap"):
                self.assertAlmostEqual(moved, 0.0, delta=0.1)         # the broker's stop: no runner delay
            else:
                self.assertAlmostEqual(moved, 4.0, delta=0.1)         # sent by the runner at a bar open
            kinds.add(x.exit_reason in ("stop", "stop_gap"))
        self.assertEqual(kinds, {True, False})                        # both kinds were exercised

    def test_timing_is_separate_from_spread_slippage_and_fees(self):
        inner = C.DatedCosts(C.load_prereg("qqq-2016-2023")["costs"])
        t = T.TimedCosts(inner, 2.0)
        t.day = C.date(2020, 3, 2)
        self.assertEqual(inner.day, C.date(2020, 3, 2))
        self.assertEqual(t.cost_bps(), inner.cost_bps())               # spread + slippage unchanged
        self.assertEqual(t.fees(-1, 100, 300.0), inner.fees(-1, 100, 300.0))
        self.assertAlmostEqual((t.market_fill(1, 100.0) / inner.market_fill(1, 100.0) - 1) * 1e4, 2.0, delta=1e-3)
        t.broker_fill = True
        self.assertEqual(t.market_fill(1, 100.0), inner.market_fill(1, 100.0))

    def test_break_even(self):
        self.assertEqual(T.break_even([(0, 3.0), (1, 1.0), (2, -1.0)]), 1.5)
        self.assertEqual(T.break_even([(0, -0.5), (1, -2.0)]), 0.0)
        self.assertIsNone(T.break_even([(0, 3.0), (6, 1.0)]))

    def test_sweep_reports_every_cell(self):
        good, cfg = setup(days=45)
        r = T.sweep(good, cfg, levels=(0.0, 2.0), delays=(0, 1))
        self.assertEqual(sorted(r["grid"]), ["0min/0bps", "0min/2bps", "1min/0bps", "1min/2bps"])
        self.assertIn("2024-2026", r["grid"]["0min/0bps"])
        self.assertIn("0min/2024-2026", r["break_even_bps_per_side"])
        self.assertIn("break-even", T.report(r))


if __name__ == "__main__":
    unittest.main()
