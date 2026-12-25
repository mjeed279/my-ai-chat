import copy
import json
import os
import unittest
from dataclasses import replace
from datetime import date, datetime, time, timedelta

try:
    import numpy as np
    from trading import confirm as C
    HAVE = True
except ImportError:
    HAVE = False

from trading.data import synthetic
from tests.trading.test_batch1b import liquid
from trading.models import Bar

PID = "qqq-2016-2023"


def small_cfg(bars, warmup=16):
    cfg = copy.deepcopy(C.load_prereg(PID))
    ds = sorted({b.ts.date() for b in bars})
    cfg["data"].update(start=ds[0].isoformat(), end=ds[-1].isoformat(), warmup_sessions=warmup)
    cfg["test"]["draws"] = 200
    return cfg


CAL = {"holidays": [], "early_close_13_00": []}


def group(bars):
    out = {}
    for b in bars:
        out.setdefault(b.ts.date(), []).append(b)
    return out


@unittest.skipUnless(HAVE, "needs numpy")
class Confirm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = liquid(synthetic(70, symbol="QQQ", seed=11, start=date(2019, 1, 7), daily_vol=0.02))
        cls.cfg = small_cfg(cls.bars)
        cls.good = group(cls.bars)
        cls.res, cls.rets = C.simulate(cls.good, cls.cfg)

    def test_there_is_something_to_test(self):
        self.assertGreater(len(self.res.trades), 20)
        self.assertTrue({1, -1} <= {t.side for t in self.res.trades})

    def test_fills_are_the_next_bars_open_plus_costs_known_before(self):
        at = {b.ts: b for b in self.bars}
        c = C.DatedCosts(self.cfg["costs"])
        for t in self.res.trades:
            ref = at[t.entry_ts - timedelta(minutes=1)]          # the signal bar: last completed
            self.assertEqual((ref.ts.minute + 1) % 30, 0)         # signals only at half-hour checks
            self.assertAlmostEqual(t.entry_price, c.market_fill(t.side, at[t.entry_ts].open, ref, t.qty), places=9)

    def test_no_information_from_the_future(self):
        """Change every bar after a moment: everything decided before it must stay identical."""
        days = sorted(self.good)
        for cut in (datetime.combine(days[30], time(11, 17)), datetime.combine(days[50], time(14, 0))):
            other = [b if b.ts <= cut else Bar(b.symbol, b.ts, b.open * 1.07, b.high * 1.09, b.low * 1.01, b.close * 1.03, b.volume * 5)
                     for b in self.bars]
            res, _ = C.simulate(group(other), self.cfg)
            old = [(t.entry_ts, t.side, t.qty, t.entry_price) for t in self.res.trades if t.entry_ts <= cut]
            new = [(t.entry_ts, t.side, t.qty, t.entry_price) for t in res.trades if t.entry_ts <= cut]
            self.assertTrue(old)
            self.assertEqual(old, new)
            self.assertEqual([t for t in self.res.trades if t.exit_ts <= cut], [t for t in res.trades if t.exit_ts <= cut])

    def test_same_trades_as_the_projects_evaluator(self):
        from trading.costs import BORROW_ANNUAL, NBBO
        from trading.strategies.evaluate import evaluate
        cfg = copy.deepcopy(self.cfg)
        cfg["costs"].update(min_half_spread_usd=0.0, sec_fee_usd_per_million=[["2000-01-01", NBBO.sec_fee_rate * 1e6]])
        cfg["data"]["warmup_sessions"] = 20
        res, _ = C.simulate(self.good, cfg, halt=True, borrow_rate=BORROW_ANNUAL)
        ev = evaluate(self.bars, allow_short=True, costs=replace(NBBO, dated_fees=False, taf_per_share=cfg["costs"]["taf_per_share"]), from_day=20, warmup=20)
        self.assertEqual(len(res.trades), ev["summary"]["trades"])
        self.assertAlmostEqual(np.mean([t.r_multiple for t in res.trades]), ev["summary"]["avg_r"], places=9)

    def test_delay_moves_fills_by_whole_minutes(self):
        res, _ = C.simulate(self.good, self.cfg, delay=2)
        self.assertTrue(res.trades)
        first, late = self.res.trades[0], res.trades[0]
        self.assertEqual(late.entry_ts - first.entry_ts, timedelta(minutes=2))

    def test_costs(self):
        c = C.DatedCosts(self.cfg["costs"])
        ref = lambda p: Bar("QQQ", datetime(2016, 3, 1, 10), p, p, p, p, 1e6)  # noqa: E731
        self.assertAlmostEqual(c.cost_bps(ref(100.0)), 0.5 + 0.25)       # half a cent on $100 = 0.5 bps > 0.37
        self.assertAlmostEqual(c.cost_bps(ref(400.0)), 0.37 + 0.25)
        self.assertAlmostEqual(C.DatedCosts(self.cfg["costs"], 2.0).cost_bps(ref(400.0)), 2 * 0.62)
        for day, rate in ((date(2016, 2, 15), 18.4), (date(2016, 2, 16), 21.8), (date(2020, 2, 17), 20.7), (date(2023, 12, 29), 8.0)):
            self.assertAlmostEqual(c.sec_rate(day) * 1e6, rate)
        c.day = date(2018, 6, 1)
        self.assertEqual(c.fees(1, 10, 100), 0.0)
        self.assertAlmostEqual(c.fees(-1, -10, 100), 10 * (13e-6 * 100 + 0.000166))

    def test_sessions_early_close_and_missing_data(self):
        days = sorted(self.good)
        a, b, c, d = days[3], days[5], days[7], days[9]
        bars = [x for x in self.bars if not (x.ts.date() == a or (x.ts.date() == b and x.ts.time() < time(9, 40))
                                             or (x.ts.date() == c and x.ts.minute % 3 == 0))]
        cal = {"holidays": [], "early_close_13_00": [d.isoformat()]}
        exp, good, bad = C.sessions(bars, cal, self.cfg["data"])
        self.assertEqual(len(exp), 70)
        self.assertEqual(bad[a], "no bars")
        self.assertIn("first bar", bad[b])
        self.assertIn("of 390", bad[c])
        self.assertEqual(max(x.ts.time() for x in good[d]), time(12, 59))
        rep = C.missing_report(exp, good, bad)
        self.assertEqual(rep["count"], 3)

    def test_registered_calendar(self):
        with open(os.path.join(C.PREREG, "nyse-2016-2023.json")) as f:
            cal = json.load(f)
        exp, _, _ = C.sessions([], cal, C.load_prereg(PID)["data"])
        self.assertEqual(len(exp), cal["sessions"])

    def test_bootstrap_error_rate_and_power(self):
        rng = np.random.default_rng(0)
        p = np.array([C.bootstrap(rng.standard_t(5, 500) * 1e-3, 10, 200, i)["p_one_sided"] for i in range(200)])
        self.assertLess((p < .05).mean(), 0.11)
        self.assertGreater((p < .5).mean(), 0.35)
        self.assertLess(C.bootstrap(rng.normal(3e-4, 1e-3, 1000), 10, 500, 1)["p_one_sided"], 0.01)

    def test_verdicts(self):
        t = self.cfg["test"]
        self.assertEqual(C.verdict(.01, 2.0, 1e-5, t), "proven_in_test")
        self.assertEqual(C.verdict(.01, 2.0, -1e-5, t), "inconclusive")
        self.assertEqual(C.verdict(.20, 0.9, 1e-5, t), "inconclusive")
        self.assertEqual(C.verdict(.80, 0.4, -1e-5, t), "not_viable")

    def test_full_run_is_reproducible(self):
        a, b = (C.run(self.bars, self.cfg, CAL) for _ in range(2))
        self.assertEqual(json.dumps(a), json.dumps(b))
        self.assertEqual(a["main"]["sessions"], 54)
        self.assertEqual(a["by_side"]["long"]["trades"] + a["by_side"]["short"]["trades"], a["main"]["trades"])
        self.assertLess(a["borrow"]["0.030"]["mean_daily_bps"], a["borrow"]["0.000"]["mean_daily_bps"])
        self.assertAlmostEqual(a["borrow"]["0.000"]["mean_daily_bps"], a["main"]["mean_daily_bps"])
        self.assertLess(a["stressed_costs_x2"]["mean_daily_bps"], a["main"]["mean_daily_bps"])
        self.assertIn(a["verdict"], C.report(a))

    def test_registered_files_are_unchanged(self):
        """Fails when a frozen file changes before the run. After the run the result file
        carries the hashes that were used, and the engine may move on."""
        if os.path.exists(os.path.join(C.PREREG, f"{PID}.result.json")):
            self.skipTest("already run")
        self.assertEqual(C.check_lock(PID), [])

    def test_the_recalculations_keep_the_rules_and_say_what_they_are(self):
        old = C.load_prereg(PID)
        for pid in ("qqq-2016-2023-r2", "qqq-2024-2026-r2"):
            new = C.load_prereg(pid)
            self.assertEqual((new["id"], new["kind"], new["runs_allowed"]), (pid, "recalculation", 1))
            for k in ("strategy", "test", "verdict"):
                self.assertEqual(new[k], old[k])
            self.assertIn("caveat", new)
            if not os.path.exists(os.path.join(C.PREREG, f"{pid}.result.json")):
                self.assertEqual(C.check_lock(pid), [])


if __name__ == "__main__":
    unittest.main()
