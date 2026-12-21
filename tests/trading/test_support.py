import os
import tempfile
import unittest
from datetime import datetime

from tests.trading.helpers import bars
from trading import CostModel
from trading.data import DataError, load_csv, synthetic, validate
from trading.guard import LiveTradingBlocked, assert_paper
from trading.metrics import max_drawdown, probabilistic_sharpe, summarize
from trading.models import Bar


class Guard(unittest.TestCase):
    def test_paper_endpoint_and_key_accepted(self):
        self.assertEqual(assert_paper("https://paper-api.alpaca.markets", "PKTEST"), "https://paper-api.alpaca.markets")
        assert_paper("https://paper-api.alpaca.markets/v2")

    def test_live_and_lookalike_endpoints_refused(self):
        for url in ["https://api.alpaca.markets", "http://paper-api.alpaca.markets",
                    "https://paper-api.alpaca.markets.evil.example", "https://user@paper-api.alpaca.markets",
                    "https://paper-api.alpaca.markets:8443", "", None]:
            with self.subTest(url):
                with self.assertRaises(LiveTradingBlocked):
                    assert_paper(url)

    def test_live_key_refused(self):
        with self.assertRaises(LiveTradingBlocked):
            assert_paper("https://paper-api.alpaca.markets", "AKLIVEKEY")


class Costs(unittest.TestCase):
    def test_market_fill_is_adverse(self):
        c = CostModel(half_spread_bps=1, slippage_bps=1)
        self.assertAlmostEqual(c.market_fill(1, 100), 100.02)
        self.assertAlmostEqual(c.market_fill(-1, 100), 99.98)

    def test_sell_side_fees_only_and_taf_cap(self):
        c = CostModel(commission_per_share=0.001, sec_fee_rate=1e-5, taf_per_share=0.001, taf_max=5)
        self.assertAlmostEqual(c.fees(1, 100, 50), 0.1)
        self.assertAlmostEqual(c.fees(-1, 100, 50), 0.1 + 0.05 + 0.1)
        self.assertAlmostEqual(c.fees(-1, 100_000, 1), 100 + 1 + 5)


class Data(unittest.TestCase):
    def test_validation_rejects_bad_bars(self):
        t = datetime(2026, 1, 5, 9, 30)
        bad = [
            [Bar("A", t, 10, 9, 8, 9)],                  # high below open
            [Bar("A", t, 10, 11, 9, float("nan"))],
            [Bar("A", t, 10, 11, 9, 10)] * 2,            # duplicate
            [Bar("A", t.replace(minute=31), 10, 11, 9, 10), Bar("A", t, 10, 11, 9, 10)],
            [Bar("A", t, 0, 1, 0, 1)],
        ]
        for b in bad:
            with self.subTest(b):
                with self.assertRaises(DataError):
                    validate(b)

    def test_csv_roundtrip_and_tz_refusal(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "b.csv")
            with open(p, "w") as f:
                f.write("timestamp,open,high,low,close,volume\n2026-01-05T09:30:00,10,11,9,10.5,100\n")
            b = load_csv(p, "SPY")
            self.assertEqual((b[0].symbol, b[0].close), ("SPY", 10.5))
            with open(p, "w") as f:
                f.write("timestamp,open,high,low,close\n2026-01-05T14:30:00Z,10,11,9,10.5\n")
            with self.assertRaises(DataError):
                load_csv(p)

    def test_synthetic_is_valid_and_seeded(self):
        a = synthetic(3, seed=5)
        self.assertEqual(len(a), 3 * 390)
        validate(a)
        self.assertEqual(a, synthetic(3, seed=5))
        self.assertNotEqual(a, synthetic(3, seed=6))


class Metrics(unittest.TestCase):
    def test_max_drawdown(self):
        self.assertAlmostEqual(max_drawdown([100, 120, 90, 130, 117]), 0.25)

    def test_psr_bounds(self):
        self.assertIsNone(probabilistic_sharpe([0.01, 0.01, 0.01]))
        up = [0.01 + 0.001 * ((i % 5) - 2) for i in range(200)]
        self.assertGreater(probabilistic_sharpe(up), 0.99)
        self.assertLess(probabilistic_sharpe([-x for x in up]), 0.01)

    def test_summary_of_empty_run(self):
        from trading.backtest import Result
        s = summarize(Result(1000.0))
        self.assertEqual((s["trades"], s["total_return"], s["max_drawdown"]), (0, 0.0, 0.0))


if __name__ == "__main__":
    unittest.main()


class AlpacaData(unittest.TestCase):
    def test_paginates_converts_to_session_and_refuses_live_keys(self):
        from trading.alpaca_data import fetch_bars, to_session_rows
        calls = []
        pages = [
            {"bars": {"SPY": [{"t": "2026-07-01T13:29:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
                              {"t": "2026-07-01T13:30:00Z", "o": 2, "h": 2, "l": 2, "c": 2, "v": 2}]},
             "next_page_token": "abc"},
            {"bars": {"SPY": [{"t": "2026-12-01T20:59:00Z", "o": 3, "h": 3, "l": 3, "c": 3, "v": 3},
                              {"t": "2026-12-01T21:00:00Z", "o": 4, "h": 4, "l": 4, "c": 4, "v": 4}]},
             "next_page_token": None},
        ]

        def getter(url, headers):
            calls.append(url)
            self.assertTrue(url.startswith("https://data.alpaca.markets/"))
            return pages[len(calls) - 1]

        out = fetch_bars(["SPY"], "a", "b", "PKX", "s", getter=getter)
        self.assertEqual(len(calls), 2)
        self.assertIn("page_token=abc", calls[1])
        rows = to_session_rows(out["SPY"])
        # 13:29Z in July = 09:29 EDT (dropped); 13:30Z = 09:30; 20:59Z in Dec = 15:59 EST; 21:00Z = 16:00 (dropped)
        self.assertEqual([r["timestamp"] for r in rows], ["2026-07-01T09:30:00", "2026-12-01T15:59:00"])
        with self.assertRaises(LiveTradingBlocked):
            fetch_bars(["SPY"], "a", "b", "AKLIVE", "s", getter=getter)


class Research(unittest.TestCase):
    def test_walk_forward_uses_only_out_of_sample_and_finds_no_edge_in_noise(self):
        from trading.research import walk_forward
        rep = walk_forward(synthetic(70, seed=4), train_days=40, test_days=10)
        self.assertEqual(len(rep["folds"]), 3)
        self.assertEqual(rep["folds"][0]["test_from"] > "2026-01-05", True)
        self.assertNotEqual(rep["verdict"], "candidate_for_paper_trading")
        self.assertEqual(rep["configs_tried_per_fold"], 12)
