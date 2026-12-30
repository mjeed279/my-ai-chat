"""Synthetic quotes and a fake server only."""
import unittest
from datetime import date

import numpy as np

from trading import quote_quality as Q
from trading.flow import Client, _rfc, session_open_ns
from trading.guard import LiveTradingBlocked

MS = 10**6


class QuoteQuality(unittest.TestCase):
    def test_defects(self):
        rows = [(100, 101, 1, 1), (100, 100, 1, 1), (101, 100, 1, 1), (100, 101, 0, 1), (100, 101, 1, 0), (0, 101, 0, 1), (100, 0, 1, 1)]
        self.assertEqual(Q.defects(*np.array(rows, float).T).tolist(), [0, 3, 4, 2, 2, 1, 1])

    def test_time_and_snapshots(self):
        # locked 150..350 ms (two quotes, one episode), a tie at 500 with one bad member until 501
        t = np.array([0, 150, 200, 350, 500, 500, 501]) * MS
        for tie in ([3, 0], [0, 3]):
            r = Q.quote_report(t, np.array([0, 3, 3, 0, *tie, 0]), 1000 * MS)
            self.assertEqual((r["bad_ms"], r["episodes"], r["episode_ms_max"], r["same_time"], r["locked"]), (201, 2, 200, 1, 3))
            self.assertEqual((r["snapshots"], r["bad_snapshots"], r["first_bad_s"]), (11, 3, .15))       # 200, 300, 500

    def test_defect_until_the_end(self):
        r = Q.quote_report(np.array([100, 900]) * MS, np.array([0, 4]), 1000 * MS)
        self.assertEqual((r["bad_ms"], r["snapshots"], r["bad_snapshots"]), (100, 10, 2))

    def test_windows(self):
        # one bad snapshot at index 3020 of 6021: only windows that step on it
        end = 6020 * 100 * MS
        t = np.array([0, 3020 * 100, 3020 * 100 + 1]) * MS
        r = Q.quote_report(t, np.array([0, 3, 0]), end)
        want = sum(any(s + k == 3020 for k in range(0, 3001, 20)) for s in range(3021))
        self.assertEqual((r["windows"], r["bad_windows"]), (3021, want))

    def test_each_defect_alone(self):
        # locked at snapshot 3020, crossed at 3021, and a tie at 3022 that holds both
        end = 6020 * 100 * MS
        t = np.array([0, 302000, 302001, 302100, 302101, 302200, 302200, 302201]) * MS
        r = Q.quote_report(t, np.array([0, 3, 0, 4, 0, 3, 4, 0]), end)
        near = lambda *at: sum(any(s + k in at for k in range(0, 3001, 20)) for s in range(3021))  # noqa: E731
        self.assertEqual(r["by_kind"]["locked"], {"snapshots": 2, "windows": near(3020, 3022)})
        self.assertEqual(r["by_kind"]["crossed"], {"snapshots": 2, "windows": near(3021, 3022)})
        self.assertEqual((r["by_kind"]["empty"]["windows"], r["bad_windows"]), (0, near(3020, 3021, 3022)))

    def test_repeats(self):
        a = ("V", 1, 5 * MS, 100, 10, "{}")
        rows = [a, a, a[:5] + ("late",), ("V", 1, 9 * MS, 100, 20, "{}"), ("P", 1, *a[2:]), ("V", 2, *a[2:])]
        r = Q.repeats(rows)
        self.assertEqual((r["identical"], r["same_print"], r["other_print"]), (1, 1, 1))
        self.assertEqual((r["by_venue"], r["other_print_differs_in"], r["other_print_gap_ms_median"]), ({"V": 3}, {"time+size": 1}, 4))
        self.assertEqual(r["left_by_key"], {"venue_id": 3, "venue_id_time": 2, "venue_id_time_price_size": 2, "whole_row": 1})
        self.assertIsNone(Q.repeats([a])["other_print_gap_ms_median"])

    def test_refuses_disorder(self):
        for t in ([2, 1], [-1, 1], [0, 2000 * MS]):
            with self.assertRaises(ValueError):
                Q.quote_report(np.array(t), np.zeros(2, int), 1000 * MS)

    def test_silences(self):
        r = Q.silences(np.array([300, 100]) * MS, 2000 * MS)
        self.assertEqual((r["max_ms"], r["over_250_ms"], r["over_1000_ms"], r["over_5000_ms"]), (1700, 1, 1, 0))

    def test_symbol_day_reads_every_page(self):
        day = date(2021, 3, 10)
        a = session_open_ns(day)
        quote = lambda ms, b, k: {"t": _rfc(a + ms * MS), "bp": b, "ap": k, "bs": 1, "as": 1}  # noqa: E731
        trade = lambda ms, i: {"t": _rfc(a + ms * MS), "x": "V", "i": i, "p": 100, "s": 1}  # noqa: E731
        urls = []

        def get(url, headers):
            urls.append(url)
            two = "page_token=n" in url
            if "/quotes" in url:
                return {"quotes": {"SPY": [quote(20, 100, 100)] if two else [quote(0, 100, 101)]}, "next_page_token": None if two else "n"}
            return {"trades": {"SPY": [trade(5, 1), trade(6, 1)]}, "next_page_token": None}

        r = Q.symbol_day(Client("PKTEST", "s", getter=get, sleep=lambda s: None), "SPY", day)
        self.assertEqual((r["quotes"], r["locked"], r["trades"], r["repeated_trades"]["other_print"], len(urls)), (2, 1, 2, 1, 3))
        self.assertTrue(all(u.startswith("https://data.alpaca.markets/") and "2021-03-10" in u for u in urls))

    def test_silence_days(self):
        self.assertEqual([(d.month, d.day) for d in Q.SILENCE_DAYS],
                         [(1, 13), (2, 10), (4, 14), (5, 12), (7, 14), (8, 11), (9, 8), (11, 10), (12, 8)])
        self.assertTrue(all(d.year == 2021 and d.weekday() == 2 for d in Q.SILENCE_DAYS))
        day = Q.SILENCE_DAYS[0]
        a, urls = session_open_ns(day), []

        def get(url, headers):
            urls.append(url)
            two = "page_token=n" in url
            if "/quotes?" in url:                                    # 4 (kept), 6, 13.5, 20: 7.5 s is the longest
                return {"quotes": {"QQQ": [{"t": _rfc(a + int(s * 1000) * MS)} for s in ((13.5, 20) if two else (4, 6))]},
                        "next_page_token": None if two else "n"}
            at = range(20, 23401, 2) if two else (0, 2, 4)          # silent from 4 s to 20 s, across the pages
            return {"trades": {"QQQ": [{"t": _rfc(a + s * 1000 * MS - (s == 23400))} for s in at]}, "next_page_token": None if two else "n"}

        r = Q.silence_day(Client("PKTEST", "s", getter=get, sleep=lambda s: None), "QQQ", day)
        s = r["trade_silence"]
        self.assertEqual((s["max_ms"], s["max_from_s"], s["over_5000_ms"], s["over_15000_ms"]), (16000, 4, 1, 1))
        self.assertEqual(r["joint_silence"], {"trade_silences_read": 1, "quotes_read": 4, "over_5000_ms": 2, "max_ms": 7500, "max_from_s": 6})
        self.assertEqual([k in u for u in urls for k in ("/trades?", "/quotes?")], [True, False] * 2 + [False, True] * 2)
        self.assertIn("start=" + Q.urllib.parse.quote(_rfc(a + 4000 * MS)), urls[2])
        self.assertIn("end=" + Q.urllib.parse.quote(_rfc(a + 20000 * MS)), urls[2])
        with self.assertRaises(ValueError):
            Q.silence_day(Client("PKTEST", "s", getter=lambda u, h: {"trades": {}}, sleep=lambda s: None), "QQQ", day)

    def test_joint_silences_match_the_whole_day(self):
        # against the longest silence counted from every quote and trade of the day; 1 s units, also at the open and the close
        day, rng = Q.SILENCE_DAYS[0], np.random.default_rng(7)
        a = session_open_ns(day)
        for _ in range(20):
            t, q = (np.sort(rng.choice(23400, n, replace=False)) * 1000 * MS for n in (4000, 6000))

            def get(url, headers):
                ask = Q.urllib.parse.parse_qs(Q.urllib.parse.urlsplit(url).query)
                lo, hi = (Q._ns([ask[k][0]])[0] - a for k in ("start", "end"))
                return {"quotes": {"SPY": [{"t": _rfc(a + int(x))} for x in q[np.searchsorted(q, lo):np.searchsorted(q, hi, side="right")]]}}

            r = Q.joint_silences(Client("PKTEST", "s", getter=get, sleep=lambda s: None), "SPY", day, t)
            whole = Q.silences(np.r_[q, t])
            self.assertGreater(whole["over_5000_ms"], 0)
            self.assertEqual((r["over_5000_ms"], r["max_ms"]), (whole["over_5000_ms"], whole["max_ms"]))

    def test_no_long_trade_silence_reads_no_quotes(self):
        t = np.arange(0, 23401, 5) * 1000 * MS
        r = Q.joint_silences(Client("PKTEST", "s", getter=lambda u, h: self.fail(u)), "SPY", Q.SILENCE_DAYS[0], t)
        self.assertEqual((r["trade_silences_read"], r["over_5000_ms"], r["max_ms"]), (0, 0, None))

    def test_paper_keys_only_and_days_before_2022(self):
        with self.assertRaises(LiveTradingBlocked):
            Client("AKLIVE", "s")
        self.assertTrue(all(d < date(2022, 1, 1) and d.weekday() < 5 for d in Q.DAYS))


if __name__ == "__main__":
    unittest.main()
