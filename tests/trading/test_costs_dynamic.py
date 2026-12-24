import random
import unittest
from unittest import mock
from datetime import datetime

from tests.trading.helpers import Script, bars
from trading import Backtester, CostModel, RiskLimits
from trading.calibrate import calibrate, half_spreads_bps
from trading.costs import DYNAMIC
from trading.data import synthetic
from trading.guard import LiveTradingBlocked
from trading.metrics import summarize
from trading.models import Bar, Signal

T = datetime(2026, 1, 5, 10, 0)


def b(h, l, c=100.0, v=10_000):
    return Bar("A", T, c, h, l, c, v)


class Model(unittest.TestCase):
    def test_fixed_model_unchanged_without_dynamic_terms(self):
        c = CostModel()
        self.assertEqual(c.cost_bps(b(101, 99), 1000), 1.5)
        self.assertAlmostEqual(c.market_fill(1, 100, b(101, 99), 1000), 100.015)

    def test_dynamic_never_cheaper_than_fixed(self):
        rng = random.Random(0)
        fixed = CostModel()
        for _ in range(500):
            lo = 100 - rng.random() * 3
            ref = b(100 + rng.random() * 3, lo, v=rng.choice([0, 1, 100, 1e6]))
            q = rng.choice([0, 1, 50, 10_000])
            self.assertGreaterEqual(DYNAMIC.cost_bps(ref, q), fixed.cost_bps(ref, q))
        self.assertEqual(DYNAMIC.cost_bps(None, 100), fixed.cost_bps(None, 100))

    def test_spread_widens_with_range_and_impact_with_sqrt_size(self):
        c = CostModel(spread_range_frac=0.2, impact_coef=1.0, slippage_bps=0)
        calm, wild = c.cost_bps(b(100.05, 99.95)), c.cost_bps(b(101, 99))   # 10 bps vs 200 bps range
        self.assertAlmostEqual(calm, 2.0)         # 0.2 x 10 = 2 > 1 bp floor
        self.assertAlmostEqual(wild, 40.0)
        i1 = c.cost_bps(b(101, 99, v=10_000), 100) - wild
        i4 = c.cost_bps(b(101, 99, v=10_000), 400) - wild
        self.assertAlmostEqual(i4 / i1, 2.0)  # 4x size -> 2x impact
        # Until 2026-12-24 this line asserted that a bar without volume has no impact at all: the least
        # liquid minute was the cheapest. Zero now counts as one share, an unknown volume as our own size.
        self.assertGreater(c.cost_bps(b(101, 99, v=0), 100), c.cost_bps(b(101, 99, v=2), 100))
        self.assertAlmostEqual(c.cost_bps(b(101, 99, v=float("nan")), 100), wild + 200)

    def test_cap(self):
        c = CostModel(spread_range_frac=1.0, max_cost_bps=30)
        self.assertEqual(c.cost_bps(b(110, 90)), 30)


    def test_calibrated_spread_term_on_a_wide_minute(self):
        # a 9 bps previous-minute range (about p90 in the calibration) -> about 3 bps half-spread
        self.assertAlmostEqual(DYNAMIC.cost_bps(b(100.045, 99.955), 0) - DYNAMIC.slippage_bps, 0.33 * 9, places=6)
        # a calm 2.6 bps minute (p50) stays on the 1 bp floor
        self.assertEqual(DYNAMIC.cost_bps(b(100.013, 99.987), 0), CostModel().cost_bps(None, 0))


class Engine(unittest.TestCase):
    def test_uses_previous_bar_not_the_fill_bar(self):
        c = CostModel(spread_range_frac=0.5, slippage_bps=0, sec_fee_rate=0, taf_per_share=0)
        lim = RiskLimits(min_stop_bps=0)
        calm_then_wild = bars([(100, 100.01, 99.99, 100), (100, 110, 90, 100), (100,) * 4])
        wild_then_calm = bars([(100, 110, 90, 100), (100, 100.01, 99.99, 100), (100,) * 4])
        e1 = Backtester(Script({0: Signal("A", 1, stop=95)}), lim, c).run(
            [Bar("A", x.ts, x.open, x.high, x.low, x.close, x.volume) for x in calm_then_wild]).trades[0]
        e2 = Backtester(Script({0: Signal("A", 1, stop=95)}), lim, c).run(
            [Bar("A", x.ts, x.open, x.high, x.low, x.close, x.volume) for x in wild_then_calm]).trades[0]
        self.assertAlmostEqual(e1.entry_price, 100.01)       # floor: signal bar was calm
        self.assertAlmostEqual(e2.entry_price, 101.0)        # signal-bar range 2000 bps x 0.5 = 1000, capped at 100 bps
        self.assertLess(e1.entry_price, e2.entry_price)

    def test_dynamic_costs_make_random_entries_lose_more(self):
        lim = RiskLimits(allow_short=True, max_daily_loss_frac=1, max_drawdown_frac=1)
        from trading.strategy import RandomEntry
        data = synthetic(40, seed=2)
        fixed = summarize(Backtester(RandomEntry(seed=2), lim, CostModel()).run(data))
        dyn = summarize(Backtester(RandomEntry(seed=2), lim, DYNAMIC).run(data))
        self.assertLess(dyn["avg_r"], fixed["avg_r"])


class Calibration(unittest.TestCase):
    def test_half_spread(self):
        out = half_spreads_bps([{"bp": 99.99, "ap": 100.01}, {"bp": 0, "ap": 1}, {"bp": 2, "ap": 1}])
        self.assertEqual(len(out), 1)        # zero bid and crossed quote are dropped
        self.assertAlmostEqual(out[0], 1.0)

    def test_calibrate_with_mocked_quotes_and_paper_key_only(self):
        data = synthetic(3, symbol="SPY", seed=1)
        calls = []

        def getter(url, headers):
            calls.append(url)
            self.assertTrue(url.startswith("https://data.alpaca.markets/v2/stocks/quotes?"))
            self.assertIn("feed=iex", url)
            return {"quotes": {"SPY": [{"bp": 99.98, "ap": 100.02}] * 3}, "next_page_token": None}

        out = calibrate(data, "SPY", "PKTEST", "s", days=3, getter=getter)
        self.assertEqual(out["samples"], 15)
        self.assertAlmostEqual(out["half_spread_bps"]["p50"], 2.0)
        self.assertGreaterEqual(out["suggest"]["half_spread_bps"], 1.0)
        self.assertGreater(out["suggest"]["spread_range_frac"], 0)
        with self.assertRaises(LiveTradingBlocked):
            calibrate(data, "SPY", "AKLIVE", "s", days=1, getter=getter)

    def test_nbbo_model_is_far_below_the_iex_models_on_a_quiet_minute(self):
        from trading.costs import NBBO
        quiet = Bar("QQQ", datetime(2026, 1, 5, 12, 0), 675.0, 675.05, 674.95, 675.0, 50000)
        self.assertAlmostEqual(NBBO.cost_bps(quiet), 0.62, places=2)       # 0.37 + 0.25, range term below it
        self.assertLess(NBBO.cost_bps(quiet), CostModel().cost_bps(quiet) / 2)

    def test_calibrate_on_sip_uses_ten_second_windows_and_no_floor(self):
        data = synthetic(2, symbol="QQQ", seed=1)
        urls = []

        def getter(url, headers):
            urls.append(url)
            return {"quotes": {"QQQ": [{"bp": 675.39, "ap": 675.40}] * 3}, "next_page_token": None}

        out = calibrate(data, "QQQ", "PKTEST", "s", days=2, getter=getter, feed="sip")
        self.assertIn("feed=sip", urls[0])
        self.assertIn("start=2026-01-05T14%3A35%3A00Z", urls[0])
        self.assertIn("end=2026-01-05T14%3A35%3A10Z", urls[0])        # 10 seconds, not a minute
        self.assertEqual((out["feed"], out["samples"]), ("sip", 26))
        self.assertAlmostEqual(out["suggest"]["half_spread_bps"], 0.074, places=3)  # no 1 bps floor

    def ask(self, getter, days=3, feed="iex"):
        return calibrate(synthetic(3, symbol="SPY", seed=1), "SPY", "PKTEST", "s", days=days, getter=getter, feed=feed)

    def test_no_quotes_is_not_a_free_market(self):
        """It suggested a half-spread of 0.0 bps from nothing on SIP."""
        from trading.horizon import calibrated
        for quotes in ({}, None, {"SPY": []}, {"SPY": [{"bp": 1, "ap": 1}, {"bp": float("nan"), "ap": 2}, {"bp": True, "ap": 5}]}):
            for feed in ("sip", "iex"):
                r = self.ask(lambda u, h, quotes=quotes: {"quotes": quotes, "next_page_token": None}, feed=feed)
                self.assertEqual((r["status"], r["suggest"], r["samples"]), ("insufficient", None, 0))
                with self.assertRaises(TypeError):
                    calibrated(r)                               # nothing can go on with it

    def test_too_few_windows_give_no_number(self):
        good, n = {"quotes": {"SPY": [{"bp": 99.98, "ap": 100.02}]}, "next_page_token": None}, []

        def some(share):
            n.clear()
            return lambda u, h: (n.append(1), good if len(n) % 10 < share else {"quotes": {}, "next_page_token": None})[1]
        self.assertEqual(self.ask(some(9))["status"], "ok")
        r = self.ask(some(6))
        self.assertEqual((r["status"], r["windows"], r["samples"] + r["windows_without_quotes"]), ("insufficient", 15, 15))
        self.assertEqual(self.ask(some(10), days=1)["status"], "insufficient")           # 5 windows, all good

    def test_a_window_that_was_not_read_to_its_end_is_not_used(self):
        """Three pages were read and the rest was dropped without a word."""
        from trading.calibrate import MAX_PAGES, Incomplete, fetch_quotes
        page = lambda t: {"quotes": {"SPY": [{"bp": 99.98, "ap": 100.02}]}, "next_page_token": t}  # noqa: E731

        def pages(k):
            left = [f"t{i}" for i in range(k - 1)] + [None]
            return lambda u, h: page(left.pop(0))
        at = datetime(2026, 1, 5, 9, 45)
        with mock.patch("trading.calibrate._time.sleep"):
            self.assertEqual(len(fetch_quotes("SPY", at, 1, "PKTEST", "s", pages(7))), 7)
            for bad in (pages(MAX_PAGES + 1), lambda u, h: page("same"), lambda u, h: {"message": "x"}, lambda u, h: []):
                with self.assertRaises(Incomplete):
                    fetch_quotes("SPY", at, 1, "PKTEST", "s", bad)
        r = self.ask(lambda u, h: page("same"))
        self.assertEqual((r["windows_incomplete"], r["samples"], r["suggest"]), (15, 0, None))


if __name__ == "__main__":
    unittest.main()
