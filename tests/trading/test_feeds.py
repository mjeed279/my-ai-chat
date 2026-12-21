import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

from trading import fetch
from trading.alpaca_data import fetch_bars
from trading.compare_feeds import compare
from trading.costs import CostModel
from trading.data import synthetic
from trading.guard import LiveTradingBlocked
from trading.models import Bar
from trading.strategies import evaluate as ev


class Feed(unittest.TestCase):
    def test_feed_reaches_the_query(self):
        seen = []

        def getter(url, headers):
            seen.append(parse_qs(urlparse(url).query))
            return {"bars": {"SPY": [{"t": "2026-01-05T14:30:00Z"}]}, "next_page_token": None}

        for feed in ("iex", "sip"):
            fetch_bars(["SPY"], "2026-01-05T00:00:00Z", "2026-01-05T23:59:59Z", "PKX", "s", feed=feed, getter=getter)
            self.assertEqual(seen[-1]["feed"], [feed])
        with self.assertRaises(ValueError):
            fetch_bars(["SPY"], "a", "b", "PKX", "s", feed="otc", getter=getter)
        with self.assertRaises(LiveTradingBlocked):
            fetch_bars(["SPY"], "a", "b", "AKLIVE", "s", feed="sip", getter=getter)

    def test_cli_passes_feed(self):
        with mock.patch.dict("os.environ", {"ALPACA_PAPER_KEY_ID": "PKX", "ALPACA_PAPER_SECRET": "s"}), \
             mock.patch.object(fetch, "fetch_bars", return_value={}) as fb, \
             mock.patch.object(fetch, "write_csv", return_value=0):
            fetch.main(["--symbols", "SPY", "--start", "2026-01-01", "--end", "2026-01-02", "--feed", "sip"])
        self.assertEqual(fb.call_args.kwargs["feed"], "sip")


class Compare(unittest.TestCase):
    def test_measures_open_gap_coverage_range_and_volume(self):
        sip = synthetic(5, symbol="A", seed=1)
        iex = []
        for b in sip:
            if b.ts.minute % 2 and b.ts.hour == 9 and b.ts.minute < 35:
                continue                                   # 9:31 and 9:33 missing on IEX
            first = b.ts.hour == 9 and b.ts.minute == 30
            o = b.open * (1.001 if first else 1)           # IEX opening print 10 bps off
            iex.append(Bar("A", b.ts, o, max(o, b.high), min(o, b.low), b.close, b.volume * 0.03))
        r = compare(iex, sip)
        self.assertEqual(r["days_both"], 5)
        self.assertAlmostEqual(r["open_diff_bps_p50"], 10, places=3)
        self.assertEqual(r["close_diff_bps_p50"], 0)
        self.assertEqual(r["bars_per_day_sip_median"] - r["bars_per_day_iex_median"], 2)
        self.assertAlmostEqual(r["volume_iex_share_p50"], 0.03)
        self.assertEqual(r["iex_first_bar_after_930_days"], 0)


class ZeroCost(unittest.TestCase):
    def test_zero_cost_row_measures_gross_edge(self):
        bars = synthetic(260, symbol="A", seed=5)
        gross = ev.evaluate(bars, allow_short=True, costs=ev.ZERO)["summary"]["avg_r"]
        net = ev.evaluate(bars, allow_short=True, costs=CostModel())["summary"]["avg_r"]
        self.assertGreater(gross, net)
        self.assertEqual(ev.ZERO.cost_bps(None, 100), 0)

    def test_zero_cost_never_reports_a_candidate(self):
        fake = {"verdict": "candidate_for_paper_trading", "summary": {}}
        with mock.patch.object(ev, "evaluate", return_value=fake):
            out = ev.main(["--synthetic", "10", "--costs", "zero"])
        self.assertEqual(out["SPY"]["verdict"], "gross_edge_only")


if __name__ == "__main__":
    unittest.main()
